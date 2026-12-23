"""Check the registered Jetson without importing its device drivers or opening hardware."""
import json
import re
import shlex
import subprocess
from pathlib import Path

from dotenv import dotenv_values

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / '.field' / '02'
FILES = ('explore.json', 'perception.json', 'camera_calib.json', 'arc_shelf.json', 'bench_grip.json')


def target():
    settings = dotenv_values(ROOT / '.env.pi', interpolate=False)
    name = settings.get('JETSON_02_SSH_TARGET') or ''
    if (not re.fullmatch('[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]*', name)
            or settings.get('AGV_JETSON_02') != 'physical-2'
            or name.split('@')[-1].lower() in {
                (settings.get(k) or '').split('@')[-1].lower()
                for k in ('JETSON_01_SSH_TARGET', 'PI_SSH_TARGET')}):
        raise ValueError('2번 전용 주소 및 기체 ID를 확인하세요.')
    return name


def remote(program, data=b''):
    args = ['ssh.exe', '-T', '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no',
            '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=25',
            '-o', 'ServerAliveInterval=15', '-o', 'ServerAliveCountMax=4',
            target(), 'python3 -IBu -c ' + shlex.quote(program)]
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, check=True)
    return json.loads(result.stdout)


PROBE = r"""
import os, sys, json, platform, time, hashlib, shutil, subprocess, importlib.util
from pathlib import Path
base = Path.home() / 'AGV'
cfg = base / 'agv/config'
def info(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 1000000:
        return None
    raw = path.read_bytes()
    try:
        v = json.loads(raw.decode('utf8'))
        keys = {k: sorted(v[k]) if isinstance(v[k], dict) else True for k in v
                if k in ('arm','patch','speed','camera','drive','calib','servo','shelves','robot_geom','motion','line','calibration')}
        return dict(sha256=hashlib.sha256(raw).hexdigest(), fields=sorted(v), groups=keys)
    except (ValueError,TypeError):
        return 'invalid'
def installed(name):
    try:
        return bool(importlib.util.find_spec(name))
    except (ImportError, ValueError):
        return False
def identity(p):
    if p.is_file() and not p.is_symlink():
        return next((s.strip()[:80] for s in p.read_text().splitlines()
                     if s.strip() and not s.strip().startswith('#')),None)
def version(name):
    try:
        import pkg_resources
        return pkg_resources.get_distribution(name).version
    except Exception:
        return None
report = dict(python=platform.python_version(), arch=platform.machine(), checked_at=time.time(),
              checkout=base.is_dir(), robot_id=identity(cfg/'robot_id'),
              env_id=os.getenv('AGV_ROBOT_ID'), openssl=bool(shutil.which('openssl')),
              paho=version('paho-mqtt'), modules={m:installed(m) for m in
              ('paho','cv2','numpy','jetbot','serial','scservo_sdk','smbus')},
              available_mb=shutil.disk_usage(str(Path.home())).free//1048576,
              profiles={}, motion=False)
for name in ('common','physical-2'):
    d = cfg if name=='common' else cfg/'robots'/name
    report['profiles'][name]={f:info(d/f) for f in FILES if (d/f).exists()}
report['profile_names'] = sorted(p.name for p in (cfg/'robots').glob('physical-*') if p.is_dir())
print(json.dumps(report))
"""


def main():
    print('Jetson 02 · 기체 ID, 보정 파일과 Python 환경 조회. 카메라와 구동 장치는 열지 않습니다.', flush=True)
    # Use the normal user site on Jetson so packages installed with pip --user are visible.
    probe = "import site, sys; sys.path.append(site.getusersitepackages())\nFILES=" + repr(FILES) + "\n" + PROBE
    report = remote(probe)
    STATE.mkdir(parents=True, exist_ok=True)
    text = json.dumps(report, indent=2, ensure_ascii=True)
    (STATE / 'probe.json').write_text(text, encoding='utf8')
    print(text)
    print('기체 점검 기록 저장 완료. 구동하지 않았습니다.')


if __name__ == '__main__':
    main()
