"""Jetbot 02 passive floor preview. The only SSH session owns the camera."""
import json
import subprocess
import threading
import time
import tkinter as tk
from pathlib import Path

import cv2
import numpy as np

from field02.probe import STATE, target
from server.tools import jetson_patch as jp


# Reuse the integrated reader's camera lifecycle, colour and line detector.
# No listener on the LAN. One request outstanding, with no buffered video.
VIEW = r"""
def check_track_02(camera, cfg):
    import cv2
    from agv.linecam import PatchTracker, analyze
    if cfg['robot']['id'] != 'physical-2':
        raise ValueError('Unexpected camera profile')
    tracker = PatchTracker(cfg)
    print('AGV_READY', flush=True)
    while True:
        signal.alarm(45)
        request = sys.stdin.buffer.readline(8)
        if request not in (b'NEXT\n', b'VIEW\n'):
            raise SystemExit(0)
        signal.alarm(10)
        frame = camera.read()
        if frame is None or frame.shape != (240, 320, 3):
            raise RuntimeError('Missing 320x240 BGR camera image')
        a = analyze(frame, cfg)
        report = read_patch(frame, lambda image, config: a, tracker, cfg)
        print('AGV_PATCH ' + json.dumps(report), flush=True)
        if request == b'VIEW\n':
            row, centers = a.rows[a.ctrl_idx][:2]
            ok, buf = cv2.imencode('.jpg', frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
            if not ok:
                raise RuntimeError('JPEG error')
            meta = dict(size=int(buf.size), y=int(row), x=[int(v) for v in centers],
                        yellow=float(a.patch_fracs['yellow']))
            print('AGV_FRAME ' + json.dumps(meta), flush=True)
            sys.stdout.buffer.write(buf.tobytes())
            sys.stdout.buffer.flush()
"""


def source_and_command():
    release = json.loads((STATE / 'release.json').read_text(encoding='utf8'))
    if (release.get('robot') != 'physical-2' or not release.get('path') or
            not all(release.get(k, {}).get('ok') is True for k in ('drive', 'imports', 'grip'))):
        raise ValueError('07번 통합본 기체 확인이 필요합니다.')
    source = VIEW.encode('utf8') + Path(jp.__file__).with_name('jetson_reader.py').read_bytes()
    args = jp.command(target(), len(source), release=release['path'])
    args[args.index('ConnectTimeout=12')] = 'ConnectTimeout=25'
    return source, args


def picture(pipe):
    meta = json.loads(jp.receive(pipe, b'AGV_FRAME '))
    n = meta['size']
    if (type(n) is not int or not 0 < n <= 250000 or
            not 0 <= meta['yellow'] <= 1 or not 0 <= meta['y'] < 240 or
            not all(0 <= x < 320 for x in meta['x'])):
        raise ValueError('잘못된 영상 정보')
    raw = pipe.read(n)
    if len(raw) != n:
        raise ValueError('영상 수신 중단')
    bgr = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None or bgr.shape != (240, 320, 3):
        raise ValueError('영상 해상도 오류')
    return meta, raw, bgr


def stream(ssh, done, view):
    client = jp.mqtt.Client(jp.mqtt.CallbackAPIVersion.VERSION2)
    try:
        client.connect_async(jp.HOST, jp.TUNNEL, keepalive=20)
        client.loop_start()
        next_view = 0
        while not done.is_set():
            start, stamp = time.monotonic(), time.time()
            photo = start >= next_view
            ssh.stdin.write(b'VIEW\n' if photo else b'NEXT\n')
            ssh.stdin.flush()
            obs = jp.decode(jp.receive(ssh.stdout, b'AGV_PATCH '), stamp)
            sent = False
            if client.is_connected() and time.monotonic() - start <= .75:
                msg = client.publish('vision/jetson/physical-2/patch', json.dumps(obs),
                                     qos=0, retain=False)
                sent = msg.rc == jp.mqtt.MQTT_ERR_SUCCESS
            if photo:
                meta, raw, bgr = picture(ssh.stdout)
                now = time.monotonic()
                meta.update(rtt=round(now-start, 3), received=time.time(),
                            color=obs['color'], line=obs['line'], published=sent)
                view['frame'] = (start, meta, bgr)
                next_view = max(start + .36, now + .05)
                try:
                    (STATE / 'jetbot-view.jpg').write_bytes(raw)
                    (STATE / 'jetbot-view.json').write_text(json.dumps(meta), encoding='ascii')
                except OSError:
                    pass  # Temporary sharing violations must not stop the camera.
            done.wait(max(.01, .16 - (time.monotonic() - start)))
    except Exception as exc:
        view['error'] = str(exc)
        print('카메라 연결 종료', exc, flush=True)
    finally:
        client.disconnect()
        client.loop_stop()


def show(ssh):
    root = tk.Tk()
    root.title('AGV · Jetbot 02 바닥 카메라')
    root.configure(bg='#101925')
    root.resizable(False, False)
    root.geometry('+32+72')
    def label(text, size, color):
        widget = tk.Label(root, text=text, anchor='w', bg='#101925', fg=color,
                          font=('Malgun Gothic', size, 'bold'))
        widget.pack(fill='x', padx=12, pady=5)
        return widget
    status = label('Jetbot 02    첫 영상 수신 대기', 12, '#93dffc')
    canvas = tk.Canvas(root, width=640, height=480, bg='#050b11', highlightthickness=0)
    canvas.pack()
    line = label('하늘색은 화면 중앙과 조향 기준선입니다.', 11, 'white')
    label('카메라 관측 전용   ·   구동 전에 이 창을 닫아 주세요.', 10, '#b5c8de')
    done, view = threading.Event(), {}
    worker = threading.Thread(target=stream, args=(ssh, done, view), daemon=True)
    worker.start()
    previous = None
    def tick():
        nonlocal previous
        current = view.get('frame')
        if current:
            start, m, bgr = current
            if current is not previous:
                previous = current
                rgb = cv2.cvtColor(cv2.resize(bgr, (640, 480)), cv2.COLOR_BGR2RGB)
                canvas.photo = tk.PhotoImage(data=b'P6\n640 480\n255\n'+rgb.tobytes(), format='PPM')
                canvas.delete('all')
                canvas.create_image(0, 0, anchor='nw', image=canvas.photo)
                y = 2*m['y']
                canvas.create_line(320,0,320,480, fill='#36d4ff', dash=(5,6))
                canvas.create_line(0,y,640,y, fill='#36d4ff', dash=(5,6))
                for x in m['x']:
                    canvas.create_oval(2*x-6,y-6,2*x+6,y+6, outline='#1dff86', width=3)
                line.config(text='검은 선 %d개   |   노란 영역 %.1f%%   |   패치 %s   |   %s' %
                            (len(m['x']), 100*m['yellow'], m['color'] or '없음',
                             '관제 송신' if m['published'] else '관제 송신 대기'))
            age = time.monotonic()-start
            late = age > .9
            status.config(text='Jetbot 02    %s    |    요청 후 %.1f초    |    영상 수신 %.2f초' %
                          ('지연 · 마지막 화면' if late else '바닥 카메라', age, m['rtt']),
                          fg='#ffba64' if late else '#84efc6')
        if 'error' in view:
            status.config(text='연결 종료   ·   마지막 화면입니다. 16번 창을 확인하세요.', fg='#ff986c')
            return
        root.after(100, tick)
    root.after(10, tick)
    try:
        root.mainloop()
    finally:
        done.set()
        worker.join(.4)


def main():
    source, args = source_and_command()
    print('Jetbot 2번 바닥 카메라 전용 · 비밀번호는 이 창에만 입력하세요.')
    print('바퀴·팔은 구동하지 않습니다. 이 PC에는 최신 사진 한 장만 유지합니다.', flush=True)
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as ssh:
        try:
            ssh.stdin.write(source)
            ssh.stdin.flush()
            jp.receive(ssh.stdout, b'AGV_READY')
            print('카메라 연결 완료. 종료하려면 미리보기 창을 닫으세요.', flush=True)
            show(ssh)
        finally:
            if ssh.poll() is None:
                ssh.stdin.close()
                try:
                    ssh.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    ssh.terminate()


if __name__ == '__main__':
    main()
