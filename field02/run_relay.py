"""Run the staged TeamServe loopback relay after checking broker reachability."""
import json
import shlex
import subprocess
import sys
from .transit_setup import _directory, read, require, sha
from .probe import target


def main(ticket):
    root=_directory(ticket)
    setup=json.loads(read(root/'setup.json'))
    stage=json.loads(read(root/'staged.json'))
    cfg=json.loads(read(root/'session/session.json'))
    require(stage['ticket']==ticket==setup['ticket'] and cfg['host']==setup['broker']
            and cfg['port']==28949 and cfg['robot_id']=='physical-2'
            and stage['archive_sha']==setup['archive_sha']==sha(read(root/'session/tls.zip'))
            and setup['target_sha']==sha(target().encode('ascii')),'세션과 대상 확인 필요')
    files={name:sha(read(root/'session'/name)) for name in ('ca.crt','receiver.crt','relay.py')}
    script="""import sys,os,ssl,socket,hashlib,subprocess
from pathlib import Path
folder=Path.home()/'AGV-Integrated-02'/('transit-'+%r)
if folder.is_symlink() or folder.stat().st_uid!=os.getuid():
    raise RuntimeError('invalid receiver folder')
os.chdir(str(folder))
for name,digest in %r.items():
    if hashlib.sha256(Path(name).read_bytes()).hexdigest()!=digest:
        raise RuntimeError('staged relay mismatch')
host=%r
ctx=ssl.create_default_context(cafile='ca.crt')
ctx.load_cert_chain('receiver.crt','receiver.key')
with socket.create_connection((host,28949),timeout=6) as s:
    with ctx.wrap_socket(s,server_hostname=host) as conn:
        print('TLS OK',conn.version(),flush=True)
os.execv(sys.executable,[sys.executable,'-IBu','relay.py','receiver.key'])
"""%(ticket,files,cfg['host'])
    return subprocess.call(['ssh.exe','-tt','-e','none','-o','StrictHostKeyChecking=yes',
                           '-o','HostKeyAlgorithms=ssh-ed25519','-o','ForwardAgent=no',
                           '-o','ConnectTimeout=25','-o','ServerAliveInterval=10',
                           '-o','ServerAliveCountMax=3',target(),'python3 -IBu -c '+shlex.quote(script)])


if __name__=='__main__':
    raise SystemExit(main(sys.argv[1]))
