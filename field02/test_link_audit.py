"""Synthetic file-only checks for the 02 link diagnostics."""
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from field02 import link_audit as audit


T = audit.epoch('2026-12-23T02:30:00Z')
POS = dict(agv_id='AGV_02', mode='external', current_node='N06', status='patch',
           position_valid=True, x=1.493, y=.868)
RISK = dict(agv_id='AGV_02', distance_cm=18., risk=75, source='ultrasonic', x=1.493, y=.868, yaw=None)
ESP = dict(status='fresh', published=True, timestamp=T + .1, value='18.00')
POSE = dict(agv_id='AGV_02', robot_id='physical-2', current_node='N06',
            x=1.493, y=.868, source='patch', captured_at=T)
TRACKING = dict(state='live', map_id='warehouse_01', robots=[POSE])


def sample(offset, **changes):
    row = dict(time=T + offset, ready=True, tracking=TRACKING, esp=ESP)
    return dict(row, **changes)


def line(second, ms, packet='robot.state', data=POS):
    prefix = f'[2026.12.23-02.30.{second:02}:{ms:03}][128]LogTemp: '
    if packet == 'map':
        return prefix + '[RiskMap] Updated: AGV_02 X=1.493 Y=0.868 Risk=75'
    return prefix + 'Warning: [WebSocket] Received: ' + json.dumps(dict(type=packet, data=data))


class LinkAuditTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.log, self.samples, self.esp = (folder / p for p in ('ue.log', 'live.jsonl', 'esp.json'))
        self.log.write_text('\n'.join([
            line(0, 0, data=dict(POS, agv_id='AGV_01')),
            line(0, 5, data=dict(POS, mode='sim')),
            line(0, 150), line(0, 200, 'robot.risk', RISK), line(0, 201, 'map'),
            line(0, 250, 'robot.risk', dict(RISK, distance_cm=199)),
            line(0, 260, 'robot.risk', dict(RISK, risk=25)),
            line(0, 270, 'robot.risk', dict(RISK, source='sim')),
            line(0, 650), line(1, 100, data=dict(POS, status='stale', position_valid=False)),
            line(2, 250), line(2, 600, 'robot.risk', RISK), line(2, 600, 'map'),
            line(3, 0), line(3, 500, data=dict(POS, status='stale', position_valid=False)),
            line(4, 0), line(5, 0)[:-15],
        ]), encoding='utf-8')
        self.esp.write_text(json.dumps(dict(ESP, timestamp=T + 3.9)), encoding='utf-8')
        rows = [sample(.2), sample(.4), sample(1.05),
                sample(1.3, esp=dict(ESP, timestamp=T + 1.2, status='delay')),
                sample(2.8, tracking=dict(state='stale', robots=[]), esp=ESP),
                dict(time=T + 3.8, ready=True, vision=dict(tracking=dict(TRACKING, robots=[
                    dict(POSE, captured_at=T + 3.6)])), esp=dict(ESP, timestamp=T + 3.7, value='UNKNOWN'))]
        self.samples.write_text('\n'.join(map(json.dumps, rows)) + '\n{"time":', encoding='utf-8')
        self.args = ['--log', str(self.log), '--esp', str(self.esp)]
        self.enterContext(patch('subprocess.Popen', side_effect=AssertionError('process forbidden')))
        self.enterContext(patch('socket.socket', side_effect=AssertionError('socket forbidden')))

    def cli(self, *args):
        with redirect_stdout(io.StringIO()) as output:
            self.assertEqual(audit.main([*self.args, *args]), 0)
        return json.loads(output.getvalue())

    def test_ue_utc_and_kst_windows_match_and_end_is_exclusive(self):
        local = self.cli('--start', '2026-12-23T11:30:00', '--end', '2026-12-23T11:30:04+09:00')
        utc = self.cli('--seconds', '4', '--end', '2026-12-23T02:30:04Z')
        self.assertEqual(local, utc)
        view = local[0]['ue']
        self.assertEqual(view['events'], dict(map=2, risk=2, invalid_risk=2, position=4, stale=2))
        self.assertEqual(view['nodes'], dict(N06=4))
        self.assertEqual(view['positions']['gap_ms'], dict(p50=750., p95=1600., max=1600.))
        self.assertEqual(view['positions']['gaps_ge_1s'], 1)
        self.assertEqual(view['ultrasonic']['gap_ms']['max'], 2400.)
        self.assertEqual(view['stale_s'], 1.65)
        self.assertTrue(view['stale_open'])
        self.assertEqual(local[0]['esp_snapshot']['report_age_at_end_ms'], 100.)

    def test_server_samples_deduplicate_esp_and_do_not_infer_one_way_latency(self):
        report, = self.cli('--samples', str(self.samples), '--start', str(T), '--end', str(T + 4))
        server = report['server']
        self.assertEqual(server['polls']['count'], 6)
        self.assertEqual(server['positions'], dict(valid=4, expired_at_poll=1, stale=1))
        self.assertEqual(server['pose_age_at_poll_ms']['max'], 1050.)
        self.assertEqual(server['pose_age_ge_1s'], 1)
        self.assertEqual(server['unique_captures'], 2)
        self.assertEqual(server['esp_unique'], dict(valid=1, delay=1, unknown=1))
        self.assertEqual(server['latest_ue_at_poll'], dict(same_node=3, neither=1, ue_only=1, server_only=1))

    def test_split_excludes_previous_samples_and_current_sensor_from_history(self):
        before, after = self.cli('--samples', str(self.samples), '--start', str(T), '--split', str(T+3),
                                 '--end', str(T+4))
        self.assertEqual(before['end_kst'], after['start_kst'])
        self.assertEqual(before['ue']['positions']['count'], 3)
        self.assertEqual(after['ue']['positions']['count'], 1)
        self.assertIsNone(after['ue']['positions']['gap_ms'])
        self.assertEqual(after['server']['esp_unique'], dict(unknown=1))
        self.assertEqual(before['esp_snapshot'], 'outside_window')
        self.assertEqual(after['esp_snapshot']['status'], 'valid')

    def test_ssh_probe_is_aligned_to_pc_even_with_an_unrelated_device_clock(self):
        path = self.log.with_name('link.json')
        records = [dict(pc_epoch=T + delta, device_epoch=12.34, delay_ms=rtt)
                   for delta, rtt in [(1., 750.), (2., 800.), (3., 900.)]]
        path.write_text(json.dumps(dict(measurements=records)), encoding='utf8')
        a, b = self.cli('--probe', str(path), '--split', str(T + 2))
        self.assertEqual(a['ssh']['completed'], 1)
        self.assertEqual(a['ssh']['gt_750ms'], 0)
        self.assertEqual(b['ssh']['ge_800ms'], 2)
        self.assertEqual(b['ssh']['rtt_ms']['max'], 900.)
        self.assertEqual(b['ue']['positions']['count'], 2)

    def test_no_files_beyond_selected_log_are_required(self):
        self.esp.write_bytes(b'{')
        with patch.object(audit.time, 'time', return_value=T + 80):
            report, = self.cli()
        self.assertEqual(report['ue']['positions']['count'], 0)
        self.assertEqual(report['esp_snapshot'], 'unavailable')
        self.assertNotIn('server', report)
        report, = self.cli('--samples', str(self.samples))
        self.assertEqual(report['server']['polls']['count'], 6)

    def test_malformed_and_foreign_records_never_count_as_valid(self):
        for replacement in (dict(robot_id='physical-1'), dict(agv_id='AGV_01'), dict(source='sim'),
                            dict(x=float('nan')), dict(captured_at=T + 1)):
            row = sample(.2, tracking=dict(TRACKING, robots=[dict(POSE, **replacement)]))
            self.assertIsNone(audit.server_pose(row)[1])
        for token in ('UNKNOWN', '199', '1.99', 'nan'):
            self.assertNotEqual(audit.sensor_state(dict(ESP, value=token)), 'valid')
        self.assertEqual(audit.sensor_state(dict(ESP, published=False)), 'unpublished')
        self.assertEqual(audit.sensor_state(dict(ESP, status='delay')), 'delay')

    def test_invalid_bounds_fail_closed(self):
        for args in (['--seconds', '0'], ['--seconds', 'nan'], ['--start', str(T), '--end', str(T)],
                     ['--split', str(T+10), '--start', str(T), '--end', str(T+2)]):
            with self.subTest(args=args), redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                audit.main(self.args + args)
