"""One empty N06 -> N03 trip. Python 3.6, no device or network access.

Call assert_order(ctl) after every ctl.step() and before applying motor output.
Set ctl.station_session to the PC TeamServe session before the first call to
also bind the order ID. ctl.session identifies the robot, not the PC.
On any exception, stop independently. This check does not operate the motors.
"""
import re


def _station_check(ctl):
    link, book, nav, runner = ctl.link, ctl.book, ctl.nav, ctl.runner
    session = getattr(ctl, 'station_session', None)
    entry = nav.confirmed_start_edge
    identity = (ctl.session, session, entry)
    previous, digest, phase = getattr(ctl, '_station_guard', (identity, None, 'waiting'))
    if (previous != identity or phase == 'failed' or entry not in ('E6', 'E7~r') or
            (session is not None and not re.fullmatch('[0-9a-f]{16}', session))):
        raise ValueError('station session changed or unavailable')
    if (link.robot_id != 'physical-2' or link.connected is not True or link.hold_ready is not True
            or getattr(link, 'disconnect_pending', lambda: False)()
            or ctl._strict_disconnect_latched or ctl._route_hold
            or ctl.error is not None or ctl.rejected is not None or runner.finished
            or not ctl._confirmed_start or ctl.start_node != 'N06' or runner.ex is not nav
            or nav._controller is not ctl or not runner._record_turns
            or not ctl._observe_route or ctl.resume_after_reconnect
            or ctl.tasks is not None or ctl._task is not None or ctl._order_task
            or book.map_ref != 'mat_ssafy_v3@v0' or nav.spur is not None):
        raise ValueError('physical-2 empty-trip receiver not ready')

    order = book.current
    if order is None:
        if (phase != 'waiting' or ctl.n_orders != 0 or book.seen or not book.finished
                or not nav.confirmed_start_pending or ctl.here() != 'N06'):
            raise ValueError('unconfirmed N06 wait or lost order')
        ctl._station_guard = (identity, None, 'waiting')
        return None

    # Revalidate the actual committed envelope, including its digest. A QoS 1
    # repeat of this exact payload does not count as another accepted order.
    decision = book.check(order)
    oid = order['order_id']
    key = (oid, 1)
    path = ['N06', 'J06', 'J07', 'N03']
    if (not re.fullmatch('[0-9a-f]{16}-transit', oid)
            or (session is not None and oid != session + '-transit')
            or order['seq'] != 1 or order['nodes'] != path or order['released_until'] != 'N03'
            or order['action_at_end'] != {'type': 'none'} or ctl.n_orders != 1
            or decision.kind != 'duplicate' or decision.digest != book.current_digest
            or book.seen != {key: decision.digest} or book.done_ids
            or (digest is not None and decision.digest != digest)
            or book.segment_start_i != 0 or book.release_i != 3 or not book.at_final_release
            or nav.confirmed_start_pending or nav.route != path or nav.final != 'N03'
            or nav.target != 'N03' or nav.allowed != {'E7', 'E8', 'E9'}
            or not nav.hold_at_end or runner.route_observations is None):
        raise ValueError('expected one complete empty N06-J06-J07-N03 release')

    if runner.state == 'pivot':
        if (entry != 'E7~r' or phase not in ('waiting', 'pivot') or book.finished
                or runner._piv.get('kind') != 'uturn' or runner._piv.get('side') != 'left'
                or nav._uturn != {'came': 'E7~r', 'node': 'N06', 'edge': 'E7'}):
            raise ValueError('expected one left U-turn from eastbound N06')
        phase = 'pivot'
    elif runner.state == 'follow':
        initial = 'waiting' if entry == 'E6' else 'pivot'
        if phase not in (initial, 'follow') or book.finished or nav._uturn is not None:
            raise ValueError('unexpected N03 departure')
        if phase == 'waiting':
            where = nav.where() or {}
            if (where.get('last_node') != 'N06' or where.get('edge') != 'E7'
                    or where.get('next_node') != 'J06' or where.get('dir') != 'fwd'
                    or where.get('known') is not True or nav.n_obs or runner.odo != 0.):
                raise ValueError('expected westbound N06 mainline departure')
        phase = 'follow'
    elif runner.state == 'hold':
        if (phase not in ('follow', 'stopped') or runner.hold_reason != 'nav_hold'
                or not book.finished or ctl._stopped != {key} or ctl.here() != 'N03'
                or runner._sent != (0., 0.) or runner.last_cmd != (0., 0.)):
            raise ValueError('unexpected stop before N03')
        phase = 'stopped'
    else:
        raise ValueError('unexpected N03 runner state')
    ctl._station_guard = (identity, decision.digest, phase)
    return order


def assert_order(ctl):
    """Return None while waiting, else the validated order. Failures latch."""
    try:
        return _station_check(ctl)
    except (AttributeError, KeyError, TypeError, ValueError) as exc:
        ctl._station_guard = (None, None, 'failed')
        if isinstance(exc, ValueError):
            raise
        raise ValueError('incomplete receiver or order state') from exc
