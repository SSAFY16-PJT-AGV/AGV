"""Offline synthetic pairing receipts and isolated file-copy checks only."""
import ast
import hashlib
import io
import json
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from field02 import renew_pair as renew


OLD, NEW = 'a'*32, 'b'*32
TARGET = 'example@192.0.2.2'
BROKER = '192.0.2.1'
RELEASE = '1234567-abcd1234'
OLD_FOLDER = 'station-aaaaaaaa'


def write(path, value):
    path.write_text(json.dumps(value), encoding='ascii')


class RenewTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.object(renew.setup, 'STATE', self.root))
        self.enterContext(patch.object(renew.probe, 'target', return_value=TARGET))
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('no processes')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('no network')))
        self.enterContext(patch.object(renew.ssl._ssl, '_test_decode_cert',
                                       return_value={'notAfter': 'old'}))
        self.expiry = self.enterContext(patch.object(renew.ssl, 'cert_time_to_seconds', return_value=0))
        self.enterContext(patch.object(renew.setup, '_preflight',
                                       return_value=(RELEASE, renew.sha(TARGET.encode()))))
        self.init = self.enterContext(patch.object(renew.setup, 'init', return_value=NEW))
        self.stage = self.enterContext(patch.object(renew.setup, 'stage', side_effect=self.stage_ticket))
        self.remote = self.enterContext(patch.object(renew.probe, 'remote', side_effect=self.transfer))
        self.enterContext(patch.object(renew.sys, 'stdin', SimpleNamespace(isatty=lambda: True)))
        output = io.StringIO()
        output.isatty = lambda: True
        self.enterContext(patch.object(renew.sys, 'stdout', output))
        self.answer = self.enterContext(patch('builtins.input', return_value='갱신'))
        self.files = {name: b'# test\n' for name in renew.SOURCES}
        self.files.update({'maps/mat_ssafy_v3.json': b'{}', 'paho/mqtt/client.py': b'# test\n',
                           'agv/config/robots/physical-2/explore.json': b'{}'})
        self.enterContext(patch.object(renew.stage, 'bundle', side_effect=self.archive))
        self.old = self.stage_ticket(OLD)
        self.fresh = renew.setup._directory(NEW)
        self.reference, self.red = b'test-west', b'test-red'
        self.enterContext(patch.object(renew, 'REFERENCE', renew.sha(self.reference)))
        self.enterContext(patch.object(renew, 'RED', renew.sha(self.red)))
        self.rec = dict(folder=OLD_FOLDER, ack=[1, 1], motion=False, proof=renew.REFERENCE,
                        archive=renew.sha(self.archive()),
                        sources={str(Path(p)): renew.sha(self.files[p]) for p in renew.SOURCES})
        write(self.old/renew.VERIFIED, self.rec)
        self.base = self.root/'virtual'
        self.src = self.base/('transit-'+OLD)/OLD_FOLDER
        self.dest = self.base/('transit-'+NEW)
        self.dest.mkdir(parents=True)
        for name in ('receiver.key', 'receiver.csr', 'ca.crt', 'receiver.crt', 'relay.py'):
            (self.dest/name).write_bytes(b'placeholder')
        (self.dest/'tls.zip').write_bytes(NEW.encode())
        all_files = dict(self.files, **{'source.sha256': self.rec['archive'].encode(),
                                        'agv/config/robot_id': b'physical-2\n',
                                        'reference.jpg': self.reference, 'red.jpg': self.red})
        for name, data in all_files.items():
            path = self.src/name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)

    def archive(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w') as bundle:
            for name, block in self.files.items():
                bundle.writestr(name, block)
        return data.getvalue()

    def stage_ticket(self, ticket):
        root = renew.setup._directory(ticket)
        session = root/'session'
        session.mkdir(parents=True)
        write(session/'session.json', dict(slot='02', robot_id='physical-2', host=BROKER,
                                           port=28949, editor_port=8790))
        (session/'tls.zip').write_bytes(ticket.encode())
        (session/'receiver.crt').write_bytes(b'placeholder')
        binding = dict(ticket=ticket, archive_sha=renew.sha(ticket.encode()))
        write(root/'setup.json', dict(binding, broker=BROKER, release=RELEASE,
                                      target_sha=renew.sha(TARGET.encode())))
        write(root/'staged.json', binding)
        return root

    def transfer(self, source, payload):
        # Never execute the SSH or TLS code. Exercise only COPY against this
        # test's temporary source/destination and dummy files.
        ast.parse(source, feature_version=(3, 6))
        self.assertNotIn('PRIVATE', source)
        self.assertIn(renew.setup.COMMON, source)
        header, block = source.split(renew.setup.COMMON)
        self.assertEqual(block, renew.COPY)
        os = SimpleNamespace(getuid=lambda: self.dest.stat().st_uid,
                             listdir=lambda name: [p.name for p in Path(name).iterdir()])
        output = []
        env = dict(os=os, need=self.assertTrue, sys=SimpleNamespace(stdin=SimpleNamespace(buffer=io.BytesIO(payload))),
                   stat=stat, base=self.base, folder=self.dest, json=json,
                   Path=Path, hashlib=hashlib, print=output.append)
        exec(header+block, env)
        return json.loads(output[0])

    def test_pending_only_then_prefer_verified(self):
        self.assertEqual(renew.renew(), NEW)
        self.init.assert_called_once_with(BROKER)
        self.stage.assert_called_once_with(NEW)
        self.assertTrue(renew.has_receipt(self.fresh))
        rec = renew.receipt(self.fresh)
        self.assertTrue(rec.pop('pending'))
        self.assertNotIn('ack', rec)
        self.assertFalse((self.fresh/renew.VERIFIED).exists())
        dst = self.dest/rec['folder']
        self.assertEqual({p.relative_to(dst): p.read_bytes() for p in dst.rglob('*') if p.is_file()},
                         {p.relative_to(self.src): p.read_bytes() for p in self.src.rglob('*') if p.is_file()})
        self.assertEqual(renew.receipt(self.old), self.rec)
        verified = dict(rec, ack=[1, 1])
        write(self.fresh/renew.VERIFIED, verified)
        self.assertEqual(renew.receipt(self.fresh), verified)
        self.assertTrue((self.fresh/renew.PENDING).exists())

    def test_no_use_of_valid_or_stopped_connection(self):
        self.expiry.return_value = renew.time.time()+1000
        self.assertRaises(ValueError, renew.renew)
        self.expiry.return_value = 0
        (self.old/'session/STOP').touch()
        self.assertRaises(ValueError, renew.renew)
        self.init.assert_not_called()
        self.remote.assert_not_called()

    def test_requires_confirmation_and_same_pinned_sources(self):
        self.answer.return_value = ''
        self.assertRaises(ValueError, renew.renew)
        self.answer.return_value = '갱신'
        self.files[renew.SOURCES[0]] = b'# changed'
        self.assertRaises(ValueError, renew.renew)
        self.init.assert_not_called()
        self.remote.assert_not_called()

    def test_extra_marker_and_modified_files_block_transfer(self):
        for name in ('attempted', 'attempted-abc', 'agv/config/robot_id', 'source.sha256',
                     'red.jpg', 'reference.jpg', 'paho/mqtt/client.py', 'maps/mat_ssafy_v3.json'):
            file = self.src/name
            saved = file.read_bytes() if file.exists() else None
            file.write_bytes(b'changed')
            with self.subTest(name=name), self.assertRaises(AssertionError):
                if not self.fresh.exists():
                    renew.renew()
                else:
                    self.transfer(*self.remote.call_args.args)
            if saved is None:
                file.unlink()
            else:
                file.write_bytes(saved)
        self.assertFalse(renew.has_receipt(self.fresh))

    def test_changed_manifest_or_fabricated_response_cannot_be_used(self):
        self.remote.side_effect = None
        self.remote.return_value = dict(folder=OLD_FOLDER, ticket=NEW, tls_sha='a'*64,
                                       motion=False, tree_sha='b'*64, ack=[1, 1])
        self.assertRaises(ValueError, renew.renew)
        self.assertFalse(renew.has_receipt(self.fresh))

    def test_pending_invalidated_when_local_payload_changes(self):
        renew.renew()
        self.files['paho/mqtt/client.py'] = b'# changed'
        self.assertRaises(ValueError, renew.receipt, self.fresh)


if __name__ == '__main__':
    unittest.main()
