"""Read only the known device's interface counters and measure existing SSH latency."""
import json
import shlex
import subprocess
import time

from .probe import STATE, target


DIAGNOSTICS = r"""
import os, sys, time, shutil, json, subprocess, re, signal
from pathlib import Path
signal.alarm(110)
rid=Path.home()/'AGV/agv/config/robot_id'
if [s.strip() for s in rid.read_text().splitlines() if s.strip() and not s.startswith('#')]!=['physical-2']:
    raise RuntimeError('Wrong vehicle identity')
def read(path):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return ''
def call(*cmd):
    exe=shutil.which(cmd[0]) or '/sbin/'+cmd[0]
    try:
        out=subprocess.check_output([exe]+list(cmd[1:]),timeout=2,stderr=subprocess.DEVNULL)
        return out.decode('utf8','ignore')
    except (OSError,subprocess.SubprocessError):
        return ''
def stats():
    r=dict(when=time.time(),load=os.getloadavg(),cores=os.cpu_count(),interfaces={})
    r['available_kb']=next((int(line.split()[1]) for line in read('/proc/meminfo').splitlines() if line.startswith('MemAvailable:')),None)
    r['zones_mC']={read(path.parent/'type'):t for path in Path('/sys/class/thermal').glob('thermal_zone*/temp') for t in (read(path),) if t.lstrip('-').isdigit()}
    client=os.environ['SSH_CONNECTION'].split()[0]
    route=call('ip','route','get',client).split()
    r['active']=route[route.index('dev')+1] if 'dev' in route else None
    lines=call('ss','-Htn','state','established','sport = :22').splitlines()
    r['other_ssh_peers']=sum(1 for line in lines if client+':' not in line) if lines else None
    for dev in Path('/sys/class/net').iterdir():
        iface=dev.name
        if iface=='lo' or read(dev/'operstate')!='up':continue
        info={k:read(dev/'statistics'/k) for k in ('rx_bytes','tx_bytes','rx_errors','tx_errors','rx_dropped','tx_dropped')}
        if (dev/'wireless').exists() or iface.startswith('wl'):
            info['supports_5ghz']=bool(re.search(r'\b5[1-8]\d\d MHz\b',call('iw','list')))
            w=next((line.strip().split()[1:] for line in read('/proc/net/wireless').splitlines() if line.strip().startswith(iface+':')),[])
            info['wireless_stats']=w
            info['power_save']=call('iw','dev',iface,'get','power_save').strip()
            output=call('iw','dev',iface,'link')+call('iw','dev',iface,'station','dump')
            info['link']=[line.strip() for line in output.splitlines() if re.match(r'\s*(freq:|signal|tx bitrate|rx bitrate|tx retries|tx failed|beacon loss|inactive time|expected throughput)',line)]
            if not info['power_save']:
                text=call('iwconfig',iface)
                match=re.search(r'Power Management:\s*(on|off)',text)
                if match:info['power_save']=match.group()
        r['interfaces'][iface]=info
    r['cpu_ticks']=read('/proc/stat').splitlines()[0].split()[1:9]
    return r
"""
SAMPLE = DIAGNOSTICS + r"""
print('LINK '+json.dumps(stats()),flush=True)
for i in range(18):
    if sys.stdin.buffer.readline(8)!=b'SAMPLE\n':sys.exit(1)
    print('LINK '+json.dumps(time.time()),flush=True)
    if i==17:print('LINK '+json.dumps(stats()),flush=True)
"""


def main():
    print('Jetson 02 · 네트워크 상태와 왕복 지연만 측정합니다. 설정·카메라·구동 변경 없음.', flush=True)
    args=['ssh.exe','-T','-o','StrictHostKeyChecking=yes','-o','ForwardAgent=no',
          '-o','HostKeyAlgorithms=ssh-ed25519','-o','ConnectTimeout=25',
          '-o','ServerAliveInterval=10','-o','ServerAliveCountMax=3',target(),
          'python3 -IBu -c '+shlex.quote(SAMPLE)]
    with subprocess.Popen(args,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as ssh:
        def recv():
            for line in ssh.stdout:
                if line.startswith(b'LINK '):
                    return json.loads(line[5:])
            raise RuntimeError('Jetson 2번 통신 진단이 끝나지 않았습니다.')
        data=dict(start=recv(),measurements=[])
        path=STATE/('link-%d.json'%time.time_ns())
        def save():
            path.write_text(json.dumps(data,indent=2),encoding='utf8')
        save()
        for _ in range(18):
            then=time.monotonic()
            ssh.stdin.write(b'SAMPLE\n')
            ssh.stdin.flush()
            remote=recv()
            delay=round((time.monotonic()-then)*1000,1)
            print('SSH %.1f ms'%delay,flush=True)
            data['measurements'].append(dict(delay_ms=delay,device_epoch=remote,pc_epoch=time.time()))
            save()
            time.sleep(.32)
        data['end']=recv()
        save()
        print('진단을 마쳤습니다.',flush=True)


if __name__=='__main__':
    main()
