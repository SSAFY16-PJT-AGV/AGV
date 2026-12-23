"""Temporary WLAN power management only. SSH and sudo own the console."""
import shlex
import subprocess
import time
from .probe import target, STATE


PROGRAM = r"""
import os, sys, subprocess, re, shutil
from pathlib import Path
rid=Path.home()/'AGV/agv/config/robot_id'
if [s.strip() for s in rid.read_text().splitlines() if s.strip() and not s.startswith('#')]!=['physical-2']:
    sys.exit('Unexpected vehicle')
peer=os.environ['SSH_CONNECTION'].split()[0]
route=subprocess.check_output([shutil.which('ip') or '/sbin/ip','route','get',peer]).decode().split()
if 'dev' not in route or route[route.index('dev')+1]!='wlan0':
    sys.exit('Not using wlan0')
iw=next(f for f in ('/sbin/iw','/usr/sbin/iw','/usr/bin/iw') if os.path.isfile(f))
def power():
    v=subprocess.check_output([iw,'dev','wlan0','get','power_save']).decode().strip()
    print(v,flush=True)
    return v
if power()=='Power save: on':
    subprocess.check_call(['sudo','--',iw,'dev','wlan0','set','power_save','off'])
if power()!='Power save: off':
    sys.exit('No change verified')
print('Jetson 02 wlan0 active. No persistent changes.',flush=True)
"""


def main():
    print('Jetson 2번 · wlan0 절전만 일시 해제합니다. SSH와 sudo 암호는 이 터미널에서만 입력하세요.',flush=True)
    subprocess.run(['ssh.exe','-t','-o','StrictHostKeyChecking=yes','-o','ForwardAgent=no',
                    '-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=25',target(),
                    'python3 -IBu -c '+shlex.quote(PROGRAM)],check=True)
    (STATE / ('wifi-off-%d.txt'%time.time_ns())).write_text('physical-2 wlan0 power_save off verified\n')
    print('일시 해제 확인 완료. 재측정합니다.',flush=True)


if __name__=='__main__':
    main()
