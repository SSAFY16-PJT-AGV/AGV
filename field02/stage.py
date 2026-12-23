"""Stage a self-contained physical-2 release. Never open a device or execute an order."""
import ast
import hashlib
import io
import json
from pathlib import Path
import subprocess
import zipfile

from .probe import ROOT, STATE, remote


def bundle():
    deps = ROOT / '.venv/jetson-check-deps'
    package = deps / 'paho_mqtt-1.6.1.dist-info'
    if not (deps / 'paho/mqtt/client.py').is_file() or not package.is_dir():
        raise RuntimeError('Prepare paho-mqtt==1.6.1 under .venv/jetson-check-deps')
    files = {}
    for folder in ('agv', 'agv/link', 'agv/nav', 'agv/perception', 'agv/task',
                   'agv/tools', 'agv/topo', 'agv/config', 'agv/config/robots/physical-2',
                   'agv/config/bench/physical-2'):
        for path in (ROOT / folder).iterdir():
            if path.suffix == '.py' or (path.suffix == '.json' and path.name in
                    ('camera_calib.json', 'perception.json', 'explore.json')):
                files[path.relative_to(ROOT).as_posix()] = path
    for name in ('maps/mat_ssafy_v3.json', 'agv/DRIVE_02.md', 'agv/BENCH_GRIP_02.md',
                 'agv/TEACH_SHELF.md', 'agv/FIELD_TEST.md', 'agv/ARC_SHELF.md'):
        files[name] = ROOT / name
    for path in [*(deps/'paho').rglob('*.py'), *(package/'licenses').glob('*')]:
        files[path.relative_to(deps).as_posix()] = path
    data = io.BytesIO()
    with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as dest:
        for name, path in sorted(files.items()):
            if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                raise ValueError(name)
            raw = path.read_bytes()
            if name.endswith('.py'):
                ast.parse(raw, name, feature_version=(3, 6))
            dest.writestr(name, raw)
    return data.getvalue()


INSTALL = r"""
import hashlib, io, json, os, sys, tempfile, time, subprocess, zipfile
from pathlib import Path
def require(ok, msg):
    if not ok:
        raise RuntimeError(msg)
os.umask(0o077)
src = Path.home()/'AGV/agv/config'
rid = src/'robot_id'
ids = [s.strip() for s in rid.read_text().splitlines() if s.strip() and not s.strip().startswith('#')]
require(ids==['physical-2'] and os.environ.get('AGV_ROBOT_ID','physical-2')=='physical-2',
        'physical-2 identity required')
raw = sys.stdin.buffer.read(SIZE)
require(len(raw)==SIZE and hashlib.sha256(raw).hexdigest()==SHA, 'archive mismatch')
parent = Path.home()/'AGV-Integrated-02'
require(not parent.is_symlink(), 'invalid destination')
parent.mkdir(exist_ok=True)
root = Path(tempfile.mkdtemp(prefix=REV+'-',dir=str(parent)))
os.chdir(str(root))
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    for name in z.namelist():
        p = Path(name)
        require(not p.is_absolute() and '..' not in p.parts and p.parts[0] in
                ('agv','maps','paho','paho_mqtt-1.6.1.dist-info'), 'unexpected path')
        p.parent.mkdir(parents=True, exist_ok=True)
        b = z.read(name)
        with p.open('xb') as f:
            f.write(b)
        require(p.read_bytes()==b, 'copy verification failed')
        if name.endswith('.py'):
            compile(b,name,'exec')
    count = len(z.namelist())
Path('agv/config/robot_id').write_text('physical-2\n')
def read(path):
    return json.loads(path.read_text(encoding='utf8'))
old = src/'robots/physical-2'
bench = Path('agv/config/bench/physical-2')
same = {}
for name in ('explore.json','perception.json','camera_calib.json'):
    same[name] = (old/name).is_file() and read(old/name)==read(bench/name)
env = dict(os.environ, PYTHONIOENCODING='utf8', PYTHONDONTWRITEBYTECODE='1')
env.pop('PYTHONPATH', None)
env.pop('PYTHONHOME', None)
def check(args):
    p = subprocess.run(['python3','-B']+args,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,
                       stderr=subprocess.STDOUT,env=env,timeout=40)
    text = p.stdout.decode('utf-8','replace')
    return {'ok':p.returncode==0, 'output':text[-1300:]}
report = dict(robot='physical-2', path=root.name, revision=REV, sha256=SHA, files=count,
              checked_at=time.time(), motion=False, matching_profiles=same,
              imports=check(['-c','from agv.tools import benchgrip_live,drive_02; '
                             'import cv2,paho.mqtt; import paho.mqtt.client; '
                             'print(cv2.__version__,paho.mqtt.__version__)']),
              drive=check(['-m','agv.tools.drive_02','check','--start','D01']),
              grip=check(['-m','agv.tools.benchgrip','grip','--robot','physical-2','--dry-run']))
print(json.dumps(report))
"""


def main():
    raw = bundle()
    rev = subprocess.check_output(['git', 'rev-parse', '--short=7', 'HEAD'], cwd=ROOT, text=True).strip()
    digest = hashlib.sha256(raw).hexdigest()
    print('Jetson 02 · 새 폴더에 설치 후 파일과 합성 영상만 확인합니다. 카메라·차체·팔 동작 없음.', flush=True)
    header = f'SIZE={len(raw)}\nSHA={digest!r}\nREV={rev!r}\n'
    result = remote(header + INSTALL, raw)
    if result['sha256'] != digest or result['robot'] != 'physical-2':
        raise RuntimeError('배포 검증 실패')
    STATE.mkdir(parents=True, exist_ok=True)
    report = json.dumps(result, indent=2, ensure_ascii=False)
    (STATE / ('release-' + digest[:12] + '.json')).write_text(report, encoding='utf8')
    print(report)
    if not all(result[key]['ok'] for key in ('imports', 'drive', 'grip')):
        raise RuntimeError('실물 구동 전 확인이 더 필요합니다.')
    (STATE / 'release.json').write_text(report, encoding='utf8')
    print('파일 검증 완료. D01은 지도 파일 검사 예시입니다. 기체를 움직이지 않았습니다.')


if __name__ == '__main__':
    main()
