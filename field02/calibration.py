"""Sync measured physical-2 geometry to its verified release with a local backup."""
import json
import math
import re

from .probe import ROOT, STATE, remote


def extract(profile):
    if profile.get('robot', {}).get('id') != 'physical-2':
        raise ValueError('Expected the measured physical-2 profile')
    pose = profile['arm']['drive_measured_deg']
    if set(pose) != {'1', '5'} or not all(type(v) in (int, float) and math.isfinite(v)
                                        and -180 <= v <= 180 for v in pose.values()):
        raise ValueError('Invalid camera readback')
    patch = profile['patch']
    geom = profile['geom']
    lengths = patch.get('length_mm_by_color', {})
    if not set(lengths) <= {'orange','blue','red','purple','green','yellow','pink','skyblue'}:
        raise ValueError('Invalid patch color')
    data = {'arm': {'drive_measured_deg': pose},
            'geom': {'ctrl_ahead_mm': geom['ctrl_ahead_mm'],
                     'patch_ahead_mm': geom['patch_ahead_mm']},
            'patch': {'length_mm_by_color': lengths} if lengths else {}}
    if 'length_mm' not in patch and 'speed_mm_s' not in profile['robot']:
        raise ValueError('Missing patch length or measured speed')
    for section, key in [('patch','length_mm'), ('robot','speed_mm_s')]:
        if key in profile[section]:
            data.setdefault(section, {})[key] = profile[section][key]
    numbers = [*data['geom'].values(), *lengths.values(), *data.get('robot', {}).values()]
    if 'length_mm' in patch:
        numbers.append(patch['length_mm'])
    if not all(type(v) in (int, float) and math.isfinite(v) and v > 0 for v in numbers):
        raise ValueError('Measurements must be positive numbers in mm or mm/s')
    return data


APPLY = r"""
import os, json, sys, subprocess, tempfile
from pathlib import Path
def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)
base=Path.home()/'AGV-Integrated-02'/release
require(base.resolve()==base, 'Unexpected release path')
os.chdir(str(base))
require(Path('agv/config/robot_id').read_text().strip()=='physical-2' and
        os.getenv('AGV_ROBOT_ID','physical-2')=='physical-2','Device mismatch')
path=base/'agv/config/robots/physical-2/explore.json'
require(path.resolve()==path, 'Unexpected profile path')
raw=path.read_bytes()
before=json.loads(raw.decode('utf8'))
require(before.get('robot',{}).get('id')=='physical-2','Profile mismatch')
require(before['arm'].get('servo_angles') is None,'Review existing servo calibration first')
require(before['link']['resume_after_reconnect'] is False and
        before['link']['waiting']=='zones','Review session settings first')
def merge(d,src):
    for k,v in src.items():
        if isinstance(v,dict):
            merge(d.setdefault(k,{}), v)
        else:
            require(k not in d or d[k]==v, 'Existing measured value differs: '+k)
            d[k]=v
after=json.loads(raw.decode('utf8'))
merge(after,measurements)
backup=None
if before!=after:
    with tempfile.NamedTemporaryFile(dir=str(path.parent),prefix='explore.json.bak-',delete=False) as f:
        f.write(raw)
        backup=Path(f.name).name
    with tempfile.NamedTemporaryFile(dir=str(path.parent),suffix='.tmp',delete=False) as f:
        f.write((json.dumps(after,ensure_ascii=False,indent=2,allow_nan=False)+'\n').encode('utf8'))
        f.flush()
        os.fsync(f.fileno())
    require(path.read_bytes()==raw,'Profile changed during sync')
    os.replace(f.name,str(path))
require(json.loads(path.read_text(encoding='utf8'))==after, 'Readback failed')
env = dict(os.environ, PYTHONIOENCODING='utf8')
env.pop('PYTHONPATH',None)
env.pop('PYTHONHOME',None)
check = subprocess.run([sys.executable, '-B', '-c',
    "from agv.tools.drive_02 import check_identity,check_profile; "
    "check_identity(True); check_profile('D06', True)"],
    stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,env=env,timeout=40,check=True)
print(json.dumps(dict(robot='physical-2',release=release,measurements=measurements,
                      backup=backup,verified=True,motion=False,
                      file_check=check.stdout.decode('utf8'))))
"""


def main():
    report = json.loads((STATE/'release.json').read_text(encoding='utf8'))
    name = report['path']
    if (report['robot'] != 'physical-2' or not re.fullmatch('[a-f0-9]{7,40}-[a-zA-Z0-9_-]{8}', name)
            or not all(report[k]['ok'] is True for k in ('drive','imports','grip'))):
        raise ValueError('Check the verified 02 release')
    profile = ROOT/'agv/config/robots/physical-2/explore.json'
    data = extract(json.loads(profile.read_text(encoding='utf8')))
    print('Jetson 2번 측정값만 백업 후 저장합니다. 모터·팔·카메라 명령 없음.', flush=True)
    print(data, flush=True)
    result = remote('release=%r\nmeasurements=%r\n' % (name, data) + APPLY)
    if (result.get('verified') is not True or result.get('robot') != 'physical-2'
            or result.get('measurements') != data or result.get('release') != name):
        raise RuntimeError('기체 측정값 저장 확인 실패')
    (STATE/'calibration.json').write_text(json.dumps(result, indent=2), encoding='utf8')
    print('2번 기체 파일 재확인 완료. 기존 관측을 유지합니다.')


if __name__ == '__main__':
    main()
