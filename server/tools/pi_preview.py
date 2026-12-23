"""Display the camera command's JPEG frames in memory. No additional listener or publisher."""
import base64
import queue
import threading
import time

import cv2
import numpy as np

from vision.shelf_inventory import SHELVES

try:
    import tkinter as tk
except ImportError as exc:
    raise RuntimeError('미리보기에는 Tk를 포함한 PC용 Python이 필요합니다.') from exc


PREFIX = b'N02 PREVIEW '
MAX_LINE = 1_000_000
WAITING = '새 영상 대기 중'
WAITING_SHELVES = '선반 마커 수신 대기 중'


def preview_data(encoded):
    """Convert a bounded 800 × 450 JPEG to binary PPM for Tk."""
    if not encoded.startswith(b'/9j/') or len(encoded) > MAX_LINE:
        raise ValueError('미리보기 JPEG 형식이 올바르지 않습니다.')
    raw = base64.b64decode(encoded, validate=True)
    frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
    if frame is None or frame.shape[:2] != (450, 800):
        raise ValueError('미리보기 해상도는 800 × 450이어야 합니다.')
    return b'P6\n800 450\n255\n' + cv2.cvtColor(frame, cv2.COLOR_BGR2RGB).tobytes()


def product_counts(line):
    if b'| published |' not in line:
        return None
    fields = line.partition(b' | counts ')[2].split()
    if len(fields) != 4 or not all(value.isdigit() and len(value) <= 2 for value in fields):
        return None
    return '       '.join(f'{name} {mid}    {int(value)}개' for mid, (name, value) in
                          enumerate(zip(('우유', '휴지', '계란', '주스'), fields), 30))


def shelf_counts(line):
    """Show the detected slot IDs, including duplicates, grouped by their mapped shelf."""
    if b'| published |' not in line:
        return None
    fields = line.partition(b' | shelf_ids ')[2].partition(b' | counts ')[0].split()
    if fields == [b'-']:
        return '선반 마커 0개'
    if not 1 <= len(fields) <= 64 or not all(
            value.isdigit() and len(value) <= 2 and 1 <= int(value) <= 24 for value in fields):
        return None
    ids = list(map(int, fields))
    groups = []
    for shelf, slots in SHELVES.items():
        hits = []
        for slot in slots:
            count = ids.count(slot)
            if count:
                hits.append(str(slot) if count == 1 else f'{slot}×{count}')
        if hits:
            groups.append(shelf + ' [' + ', '.join(hits) + ']')
    return f'선반 {len(groups)}곳   ·   칸 마커 {len(ids)}개      ' + '     '.join(groups)


def preview_lines(stream):
    """Keep SSH clock requests and status text flowing while the operator views the camera."""
    lines = queue.Queue(maxsize=4)
    stopped = threading.Event()

    def put(item):
        while not stopped.is_set():
            try:
                lines.put(item, timeout=.1)
                return
            except queue.Full:
                pass

    def read():
        try:
            while not stopped.is_set():
                line = stream.readline(MAX_LINE)
                if not line:
                    break
                if not line.endswith(b'\n'):
                    put(ValueError('미리보기 데이터가 너무 길거나 전송 중 끊겼습니다.'))
                    break
                put(line)
        except OSError as exc:
            put(exc)
        finally:
            put(None)

    threading.Thread(target=read, daemon=True, name='pi-preview-reader').start()
    window = None
    last_frame = last_count = None
    try:
        while True:
            if window is not None:
                window.update()
                if stopped.is_set():
                    raise KeyboardInterrupt
                now = time.monotonic()
                if last_frame is not None and now - last_frame > 3:
                    picture.configure(image='', text=WAITING, width=70, height=18)
                    picture.frame = None
                    last_frame = None
                if last_count is not None and now - last_count > 3:
                    detail.configure(text='상품 수량 수신 대기 중')
                    shelves.configure(text=WAITING_SHELVES)
                    last_count = None
            try:
                line = lines.get(timeout=.04)
            except queue.Empty:
                continue
            if line is None:
                return
            if isinstance(line, Exception):
                raise line
            if not line.startswith(PREFIX):
                if window is not None and b' | counts ' in line:
                    counts = product_counts(line)
                    detail.configure(text=counts or '상품 수량 수신 대기 중')
                    shelves.configure(text=shelf_counts(line) or WAITING_SHELVES)
                    last_count = time.monotonic()
                yield line
                continue
            data = preview_data(line[len(PREFIX):].strip())
            if window is None:
                window = tk.Tk()
                window.title('AGV · Pi 선반과 상품 마커')
                window.configure(bg='#11263c')
                window.protocol('WM_DELETE_WINDOW', stopped.set)
                window.bind('<Escape>', lambda _: stopped.set())
                detail = tk.Label(window, text='상품 수량 수신 대기 중', font=('Malgun Gothic', 13, 'bold'),
                                  anchor='w', padx=16, pady=10, fg='#83f6cf', bg='#11263c')
                detail.pack(fill='x')
                shelves = tk.Label(window, text=WAITING_SHELVES, font=('Malgun Gothic', 11, 'bold'),
                                   anchor='w', justify='left', wraplength=760, padx=16, pady=6,
                                   fg='#88d6ff', bg='#11263c')
                shelves.pack(fill='x')
                picture = tk.Label(window, bg='#0a1726', fg='white', bd=0)
                picture.pack(fill='both')
                tk.Label(window, text='파랑은 선반 칸, 초록은 상품    ·    재고 변경 및 영상 저장 없음    ·    Esc로 종료',
                         anchor='w', padx=16, pady=8, fg='#c2d1df', bg='#11263c').pack(fill='x')
            picture.frame = tk.PhotoImage(master=window, data=data, format='ppm')
            picture.configure(image=picture.frame, text='', width=0, height=0)
            last_frame = time.monotonic()
    except tk.TclError:
        raise RuntimeError('미리보기 화면을 열지 못했습니다. Tk 설치 상태를 확인하세요.') from None
    finally:
        stopped.set()
        if window is not None:
            window.destroy()
