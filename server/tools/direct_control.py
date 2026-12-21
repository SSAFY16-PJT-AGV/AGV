"""Start the real live control server against a directly reachable MQTT broker."""
import argparse
import json
import os
from pathlib import Path

from dotenv import dotenv_values
import uvicorn


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = ROOT / 'server/examples/live_replenishment.json'
PASSTHROUGH = ('MQTT_USERNAME', 'MQTT_PASSWORD', 'MQTT_TLS_CA',
               'AGV_OBSERVATION_API_TOKEN', 'AGV_TWIN_UNREAL_TOKEN')


def direct_environment(source, settings, *, host, port, config):
    if (not isinstance(host, str) or not host or any(c.isspace() for c in host)
            or '://' in host or '/' in host or '\\' in host):
        raise ValueError('specify the IP or DNS name of the existing MQTT broker')
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('invalid MQTT port')
    config = Path(config).resolve(strict=True)
    # The live runtime performs authoritative configuration and map validation.
    cfg = json.loads(config.read_text(encoding='utf-8-sig'))
    robots = cfg['robots']
    mapping = {spec['twin_id']: robot for robot, spec in robots.items()}
    env = {key: value for key, value in source.items()
           if not key.upper().startswith(('AGV_', 'MQTT_'))
           and not key.lower().endswith('_proxy')
           and key.lower() not in ('pythonpath', 'pythonhome')}
    env.update({'PYTHONUTF8': '1', 'PYTHON_DOTENV_DISABLED': '1',
                'MQTT_HOST': host, 'MQTT_PORT': str(port),
                'AGV_LIVE_CONFIG': str(config), 'AGV_MAP_TRACKING': '1',
                'AGV_N02_CAMERA': '1', 'NO_PROXY': '127.0.0.1,localhost'})
    for key in PASSTHROUGH:
        value = source.get(key, settings.get(key))
        if value is not None:
            env[key] = value
    # Keep the previous N02 view's robot names aligned with the live config.
    for index in (1, 2):
        fallback = 'physical-%d' % index
        if fallback in robots:
            fallback = 'physical-unused-live-%d' % index
        env['AGV_JETSON_0%d' % index] = mapping.get('AGV_0%d' % index, fallback)
    return env


def main(argv=None):
    dotenv_disabled = os.getenv('PYTHON_DOTENV_DISABLED', '').lower() in ('1', 'true', 'yes', 'on')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--settings', type=Path, help='explicit controller MQTT environment file')
    parser.add_argument('--mqtt-host')
    parser.add_argument('--mqtt-port', type=int)
    parser.add_argument('--config', type=Path)
    parser.add_argument('--web-port', type=int, default=8788)
    args = parser.parse_args(argv)
    if not 1 <= args.web_port <= 65535:
        parser.error('invalid web port')
    try:
        if args.settings:
            settings = dotenv_values(args.settings.resolve(strict=True), interpolate=False)
            source = {**os.environ, **{key: value for key, value in settings.items()
                                      if value is not None and key.startswith(('MQTT_', 'AGV_'))}}
        else:
            settings = {} if dotenv_disabled else dotenv_values(ROOT / '.env', interpolate=False)
            source = os.environ
        host = args.mqtt_host or source.get('MQTT_HOST', settings.get('MQTT_HOST'))
        port = args.mqtt_port if args.mqtt_port is not None else int(source.get('MQTT_PORT', settings.get('MQTT_PORT') or '1883'))
        config = args.config or source.get('AGV_LIVE_CONFIG', settings.get('AGV_LIVE_CONFIG') or str(DEFAULT_CONFIG))
        env = direct_environment(source, settings, host=host, port=port, config=config)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print('MQTT 브로커 직접 접속 · {}:{}'.format(host, port), flush=True)
    print(f'관제 웹 · http://127.0.0.1:{args.web_port}/control/', flush=True)
    original = dict(os.environ)
    os.environ.clear()
    os.environ.update(env)
    try:
        uvicorn.run('server.main:app', host='127.0.0.1', port=args.web_port,
                    workers=1, proxy_headers=False)
    except KeyboardInterrupt:
        return 130
    finally:
        os.environ.clear()
        os.environ.update(original)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
