"""Prepare, then stage, one physical-2 TeamServe session. No listeners or motion.

    python -B -m field02.transit_setup --init --broker-ip <PC IPv4>
    python -B -m field02.transit_setup --stage <setup ID>

SSH handles the console password prompt. Only a public CSR comes back in
the first step. Only the three-file public tls.zip is sent in the second.
"""
import argparse
from datetime import datetime
import hashlib
import io
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import uuid
import zipfile

from dotenv import dotenv_values

from . import probe
from .probe import ROOT, STATE
from server.integrated_station import _check_session


PORT, WEB = 28949, 8790
PUBLIC = ('ca.crt', 'receiver.crt', 'relay.py')
LIMIT = 262144
PWSH = ['pwsh.exe', '-NoProfile', '-NonInteractive']

# Windows routing and listener tables only. Never open a socket to test a port.
CHECK_PC = r"""
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion -lt [version]'7.4') {exit 2}
$source = @(Find-NetRoute -RemoteIPAddress $env:TRANSIT_DEVICE |
    Where-Object { $_.IPAddress -eq $env:TRANSIT_PC })
if ($source.Count -ne 1) {exit 3}
$listeners = [System.Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners()
if ($listeners.Port -contains 28949 -or $listeners.Port -contains 8790) {exit 4}
"""

# Runs only via probe.remote's pinned SSH channel. Validate the deployed ID
# and the observed source address before creating anything on the receiver.
COMMON = r"""
import datetime, hashlib, ipaddress, json, os, stat, sys
from pathlib import Path
def need(value):
    if not value:
        raise SystemExit('Unexpected physical-2 transit setup state')
os.umask(0o077)
base = Path.home()/'AGV-Integrated-02'
ident = base/release/'agv/config/robot_id'
need(ident.is_file() and ident.resolve() == ident and ident.read_text().strip() == 'physical-2')
need(os.environ.get('AGV_ROBOT_ID', 'physical-2') == 'physical-2')
source = ipaddress.ip_address(os.environ['SSH_CONNECTION'].split()[0])
need(str(getattr(source,'ipv4_mapped',None) or source) == broker)
folder = base / ('transit-' + ticket)
"""

INIT = r"""
import subprocess
folder.mkdir(mode=0o700)
os.chdir(str(folder))
subprocess.run(['openssl','req','-new','-newkey','ec','-pkeyopt','ec_paramgen_curve:prime256v1',
                '-sha256','-nodes','-subj','/CN=receiver','-keyout','receiver.key',
                '-out','receiver.csr'],check=True,stdin=subprocess.DEVNULL,
               stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
need(stat.S_IMODE(os.stat('receiver.key').st_mode) == 0o600)
csr = Path('receiver.csr').read_text(encoding='ascii')
need(csr.startswith('-----BEGIN CERTIFICATE REQUEST-----') and 'PRIVATE' not in csr)
print(json.dumps(dict(csr=csr,device_time=datetime.datetime.utcnow().isoformat()+'Z')))
"""

STAGE = r"""
import io, ssl, zipfile
need(folder.is_dir() and folder.resolve()==folder and folder.stat().st_uid==os.getuid()
     and stat.S_IMODE(folder.stat().st_mode)==0o700)
os.chdir(str(folder))
need(set(os.listdir('.'))=={'receiver.key','receiver.csr'})
for name in ('receiver.key','receiver.csr'):
    need(Path(name).is_file() and not Path(name).is_symlink())
need(stat.S_IMODE(os.stat('receiver.key').st_mode)==0o600)
need(hashlib.sha256(Path('receiver.csr').read_bytes()).hexdigest()==csr_sha)
raw=sys.stdin.buffer.read(262145)
digest=hashlib.sha256(raw).hexdigest()
need(len(raw)<=262144 and digest==archive_sha)
names=['ca.crt','receiver.crt','relay.py']
with zipfile.ZipFile(io.BytesIO(raw)) as z:
    need(sorted(z.namelist())==sorted(names))
    need(all(0<info.file_size<=65536 for info in z.infolist()))
    files=[(name,z.read(name)) for name in names]
need(all(b'PRIVATE KEY' not in content for name,content in files))
for name,content in [('tls.zip',raw)]+files:
    with open(name,'xb') as output:
        output.write(content)
need(hashlib.sha256(Path('tls.zip').read_bytes()).hexdigest()==digest)
ssl.SSLContext(ssl.PROTOCOL_TLS).load_cert_chain('receiver.crt','receiver.key')
print(json.dumps(dict(staged=True,sha256=digest)))
"""


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def read(path):
    require(path.is_file() and not path.is_symlink() and path.stat().st_size <= LIMIT,
            '세션 파일이 없거나 올바르지 않습니다.')
    return path.read_bytes()


def _directory(ticket):
    require(re.fullmatch('[0-9a-f]{32}', ticket) and STATE.resolve() == STATE.absolute(),
            '올바른 로컬 2번 세션 ID가 필요합니다.')
    return STATE/('transit-'+ticket)


def _preflight(broker):
    target = probe.target()
    address = ipaddress.IPv4Address(broker)
    device = ipaddress.IPv4Address(target.split('@')[1])
    require(str(address) == broker and address != device and not any(
            ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip.is_reserved
            for ip in (address, device)), 'Jetson에서 접근할 PC IPv4가 필요합니다.')
    release = json.loads(read(STATE/'release.json'))
    calibrated = json.loads(read(STATE/'calibration.json'))
    name = release['path']
    require(re.fullmatch('[a-f0-9]{7,40}-[a-zA-Z0-9_-]{8}', name)
            and release['robot'] == calibrated['robot'] == 'physical-2'
            and release['drive']['ok'] is True and calibrated['release'] == name
            and calibrated['verified'] is True, '확인된 2번 기체 배포·보정본이 필요합니다.')
    settings = dotenv_values(ROOT/'.env.pi', interpolate=False)
    mqtt = {int(settings['PI_MQTT_PORT']), int(os.environ.get('MQTT_PORT', '1883'))}
    executable = Path(os.environ.get('AGV_TRANSIT_MOSQUITTO') or ROOT/'.venv/mqtt-tools/mosquitto.exe')
    require(not mqtt.intersection((PORT, WEB)) and executable.is_absolute() and executable.is_file()
            and (ROOT/'server/New-TransitSession.ps1').is_file(), '전용 포트와 브로커 경로를 확인하세요.')
    status = subprocess.run(PWSH+['-Command', CHECK_PC], timeout=30, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            env=dict(os.environ, TRANSIT_DEVICE=str(device), TRANSIT_PC=broker))
    require(status.returncode == 0, 'PowerShell 7.4 이상, Jetson 방향 PC 주소 및 28949·8790 포트를 확인하세요.')
    return name, sha(target.encode('ascii'))


def _payload(session, broker):
    require(session.is_dir() and session.resolve() == session.absolute()
            and not any((session/name).exists() for name in
                        ('receiver.key','station-02','progress.jsonl','route.jsonl')),
            '새로운 2번 통합 세션이 필요합니다.')
    cfg = json.loads(read(session/'session.json'))
    require(cfg['host'] == broker and cfg['port'] == PORT and cfg['editor_port'] == WEB
            and re.fullmatch('[0-9a-f]{16}', cfg['session']) and 'stops' not in cfg,
            '주행 세션 주소·포트 불일치')
    _check_session(session, cfg, '02')
    data = read(session/'tls.zip')
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        require(sorted(archive.namelist()) == sorted(PUBLIC)
                and all(0 < item.file_size <= 65536 for item in archive.infolist()),
                '공개 인증서와 중계기만 허용됩니다.')
        for name in PUBLIC:
            raw = archive.read(name)
            require(raw == read(session/name) and b'PRIVATE KEY' not in raw, '공개 파일 불일치')
            if name == 'relay.py':
                expected = (ROOT/'server/tools/charge_tls.py').read_text(encoding='utf8')
                expected = expected.replace('__BROKER_IP__',broker).replace('__BROKER_PORT__',str(PORT))
                require(raw.decode('utf8').replace('\r\n','\n').strip() == expected.strip(),
                        '중계기 주소 또는 코드가 변경됐습니다.')
            else:
                require(re.fullmatch(rb'-----BEGIN CERTIFICATE-----[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE-----\s*',
                                     raw), '공개 인증서 형식 오류')
    return data


def init(broker):
    release, target_sha = _preflight(broker)
    ticket = uuid.uuid4().hex
    root = _directory(ticket)
    root.mkdir(mode=0o700)
    session = root/'session'
    header = 'ticket=%r\nrelease=%r\nbroker=%r\n' % (ticket, release, broker)
    answer = probe.remote(header+COMMON+INIT)
    require(set(answer) == {'csr','device_time'}, 'Jetson 요청서 응답 오류')
    csr = answer['csr'].encode('ascii')
    require(len(csr) <= 8192 and re.fullmatch(
            rb'-----BEGIN CERTIFICATE REQUEST-----[A-Za-z0-9+/=\r\n]+-----END CERTIFICATE REQUEST-----\s*', csr),
            '공개 서명 요청서만 허용됩니다.')
    stamp = answer['device_time']
    datetime.strptime(stamp, '%Y-%m-%dT%H:%M:%S.%fZ' if '.' in stamp else '%Y-%m-%dT%H:%M:%SZ')
    with (root/'receiver.csr').open('xb') as fp:
        fp.write(csr)
    require(not session.exists() and not session.is_symlink(), '세션 경로가 이미 사용 중입니다.')
    subprocess.run(PWSH+['-File', str(ROOT/'server/New-TransitSession.ps1'),
                         '-OutputDir', str(session), '-TeamServe', '-Slot', '02',
                         '-EditorPort', str(WEB), '-BrokerIP', broker, '-Port', str(PORT),
                         '-ReceiverCsr', str(root/'receiver.csr'), '-DeviceTime', stamp],
                   check=True, timeout=45, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                   stderr=subprocess.DEVNULL)
    data = _payload(session, broker)
    doc = dict(ticket=ticket, release=release, target_sha=target_sha, broker=broker,
               csr_sha=sha(csr), archive_sha=sha(data), device_time=stamp)
    with (root/'setup.json').open('x', encoding='ascii') as fp:
        json.dump(doc, fp)
    return ticket


def stage(ticket):
    root = _directory(ticket)
    require(root.is_dir() and root.resolve() == root.absolute() and not (root/'staged.json').exists(),
            '사용하지 않은 준비 폴더가 필요합니다.')
    doc = json.loads(read(root/'setup.json'))
    broker = doc['broker']
    release, target_sha = _preflight(broker)
    csr_sha = sha(read(root/'receiver.csr'))
    data = _payload(root/'session', broker)
    digest = sha(data)
    require((doc['ticket'], doc['release'], doc['target_sha'], doc['csr_sha'], doc['archive_sha'])
            == (ticket, release, target_sha, csr_sha, digest), '대상 또는 준비 파일이 변경됐습니다.')
    header = 'ticket=%r\nrelease=%r\nbroker=%r\ncsr_sha=%r\narchive_sha=%r\n' % (
        ticket, release, broker, csr_sha, digest)
    answer = probe.remote(header+COMMON+STAGE, data)
    require(answer.get('staged') is True and answer.get('sha256') == digest, 'Jetson 압축 파일 검증 실패')
    with (root/'staged.json').open('x', encoding='ascii') as fp:
        json.dump(dict(ticket=ticket, archive_sha=digest), fp)
    return digest


def main(argv=None):
    parser = argparse.ArgumentParser(allow_abbrev=False, description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument('--init', action='store_true')
    action.add_argument('--stage', metavar='ID')
    parser.add_argument('--broker-ip')
    args = parser.parse_args(argv)
    if args.init != bool(args.broker_ip):
        parser.error('--init requires --broker-ip, --stage uses the original IP')
    try:
        if args.init:
            ticket = init(args.broker_ip)
            print('Setup ID', ticket)
            print('PC session', _directory(ticket)/'session')
        else:
            print('Verified tls.zip SHA256', stage(args.stage))
            print('Jetson directory', '~/AGV-Integrated-02/transit-'+args.stage)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, zipfile.BadZipFile):
        parser.exit(1, '세션 준비 중단. IP·포트, 배포 확인, SSH 로그인 및 새 폴더를 확인하세요.\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
