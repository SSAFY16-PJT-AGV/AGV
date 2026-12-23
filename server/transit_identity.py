"""One explicit physical identity per supervised TeamServe session."""


def transit_robot(slot):
    if slot not in ('01', '02'):
        raise ValueError('expected transit slot 01 or 02')
    return 'physical-' + slot[-1]


def check_binding(config, slot):
    robot = transit_robot(slot)
    if not isinstance(config, dict):
        raise ValueError('invalid transit session')
    # Legacy sessions were exclusively physical-1. Never infer slot 02 from a file.
    if slot == '01' and 'slot' not in config and 'robot_id' not in config:
        return
    if config.get('slot') != slot or config.get('robot_id') != robot:
        raise ValueError(f'TeamServe session must be bound to slot {slot} ({robot})')


def check_acl(folder, slot):
    robot = transit_robot(slot)
    acl = []
    for user, read, write in [('server', 'read', 'write'), ('receiver', 'write', 'read')]:
        acl.append('user ' + user)
        for access, channels in [(read, ('state', 'event', 'obs', 'conn')), (write, ('order', 'hold'))]:
            acl.extend(f'topic {access} agv/{robot}/{channel}' for channel in channels)
    if (folder / 'transit.acl').read_text('utf-8-sig').strip().splitlines() != acl:
        raise ValueError(f'expected a TeamServe ACL for {robot}')
