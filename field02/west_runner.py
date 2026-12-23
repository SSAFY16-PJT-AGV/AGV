"""One supervised westbound physical-2 leg. No camera, link or motor I/O.

The caller verifies the live westbound start, maintains the order interlock
and DriveWatch, and brakes on *every* zero pair before calling ctl.step().
Only the pinned #23 centre image enables final optical alignment. The
ordinary runner's timed offset is never used as proof of arrival here.
"""
import hashlib

import cv2
import numpy as np

from agv.nav.navigator import ConfirmedWestStart
from agv.runner import ExploreRunner


WEST_CENTER_SHA256 = 'c85db9a8229ae65dcde3408728b1846ef28c7e86e8067395a999976277172722'
WEST_ROUTE = ['N06', 'J06', 'J07', 'N03']


def _west_blue(frame, cfg):
    """Same bilateral 4% / 98% row quantiles as #23 align03.next_blue."""
    h, s, v = cv2.split(cv2.cvtColor(frame, cv2.COLOR_BGR2HSV))
    pc = cfg['patch']
    mask = np.zeros_like(h, dtype=bool)
    for lo, hi in pc['colors']['blue']:
        mask |= (lo <= h) & (h <= hi)
    mask &= (s >= pc['s_min']) & (v >= pc['v_min'])
    edges = []
    for half in (mask[:, 35:160], mask[:, 160:285]):
        rows = half.sum(axis=1)
        rows[:40] = 0
        rows[rows < 9] = 0
        total = rows.sum()
        top, bottom = np.searchsorted(rows.cumsum(), total*np.array([.04, .98])).tolist()
        if total < 170 or not 8 <= bottom-top <= 111 or bottom >= 225:
            raise ValueError('missing or ambiguous N02 edge')
        edges.append(bottom)
    if abs(edges[0]-edges[1]) > 10:
        raise ValueError('uneven N02 edge')
    return sum(edges)*.5, mask[96:210, 35:285]


def _west_axis(an):
    xs = []
    for i in range(an.ctrl_idx-4, an.ctrl_idx+2):
        middle = [x for x, w in zip(an.rows[i][1], an.widths[i])
                  if abs(x-160) < 36 and 8 <= w <= 37]
        if len(middle) > 1:
            raise ValueError('ambiguous N03 stripe')
        xs.extend(middle)
    if len(xs) < 4 or max(xs)-min(xs) >= 18:
        raise ValueError('lost N03 stripe')
    return float(np.median(xs))


class WestRunner(ExploreRunner):
    def __init__(self, cfg, logger, explorer, reference=None):
        nav, graph = explorer, explorer.m
        if (type(getattr(nav, '_proof', None)) is not ConfirmedWestStart
                or nav.confirmed_start_edge != 'E6' or nav.stop_offset_mm != 75.
                or not nav.hold_at_end or cfg['robot']['id'] != 'physical-2'
                or cfg['patch']['stop_on_exit'] is not True or cfg['patch']['exit_offset_mm'] != 75
                or cfg['patch']['length_mm'] != 150 or cfg['follow']['base_speed'] != .30
                or cfg['geom']['ctrl_ahead_mm'] != 278 or cfg['geom']['patch_ahead_mm'] != 260
                or graph.by_color.get('red') != 'N03' or graph.by_color.get('blue') != 'N02'
                or graph.spur_side_at('N03', 'f') != 'left'
                or graph.nodes['J06']['branches']['left'] != 'E8'
                or abs(graph.edges['E10']['len']-75.-278.) >= 10
                or any((graph.edges[k]['from'], graph.edges[k]['to'], graph.edges[k]['dir'],
                        graph.edges[k]['spur']) != (a, b, 'f', False)
                       for k, a, b in zip(('E7', 'E8', 'E9', 'E10'), WEST_ROUTE,
                                          WEST_ROUTE[1:]+['N02']))):
            raise ValueError('unverified westbound origin, profile or map')
        nav._check_start()
        self._template = None
        if reference is not None:
            if type(reference) is not bytes or hashlib.sha256(reference).hexdigest() != WEST_CENTER_SHA256:
                raise ValueError('wrong #23 centre reference')
            image = cv2.imdecode(np.frombuffer(reference, np.uint8), cv2.IMREAD_COLOR)
            edge, self._template = _west_blue(image, cfg)
            if image.shape != (240, 320, 3) or abs(edge-185.) > 1:
                raise ValueError('invalid #23 centre geometry')
        # east_drive.east_cfg. The single 27B crossing measured 36.42 mm/s
        # at mean output .271. Scale only the odometry prior, never the power.
        local = dict(cfg, line=dict(cfg['line'], v_split=.42),
                     speedcal=dict(cfg['speedcal'], row_top=.56, max_frames=440),
                     follow=dict(cfg['follow'], kd=.012, max_cmd=.39))
        super().__init__(local, logger, mode='drive', explorer=nav,
                         speed_mm_s=36.42*.30/.271, robot_id='physical-2')
        self.west_reason = self.blue_edge = self._previous_frame = None
        self.red_exit = self.center_verified = False
        self._landmarks = []
        self._entry = []
        self._braked = []
        self._blue_peak = self._progress = self._alignment = 0.
        self._advances = 0

    def _dispatch(self, ev):
        kind = ev['type']
        if kind in ('split', 'merge', 'patch', 'cross'):
            self._landmarks.append(ev['fields'].get('choice') if kind == 'split'
                                   else ev['fields'].get('color') if kind == 'patch' else kind)
        super()._dispatch(ev)

    def _block_exit(self, reason):
        self.west_reason = self.west_reason or reason
        self._sent = (0., 0.)
        return super()._block_exit(reason)

    def resume(self):
        # Even an otherwise valid next order cannot re-arm this one-shot leg.
        if self.hold_reason != 'wait_order' or self.center_verified:
            return False
        return super().resume()

    def _do_stop(self, req):
        if req.get('reason') in ('nav_hold', 'nav_arrived') and not (
                self.center_verified and req is self._stop_req and req.get('node') == 'N03'
                and req.get('reason') == 'nav_hold' and req.get('hold') is True):
            return self._block_exit('N03 centre not verified')
        super()._do_stop(req)

    def _on_route(self):
        nav = self.ex
        where = nav.where() or {}
        return (nav.route == WEST_ROUTE and nav.allowed == {'E7', 'E8', 'E9'}
                and nav.target == nav.final == 'N03' and not nav.relocalized
                and nav.spur is None and nav._uturn is None and nav.hold_at_end
                and where.get('known') and where.get('dir') == 'fwd'
                and where.get('edge') in ('E7', 'E8', 'E9', 'E10')
                and self._landmarks == ['left', 'merge', 'red'][:len(self._landmarks)]
                and not (self.v_plan or self.crossing or self.search_side or self.lost_s)
                and self.choice in (None, 'left') and not self.stall.stalled
                and self.stall.boost == 1. and 0 <= self.odo < 900.)

    def step(self, frame, dt):
        if self.finished or self.state == 'hold' or self._exit_fault:
            return 0., 0.
        if (self.state != 'follow' or not self._on_route() or not 0. < dt < .15
                or not isinstance(frame, np.ndarray) or frame.dtype != np.uint8
                or frame.shape != (240, 320, 3) or np.array_equal(frame, self._previous_frame)):
            return self._block_exit('invalid westbound state, camera or route')
        self._previous_frame = frame.copy()
        try:
            pair = super().step(frame, dt)
        except Exception:
            self._block_exit('westbound frame processing failed')
            raise
        if self._exit_fault:
            return 0., 0.
        if self.last_an is None or any(v >= self.cfg['patch']['on_frac']
                                      for k, v in self.last_an.patch_fracs.items() if k != 'red'):
            return self._block_exit('unexpected patch on N03 approach')
        if (not self._on_route() or self.finished or
                (self.state != 'follow' and not (self.state == 'hold' and self.center_verified))):
            return self._block_exit('unexpected westbound maneuver or stop')
        if pair != (0., 0.) and (not all(.10 <= v <= .45 for v in pair)
                                or abs(pair[0]-pair[1]) > .28 or pair != self._sent
                                or not any(xs for _, xs in self.last_an.rows[self.last_an.ctrl_idx:])
                                or self.follow.last_x is None or abs(self.follow.last_x-160) >= 68):
            return self._block_exit('unsafe westbound output or lost stripe')
        return pair

    def _drive(self, an, dt):
        if self._patch_exit is not None and self._template is not None and len(self._entry) < 8:
            self.t += dt
            self.cal.reset()
            self.last_cmd = (0., 0.)
            return self.last_cmd
        pair = super()._drive(an, dt)
        if self._patch_exit is not None and self._template is not None and pair != (0., 0.):
            x = self.follow.last_x
            if (not all(.10 <= v <= .40 for v in pair) or abs(pair[0]-pair[1]) >= .20
                    or x is None or abs(x-160) >= 32 or abs(x-self._axis) >= 14):
                return self._block_exit('unsafe N03 alignment')
        return pair

    def _step_patch_exit(self, frame, an, dt):
        req = self._stop_req
        if (not self._landmarks or req.get('node') != 'N03' or req.get('reason') != 'nav_hold'
                or self._patch_exit.color != 'red' or not self._on_route()):
            return self._block_exit('unverified J06 or N03 request')
        if self._template is not None:
            try:
                y, self._blue_mask = _west_blue(frame, self.cfg)
                self._axis = _west_axis(an)
            except ValueError as exc:
                return self._block_exit(str(exc))
            if (any(v >= .06 for k, v in an.patch_fracs.items() if k not in ('blue', 'red'))
                    or (not self.red_exit and y >= 180)
                    or (self.blue_edge is not None and not -5 <= y-self.blue_edge <= 14)
                    or y < self._blue_peak-6):
                return self._block_exit('unexpected colour or N02 edge jump')
            self.blue_edge = y
            if len(self._entry) < 8:
                self._entry.append((y, self._axis))
                if (not 70 <= y <= 104 or not .20 <= an.patch_fracs['red'] <= .44
                        or abs(self._axis-155.5) >= 14 or np.max(np.ptp(self._entry, axis=0)) >= 6):
                    return self._block_exit('not the #23 approach')
            else:
                self._alignment += dt
                self._progress += dt
            if y >= self._blue_peak+2:
                self._blue_peak = y
                self._advances += 1
                self._progress = 0.
            if self._progress >= .95 or self._alignment >= 5.5:
                return self._block_exit('stalled N02 edge or alignment timeout')
        pair = super()._step_patch_exit(frame, an, dt)
        if self._exit_advance is not None and not self.red_exit:
            self.red_exit = True
            if (self._template is None or not self._patch_exit.movement_detected
                    or self._landmarks != ['left', 'merge', 'red']
                    or (self.ex.where() or {}).get('edge') != 'E10'):
                return self._block_exit('red exit only, N03 centre unconfirmed')
            # With an independent #23 visual ruler, the existing map limit
            # remains an absolute ceiling, never an arrival condition.
            self._exit_advance['end'] = req['pos']
        return pair

    def _step_exit_advance(self, frame, an, dt):
        from agv.patch_exit import offset_analysis
        stage = self._exit_advance
        stage['elapsed'] += dt
        an = offset_analysis(frame, an, self.cfg)
        rows = an.rows[an.ctrl_idx-3:an.ctrl_idx+2]
        if (not self.red_exit or self._template is None or stage['elapsed'] >= 3.8
                or any(v >= .04 for k, v in an.patch_fracs.items() if k != 'blue')
                or an.patch_fracs['blue'] >= self.cfg['patch']['on_frac']
                or self.patch.active is not None or len(rows) != 5
                or any(len(xs) != 1 or abs(xs[0]-160) >= 44 for _, xs in rows)
                or np.ptp([xs[0] for _, xs in rows]) >= 16):
            return self._block_exit('N03 stripe, colour or time limit')
        if not self._braked and self.blue_edge < 185.:
            return self._drive(an, dt)
        # Brake immediately. Five subsequent fresh views must agree while
        # the caller holds zero before nav_hold can acknowledge rear_clear.
        overlap = np.count_nonzero(self._blue_mask & self._template)
        union = np.count_nonzero(self._blue_mask | self._template)
        self._braked.append((self.blue_edge, self._axis))
        if (not 183 <= self.blue_edge <= 190 or self._advances < 8
                or overlap < .75*union or np.max(np.ptp(self._braked, axis=0)) >= 4
                or self._landmarks != ['left', 'merge', 'red'] or self.pending is not None
                or self.ex.at_node != 'N03' or not self.ex.holds_for('N03')):
            return self._block_exit('unconfirmed #23 centre stop')
        self.t += dt
        self.last_cmd = (0., 0.)
        if len(self._braked) == 6:
            self.center_verified = True
            self.west_reason = 'N03_blue_reference_stop'
            self._do_stop(self._stop_req)
        return 0., 0.
