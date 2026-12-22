"""Display-only ranging with the fixed Jetson 1 camera and equal-sized patches."""
from collections import deque
import json
from statistics import median

# Explicit installation convention: N04 -> N05 along the outer loop.
LOOP_HEADINGS = dict(orange=0, purple=0, green=0, skyblue=90,
                     yellow=180, red=180, blue=180, pink=-90)


class RangeSession:
    """Keep the latest numeric contours, never the camera image or a stale position."""

    def __init__(self, diagnostic, profile, loop_forward=False, purple_reference=None):
        self.diagnostic = diagnostic
        self.profile = profile
        self.tilt = None
        self.version = None
        self.model = None
        self.samples = deque(maxlen=7)
        self.window = deque(maxlen=3)
        self.last = self.written = 0.
        self.headings = LOOP_HEADINGS if loop_forward else {'yellow': 180}
        self.color = None
        self.reference = purple_reference if loop_forward else None
        self.reference_version = None
        self.anchor = None

    def _correct_purple(self, distance):
        """Single local reference. Preserve live changes in the camera distance."""
        if self.reference is None:
            return distance
        try:
            version = self.reference.stat().st_mtime_ns
            if self.reference_version != version:
                ref = json.loads(self.reference.read_text(encoding='utf8'))
                start, end = ref['chassis_to_crossing_mm']
                projected = ref['projected_mm']
                if (ref['view'] != 'AGV_01:N01->N04' or abs(self.tilt - ref['tilt_deg']) > 1.
                        or not all(type(v) is int and 80 <= v <= 420 for v in (start, end, projected))
                        or start > end):
                    return None
                self.anchor = projected, round((start + end) / 2)
                self.reference_version = version
                print('N04 · 카메라 %d mm → 현장 기준 %d mm' % self.anchor, flush=True)
        except (ValueError, KeyError, TypeError, OSError):
            return None
        projected, centre = self.anchor
        delta = distance - projected
        corrected = centre + delta
        # Avoid extrapolating a one-point correction far from the surveyed pose.
        if abs(delta) <= self.model.length / 2 and 80 <= corrected <= 420:
            return corrected
        return None

    def __call__(self, color, outline, stamp):
        if stamp - self.last > 1.2 or stamp <= self.last or color != self.color:
            self.window.clear()
            self.samples.clear()
            self.written = 0.
        self.color = color
        self.last = stamp
        if color not in self.headings:
            return None
        point = None
        try:
            version = self.profile.stat().st_mtime_ns
            if self.version != version:
                self.window.clear()
                self.model = None
                from server.tools.patch_projection import FloorProjection
                self.model = FloorProjection(json.loads(self.profile.read_text(encoding='utf8')), self.tilt)
                self.version = version
                print('Jetson 1 · 차체 중심 기준 바닥 보정값을 적용했습니다.', flush=True)
            if self.model and outline:
                point = self.model.measure(outline)
        except (OSError, ValueError, KeyError, TypeError, ImportError):
            self.model = self.version = None
        if point is None:
            self.window.clear()
        else:
            self.window.append(point)
        result = None
        if len(self.window) == self.window.maxlen:
            if all(max(v) - min(v) <= 35 for v in zip(*self.window)):
                result = tuple(round(median(v)) for v in zip(*self.window))
        before = result
        if color == 'purple' and result is not None:
            corrected = self._correct_purple(result[0])
            result = (corrected, result[1]) if corrected is not None else None
        self.samples.append(dict(t=stamp, outline=outline, raw_mm=point,
                                 projected_mm=before, filtered_mm=result))
        if stamp - self.written >= 1:
            self.written = stamp
            try:
                tmp = self.diagnostic.with_suffix('.tmp')
                tmp.write_text(json.dumps(dict(color=color, heading_deg=self.headings[color],
                                               tilt=self.tilt, loaded=self.model is not None,
                                               samples=list(self.samples))), encoding='ascii')
                tmp.replace(self.diagnostic)
            except OSError:
                pass
        return result
