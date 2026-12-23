# -*- coding: utf-8 -*-
"""Opt-in, local physical-2 inspection or one supervised pick and return.

No chassis, networking, torque setup, homing, or motion at import. The site's
independent observe_target and permitted callbacks follow ARC_SHELF.md.
"""
import argparse
from contextlib import closing
from copy import deepcopy
import hashlib
import importlib
import json
import math
from pathlib import Path
import sys
import threading
import time

import cv2
import numpy as np

from .. import arm, hw, robotcfg
from ..perception import aruco
from ..perception.shelf import ShelfLayout, _pick_pose
from ..task.arc_shelf import ArcShelfController
from ..task.executor import scaled_camera
from ..task.field_owner import validate_rows
from ..task.onboard_command_cycle import OnboardCommandCycle
from ..task.onboard_server_owner import SerializedSDK
from ..task.target_binding import validate_target
from . import benchgrip, teach_shelf


ROBOT = 'physical-2'
PROFILE = Path(robotcfg.robot_dir(ROBOT)) / 'bench_grip.json'


def identity():
    if robotcfg._read_id_file() != ROBOT or robotcfg.robot_id()[0] != ROBOT:
        raise RuntimeError('config/robot_id must be physical-2 and agree with AGV_ROBOT_ID')


def fingerprint(cfg, lens, records):
    # Include the resolved geometry, actual camera intrinsics and teaching history.
    data = json.dumps([cfg, lens, records], allow_nan=False, sort_keys=True,
                      separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(data).hexdigest()


def finite(x):
    return type(x) in (float, int) and math.isfinite(x)


def load_target(layout, sid, marker, records, digest):
    profile = robotcfg.read_json(PROFILE)
    shelf, slot = layout.slot_marker[sid]
    item = layout.objects[marker][0]
    if (profile.get('robot') != ROBOT or profile.get('measured') is not True or
            profile.get('calibration_sha256') != digest or
            not isinstance(profile.get('camera_pose'), str) or not profile['camera_pose'].strip() or
            any(not finite(profile.get(k)) or profile[k] <= 0
                for k in ('tolerance_mm', 'tolerance_deg'))):
        raise ValueError('physical-2 measurement, camera or calibration identity unverified')
    if (type(profile.get('slot_id')) is not int or profile['slot_id'] != sid or
            profile.get('item') != item or item not in profile['grips']):
        raise ValueError('slot or product not commissioned')
    for prefix in ('', 'box_'):
        point = profile[prefix + 'center_mm']
        if (not isinstance(point, list) or len(point) != 3 or not all(map(finite, point)) or
                not finite(profile[prefix + 'yaw_deg'])):
            raise ValueError('invalid measured target pose')
    taught = {r['action'] for r in records if r['shelf'] == shelf and r['slot'] == slot}
    if not {'grasp', 'place'} <= taught:
        raise ValueError('both grasp and place must be taught for this physical-2 slot')
    cmd = dict(shelf=shelf, slot=slot, slot_id=sid, item=item,
               center_mm=list(profile['center_mm']), yaw_deg=profile['yaw_deg'])
    return profile, cmd


class LiveView:
    """Read the on-board stream only. Flush the one-frame appsink after settling."""
    def __init__(self, camera, sdk, exclusive, cfg, model, marker, sid):
        self.camera, self.sdk, self.exclusive = camera, sdk, exclusive
        self.cfg, self.layout = cfg, ShelfLayout(cfg)
        self.model = scaled_camera(model, (640, 360))
        self.marker, self.sid = marker, sid
        self.previous, self.sequence = None, 0

    def latest(self):
        start = time.monotonic()
        if self.camera.read() is None:
            raise RuntimeError('camera unavailable')
        frame = self.camera.read()
        if (not isinstance(frame, np.ndarray) or frame.dtype != np.uint8 or
                frame.shape != (720, 1280, 3) or np.array_equal(self.previous, frame) or
                time.monotonic() - start > .5):
            raise RuntimeError('invalid, repeated or stale camera frame')
        self.previous = frame.copy()
        self.sequence += 1
        return dict(sequence=self.sequence, received_at=start, frame=frame)

    def measure(self, sample, allow_occlusion=False):
        rows = teach_shelf.read_positions(self.sdk, self.exclusive)
        if any(row['moving'] for row in rows.values()):
            raise RuntimeError('servo still moving')
        angles = {str(i): arm.raw_to_deg(rows[i]['position']) for i in (1, 5)}
        rot, trans = benchgrip.bench_transform(self.cfg['robot_geom'], angles)
        # Keep the original for the independent observer. Scale the intrinsic
        # matrix with this smaller image to bound detection cost on Jetson.
        image = cv2.resize(sample['frame'], (640, 360), interpolation=cv2.INTER_AREA)
        markers = aruco.detect(image, params={'max_bit_err': 0, 'max_border_err': 0})
        products = [m for m in markers if m.id >= 30]
        if (not products and not allow_occlusion) or (products and
                (len(products) != 1 or products[0].id != self.marker)):
            raise ValueError('missing, incorrect or ambiguous product marker')
        box = None
        if products:
            box = benchgrip.box_obs(products[0], self.layout, self.model, rot, trans)
            if not box or not all(map(finite, box['center_mm'] + [box['yaw_deg']])):
                raise ValueError('unconfirmed box pose')
        anchor = None
        if self.sid is not None:
            fixed = [m for m in markers if m.id == self.sid]
            if len(fixed) != 1:
                raise ValueError('missing or duplicate fixed slot marker')
            poses = aruco.estimate_pose(fixed[0], self.layout.marker_size, self.model)
            pose = _pick_pose(poses, rot, trans, trans)
            if pose is None:
                raise ValueError('fixed marker pose unavailable')
            _, _, point, normal, _ = pose
            anchor = dict(center_mm=point.tolist(),
                          yaw_deg=math.degrees(math.atan2(-normal[1], -normal[0])))
            if not all(map(finite, anchor['center_mm'] + [anchor['yaw_deg']])):
                raise ValueError('invalid fixed marker pose')
        if not 0 <= time.monotonic() - sample['received_at'] <= .5:
            raise RuntimeError('camera measurement stale')
        return rows, box, anchor

    def inspect(self, profile=None):
        first, boxes, anchors = None, [], []
        for _ in range(3):
            rows, box, anchor = self.measure(self.latest())
            validate_rows(rows, first, require_torque=profile is not None)
            first = first or rows
            if profile is not None:
                check_pose(box, profile, 'box_')
                check_pose(anchor, profile)
            plan = benchgrip.arm_plan(box['center_mm'], box['yaw_deg'], self.cfg,
                                      *self.cfg['arm']['tcp_offset_mm'])
            if plan['problems']:
                raise ValueError(' / '.join(plan['problems']))
            boxes.append(box)
            anchors.append(anchor)
        summary = benchgrip.summarize_obs(boxes)
        if max(summary['std_mm']) > 3.0:
            raise ValueError('unstable product observations')
        return dict(axes=rows, box=summary, slot_observations=anchors)


def check_pose(observed, profile, prefix=''):
    distance = np.linalg.norm(np.subtract(observed['center_mm'], profile[prefix + 'center_mm']))
    yaw = abs((observed['yaw_deg'] - profile[prefix + 'yaw_deg'] + 180.) % 360. - 180.)
    if not (distance <= profile['tolerance_mm'] and yaw <= profile['tolerance_deg']):
        raise ValueError('camera target outside measured tolerance')


def approval(cmd):
    phrase = 'PICK RETURN %s %s %d %s' % (ROBOT, cmd['shelf'], cmd['slot'], cmd['item'])
    if not sys.stdin.isatty() or input('One physical cycle. Type "%s" to approve: ' % phrase) != phrase:
        raise RuntimeError('interactive approval required')


def confirms_occlusion(stage, item, observed):
    """An absent marker alone never proves a transfer. The controller also
    verifies frame sequence, slot, depth and the specific before/after step."""
    if observed.get('item') != item or 'carrying' not in observed:
        return False
    resting = observed.get('state') == item and observed['carrying'] is None
    held = observed.get('state') == 'empty' and observed['carrying'] == item
    if stage in ('close', 'lift') and resting:
        return observed.get('gripped') is True
    if stage in ('lift', 'verify_lift', 'verify_held', 'lower', 'verify_support', 'release') and held:
        return observed.get('gripped') is True
    if stage in ('release', 'retreat') and resting:
        return observed.get('gripped') is False and observed.get('supported') is True
    return False


def execute_once(view, profile, cmd, site):
    stop = threading.Event()

    def permitted():
        return not stop.is_set() and view.exclusive() and site.permitted() is True

    def observe(sample, command):
        # last_stage is set synchronously before every controller call and stays
        # constant for its intermediate steps. None denotes the preflight.
        stage = cycle.last_stage
        _, box, anchor = view.measure(sample, allow_occlusion=stage is not None)
        check_pose(anchor, profile)
        # Do not manufacture independent observations from commanded values,
        # servo readback or the mere presence of a visual marker.
        observed = site.observe_target(dict(sample), deepcopy(command))
        if box is None:
            if not confirms_occlusion(stage, command['item'], observed):
                raise ValueError('occluded product not independently confirmed')
            return observed
        if observed.get('item') != box['type']:
            raise ValueError('independent observer disagrees with product marker')
        if observed.get('state') == box['type'] and observed.get('carrying') is None:
            check_pose(box, profile, 'box_')
        return observed

    if not permitted():
        raise RuntimeError('no independent live permit')
    controller = ArcShelfController(view.sdk, stop, ROBOT, profile, observe, permitted=permitted)
    cycle = OnboardCommandCycle(controller.run_stage)
    try:
        controller._rows({})
        view.inspect(profile)
        sample = view.latest()
        pick = dict(cmd, op='pick')
        obs = observe(sample, pick)
        if (not validate_target(pick, obs, dict(profile, sequence=sample['sequence']), 'verify_empty')
                or obs.get('gripped') is not False or obs.get('carrying') is not None
                or obs.get('path_clear') is not True or not permitted()
                or not 0 <= time.monotonic() - sample['received_at'] <= .5):
            raise RuntimeError('initial independent evidence not confirmed')
        approval(cmd)
        identity()
        if not permitted():
            raise RuntimeError('live permission withdrawn')
        view.inspect(profile)
        for op in ('pick', 'place'):
            sample = dict(view.latest(), latest_frame=view.latest, cancelled=stop.is_set)
            ok, reason = cycle(dict(cmd, op=op), sample)
            if not ok:
                raise RuntimeError('%s at %s' % (reason, cycle.last_stage))
    finally:
        stop.set()


def run(args):
    identity()
    lens = robotcfg.read_json(benchgrip.PROFILE / 'camera_calib.json')
    cfg, model, _ = benchgrip.bench_config(lens)
    camera = lens['camera']
    if (lens['capture_size'] != [1280, 720] or camera.get('sensor_id') != 0 or
            camera.get('capture_width') != 1280 or camera.get('capture_height') != 720 or
            camera.get('flip') != 0):
        raise ValueError('camera does not match physical-2 bench configuration')
    records = teach_shelf.history(ROBOT)
    digest = fingerprint(cfg, lens, records)
    if args.execute:
        profile, cmd = load_target(ShelfLayout(cfg), args.slot_id, args.id, records, digest)
        site = importlib.import_module('agv_bench_site_02')
        if not all(callable(getattr(site, key, None)) for key in ('permitted', 'observe_target')):
            raise RuntimeError('missing site permit or observer')
    with teach_shelf.read_bus() as (sdk, exclusive):
        if teach_shelf.history(ROBOT) != records:
            raise RuntimeError('teaching history changed during startup')
        with closing(hw.GstCamera(dict(sensor_id=0, width=1280, height=720,
                                       capture_width=1280, capture_height=720, flip=0,
                                       lock_exposure=False))) as cam:
            view = LiveView(cam, SerializedSDK(sdk), exclusive, cfg, model, args.id, args.slot_id)
            if args.execute:
                execute_once(view, profile, cmd, site)
                return dict(robot=ROBOT, observed_pick_and_return=True, target=cmd)
            return dict(view.inspect(), robot=ROBOT, calibration_sha256=digest,
                        physical_grip_verified=False, motion_requested=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--inspect', action='store_true')
    mode.add_argument('--execute', action='store_true')
    parser.add_argument('--id', type=int, choices=range(30, 34), required=True)
    parser.add_argument('--slot-id', type=int, choices=range(1, 25))
    args = parser.parse_args(argv)
    if args.execute and args.slot_id is None:
        parser.error('--execute requires --slot-id')
    try:
        print(json.dumps(run(args), ensure_ascii=False, allow_nan=False, indent=2))
    except (Exception, KeyboardInterrupt) as exc:
        print('BLOCKED: %s' % exc, file=sys.stderr)
        if args.execute:
            print('Check physical stop and load. The last goal may remain active. No retry.',
                  file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
