"""In-memory tests of the archive reader only, without executing INSTALL."""
import ast
import hashlib
import io
import json
import stat
from types import SimpleNamespace
import unittest
import zipfile

from field02 import delta_stage as delta
from field02 import receiver_stage, stage


FOLDER = 'station-abcdefgh'
PHOTO, RED = b'west photo', b'red photo'


def sha(data):
    return hashlib.sha256(data).hexdigest()


def archive(files):
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, 'w', zipfile.ZIP_DEFLATED) as output:
        for name, data in files.items():
            output.writestr(name, data)
    return memory.getvalue()


class ReadOnly:
    """A virtual descriptor tree for testing Linux openat from Windows."""
    O_RDONLY, O_NOFOLLOW, O_DIRECTORY, O_NONBLOCK = 0, 1, 2, 4

    def __init__(self, files, mode):
        self.files, self.mode, self.reads = files, mode, []

    def open(self, name, flags, dir_fd=None):
        if flags not in (3, 5) or '/' in name or name in ('.', '..'):
            raise AssertionError('unsafe open')
        path = (dir_fd or ())+(name,)
        if flags == 5:
            if path[:2] != ('session', FOLDER):
                raise AssertionError('outside previous folder')
            return '/'.join(path[2:])
        return path

    def fdopen(self, fd, mode):
        if mode != 'rb':
            raise AssertionError('not read only')
        self.reads.append(fd)
        return io.BytesIO(self.files[fd])

    def fstat(self, fd):
        return SimpleNamespace(st_mode=self.mode, st_size=len(self.files[fd]))

    def close(self, folder):
        pass


class DeltaTest(unittest.TestCase):
    def setUp(self):
        self.files = {'agv/nav/navigator.py': b'navigator = True',
                      'agv/link/controller.py': b'controller = True',
                      'maps/map.json': b'{}', 'agv/runner.py': b'run = False'}
        self.data = archive(self.files)
        self.base = {k: v for k, v in self.files.items() if k not in delta._UPDATED}
        self.program = receiver_stage.INSTALL.replace(
            'ref=sys.stdin.buffer.read(photo_size)',
            'ref=sys.stdin.buffer.read(photo_size)\nred=sys.stdin.buffer.read(9)\n'
            'check(hashlib.sha256(red).hexdigest()==%r)' % sha(RED))

    def restore(self, mode=stat.S_IFREG, corrupt=False, digest=None):
        payload, program = delta.delta_install(self.data, self.program, FOLDER)
        ast.parse(program, feature_version=(3, 6))
        self.assertIn("check(hashlib.sha256((session/'tls.zip').read_bytes()).hexdigest()==tls)", program)
        self.assertIn("root=Path(tempfile.mkdtemp(prefix='station-',dir=str(session)))", program)
        source = program[program.index('previous_folder='):program.index('root=Path(tempfile')]
        if corrupt:
            payload = bytes([payload[0] ^ 1])+payload[1:]
        tree = ReadOnly(self.base, mode)
        reader = io.BytesIO(payload+PHOTO+RED)
        env = dict(os=tree, session='session', sys=SimpleNamespace(stdin=SimpleNamespace(buffer=reader)),
                   io=io, json=json, zipfile=zipfile, hashlib=hashlib,
                   size=len(self.data), digest=digest or sha(self.data), check=self.assertTrue,
                   photo_size=len(PHOTO), photo_sha=sha(PHOTO))
        exec(source, env)
        self.assertEqual(env['raw'], self.data)
        self.assertEqual((env['ref'], env['red'], reader.read()), (PHOTO, RED, b''))
        self.assertCountEqual(tree.reads, self.base)
        return payload

    def test_only_two_files_and_manifest_transferred(self):
        with zipfile.ZipFile(io.BytesIO(self.restore())) as diff:
            self.assertEqual(diff.namelist(), list(delta._UPDATED)+['manifest.json'])
            manifest = json.loads(diff.read('manifest.json'))
            self.assertEqual([r[0] for r in manifest['files']], list(self.files))

    def test_tampering_or_non_regular_sources_stop_before_install(self):
        for kwargs in (dict(mode=stat.S_IFLNK), dict(mode=stat.S_IFIFO),
                       dict(corrupt=True), dict(digest='0'*64)):
            with self.assertRaises(AssertionError):
                self.restore(**kwargs)
        self.base['maps/map.json'] = b'[]'
        with self.assertRaises(AssertionError):
            self.restore()
        del self.base['maps/map.json']
        with self.assertRaises(KeyError):
            self.restore()

    def test_invalid_previous_or_bundle_path_and_wrong_template(self):
        for folder in ('station-../../file', '../'+FOLDER, FOLDER+'/foo', '', None):
            with self.assertRaises(ValueError):
                delta.delta_install(self.data, self.program, folder)
        for name in ('agv/../x', 'agv//x', 'maps/./x', '/agv/x', 'agv/x\\y', 'other/x'):
            # Windows normalizes backslashes on ZIP creation. Set both path
            # records after serialization to actually exercise this case.
            raw = archive(dict(self.files, **{name: b'x'})).replace(b'agv/x/y', b'agv/x\\y')
            with self.subTest(name=name), self.assertRaises(ValueError):
                delta.delta_install(raw, self.program, FOLDER)
        with self.assertRaises(ValueError):
            delta.delta_install(self.data, 'pass', FOLDER)
        with self.assertRaises(ValueError):
            delta.delta_install(archive(self.base), self.program, FOLDER)

    def test_local_station_archive_if_available(self):
        if not (stage.ROOT/'.venv/jetson-check-deps/paho/mqtt/client.py').is_file():
            self.skipTest('local Jetson dependencies unavailable')
        self.data = stage.bundle()
        with zipfile.ZipFile(io.BytesIO(self.data)) as full:
            self.base = {n: full.read(n) for n in full.namelist() if n not in delta._UPDATED}
        self.assertLess(len(self.restore()), len(self.data))


if __name__ == '__main__':
    unittest.main()
