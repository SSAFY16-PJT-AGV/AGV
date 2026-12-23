# 1호기 교시 자세 집기·놓기

서버가 기존 주문의 `action_at_end`로 선반·칸·물품과 집기 또는 놓기를
지정하면 로봇이 그 칸의 교시 자세를 사용한다. 선반 마커나 영상 인식, 감독자
입력, 별도의 들림 확인 단계 없이 서보 피드백으로 동작을 이어간다.

예를 들어 N02 1번 칸의 계란 집기는
`{"type":"load","shelf":"N02","slot":1,"item":"egg"}`다. 놓기는 `type`을
`unload`로 한다. 물품명은 `milk`, `tissue`, `egg`, `juice`이고, 전체
슬롯 번호를 사용하는 기존 프로토콜도 지원한다. 경로와 주차는 주행 코드가
담당하며, 팔 명령은 통신이 유지되고 지정한 선반에서 정차 중일 때만 허용한다.

집기는 운반 자세에서 집게를 연 뒤 5 → 1 → 2 → 3번을 이동해 집게를 닫고,
3 → 2 → 1 → 5번 순서로 복귀한다. 놓기는 같은 경로로 접근해 집게를 열고
복귀한다. 4번 집게는 팔 경로와 별도로 제어한다. 1·2·3·5번 속도는 150,
4번 속도는 30이다.

[집게 설정](config/robots/physical-1/carry_gripper.json)은 사용자가 알려준
열기 목표 487틱, 닫기 목표 389틱, 닫힌 접촉 범위 402~403틱을 사용한다.
이동 중 집게 피드백이 접촉 범위에서 벗어나면 후속 동작을 중단한다.

## 결과의 의미

로봇은 기존 `agv/{id}/task` 토픽에 `task_result`를 보낸다. `done`은
명령된 팔 동작과 집게 피드백이 완료됐다는 뜻이며, 영상이나 센서로 물건이 실제로
들렸는지는 확인하지 않는다. 이 구분을 위해 제안 필드
`verification: {"method":"servo_feedback","payload_confirmed":false}`를
넣으며, 관측하지 않은 `shelf_state`는 `null`이다. 타임아웃이나 팔 상태 불명은
`failed`를 보고하고 차량을 작업 위치에 유지한다. QoS 1 발행 큐 등록은 서버가
결과를 처리했다는 증거는 아니다.

현재 [서버 재고 장부](../server/live_inventory.py)는 선반 관측이 없는 `done`을
자동 확정하지 않고 `unknown`으로 남긴다. 서버 담당자와 서보 피드백 기반 결과의
수용 범위를 정해야 재고 업데이트와 다음 운반 지시까지 연결된다. 없는 선반 관측을
만들어 보내지는 않는다.

## 실행 조건

- 새 N02 1~4번 자세를 사용한다. 실제 물건을 든 왕복과 놓기 성공은 아직 검증되지
  않았다. 다른 선반에 교시 기록이 없으면 거절한다.
- 실행 기본값은 비활성화다. 물품별·칸별 집기와 놓기 경로를 현장에서 확인한 후
  각 `op`, `item`, `shelf`, `slot`과 검증한 `carry`·`grasp` 1·2·3·5번
  틱을 `verified_routes`에 기록해야 한다. 자세 파일이 바뀌면 기록이 일치하지
  않아 거절한다.
- 로봇에는 이 코드와 JSON을 별도로 배포해야 한다. 서보 포트는 주행 프로세스 한
  곳만 소유해야 하며, 노트북이나 다른 프로세스가 점유 중이면 시작을 거절한다.
- 1번 회전 전 카메라의 실측 위치를 확인한다. 이전 시험에서 754틱은 간섭이
  없다고 확인했으며, 실제 설비에 맞게 `camera_min`을 지정한다.

실제 검증 후 로봇에서 시작할 수 있는 함수는 다음과 같다. `argv`는 주행
담당자가 제공한 지도·시작점·MQTT 설정을 사용한다. 아래의 빈 검증 목록과
`enabled=False`는 실제 서보를 움직이지 않는다.

```python
import json
from agv.task.onboard_server_entry import run_autonomous_carry_server

base = '/workspace/AGV-shelf-teaching-physical-1/agv/config/robots/physical-1/'
with open(base + 'carry_gripper.json', encoding='utf-8') as f:
    profiles = json.load(f)['items']
calibration = {'robot': 'physical-1', 'loaded_paths_verified': False,
               'camera_min': 754, 'verified_routes': []}
argv = ['--map', 'maps/mat_ssafy_v3.json', '--start', 'N02']

# 실제로 각 물품·칸의 경로를 검증하고 calibration을 채운 뒤 활성화한다.
run_autonomous_carry_server(argv, base + 'carry.json', base + 'arc_shelf.json',
                            profiles, calibration, enabled=False)
```

검증 기록 한 항목의 형식은 아래와 같다. 기록을 입력하는 것만으로 실물 검증이
이루어지는 것은 아니다.

```json
{"op":"pick", "item":"egg", "shelf":"N02", "slot":1,
 "carry":{"1":514,"2":570,"3":496,"5":514},
 "grasp":{"1":320,"2":395,"3":447,"5":758}}
```
