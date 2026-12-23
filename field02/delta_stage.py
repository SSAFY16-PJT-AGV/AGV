"""Transport only the two changed sources. Keep the full INSTALL ZIP checks."""
import hashlib
import io
import json
import re
import zipfile


_UPDATED = ('agv/link/controller.py', 'agv/nav/navigator.py')
_READ = 'raw=sys.stdin.buffer.read(size)'
_ROOTS = ('agv', 'maps', 'paho', 'paho_mqtt-1.6.1.dist-info')


# Inserted after the original robot, session and TLS checks. Only the original
# installer may create the new directory. No imports or code from the old one.
_RESTORE = r"""
import stat
def read_previous(name, length):
    # Walk under this session without following symlinks, including ancestors.
    flags=os.O_RDONLY|os.O_NOFOLLOW
    folder=os.open(str(session), flags|os.O_DIRECTORY)
    try:
        parts=name.split('/')
        for part in [previous_folder]+parts[:-1]:
            child=os.open(part, flags|os.O_DIRECTORY, dir_fd=folder)
            os.close(folder)
            folder=child
        fd=os.open(parts[-1], flags|os.O_NONBLOCK, dir_fd=folder)
        with os.fdopen(fd,'rb') as stream:
            info=os.fstat(fd)
            check(stat.S_ISREG(info.st_mode) and info.st_size==length)
            return stream.read(length+1)
    finally:
        os.close(folder)

wire=sys.stdin.buffer.read(delta_size)
check(len(wire)==delta_size and hashlib.sha256(wire).hexdigest()==delta_sha)
buffer=io.BytesIO()
with zipfile.ZipFile(io.BytesIO(wire)) as diff:
    check(diff.namelist()==list(updated_files)+['manifest.json'])
    manifest=json.loads(diff.read('manifest.json').decode('utf8'))
    check(manifest['archive']==digest and manifest['size']==size)
    with zipfile.ZipFile(buffer,'w',zipfile.ZIP_DEFLATED) as outzip:
        for name,length,expected,when,system,attrs in manifest['files']:
            block=diff.read(name) if name in updated_files else read_previous(name,length)
            check(len(block)==length and hashlib.sha256(block).hexdigest()==expected)
            entry=zipfile.ZipInfo(name,tuple(when))
            entry.create_system=system
            entry.external_attr=attrs
            outzip.writestr(entry,block,compress_type=zipfile.ZIP_DEFLATED)
raw=buffer.getvalue()
check(len(raw)==size and hashlib.sha256(raw).hexdigest()==digest)
"""


def delta_install(data, program, previous_folder):
    """Return wire bytes and installer. Keep size/digest set to the full bundle."""
    if (type(previous_folder) is not str or
            not re.fullmatch('station-[a-zA-Z0-9_-]{8}', previous_folder)):
        raise ValueError('invalid previous station folder')
    if program.count(_READ) != 1:
        raise ValueError('unexpected receiver archive reader')
    manifest = dict(archive=hashlib.sha256(data).hexdigest(), size=len(data), files=[])
    reduced = io.BytesIO()
    with zipfile.ZipFile(io.BytesIO(data)) as src, \
            zipfile.ZipFile(reduced, 'w', zipfile.ZIP_DEFLATED) as wire:
        names = src.namelist()
        if len(set(names)) != len(names) or not set(_UPDATED).issubset(names):
            raise ValueError('incomplete or ambiguous receiver bundle')
        for entry in src.infolist():
            name = entry.filename
            parts = name.split('/')
            if (entry.orig_filename != name or len(parts) < 2 or parts[0] not in _ROOTS or '\\' in name
                    or any(p in ('', '.', '..') for p in parts)
                    or entry.compress_type != zipfile.ZIP_DEFLATED):
                raise ValueError('unexpected receiver member')
            block = src.read(entry)
            manifest['files'].append([name, len(block), hashlib.sha256(block).hexdigest(),
                                      entry.date_time, entry.create_system, entry.external_attr])
        for name in _UPDATED:
            wire.writestr(name, src.read(name))
        wire.writestr('manifest.json', json.dumps(manifest, separators=(',', ':')))
    payload = reduced.getvalue()
    header = ('previous_folder=%r\nupdated_files=%r\ndelta_size=%d\ndelta_sha=%r\n'
              % (previous_folder, _UPDATED, len(payload), hashlib.sha256(payload).hexdigest()))
    return payload, program.replace(_READ, header+_RESTORE)
