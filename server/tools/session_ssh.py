"""Single, private OpenSSH agent for a field session. Never store passwords."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import subprocess
import time

from dotenv import dotenv_values

from server.tools.pi_control import ROOT, ssh_args, stop
from server.transit_identity import transit_robot

KEY = Path.home() / '.ssh' / 'agv_field_ed25519'
SETTINGS = ROOT / '.env.pi'
TARGET = re.compile(r'[A-Za-z_][A-Za-z0-9_.-]*@[A-Za-z0-9][A-Za-z0-9.-]{0,252}', re.ASCII)


def git_bin():
    """Use the same MSYS runtime for ssh, ssh-agent and ssh-add."""
    git = shutil.which('git')
    if not git:
        raise RuntimeError('Git for Windows와 OpenSSH를 설치하세요.')
    folder = Path(subprocess.check_output([git, '--exec-path'], text=True).strip()).parents[2] / 'usr/bin'
    if not all((folder / tool).is_file() for tool in ('ssh.exe', 'ssh-agent.exe', 'ssh-add.exe')):
        raise RuntimeError('OpenSSH가 포함된 Git for Windows를 설치하세요.')
    return folder


def check_vehicle(settings, slot):
    """Never infer the second Jetson from a first-slot address or a missing ID."""
    robot = transit_robot(slot)
    other = '01' if slot == '02' else '02'
    target = settings.get('JETSON_' + slot + '_SSH_TARGET') or ''
    if (not TARGET.fullmatch(target) or settings.get('AGV_JETSON_' + slot, 'physical-1') != robot
            or settings.get('AGV_JETSON_' + other) == robot):
        raise ValueError(f'통합 주행에는 {slot}번 SSH 대상과 {robot} 등록이 필요합니다.')
    host = target.rsplit('@', 1)[-1].lower()
    for key in ('JETSON_' + other + '_SSH_TARGET', 'PI_SSH_TARGET'):
        peer = settings.get(key) or ''
        if peer and peer.rsplit('@', 1)[-1].lower() == host:
            raise ValueError('두 Jetson과 Pi 주소는 서로 달라야 합니다.')
    return target


def load_settings(sensor_only=False, *, slot='01'):
    settings = dotenv_values(SETTINGS, interpolate=False)
    transit_robot(slot)
    if not TARGET.fullmatch(settings.get('JETSON_' + slot + '_SSH_TARGET') or ''):
        raise ValueError('먼저 장비 등록에서 Jetson 주소를 입력하세요.')
    if not sensor_only:
        ssh_args(settings)
    return settings


def _base_environment():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('SSH_')}
    env.update(HOME=str(Path.home()), LANG='C.UTF-8', LC_ALL='C.UTF-8', SSH_ASKPASS_REQUIRE='never')
    return env


def setup(*, slot='01'):
    """Explicit commissioning only. Never invoked on background reconnect."""
    robot = transit_robot(slot)
    jetson = 'JETSON_' + slot + '_SSH_TARGET'
    old = dotenv_values(SETTINGS, interpolate=False)
    updates = {}
    for name, device in [(jetson, 'Jetson ' + slot), ('PI_SSH_TARGET', 'Pi')]:
        current = old.get(name, '')
        target = input(f'{device} 계정@주소 [{current}] (Enter 유지, Pi 없이 센서만 쓰려면 Pi 입력 생략) > ').strip() or current
        if not target and device == 'Pi':
            continue
        if not TARGET.fullmatch(target or ''):
            raise ValueError('장비 주소는 사용자@IP 또는 사용자@호스트 형식입니다.')
        updates[name] = target
    if 'PI_SSH_TARGET' in updates:
        port = input('Pi MQTT 포트 [{}] > '.format(old.get('PI_MQTT_PORT', 1883))).strip()
        updates['PI_MQTT_PORT'] = port or old.get('PI_MQTT_PORT', '1883')
        ssh_args(updates)
    if slot == '02':
        updates['AGV_JETSON_02'] = old.get('AGV_JETSON_02', robot)
        check_vehicle({**old, **updates}, slot)
    folder = git_bin()
    env = _base_environment()
    print('이 PC의 전용 공개키를 위 장비의 로그인 허용 목록에 추가합니다.')
    print('개인키는 이 PC의 ~/.ssh 아래 보관합니다. 장비의 USB 권한은 변경하지 않습니다.')
    if input('장비 소유자의 허가를 받았으면 등록 입력 > ').strip() != '등록':
        print('등록을 취소했습니다.')
        return
    keygen = shutil.which('ssh-keygen.exe') or str(folder / 'ssh-keygen.exe')
    if not KEY.exists():
        KEY.parent.mkdir(exist_ok=True, mode=0o700)
        print('전용 키 암호를 정하고 두 번 입력하세요. 이후 실행할 때 이 암호를 한 번 입력합니다.')
        subprocess.run([keygen, '-t', 'ed25519', '-f', str(KEY), '-C', 'agv-field'], check=True, env=env)
    if subprocess.run([keygen, '-y', '-P', '', '-f', str(KEY)], env=env,
                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0:
        raise ValueError('빈 암호 키는 등록하지 않습니다. 전용 키에 ssh-keygen -p -f 로 암호를 설정하세요.')
    raw = KEY.with_suffix('.pub').read_text(encoding='utf8').split()
    if len(raw) < 2 or raw[0] != 'ssh-ed25519' or not re.fullmatch('[A-Za-z0-9+/]{68}', raw[1]):
        raise ValueError('전용 ED25519 공개키를 확인하세요.')
    pub = shlex.quote('ssh-ed25519 ' + raw[1] + ' agv-field')
    register = ('set -eu; umask 077; mkdir -p "$HOME/.ssh"; f="$HOME/.ssh/authorized_keys"; '
                'touch "$f"; if ! grep -Fq -- ' + shlex.quote(raw[1]) + ' "$f"; then '
                'printf "\\n%s\\n" ' + pub + ' >> "$f"; fi')
    print('각 장비에서 ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub 로 지문을 확인하세요.')
    print('일치할 때만 yes 입력 후 해당 장비의 비밀번호를 입력하세요.')
    for name in (jetson, 'PI_SSH_TARGET'):
        if name not in updates:
            continue
        print('등록 중 ·', updates[name], flush=True)
        subprocess.run([str(folder / 'ssh.exe'), '-F', '/dev/null', '-T', '-o', 'StrictHostKeyChecking=ask',
                        '-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'ConnectTimeout=12',
                        updates[name], register], env=env, check=True)
    from dotenv import set_key
    for name, value in updates.items():
        set_key(str(SETTINGS), name, value, quote_mode='never')
    print('등록 완료 · 이 PC에서만 사용하는 .env.pi에 주소를 저장했습니다.')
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
            if subprocess.run([add, '-l'], env=env, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL).returncode == 1:
                break
            time.sleep(.1)
        else:
            raise RuntimeError('전용 SSH 인증 준비 시간 초과')
        print('전용 키 암호를 한 번 입력하세요. 종료하려면 Ctrl+C.', flush=True)
        subprocess.run([add, KEY.as_posix()], check=True, env=env)
        yield env, agent
    finally:
        stop(agent)
