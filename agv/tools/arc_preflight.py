"""Read-only checks for a deployed arm. Never publish state or execute orders."""
import argparse
import json
import os
import threading
import uuid

from .. import robotcfg
from ..link.mqtt import settings_from
from ..perception.shelf import ShelfLayout, load_config
from .teach_shelf import history


def inspect_view(camera, detect):
    """Discard exposure warmup and report marker IDs persistent across four frames."""
    views = []
    try:
        for index in range(90):
            image = camera.read()
            if image is None:
                raise RuntimeError('camera frame unavailable')
            if index in (59, 69, 79, 89):
                views.append({m.id for m in detect(image, params={'max_bit_err': 0})})
    finally:
        camera.close()
    return sorted(set.intersection(*views))


def check_subscription(client, robot, settings, timeout=6.0):
    """Temporary, clean MQTT session with no will, publications or order handler."""
    done = threading.Event()
    state = {'mid': None, 'accepted': False}

    def connected(c, userdata, flags, rc):
        if rc == 0:
            status, state['mid'] = c.subscribe('agv/%s/order' % robot, qos=1)
            if status == 0:
                return
        done.set()

    def subscribed(c, userdata, mid, qos):
        if state['mid'] == mid:
            state['accepted'] = list(qos) == [1]
            done.set()

    if settings.get('tls_ca'):
        client.tls_set(ca_certs=settings['tls_ca'])
    elif settings.get('password'):
        raise ValueError('MQTT_TLS_CA required for password authentication')
    if settings.get('username'):
        client.username_pw_set(settings['username'], settings.get('password'))
    client.on_connect, client.on_subscribe = connected, subscribed
    client.connect_async(settings['host'], settings['port'], keepalive=10)
    try:
        client.loop_start()
        return done.wait(timeout) and state['accepted']
    finally:
        client.disconnect()
        client.loop_stop()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--robot', required=True, type=robotcfg.check_id)
    parser.add_argument('--shelf', required=True)
    parser.add_argument('--camera', action='store_true')
    parser.add_argument('--mqtt', action='store_true')
    args = parser.parse_args(argv)
    layout = ShelfLayout(load_config(robot=args.robot))
    if args.shelf not in layout.shelves:
        parser.error('unknown shelf')
    poses = {r['slot']: r['ticks']['1'] for r in history(args.robot)
             if r['shelf'] == args.shelf and r['action'] == 'grasp'}
    result = dict(robot=args.robot, shelf=args.shelf, pan_by_slot=poses,
                  topic='agv/%s/order' % args.robot, motion_enabled=False)
    problems = []
    if set(poses) != set(range(1, layout.n + 1)):
        problems.append('missing_grasp')
    if args.mqtt:
        if not os.environ.get('MQTT_HOST'):
            problems.append('missing_MQTT_HOST')
        else:
            import paho.mqtt.client as mqtt
            client = mqtt.Client(client_id='probe-' + uuid.uuid4().hex[:16], clean_session=True)
            result['subscribed'] = check_subscription(client, args.robot, settings_from())
            if not result['subscribed']:
                problems.append('no_subscription')
    if args.camera:
        from ..hw import GstCamera
        from ..perception.aruco import detect
        cam = GstCamera(dict(width=1280, height=720, lock_exposure=False))
        ids = inspect_view(cam, detect)
        result['stable_ids'] = ids
        if not set(ids).intersection(layout.shelves[args.shelf]):
            problems.append('shelf_marker_not_seen')
        if not set(ids).intersection(layout.objects):
            problems.append('object_marker_not_seen')
    print(json.dumps(dict(result, problems=problems), sort_keys=True))
    return 1 if problems else 0


if __name__ == '__main__':
    raise SystemExit(main())
