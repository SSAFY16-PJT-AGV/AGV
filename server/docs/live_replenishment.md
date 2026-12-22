# 실물 카메라·관제·자동 보충 통합

기존 `feature/control-dashboard`에서 실제 비전 재고, 실물 주문 전송, 작업
결과 및 트윈 표시를 하나의 `server.main:app` 수명주기에 연결한다.

| 입력 | 기존/추가 서버 기능 | 출력 |
|---|---|---|
| Pi ArUco, `vision/shelf/N02` | 실물 SQLite 재고와 24칸 상태 | 재고 부족 및 슬롯 예약 |
| 실제 로봇 state/conn | 기존 방향 기반 경로 계산, 전체 경로 예약 및 AllocationStore의 주문 장부 | `agv/physical-*/order` |
| 실제 rear_clear/task/shelf | 실물 작업·구간 완료 검증 | 다음 주문, 재고 및 Unreal 갱신 |

## 선입선출 보관대와 고객 매대

관제 화면 `/control/`에서 보관대 각 줄에 실제 넣은 수량을 한 번 등록한다.
한 줄에는 같은 상품만 두고 뒤에서 채우고 앞에서 하나씩 꺼낸다. 카메라가
확인하는 것은 맨 앞의 한 자리다. 뒤쪽 수량이나 개별 상품의 입고 시각은
마커로 알 수 없다. 줄 안에서 먼저 넣은 상품이 먼저 나오는 것은 선반 구조로
보장한다. 여러 줄 사이에서 입고 시각이 가장 오래된 상품을 찾는 기능은 없다.

| 위치 | 관제 웹에서 지정 | 자동 운반 조건 |
|---|---|---|
| N01 입고대 | 카메라 또는 로봇 관측 | 분류할 상품이 앞에 있음 |
| N02 우유 5~8, N03 휴지 9~12, N04 계란 13~16, N05 주스 17~20 | 각 줄 총수량 0~99개와 유지할 줄 수 0~4 | 목표 줄 수가 부족할 때 장부와 관측이 모두 빈 줄로 입고 |
| N06 고객 매대 | 우유 21, 휴지 22, 계란 23, 주스 24 중 자동으로 채울 칸 선택 | 선택한 칸이 비고 보관대에 해당 상품이 보이며 장부 잔량도 1개 이상이면 1개 출고 |

### 우유 5개가 앞뒤로 놓인 경우

| 순서 | 실제로 확인하는 것 | 서버가 기록하는 상태 |
|---|---|---|
| 1. 등록 | N02 첫 줄(ID 5)에 우유를 5개 넣고 고객 매대 우유 칸을 선택한다. | 기준 5개, 잔량 5개 |
| 2. 관측 | 관제탑 1이 N06 첫 칸(ID 21)의 빈 배경을 확인하고 관제탑 2가 ID 5의 우유 마커를 읽는다. | 앞에 보이는 우유 1개, 장부는 5개 유지 |
| 3. 배정 | 서버가 출발·도착 칸과 이동 경로를 예약한다. | 운반 지시만으로는 차감하지 않음 |
| 4. 집기 | 로봇의 집기 성공, 우유 보유, 출발 칸 비움, 정지 및 경로 이탈 보고를 대조한다. | 보관 잔량 4개, 운반 중 1개 |
| 5. 적재 | ID 21에 우유가 있고 로봇이 빈손인지 확인한다. | 보관 잔량 4개, 고객 칸 1개, 예약 해제 |
| 6. 다음 상품 | 다음 우유를 앞으로 보내고 다시 관측한다. | 앞에 보이는 우유 1개, 보관 잔량 4개 유지 |

**발표 요약**  카메라는 앞에 무엇이 있는지 확인합니다. 서버는 처음 넣은
수량에 검증된 입고를 더하고 검증된 출고를 뺍니다. 같은 마커가 매 프레임
보여도 재고는 한 번만 바뀝니다. 손으로 꺼내거나 뒤에서 채우면 현장 수량을
다시 확인해 변경한 줄의 잔량을 입력합니다.

**자동으로 밀려오는 선반**  다음 우유가 바로 나오면 같은 마커가 계속 보이므로
집기 실패와 구별하기 어렵다. 현재 로봇은 집기 직후 빈칸을 확인해야 한다.
시연에서는 다음 상품을 걸림턱으로 잠시 막고, 완료 및 예약 해제 뒤 앞으로
보낸다. 자동 공급을 계속하려면 통과 센서나 그립 센서 등 독립적인 확인 수단과
로봇·서버 판정 연동이 필요하다. 확인 전에 상품이 밀려 나와 판정이 충돌하면
`unknown`으로 예약을 유지한다. 재지시 전에 현장 물품, 그리퍼와 작업 기록을
대조한다. 이미 집기가 확정된 후 적재만 실패하면 보관 잔량은 차감된 상태다.

### 재고 저장과 중복 방지

기존 MQTT 필드는 그대로 사용한다. 로컬 HTTP `PUT /live/plan`에 같은 출처의
`Origin`과 JSON을 보낸다. 최초 `revision`은 0이고 다음 저장부터
`GET /live/status`의 `inventory.plan.revision`을 사용한다. `initial`의 배열은
왼쪽부터 슬롯 번호순으로 네 줄의 앞뒤 전체 수량이다. `targets`는 유지할
보관대 줄 수, `customer`는 고객 매대 칸별 보충 여부다.

```json
{
  "revision": 0,
  "initial": {"milk":[5,0,0,0],"tissue":[0,0,0,0],"egg":[0,0,0,0],"juice":[0,0,0,0]},
  "targets": {"milk":0,"tissue":0,"egg":0,"juice":0},
  "customer": {"milk":true,"tissue":false,"egg":false,"juice":false}
}
```

SQLite `live_inventory_plan`에 등록 수량과 현재 잔량(`on_hand`)을 분리한다.
입력 잔량이 바뀐 줄만 새 기준으로 삼는다. 보충 목표만 바꾸면 처음 등록한 수량이
유지된다. 작업 중이거나 다른 화면의 저장 또는
로봇 작업으로 버전이 바뀌면 저장을 거절한다. 등록 전에는 기존 동작을 유지한다.

선반 관측은 `live_inventory_frames`, 칸별 상태는 `live_inventory_slots`,
작업은 `live_inventory_jobs`, 검증 결과는 `live_inventory_results`에서 조회한다.
동일 로봇의 같은 이벤트 ID가 재전송돼도 한 번만 반영한다. 등록 후에는 한 건씩
처리하며 고객 매대를 먼저 채운다. 상품 순서는 우유, 휴지, 계란, 주스다.
조건이 맞는 같은 상품 줄이 여러 개면 슬롯 번호가 작은 줄부터 사용한다.
잔량이 0인 줄에서 꺼내거나 장부와 앞줄 관측이 다른 보관대에 입고하지 않는다.

### 연습 카메라와 실제 선반 기록

로봇이 없는 관측 전용 설정에서 `AGV_N02_CAMERA=1`이면 기존 연습 카메라의
`vision/markers/N02` 중 `mode=products`인 관측을 받을 수 있다. 토픽에 N02가
들어 있어도 보관대와 연결되지 않은 연습용이다. 30~33번 상품 마커의 검출 수를
촬영 시각 기준 초당 최대 한 번 `live_practice_samples`에 분리 저장한다.
마지막 저장은 `inventory.practice`에 표시한다. 0개는 그때 보인 마커가 없다는
뜻이다. 실제 선반 정보는 보정된 `vision/shelf/Nxx`의 네 칸 판정만 사용한다.

## 관제탑 2대 연결

1. [관측 전용 설정](../examples/live_two_towers.json)을 사용한다. Windows에서는
   아래 실행 구성의 `.env.pi` 중 `AGV_LIVE_CONFIG=server/examples/live_two_towers.json`으로
   지정하고 `start-live-control.cmd`를 실행한다. 이 설정은 로봇 등록과 배차가 없다.
2. [카메라 보정 안내](../../vision/README.md)에 따라 빈 배경과 각 칸의 영역을
   저장한다. 관제탑 1은 `tower-display`, 관제탑 2는 `tower-storage`로 맞춘다.
   카메라 두 대가 같은 브로커를 바라보는지 확인한다. 각 Pi의 프로젝트 루트에서
   아래 명령 중 담당 카메라의 명령 하나만 실행한다. 여러 선반은 같은 영상에서
   한 번에 판정하므로 각 마커와 빈 배경이 모두 보여야 한다.

```sh
# 관제탑 1에서 실행
python3 -m vision.n02_camera --start --inventory-config n06.json
# 관제탑 2에서 실행
python3 -m vision.n02_camera --start --inventory-config n02.json --inventory-config n03.json --inventory-config n04.json --inventory-config n05.json
```

3. 웹에서 `N06`과 `N02~N05`의 전면 상태를 대조한다. 초록색 MQTT 구독 표시만으로
   선반 연결을 판단하지 않는다. `미확인`과 `빈칸`은 다른 상태다. 장부는
   `data/live-two-towers-inventory.sqlite3`에 저장된다.
4. 실물 배차 단계에는 [로봇 구성 예시](../examples/live_replenishment.json)의
   실제 사용할 로봇만 등록하고 출발 위치·방향, 동작 능력과 안전 구역을 확인한다.
   두 관제탑의 카메라 연결과 장부 경로를 유지한다. N01까지 사용할 때는 N01 관측
   카메라를 구성하거나 로봇의 자동 관측을 준비한다. 로봇이 없는 관측 전용 설정은
   배차만 켜서 사용할 수 없다.

## Unreal 작업 로그

팀 [물류·로그 서버의 통합 규격](https://github.com/SSAFY16-PJT-AGV/AGV/blob/a80de5acd51a51a1469b849e553d90db9468c649/README.md)을
기존 관제에 적용한다. 로봇과 서버 사이의 MQTT 메시지는 바꾸지 않는다.
관제에 접속한 Unreal은 같은 호스트와 포트에서 `/ws/digital-twin`을 구독하고
`GET /logs?after_id=0&limit=200`으로 작업 기록을 읽는다. `logs`, `next_after_id`,
`has_more`와 `agv_id`, `event_type`, `run_id` 필터는 팀 로그 API를 따른다.
격리 실행기는 `AGV_LIVE_DEMO=1`을 표시용으로만 설정한다. 이 경우 웹 상태와
로그의 `source`가 `simulation`이며 실장비용 기본값은 `live`다. 이 표시는
배차 허용 여부를 바꾸지 않는다. 출발·도착 시각은 경로 완료를 대조한 시각이다.
집기·적재 성공은 작업과 슬롯 검증을 통과한 경우에만 기록한다. 연결 대기 중이거나
연습 카메라만 연결한 경우에는 작업 로그가 비어 있어도 정상이다.

## 팀원 노트북에서 Unreal 확인

관제와 카메라·로봇은 MQTT로 연결하고, Unreal은 관제 서버의 WebSocket을 구독한다.
웹에서 수량을 입력해도 실제 관측이 오기 전까지 트윈에는 물품을 생성하지 않는다.
트윈은 전면 칸만 표시하며 뒤쪽 잔량은 관제 웹에서 확인한다.

- 서버는 `feature/live-inventory-control`, Unreal은 [feature/live-inventory-twin](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/live-inventory-twin)을 사용한다. [첫 설치와 통합 실행](twin_start.md)을 먼저 확인한다. 아래는 이미 실행 중인 서버에 에디터만 연결하는 절차다.
- 노트북에서 관제도 실행한다면 같은 물리 로봇에 배차하는 서버는 한 대만 둔다.
  다른 PC에서 실행 중인 관제에 붙을 때는 [별도 PC의 SSH 포워딩 안내](pi_free_field.md)를
  따른다. Pi 접속과 관제 PC로의 SSH 접속은 별개다.
- Unreal의 Origin이 있는 연결에는 서버와 실행 환경에 같은
  `AGV_TWIN_UNREAL_TOKEN`을 지정한다. 관측 API 인증을 쓰면 두 환경의
  `AGV_OBSERVATION_API_TOKEN`도 일치시킨다. 토큰과 SSH 정보는 커밋하지 않는다.
- UE 5.7에서 LFS 파일이 포함된 `agvSimulation.uproject`의 C++ Editor를 빌드한다.
  아래 명령은 서버 저장소와 이웃한 폴더에 트윈이 있을 때의 예다. 서버 루트의
  `.env.twin`에는 필요한 로컬 토큰만 넣는다.

```powershell
.\start-live-unreal.cmd --mode connect --project '..\AGV-Twin\agvSimulation.uproject' --settings .env.twin --web-port 8788
```

`Content/AGV/NewMap`에서 Play를 누른다. 관제의 트윈 연결 수가 증가하는지,
실제 선반 한 칸의 변화가 관제 웹과 3D 화면에서 일치하는지 확인한다.
로봇이 없는 설정에서는 `shelf.inventory`를 확인한다. 운반 시에는
`robot.state`와 검증된 `robot.action`도 대조한다. [단일 칸 확인 도구](phase1_camera.md)로
서버 송신을 따로 확인할 수 있다.

## 실행 구성

Pi가 없는 현장에서는 [직접 MQTT 브로커·PC USB 카메라 연결](pi_free_field.md) 절차를 사용한다.

서버 의존성은 기존 `server/requirements.txt`를 사용한다. 실제 장비에 연결하기
전에는 [예시 설정](../examples/live_replenishment.json)의 `dispatch_enabled`
를 `false`로 유지한다. 예시의 시작 노드와 진입 간선은 실제 로봇의 배치·방향을
현장에서 대조해야 한다. 등록 대상 로봇 수와 카메라 ID·선반 ID도 실제 장비에
맞춰 변경한다. 자동 명령은 `dispatch_enabled: true`이고 등록 장비의 세션·
온라인·신선한 정지 상태가 일치하는 경우에 준비된다.

기존 Windows Pi SSH 연결을 쓰는 경우 `.env.pi`에 아래 항목을 설정한다.
이미 있는 SSH 계정/포트와 Pi 카메라 보정 파일을 사용한다.

```dotenv
PI_SSH_TARGET=pi@pi.example.invalid
PI_MQTT_PORT=1883
PI_INVENTORY_CONFIG=/home/pi/agv-calibration/n02.json
AGV_LIVE_CONFIG=server/examples/live_replenishment.json
```

1. `start-live-control.cmd`를 실행한다. 기존 SSH MQTT 터널과 같은 실제
   중앙 관제 앱이 8788을 사용한다. 브로커 주소·인증은 현장과 맞춘다.
2. [vision/README.md](../../vision/README.md)의 카메라 보정 절차를 수행한 뒤
   `start-pi-camera.cmd`를 실행한다. 마커 관측과 슬롯별 재고가 함께 들어온다.
3. 웹 `http://127.0.0.1:8788/control/` 또는 `GET /live/status`에서 재고와
   실물 작업 및 예약 상태를 확인한다. 실물 MQTT 런타임이 준비된 뒤 로봇을
   접속시켜 실시간 `conn`과 `state`를 수신한다.
4. 최신 Unreal 클라이언트는 `ws://127.0.0.1:8788/ws/digital-twin` 또는
   `/ws/live-digital-twin`을 사용한다. 별도 주소에 접속할 경우 실제 서버 포트에
   맞춘다. 기존 Unreal은 `robot.state`, `robot.action`, `shelf.inventory`를
   처리한다. 관제 트윈의 패치 관측 모드가 액션 소켓을 비활성화하는 환경에서는
   최신 물류 메시지용 소켓도 활성화해야 한다.

Pi와 Jetson, 서버의 시간을 동기화한다. 현재 Unreal 슬롯 메시지는 `occupied`
불리언을 지원하므로 미확인 슬롯은 기존 재고를 임의로 제거하지 않고 표시
갱신을 보류한다. 현황의 미확인 표시는 관제 웹에서 볼 수 있다. 연결 중단 후
운반 중 상품의 완전한 3D 재구성 및 Unreal 작업 수신 확인은 추가 연동이 필요하다.

SSH 터널 외의 실제 브로커를 사용하는 경우 기존 서버 루트 `.env`나 안전한
환경변수로 `MQTT_HOST`, `MQTT_PORT`, 필요시 `MQTT_USERNAME`,
`MQTT_PASSWORD`, `MQTT_TLS_CA`를 설정하고 다음과 같이 실행한다.

```powershell
$env:AGV_LIVE_CONFIG = 'server/examples/live_replenishment.json'
.\.venv\Scripts\python.exe -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

실제 브로커의 장비별 계정에는 각 로봇의 state/conn/event/task/shelf 발행 및
본인 order 구독, 카메라의 허용된 선반 발행, 서버의 수신·주문 발행 권한만
부여한다. Pi 로컬 터널은 다른 Jetson에 공유되지 않으므로 실제 장비마다 같은
브로커로 도달하는 경로가 필요하다. 기존 실물 상태 API와 WebSocket을 로컬
관제 PC에서 사용한다. 브로커에 직접 연결할 때는 인증·TLS가 필요하다.

## 자동 물류 과정

- N01의 확정 입고 재고를 제품별 N02~N05의 확정 빈 슬롯으로 운반한다.
- 제품별 보관 선반에서 N06의 지정 고객 슬롯을 채운다. 고객 매대 빈 슬롯을 우선한다.
- 고정 카메라가 없는 원천·목적 선반의 정보가 필요하면 기존 `observe` 작업을
  사용한다. 관측 후 로봇이 출발 슬롯 앞에 있는 경우 기존 이동 주문 계약에
  맞추어 예약한 충전 스퍼로 이동한 뒤 집기 경로를 준비한다. 보정된 실제 좌표와
  안전한 스퍼에 도달 가능한 상태가 필요하다.
- 물품 집기 성공과 동일 세션의 정지 상태, 전체 경로의 `rear_clear`를 확인한 뒤
  목적지 주행을 발행한다. 실제 적재 검증 결과로 재고와 작업 장부를 확정한다.
  경로와 슬롯 선점이 있는 동안 카메라 재고 변경은 해당 Unreal 액션 결과보다
  먼저 전송하지 않는다.
- 로봇 구동은 팀 `agv.explore --mode serve --tasks`와 실제 팔의 `grip(cmd)`
  드라이버를 사용하며, 상태의 `task_capabilities.pick_place`가 확인되어야
  집기·적재를 배정한다. `agv/task/grip.py`는 실제 팔 담당 구현과 현장 보정값이
  필요하다. 구동기를 확인하기 전에는 `dispatch_enabled=false`로 관측한다.

실물 v3 맵의 지정 대기 노드까지 전체 단순 경로를 선점한다. 충돌하면 대기하며,
통신 단절이나 결과 불명에서는 선점과 재고 예약을 보존한다. 자동 우회, 반복
경로, 불명 작업의 자동 재시작 복구는 이 실물 세션에서 아직 지원하지 않는다.
실물의 물리적 정지·후단 이탈과 두 대의 동시 이동은 현장 검증이 필요하다.

## 소프트웨어 검증

실제 서버와 MQTT, 가상 카메라·JETANK를 실행하는 [장비 없는 통합 검증](live_pipeline_demo.md)으로 자동 배차, 집기, 적재 및 Unreal WebSocket을 확인할 수 있다.

```powershell
.\.venv\Scripts\python.exe -m unittest vision.test_shelf_inventory server.tests.test_live_inventory server.tests.test_live_mqtt server.tests.test_live_runtime server.tests.test_live_runtime_mqtt -v
```

FastAPI 시험 클라이언트의 `httpx`와 기존 가상 브로커 의존성 `amqtt==0.11.3`을
시험 환경에 추가한다. `test_live_runtime_mqtt`는 이 브로커를
이용해 실제 MQTT 연결에서 카메라 관측, 집기 주문과 실제 로봇 규격의 결과,
적재 주문 및 트윈 동기화까지 확인한다. 카메라와 로봇 동작은 시험용 메시지
생성기로 대체한다. 장비별 인증과 실제 물리 운행은 현장에서 추가 검증한다.
