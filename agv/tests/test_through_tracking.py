"""Route intent and track identity. All frames are observations, never hardware."""
from pathlib import Path
from types import SimpleNamespace
import unittest

from agv.linecam import Analysis, DEFAULT_CONFIG, Follower
from agv.nav import NavMap, Navigator
from agv.nav.navigator import Hyp
from agv.runner import ExploreRunner


def frame(runs, mirror=False):
    a = Analysis()
    a.w, a.h, a.ctrl_idx = 320, 240, 10
    for i, rs in enumerate(runs):
        row = [(319-hi, 319-lo) for lo, hi in reversed(rs)] if mirror else list(rs)
        a.raw.append(row)
        a.rows.append((72 + 12*i, [(lo+hi)/2. for lo, hi in row]))
        a.widths.append([hi-lo+1 for lo, hi in row])
    a.raw_all = a.raw
    return a


# 053, frame 581. No control-row pixels. Two separate tracks farther away.
FORK = [[(57,82),(274,298)], [(58,86),(257,295)], [(62,88),(240,283)],
        [(64,94),(228,270)], [(66,96),(207,257)], [(69,86),(193,245)],
        [(175,231)], [(175,217)], [(179,202)], [], [], [], [], []]


class ThroughTracking(unittest.TestCase):
    def _local_track(self, flip=False, centers=(148, 150, 149)):
        f = Follower(DEFAULT_CONFIG)
        side = 'right' if flip else 'left'
        for center in centers:
            x = 319-center if flip else center
            a = frame([[]]*14)
            a.stem = (a.ctrl_idx, (x-20, x+20))
            self.assertEqual(f.target(a, lw=40, through_side=side), x)
            self.assertEqual(f.track.reason, 'local')
        return f

    def test_local_stem_recovers_same_measured_track_past_distant_clutter(self):
        for flip, side in ((False, 'left'), (True, 'right')):
            for gap in (0, 1):
                f = self._local_track(flip)
                if gap:
                    self.assertIsNone(f.target(frame([[]]*14), lw=40, through_side=side))
                a = frame([[(127, 165), (261, 283)]]*14, flip)
                self.assertEqual(f.target(a, lw=40, through_side=side), 173 if flip else 146)
                self.assertEqual(f.track.reason, 'rejoin')
                self.assertFalse(f.uncertain)
                self.assertIsNone(f.target(frame([[(261, 283)]]*14, flip), lw=40,
                                           through_side=side))

    def test_local_history_cannot_authorize_ambiguous_or_unmeasured_steering(self):
        for name, runs in {
                'competition': [[(127, 165), (184, 212)]]*14,
                'lateral shift': [[(144, 182), (261, 283)]]*14,
                'widened': [[(118, 180), (261, 283)]]*14,
                'no near support': [[(127, 165), (261, 283)]]*11 + [[]]*3,
                'empty': [[]]*14,
                'other only': [[(261, 283)]]*14,
                'diverging': [[(127+(10-i)*8, 165+(10-i)*8), (261, 283)]
                              for i in range(14)]}.items():
            with self.subTest(name=name):
                f = self._local_track()
                self.assertIsNone(f.target(frame(runs), lw=40, through_side='left'))
                self.assertTrue(f.uncertain)

    def test_local_history_expires_and_cannot_override_route_intent(self):
        a = frame([[(127, 165), (261, 283)]]*14)
        f = self._local_track()
        self.assertIsNone(f.target(a, lw=40, through_side='left', handoff=True))
        self.assertIsNone(f.target(a, lw=40, through_side='left'))
        for centers, gap in (((149,), 0), ((130, 148, 149), 0), ((148, 150, 149), 2)):
            f = self._local_track(centers=centers)
            for _ in range(gap):
                self.assertIsNone(f.target(frame([[]]*14), lw=40, through_side='left'))
            self.assertIsNone(f.target(a, lw=40, through_side='left'))
        f = self._local_track()
        self.assertEqual(f.target(a, choice='right', lw=40, through_side='left'), 272)
        self.assertIsNone(f.track.side)

    def _approach_bar(self, flip=False):
        f = Follower(DEFAULT_CONFIG)
        side = 'left' if flip else 'right'
        f.last_x, f.missed = (148. if flip else 171.), 0
        approach = [[(155, 187)]]*6 + [[(151, 319)]]*4 + [[(154, 188)]]*4
        self.assertEqual(f.target(frame(approach, flip), lw=35, through_side=side),
                         148. if flip else 171.)
        return f

    def test_through_bar_keeps_visible_far_stripe_when_near_stem_shortens(self):
        for flip, side in ((False, 'right'), (True, 'left')):
            f = self._approach_bar(flip)
            short = [[(155, 189)]]*7 + [[(152, 319)]]*3 + [[(151, 193)]]*4
            want = 147. if flip else 172.
            self.assertEqual(f.target(frame(short, flip), lw=35, through_side=side), want)
            self.assertFalse(f.uncertain)
            # Next frame, the near end is gone. Use the measured far track.
            passed = [[(154, 188)]]*10 + [[(151, 319)]]*4
            self.assertEqual(f.target(frame(passed, flip), lw=35, through_side=side),
                             148. if flip else 171.)
            self.assertIsNone(f.target(frame([[]]*14), lw=35, through_side=side))

    def test_no_transfer_across_a_gap_or_false_crossbar(self):
        far = [[(155, 189)]]*7
        bar = [[(152, 319)]]*3
        near = [[(151, 193)]]*4
        cases = {
            'blank': far + [[]]*3 + near,
            'broken': far + bar[:1] + [[]] + bar[-1:] + near,
            'two separate bars': far + bar[:1] + [[(163, 179)]] + bar[-1:] + near,
            'wrong arm': far + [[(0, 190)]]*3 + near,
            'both arms': far + [[(0, 319)]]*3 + near,
            'no near evidence': far + bar + [[]]*4,
            'spur only': [[(198, 228)]]*7 + bar + near,
            'diverging': [[(120+i*6, 152+i*6)] for i in range(7)] + bar + near,
            'two exits': [[(155, 189), (210, 240)]]*7 + bar + near,
        }
        for name, runs in cases.items():
            with self.subTest(case=name):
                f = self._approach_bar()
                self.assertIsNone(f.target(frame(runs), lw=35, through_side='right'))
                self.assertTrue(f.uncertain)

    def test_widened_tip_does_not_rotate_the_previous_axis(self):
        # The first near scan can include a piece of the arm, even though
        # the actual steering point and the scans below it are on the stem.
        f = Follower(DEFAULT_CONFIG)
        approach = ([[(154, 188)]]*6 + [[(152, 319)]]*3
                    + [[(152, 226)]] + [[(151, 191)]]*4)
        self.assertEqual(f.target(frame(approach), lw=36, through_side='right'), 171.)
        short = [[(155, 190)]]*7 + [[(153, 319)]]*3 + [[(151, 193)]]*4
        self.assertEqual(f.target(frame(short), lw=36, through_side='right'), 172.5)

    def test_only_the_stem_at_the_bar_matters_when_a_fork_is_visible_beyond_it(self):
        for flip, side in ((False, 'right'), (True, 'left')):
            f = self._approach_bar(flip)
            split = [[(70, 100), (155, 185)], [(90, 118), (155, 185)],
                     [(107, 136), (155, 185)], [(120, 148), (155, 185)]]
            single = [[(153, 187)]]*5
            rows = split + single + [[(154, 319)]]*2 + [[(151, 191)]]*3
            for _ in range(3):
                self.assertEqual(f.target(frame(rows, flip), lw=34, through_side=side),
                                 149. if flip else 170.)
            # Once the bar has no visible near stem, two exits are not
            # evidence that the old steering choice is still safe.
            alone = split + single + [[(154, 319)]]*2 + [[]]*3
            self.assertIsNone(f.target(frame(alone, flip), lw=34, through_side=side))

    def test_partial_bar_at_steering_row_cannot_bias_the_axis_of_the_near_stem(self):
        f = Follower(DEFAULT_CONFIG)
        approach = ([[(166, 190)]]*8 + [[(0, 192)]]*2 +
                    [[(147, 191)], [(161, 192)], [(160, 192)], [(159, 193)]])
        self.assertEqual(f.target(frame(approach), lw=32, through_side='left'), 169.)
        short = [[(166, 193)]]*9 + [[(0, 193)]]*2 + [[(159, 193)]]*3
        self.assertEqual(f.target(frame(short), lw=32, through_side='left'), 179.5)

    def test_map_uses_current_directed_edge_and_release(self):
        m = NavMap.load(str(Path(__file__).resolve().parents[2]/'maps/mat_ssafy_v3.json'))
        checked = set()
        for eid,e in m.edges.items():
            u,v=e['from'],e['to']
            side=m.spur_side_at(u,e['dir'])
            if not side or e.get('spur') or m.kind(u)!='patch' or m.kind(v)=='dead':
                continue
            nav=Navigator(m, hold_at_end=True)
            nav.route, nav._route_pos, nav._target_i = [u,v],0,1
            nav.hyps=[Hyp(eid,0,0,u,None)]
            color=m.nodes[u]['color']
            self.assertEqual(nav.through_patch(color), (u,eid,side))
            self.assertIsNone(nav.through_patch('unobserved'))
            nav._target_i=0
            self.assertIsNone(nav.through_patch(color))
            nav._target_i=1
            nav.spur={'state':'armed'}
            self.assertIsNone(nav.through_patch(color))
            checked.add((side,m.kind_seen(v,e['dir'])))
        for side in ('left','right'):
            self.assertIn((side,'split'), checked)
            self.assertIn((side,'patch'), checked)

    def test_053_same_track_survives_anchor_noise_in_both_directions(self):
        for flip,side in ((False,'right'),(True,'left')):
            for start in (119.,120.,123.):
                f=Follower(DEFAULT_CONFIG)
                f.last_x, f.missed = (319-start if flip else start),0
                a=frame(FORK,flip)
                x=f.target(a,lw=17.19,through_side=side)
                self.assertAlmostEqual(x,241.5 if flip else 77.5)
                self.assertTrue(f.track.excluded)
                self.assertEqual(a.rows[5][1], [100.,241.5] if flip else [77.5,219.])

    def test_only_an_explicit_choice_can_transfer_to_the_other_track(self):
        f=Follower(DEFAULT_CONFIG)
        f.last_x,f.missed=130.,0
        a=frame([[(77,103),(125,155)]]*14)
        self.assertEqual(f.target(a,lw=25,through_side='right'),90.)
        f.prev_err=-0.4
        x=f.target(a,choice='right',lw=25,through_side='right')
        self.assertEqual(x,140.)
        self.assertFalse(f.track.locked)
        self.assertTrue(f.switched)
        self.assertIsNone(f.prev_err)
        self.assertEqual(f.command(x,a.w,.05),_proportional_command(x,a.w))

    def test_locked_track_loss_cannot_coast_pivot_or_fall_back_to_spur(self):
        r=ExploreRunner(DEFAULT_CONFIG,SimpleNamespace(log=lambda *a,**kw: None),explorer=object())
        r._through_patch=lambda: ('visit','outgoing','right')
        a=frame([[(115,145),(173,203)]]*14)
        r.follow.last_x,r.follow.missed=130.,0
        r.junc.lw=30.
        self.assertGreater(sum(r._drive(a,.05)),0)
        self.assertEqual(r.follow.last_x,130.)
        missing=frame([[(173,203)]]*14)
        for _ in range(4):
            self.assertEqual(r._drive(missing,.05),(0.,0.))
            self.assertIsNone(r.search_side)
            self.assertTrue(r.steering_trace['uncertain'])
        self.assertGreater(sum(r._drive(a,.05)),0)
        self.assertEqual(r.lost_s,0)
        r.follow.reacquire()
        self.assertFalse(r.follow.track.locked)

    def test_entry_stem_must_overlap_the_previous_tape_footprint(self):
        f=Follower(DEFAULT_CONFIG)
        f.last_x, f.missed=189.5,0
        a=frame([[]]*14)
        a.stem=(3,(139,180))
        self.assertEqual(f.target(a,lw=28,through_side='left'),159.5)
        a.stem=(3,(63,100))
        self.assertIsNone(f.target(a,lw=28,through_side='left'))

    def test_fading_color_cannot_unlock_a_missing_mainline(self):
        r=ExploreRunner(DEFAULT_CONFIG,SimpleNamespace(log=lambda *a,**kw: None),explorer=object())
        r.junc.lw=30.
        r._through_patch=lambda: ('visit','outgoing','right')
        pair=frame([[(115,145),(173,203)]]*14)
        r._drive(pair,.05)
        r._through_patch=lambda: None
        side_only=frame([[(173,203)]]*14)
        self.assertEqual(r._drive(side_only,.05),(0.,0.))
        self.assertEqual(r._drive(side_only,.05),(0.,0.))
        main=frame([[(115,145)]]*14)
        self.assertGreater(sum(r._drive(main,.05)),0)
        r._drive(main,.05)
        self.assertEqual(r.steering_trace['mode'],'follow')

    def test_new_visit_on_same_side_gets_its_own_profile(self):
        r=ExploreRunner(DEFAULT_CONFIG,SimpleNamespace(log=lambda *a,**kw: None),explorer=object())
        r.junc.lw=24.
        r._through_patch=lambda: ('first','outgoing','right')
        r._drive(frame([[(115,145),(173,203)]]*14),.05)
        r._through_patch=lambda: ('next','new edge','right')
        r._drive(frame([[(160,184)]]*14),.05)
        self.assertEqual(r.steering_trace['target'],172.)
        self.assertFalse(r.follow.track.locked)

    def test_stall_boost_cannot_undo_uncertainty_slowdown(self):
        r=ExploreRunner(DEFAULT_CONFIG,SimpleNamespace(log=lambda *a,**kw: None),explorer=object())
        r.stall=SimpleNamespace(stalled=True,update=lambda *args: 1.5,c={'max_out':.6})
        r._through_patch=lambda: ('first','outgoing','right')
        r.junc.lw=24.
        r.follow.last_x,r.follow.missed=130.,0
        r._step=r._drive
        a=frame([[(160,184)]]*14)
        cmd=r.step(a,.05)
        self.assertTrue(r.steering_trace['uncertain'])
        self.assertEqual(cmd,r.last_cmd)
        self.assertNotEqual(r.step(a,.05),r.last_cmd)

    def test_do_not_accept_a_detached_stripe_before_both_arms_are_visible(self):
        f=Follower(DEFAULT_CONFIG)
        self.assertEqual(f.target(frame([[(120,140)]]*14),lw=21,through_side='right'),130.)
        self.assertIsNone(f.target(frame([[(170,190)]]*14),lw=21,through_side='right'))

    def test_unrelated_far_edge_does_not_relabel_the_tracked_lane(self):
        for flip, side in ((False, 'left'), (True, 'right')):
            f = Follower(DEFAULT_CONFIG)
            main = frame([[(141, 179)]] * 14, flip)
            expected = f.target(main, lw=39, through_side=side)
            for runs in ([(0, 81), (141, 179), (282, 319)],
                         [(141, 179), (282, 319)]):
                clutter = frame([runs] * 14, flip)
                self.assertEqual(f.target(clutter, lw=39, through_side=side), expected)

    def test_sudden_shift_resets_derivative_and_slows_one_decision(self):
        f=Follower(DEFAULT_CONFIG)
        f.last_x,f.missed=130.,0
        f.prev_err=-.25
        a=frame([[(157,187)]]*14)
        x=f.target(a,lw=30,through_side='left')
        self.assertTrue(f.uncertain)
        self.assertIsNone(f.prev_err)
        slow=f.command(x,a.w,.05)
        regular=_proportional_command(x,a.w)
        self.assertTrue(0 < sum(slow) < sum(regular))
        self.assertAlmostEqual(slow[0]*regular[1],slow[1]*regular[0])
        x=f.target(a,lw=30,through_side='left')
        self.assertFalse(f.uncertain)
        self.assertEqual(f.command(x,a.w,.05),regular)

    def test_single_row_bridge_cannot_move_track_across_gap(self):
        for flip,side in ((False,'right'),(True,'left')):
            f=Follower(DEFAULT_CONFIG)
            f.last_x, f.missed = (219 if flip else 100),0
            pair=frame([[(87,113),(168,194)]]*14,flip)
            f.target(pair,lw=27,through_side=side)
            a=frame([[(87,113),(168,194)]]*6+[[(132,153)]]*2+[[]]*6,flip)
            self.assertEqual(f.target(a,lw=27,through_side=side),219 if flip else 100)

    def test_uturn_does_not_claim_a_new_patch_without_voting(self):
        r=ExploreRunner(DEFAULT_CONFIG,SimpleNamespace(log=lambda *a,**kw: None))
        r.patch.seed('entry')
        r._piv={'kind':'uturn'}
        r._rejoin(SimpleNamespace(patch_fracs={'ahead':.15}),160)
        self.assertNotEqual(r.patch.active,'ahead')
        a=frame([[]]*14)
        a.patch_fracs={'ahead':.5}
        for _ in range(DEFAULT_CONFIG['patch']['on_frames']-1):
            self.assertIsNone(r.patch.update(a))
        self.assertEqual(r.patch.update(a),'ahead')


def _proportional_command(x,w):
    f=Follower(DEFAULT_CONFIG)
    f.prev_err=None
    return f.command(x,w,.05)
