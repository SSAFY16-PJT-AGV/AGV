"""Read-only, per-viewer ultrasonic overlay for a single physical Jetson."""
import math
import os
import time

from server.live_twin import state_message
from server.map_tracking import robot_mapping
from server.ultrasonic_risk import risk_message


def _fresh(now, stamp):
    return type(stamp) in (int, float) and 0 <= stamp <= now < stamp + 1


class LiveRisk:
    def __init__(self, runtime, service, tracking):
        self.read = None
        if (os.getenv('AGV_RISK_PHYSICAL') != '1' or os.getenv('AGV_SIM_CONFIG')
                or os.getenv('AGV_LIVE_DEMO') == '1'
                or getattr(getattr(runtime, 'operation_logs', None), 'source', None) != 'live'
                or not callable(getattr(service, 'risk_observation', None))):
            return
        self.robot = os.getenv('AGV_JETSON_01', 'physical-1')
        try:
            if robot_mapping().get(self.robot) != 'AGV_01':
                return
        except ValueError:
            return
        self.tracking = tracking
        self.runtime = runtime
        if runtime.robots:
            if self.robot not in runtime.robots or runtime.twin.mapping.get(self.robot) != 'AGV_01':
                return
        elif tracking is None or tracking.mapping.get(self.robot) != 'AGV_01':
            return
        self.read = service.risk_observation
        # Never replay a measurement already present when this viewer connected.
        self.revision = (self.read(self.robot) or {}).get('revision', 0)
        self.next_send = 0

    def _pose(self, snapshot):
        runtime = self.runtime
        if runtime.robots:
            # _current checks MQTT generation, online state and session freshness.
            with runtime.lock:
                if not runtime.mqtt.ready:
                    return None
                state = runtime._current(self.robot)
                if not state or not _fresh(time.time(), state.get('ts')):
                    return None
                projected = state_message(self.robot, state, runtime.twin.mapping, runtime.twin.layout)
                return projected and projected['data']
        # Only use the pose accepted by this viewer's TrackingProjection.
        captured = self.tracking.sent.get('AGV_01')
        if not _fresh(time.time(), captured):
            return None
        return next((p for p in (snapshot or {}).get('robots', [])
                     if p.get('robot_id') == self.robot and p.get('agv_id') == 'AGV_01'
                     and p.get('source') in ('patch', 'node', 'pose')
                     and p.get('captured_at') == captured), None)

    def update(self, snapshot):
        if not self.read:
            return None
        sample = self.read(self.robot) or {}
        revision = sample.get('revision')
        if type(revision) is not int or revision <= self.revision:
            return None
        now = time.monotonic()
        distance = sample.get('distance')
        if (type(distance) not in (int, float) or not 2 <= distance < 199
                or not _fresh(now, sample.get('received_at'))):
            self.revision = revision
            return None
        pose = self._pose(snapshot)
        if pose and now < self.next_send:
            return None
        self.revision = revision
        if (pose and all(type(pose.get(k)) in (int, float) and math.isfinite(pose[k])
                         for k in ('x', 'y'))):
            yaw = pose.get('yaw')
            if yaw is None or type(yaw) in (int, float) and math.isfinite(yaw):
                message = risk_message('AGV_01', distance, dict(pose, yaw=yaw))
                message['schema_version'] = '1.0'
                message['data']['source'] = 'ultrasonic'
                self.next_send = now + .3
                return message
