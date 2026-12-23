"""Edit only the two recorded Pi / UE desktop feeds and their measurements.

Run from AGV-Integrated with .venv/Scripts/python.exe -B -m field02.edit_demo.
All intermediate frames and the decode contact sheet stay under .field/02/video-edit.
"""
import json
import os
from functools import lru_cache
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
FIELD = ROOT / ".field/02"
WORK = FIELD / "video-edit"
OUT = ROOT.parent / "output/AGV-02/01-02-통신과-센서.mp4"
sys.path.insert(0, str(FIELD / "video-tools"))
os.environ["OPENBLAS_NUM_THREADS"] = "1"
os.environ["OMP_NUM_THREADS"] = "1"
from PIL import Image, ImageDraw, ImageFont
from imageio_ffmpeg import get_ffmpeg_exe

PI = FIELD / "record-20261223-113628"
RISK = FIELD / "record-20261223-113722"
WIDTH, HEIGHT, FPS = 1920, 1080, 30
WHITE, MUTED, SUBTLE = "#f1f7fc", "#adbed0", "#8199b1"
GREEN, BLUE, GOLD = "#65ebc8", "#65d7ff", "#ffd14e"
LINE, INK = "#304456", "#0b1724"
FONT = Path(os.environ["WINDIR"]) / "Fonts"
LEVELS = {0: ("안전", "#5bd283"), 25: ("낮음", "#c3e759"), 50: ("주의", "#ffec00"),
          75: ("높음", "#ffa000"), 100: ("위험", "#f34042")}
# Choose a frame AFTER each UE measurement, once the road colour and AGV_02 label appeared.
# The first number is from risk.json, the second from the UE JPEG filename.
CUTS = [(6119, 6156), (6629, 6828), (7160, 7531), (8097, 8390), (65877, 66062)]


def check(ok, message):
    if not ok:
        raise ValueError(message)


@lru_cache(None)
def font(size, weight, numeric):
    if numeric:
        return ImageFont.truetype(str(FONT / "bahnschrift.ttf"), size)
    face = ImageFont.truetype(str(FONT / "NotoSansKR-VF.ttf"), size)
    face.set_variation_by_axes([weight])
    return face


def label(d, x, y, text, size, color=WHITE, weight=600, anchor="lm", numeric=False):
    face = font(size, weight, numeric)
    # Centre on the visible ink, independently of the typeface's baseline.
    l, t, r, b = d.textbbox((0, 0), text, font=face)
    x = round(x - {"l": l, "m": (l + r)/2, "r": r}[anchor[0]])
    y = round(y - (t+b)/2)
    check(0 <= x+l and x+r <= WIDTH and y+t >= 0 and y+b < HEIGHT, text)
    d.text((x, y), text, font=face, fill=color)
    return x + r


def plate(part, title):
    page = Image.new("RGB", (WIDTH, HEIGHT), INK)
    d = ImageDraw.Draw(page)
    d.rectangle((0, 928, WIDTH, HEIGHT-1), fill="#101f2e")
    d.rectangle((80, 61, 89, 95), fill=GREEN)
    label(d, 110, 78, part, 30, GREEN, 650)
    label(d, 1840, 78, "2026.12.23     /     AGV_02     /     정지 상태 관측", 26, MUTED, 500, "rm")
    label(d, 80, 163, title, 60, WHITE, 760)
    d.line((80, 219, 1840, 219), LINE, 2)
    return page


def footer(page, source, when, subtitle):
    d = ImageDraw.Draw(page)
    label(d, 80, 878, source, 26, MUTED, 480)
    label(d, 1840, 878, when, 26, MUTED, 480, "rm")
    label(d, 960, 996, subtitle, 40, WHITE, 580, "mm")


def crop(page, image, rect, dest=(80, 246, 1184, 592), radius=15):
    x, y, w, h = dest
    shot = image.crop(rect).resize((w, h), Image.Resampling.LANCZOS)
    mask = Image.new("L", (w, h))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, w-1, h-1), radius, fill=255)
    page.paste(shot, (x, y), mask)


def frame(folder, kind, stamp):
    with Image.open(folder / f"{kind}-{stamp:06d}.jpg") as src:
        check(src.size == (1440, 852), "unrecognised source")
        return src.convert("RGB")


@lru_cache(None)
def live(folder):
    return [json.loads(line) for line in (folder / "live.jsonl").read_text("utf8").splitlines()]


def observation(folder, ms):
    record = min(live(folder), key=lambda row: abs(ms-row["ms"]))
    check(abs(record["ms"]-ms) <= 350 and record["state"] == "live", "no current observation")
    return record


def position(folder, ms):
    tracking = observation(folder, ms)["tracking"]
    check(tracking["state"] == "live", "stale position")
    vehicle = next(item for item in tracking["robots"] if item["agv_id"] == "AGV_02")
    patch = next(item for item in tracking["patch_readers"] if item["robot_id"] == vehicle["robot_id"])
    check(vehicle["current_node"] == "N06" and patch["color"] == "yellow" and patch["line"],
          "unexpected tracking sample")
    return vehicle


def shelf(ms, second):
    r = observation(PI, ms)
    ids, counts = r["shelf_marker_ids"], r["counts"]
    check(ids == [21, 22, 23, 24] and counts == [1, 1, 0, 1], "unexpected shelf sample")
    page = plate("01    실물 관제", "Pi 카메라가 선반과 상품을 구분합니다")
    crop(page, frame(PI, "pi", ms), (54, 234, 1282, 848))
    d = ImageDraw.Draw(page)
    label(d, 1320, 283, "N06 선반", 44, WHITE, 750)
    label(d, 1320, 361, "칸 마커", 29, MUTED)
    label(d, 1840, 361, "   ".join(map(str, ids)), 39, BLUE, 680, "rm")
    d.line((1320, 411, 1840, 411), LINE, 2)
    for x, txt, align in [(1320, "상품", "lm"), (1575, "검출 ID", "mm"), (1840, "수량", "rm")]:
        label(d, x, 454, txt, 26, MUTED, 500, align)
    for i, (item, tag, qty) in enumerate(zip(("우유", "휴지", "계란", "주스"),
                                             (30, 31, None, 33), counts)):
        y = 528 + i*85
        label(d, 1320, y, item, 36, WHITE if qty else SUBTLE)
        label(d, 1575, y, str(tag) if tag else "—", 39, "#bcf55d" if qty else SUBTLE, 650, "mm")
        label(d, 1840, y, f"{qty}개", 36, WHITE if qty else SUBTLE, 650, "rm")
    footer(page, "Raspberry Pi  /  상품 카메라 녹화", "관제 수신 내역   ·   선반 1곳",
           "연두색 마커로 우유와 휴지, 주스를 한 개씩 확인했습니다." if second else
           "파란색 마커 21번부터 24번까지가 N06 선반의 네 칸입니다.")
    return page


def location(ms, second):
    robot = position(PI, ms)
    page = plate("01    실물 관제", "관제와 Unreal에서 2호기의 위치를 확인합니다")
    original = frame(PI, "ue", ms)
    # Exclude the window decoration, the inactive Jetson 01 HUD and the menu.
    box = (656, 340, 1360, 692) if second else (150, 126, 1282, 692)
    crop(page, original, box)
    d = ImageDraw.Draw(page)
    scale = 1184 / (box[2]-box[0])
    x, y = round(80 + scale*(1027-box[0])), round(246 + scale*(572-box[1]))
    # Callout for the real 3D vehicle. Do not cover its yellow patch or original N06 label.
    radius = round(48*scale)
    for width, tone in [(8, INK), (4, GOLD)]:
        d.arc((x-radius, y-radius, x+radius, y+radius), 148, 404, fill=tone, width=width)
    d.line((x, y-radius, x, y-radius-36), fill=INK, width=4)
    d.rounded_rectangle((x-85, y-radius-88, x+85, y-radius-34), 9, fill=INK)
    label(d, x, y-radius-61, robot["agv_id"], 27, GOLD, 720, "mm")
    label(d, 1320, 295, "관제 위치", 31, MUTED)
    label(d, 1314, 427, robot["current_node"], 158, GOLD, numeric=True)
    d.line((1320, 553, 1840, 553), LINE, 2)
    for i, (k, v) in enumerate([("차량", robot["agv_id"]), ("바닥 패치", "노란색"), ("주행선", "감지")]):
        yrow = 616 + i*87
        label(d, 1320, yrow, k, 31, MUTED, 500)
        label(d, 1840, yrow, v, 38, GOLD if i == 1 else WHITE, 660, "rm")
    footer(page, "Unreal Engine  /  N06 확대" if second else "Unreal Engine  /  매장 디지털 트윈",
           "위치 수신 장면 발췌   ·   2호기 정지",
           "위치 신호가 늦어지면 새 위치와 위험도 표시를 보류합니다." if second else
           "2호기가 감지한 노란색 패치는 지도에서 N06에 해당합니다.")
    return page


def sensor(idx, stamp, ms):
    # UE receives a separate stream. Do not substitute a browser/ESP sample or
    # attach measurements from the other take just because the times are close.
    readings = json.loads((RISK / "risk.json").read_bytes())
    latest = max(row for row in readings if row[0] <= ms)
    check(latest[0] == stamp and 0 <= ms-stamp < 500, "incorrect UE sample alignment")
    distance, score = latest[1:]
    name, color = LEVELS[score]
    robot = position(RISK, ms)
    original = frame(RISK, "ue", ms)
    road, tag = original.getpixel((880, 572)), original.getpixel((878, 605))
    expected = bytes.fromhex(color[1:])
    check(max(abs(a-b) for a, b in zip(expected, road)) < 10, "road colour mismatch")
    check(tag[2] > 150 and tag[1] < 100 and tag[0] > 95, "AGV_02 label absent")
    page = plate("02    초음파 센서", "측정 거리에 따라 N06의 위험도 색이 바뀝니다")
    crop(page, original, (278, 222, 1152, 659))
    d = ImageDraw.Draw(page)
    # The zoom is a second crop of this exact frame, with no recolouring.
    crop(page, original, (842, 519, 954, 631), (1620, 250, 220, 220))
    label(d, 1320, 292, "위험도", 30, MUTED, 550)
    label(d, 1320, 379, name, 73, color, 770)
    label(d, 1320, 455, f"{score} / 100", 36, WHITE, 650)
    label(d, 1730, 505, robot["current_node"] + " 확대", 24, MUTED, 500, "mm")
    d.line((1320, 543, 1840, 543), LINE, 2)
    label(d, 1320, 591, "초음파 측정 거리", 29, MUTED, 550)
    edge = label(d, 1316, 686, f"{distance:.2f}", 111, WHITE, numeric=True)
    label(d, edge+17, 706, "cm", 44, MUTED, 550)
    for i, (key, (grade, col)) in enumerate(LEVELS.items()):
        start = 1320+i*106
        d.rounded_rectangle((start, 766 if key == score else 774, start+95, 783), 3, fill=col)
        label(d, start+47, 816, grade, 25, WHITE if key == score else MUTED,
              760 if key == score else 450, "mm")
    captions = (
        "센서가 가까운 물체를 감지하자 N06 구간이 빨간색으로 표시됐습니다.",
        "거리가 11.94cm로 늘면서 위험도가 ‘높음’으로 내려갔습니다.",
        "23.26cm가 수신된 시점에는 노란색 ‘주의’가 표시됐습니다.",
        "51.95cm에서는 위험도가 0으로 내려가 구간이 초록색으로 바뀌었습니다.",
        "약 58초 뒤, 32.60cm가 수신되자 연두색 ‘낮음’으로 바뀌었습니다.",
    )
    footer(page, "Unreal Engine  /  위험도 지도 정지 화면   ·   AGV_02",
           f"센서 녹화 시작 후  {stamp/1000:.3f}초    ·    장면 {idx+1} / 5", captions[idx])
    return page


def compose():
    WORK.mkdir(exist_ok=True, parents=True)
    entries = []

    def put(page, frames):
        path = WORK / f"plate-{len(entries):02d}.png"
        page.save(path, compress_level=1)
        entries.append((path, frames))

    # Keep the Pi camera's original sample cadence. UE excerpts are held for reading.
    stamps = sorted(int(p.stem[3:]) for p in PI.glob("pi-*.jpg"))
    start = stamps[0]
    timeline = [(round((ms-start)*FPS/1000), ms) for ms in stamps if ms < start + 6600]
    for (n, ms), (end, _) in zip(timeline, timeline[1:]+[(198, None)]):
        put(shelf(ms, n >= 95), end-n)
    put(location(5250, False), 96)
    put(location(8375, True), 96)
    for idx, (stamp, ms) in enumerate(CUTS):
        put(sensor(idx, stamp, ms), 96)
    lines = ["ffconcat version 1.0"]
    for path, length in entries:
        lines.extend([f"file '{path.name}'", "option framerate 30", f"duration {length/FPS:.9f}"])
    lines.extend([f"file '{path.name}'", "option framerate 30"])
    (WORK / "edit.ffconcat").write_text("\n".join(lines)+"\n", encoding="ascii")
    return sum(n for _, n in entries)


def encode(total):
    duration = total / FPS
    # Only the editorial progress line moves continuously. No synthesis of intermediate readings.
    fx = (f"[0:v]fps={FPS},scale=in_range=full:out_range=limited:out_color_matrix=bt709,"
          f"format=yuv420p[base];color=c=0x65ebc8:s=1920x6:r={FPS}[line];"
          f"[base][line]overlay=x='-w+w*t/{duration}':y=1074:shortest=1,"
          f"fade=t=in:st=0:d=0.23,fade=t=out:st={duration-.36}:d=0.35[v]")
    result = WORK / "demo.mp4"
    args = [get_ffmpeg_exe(), "-v", "error", "-y", "-threads", "1", "-f", "concat", "-safe", "0",
            "-i", "edit.ffconcat", "-filter_complex_threads", "1", "-filter_complex", fx,
            "-map", "[v]", "-an", "-frames:v", str(total), "-c:v", "libx264", "-threads", "2",
            "-preset", "veryfast", "-crf", "15", "-pix_fmt", "yuv420p", "-colorspace", "bt709",
            "-color_trc", "bt709", "-color_primaries", "bt709", "-movflags", "+faststart", str(result)]
    run = subprocess.run(args, cwd=WORK, stderr=subprocess.PIPE, creationflags=(
        getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)))
    if run.returncode:
        raise RuntimeError(run.stderr.decode("utf8", "replace")[-2000:])
    OUT.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(result, OUT)
    print(f"{OUT}   {total} frames   {duration:.1f}s")


def verify():
    """Decode the whole output, including the final fade, and save nine actual video frames."""
    samples = (46, 147, 246, 342, 438, 534, 630, 726, 822)
    choose = "+".join(f"eq(n\\,{n})" for n in samples)
    args = [get_ffmpeg_exe(), "-hide_banner", "-nostats", "-xerror", "-y", "-threads", "1",
            "-filter_threads", "1", "-i", str(OUT), "-map", "0:v", "-f", "null", "-",
            "-map", "0:v", "-vf", "select="+choose, "-fps_mode", "vfr", "-threads", "1",
            "-q:v", "2", "sample-%02d.jpg"]
    process = subprocess.run(args, cwd=WORK, capture_output=True, creationflags=(
        getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)))
    info = process.stderr.decode("utf8", "replace")
    check(process.returncode == 0, info[-1200:])
    inputs = info.split("Stream mapping:")[0]
    check("Duration: 00:00:29.00" in inputs and "Audio:" not in inputs and
          "Video: h264" in inputs and "1920x1080" in inputs and "30 fps" in inputs, inputs)
    check(re.search(r"frame=\s*870\b", info) is not None, info[-750:])
    sheet = Image.new("RGB", (3*640, 3*360))
    for i, n in enumerate(samples):
        with Image.open(WORK / f"sample-{i+1:02d}.jpg") as still:
            sheet.paste(still.resize((640, 360), Image.Resampling.LANCZOS), (i%3*640, i//3*360))
            if i >= 4:
                road = still.getpixel((1694, 355))
                expected = bytes.fromhex(LEVELS[(100, 75, 50, 0, 25)[i-4]][1][1:])
                check(max(abs(a-b) for a, b in zip(road, expected)) < 52, f"frame {n}: {road}")
    sheet.save(WORK / "verified.jpg", quality=95, subsampling=0)
    print("Decoded 870 frames, H.264, 1920x1080, 30fps, 29.00s, no audio.")
    print(f"Verified 5 road colours. {OUT.stat().st_size:,} bytes. Proof: {WORK / 'verified.jpg'}")


if __name__ == "__main__":
    if "--verify" in sys.argv:
        verify()
    else:
        count = compose()
        if "--preview" not in sys.argv:
            encode(count)
            verify()
