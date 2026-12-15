# AGV Logistics Simulation & Operation Logging Server

Unreal Engine 5.7 기반 AGV 디지털 트윈의 이동, 상품 집기·적재, 정렬 공간 및 작업 로그 기능을 검증하기 위한 Python FastAPI 테스트 서버입니다.

- 브랜치: `feature/server-logistics-and-logging`
- 기존 팀 중앙 서버와 독립된 테스트 코드 공유용 브랜치입니다.
- 실제 AGV 제어 및 MQTT 연동을 구현한 중앙 서버가 아니며, 팀 서버 통합을 위한 참고 코드입니다.

## 1. 주요 기능

- AGV 2대의 위치, 방향, 이동 상태 및 배터리 정보 전송
- JSON 기반 노드·간선 로드 및 지정 경로 주행
- 경유점 기반 곡선 이동과 충전소 복귀 후 180도 회전
- 노드 도착 기반 상품 집기·적재 이벤트 생성
- 미정렬 공간 → 정렬 공간 → 상품별 최종 선반의 역할 분담 물류 작업
- 상품 유형별 선반 ID 및 빈 슬롯 탐색
- SQLite 기반 작업 이력 저장, HTTP REST API 조회 및 필터링

## 2. 시스템 구조

```text
Python FastAPI 테스트 서버
  ├─ WebSocket /ws/digital-twin
  │    ├─ robot.state  → Unreal AGV 위치·상태
  │    └─ robot.action → Unreal 상품 집기·적재
  └─ 작업 이벤트 → OperationLogger → SQLite
                       └─ GET /logs → Unreal 작업 로그 UI
```

## 3. 파일 구성

| 파일 | 역할 |
|---|---|
| `test_ws_server_dual.py` | 최신 AGV 2대 역할 분담 시뮬레이션 |
| `test_ws_server_sorted.py` | AGV_01의 D01 → D06 정렬 공간 적재 단독 테스트 |
| `test_ws_server_with_logs.py` | 기존 두 AGV 분리 운반 및 로그 테스트 |
| `operation_log.py` | 실행 ID 및 작업 이벤트 기록 |
| `operation_log_store.py` | SQLite 초기화, 저장, 중복 방지 및 조회 |
| `operation_log_api.py` | 작업 로그 REST API 라우터 |
| `warehouse_map.json` | 창고 노드 및 간선 데이터 |
| `.gitignore` | 실행 중 생성되는 DB, 캐시 및 진행 상태 제외 |

## 4. 실행 방법

Python 3.10 이상을 사용합니다. 모든 Python 파일과 `warehouse_map.json`을 같은 디렉터리에 둡니다.

```powershell
python -m pip install fastapi "uvicorn[standard]"
python test_ws_server_dual.py
```

| 접속 대상 | 주소 |
|---|---|
| WebSocket | `ws://127.0.0.1:8000/ws/digital-twin` |
| 작업 로그 | `http://127.0.0.1:8000/logs` |
| API 문서 | `http://127.0.0.1:8000/docs` |

기본 서버는 로컬 PC의 127.0.0.1:8000에 바인딩합니다. 다른 PC에서 접속하는 실제 통합 환경은 별도 네트워크 및 접근 제어 설정이 필요합니다.

다른 시나리오를 실행하려면 현재 서버를 Ctrl+C로 종료한 뒤 아래 중 하나를 실행합니다. 동일 포트를 사용하므로 동시에 실행하지 않습니다.

```powershell
python test_ws_server_sorted.py
# 또는
python test_ws_server_with_logs.py
```

## 5. 최신 물류 시나리오

```text
D07 (AGV_01 충전소)
  → D01 미정렬 공간에서 상품 집기
  → D06 정렬 공간에 상품별 적재
  → 반복 후 D07 복귀

D08 (AGV_02 충전소)
  → D06 정렬 공간에서 상품 집기
  → D02~D05 상품별 최종 선반에 적재
  → 반복 후 D08 복귀
```

두 AGV는 Milk → Tissue → Egg → Juice 순서로 각각 1개씩 운반합니다.

| 상품 | D06 정렬 선반 ID | 최종 위치 | 최종 선반 ID |
|---|---|---|---|
| Milk (우유) | `SHELF_SORTED_MILK` | D02 | `SHELF_MILK` |
| Tissue (휴지) | `SHELF_SORTED_TISSUE` | D03 | `SHELF_TISSUE` |
| Egg (계란) | `SHELF_SORTED_EGG` | D04 | `SHELF_EGG` |
| Juice (주스) | `SHELF_SORTED_JUICE` | D05 | `SHELF_JUICE` |

### Unreal 초기 설정

1. `NewMap` 레벨을 열고 두 AGV의 이동 모드를 External로 설정합니다.
2. D01에 상품 4종을 각각 1개 이상 배치합니다.
3. D06에 상품별 정렬 선반 4개를 배치하고 위 Shelf ID를 설정합니다.
4. 각 정렬 선반의 `Initial Occupied Slots`를 0, 1로 설정합니다.
5. D02~D05의 최종 선반은 비워 둡니다.
6. AGVLogManager의 Server URL을 `http://127.0.0.1:8000/logs`, Refresh Interval을 1.0으로 설정합니다.
7. 서버 실행 후 Unreal에서 Play를 시작합니다.

### 슬롯 관리

선반별 슬롯은 4개(인덱스 0~3)이며 서버는 가장 작은 빈 슬롯 인덱스를 선택합니다. 최신 시나리오에서 D06 초기 점유 슬롯은 0, 1이므로 첫 적재는 2번 슬롯, 최종 선반 첫 적재는 0번 슬롯입니다.

초기 점유 상태는 서버의 `INITIAL_OCCUPIED_SLOTS`와 Unreal 설정을 일치시켜야 합니다. 현재 서버는 AGV_02가 D06에서 집은 실제 슬롯을 회신받지 않으므로 해당 슬롯의 서버 점유 상태를 해제하지 않습니다. 반복 재고 관리에는 추가 동기화가 필요합니다.

## 6. WebSocket 메시지

좌표는 미터, yaw는 도 단위입니다. Unreal은 맵 스케일에 맞춰 좌표를 변환합니다.

### 상태 전송 예시

```json
{"type":"robot.state","schema_version":"1.0","data":{"agv_id":"AGV_01","mode":"external","status":"moving","current_node":"N01","battery":90,"x":0.466,"y":0.148,"yaw":0.0}}
```

### 집기 이벤트

```json
{"type":"robot.action","schema_version":"1.0","data":{"agv_id":"AGV_01","action":"grab","result":"success","product_type":"Milk"}}
```

### 적재 이벤트

```json
{"type":"robot.action","schema_version":"1.0","data":{"agv_id":"AGV_01","action":"place","result":"success","shelf_id":"SHELF_SORTED_MILK","slot_index":2}}
```

`result: success`는 테스트 서버가 생성한 이벤트이며 실제 AGV 또는 Unreal의 성공 응답이 아닙니다.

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

Unreal UI는 PICK_FAILED도 표시할 수 있지만 현재 테스트 서버는 실제 집기 실패 응답을 수집하지 않습니다.

로그는 `data/operation_logs.db`에 저장되며 서버 재시작 후에도 유지됩니다. 실행별 `run_id`와 고유 `event_id`를 사용합니다. 시간은 UTC로 저장하고 Unreal UI에서 KST로 표시합니다.

### REST API

| 요청 | 설명 |
|---|---|
| `GET /logs` | 로그 조회 |
| `GET /logs?agv_id=AGV_01` | AGV별 조회 |
| `GET /logs?event_type=PICK_SUCCESS` | 집기 성공 조회 |
| `GET /logs?event_type=PLACE_SUCCESS` | 적재 성공 조회 |
| `GET /logs?run_id=<run_id>` | 특정 실행 조회 |
| `GET /logs?after_id=100&limit=200` | 증분 조회 |

`after_id` 기본값은 0, `limit` 기본값은 200이며 최대 1000입니다. 응답은 ID 오름차순이며 `has_more`가 true이면 `next_after_id`를 다음 요청에 사용합니다. 필터를 바꾸면 커서를 초기화하거나 필터별로 관리합니다.

빈 DB 응답 예시:

```json
{"logs":[],"next_after_id":0,"has_more":false}
```

로그 필드: `id`, `event_id`, `timestamp`, `run_id`, `agv_id`, `event_type`, `current_node`, `target_node`, `product_type`, `shelf_id`, `source`, `message`, `elapsed`.

## 8. 주요 설정

| 설정 | 최신 테스트 기본값 / 역할 |
|---|---|
| UPDATE_INTERVAL | 0.1초 |
| MOVE_SPEED | 0.1m/s |
| CORNER_RADIUS | 0.018m |
| FINAL_TURN_DURATION | 2초 |
| RESET_PROGRESS_ON_START | True, 서버 시작 시 이동 진행 초기화 |
| AGV_ROUTES | AGV별 이동 경로 |
| AGV_TASKS | 노드별 집기·적재 작업 |
| INITIAL_OCCUPIED_SLOTS | 초기 선반 점유 상태 |
| SHELF_SLOT_COUNT | 4 |

이동 진행 상태 파일과 로그 DB는 별개입니다. 진행 상태 초기화가 기존 로그 삭제를 의미하지는 않습니다. 테스트는 Unreal WebSocket 클라이언트 하나를 기준으로 합니다.

## 9. 테스트 결과

2026-12-15 Unreal 에디터 병행 작업 테스트에서 작업 로그 화면의 집기 성공 8건, 적재 성공 8건을 확인했습니다.

| AGV | 집기 성공 이벤트 | 적재 성공 이벤트 |
|---|---:|---:|
| AGV_01 | 4 | 4 |
| AGV_02 | 4 | 4 |
| 합계 | 8 | 8 |

정렬 공간의 예상 최종 재고는 상품별 2개, 최종 선반은 상품별 1개입니다. 초기 재고가 있으므로 AGV_02가 집는 개별 상품이 AGV_01이 방금 적재한 상품과 동일하다고 보장하지 않습니다.

## 10. 팀 중앙 서버 통합 가이드

기존 중앙 서버를 테스트 서버로 교체하지 않고 필요한 모듈 및 이벤트 처리 방식을 가져가는 것을 권장합니다.

1. 기존 FastAPI 앱에 `OperationLogStore`를 초기화하고 `app.include_router(create_log_router(store))`로 로그 라우터를 등록합니다.
2. 기존 MQTT 상태 수신 및 실제 작업 결과 처리 지점에서 작업 이벤트를 기록하도록 연결합니다. `OperationLogger`의 실행 ID 및 이벤트 ID 정책은 실제 작업 ID 체계에 맞춰 조정합니다.
3. 실제 집기·적재 결과를 수신한 뒤 성공·실패 로그를 기록하고 중복 이벤트를 방지합니다.
4. 기존 WebSocket 상태 전송을 유지하고 상품 유형, Shelf ID, 슬롯 번호 및 작업 결과 규격을 Unreal과 일치시킵니다.
5. 초기 재고, 집기 슬롯 해제, 적재 슬롯 확정 및 Unreal 응답을 중앙 서버와 동기화합니다.
6. 기존 위험도 메시지와 로그 API를 함께 통합 검증합니다.

현재 테스트의 대기 시간은 사전 계산된 스케줄이며 실시간 충돌 회피나 실제 안전 제어가 아닙니다. 실제 MQTT 연동, 작업 성공 응답, 다중 AGV 충돌 방지, 위험도 지도와의 통합 검증은 별도 작업입니다. 이 브랜치는 기존 팀 브랜치와 독립된 커밋 이력을 가지므로 필요한 파일을 가져와 통합합니다.

## 11. Git 관리

`data/`, `__pycache__/`, `*.pyc`, `agv_test_progress.json`, `.venv/`, `venv/`는 실행 중 생성되는 파일 또는 로컬 환경이므로 Git에 포함하지 않습니다.
