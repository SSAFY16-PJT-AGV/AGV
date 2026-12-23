"""Build an offline AGV02 workspace. No device ID, logs or field confirmations are created."""
import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import subprocess
import zipfile


HERE = Path(__file__).resolve().parent
BASE = 'e8954d6a98c49a32678709b6831a4fbc100107ff'
FILES = ('patch_plan.py', 'survey02.py', 'survey_start02.py', 'loop02.py',
         'patches02.json', 'physical-2.json', 'README.md')


def write_new(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('xb') as out:
        out.write(data)


def prepare(repo, dest):
    """Use a separate, new directory so previous device data cannot be replaced."""
    repo = repo.resolve()
    dest = dest.resolve()
    if dest.exists() or repo == dest or repo in dest.parents:
        raise ValueError('choose an unused destination outside the repository')
    routes = repo / 'mapping' / 'patch_routes' / 'routes.json'
    book = json.loads(routes.read_text(encoding='utf-8'))
    name = 'maps/mat_ssafy_v3.json'
    raw = (repo / name).read_bytes().replace(b'\r\n', b'\n')
    if (book['map'] != 'mat_ssafy_v3' or book['source'] != name
            or hashlib.sha256(raw).hexdigest() != book['sha256_lf']
            or len(book['routes']) != 112):
        raise ValueError('map and patch routes must match')
    # The original unit's visit history uses a byte-level hash of the CRLF map.
    deployed = raw.replace(b'\n', b'\r\n')
    book['map_sha256'] = hashlib.sha256(deployed).hexdigest()
    if book['map_sha256'] != '752eaec930a810f38d67af55fe0641b09a63a0a092cdbbc430d328ad44f7c57e':
        raise ValueError('unverified map for this calibration')
    # The team branch now also contains AGV01 steering and gripper changes.
    # Reproduce the AGV02 trial using the actual revision, never whichever
    # controller happens to be in the caller's working tree.
    try:
        archive = subprocess.check_output(
            ['git', '-C', str(repo), 'archive', '--format=zip', BASE, '--', 'agv'])
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError('requires Git history containing ' + BASE)
    with zipfile.ZipFile(io.BytesIO(archive)) as bundle:
        source = {}
        for name in bundle.namelist():
            path = PurePosixPath(name)
            if not path.parts or path.parts[0] != 'agv' or '..' in path.parts:
                raise ValueError('invalid AGV source path')
            if ((path.suffix == '.py' and 'tests' not in path.parts)
                    or name in ('agv/config/explore.json', 'agv/config/perception.json')):
                source[name] = bundle.read(name)
    for required in ('explore.py', 'nav/navmap.py', 'tools/teach_shelf.py', 'linecam.py'):
        if 'agv/' + required not in source:
            raise ValueError('missing agv/' + required)
    dest.mkdir(mode=0o700)
    base = dest / 'agv-e8954d6'
    for name, contents in source.items():
        write_new(base / name, contents)
    name = 'maps/mat_ssafy_v3.json'
    write_new(base / name, deployed)
    write_new(dest / 'full-map02.json', json.dumps(book, ensure_ascii=False).encode('utf-8'))
    for name in FILES:
        write_new(dest / name, (HERE / name).read_bytes())
    print('AGV02 offline files ready:', dest)
    print('No device ID, visits, private motion references or motor commands provided.')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path, help='new folder outside this checkout')
    args = parser.parse_args()
    prepare(HERE.parents[1], args.destination)
