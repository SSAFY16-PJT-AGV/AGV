"""Read a small, named 02 team source drop over pinned SSH without running it."""
import base64
import hashlib
import json
import subprocess
import time

from . import probe


READ = r"""
from pathlib import Path
import base64, hashlib, json, os
root=Path.home().resolve()
def regular(p):
    try:
        return p.is_file() and p.resolve()==p and os.access(str(p),os.R_OK) and p.stat().st_size<4000000
    except OSError:
        return False
def enc(b):
    return base64.b64encode(b).decode('ascii')
def hashfile(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()
z=root/'agv075-physical2-2045c939.zip'
if not regular(z): raise ValueError('02 zip missing')
data=z.read_bytes()
out=dict(archive=enc(data),sha=hashlib.sha256(data).hexdigest(),sources={},files={},cells=[])
n=root/'jetbot/notebooks/JETANK_2_ctrl/Untitled.ipynb'
try:
    if regular(n):
        out['cells']=[''.join(c.get('source',[])) for c in json.loads(n.read_text())['cells']
                      if c.get('cell_type')=='code'][:120]
    for name in ('AGV','AGV-Integrated-02','jetbot/notebooks/JETANK_2_ctrl'):
        folder=root/name
        if not folder.is_dir() or folder.resolve()!=folder: continue
        if not os.access(str(folder),os.R_OK|os.X_OK): continue
        out['files'][name]=sorted([p.name for p in folder.iterdir() if not p.name.startswith('.')])[:100]
    for name in ['AGV']+[str(x.parent.relative_to(root)) for x in (root/'AGV-Integrated-02').glob('*/agv') if x.is_dir()]:
        base=root/name
        agv=base/'agv'
        if not agv.is_dir() or agv.resolve()!=agv: continue
        files=out['sources'].setdefault(name,{})
        for sub in ('*.py','link/*.py','nav/*.py','config/robots/physical-2/*.json','config/robot_id'):
            for p in agv.glob(sub):
                if regular(p): files[str(p.relative_to(base))]=hashfile(p)
except (OSError, ValueError, KeyError):
    out['partial']=True
print(json.dumps(out,ensure_ascii=True))
"""


def main():
    folder=probe.STATE/'team-2045c939'
    folder.mkdir(exist_ok=True)
    if folder.resolve()!=folder:
        raise RuntimeError('check private source path')
    print('Jetson 02 · JupyterLab 팀 소스 복사 · 주행, 카메라, 팔 실행 없음',flush=True)
    try:
        result=probe.remote(READ)
        raw=base64.b64decode(result.pop('archive'),validate=True)
        if not raw.startswith(b'PK') or hashlib.sha256(raw).hexdigest()!=result['sha']:
            raise ValueError('archive transfer failed')
        where=folder/str(time.time_ns())
        where.mkdir()
        (where/'team.zip').write_bytes(raw)
        (where/'info.json').write_text(json.dumps(result,ensure_ascii=False),encoding='utf8')
        print('팀 코드 복사 완료 · 원본 유지 · 구동 없음',len(raw),flush=True)
    except (OSError,ValueError,subprocess.CalledProcessError) as e:
        print('팀 소스 복사 중단',type(e).__name__,flush=True)
        raise SystemExit(1)


if __name__=='__main__':
    main()
