"""원본 BGR과 조향 결정을 같은 번호로 기록한다 (Python 3.6).

steering.jsonl의 frame은 camera.mp4의 0부터 시작하는 프레임 번호다.
ts는 카메라 읽기 직후의 PC/차량 시각, dt는 제어기에 넘긴 시간이다.
left, right는 motors.set에 보낸 명령이며 바퀴의 실측 속도는 아니다.
raw_all은 줄별 [시작, 끝], rows는 [y, [중심들]], widths는 해당 선폭,
decision은 주행기가 선택한 위치·근거·경로 제약이다.

사건 전후 원본은 steering-frames/%06d.png에서 cv2.IMREAD_COLOR로 읽는다.
카메라 녹화는 계속되며, 이 추가 기록만 용량을 제한한다. 오래된 줄은
steering-prev.jsonl에 한 번 더 보존한다. 겹치는 구간은 한 번만 저장한다.
제어 루프는 큐가 찼을 때 기다리지 않는다. 누락 수는 각 줄의 dropped와
종료 후 steering-summary.json에 남긴다.
"""
from collections import deque
from copy import deepcopy
import json
from pathlib import Path
from queue import Empty, Full, Queue
import sys
import tempfile
from threading import Thread

import cv2


class SteeringLog(object):
    """제어 루프에서는 원본과 작은 관측값을 복사한다. 인코딩·저장은 별도 스레드에서 수행한다."""

    def __init__(self, out, pre=12, post=12, queue_size=32,
                 image_bytes=128*1024*1024, log_bytes=16*1024*1024):
        self.root = Path(out)
        if any(self.root.glob("steering*")):
            # Explicit output directory reuse must never evict a prior run.
            self.root = Path(tempfile.mkdtemp(dir=str(out), prefix="steering-"))
        self.frames = self.root / "steering-frames"
        self.frames.mkdir()
        self.path = self.root / "steering.jsonl"
        self.queue = Queue(maxsize=max(1, queue_size))
        self.history = deque(maxlen=pre)
        self.post = post
        self.keep_until = -1
        self.log_bytes = log_bytes
        self.image_bytes = image_bytes
        self.used = 0
        self.saved = deque()
        self.dropped = 0
        self.missed_images = 0
        self.image_error = None
        self.error = None
        self.closed = False
        self.previous = None
        self.worker = Thread(target=self._write, name="steering-log", daemon=True)
        self.worker.start()

    def capture(self, n, now, dt, frame, runner, left, right):
        """Call once after motors.set, before any controller callbacks can change state."""
        if self.closed or self.error is not None or self.queue.full():
            self.dropped += 1
            return
        j = runner.junc
        an = runner.last_an
        decision = getattr(runner, "steering_trace", None)
        row = dict(frame=n, ts=now, dt=dt, left=left, right=right, state=runner.state,
                   choice=runner.choice, patch=runner.patch.active, split=j.in_split,
                   fork_ahead=j.fork_ahead, junction=j.state, lost_s=runner.lost_s,
                   lw=getattr(j, "lw", None), decision=decision, dropped=self.dropped)
        if an is not None:
            for field in ("rows", "widths", "raw_all", "ctrl_idx", "v_max", "v_dark",
                          "mat_v", "line_v", "patch_fracs", "stem"):
                row[field] = getattr(an, field, None)
            if not row["raw_all"]:
                row["raw_all"] = getattr(an, "raw", None)
        try:
            self.queue.put_nowait((deepcopy(row), frame.copy()))
        except Full:
            self.dropped += 1

    def _save(self, idx, frame):
        # A failed image must not hide a later stop or the commands leading to it.
        try:
            self._png(idx, frame)
        except (cv2.error, OSError) as exc:
            self.image_error = str(exc)
            self.missed_images += 1

    def _png(self, idx, frame):
        ok, data = cv2.imencode(".png", frame, [cv2.IMWRITE_PNG_COMPRESSION, 1])
        if not ok or data.nbytes > self.image_bytes:
            self.missed_images += 1
            return
        while self.used + data.nbytes > self.image_bytes:
            path, size = self.saved[0]
            path.unlink()
            self.saved.popleft()
            self.used -= size
        path = self.frames / ("%06d.png" % idx)
        with path.open("xb") as f:
            f.write(data)
        self.saved.append((path, data.nbytes))
        self.used += data.nbytes

    def _window(self, row, frame):
        n = row["frame"]
        d = row["decision"] or {}
        if row["state"] == "hold":
            trigger = self.previous not in (None, "hold")
        else:
            trigger = bool(row["patch"] or row["split"] or row["fork_ahead"] or
                           row["junction"] == "two" or row["choice"] or row["lost_s"] or
                           d.get("uncertain") or d.get("switched"))
        self.previous = row["state"]
        if trigger:
            self.keep_until = n + self.post
        if n > self.keep_until:
            self.history.append((n, frame))
            return
        while self.history:
            idx, img = self.history.popleft()
            if idx >= n - self.history.maxlen:
                self._save(idx, img)
        self._save(n, frame)

    def _write(self):
        try:
            log = self.path.open("xb")
            try:
                while not self.closed or not self.queue.empty():
                    try:
                        row, frame = self.queue.get(timeout=.1)
                    except Empty:
                        continue
                    line = (json.dumps(row, separators=(",", ":"), default=lambda x: x.item())
                            + "\n").encode("utf-8")
                    if log.tell() + len(line) > self.log_bytes:
                        log.close()
                        self.path.replace(self.root / "steering-prev.jsonl")
                        log = self.path.open("xb")
                    log.write(line)
                    log.flush()
                    self._window(row, frame)
            finally:
                log.close()
        except Exception as exc:
            # Recorder faults do not interrupt steering or motor shutdown.
            self.error = str(exc)
            print("steering log:", self.error, file=sys.stderr)

    def close(self):
        if self.closed:
            return
        self.closed = True
        self.worker.join(timeout=5)
        summary = dict(dropped=self.dropped, missed_images=self.missed_images,
                       pending=self.queue.qsize(), incomplete=self.worker.is_alive(),
                       error=self.error, image_error=self.image_error)
        try:
            (self.root / "steering-summary.json").write_text(json.dumps(summary), encoding="utf-8")
        except OSError as exc:
            print("steering summary:", exc, file=sys.stderr)
