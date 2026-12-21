"""No camera, broker, or SSH session required."""
import argparse
import contextlib
import io
import json
import sys
import unittest
from unittest.mock import Mock, patch

from vision import n02_publisher as pub


class PublisherTests(unittest.TestCase):
    def test_proj_preserves_duplicates_and_frame_time_only(self):
        data = dict(online=True, age_s=0.3, fps=24, width=1000,
                    markers=[dict(id=5, px=47.1, x=10), dict(id=5, px=2),
                             dict(id=33), dict(id=10, px=500)])
        self.assertEqual(pub.observation(data, 23.5), {
            'online': True, 'shelf_id': 'N02', 'captured_at': 23.2, 'fps': 24,
            'markers': [{'id': 5, 'px': 47.1}, {'id': 5, 'px': 2}, {'id': 33, 'px': None}]})

    def test_unknown_sizes_and_fps_are_not_fabricated(self):
        data = dict(online=True, age_s=3, fps=True,
                    markers=[dict(id=6, px=x) for x in (None, False, float('inf'), -1, 65536)])
        frame = pub.observation(data, 10)
        self.assertTrue(frame['online'])
        self.assertIsNone(frame['fps'])
        self.assertEqual(frame['markers'], [dict(id=6, px=None)] * 5)

    def test_stale_invalid_and_excess_markers_fail_closed(self):
        for change in [dict(age_s=x) for x in (3.01, -1, True, float('nan'))] + [
                dict(online=False), dict(markers=None), dict(markers=[None]),
                dict(markers=[{'id': 7}] * 65)]:
            data = dict(online=True, age_s=0.1, fps=10, markers=[{'id': 7}])
            data.update(change)
            self.assertEqual(pub.observation(data, 42), dict(
                online=False, shelf_id='N02', captured_at=42, fps=None, markers=[]))

    def test_url_and_response_are_bounded(self):
        self.assertEqual(pub.status_port('http://127.0.0.1:8080/api/status'), 8080)
        for url in ('http://example.com/api/status', 'http://127.0.0.1/stream.mjpg',
                    'http://user@localhost/api/status', 'http://127.0.0.1:0/api/status'):
            with self.assertRaises(argparse.ArgumentTypeError):
                pub.status_port(url)
        with patch.object(pub, 'HTTPConnection') as connection:
            response = connection.return_value.getresponse.return_value
            response.status = 200
            for body in (b'{', b' ' * pub.MAX_BYTES + b'{}'):
                response.read.return_value = body
                self.assertIsNone(pub.read_status(8000))
                response.read.assert_called_with(pub.MAX_BYTES + 1)
            response.status = 302
            self.assertIsNone(pub.read_status(8000))
            self.assertEqual(connection.return_value.close.call_count, 3)

    def test_cli_publishes_qos_one_without_retain(self):
        with patch.object(pub.shutil, 'which', return_value='mosquitto_pub'), \
             patch.object(pub.subprocess, 'run') as run:
            pub.make_sender(1883)(b'{}')
        run.assert_called_once_with(['mosquitto_pub', '-h', '127.0.0.1', '-p', '1883',
                                     '-t', 'vision/markers/N02', '-q', '1', '-s'],
                                    input=b'{}', check=True, timeout=2)

    def test_paho_fallback(self):
        client = Mock()
        client.publish.return_value.is_published.side_effect = [False, True]
        client.loop.return_value = 0
        with patch.object(pub.shutil, 'which', return_value=None), \
             patch('paho.mqtt.client.Client', return_value=client):
            pub.make_sender(1883)(b'{}')
        client.connect.assert_called_once_with('127.0.0.1', 1883)
        client.publish.assert_called_once_with('vision/markers/N02', b'{}', qos=1, retain=False)
        client.disconnect.assert_called_once_with()

    def test_dry_run_no_mqtt(self):
        stdout = io.StringIO()
        argv = ['n02_publisher.py', '--url', 'http://localhost:9000/api/status', '--once', '--dry-run']
        with patch.object(sys, 'argv', argv), patch.object(pub, 'make_sender') as factory, \
             patch.object(pub, 'read_status', return_value=None), \
             contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
            pub.main()
        factory.assert_not_called()
        self.assertFalse(json.loads(stdout.getvalue())['online'])


if __name__ == '__main__':
    unittest.main()
