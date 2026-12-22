"""Single, private OpenSSH agent for a field session. Never store passwords."""
from contextlib import contextmanager
from hashlib import sha256
import ipaddress
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import time

from dotenv import dotenv_values

from server.tools.pi_control import ROOT, ssh_args, stop

KEY = Path.home() / '.ssh' / 'agv_field_ed25519'
SETTINGS = ROOT / '.env.pi'
TARGET = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]{0,252}', re.ASCII)
DEVICE_NAMES = ('JETSON_01_SSH_TARGET', 'PI_SSH_TARGET')
REGISTRATION_KEYS = dict(zip(DEVICE_NAMES, ('AGV_SSH_JETSON_01_REGISTERED', 'AGV_SSH_PI_REGISTERED')))


def git_bin():
    """Use the same MSYS runtime for ssh, ssh-agent and ssh-add."""
    git = shutil.which('git')
    if not git:
        raise RuntimeError('Git for Windows와 OpenSSH를 설치하세요.')
    folder = Path(subprocess.check_output([git, '--exec-path'], text=True).strip()).parents[2] / 'usr/bin'
    if not all((folder / tool).is_file() for tool in ('ssh.exe', 'ssh-agent.exe', 'ssh-add.exe', 'ssh-keygen.exe')):
        raise RuntimeError('OpenSSH가 포함된 Git for Windows를 설치하세요.')
    return folder


def load_settings(sensor_only=False):
    settings = dotenv_values(SETTINGS, interpolate=False)
    if not TARGET.fullmatch(settings.get('JETSON_01_SSH_TARGET') or ''):
        raise ValueError('먼저 장비 등록에서 Jetson 주소를 입력하세요.')
    if not sensor_only:
        ssh_args(settings)
    return settings


def _host(target):
    if not TARGET.fullmatch(target or ''):
        raise ValueError('장비 주소는 사용자@IPv4 또는 사용자@호스트 형식입니다.')
    host = target.split('@', 1)[1].lower()
    if re.fullmatch(r'[0-9.]+', host):
        try:
            return str(ipaddress.IPv4Address(host))
        except ValueError as exc:
            raise ValueError(f'잘못된 IPv4 주소 · {host}') from exc
    host = host.removesuffix('.')
    if any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', label) for label in host.split('.')):
        raise ValueError(f'잘못된 호스트 이름 · {host}')
    return host


def _resolve_addresses(host):
    try:
        return {ipaddress.ip_address(host)}
    except ValueError:
        addresses = {ipaddress.ip_address(row[4][0].split('%')[0])
                     for row in socket.getaddrinfo(host, 22, type=socket.SOCK_STREAM)}
        return {getattr(ip, 'ipv4_mapped', None) or ip for ip in addresses}


def _target_identity(target):
    host = _host(target)
    return target.split('@', 1)[0] + '@' + host


def _local_addresses():
    result = set()
    try:
        result.update(_resolve_addresses(socket.gethostname()))
    except OSError:
        pass
    if os.name == 'nt':
        try:
            output = subprocess.check_output(['ipconfig.exe'], stderr=subprocess.DEVNULL, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return result
        # Windows translations still label the address fields IPv4/IPv6.
        for line in output.splitlines():
            if b'IPv4' in line or b'IPv6' in line:
                raw = line.split(b': ', 1)[-1].split(b'(', 1)[0].strip().split(b'%')[0]
                try:
                    result.add(ipaddress.ip_address(raw.decode('ascii')))
                except (UnicodeError, ValueError):
                    pass
    return result


def validate_targets(settings, sensor_only=False, *, registering=None):
    """Reject local or duplicate device addresses before opening credentials.

    During setup only selected devices require DNS resolution. An unchanged
    offline hostname cannot prevent registration of the other known device.
    Normal field execution requires both configured devices to resolve.
    """
    names = DEVICE_NAMES[:1] if sensor_only else DEVICE_NAMES
    hosts = {name: _host(settings.get(name)) for name in names
             if registering is None or settings.get(name)}
    if len(hosts) != len(set(hosts.values())):
        raise ValueError('Jetson과 Pi는 서로 다른 장비 주소여야 합니다.')
    local_names = {'localhost', 'localhost.localdomain', socket.gethostname().lower().rstrip('.')}
    local_names.add(os.getenv('COMPUTERNAME', '').lower())
    local_ips = _local_addresses()
    if hosts and not local_ips:
        raise RuntimeError('이 PC의 네트워크 주소를 확인할 수 없습니다. 네트워크 연결을 확인하세요.')
    resolved = {}
    for name, host in hosts.items():
        if host in local_names:
            raise ValueError(f'이 PC 또는 루프백 주소를 장비로 등록할 수 없습니다 · {host}')
        try:
            addresses = _resolve_addresses(host)
        except OSError as exc:
            if registering is not None and name not in registering:
                continue
            raise ValueError(f'장비 이름을 찾을 수 없습니다 · {host}. 현장 IPv4 주소를 확인하세요.') from exc
        if not addresses:
            raise ValueError(f'장비 주소를 해석할 수 없습니다 · {host}')
        if host.endswith('.local') and any(ip.is_global for ip in addresses):
            raise ValueError(f'.local 이름이 공인 IP로 해석됐습니다 · {host}. 현장에서 확인한 IPv4 주소를 입력하세요.')
        if any(ip.is_loopback or ip.is_unspecified or ip.is_multicast or ip in local_ips
               or str(ip) == '255.255.255.255' for ip in addresses):
            raise ValueError(f'이 PC 또는 장비가 아닌 주소입니다 · {host}')
        if any(addresses & previous for previous in resolved.values()):
            raise ValueError('Jetson과 Pi가 같은 IP 주소로 해석됩니다. 실제 기기 주소를 확인하세요.')
        resolved[name] = addresses


def _connection_error(target, output):
    if isinstance(output, bytes):
        output = output.decode('utf-8', errors='replace')
    message = (output or '').lower()
    if 'connection refused' in message:
        detail = 'SSH 포트 22에서 연결을 거부했습니다. 해당 장비 IP와 SSH 서비스(sshd)를 확인하세요.'
    elif 'timed out' in message or 'no route to host' in message or 'network is unreachable' in message:
        detail = 'SSH 연결 시간이 초과됐거나 통신 경로가 없습니다. 장비 전원·같은 네트워크·IPv4 주소를 확인하세요.'
    elif 'host key verification failed' in message or 'host identification has changed' in message:
        detail = 'SSH 호스트 키를 신뢰할 수 없습니다. 실제 장비의 지문을 대조한 뒤 등록 상태를 확인하세요.'
    elif 'permission denied' in message or 'agent refused' in message:
        detail = '전용 공개키 인증에 실패했습니다. 계정과 전용키 등록 상태를 확인하세요.'
    elif 'could not resolve hostname' in message or 'name or service not known' in message:
        detail = '장비 호스트 이름을 해석할 수 없습니다. 현장 IPv4 주소를 확인하세요.'
    else:
        detail = 'SSH 연결에 실패했습니다. 장비 주소, SSH 서비스와 전용키 등록 상태를 확인하세요.'
    return RuntimeError(f'{target} · {detail}')


def verify_registered_access(settings, env, sensor_only=False):
    """Check the dedicated identity once using the already-unlocked agent."""
    names = DEVICE_NAMES[:1] if sensor_only else DEVICE_NAMES
    for name in names:
        target = settings[name]
        _host(target)
        args = batch(['ssh.exe', '-T', '-o', 'HostKeyAlgorithms=ssh-ed25519', target, 'true'], env)
        try:
            result = subprocess.run(args, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=subprocess.PIPE, timeout=15)
        except subprocess.TimeoutExpired as exc:
            raise _connection_error(target, b'timed out') from exc
        except OSError as exc:
            raise RuntimeError('Git for Windows SSH를 시작하지 못했습니다.') from exc
        if result.returncode:
            raise _connection_error(target, result.stderr)
        print(f'{target} · 등록된 전용키 로그인 확인', flush=True)


def range_calibration_matches(settings):
    """The operator's surveyed camera profile must be bound to this device."""
    target = settings.get('JETSON_01_SSH_TARGET')
    robot = settings.get('AGV_JETSON_01', 'physical-1')
    return bool(target and robot
                and settings.get('AGV_RANGE_CALIBRATION_TARGET') == target
                and settings.get('AGV_RANGE_CALIBRATION_ROBOT') == robot)


def _base_environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('SSH_')}
    env.update(HOME=str(Path.home()), LANG='C.UTF-8', LC_ALL='C.UTF-8', SSH_ASKPASS_REQUIRE='never')
    return env


def _public_key():
    raw = KEY.with_suffix('.pub').read_text(encoding='utf8').split()
    if len(raw) < 2 or raw[0] != 'ssh-ed25519' or not re.fullmatch('[A-Za-z0-9+/]{68}', raw[1]):
        raise ValueError('전용 ED25519 공개키를 확인하세요.')
    return raw[1]


def _registration_record(target, public):
    return _target_identity(target) + '|' + sha256(public.encode('ascii')).hexdigest()


def setup():
    """Explicit commissioning only. Never invoked on background reconnect."""
    old = dotenv_values(SETTINGS, interpolate=False)
    targets = {}
    for name, device in zip(DEVICE_NAMES, ('Jetson', 'Pi')):
        current = old.get(name, '')
        value = input(f'{device} 계정@주소 [{current}] (Enter 유지, 이번 등록 건너뛰기 -) > ').strip()
        if value == '-':
            continue
        target = value or current
        if target:
            _host(target)
            targets[name] = target
    if not targets:
        print('이번에 등록할 장비가 없습니다.')
        return
    updates = dict(targets)
    if 'PI_SSH_TARGET' in updates:
        port = input('Pi MQTT 포트 [{}] > '.format(old.get('PI_MQTT_PORT', 1883))).strip()
        updates['PI_MQTT_PORT'] = port or old.get('PI_MQTT_PORT', '1883')
        ssh_args(updates)
    if KEY.exists() != KEY.with_suffix('.pub').exists():
        raise ValueError('전용 개인키와 공개키 파일이 불완전합니다. 기존 키를 확인하세요.')
    public = _public_key() if KEY.exists() else None
    changed = set()
    for name, target in targets.items():
        try:
            same = _target_identity(old.get(name)) == _target_identity(target)
        except ValueError:
            same = False
        if not same:
            changed.add(name)
    recorded = {name for name, target in targets.items() if public and old.get(REGISTRATION_KEYS[name])
                == _registration_record(target, public)}
    pending = [name for name in targets if not public or name in changed and name not in recorded]
    for name in targets.keys() - set(pending):
        note = '전용키 등록 기록 확인' if name in recorded else '기존 주소·키 유지 (실행 시 로그인 확인)'
        print(f'{targets[name]} · {note}')
    approved = False
    if not pending:
        choice = input('기존 설정 유지 Enter / 소유자 허가 후 전용키 재등록 1 Jetson, 2 Pi, 등록 모두 > ').strip()
        if choice == '등록':
            pending = list(targets)
            approved = True
        elif choice in ('1', '2'):
            name = DEVICE_NAMES[int(choice) - 1]
            if name not in targets:
                raise ValueError('이번 등록에서 건너뛴 장비입니다.')
            pending = [name]
        elif choice:
            raise ValueError('재등록할 장비를 1, 2 또는 등록으로 선택하세요.')
    if changed or pending:
        validate_targets({**old, **updates}, registering=changed | set(pending))
    if pending:
        print('선택한 장비의 SSH 로그인 허용 목록에 이 PC의 전용 공개키를 추가합니다.')
        if not approved and input('장비 소유자의 허가를 받았으면 등록 입력 > ').strip() != '등록':
            print('등록을 취소했습니다.')
            return
        folder, env = git_bin(), _base_environment()
        keygen = str(folder / 'ssh-keygen.exe')
        if not public:
            KEY.parent.mkdir(exist_ok=True, mode=0o700)
            print('전용 키 암호를 정하고 두 번 입력하세요. 이후 실행할 때 이 암호를 한 번 입력합니다.')
            subprocess.run([keygen, '-t', 'ed25519', '-f', str(KEY), '-C', 'agv-field'], check=True, env=env)
            public = _public_key()
        if subprocess.run([keygen, '-y', '-P', '', '-f', str(KEY)], env=env,
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
            raise ValueError('빈 암호 키는 등록하지 않습니다. 전용 키에 ssh-keygen -p -f 로 암호를 설정하세요.')
        pub = shlex.quote('ssh-ed25519 ' + public + ' agv-field')
        register = ('set -eu; umask 077; mkdir -p "$HOME/.ssh"; f="$HOME/.ssh/authorized_keys"; '
                    'touch "$f"; if ! grep -Fq -- ' + shlex.quote(public) + ' "$f"; then '
                    'printf "\\n%s\\n" ' + pub + ' >> "$f"; fi')
        print('각 장비에서 ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub 로 지문을 확인하세요.')
        print('일치할 때만 yes 입력 후 해당 장비의 비밀번호를 입력하세요.')
        from dotenv import set_key
        for name in pending:
            target = targets[name]
            print('등록 중 ·', target, flush=True)
            try:
                subprocess.run([str(folder / 'ssh.exe'), '-F', '/dev/null', '-T', '-o', 'StrictHostKeyChecking=ask',
                                '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=12',
                                target, register], env=env, check=True)
            except subprocess.CalledProcessError as exc:
                # The interactive SSH process has shown its diagnostic. Do
                # not reprint its argument containing the full public key.
                raise _connection_error(target, None) from None
            except OSError:
                raise RuntimeError('Git for Windows SSH를 시작하지 못했습니다.') from None
            # Remember each successful remote registration before proceeding
            # to another device. A later failure needs only the remaining one.
            set_key(str(SETTINGS), REGISTRATION_KEYS[name], _registration_record(target, public), quote_mode='never')
            # On a new PC, sensor-only mode can start even if the Pi is offline.
            # Keep an existing pair together during address changes.
            if name == 'JETSON_01_SSH_TARGET' and not old.get(name):
                if any(key in old for key in ('AGV_LOOP_FORWARD', 'AGV_RANGE_CALIBRATION_TARGET',
                                              'AGV_RANGE_CALIBRATION_ROBOT')):
                    set_key(str(SETTINGS), 'AGV_LOOP_FORWARD', '0', quote_mode='never')
                set_key(str(SETTINGS), name, target, quote_mode='never')
                old[name] = target
    # A new registration can authorize a replacement device at the same address.
    # Require the operator to reconfirm the physical setup before reusing a profile.
    if 'JETSON_01_SSH_TARGET' in changed | set(pending) and any(
            key in old for key in ('AGV_LOOP_FORWARD', 'AGV_RANGE_CALIBRATION_TARGET', 'AGV_RANGE_CALIBRATION_ROBOT')):
        updates = dict(AGV_LOOP_FORWARD='0', AGV_RANGE_CALIBRATION_TARGET='',
                       AGV_RANGE_CALIBRATION_ROBOT='', **updates)
        print('이전 거리 보정을 해제했습니다. 현장 자세와 장비를 확인한 뒤 다시 설정하세요.')
    from dotenv import set_key
    for name, value in updates.items():
        if old.get(name) != value:
            set_key(str(SETTINGS), name, value, quote_mode='never')
    print('설정 완료 · 전용키는 실행 시 한 번만 해제합니다.')
    print('USB는 Jetson 계정이 해당 직렬 포트를 읽을 수 있어야 합니다. 실행 가이드의 USB 항목을 확인하세요.')


def batch(args, env=None):
    """Only a known host + dedicated identity may be used by unattended tasks."""
    env = os.environ if env is None else env
    if not env.get('SSH_AUTH_SOCK') or not env.get('AGV_SESSION_SSH'):
        raise RuntimeError('인증 세션을 먼저 시작하세요.')
    return [env['AGV_SESSION_SSH'], '-F', '/dev/null', '-o', 'BatchMode=yes',
            '-o', 'StrictHostKeyChecking=yes', '-o', 'ForwardAgent=no',
            '-o', 'IdentitiesOnly=yes', '-o', 'PreferredAuthentications=publickey',
            '-i', KEY.with_suffix('.pub').as_posix(), '-o', 'ServerAliveInterval=5',
            '-o', 'ServerAliveCountMax=3', '-o', 'ConnectTimeout=8',
            *[arg if arg != 'StrictHostKeyChecking=ask' else 'StrictHostKeyChecking=yes'
              for arg in args[1:]]]


@contextmanager
def unlocked():
    if not KEY.is_file() or not KEY.with_suffix('.pub').is_file():
        raise RuntimeError('장비 등록을 먼저 실행하세요.')
    folder = git_bin()
    env = _base_environment()
    env.update(SSH_AUTH_SOCK='/tmp/agv-' + secrets.token_hex(16),
               AGV_SESSION_SSH=str(folder / 'ssh.exe'))
    agent = subprocess.Popen([str(folder / 'ssh-agent.exe'), '-D', '-a', env['SSH_AUTH_SOCK']],
                             stdout=subprocess.DEVNULL, env=env)
    try:
        add = str(folder / 'ssh-add.exe')
        for _ in range(40):
            if agent.poll() is not None:
                raise RuntimeError('전용 SSH 인증 프로세스를 시작할 수 없습니다.')
            try:
                result = subprocess.run([add, '-l'], env=env, stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL, timeout=1)
            except subprocess.TimeoutExpired:
                raise RuntimeError('전용 SSH 인증 준비 시간 초과') from None
            if result.returncode == 1:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('전용 SSH 인증 준비 시간 초과')
        print('전용 키 암호를 한 번 입력하세요. 종료하려면 Ctrl+C.', flush=True)
        subprocess.run([add, KEY.as_posix()], check=True, env=env)
        yield env, agent
    finally:
        stop(agent)
