"""Test-owned Mosquitto with authenticated role-specific MQTT permissions."""
from pathlib import Path
import socket
import ssl
import subprocess
import tempfile
import time

from server.tools.twin_multi_test import stop_process
from server.tools.mosquitto_setup import (camera_topics, controller_topics, mqtt_env,
                                          prepare_broker_files, robot_topics)


def start_mosquitto(stack, out, *, executable, openssl, host, port, robot, shelves):
    executable = Path(executable).resolve(strict=True)
    folder = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix='mqtt-tls-', dir=out)))
    creationflags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    permissions = {'controller': controller_topics([robot], shelves), 'robot': robot_topics(robot),
                   'camera': [*camera_topics(shelves), 'read agv/' + robot + '/order']}
    config, cert, password_by_role = prepare_broker_files(
        folder, executable=executable, openssl=openssl, host=host, port=port, permissions=permissions,
        days=1, log_path=out / 'broker.log', verbose=True)
    log = stack.enter_context((out / 'broker-process.log').open('w', encoding='utf-8'))
    process = subprocess.Popen([str(executable), '-c', str(config)], stdout=log, stderr=log,
                               cwd=executable.parent, creationflags=creationflags)
    stack.callback(stop_process, process)
    context = ssl.create_default_context(cafile=str(cert))
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError('isolated Mosquitto exited before starting')
        try:
            with socket.create_connection((host, port), timeout=0.5) as connection:
                with context.wrap_socket(connection, server_hostname=host):
                    break
        except (OSError, ssl.SSLError):
            pass
        time.sleep(0.05)
    else:
        raise TimeoutError('isolated Mosquitto listener was not confirmed')
    return process, {role: mqtt_env(host, port, role, password, cert)
                     for role, password in password_by_role.items()}
