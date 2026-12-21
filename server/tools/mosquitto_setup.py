"""Generate dedicated TLS and ACL files for the team's live MQTT contract."""
from pathlib import Path
import os
import secrets
import shutil
import subprocess


ROBOT_REPORTS = ('state', 'conn', 'event', 'task', 'shelf')


def controller_topics(robots, shelves):
    topics = ['read agv/+/state', 'read agv/+/conn', 'read vision/markers/N02']
    for robot in robots:
        prefix = 'agv/' + robot + '/'
        topics.extend('read ' + prefix + kind for kind in ('event', 'task', 'shelf'))
        topics.append('write ' + prefix + 'order')
    topics.extend('read vision/shelf/' + shelf for shelf in shelves)
    return topics


def robot_topics(robot):
    prefix = 'agv/' + robot + '/'
    return ['read ' + prefix + 'order', *('write ' + prefix + kind for kind in ROBOT_REPORTS)]


def camera_topics(shelves):
    topics = ['write vision/shelf/' + shelf for shelf in shelves]
    if 'N02' in shelves:
        topics.append('write vision/markers/N02')
    return topics


def mqtt_env(host, port, role, password, cert):
    return {'MQTT_HOST': host, 'MQTT_PORT': str(port), 'MQTT_USERNAME': role,
            'MQTT_PASSWORD': password, 'MQTT_TLS_CA': str(cert)}


def prepare_broker_files(folder, *, executable, openssl, host, port, permissions, days, log_path,
                         verbose=False):
    """Create fresh credentials and files in a caller-owned directory."""
    executable = Path(executable).resolve(strict=True)
    password_tool = executable.with_name('mosquitto_passwd.exe' if executable.suffix == '.exe' else 'mosquitto_passwd')
    if not password_tool.is_file():
        raise ValueError('the Mosquitto password tool must be alongside the broker')
    openssl = str(Path(openssl).resolve(strict=True)) if openssl else shutil.which('openssl')
    if not openssl:
        raise ValueError('OpenSSL is required for the TLS broker')
    folder = Path(folder).resolve()
    cert, key, password_file, acl, config = (folder / name for name in
                                             ('broker.crt', 'broker.key', 'users.txt', 'acl.txt', 'mosquitto.conf'))
    password_by_role = {role: secrets.token_urlsafe(32) for role in permissions}
    with os.fdopen(os.open(password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'w', encoding='ascii') as output:
        output.write(''.join(role + ':' + password + '\n' for role, password in password_by_role.items()))
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    try:
        subprocess.run([str(password_tool), '-U', str(password_file)], check=True, timeout=20,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
    except BaseException:
        password_file.unlink(missing_ok=True)
        raise
    subprocess.run([openssl, 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', str(days),
                    '-subj', '/CN=agv-live-mqtt-broker', '-addext', 'subjectAltName=IP:' + host,
                    '-keyout', str(key), '-out', str(cert)], check=True, timeout=30,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
    rules = []
    for role, topics in permissions.items():
        rules.append('user ' + role)
        rules.extend('topic ' + topic for topic in topics)
    acl.write_text('\n'.join(rules) + '\n', encoding='ascii')
    log_types = ['log_type all'] if verbose else ['log_type error', 'log_type warning', 'log_type notice']
    config.write_text('\n'.join([
        f'listener {port} {host}', 'allow_anonymous false', 'persistence false',
        'password_file ' + password_file.as_posix(), 'acl_file ' + acl.as_posix(),
        'certfile ' + cert.as_posix(), 'keyfile ' + key.as_posix(), *log_types,
        'log_dest file ' + Path(log_path).resolve().as_posix(), '',
    ]), encoding='utf-8')
    return config, cert, password_by_role
