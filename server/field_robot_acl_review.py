"""Compare declared robot permissions with a narrow, offline proposal.

This is not an MQTT authorization implementation. It neither reads nor changes
broker configuration and cannot determine the effective permissions of a user.
"""
import argparse
import json
import re
import sys
from pathlib import Path


_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,127}\Z', re.ASCII)
_TOPIC = re.compile(r'[A-Za-z0-9_./+$#-]{1,512}\Z', re.ASCII)
_MAX_MANIFEST_BYTES = 256 * 1024


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate JSON key')
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError('invalid JSON constant')


def review_robot_acl(manifest, *, isolated_reconciliation=False, live_inventory=False):
    """Return discrepancies in declared robot grants against the proposal.

    Fields are intentionally strict. A match proves only that the supplied
    declaration matches these example topic rules, not what a broker enforces.
    """
    if (type(isolated_reconciliation) is not bool or type(live_inventory) is not bool
            or isolated_reconciliation and live_inventory):
        raise ValueError('select at most one explicit robot topic profile')
    if not isinstance(manifest, dict) or set(manifest) != {'robots'}:
        raise ValueError('invalid manifest')
    robots = manifest['robots']
    if not isinstance(robots, list) or not 1 <= len(robots) <= 128:
        raise ValueError('invalid robot list')

    identifiers, principals, issues = set(), set(), []
    for robot in robots:
        if not isinstance(robot, dict) or set(robot) != {'robot_id', 'principal', 'publish', 'subscribe'}:
            raise ValueError('invalid robot entry')
        robot_id, principal = robot['robot_id'], robot['principal']
        if (not isinstance(robot_id, str) or not _IDENTIFIER.fullmatch(robot_id)
                or not isinstance(principal, str) or not _IDENTIFIER.fullmatch(principal)):
            raise ValueError('invalid identifier')
        if robot_id in identifiers or principal in principals:
            raise ValueError('robot IDs and principals must be unique')
        identifiers.add(robot_id)
        principals.add(principal)
        reports = ('state', 'event', 'conn', 'task', 'shelf') if live_inventory else ('state', 'event', 'conn')
        expected = {'publish': {'agv/{}/{}'.format(robot_id, suffix) for suffix in reports},
                    'subscribe': {'agv/{}/order'.format(robot_id)}}
        if isolated_reconciliation:
            expected['publish'].add('agv/{}/reconcile/response'.format(robot_id))
            expected['subscribe'].update('agv/{}/reconcile/{}'.format(robot_id, suffix)
                                         for suffix in ('request', 'commit'))
        for direction in ('publish', 'subscribe'):
            topics = robot[direction]
            if (not isinstance(topics, list) or len(topics) > 128
                    or any(not isinstance(topic, str) or not _TOPIC.fullmatch(topic) for topic in topics)
                    or len(topics) != len(set(topics))):
                raise ValueError('invalid topic list')
            actual = set(topics)
            for problem, difference in (('missing', expected[direction] - actual),
                                        ('unexpected', actual - expected[direction])):
                issues.extend({'robot_id': robot_id, 'direction': direction, 'problem': problem,
                               'topic': topic} for topic in sorted(difference))
    return issues


def main(argv=None):
    parser = argparse.ArgumentParser(description='Offline comparison of a proposed robot topic matrix')
    profiles = parser.add_mutually_exclusive_group()
    profiles.add_argument('--isolated-reconciliation', action='store_true',
                          help='include opt-in isolated team reconciliation topics')
    profiles.add_argument('--live-inventory', action='store_true', help='include live task and shelf report topics')
    parser.add_argument('manifest', help='path to a JSON proposal (no credentials)')
    args = parser.parse_args(argv)
    try:
        with Path(args.manifest).open('rb') as source:
            data = source.read(_MAX_MANIFEST_BYTES + 1)
        if len(data) > _MAX_MANIFEST_BYTES:
            raise ValueError('manifest too large')
        manifest = json.loads(data.decode('utf-8'), object_pairs_hook=_unique_pairs,
                              parse_constant=_reject_constant)
        issues = review_robot_acl(manifest, isolated_reconciliation=args.isolated_reconciliation,
                                  live_inventory=args.live_inventory)
    except (OSError, UnicodeError, ValueError, RecursionError):
        print(json.dumps({'error': 'invalid proposal'}), file=sys.stderr)
        return 2
    profile = 'baseline'
    if args.isolated_reconciliation:
        profile = 'isolated_reconciliation_v1'
    elif args.live_inventory:
        profile = 'live_inventory_v1'
    print(json.dumps({'scope': 'offline_proposal_only', 'profile': profile,
                      'matches_proposal': not issues,
                      'issues': issues}, ensure_ascii=True))
    return 1 if issues else 0


if __name__ == '__main__':
    raise SystemExit(main())
