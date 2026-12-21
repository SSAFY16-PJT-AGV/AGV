"""Virtual JETANK using the real robot MQTT and task stack with an isolated broker.

The existing mat simulator supplies the camera and wheel physics and the
warehouse simulator supplies the shelf camera and virtual arm. The central
server is the only MQTT order sender. This peer never opens real hardware.
"""
import argparse
import json
import math
from pathlib import Path
import re
import time

from agv.link import LinkController, MqttLink
from agv.nav import NavMap, Navigator
from sim.mat import task_demo
from sim.live_demo_network import isolated_mqtt_settings


START_POSES = {
    ('N01', 'E12'): (300, 868, 0),
    ('N07', 'E11'): (148, 380, 90),
    ('N02', 'E10'): (505, 148, 180),
}
PRODUCTS = {'milk', 'tissue', 'egg', 'juice'}
SHELVES = {'N%02d' % n for n in range(1, 7)}


def read_inventory(path):
    """Fixture uses shelf names and local slot numbers, just like task_demo."""
    data = json.loads(Path(path).read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict) or set(data) - SHELVES:
        raise ValueError('inventory must map known shelves to their local slots')
    out = {}
    for shelf, slots in data.items():
        if not isinstance(slots, dict):
            raise ValueError('inventory slots must be an object')
        if any(k not in ('1', '2', '3', '4') or not isinstance(v, str) or v not in PRODUCTS
               for k, v in slots.items()):
            raise ValueError('invalid local slot or product in virtual inventory')
        out[shelf] = {int(k): v for k, v in slots.items()}
    return out


def initial_navigation(raw, start, incoming_edge, start_pose=None):
    """For spur starts, actually drive and park offline before exposing IDLE."""
    navmap = NavMap(raw)
    if start not in navmap.nodes:
        raise ValueError('unknown virtual starting node')
    warmup = navmap.kind(start) == 'spur_end'
    if warmup:
        parent = navmap.spur_parent(start)
        if incoming_edge != 'E_' + start:
            raise ValueError('parked start needs its incoming spur edge')
        approaching = [e for e in navmap.edges_into(parent, 'f') if not navmap.edges[e]['spur']]
        if len(approaching) != 1:
            raise ValueError('ambiguous pre-parking approach for virtual start')
        entry = approaching[0]
    else:
        parent, entry = start, incoming_edge
        if entry not in navmap.edges or navmap.edges[entry]['to'] != parent or navmap.edges[entry]['spur']:
            raise ValueError('incoming edge must end at the initial mainline node')
    pose = start_pose or START_POSES.get((parent, entry))
    if pose is None:
        raise ValueError('this virtual starting edge needs --start-pose x,y,heading')
    nav = Navigator(navmap, start=parent, start_dir=navmap.dir(entry), stop_offset_mm=80, hold_at_end=True)
    if warmup:
        nav.set_route([parent, start])
    return nav, tuple(pose), warmup


def _check_isolation(port, robot_id):
    if type(port) is not int or not 1024 <= port <= 65535 or port in (1883, 8883):
        raise ValueError('an explicit isolated test port is required')
    if not isinstance(robot_id, str) or not re.fullmatch(r'physical-test-[A-Za-z0-9_.-]{1,36}', robot_id):
        raise ValueError('the virtual robot ID must start with physical-test-')


def run_peer(port, robot_id, start, incoming_edge, inventory, out, *, max_time=300.0,
             speed=3.0, seed=2, start_pose=None, stop_file=None, link_factory=MqttLink):
    """Run the virtual hardware under real Navigator, LinkController and TaskExecutor."""
    _check_isolation(port, robot_id)
    if not math.isfinite(max_time) or max_time <= 0 or not math.isfinite(speed) or not 0 < speed <= 10:
        raise ValueError('invalid virtual timing')
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    if any(out.iterdir()):
        raise ValueError('virtual robot requires a new, empty result directory')
    raw = json.loads(Path(task_demo.MAP).read_text(encoding='utf-8'))
    nav, pose, warmup = initial_navigation(raw, start, incoming_edge, start_pose)
    state = {'t': time.time(), 'pose': (pose[0], pose[1], math.radians(pose[2]))}
    stop_file = Path(stop_file) if stop_file else None
    link = link_factory(robot_id, '127.0.0.1', port)
    controller = None
    started_link = False
    wall_started, pace_wall, pace_sim = time.monotonic(), None, None
    seen_results = []
    saved_world = None

    with (out / 'mqtt.jsonl').open('w', encoding='utf-8') as log:
        def record(kind, payload):
            log.write(json.dumps({'kind': kind, 'received_at': time.time(), 'payload': payload},
                                 ensure_ascii=False, allow_nan=False) + '\n')
            log.flush()

        def note(message, **fields):
            record('note', dict(message=message, **fields))

        world, arm, tasks = task_demo.make_task_sim(state, inventory=inventory, seed=seed, log=note)
        # Real LinkController reports whether the configured arm can pick/place
        # via a callable grip_fn. FakeArm implements pick/place in start/poll,
        # so expose that capability on the virtual hardware adapter.
        arm.grip_fn = arm.start

        def export_world():
            nonlocal saved_world
            value = {'inventory': world.snapshot(), 'carrying': arm.holding}
            if value == saved_world:
                return
            pending = out / 'world.json.pending'
            pending.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')
            try:
                pending.replace(out / 'world.json')
            except PermissionError:
                # Windows may be reading the last complete snapshot. Retry on
                # the next simulator frame; never expose a partial JSON file.
                return
            saved_world = value

        def wrap(topic, method):
            original = getattr(link, method)
            def publish(payload, *args, **kwargs):
                result = original(payload, *args, **kwargs)
                record(topic, payload)
                if topic == 'task':
                    seen_results.append(payload)
                return result
            setattr(link, method, publish)

        for topic, method in (('state', 'publish_state'), ('event', 'publish_event'),
                              ('event', 'publish_event_once'), ('shelf', 'publish_shelf'),
                              ('task', 'publish_task')):
            if hasattr(link, method):
                wrap(topic, method)
        export_world()

        def on_step(runner, simulated_time):
            nonlocal controller, started_link, pace_wall, pace_sim
            if (stop_file is not None and stop_file.exists()) or time.monotonic() - wall_started >= max_time:
                runner.stop('peer_finished')
                return
            state['t'], state['pose'] = time.time(), runner.sim_truth
            if controller is None:
                if warmup:
                    if runner.state != 'hold':
                        return
                    if nav.at_node != start or runner.hold_reason != 'nav_hold':
                        runner.stop('virtual_preparking_failed')
                        return
                link.start()
                started_link = True
                if not link.wait_connected(5.0):
                    runner.stop('test_broker_unavailable')
                    return
                controller = LinkController(link, nav, raw, start_node=start, tasks=tasks,
                                            battery=lambda: 0.8, log=note)
                controller.attach(runner)
                pace_wall, pace_sim = time.monotonic(), simulated_time
                print('Virtual JETANK MQTT ready:', robot_id, start, flush=True)
            lag = pace_wall + (simulated_time - pace_sim) / speed - time.monotonic()
            if lag > 0:
                time.sleep(lag)
            state['t'] = time.time()
            current = controller.step(now=state['t'])
            export_world()
            if current['status'] == 'ERROR':
                record('virtual_error', current)
                runner.stop('virtual_controller_error')

        try:
            _, gt = task_demo.run_sim.run(task_demo.MAT, str(out), seed=seed,
                                          max_time_s=max_time * max(speed, 1) + 120,
                                          policy=nav, on_step=on_step, start_pose=pose,
                                          cfg_override=task_demo.CFG)
        finally:
            export_world()
            if started_link:
                link.stop()
        report = {'finish_reason': gt['finish_reason'], 'terminal_inventory': world.snapshot(),
                  'carrying': arm.holding, 'tasks': seen_results, 'virtual_pose': gt['final_pose']}
        (out / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, required=True)
    parser.add_argument('--broker-host', default='127.0.0.1')
    parser.add_argument('--broker-tls', action='store_true', help='use dedicated test MQTT TLS credentials from the environment')
    parser.add_argument('--robot-id', default='physical-test-1')
    parser.add_argument('--start', default='N07')
    parser.add_argument('--incoming-edge', default='E11')
    parser.add_argument('--start-pose', help='override virtual approach: x,y,heading (mm,mm,deg)')
    parser.add_argument('--inventory', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    parser.add_argument('--max-time', type=float, default=300)
    parser.add_argument('--speed', type=float, default=3,
                        help='virtual driving relative to wall time; MQTT and arm delays use wall time')
    parser.add_argument('--seed', type=int, default=2)
    parser.add_argument('--stop-file', type=Path)
    args = parser.parse_args()
    pose = tuple(float(v) for v in args.start_pose.split(',')) if args.start_pose else None
    if pose is not None and (len(pose) != 3 or not all(math.isfinite(v) for v in pose)):
        parser.error('start pose requires three finite numbers')
    try:
        connection = isolated_mqtt_settings(args.broker_host, tls=args.broker_tls)
    except ValueError as error:
        parser.error(str(error))

    def link_factory(robot_id, _default_host, port):
        return MqttLink(robot_id, port=port, **connection)

    report = run_peer(args.port, args.robot_id, args.start, args.incoming_edge,
                      read_inventory(args.inventory), args.out, max_time=args.max_time,
                      speed=args.speed, seed=args.seed, start_pose=pose, stop_file=args.stop_file,
                      link_factory=link_factory)
    print(json.dumps(report, ensure_ascii=False), flush=True)
    return 0 if report['finish_reason'] == 'peer_finished' else 1


if __name__ == '__main__':
    raise SystemExit(main())
