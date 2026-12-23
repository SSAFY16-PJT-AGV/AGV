"""Read only the broker's fresh observations. No cached good values after a drop."""
import os
import time

from server.field_projection import field_view
from server.transit_identity import transit_robot


def status(state):
    service = state.mqtt_service
    runtime = state.live_runtime
    online = service.snapshot()['ready'] and runtime is not None and runtime.mqtt.ready
    station = getattr(state, 'field_station', None)
    if station is not None:
        tracking = field_view(station)['tracking']
        rid = station.base.split('/')[1]
    else:
        tracking = (service.vision_snapshot() or {}).get('tracking') or {}
        slot = os.getenv('AGV_RISK_SLOT', '01')
        rid = os.getenv('AGV_JETSON_' + slot, transit_robot(slot))
    positions = [p for p in tracking.get('robots', []) if p.get('robot_id') == rid]
    camera = '신호 대기'
    if (station is not None or online) and positions:
        camera = '위치 수신 · ' + (positions[0].get('current_node') or '이동 중')
    elif online and any(r.get('robot_id') == rid for r in tracking.get('patch_readers', [])):
        camera = '영상 수신 · 패치 대기'
    if station is not None:
        camera = rid + ' · ' + camera
    sensor = '거리 신호 대기'
    sample = service.risk_observation(rid)
    if online and sample and 0 <= time.monotonic() - sample['received_at'] < 1:
        distance = sample['distance']
        sensor = 'UNKNOWN · 측정 불가' if distance is None else f'{distance:.1f} cm'
    return dict(pi='MQTT 연결됨' if online else 'MQTT 연결 대기', camera=camera,
                sensor=sensor, unreal='트윈 연결됨' if getattr(state, 'twin_peers', ()) else '트윈 대기')
