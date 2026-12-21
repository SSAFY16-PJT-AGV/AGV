"""Find a Pi camera runtime, optionally creating a separate, user-owned venv."""
from pathlib import Path
import subprocess
import sys


def usable(python):
    if not python.is_file():
        return False
    try:
        result = subprocess.run([str(python), '-B', '-c',
                                 'import cv2, numpy; print(cv2.__version__, numpy.__version__)'],
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as error:
        print(str(python), error, flush=True)
        return False
    if not result.returncode:
        print('N02 OpenCV / NumPy:', result.stdout.decode('utf-8', 'replace').strip(), flush=True)
        return True
    errors = result.stderr.decode('utf-8', 'replace').strip().splitlines()
    print(str(python), errors[-1][:240] if errors else 'import failed', flush=True)
    return False


def choose_python(install=False, receive_wheels=None):
    home = Path.home()
    base = home / '.local' / 'share' / 'n02-camera'
    env = base / ('py%d.%d' % sys.version_info[:2])
    local = env / 'bin' / 'python3'
    candidates = [local, Path('/usr/bin/python3'), Path(sys.executable),
                  home / 'pjt/myvenv/bin/python3', home / 'myvenv/bin/python3',
                  home / 'venv/bin/python3', home / 'torch-env/bin/python3']
    for python in dict.fromkeys(candidates):
        if usable(python):
            return python
    if not install:
        sys.exit('N02: use setup-pi-camera.cmd to prepare an isolated Python environment.')
    if env.exists() and not (env / 'pyvenv.cfg').is_file():
        sys.exit('N02: destination already exists and is not a virtual environment')
    if receive_wheels is None:
        sys.exit('N02: offline installation needs the Windows launcher')
    wheels = receive_wheels()
    print('N02: preparing isolated venv', env, flush=True)
    if not local.is_file():
        subprocess.run([sys.executable, '-m', 'venv', str(env)], check=True)
    subprocess.run([str(local), '-I', '-m', 'pip', '--isolated', '--require-virtualenv',
                    '--disable-pip-version-check', 'install', '--only-binary=:all:',
                    '--no-index', '--no-deps'] + [str(p) for p in wheels], check=True)
    if not usable(local):
        sys.exit('N02: installed dependencies could not be imported')
    return local


def read_wheels(folder, source):
    from vision.pi_wheels import WHEELS, verify
    paths = []
    for name, (size, _) in WHEELS.items():
        path = Path(folder) / name
        remaining = size
        with path.open('xb') as output:
            while remaining:
                block = source.read(min(remaining, 256 * 1024))
                if not block:
                    raise ValueError('N02: incomplete wheel transfer')
                output.write(block)
                remaining -= len(block)
        verify(path)
        paths.append(path)
    return paths


def clock_base(read_pc_time, monotonic):
    # Pi CLOCK_MONOTONIC is shared with the capture subprocess. Bound the
    # uncertainty without modifying either host's system time.
    samples = []
    for _ in range(3):
        start = monotonic()
        pc = float(read_pc_time())
        end = monotonic()
        if 0 <= end - start < 1 and 0 < pc < 10**11:
            samples.append((end - start, pc - (start + end) / 2))
    if not samples:
        raise RuntimeError('N02: could not obtain a timely PC clock sample')
    return min(samples)[1]
