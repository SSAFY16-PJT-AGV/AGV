"""Provision a fresh PC order journal using the already paired hardware."""
import json
import os
import secrets
import sys
import ssl
import time
from server.integrated_station import _check_session
from .transit_setup import _directory, read, require, sha
from .probe import target
from .active_station import activate, active_folder


def provision(ticket, *, select=False):
    root=_directory(ticket)
    old = root/'session'
    session = secrets.token_hex(8)
    new = root/('station-'+session if select else 'west-station')
    cfg=json.loads(read(old/'session.json'))
    setup=json.loads(read(root/'setup.json'))
    previous=active_folder(root)
    require(root.resolve()==root and old.resolve()==old and not new.exists()
            and not (old/'STOP').exists() and not (previous/'STOP').exists()
            and setup['target_sha']==sha(target().encode('ascii')) and setup['ticket']==ticket
            and cfg['port']==28949 and cfg['editor_port']==8790 and 'stops' not in cfg
            and cfg['host']==setup['broker'] and not (old/'receiver.key').exists()
            and sha(read(old/'tls.zip'))==setup['archive_sha'], 'check station pairing')
    if select:
        for name in ('ca.crt','receiver.crt','server.crt','broker.crt'):
            cert=ssl._ssl._test_decode_cert(str(old/name))
            require(ssl.cert_time_to_seconds(cert['notBefore']) <= time.time()
                    and ssl.cert_time_to_seconds(cert['notAfter'])>time.time()+180,
                    '인증서 유효 기간을 확인하세요. 만료 시 새 장비 연결이 필요합니다.')
    else:
        prior=json.loads(read(root/'west-session.json'))
        require(cfg['session']==prior['previous'] and not (old/prior['session']/'submitted.json').exists(),
                'check previous station')
    new.mkdir(mode=0o700)
    # Only link static TLS material inside its original private session tree.
    # Never carry over a local command key, order ID, SQLite data or retained states.
    for name in ('ca.crt','broker.crt','broker.key','server.crt','server.key','receiver.crt',
                 'transit.acl','mosquitto.conf'):
        src=old/name
        require(src.resolve()==src and src.is_file() and src.stat().st_size>0,'missing station material')
        os.link(src,new/name)
    cfg['session']=session
    with (new/'session.json').open('x',encoding='utf8') as f:
        json.dump(cfg,f)
    _check_session(new,cfg,'02')
    if select:
        activate(root,session)
    print('Fresh PC order session ready. No dispatch.')
    return new


if __name__=='__main__':
    provision(sys.argv[1])
