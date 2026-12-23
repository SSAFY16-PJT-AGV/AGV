"""Renew an expired physical-2 pairing. No broker, vehicle or order startup.

The PC keeps its original verified installation receipt. A new installation
gets a pending transfer record only. A later attended receiver must prove
its own live MQTT subscriptions before promoting that record.
"""
import io
import json
import re
import ssl
import subprocess
import sys
import time
import zipfile

from . import probe, stage, transit_setup as setup
from .active_station import active_folder
from .transit_setup import read, require, sha


REFERENCE = 'ffc59b8a553db26f1d3fa7d067f8a16ad2f62557bd9dc7d95a3bbb0947138e90'
RED = 'c85db9a8229ae65dcde3408728b1846ef28c7e86e8067395a999976277172722'
SOURCES = ('agv/nav/navigator.py', 'agv/link/controller.py', 'agv/runner.py', 'agv/turn_profile.py')
VERIFIED = 'west-receiver.json'
PENDING = 'west-pending.json'


def _present(path):
    return path.exists() or path.is_symlink()


def has_receipt(root):
    return any(_present(root/name) for name in (VERIFIED, PENDING))


def _json(path):
    require(path.resolve() == path, '장비 기록 경로가 변경됐습니다.')
    data = json.loads(read(path))
    require(type(data) is dict, '장비 기록을 확인하세요.')
    return data


def _bound(root):
    require(re.fullmatch('transit-[0-9a-f]{32}', root.name) and root.resolve() == root
            and root == setup._directory(root.name[8:]), '2번 장비 폴더가 아닙니다.')
    meta = _json(root/'setup.json')
    staged = _json(root/'staged.json')
    cfg = _json(root/'session/session.json')
    require(meta['ticket'] == staged['ticket'] == root.name[8:]
            and meta['target_sha'] == sha(probe.target().encode('ascii'))
            and meta['archive_sha'] == staged['archive_sha'] == sha(read(root/'session/tls.zip'))
            and cfg['host'] == meta['broker'] and cfg['port'] == setup.PORT
            and cfg['editor_port'] == setup.WEB and 'stops' not in cfg
            and cfg['robot_id'] == 'physical-2' and cfg['slot'] == '02'
            and re.fullmatch('[a-f0-9]{7,40}-[a-zA-Z0-9_-]{8}', meta['release'])
            and not _present(root/'session/receiver.key'), '기존 2호기 연결 정보가 일치하지 않습니다.')
    return meta


def _manifest(rec):
    """Canonical digest is independent of ZIP timestamps and compressor versions."""
    files = {}
    with zipfile.ZipFile(io.BytesIO(stage.bundle())) as bundle:
        for name in bundle.namelist():
            parts = name.split('/')
            require(len(parts) > 1 and parts[0] in ('agv', 'maps', 'paho', 'paho_mqtt-1.6.1.dist-info')
                    and not set(parts).intersection({'', '.', '..'}) and '\\' not in name
                    and name not in files, '배포 경로를 확인하세요.')
            files[name] = sha(bundle.read(name))
    require('maps/mat_ssafy_v3.json' in files and 'paho/mqtt/client.py' in files
            and 'agv/config/robot_id' not in files
            and rec['sources'] == {str(probe.ROOT.joinpath(p).relative_to(probe.ROOT)): files[p]
                                   for p in SOURCES}, '35번 검증 이후 주행 코드가 변경됐습니다.')
    files.update({'agv/config/robot_id': sha(b'physical-2\n'), 'reference.jpg': REFERENCE,
                  'red.jpg': RED, 'source.sha256': sha(rec['archive'].encode('ascii'))})
    return json.dumps(files, sort_keys=True, separators=(',', ':')).encode('ascii')


def _verified(root):
    rec = _json(root/VERIFIED)
    require(rec.get('pending') is not True and rec['ack'] == [1, 1]
            and all(type(n) is int for n in rec['ack']) and rec['motion'] is False
            and rec['proof'] == REFERENCE and re.fullmatch('[a-f0-9]{64}', rec['archive'])
            and re.fullmatch('station-[a-zA-Z0-9_-]{8}', rec['folder']),
            '검증된 35번 수신기 기록이 필요합니다.')
    return rec


def _pending(meta, previous, old, folder, tree):
    require(re.fullmatch('station-[a-zA-Z0-9_-]{8}', folder)
            and previous['ticket'] != meta['ticket']
            and all(previous[k] == meta[k] for k in ('broker', 'target_sha', 'release')),
            '이전 장비와 새 연결 대상이 다릅니다.')
    return dict(pending=True, ticket=meta['ticket'], previous_ticket=previous['ticket'],
                tls_sha=meta['archive_sha'], folder=folder, archive=old['archive'],
                proof=REFERENCE, red=RED, motion=False, sources=old['sources'], tree_sha=tree)


def receipt(root):
    """Prefer a real subscription receipt over its retained pending audit file."""
    if _present(root/VERIFIED):
        return _verified(root)
    record = _json(root/PENDING)
    previous = setup._directory(record['previous_ticket'])
    old = _verified(previous)
    expected = _pending(_bound(root), _bound(previous), old, record['folder'], sha(_manifest(old)))
    require(record == expected and record['pending'] is True and record['motion'] is False,
            '2호기 전송 기록 또는 코드가 변경됐습니다.')
    return record


# Appended to transit_setup.COMMON. Only names and hashes cross SSH here.
# Never copy TLS keys, journals, attempted markers, caches or extra modules.
COPY = r"""
import tempfile
def directory(path):
    need(path.resolve()==path and path.is_dir() and path.stat().st_uid==os.getuid())
def regular(path):
    info=path.lstat()
    need(stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid())
def checked(path,digest):
    regular(path)
    need(path.stat().st_size<=8388608)
    data=path.read_bytes()
    need(hashlib.sha256(data).hexdigest()==digest)
    return data
directory(folder)
need(set(os.listdir(str(folder)))=={'receiver.key','receiver.csr','tls.zip','ca.crt','receiver.crt','relay.py'})
for path in folder.iterdir():
    regular(path)
checked(folder/'tls.zip',archive_sha)
old=base/('transit-'+prior)/station
directory(old)
manifest=sys.stdin.buffer.read(length+1)
need(len(manifest)==length and hashlib.sha256(manifest).hexdigest()==tree)
files=json.loads(manifest.decode('ascii'))
def validate(root):
    remaining=set(files)
    for path in root.rglob('*'):
        need(not path.is_symlink())
        if path.is_dir():
            directory(path)
            continue
        name=path.relative_to(root).as_posix()
        need(name in remaining)
        checked(path,files[name])
        remaining.remove(name)
    need(not remaining)
validate(old)
new=Path(tempfile.mkdtemp(prefix='station-',dir=str(folder)))
directory(new)
for name,digest in files.items():
    data=checked(old/name,digest)
    if name.endswith('.py'):
        compile(data,name,'exec')
    target=new/name
    target.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
    with target.open('xb') as stream:
        stream.write(data)
validate(new)
print(json.dumps(dict(folder=new.name,tree_sha=tree,ticket=ticket,tls_sha=archive_sha,motion=False)))
"""


def _expired():
    candidates = []
    for root in setup.STATE.glob('transit-*'):
        if not re.fullmatch('transit-[a-f0-9]{32}', root.name):
            continue
        cert = root/'session/receiver.crt'
        if not _present(cert) and not has_receipt(root):
            continue
        require(cert.resolve() == cert and cert.is_file(), '기존 수신기 인증서를 확인하세요.')
        info = ssl._ssl._test_decode_cert(str(cert))
        end = ssl.cert_time_to_seconds(info['notAfter'])
        require(end <= time.time()+180, '아직 유효한 연결이 있습니다. 기존 연결을 사용하세요.')
        if _present(root/VERIFIED):
            candidates.append((end, root))
    require(candidates, '기존 35번 검증 기록이 필요합니다. 신규 등록은 할 수 없습니다.')
    end, root = max(candidates)
    require(sum(t == end for t, _ in candidates) == 1, '기존 연결이 여러 개입니다.')
    require(not any(_present(p/'STOP') for p in (root/'session', active_folder(root))),
            '기존 비상 정지 상태를 확인하세요.')
    return root


def renew():
    root = _expired()
    previous, old = _bound(root), _verified(root)
    manifest = _manifest(old)
    require(sys.stdin.isatty() and sys.stdout.isatty() and
            input('2호기 정차와 기존 연결 종료를 확인했다면 갱신 입력 > ').strip() == '갱신',
            '갱신을 취소했습니다.')
    require(_expired() == root and _bound(root) == previous and _verified(root) == old
            and setup._preflight(previous['broker']) == (previous['release'], previous['target_sha']),
            '장비 상태가 변경됐습니다.')
    print('기존 PC와 2호기만 연결합니다. Jetson 로그인 안내가 세 번 나올 수 있습니다.', flush=True)
    ticket = setup.init(previous['broker'])
    require(ticket != previous['ticket'], '새 연결 정보가 필요합니다.')
    setup.stage(ticket)
    fresh = setup._directory(ticket)
    meta = _bound(fresh)
    require(not has_receipt(fresh) and _manifest(old) == manifest
            and all(meta[k] == previous[k] for k in ('broker', 'target_sha', 'release')),
            '전송 전 장비와 코드 확인이 필요합니다.')
    values = dict(ticket=ticket, broker=meta['broker'], release=meta['release'],
                  prior=previous['ticket'], station=old['folder'], archive_sha=meta['archive_sha'],
                  tree=sha(manifest), length=len(manifest))
    header = ''.join('%s=%r\n' % item for item in values.items())
    result = probe.remote(header+setup.COMMON+COPY, manifest)
    pending = _pending(meta, previous, old, result['folder'], values['tree'])
    require(result['motion'] is False and result == {k: pending[k] for k in
            ('folder', 'tree_sha', 'ticket', 'tls_sha', 'motion')} and not has_receipt(fresh),
            '2호기 전송 검증 실패')
    with (fresh/PENDING).open('x', encoding='ascii') as out:
        json.dump(pending, out)
    print('전송 검증 완료. 아직 주행 연결 전입니다. 관제의 장비 연결에서 MQTT 구독을 확인하세요.')
    return ticket


def main():
    if sys.argv[1:]:
        print('장비 갱신은 인수를 받지 않습니다.')
        return 2
    try:
        renew()
    except ValueError as error:
        print('갱신 중단', str(error)[:160])
        return 1
    except (KeyboardInterrupt, EOFError, OSError, KeyError, TypeError,
            RuntimeError, subprocess.SubprocessError, zipfile.BadZipFile):
        print('갱신 중단. 기존 2호기 연결, 정차, 로그인 및 35번 설치 기록을 확인하세요.')
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
