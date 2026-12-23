"""Resolve one local order journal. A broken selection must never fall back."""
import json
import os
import re
import tempfile


def _json(path):
    if path.resolve(strict=True)!=path or path.stat().st_size>4096:
        raise ValueError('invalid station selection')
    obj=json.loads(path.read_bytes())
    if type(obj) is not dict:
        raise ValueError('invalid station record')
    return obj


def _checked(parent, session):
    if not isinstance(session,str) or not re.fullmatch('[0-9a-f]{16}',session):
        raise ValueError('invalid station ID')
    folder=parent/('station-'+session)
    if _json(folder/'session.json').get('session')!=session:
        raise ValueError('station ID changed')
    return folder


def active_folder(parent):
    pointer=parent/'active-station.json'
    if pointer.exists() or pointer.is_symlink():
        info=_json(pointer)
        if set(info)!={'session'}:
            raise ValueError('invalid station selection')
        return _checked(parent,info['session'])
    west=parent/'west-station'
    return west if west.is_dir() else parent/'session'


def activate(parent,session):
    folder=_checked(parent,session)
    with tempfile.NamedTemporaryFile(dir=parent,mode='w',encoding='ascii',delete=False) as out:
        json.dump(dict(session=session),out)
    os.replace(out.name,parent/'active-station.json')
    return folder
