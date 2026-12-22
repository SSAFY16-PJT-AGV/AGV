"""Local subprocess lifecycle and HTTP helpers."""
import json
import socket
import subprocess
import sys
import time
from urllib.error import URLError

from server.tools.twin_multi_test import HTTP, ROOT, stop_process


def _port(host='127.0.0.1'):
    with socket.socket() as sock:
        sock.bind((host, 0))
        return sock.getsockname()[1]


def _write(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False) + '\n', encoding='utf-8')


def _get(url):
    with HTTP.open(url, timeout=3) as response:
        return json.load(response)


def _start(stack, args, env, log_path):
    log = stack.enter_context(log_path.open('w', encoding='utf-8'))
    process = subprocess.Popen([getattr(sys, '_base_executable', sys.executable), *args],
                               cwd=ROOT, env=env, stdout=log, stderr=log,
                               creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    stack.callback(stop_process, process)
    return process


def _wait(predicate, processes, timeout, description):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        for name, process in processes.items():
            if process.poll() is not None:
                raise RuntimeError('{} exited ({}) while waiting for {}'.format(name, process.returncode, description))
        try:
            result = predicate()
            if result:
                return result
        except (OSError, ValueError, URLError):
            pass
        time.sleep(0.1)
    raise TimeoutError('timed out: ' + description)
