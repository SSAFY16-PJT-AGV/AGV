"""Recorded 038 sequence: the patch was confirmed before the merge could be committed."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace
import unittest

from agv.linecam import DEFAULT_CONFIG
from agv.link.controller import LinkController
from agv.link.observations import RouteObservations
from agv.nav import Navigator, NavMap
from agv.runner import ExploreRunner


class PendingLandmark(unittest.TestCase):
    def setUp(self):
        raw = json.loads((Path(__file__).resolve().parents[2]/'maps/mat_ssafy_v3.json').read_bytes())
        self.nav = nav = Navigator(NavMap(raw), start='N01', hold_at_end=True)
        nodes = ['N01','J02','J03','N04','N05']
        nav.set_route(nodes)
        nav.on_patch('orange',1971.8)
        nav.on_split('left',3179.5)
        self.messages = []
        link = SimpleNamespace(connected=True, publish_observation=lambda v: self.messages.append(v) or True)
        self.c = c = LinkController(link,nav,raw,start_node='N01')
        order = dict(order_id='recorded',seq=1,map_id=c.book.map_ref,nodes=nodes,
                     released_until=nodes[-1],action_at_end={'type':'none'})
        c.book.commit(c.book.check(order))
        log = SimpleNamespace(log=lambda *a,**k: {}, clock=lambda: 0.)
        self.r = r = c.runner = ExploreRunner(DEFAULT_CONFIG,log,explorer=nav)
        r.route_observations = RouteObservations()
        r.odo = 4547.8
        r.pending = dict(ev=dict(type='merge', pos=4580.6, t=0., fields={'from_side':'left'}))

    def detect(self, color):
        self.r._emit(dict(type='patch',pos=4649.7,t=0.,fields={'color':color}))
        self.c._publish_observations()

    def test_confirmed_patch_precedes_merge_without_committing_it(self):
        self.detect('purple')
        before = deepcopy(self.nav.hyps)
        self.assertEqual(self.nav.where()['last_node'],'J02')
        for lost in (0.,.05,.10,0.):
            self.r.lost_s = lost
            msg = self.c.state()
            self.assertEqual((msg['last_node'],msg['status'],msg['obs_id']),('N04','MOVING',1))
            for key in ('dir','pose','progress','next_node','edge'):
                self.assertIsNone(msg[key])
        self.assertEqual(self.nav.hyps, before)
        self.assertEqual(len(self.r.held),1)
        self.assertEqual(len(self.messages),1)
        self.r._flush_pending()
        self.r.lost_s=.01
        msg = self.c.state()
        self.assertEqual((msg['last_node'],msg['next_node'],msg['dir']),('N04','N05','fwd'))
        self.assertEqual(self.nav.relocalized,0)
        self.assertFalse(self.c.book.finished)

    def test_unplanned_patch_is_not_hidden_by_the_route(self):
        self.detect('red')
        self.r.lost_s=.05
        self.assertEqual(self.c.state()['last_node'],'N03')
        self.r._flush_pending()
        self.assertEqual(self.r.hold_reason,'nav_off_route')

    def test_new_observer_does_not_inherit_deferred_visit(self):
        self.detect('purple')
        self.r.route_observations = RouteObservations()
        self.r.lost_s=.05
        self.assertEqual(self.c.state()['last_node'],'J02')

    def test_no_overlay_for_unconfirmed_or_ambiguous_color(self):
        self.r.lost_s=.05
        self.r.patch.active='purple'
        self.assertEqual(self.c.state()['last_node'],'J02')
        self.nav.m.nodes['N03']['color']='purple'
        self.detect('purple')
        self.assertEqual(self.c.state()['last_node'],'J02')

    def test_no_overlay_for_repeated_route(self):
        self.nav._strict_repeat=True
        self.detect('purple')
        self.r.lost_s=.05
        self.assertEqual(self.c.state()['last_node'],'J02')

    def test_verified_stop_precedes_both_pending_and_gap(self):
        self.detect('purple')
        self.nav.at_node='N04'
        self.r.hold('nav_hold')
        self.r.lost_s=.05
        msg = self.c.state()
        self.assertEqual((msg['last_node'], msg['pose']['src']),('N04','node'))
        self.assertIsNone(msg['next_node'])
