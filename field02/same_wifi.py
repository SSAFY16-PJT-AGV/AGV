"""Use the already connected Wi-Fi profile only. No profile edits or new secrets."""
import shlex
import subprocess
import time
from .probe import target, STATE


PROGRAM = r"""
import os, sys, subprocess, re, time, shutil
from pathlib import Path
os.environ['LC_ALL']='C'
rid=Path.home()/'AGV/agv/config/robot_id'
if [s.strip() for s in rid.read_text().splitlines() if s.strip() and not s.startswith('#')]!=['physical-2']:
    sys.exit(20)
peer=os.environ['SSH_CONNECTION'].split()[0]
route=subprocess.check_output([shutil.which('ip') or '/sbin/ip','route','get',peer]).decode().split()
if 'dev' not in route or route[route.index('dev')+1]!='wlan0':
    sys.exit(20)
nm=shutil.which('nmcli')
iw=shutil.which('iw') or '/sbin/iw'
if not nm: sys.exit(21)
def read(*args):
    return subprocess.check_output(list(args),timeout=12,stderr=subprocess.DEVNULL).decode('utf8')
def current():
    raw=read(iw,'dev','wlan0','link')
    ssid=re.search(r'^\s*SSID: (.+)$',raw,re.M)
    mhz=re.search(r'freq:\s+(\d+)',raw)
    if not ssid or not mhz: return None,0
    return ssid.group(1),int(mhz.group(1))
def profile():
    entries=read(nm,'-t','-f','UUID,DEVICE','connection','show','--active').splitlines()
    ids=[s.split(':')[0] for s in entries if re.fullmatch('[a-fA-F0-9-]{36}:wlan0',s)]
    if len(ids)!=1: sys.exit(21)
    return ids[0]
def candidates(rows, ssid):
    found=[]
    for line in rows.splitlines():
        row=re.fullmatch(r'((?:[a-fA-F0-9]{2}:){5}[a-fA-F0-9]{2}):(\d+)(?: MHz)?:(\d+):([^:]*):(.*)',line)
        if row and row.group(5)==ssid:
            mac,freq,signal,security,_=row.groups()
            found.append((int(signal),int(freq),mac,security))
    return found
ssid, freq=current()
uuid=profile()
if not ssid:sys.exit(21)
print('wlan0 active %d MHz'%freq,flush=True)
if 5000<=freq<5900:sys.exit(0)
if not 2400<=freq<=2500:sys.exit(21)
live=re.search(r'Connected to ([:0-9A-Fa-f]{17})',read(iw,'dev','wlan0','link'))
if not live:sys.exit(21)
def cached():
    args=[nm,'-t','-e','no','-f','BSSID,FREQ,SIGNAL,SECURITY,SSID','device','wifi','list','ifname','wlan0']
    try:
        return candidates(read(*(args+['--rescan','no'])),ssid)
    except subprocess.SubprocessError:
        return candidates(read(*args),ssid)
entries=cached()
active=[entry for entry in entries if entry[2].lower()==live.group(1).lower()]
if not active:sys.exit(21)
targets=[entry for entry in entries if 5000<=entry[1]<5900 and entry[3]==active[0][3]]
if not targets:
    print('No matching 5 GHz candidate in the current Wi-Fi list. Kept original connection.',flush=True)
    sys.exit(22)
signal,five,mac,_=max(targets)
print('Same network / security, 5 GHz candidate %d MHz, signal %d/100'%(five,signal),flush=True)
if signal<35:sys.exit(23)
if profile()!=uuid or current()!=(ssid,freq):sys.exit(21)
print('Reusing current profile only. No password or profile will be saved.',flush=True)
rc=subprocess.call(['sudo','--',nm,'-w','18','connection','up','uuid',uuid,'ifname','wlan0','ap',mac],stdout=subprocess.DEVNULL)
time.sleep(2)
new,band=current()
print('wlan0 after request: %d MHz'%band,flush=True)
if new!=ssid or not 5000<=band<5900 or profile()!=uuid:sys.exit(24)
"""


def main():
    print('Jetson 02 · 같은 Wi-Fi와 같은 보안 방식의 5 GHz 신호가 확인될 때만 전환합니다.',flush=True)
    code=subprocess.call(['ssh.exe','-t','-o','StrictHostKeyChecking=yes','-o','ForwardAgent=no',
                          '-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=25',
                          '-o','ServerAliveInterval=12','-o','ServerAliveCountMax=4',target(),
                          'python3 -IBu -c '+shlex.quote(PROGRAM)])
    msg={0:'동일한 Wi-Fi 프로필과 5 GHz 연결 확인',20:'기체 또는 경로 불일치',21:'기존 연결 확인 불가',
         22:'같은 네트워크의 5 GHz 후보 없음',23:'신호가 약해 기존 연결 유지',
         24:'요청 후 5 GHz 연결 미확인',255:'SSH 연결 확인 필요'}.get(code,'진단 오류')
    print(msg)
    (STATE/('band-%d.txt'%time.time_ns())).write_text(str(code)+' '+msg,encoding='utf8')
    return code


if __name__=='__main__':
    raise SystemExit(main())
