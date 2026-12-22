"""Send only the team's camera and patch detector if the Jetson has no checkout."""
import ast
import json


def _parts(path, names):
    # hw.py also defines motor drivers. Do not send those definitions or
    # import robot modules on the PC to assemble this package.
    code = path.read_text(encoding='utf-8')
    lines = code.splitlines(keepends=True)
    definitions = {node.name: node for node in ast.parse(code).body
                   if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
    return '\n'.join(''.join(lines[definitions[name].lineno - 1:definitions[name].end_lineno])
                     for name in names)


def camera_files(root):
    folder = root / 'agv'
    hw = 'import cv2\n' + _parts(folder / 'hw.py', ('gst_pipeline', 'GstCamera', 'open_camera'))
    path = folder / 'linecam.py'
    config = next(ast.literal_eval(node.value) for node in ast.parse(path.read_text('utf-8')).body
                  if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                  and node.targets[0].id == 'DEFAULT_CONFIG')
    defaults = {k: config[k] for k in ('line', 'patch')}
    linecam = ('import copy, cv2, numpy as np\nDEFAULT_CONFIG = %r\n' % defaults
               + _parts(path, ('merge_config', '_runs', 'Analysis', 'line_thresholds',
                               '_offmat_sides', '_patch_stripes', '_local_stem',
                               '_boundary_patch', 'analyze', 'PatchTracker')))
    overrides = json.loads((folder / 'config/explore.json').read_text(encoding='utf-8'))
    settings = {k: overrides[k] for k in ('camera', 'line', 'patch') if k in overrides}
    data = json.dumps([hw, linecam, json.dumps(settings)]).encode('ascii')
    return str(len(data)).encode('ascii') + b'\n' + data


# Python 3.6 on the Jetson. No package manager, privileged operations or
# writes to ~/AGV. The reader still uses the same NEXT/RANGE protocol.
_BOOTSTRAP = r"""
import json, os, sys, tempfile
from pathlib import Path

def observe(folder):
    os.chdir(str(folder))
    sys.path.insert(0, str(folder))
    if not survey:
        sys.modules['agv.arm'] = None  # Ordinary sessions need no servo connection.
    exec(compile(reader, 'jetson_reader.py', 'exec'), {'__name__': '__main__'})

checkout = Path.home() / 'AGV'
files = ('agv/hw.py', 'agv/linecam.py', 'agv/config/explore.json')
if all((checkout / name).is_file() for name in files):
    print('AGV_CAMERA installed', flush=True)
    observe(checkout)
else:
    print('AGV_CAMERA temporary', flush=True)
    size = int(sys.stdin.buffer.readline(10))
    if not 0 < size <= 131072:
        raise ValueError('Invalid camera package size')
    data = sys.stdin.buffer.read(size)
    if len(data) != size:
        raise EOFError('Incomplete camera package')
    sources = json.loads(data.decode('ascii'))
    if len(sources) != len(files):
        raise ValueError('Incomplete camera package')
    with tempfile.TemporaryDirectory(prefix='agv-camera-') as directory:
        folder = Path(directory)
        (folder / 'agv/config').mkdir(parents=True)
        (folder / 'agv/__init__.py').touch()
        for name, source in zip(files, sources):
            (folder / name).write_text(source, encoding='utf-8')
        original = os.getcwd()
        try:
            observe(folder)
        finally:
            os.chdir(original)
"""


def session_reader(reader, *, survey=False):
    return ('reader = %r\nsurvey = %r\n' % (reader, survey) + _BOOTSTRAP).encode('ascii')
