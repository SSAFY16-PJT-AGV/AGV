"""Two web missions over one fake terminal. Never open a device, network, or SSH."""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from field02 import station_vehicle as vehicle, station_receiver as receiver


FIRST, SECOND = '1'*16, '2'*16
TRIAL, OTHER = 'a'*32, 'b'*32
NEXT = ('NEXT '+TRIAL+' '+SECOND+' '+OTHER+'\n').encode('ascii')


class ReceiverCycle(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        (self.root/'source.sha256').write_text('archive')
        (self.root/'reference.jpg').write_bytes(b'fixture')
        self.trace = []
        self.enterContext(patch.dict(sys.modules,termios=Mock()))
        self.enterContext(patch('builtins.print', side_effect=lambda s,**kw:self.trace.append(s)))
        self.fake_os = self.replace('os')
        self.fake_os.read.side_effect = (NEXT,b'')
        self.replace('select').select.return_value = ([10],[],[])
        self.replace('sys').stdin.fileno.return_value = 10
        self.replace('time').monotonic.return_value = 50.
        self.replace('WEB_OPERATOR', True)
        self.replace('Path', lambda name:self.root/name)
        self.replace('configuration').return_value = {'camera':{}}
        self.replace('NavMap')
        self.replace('WestStopProof')
        self.inspect = self.replace('inspect_arm')
        self.subscribe = self.replace('verify_mqtt_subscriptions')
        self.replace('wait_station_link')
        self.replace('activate_station_link')
        self.replace('after_stop_photo')
        self.links = [Mock(connected=True,hold_ready=True) for _ in range(2)]
        for link in self.links:
            link.disconnect_pending.return_value = False
            link.stop.side_effect = lambda:self.trace.append('offline')
            link.c.disconnect.side_effect = lambda:self.trace.append('disconnect')
        self.replace('MqttLink').side_effect = self.links
        self.motors = self.enterContext(patch('agv.hw.make_motors'))
        self.motors.return_value.stop.side_effect = lambda:self.trace.append('brake')
        self.camera = self.enterContext(patch('agv.hw.open_camera'))
        self.camera.return_value.close.side_effect = lambda:self.trace.append('closed')
        self.input = self.enterContext(patch('builtins.input',side_effect=[
            'VERIFY '+TRIAL+' ["N08","E5",["N08","N06"]]',
            'VERIFY '+OTHER+' ["N06","E6~r",["N06","N08"]]']))
        def accepted(cam,graph,cfg,link,session,trial,plan,until):
            ctl = Mock()
            ctl.book.current = {'order_id':session+'-transit'}
            ctl.runner.log.events = []
            return ctl,None,50.
        self.replace('await_mapped').side_effect = accepted
        self.drive = self.replace('mapped_leg')
        self.drive.side_effect = lambda *args:args[-1].update(reference_stop=True) or 'ok'

    def replace(self,name,value=None):
        return self.enterContext(patch.object(vehicle,name,Mock() if value is None else value,create=True))

    def run_until_error(self,reason):
        with self.assertRaisesRegex(RuntimeError,reason):
            vehicle.web_orders(FIRST,TRIAL,'archive')

    def test_new_mqtt_clients_and_per_mission_journals(self):
        self.run_until_error('terminal closed')
        self.assertEqual(self.input.call_count,2)
        self.assertEqual(self.drive.call_count,2)
        self.assertEqual([item.args for item in self.inspect.call_args_list],[(TRIAL,),(OTHER,)])
        self.assertEqual([item.args for item in self.subscribe.call_args_list],
                         [(TRIAL,self.links[0]),(OTHER,self.links[1])])
        for session, trial in ((FIRST,TRIAL),(SECOND,OTHER)):
            idle = self.trace.index('FIELD_IDLE '+trial)
            self.assertLess(self.trace.index('FIELD_STANDBY '+trial),self.trace.index('FIELD_ACCEPTED '+trial))
            self.assertEqual(self.trace[idle-4:idle],['brake','offline','closed','disconnect'])
            self.assertEqual((self.root/('attempted-'+session)).read_text(),trial)
            result = json.loads((self.root/('forward-'+session+'.json')).read_text())
            self.assertEqual(result['order_id'],session+'-transit')
            self.assertIs(result['stop_commanded'],True)
            self.assertIn('TEAM_RESULT '+json.dumps(result),self.trace)
        self.assertLess(self.trace.index('FIELD_IDLE '+TRIAL),self.trace.index('FIELD_STANDBY '+OTHER))
        self.motors.return_value.set.assert_not_called()

    def test_bad_camera_view_retains_subscription_but_never_arms(self):
        vehicle.configuration.side_effect=vehicle.ViewMismatch('camera angle')
        vehicle.wait_station_link.side_effect=[None,RuntimeError('operator verification expired')]
        self.run_until_error('operator verification expired')
        self.subscribe.assert_called_once()
        self.assertIn('FIELD_VIEW_BLOCKED '+TRIAL,self.trace)
        self.assertNotIn('FIELD_STANDBY '+TRIAL,self.trace)
        self.input.assert_not_called()
        self.camera.assert_not_called()
        self.motors.assert_not_called()
        self.drive.assert_not_called()
        vehicle.activate_station_link.assert_not_called()

    def test_after_alignment_standby_still_requires_explicit_request(self):
        vehicle.configuration.side_effect=[vehicle.ViewMismatch('camera angle'),{'camera':{}}]
        self.input.side_effect=['']
        self.run_until_error('operator verification cancelled')
        self.assertIn('FIELD_STANDBY '+TRIAL,self.trace)
        self.assertEqual(vehicle.wait_station_link.call_count,2)
        self.assertTrue(vehicle.wait_station_link.call_args_list[0].kwargs['probe_only'])
        self.motors.assert_not_called()
        self.drive.assert_not_called()

    def test_stale_verification_cannot_move_second_leg(self):
        self.input.side_effect = ['VERIFY '+TRIAL+' ["N08","E5",["N08","N06"]]','VERIFY '+TRIAL]
        self.run_until_error('operator verification cancelled')
        self.drive.assert_called_once()
        self.camera.assert_called_once()
        self.assertFalse((self.root/('attempted-'+SECOND)).exists())

    def test_stale_or_malformed_next_rejected(self):
        for bad in (b'',NEXT[:-1],NEXT+b'\n',NEXT.replace(TRIAL.encode(),OTHER.encode()),
                    NEXT.replace(SECOND.encode(),b'../path'),NEXT.replace(b'NEXT',b'VERIFY')):
            self.fake_os.read.side_effect = [bad]
            with self.subTest(bad=bad),self.assertRaises(RuntimeError):
                vehicle.next_request(TRIAL)
        vehicle.select.select.return_value = ([],[],[])
        with self.assertRaisesRegex(RuntimeError,'expired'):
            vehicle.next_request(TRIAL)

    def test_repeated_trial_rejected_before_second_probe(self):
        self.fake_os.read.side_effect = [NEXT.replace(OTHER.encode(),TRIAL.encode())]
        self.run_until_error('reused')
        self.subscribe.assert_called_once()

    def test_prior_attempt_rejected_before_opening_devices(self):
        (self.root/('attempted-'+FIRST)).touch()
        self.run_until_error('reused')
        self.inspect.assert_not_called()
        self.subscribe.assert_not_called()
        self.motors.assert_not_called()

    def test_unconfirmed_stop_or_invalid_report_never_invites_next(self):
        run = self.replace('station_run')
        run.side_effect = [dict(stop_commanded=False,trial_id=TRIAL,order_id=FIRST+'-transit'),
                           dict(stop_commanded=True,trial_id=OTHER,order_id=FIRST+'-transit')]
        for _ in range(2):
            self.run_until_error('stop report')
        self.assertNotIn('FIELD_IDLE '+TRIAL,self.trace)
        self.fake_os.read.assert_not_called()

    def test_camera_close_error_or_lost_link_never_invites_next(self):
        self.camera.return_value.close.side_effect = RuntimeError('camera not closed')
        self.run_until_error('camera not closed')
        self.assertNotIn('FIELD_IDLE '+TRIAL,self.trace)
        self.links[0].stop.assert_called_once()
        self.fake_os.read.assert_not_called()

    def test_lost_link_never_invites_next(self):
        self.links[0].connected = False
        self.run_until_error('receiver lost')
        self.assertNotIn('FIELD_IDLE '+TRIAL,self.trace)
        self.fake_os.read.assert_not_called()


class FreshJournal(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.folder = self.root/('station-'+FIRST)
        self.folder.mkdir()
        (self.root/'active-station.json').write_text(json.dumps(dict(session=FIRST)))
        self.base = dict(session='0'*16,slot='02',robot_id='physical-2')
        (self.folder/'session.json').write_text(json.dumps(dict(self.base,session=FIRST)))
        self.pointer = self.folder/'west-session.json'
        self.journal = self.folder/SECOND

    def current(self):
        return receiver.west_session(self.root,self.base,web=True)

    def test_reset_uses_new_unsent_journal_only_in_web_mode(self):
        self.assertEqual(self.current(),FIRST)
        (self.folder/'submitted.json').touch()
        (self.folder/'armed.json').touch()
        self.assertRaises(ValueError,self.current)
        self.pointer.write_text(json.dumps(dict(previous=FIRST,session=SECOND)))
        self.assertRaises(ValueError,self.current)
        self.journal.mkdir()
        self.assertEqual(self.current(),SECOND)
        self.assertRaises(ValueError,receiver.west_session,self.root,self.base)
        for where in [self.folder/'STOP']+[self.journal/name for name in
                                            ('STOP','armed.json','submitted.json','operator-n03.attempt')]:
            with self.subTest(where=where):
                where.touch()
                self.assertRaises(ValueError,self.current)
                where.unlink()

    def test_bad_pointer_never_falls_back_to_old_id(self):
        self.journal.mkdir()
        self.assertRaises(ValueError,self.current)
        for previous,session in ((SECOND,FIRST),(SECOND,SECOND),(FIRST,FIRST),
                                 (FIRST,'0'*16),(FIRST,'..'),(FIRST,'bad')):
            self.pointer.write_text(json.dumps(dict(previous=previous,session=session)))
            self.assertRaises(ValueError,self.current)
