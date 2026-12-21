# AGV Logistics Simulation & Operation Logging Server

Unreal Engine 5.7 기반 AGV 디지털 트윈의 실시간 위치·회전, 상품 집기·적재, 선반 재고 동기화, 고객 매대 재보충 및 작업 로그 기능을 검증하기 위한 Python FastAPI 테스트 서버입니다.

2026-12-21 업데이트: 혼합 상품 입고 선반, 상품별 보관 선반, 고객 매대의 최신 구조에 대응하는 재고 단독 테스트와 물류 통합 테스트를 추가했습니다. 최신 Unreal 코드에서 선반 ID와 슬롯 번호를 사용한 상품 집기 및 적재, 재고 생성·제거·교체, 고객 매대 재보충 시나리오를 확인했습니다.

- 브랜치: `feature/server-logistics-and-logging`
- 기존 팀 중앙 서버와 독립된 테스트 코드 공유용 브랜치입니다.
- 실제 AGV 제어 및 MQTT 연동을 구현한 중앙 서버가 아니며, 팀 서버 통합을 위한 참고 코드입니다.

## 1. 주요 기능

- AGV 2대의 위치, 방향, 이동 상태 및 배터리 정보 전송
- JSON 기반 노드·간선 로드 및 간선 거리 기반 최단 경로 계산 (최신 통합 테스트)
- 경유점 기반 곡선 이동 및 각 충전소 복귀 후 맵 방향으로 회전
- 노드 도착 기반 상품 집기·적재 이벤트 생성
- 입고 선반 → 상품별 보관 선반 → 고객 매대의 역할 분담 물류 작업
- 선반 6개, 총 24개 슬롯의 초기 재고 및 슬롯별 변경 상태 전송
- 동일 재고 메시지 반복 수신, 상품 제거·생성·교체 검증
- 선반 ID, 슬롯 번호, 상품 종류가 포함된 정확한 집기·적재 이벤트
- 고객 상품 제거 및 재보충 시나리오
- AGV별 이동·행동·출발·도착·집기·적재 로그 REST API 조회
- 기존 SQLite 기반 로그 모듈 및 이전 시뮬레이션 코드 유지

## 2. 시스템 구조

```text
Python FastAPI 테스트 서버
  ├─ warehouse_map.json → 노드·간선 / 가상 AGV 경로 계산
  ├─ 재고 상태 → 슬롯별 상품 및 AGV 운반 상품 관리
  ├─ WebSocket /ws/digital-twin
  │    ├─ robot.state      → Unreal AGV 위치·상태
  │    ├─ robot.action     → 정확한 슬롯 기반 상품 집기·적재
  │    └─ shelf.inventory  → 초기 재고 / 슬롯 재고 변화
  └─ 작업 이벤트 → GET /logs → Unreal 작업 로그 UI
       ├─ 최신 통합 테스트: 메모리 임시 저장
       └─ 이전 테스트: OperationLogger → SQLite
```

실제 장비 연동 시에는 Raspberry Pi 5 카메라의 상품 마커 및 슬롯 인식 결과와 AGV의 MQTT 상태·작업 결과를 팀 중앙 서버에 통합하는 구조를 목표로 합니다. 이 저장소에는 실제 카메라 인식, MQTT 로봇 제어, 실시간 충돌 회피가 구현된 것이 아닙니다.

## 3. 파일 구성

| 파일 | 역할 |
|---|---|
| `test_ws_server_inventory.py` | 최신 재고 동기화 단독 테스트 (상품 생성·제거·교체) |
| `test_ws_server_inventory_logistics.py` | 최신 재고·물류 통합 테스트 (AGV 2대 순차 작업 및 재보충, 메모리 로그 API) |
| `test_ws_server_dual.py` | 이전 D06 정렬 공간 기반 AGV 2대 병행 작업 테스트 |
| `test_ws_server_sorted.py` | 이전 AGV_01의 D01 → D06 정렬 공간 적재 단독 테스트 |
| `test_ws_server_with_logs.py` | 이전 두 AGV 분리 운반 및 로그 테스트 |
| `operation_log.py` | 기존 실행 ID 및 작업 이벤트 기록 |
| `operation_log_store.py` | 기존 SQLite 초기화, 저장, 중복 방지 및 조회 |
| `operation_log_api.py` | 기존 SQLite 기반 작업 로그 REST API 라우터 |
| `warehouse_map.json` | 창고 노드 및 간선 데이터 |
| `.gitignore` | 실행 중 생성되는 DB, 캐시 및 진행 상태 제외 |

최신 스크립트 두 개는 기존 SQLite 모듈에 의존하지 않는 독립 실행용 테스트입니다. 최신 물류 통합 서버는 `warehouse_map.json`이 필요하며 Unreal의 `Content/Data/warehouse_map.json`과 같은 좌표 및 간선 데이터를 사용해야 합니다.

## 4. 실행 방법

Python 3.10 이상을 사용합니다. 서버 파일과 `warehouse_map.json`을 같은 디렉터리에 둡니다.

```powershell
cd C:\DigitalTwin_v1\Server
python -m pip install fastapi "uvicorn[standard]"
```

### 4-1. 재고 동기화 단독 테스트

```powershell
python test_ws_server_inventory.py
```

AGV를 움직이지 않고 초기 재고 및 실시간 상품 생성·삭제·교체를 검증합니다. 기본 테스트 간격은 10초이며 `--step-seconds`로 변경할 수 있습니다.

### 4-2. 재고·물류 통합 테스트 (권장)

```powershell
python test_ws_server_inventory_logistics.py
```

초기 재고 동기화, AGV_01 입고 분류, AGV_02 고객 매대 재보충, 각 충전소 복귀, 작업 로그 조회를 순차적으로 검증합니다. 기본 속도 0.20m/s에서 약 3~4분이 예상됩니다.

선택적으로 실행 인자를 변경할 수 있습니다.

```powershell
python test_ws_server_inventory_logistics.py --speed 0.15
python test_ws_server_inventory_logistics.py --map warehouse_map.json
```

각 명령은 독립 실행 예시이며 동시에 실행하지 않습니다.

| 접속 대상 | 주소 |
|---|---|
| 서버 상태 | `http://127.0.0.1:8000/` |
| WebSocket | `ws://127.0.0.1:8000/ws/digital-twin` |
| 작업 로그 (통합 테스트) | `http://127.0.0.1:8000/logs` |
| API 문서 | `http://127.0.0.1:8000/docs` |

기본 서버는 로컬 PC의 127.0.0.1:8000에 바인딩합니다. 다른 PC에서 접속하는 실제 통합 환경은 팀 서버의 네트워크 및 접근 제어 설정이 필요합니다. 이 스크립트들은 모의 데이터만 전송하며 실제 장비 연동 시에는 팀 중앙 서버를 사용합니다.

### 4-3. Unreal 초기 설정

1. `NewMap` 레벨을 열고 AGV_01, AGV_02의 이동 모드를 External로 설정합니다.
2. 아래 표에 맞게 선반 ID와 선반 유형을 설정합니다.
3. 공통 선반 Blueprint의 `Product Classes`에 Milk, Tissue, Egg, Juice 상품 클래스를 등록합니다.
4. 고객 매대의 `Slot Product Types`는 테스트 기준 Milk, Tissue, Egg, Juice 순서로 등록합니다.
5. 모든 선반의 `Initial Occupied Slots`를 비웁니다. 서버가 초기 상품을 생성합니다.
6. WebSocket URL 및 AGVLogManager의 Server URL을 위 주소로 설정하고 로그 Refresh Interval을 1.0으로 설정합니다.
7. 테스트 서버 실행 후 Unreal에서 Play를 시작합니다.

테스트 도중 연결이 해제되면 동일한 운반 상태를 복구하지 않고 새로운 시나리오로 시작하므로 Unreal의 PIE를 종료하고 다시 실행합니다.

### 4-4. 이전 시뮬레이션

이전 물류 구조와 메시지 형식을 비교하거나 이전 코드 버전을 재현하는 경우에만 사용합니다.

```powershell
python test_ws_server_dual.py
# 또는
python test_ws_server_sorted.py
# 또는
python test_ws_server_with_logs.py
```

이전 스크립트의 D06 정렬 선반 ID와 근접 상품 집기 메시지는 최신 선반 구조·정확한 슬롯 기반 집기 규격과 호환되지 않습니다. 모든 서버가 기본 8000 포트를 사용하므로 기존 서버를 Ctrl+C로 종료한 뒤 다른 시나리오를 실행합니다.

## 5. 최신 물류 시나리오

### 5-1. 선반 구성 및 ID

| 목적지 | 용도 | Shelf ID | 선반 유형 | 용량 |
|---|---|---|---|---:|
| D01 | 혼합 상품 입고 | `SHELF_INPUT` | Mixed | 4 |
| D02 | 우유 보관 | `SHELF_MILK` | SingleType (Milk) | 4 |
| D03 | 휴지 보관 | `SHELF_TISSUE` | SingleType (Tissue) | 4 |
| D04 | 계란 보관 | `SHELF_EGG` | SingleType (Egg) | 4 |
| D05 | 주스 보관 | `SHELF_JUICE` | SingleType (Juice) | 4 |
| D06 | 고객 매대 | `SHELF_CUSTOMER` | FixedSlots | 4 |
| D07 | AGV_01 충전소 | — | — | — |
| D08 | AGV_02 충전소 | — | — | — |

각 선반은 슬롯 4개(0~3)를 사용합니다. D01에서 서로 다른 상품 종류를 허용하고, D02~D05는 지정 상품만 허용합니다. D06은 슬롯마다 상품을 지정합니다. 실제 마커 ID와 슬롯 인덱스의 대응 관계는 팀 서버·Unreal·카메라에서 일치시켜야 합니다.

### 5-2. 재고 동기화 단독 시나리오

| 경과 시간 (초기 스냅샷 기준) | 테스트 |
|---:|---|
| 0초 | 전체 24개 슬롯 전송, 초기 상품 15개 생성 |
| 10초 | 동일한 스냅샷 재전송, 중복 상품 방지 |
| 20초 | D06 고객 매대 0번 우유 제거 |
| 30초 | 고객 매대 0번 우유 재생성 |
| 40초 | D01의 빈 2번 슬롯에 휴지 입고 |
| 50초 | D01 0번 주스를 계란으로 교체 |

초기 입고 선반은 Juice, Milk, 빈 슬롯, Egg이며 고객 매대는 Milk, Tissue, Egg, Juice입니다. 보관 선반에는 각각 2개가 있습니다. 실제 고객·카메라의 동작을 입력받는 대신 가상의 `shelf.inventory` 메시지를 전송합니다.

### 5-3. 재고·물류 통합 시나리오

```text
D07 (AGV_01 충전소)
  → D01 혼합 입고 선반에서 지정 상품 집기
  → D02~D05 상품별 보관 선반에 적재
  → 4종 상품 분류 후 D07 복귀

고객 매대에서 특정 상품 제거 (가상 카메라 재고 이벤트)
  → D08 (AGV_02 충전소)에서 출발
  → D02~D05 보관 선반에서 필요한 상품 집기
  → D06 고객 매대의 해당 상품 슬롯 재보충
  → 4종 상품 재보충 후 D08 복귀
```

| 상품 | D01 출발 슬롯 | 보관 선반 | 보관 적재·집기 슬롯 | D06 재보충 슬롯 |
|---|---:|---|---:|---:|
| Milk | 1 | D02 | 2 | 0 |
| Tissue | 3 | D03 | 2 | 1 |
| Egg | 2 | D04 | 2 | 2 |
| Juice | 0 | D05 | 2 | 3 |

AGV_01과 AGV_02는 Milk → Tissue → Egg → Juice 순으로 각각 4개를 운반합니다. 기존 보관 선반의 0번 및 1번 슬롯에 같은 상품이 있어도 AGV_02는 정확한 2번 슬롯의 상품만 선택하도록 구성했습니다.

| 구역 | 초기 재고 (0~3번 슬롯) | AGV_01 작업 후 | 최종 재고 |
|---|---|---:|---:|
| D01 | Juice, Milk, Egg, Tissue | 0/4 | 0/4 |
| D02 | Milk, Milk, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D03 | Tissue, Tissue, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D04 | Egg, Egg, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D05 | Juice, Juice, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D06 | Milk, Tissue, Egg, Juice | 4/4 | 4/4 |
| **합계** | **16개** | **16개** | **12개** |

고객이 상품 4개를 가져가는 상황을 모의하므로 전체 재고는 최종적으로 12개가 됩니다.

### 5-4. 슬롯 및 작업 상태 관리

- `Scenario.stock`: 선반별 상품 종류 또는 빈 슬롯(None) 관리
- `Scenario.held`: AGV별 운반 중인 상품 관리
- `Scenario.poses`: AGV별 현재 노드, 위치, 방향, 상태 관리
- `shortest_path()`: 맵의 간선 및 경유점 길이를 기준으로 최단 경로 계산
- `Scenario.grab()` 및 `Scenario.place()`: 작업 노드·슬롯·상품 상태 검사 후 작업 성공 이벤트 전송
- `Scenario.snapshot()` 및 `Scenario.slot()`: 전체 초기 상태 및 개별 슬롯 상태 전송

최신 통합 테스트의 작업은 충돌 방지와 재고 검증을 분리하기 위해 순차적으로 실행합니다. AGV_01 작업이 완료된 후 AGV_02 작업을 시작하며, 두 AGV의 위치·상태는 작업 중에도 계속 전송합니다. 실제 팀 서버의 동시 작업 배정과 실시간 충돌 회피를 대신하는 기능이 아닙니다.

## 6. WebSocket 메시지

좌표는 맵의 절대 미터 단위, yaw는 도 단위입니다. Unreal은 맵 스케일에 맞춰 좌표를 변환합니다. 실제 AGV가 출발 노드를 기준으로 상대 위치를 전송하는 경우 팀 서버에서 맵 전체 기준 좌표와 방향으로 변환해야 합니다.

### 6-1. 상태 전송: robot.state

```json
{
  "type": "robot.state",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_01",
    "mode": "external",
    "status": "moving",
    "current_node": "N01",
    "battery": 90,
    "x": 0.466,
    "y": 0.148,
    "yaw": 0.0
  }
}
```

### 6-2. 집기 성공: robot.action

```json
{
  "type": "robot.action",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_01",
    "action": "grab",
    "result": "success",
    "product_type": "Milk",
    "shelf_id": "SHELF_INPUT",
    "slot_index": 1
  }
}
```

최신 집기 이벤트는 출발 선반 ID와 슬롯 번호를 반드시 지정합니다. 근처에서 가장 가까운 동일 상품을 찾는 기존 방식과 다릅니다.

### 6-3. 적재 성공: robot.action

```json
{
  "type": "robot.action",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_01",
    "action": "place",
    "result": "success",
    "product_type": "Milk",
    "shelf_id": "SHELF_MILK",
    "slot_index": 2
  }
}
```

적재 이벤트는 대상 선반의 슬롯을 지정합니다. 상품 종류를 포함하여 일관성을 유지하며 Unreal은 AGV가 들고 있는 실제 상품을 기준으로 적재 가능 여부를 판단합니다.

### 6-4. 선반 재고: shelf.inventory

상품이 존재하는 슬롯:

```json
{
  "type": "shelf.inventory",
  "data": {
    "shelf_id": "SHELF_INPUT",
    "slot_index": 0,
    "occupied": true,
    "product_type": "Juice"
  }
}
```

상품이 없는 슬롯:

```json
{
  "type": "shelf.inventory",
  "data": {
    "shelf_id": "SHELF_CUSTOMER",
    "slot_index": 0,
    "occupied": false
  }
}
```

| 필드 | 의미 |
|---|---|
| `shelf_id` | 선반 고유 ID |
| `slot_index` | 슬롯 번호 (0~3) |
| `occupied` | 상품 존재 여부 (Boolean) |
| `product_type` | Milk / Tissue / Egg / Juice (상품 존재 시 필수) |

초기 연결 시 24개 슬롯의 재고 상태를 각각 전송합니다. 이후에는 확인된 변경 슬롯만 전송합니다. 카메라 인식 실패 또는 미확인 상태를 상품 없음으로 처리하지 않도록 실제 연동 시 별도의 상태 정책이 필요합니다.

### 6-5. 이벤트 순서 및 동기화

- 집기 성공은 `robot.action(grab)`으로 먼저 반영하고 출발 슬롯을 비웁니다.
- 적재 성공은 `robot.action(place)`로 먼저 반영하고 대상 슬롯을 점유합니다.
- 그 이전에 카메라 재고로 상품을 삭제·생성하면 Unreal에서 집기 대상이 없어지거나 적재할 슬롯이 이미 점유될 수 있습니다.
- 최신 통합 테스트는 기본적으로 작업 이벤트 직후 별도의 재고 메시지를 보내지 않아 집기·적재 결과를 재고 메시지로 덮어쓰지 않습니다. `--mirror-actions`를 지정하면 작업 성공 이벤트 이후 해당 슬롯의 재고도 전송합니다.
- 고객 상품 제거 등 독립적인 재고 변화는 `shelf.inventory`로 전달합니다.

`result: success`는 가상의 작업 성공 이벤트이며, 실제 AGV 또는 Unreal의 처리 성공 응답을 수집한 결과가 아닙니다. 실제 연동 단계에서 작업 ID, 이벤트 중복 제거, 재고 버전·시간, 확인 응답 및 재접속 시 운반 상품까지 포함한 상태 복구 정책을 정의해야 합니다.

## 7. 작업 로그

| 이벤트 코드 | 의미 |
|---|---|
| MOVE | 이동 |
| ACTION | 행동 |
| DEPARTURE | 출발 |
| ARRIVAL | 도착 |
| PICK_SUCCESS | 집기 성공 |
| PLACE_SUCCESS | 적재 성공 |
| PLACE_FAILED | 빈 슬롯 없음 등 적재 실패 |

Unreal UI는 PICK_FAILED도 표시할 수 있습니다. 기존 SQLite 테스트 서버는 빈 슬롯이 없을 때 PLACE_FAILED를 기록하며, 최신 통합 스크립트는 정상 작업 시나리오에서 MOVE, ACTION, DEPARTURE, ARRIVAL, PICK_SUCCESS, PLACE_SUCCESS를 생성합니다. 실제 집기·적재 성공 및 실패 응답을 수집하지는 않습니다.

| 테스트 서버 | 로그 저장 |
|---|---|
| 최신 재고 단독 테스트 | REST 작업 로그 미제공 |
| 최신 재고·물류 통합 테스트 | 프로세스의 `LOGS` 리스트에 임시 저장, 프로세스 종료 시 삭제 |
| 기존 물류 테스트 | `data/operation_logs.db`에 SQLite 영구 저장, 기존 모듈 재사용 |

로그는 실행별 `run_id` 및 이벤트 ID를 사용하며 UTC 시간을 기록하고 Unreal UI에서 KST로 표시합니다. 최신 통합 테스트의 성공 로그는 모의 작업 이벤트 전송을 기록한 것이며 실제 작업 성공에 대한 응답은 아닙니다.

### REST API

| 요청 | 설명 |
|---|---|
| `GET /logs` | 로그 조회 |
| `GET /logs?agv_id=AGV_01` | AGV별 조회 |
| `GET /logs?event_type=PICK_SUCCESS` | 집기 성공 조회 |
| `GET /logs?event_type=PLACE_SUCCESS` | 적재 성공 조회 |
| `GET /logs?run_id=<run_id>` | 특정 실행 조회 (기존 SQLite API만 지원) |
| `GET /logs?after_id=100&limit=200` | 증분 조회 |

`after_id` 기본값은 0, `limit` 기본값은 200이며 최대 1000입니다. 응답은 ID 오름차순이며 `has_more`가 true이면 `next_after_id`를 다음 요청에 사용합니다. 필터를 바꾸면 커서를 초기화하거나 필터별로 관리합니다.

빈 로그 응답 예시:

```json
{"logs":[],"next_after_id":0,"has_more":false}
```

로그 필드: `id`, `event_id`, `timestamp`, `run_id`, `agv_id`, `event_type`, `current_node`, `target_node`, `product_type`, `shelf_id`, `source`, `message`, `elapsed`.

## 8. 주요 설정

### 최신 재고 단독 테스트

| 설정 | 기본값 / 역할 |
|---|---|
| START_DELAY | 연결 후 초기 전송까지 1초 |
| STEP_SECONDS | 재고 변경 테스트 간격 10초 (`--step-seconds`) |
| INITIAL_INVENTORY | 선반별 초기 재고 목록 (15개) |
| --port | 기본 8000 |

### 최신 재고·물류 통합 테스트

| 설정 | 기본값 / 역할 |
|---|---|
| MAP_PATH / --map | 같은 폴더의 warehouse_map.json |
| SPEED / --speed | 가상 주행 0.20m/s |
| INTERVAL | 위치 전송 간격 최대 약 0.1초 (이동 구간 분할 기준) |
| WORK_WAIT | 작업·도착 후 대기 0.8초 |
| START_WAIT | 연결 후 초기 전송 대기 1초 |
| TURN_TIME | 모의 제자리 회전 0.6초 |
| MIRROR_ACTIONS / --mirror-actions | 기본 False, 작업 이벤트 뒤 슬롯 상태 추가 전송 옵션 |
| INITIAL | 선반별 초기 재고 목록 (16개) |
| NODES_BY_SHELF | 선반 ID → 목적지 노드 매핑 |
| CHARGING | AGV_01 → D07, AGV_02 → D08 |
| --port | 기본 8000 |

최신 통합 테스트는 단일 Unreal WebSocket 연결을 기준으로 실행하며 연결할 때마다 새로운 시나리오를 생성합니다. 운반 중 상품과 이전 시나리오의 재고 상태를 복구하지 않으므로 재실행 시 Unreal도 다시 시작합니다. 테스트 완료 후에는 두 AGV의 정지 상태를 계속 전송합니다.

이전 SQLite 기반 테스트의 `UPDATE_INTERVAL` 0.1초, `MOVE_SPEED` 0.1m/s, `CORNER_RADIUS` 0.018m, `FINAL_TURN_DURATION` 2초, `RESET_PROGRESS_ON_START`, `AGV_ROUTES`, `AGV_TASKS`, `INITIAL_OCCUPIED_SLOTS`는 이전 스크립트 설정으로 유지합니다. 이동 진행 상태 파일과 작업 로그 DB는 별개입니다.

## 9. 테스트 결과

### 2026-12-21 최신 재고·물류 테스트

| 검증 항목 | 결과 |
|---|---|
| 전체 24개 슬롯의 초기 재고 동기화 | Unreal 에디터 정상 동작 확인 |
| 동일 재고 데이터 반복 수신 | 중복 상품 생성 방지 확인 |
| 고객 매대 상품 제거 및 재생성 | 정상 동작 확인 |
| 입고 상품 추가 및 교체 | 정상 동작 확인 |
| AGV_01 입고 분류 | 상품 4종 순차 집기·적재 확인 |
| AGV_02 고객 매대 재보충 | 상품 4종 순차 집기·적재 확인 |
| Python WebSocket 및 로그 API | 메시지 전송, 경로 계산, 이벤트 순서, 최종 재고 검증 성공 |
| 실제 AGV 및 카메라 연동 | 예정 |
| 최신 구조 기반 동시 작업 | 추가 검증 예정 |

| AGV | 집기 성공 이벤트 수 | 적재 성공 이벤트 수 |
|---|---:|---:|
| AGV_01 | 4 | 4 |
| AGV_02 | 4 | 4 |
| **합계** | **8** | **8** |

시나리오 완료 시 D01은 비어 있고, D02~D05에는 각각 2개, D06에는 종류별 1개씩 최종 12개가 남도록 서버 테스트를 검증했습니다. 두 AGV는 충전구역으로 복귀합니다. 작업 성공 횟수는 모의 서버 이벤트 기준이며 실제 물리적 장비에서 성공을 확인한 기록은 아닙니다.

2026-12-15에는 이전 D01 → D06 정렬 공간 → D02~D05 최종 선반의 병행 작업 테스트에서 집기·적재 성공 이벤트 각 8건을 확인했습니다. 이전 구조의 테스트 결과를 최신 선반 구조의 동시 작업 검증 결과로 간주하지 않습니다.

## 10. 팀 중앙 서버 통합 가이드

기존 중앙 서버를 테스트 서버로 교체하지 않고, 필요한 메시지 형식과 상태 처리 방식을 참고하여 통합합니다.

1. 팀 서버, 카메라 및 Unreal의 선반 ID·슬롯 인덱스·상품 전면 마커 ID 매핑을 일치시킵니다.
2. Raspberry Pi 5 카메라로 감지한 입고 선반 및 고객 매대의 초기 재고를 수집하고, 확인된 모든 슬롯을 `shelf.inventory`로 전송합니다.
3. 이후 상품 입고·고객 상품 제거 등 확인된 재고 변화를 서버 상태에 반영하고 변경 슬롯 정보를 전송합니다. 카메라 미인식이 실제 상품 없음과 같지 않도록 처리합니다.
4. 실제 AGV의 이동·집기·적재 성공 및 실패 MQTT 데이터를 수신하고, 해당 작업 결과를 `robot.state`, `robot.action`으로 전달합니다. 노드 기준 상대 좌표는 서버에서 맵 절대 좌표로 변환합니다.
5. 정확한 집기 출발 슬롯과 적재 대상 슬롯을 관리합니다. 선반 점유 상태, 운반 중인 상품, 재고 버전, 작업 ID, 슬롯 예약, 이벤트 순서 및 중복 제거를 서버에서 일관되게 관리합니다.
6. 기존 FastAPI 앱에 `OperationLogStore`를 초기화하고 `app.include_router(create_log_router(store))`로 기존 SQLite 로그 라우터를 등록하는 방식을 참고합니다. 실행 및 이벤트 ID 정책은 실제 작업 ID 체계에 맞춰 조정합니다.
7. 실제 집기·적재 성공·실패 이벤트를 로그에 기록하고 Unreal 처리 결과 확인 및 재접속 동기화 방식을 정의합니다.
8. 기존 위험도 메시지(`robot.risk`), 작업 로그 REST API와 최신 재고 메시지를 함께 통합 검증합니다.
9. 실제 AGV 2대의 작업 배정, 공유 통로 사용 및 충돌 방지 기능을 검증합니다.

최신 테스트 서버는 가상의 재고·작업 결과 및 순차적인 물류 작업을 검증하며 실제 장비의 안전 제어, MQTT, 센서 기반 위험도 데이터 전송 및 카메라 인식을 수행하지 않습니다. 이 브랜치는 기존 팀 브랜치와 독립된 커밋 이력을 가지므로 필요한 기능과 규격을 팀 중앙 서버에 선별 통합합니다.

## 11. Git 관리

`data/`, `__pycache__/`, `*.pyc`, `agv_test_progress.json`, `.venv/`, `venv/`는 실행 중 생성되는 파일 또는 로컬 환경이므로 Git에 포함하지 않습니다.
