"""Record only the two AGV windows and the local read-only control status."""
import argparse
import datetime as dt
import json
from pathlib import Path
import sys
import threading
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
FIELD = ROOT / '.field/02'
sys.path.insert(0, str(FIELD / 'video-tools'))
import cv2
from windows_capture import WindowsCapture


def capture(title, key, dest, start, seconds):
    cap = WindowsCapture(window_name=title, cursor_capture=False,
                         secondary_window=False, minimum_update_interval=90)
    last = -1
    done = threading.Event()

    @cap.event
    def on_frame_arrived(frame, control):
        nonlocal last
        elapsed = time.monotonic() - start
        if elapsed > seconds:
            control.stop()
            return
        if elapsed < 0 or elapsed-last < .11:
            return
        last = elapsed
        bgr = frame.frame_buffer[:, :, :3]
        if bgr.shape[1] > 1920:
            bgr = cv2.resize(bgr, (1920, round(bgr.shape[0]*1920/bgr.shape[1])), interpolation=cv2.INTER_AREA)
        result, jpg = cv2.imencode('.jpg', bgr, [cv2.IMWRITE_JPEG_QUALITY, 95])
        if result:
            (dest / f'{key}-{round(elapsed*1000):06d}.jpg').write_bytes(jpg.tobytes())

    @cap.event
    def on_closed():
        done.set()

    return cap, cap.start_free_threaded()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--seconds', type=int, choices=range(5, 121), default=20)
    args = parser.parse_args()
    dest = FIELD / ('record-' + dt.datetime.now().strftime('%Y%m%d-%H%M%S'))
    dest.mkdir()
    print(dest.name, flush=True)
    start = time.monotonic()+1
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    handles = []
    try:
        for window, key in [('AGV · Pi 선반과 상품 마커','pi'), ('agvSimulation (64','ue')]:
            handles.append(capture(window, key, dest, start, args.seconds))
        with (dest/'live.jsonl').open('w',encoding='utf8') as out:
            while time.monotonic()-start < args.seconds:
                row = {}
                try:
                    with opener.open('http://127.0.0.1:8788/control/status', timeout=1) as response:
                        values = json.load(response)
                    v = values['vision']
                    row.update({k:v.get(k) for k in ('state','captured_at','counts','shelf_marker_ids','tracking')})
                    row['ready'] = values.get('ready')
                    sensor = json.loads((ROOT/'.venv/esp32-02.json').read_bytes())
                    row['esp'] = {k:sensor.get(k) for k in ('status','value','timestamp','published')}
                except (ValueError, KeyError, OSError) as err:
                    row['error'] = type(err).__name__
                row.update(ms=round((time.monotonic()-start)*1000),time=time.time())
                print(json.dumps(row), file=out, flush=True)
                time.sleep(.25)
    finally:
        for cap, control in handles:
            if not control.is_finished():
                control.stop()
    for key in ('pi','ue'):
        frames = sorted(dest.glob(key+'-*.jpg'))
        print(key, len(frames), frames[-1].name if frames else 'missing')
        if len(frames) < 2:
            raise RuntimeError('Missing window recording: '+key)


if __name__ == '__main__':
    main()
