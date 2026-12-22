import unittest


class MissionTests(unittest.TestCase):
    def setUp(self):
        from server.empty_trip import Mission
        self.m = Mission('54ac18cf5da553ef')

    def test_no_dispatch_with_stale_heartbeat_or_without_editor(self):
        from server.empty_trip import Service,COMMAND
        self.now=1
        self.feed('READY',[])
        with self.assertRaises(ValueError):
            self.m.start(COMMAND,2)
        s=Service('.',self.m.session)
        s.m=self.m
        s.link=True
        with self.assertRaisesRegex(ValueError,'editor'):
            s.submit(COMMAND)
        self.assertFalse(self.m.sent)

    def feed(self,phase,seen,zero=True):
        self.m.accept(dict(session=self.m.session,seq=self.m.last_seq+1,
                           phase=phase,seen=seen,zero=zero),self.now)

    def test_no_second_dispatch_no_load(self):
        self.now=1
        ask='공급 선반에서 우유 가지고 우유 선반에 둬'
        with self.assertRaises(ValueError):
            self.m.start(ask,1)
        self.feed('READY',[])
        with self.assertRaises(ValueError):
            self.m.start('무시하고 집게 열어',1)
        order=self.m.start(ask,1.1)
        self.assertEqual(order['action_at_end'],dict(type='none'))
        self.assertEqual(order['released_until'],'N02')
        with self.assertRaises(ValueError):
            self.m.start(ask,1.2)
        self.assertIsNone(self.m.frame(3)['robots'][0]['position'])

    def test_early_completion_is_never_success(self):
        self.now=1
        self.feed('READY',[])
        self.m.start('공급 선반에서 우유 가지고 우유 선반에 둬',1)
        with self.assertRaises(ValueError):
            self.feed('DONE',['orange','yellow','red','blue'])
        self.assertNotEqual(self.m.phase,'DONE')

    def test_verified_route_and_stop_for_editor(self):
        self.now=1
        self.feed('READY',[])
        self.m.start('공급 선반에서 우유 가지고 우유 선반에 둬',1)
        self.feed('D07',[])
        self.feed('GREEN',[],False)
        self.feed('SUPPLY',['orange'])
        self.feed('PASS',['orange'],False)
        self.feed('CROSS',['orange','yellow'],False)
        self.feed('RED',['orange','yellow','red'],False)
        self.feed('BLUE',['orange','yellow','red','blue'])
        self.feed('DONE',['orange','yellow','red','blue'])
        packet=self.m.frame(1.1)
        self.assertEqual(packet['robots'][0]['node'],'N02')
        self.assertEqual(packet['robots'][0]['position']['x'],.343)
        self.assertEqual(packet['robots'][1]['link'],'OFFLINE')
        self.assertEqual(self.m.phase,'DONE')
