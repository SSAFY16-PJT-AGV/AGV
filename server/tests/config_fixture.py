"""Parser for historical protocol regression data only."""
import os
import json
from pathlib import Path


def load_sim_runtime():
    """Load explicitly configured isolated simulation; no connection occurs here."""
    config_path = os.environ.get('AGV_SIM_CONFIG')
    if not config_path:
        return None
    token = os.environ.get('AGV_SIM_API_TOKEN', '')
    if not (32 <= len(token) <= 512 and all(33 <= ord(c) <= 126 for c in token)):
        raise ValueError('simulation API token must be 32 to 512 printable ASCII characters')
    path = Path(config_path).resolve()
    raw = path.read_bytes()
    if len(raw) > 1024 * 1024:
        raise ValueError('simulation configuration is too large')
    def pairs(items):
        data = {}
        for key, value in items:
            if key in data:
                raise ValueError('duplicate simulation configuration field')
            data[key] = value
        return data
    config = json.loads(raw.decode('utf-8'), object_pairs_hook=pairs)
    required = {'database', 'map_file', 'robots', 'mqtt_port', 'mqtt_client_id'}
    if (not isinstance(config, dict) or not required.issubset(config)
            or set(config) - required - {'field_simulation', 'command_observations', 'investigation_notes'}
            or type(config.get('field_simulation', False)) is not bool
            or type(config.get('command_observations', False)) is not bool
            or type(config.get('investigation_notes', False)) is not bool
            or (config.get('command_observations', False) and not config.get('field_simulation', False))):
        raise ValueError('invalid simulation configuration fields')
    for key in ('database', 'map_file'):
        if not isinstance(config[key], str) or not config[key].strip() or config[key] == ':memory:':
            raise ValueError('invalid simulation file path')
    db_path = (path.parent / config['database']).resolve()
    map_path = (path.parent / config['map_file']).resolve()
    map_raw = map_path.read_bytes()
    if len(map_raw) > 4 * 1024 * 1024:
        raise ValueError('simulation map is too large')
    map_data = json.loads(map_raw.decode('utf-8'), object_pairs_hook=pairs)
    from server.sim_runtime import SimRuntime
    options = {}
    if config.get('field_simulation', False):
        options['field_simulation'] = True
    if config.get('command_observations', False):
        options['command_observations'] = True
    if config.get('investigation_notes', False):
        options['investigation_notes'] = True
    runtime = SimRuntime(db_path, map_data, config['robots'], port=config['mqtt_port'],
                         client_id=config['mqtt_client_id'], **options)
    return runtime, token
