"""Re-run the offline order tests and export a standalone Korean HTML report."""
from html import escape
from pathlib import Path
from string import Template
import unittest
from unittest.mock import patch

import cv2


OUTPUT = Path(__file__).resolve().parents[1] / 'DRIVE-02-OFFLINE.html'
SUCCESS = 'test_one_order_go_visual_stop_and_unreal_frame'
GUARDS = (
    ('test_hold_received_before_order_commit_never_starts', '주문 수락 전 STOP', '주문을 수락하지 않고 구동 명령을 차단했습니다.'),
    ('test_operator_stop_prevents_any_more_forward_commands', '주행 중 STOP', '정지 요청 뒤 추가 전진 명령이 없었습니다.'),
    ('test_slow_final_frame_must_not_publish_rear_clear', '마지막 화면 151ms 지연', '시간이 지난 화면으로 정차 완료를 전송하지 않았습니다.'),
    ('test_no_west_view_no_order_or_output', '출발 방향 확인 불가', '서쪽을 향한 시야가 확인되지 않아 주문을 만들지 않았습니다.'),
    ('test_missing_optical_evidence_prevents_completion', '파란 기준선 소실', 'N03 중심을 확인할 수 없어 멈추고 완료 처리를 차단했습니다.'),
    ('test_missing_patch_message_keeps_server_unconfirmed', '빨간 표식 메시지 유실', '관제가 정차 판정을 보류하고 다음 주문을 거절했습니다.'),
)


def verify():
    # These tests substitute both JPEG references, the clock, the MQTT
    # transport and all motors. Also forbid accidental external I/O.
    deny = AssertionError('external I/O is disabled in the offline report')
    # Windows platform.system() may try to launch a shell to query its build.
    with patch('platform._syscmd_ver', return_value=('', '', ''), create=True), \
            patch('socket.socket.connect', side_effect=deny), patch('socket.socket.bind', side_effect=deny), \
            patch('socket.getaddrinfo', side_effect=deny), patch('subprocess.Popen', side_effect=deny), \
            patch.object(cv2, 'VideoCapture', side_effect=deny):
        from field02.test_offline_drive_e2e import OfflineDriveTests, demo_result
        from field02.test_all_destinations import AllDestinations
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(OfflineDriveTests)
        suite.addTests(unittest.defaultTestLoader.loadTestsFromTestCase(AllDestinations))
        names = {case.id().rsplit('.', 1)[-1] for case in suite}
        required = {SUCCESS,'test_112_mapped_station_trips'} | {name for name, _, _ in GUARDS}
        if not required.issubset(names):
            raise RuntimeError('보고서에 필요한 검사가 누락되었습니다.')
        result = unittest.TextTestRunner(verbosity=2).run(suite)
        if (not result.wasSuccessful() or result.testsRun != len(names)
                or result.skipped or result.expectedFailures):
            raise RuntimeError('검증이 완료되지 않아 통과 보고서를 갱신하지 않았습니다.')
        return demo_result(), result.testsRun


def render(data, count):
    frames = data['frames']
    packet = frames['stopped']
    order = data['order']
    split, observed = data['observations']
    event, = data['events']
    if (data['simulation'] is not True or data['phase'] != 'PARKED'
            or order['action_at_end'] != {'type': 'none'}
            or order['nodes'] != ['N06', 'J06', 'J07', 'N03']
            or (split['cmd'], observed['color']) != ('left', 'red')
            or (event['type'], event['stopped_at']) != ('rear_clear', 'N03')
            or packet['route_check']['verdict'] != 'verified'
            or not data['result']['reference_stop'] or not data['result']['red_exit']):
        raise ValueError('모의 주문과 검증 결과가 일치하지 않습니다.')

    points = ''.join(
        '<li><strong>{}</strong><i></i><span>{}</span></li>'.format(escape(node), caption)
        for node, caption in zip(order['nodes'], ('출발', '왼쪽 분기', '합류', '정차')))
    rows = []
    for key, title in (('start', '출발 전'), ('moving', '이동 중'), ('stopped', '정차 후')):
        row = frames[key]['robots'][1]
        position = row['position']
        rows.append('<tr><th scope="row">{}</th><td>{}</td><td>{}</td>'
                    '<td>{:.4f}</td><td>{:.4f}</td></tr>'.format(
                        title, escape(row['node']), escape(row['status']), position['x'], position['y']))
    checks = ''.join(
        '<li><span class="tick" aria-label="통과">✓</span><div><b>{}</b><p>{}</p></div></li>'.format(
            escape(title), escape(note)) for _, title, note in GUARDS)
    return PAGE.substitute(
        count=count, guards=len(GUARDS), checks=checks, points=points, rows=''.join(rows),
        map_id=escape(order['map_id']), phase=escape(data['phase']),
        frame_type=escape(packet['type']), robot=escape(packet['robots'][1]['id']),
        event=escape(event['type']), stop=escape(event['stopped_at']),
        location=escape(packet['last_confirmed']['entry']),
        target=escape(order['released_until']), verdict=escape(packet['route_check']['verdict']))


PAGE = Template("""<!doctype html>
<html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<title>AGV 02 · 오프라인 주행 검증</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#f1f4f8;color:#152c40;font:15px/1.52 "Malgun Gothic","Apple SD Gothic Neo",sans-serif;word-break:keep-all}
main{max-width:1080px;margin:auto;padding:22px 24px}header,.head,.brand,.metric,.check li,.foot{display:flex;align-items:center;gap:12px}
header,.head,.foot{justify-content:space-between}header{padding-bottom:16px}.brand{font-size:15px;font-weight:800}
.logo{background:#173852;color:white;border-radius:9px;padding:5px 10px;font-weight:800;letter-spacing:1px}
.flag{padding:5px 11px;background:#ffedbd;color:#74460a;border:1px solid #efd899;font-size:13px;border-radius:7px;font-weight:700}
.hero{color:#fff;background:#112e45;border-radius:18px;padding:23px 28px 19px}
h1,h2,p,ul,ol{margin:0}h1{font-size:clamp(21px,2.7vw,31px);letter-spacing:-.05em;line-height:1.35}
h2{font-size:17px;letter-spacing:-.025em}.hero p{color:#d4e0eb;margin-top:6px;font-size:14px}
.metric{color:#86ead1;font-size:14px;white-space:nowrap;font-weight:700}.metric b{font:700 29px/1 Consolas,monospace}
.route{display:flex;flex-direction:row-reverse;padding:0;list-style:none;margin:22px 0 16px}
.route li{width:25%;position:relative;text-align:center}.route strong{font:700 18px/1.2 Consolas,monospace}
.route i{display:block;margin:10px auto;width:16px;height:16px;border:4px solid #92e2d4;background:#123852;border-radius:50%;position:relative;z-index:1}
.route li:first-child i{background:#eab308;border-color:#ffe985}.route li:last-child i{background:#ef4444;border-color:#ffc3c3}
.route li:not(:first-child):before,.route li:not(:first-child):after{content:"";position:absolute;top:calc(100% - 29px - 9px);background:#70b6b8}
.route li:not(:first-child):before{height:2px;left:50%;width:100%}
.route li:not(:first-child):after{left:100%;width:9px;height:9px;transform:translate(-50%,-4px) rotate(45deg);border-left:3px solid #b7f7eb;border-bottom:3px solid #b7f7eb;background:none}
.route span{display:block;color:#c7dbe8;font-size:13px;line-height:20px}
.flow{border-top:1px solid #38566e;padding-top:12px;color:#cee0ed;font:13px/1.7 Consolas,"Malgun Gothic",sans-serif}
.flow strong{color:#89e6d1;margin-right:10px}
.grid{display:grid;grid-template-columns:1fr 1.6fr;gap:14px;margin:14px 0}
section{background:white;border:1px solid #dae3eb;border-radius:15px;padding:18px 21px}
.hint,code{font-size:13px;color:#4a6275}code,td{font-family:Consolas,monospace;font-variant-numeric:tabular-nums}
.tag{background:#e1f7ef;color:#0b6653;border-radius:6px;padding:3px 8px;font-size:13px;font-weight:700}
dl{display:grid;grid-template-columns:auto 1fr;gap:6px;margin:12px 0 0}dt{font-size:14px;color:#4a6275}
dd{text-align:right;margin:0;font-size:14px;font-weight:700}table{width:100%;text-align:left;border-collapse:collapse;margin:9px 0 6px;font-size:14px}
th,td{padding:5px;border-bottom:1px solid #e5edf2}thead th{color:#52677a;font-size:12px;font-weight:600}
tr :nth-child(n+4){text-align:right}tbody tr:last-child{color:#086854;background:#f1fbf7}
.check{display:grid;grid-template-columns:repeat(2,1fr);gap:0 26px;padding:0;list-style:none;margin-top:8px}
.check li{padding:10px 0;align-items:flex-start;border-top:1px solid #e5edf2;gap:10px}
.tick{background:#e0f7ef;color:#076952;display:block;width:20px;height:20px;text-align:center;flex:none;border-radius:50%;font:bold 14px/20px Arial,sans-serif}
.check p{margin-top:2px;color:#4a6275;font-size:13px}.check b{font-size:14px}
.foot{margin:13px 2px 0;flex-wrap:wrap;gap:6px;font-size:13px;color:#4a6275}.foot code{font-weight:bold}
@media(max-width:760px){main{padding:14px}.hero,section{padding:16px}.grid,.check{grid-template-columns:1fr}.hero .head{align-items:flex-start;flex-direction:column}.metric b{font-size:22px}.route span,table,.brand{font-size:12px}.hint,code,.flow{font-size:12px}.flag{font-size:11px;padding:4px 7px}.head{flex-wrap:wrap}td,th{padding:4px 2px}}
@media print{@page{size:A4;margin:10mm}body{print-color-adjust:exact;-webkit-print-color-adjust:exact;background:#fff}main{padding:0}section,.hero{break-inside:avoid}.grid{grid-template-columns:1fr 1.6fr}.check{grid-template-columns:1fr 1fr}}
</style></head><body><main>
<header><div class="brand"><span class="logo">AGV 02</span> 주행 검증 보고서</div>
<span class="flag">오프라인 시뮬레이션</span></header>
<div class="hero"><div class="head"><h1>N01~N08 모의 경로 112개 통과</h1>
<div class="metric"><b>$count/$count</b> 검사 통과</div></div>
<p>출발점 8개 × 진입 방향 2개 × 다른 목적지 7개를 검사했습니다. 모의 센서로 유턴 없는 경로 72개와 출발 유턴 40개의 주문 수신 및 정차 보고를 확인했습니다.</p>
<p>아래는 합성 영상과 모의 모터로 검사한 한 구간입니다. 실물 차량과 Unreal은 연결하지 않았습니다.</p>
<ol class="route" aria-label="서쪽으로 가는 주문 경로">$points</ol>
<div class="flow"><strong>모의 명령 전달</strong>FieldStation → FakeLink → LinkController → WestRunner → 모의 모터</div></div>
<div class="grid"><section><div class="head"><h2>관제 수신 결과</h2><span class="tag">$phase</span></div>
<dl><dt>주문</dt><dd>이동 $target</dd><dt>경로 검증</dt><dd>$verdict · $location 진입</dd>
<dt>정차 확인</dt><dd>$event · $stop</dd><dt>로봇 팔</dt><dd>작업 명령 없음</dd></dl>
</section><section><div class="head"><h2>Unreal용 모의 상태</h2><code>$robot · $frame_type</code></div>
<table aria-label="모의 지도 상태 좌표"><thead><tr><th>단계</th><th>지점</th><th>상태</th><th>X (m)</th><th>Y (m)</th></tr></thead>
<tbody>$rows</tbody></table><p class="hint">관제가 생성한 지도 좌표입니다. 실제 위치는 측정하지 않았습니다.</p></section></div>
<section><div class="head"><h2>중단과 완료 보류 검사</h2><span class="tag">$guards개 통과</span></div>
<ul class="check">$checks</ul></section>
<footer class="foot"><span>지도 <code>$map_id</code> · 웹 명령부터 Unreal용 좌표 생성까지 확인 · 예외 상황 $guards건</span>
<span>재검증 <code>AGV.cmd → 02T</code></span></footer>
</main></body></html>
""")


def main():
    cv2.setNumThreads(1)
    data, count = verify()
    page = render(data, count)
    if OUTPUT.is_symlink():
        raise RuntimeError('링크 경로에 보고서를 저장할 수 없습니다.')
    OUTPUT.write_text(page, encoding='utf-8')
    print('오프라인 모의 주행 검사 {0}/{0} 통과 · {1}'.format(count, OUTPUT.name))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
