"""Carry-to-shelf route planning with an explicitly supplied motion controller.

Importing or planning does not open hardware.  The mover must own the servo bus,
wait for the axis to settle and return its measured position. Axis 4 is never
commanded. The route itself is not proof of collision clearance.
"""
import json


AXES = ('1', '2', '3', '5')
SPEED = 150


def _ticks(ticks, axes):
    if not isinstance(ticks, dict):
        raise ValueError('missing tick positions')
    values = {}
    for axis in axes:
        value = ticks.get(axis)
        if type(value) is not int or not 0 <= value <= 1023:
            raise ValueError('invalid position for axis ' + axis)
        values[axis] = value
    return values


def plan(carry, shelves, shelf, slot, direction):
    """Return recorded endpoints and ordered single-axis commands, no hardware I/O."""
    if (not isinstance(carry, dict) or carry.get('format') != 'carry_pose.v1' or
            not isinstance(shelves, dict) or shelves.get('format') != 'arc_shelf.v1' or
            carry.get('robot') != 'physical-1' or shelves.get('robot') != carry['robot']):
        raise ValueError('incompatible robot pose files')
    if direction not in ('to_grasp', 'to_carry') or type(slot) is not int:
        raise ValueError('invalid direction or slot')
    c = _ticks(carry.get('ticks'), AXES)
    if carry['ticks'].get('4') is not None:
        raise ValueError('carry gripper position must be unspecified')
    records = shelves.get('records')
    if not isinstance(records, list):
        raise ValueError('missing shelf records')
    matches = [r for r in records if isinstance(r, dict) and
               r.get('shelf') == shelf and r.get('slot') == slot and
               r.get('action') == 'grasp']
    if not matches:
        raise ValueError('no taught grasp for shelf and slot')
    g = _ticks(matches[-1].get('ticks'), AXES)
    axes = ('5', '1', '2', '3') if direction == 'to_grasp' else ('3', '2', '1', '5')
    origin, target = (c, g) if direction == 'to_grasp' else (g, c)
    steps = [{'axis': int(k), 'target': target[k], 'speed': SPEED} for k in axes]
    return {'robot': carry['robot'], 'shelf': shelf, 'slot': slot,
            'direction': direction, 'start': origin, 'end': target,
            'steps': steps}


def load_plan(carry_path, shelf_path, shelf, slot, direction):
    with open(carry_path, encoding='utf-8') as f:
        carry = json.load(f)
    with open(shelf_path, encoding='utf-8') as f:
        shelves = json.load(f)
    return plan(carry, shelves, shelf, slot, direction)


def execute(route, read_positions, move_axis, permitted, enabled=False, tolerance=8,
            camera_clearance=None):
    """Run via an explicitly supplied bus owner; stop if permission or feedback fails.

    read_positions() returns {'1': tick, '2': tick, '3': tick, '5': tick}.
    move_axis(axis, target, speed) blocks until settled and returns measured tick.
    camera_clearance(position, direction) must explicitly approve the measured
    camera position before rotating axis 1. The mover must monitor permission,
    faults and camera clearance throughout movement and own stop/hold behavior.
    The caller checks physical clearance independently.
    """
    if enabled is not True:
        raise RuntimeError('execution is disabled')
    if (not all(callable(f) for f in (read_positions, move_axis, permitted, camera_clearance)) or
            type(tolerance) is not int or not 0 <= tolerance <= 8):
        raise ValueError('invalid executor or tolerance')
    direction = route.get('direction')
    order = (5, 1, 2, 3) if direction == 'to_grasp' else (3, 2, 1, 5)
    if direction not in ('to_grasp', 'to_carry'):
        raise ValueError('invalid route')
    start = _ticks(route.get('start'), AXES)
    end = _ticks(route.get('end'), AXES)
    expected = [{'axis': i, 'target': end[str(i)], 'speed': SPEED} for i in order]
    if route.get('steps') != expected:
        raise ValueError('invalid route steps')
    if permitted() is not True:
        raise RuntimeError('motion not permitted')
    current = _ticks(read_positions(), AXES)
    if any(abs(current[k] - start[k]) > tolerance for k in AXES):
        raise RuntimeError('current pose does not match route start')
    results = []
    for step in expected:
        if permitted() is not True:
            raise RuntimeError('motion permit withdrawn')
        if step['axis'] == 1:
            camera = _ticks(read_positions(), AXES)['5']
            if camera_clearance(camera, direction) is not True:
                raise RuntimeError('camera clearance not confirmed')
        observed = move_axis(step['axis'], step['target'], step['speed'])
        if (type(observed) is not int or not 0 <= observed <= 1023 or
                abs(observed - step['target']) > tolerance):
            raise RuntimeError('axis did not reach its target')
        results.append({'axis': step['axis'], 'target': step['target'],
                        'position': observed})
    return results


def main():
    """Print a route for review; this entry point never moves hardware."""
    import argparse
    parser = argparse.ArgumentParser(description='Print a carry/grasp route (no hardware I/O).')
    parser.add_argument('--carry', required=True)
    parser.add_argument('--shelves', required=True)
    parser.add_argument('--shelf', required=True)
    parser.add_argument('--slot', required=True, type=int)
    parser.add_argument('--direction', required=True, choices=('to_grasp', 'to_carry'))
    args = parser.parse_args()
    print(json.dumps(load_plan(args.carry, args.shelves, args.shelf, args.slot,
                               args.direction), indent=2, sort_keys=True))


if __name__ == '__main__':
    main()
