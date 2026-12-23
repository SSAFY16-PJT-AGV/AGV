"""No tolerances or camera poses are assumed for uncommissioned hardware."""
import math


def _number(v):
    return type(v) in (float, int) and math.isfinite(v)


def validate_target(cmd, observation, calibration, stage=None):
    """Compare the same shelf target across frames, including after cargo changes.

    The reference point stays fixed. State and carrying must be observed anew.
    The command cycle also requires independent lift/release confirmation.
    """
    if not all(isinstance(x, dict) for x in (cmd, observation, calibration)):
        return False
    o, c = observation, calibration
    try:
        if (c['measured'] is not True or o['depth_confirmed'] is not True or
                not c['camera_pose'] or c['camera_pose'] != o['camera_pose'] or
                type(o['sequence']) is not int or type(c['sequence']) is not int or
                o['sequence'] != c['sequence'] or o['sequence'] < 1):
            return False
        for key in ('shelf', 'slot', 'slot_id', 'item'):
            if cmd[key] != o[key] or type(cmd[key]) is not type(o[key]):
                return False
        sid = cmd['slot_id']
        if (type(sid) is not int or not 1 <= sid <= 24 or type(cmd['slot']) is not int or
                cmd['shelf'] != 'N%02d' % ((sid - 1) // 4 + 1) or cmd['slot'] != (sid - 1) % 4 + 1 or
                not isinstance(cmd['item'], str) or cmd['item'] in ('', 'empty', 'unknown')):
            return False
        mm, deg = c['tolerance_mm'], c['tolerance_deg']
        a, b = cmd['center_mm'], o['center_mm']
        if (not all(isinstance(v, (list, tuple)) and len(v) == 3 for v in (a, b)) or
                not all(_number(v) for v in list(a) + list(b) + [mm, deg, o['yaw_deg'], cmd['yaw_deg']]) or
                mm <= 0 or deg <= 0 or sum((x - y)**2 for x, y in zip(a, b)) > mm**2 or
                abs((o['yaw_deg'] - cmd['yaw_deg'] + 180) % 360 - 180) > deg):
            return False
        if cmd['op'] == 'pick':
            if stage in ('lift', 'lift_progress', 'verify_lift'):
                # Contact can precede separation. Only the intermediate frames
                # may show either side of the transfer, always at this slot.
                on_shelf = o['state'] == cmd['item'] and o['carrying'] is None
                held = o['state'] == 'empty' and o['carrying'] == cmd['item']
                if 'supported' in o and o['supported'] is not on_shelf:
                    return False
                return (on_shelf and stage != 'verify_lift') or (held and stage != 'lift')
            return o['state'] == cmd['item']
        if cmd['op'] == 'place' and stage in ('retreat', 'verify_release'):
            return o['state'] == cmd['item'] and o['carrying'] is None
        return cmd['op'] == 'place' and o['state'] == 'empty' and o['carrying'] == cmd['item']
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
