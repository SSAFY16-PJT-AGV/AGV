# AGV Digital Twin

## 실물 관제 연동 · 2026-12-21

이 브랜치(`feature/control-twin`)는 팀의 `feature/digital-twin` 커밋 `45c8797`에서 분기했습니다. N02 마커 검출 수와 Jetson의 패치·노드 위치를 받는 **조회 전용 모드**를 추가했습니다.

| 항목 | 현재 상태 |
| --- | --- |
| [실물 관제 서버](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/control-dashboard) | Pi 웹캠과 JETANK 1대의 검은 선 신호 수신 확인 |
| WebSocket | 시험 클라이언트에서 30초간 150건 수신. 실제 상품 마커와 색 패치는 재시험 필요 |
| UE 5.7 | C++ 수신·지도 표시 코드와 자동화 테스트 추가. 빌드 및 NewMap 플레이 검증 대기 |

### 다음 점검

1. [실물 관제 실행 가이드](https://github.com/SSAFY16-PJT-AGV/AGV/blob/feature/control-dashboard/server/docs/map_tracking.md)에 따라 이 브랜치를 서버 폴더 옆 `AGV-Twin` 폴더에 준비합니다. Git LFS 에셋을 받고 `agvSimulation.uproject`를 UE 5.7로 빌드합니다.
2. 서버 쪽에서 실물 관제와 카메라 관측을 시작한 뒤 `start-jetson-twin.cmd`를 실행합니다. 관측 모드에서 `/ws/vision/n02`를 사용하며 가상 주문 소켓은 꺼집니다.
3. `AGV.Tracking.JetsonReports` 테스트를 실행하고 NewMap에서 Play를 누릅니다. 파란 패치가 검출되면 웹과 트윈의 `AGV_01`이 모두 N02에 나타나는지 확인합니다. 검은 선만 보이거나 위치가 만료되면 차량을 숨깁니다.

[실물 측정값과 남은 작업](https://github.com/SSAFY16-PJT-AGV/AGV/blob/feature/control-dashboard/server/docs/field_check_2026-12-21.md)

## 기존 시뮬레이션 개요

Unreal Engine 5 기반 **AGV(Automated Guided Vehicle) 디지털 트윈 프로젝트**입니다.

창고 환경과 AGV의 이동 경로를 3D로 시각화하고, 중앙 서버에서 전달하는 위치 및 작업 이벤트를 바탕으로 가상 AGV의 움직임과 상품 집기·적재 작업을 동기화합니다. 또한 AGV의 위치와 거리 기반 위험도 데이터를 결합하여 창고 내 위험도를 실시간 2D 지도로 시각화합니다.

또한 별도의 작업 로그 화면에서 AGV별 이동·행동·출발·도착·집기·적재 이력을 조회하고, 작업 성공 횟수와 서버 연결 상태를 확인할 수 있습니다.

현재는 Python FastAPI 테스트 서버를 이용해 AGV 2대의 역할 분담 물류 작업, 위험도 지도 시각화 및 작업 로그 조회를 검증했습니다. 미정렬 공간에서 정렬 공간을 거쳐 상품별 최종 선반으로 운반하는 시뮬레이션을 구현했습니다. ESP32와 초음파 센서의 거리 측정 및 PC 기반 위험도 계산은 별도로 검증했으며, 실제 Waveshare JETANK AGV와의 통합 연동은 예정 단계입니다.

## 시스템 아키텍처

```text
[HC-SR04 초음파 센서]
              │ 거리 측정
              ▼
           [ESP32]
              │ USB Serial (JETANK 연동 예정)
              ▼
[실제 AGV - Waveshare JETANK]
       거리 필터링 및 위험도 계산
              │
              │ MQTT (연동 예정)
              ▼
       [Python 중앙 서버]
              │
              │ WebSocket
              ▼
       [Unreal Engine 5]
              │
              ├── 창고 맵 및 주행 경로 시각화
              ├── AGV 실시간 위치 및 회전 반영
              ├── AGV별 상태 관리
              ├── 상품 집기 및 적재 시각화
              ├── 선반 슬롯 상태 관리
              ├── 실시간 위험도 지도 및 AGV 위치 표시
              └── 작업 로그 UI (HTTP REST API로 별도 조회)
```

현재 개발 단계에서는 실제 AGV 대신 **Python FastAPI 테스트 서버**가 가상의 AGV 위치, 작업 이벤트 및 위험도 데이터를 생성하여 Unreal Engine으로 전달합니다.

실제 AGV 연동 시에는 MQTT를 통해 수집한 AGV 상태, 작업 결과 및 위험도 데이터를 중앙 서버에서 처리하고 Unreal Engine에 전달하는 구조를 목표로 합니다.

작업 로그는 기존 WebSocket 통신과 분리하여 다음 구조로 관리합니다.

```text
[FastAPI 작업 이벤트 생성 / 수집]
              │
              ▼
[SQLite: data/operation_logs.db]
              │
              ▼
[HTTP REST API: GET /logs]
              │
              ▼
[AGVLogManager → AGVLogWidget → 작업 로그 화면]
```

현재 작업 로그 서버는 별도 테스트 코드이며, 팀 중앙 서버에 통합하기 전 단계입니다.

## 주요 구현 기능

### 1. 창고 맵 로드 및 시각화

- `warehouse_map.json` 기반 창고 맵 구성
- 노드(Node)와 간선(Edge) 데이터 파싱
- JSON의 junction, access, destination 노드 구분
- 실제 맵 좌표 기준 1.982m × 1.016m 영역 및 충전소 2개 구성
- 노드 간 주행 경로 생성 및 시각화
- 경유점을 이용한 곡선 경로 표현
- Static Mesh 기반 3D 창고 환경 구성
- 창고 배경, 벽, 진열대, 상품 모델 및 Material·Texture 개선
- AGV 충전 구역 디자인 및 로고 Decal 적용
- Text3D 플러그인을 활용할 수 있도록 프로젝트 설정 변경
- D06 정렬 공간에 상품별 선반 4개 배치

### 2. AGV 이동 및 상태 동기화

- Manual / Simulation / External 이동 모드 지원
- WebSocket 기반 AGV 위치 데이터 수신
- `robot.state` 메시지를 통한 위치 및 회전 동기화
- `x`, `y`, `yaw` 기반 가상 AGV 이동
- AGV별 ID를 이용한 개별 상태 관리
- 이동 상태 및 배터리 정보 반영
- 위치 데이터 타임아웃 감지
- WebSocket 자동 재연결

### 3. 다중 AGV 시뮬레이션

- AGV_01, AGV_02 동시 이동 지원
- AGV별 독립적인 이동 경로 설정
- 각 AGV의 위치 및 작업 상태 개별 관리
- 하나의 WebSocket 연결을 통한 다중 AGV 상태 전송
- 동일한 창고 맵에서 여러 AGV의 이동 시각화

### 4. 노드 기반 작업 이벤트 처리

AGV가 지정된 작업 노드에 도착하면 집기 또는 적재 이벤트를 발생시키는 테스트 기능을 구현했습니다.

- `AGV_ROUTES`를 통한 이동 경로 정의
- `AGV_TASKS`를 통한 작업 위치 및 동작 정의
- 경로상 노드 도착 여부 판단
- `robot.action` 메시지를 이용한 작업 이벤트 전달
- AGV별 작업 순서 관리
- 중복 작업 이벤트 전송 방지

집기·적재 이벤트는 고정된 작업 시각이 아니라 경로상의 작업 노드 도착을 기준으로 생성됩니다.

현재는 테스트 서버가 작업 성공 이벤트를 생성하며, 실제 AGV의 작업 성공 여부를 수신하는 기능은 향후 연동할 예정입니다.

### 5. 상품 집기 및 선반 적재

- Milk / Tissue / Egg / Juice 상품 유형 구분
- AGV별 상품 집기 동작
- 상품 유형에 맞는 선반 검색
- AGV의 상품 운반 상태 시각화
- 지정된 선반 슬롯에 상품 적재
- 선반 슬롯 점유 여부 확인
- 상품 유형 불일치 및 슬롯 점유 시 적재 제한

현재 테스트 서버는 0번부터 슬롯 점유 상태를 검사하여 가장 작은 빈 슬롯 인덱스를 적재 이벤트에 포함합니다. 초기 점유 상태는 Unreal과 서버에 각각 설정하며 자동 동기화되지는 않습니다.

Unreal의 실제 적재 결과를 중앙 서버에 회신하여 슬롯 점유 상태를 동기화하는 기능은 향후 구현할 예정입니다.

### 6. 통신 및 연결 관리

- FastAPI 기반 WebSocket 테스트 서버
- JSON 메시지 송수신
- `robot.state` 메시지 처리
- `robot.route` 메시지 수신 및 처리
- `robot.action` 메시지 처리
- `robot.risk` 메시지를 통한 위험도 데이터 수신 및 지도 갱신
- 연결 해제 및 재연결 처리
- 테스트 서버의 이동 진행 상태 저장
- 서버 재시작 후 이동 진행 상태 복원 기능

### 7. 실시간 위험도 지도

- `warehouse_map.json`의 노드 및 간선 정보를 이용한 2D 지도 구성
- 5cm 단위 위험도 데이터 그리드 생성 (현재 맵 기준 40 × 21셀)
- AGV 측정 위치에 위험도 데이터를 매핑하고 최신 유효 측정값으로 갱신
- 경로 색상과 공간 히트맵을 결합한 위험도 시각화
- 미측정 영역은 회색으로 구분하고 측정 영역은 5단계 색상으로 표현
- `robot.state` 기반 AGV별 실시간 위치, 방향 및 ID 표시
- 메인 화면의 위험도 지도 버튼으로 팝업 열기, 닫기 및 재열기 지원
- 팝업을 닫아도 위험도 데이터 수신 및 갱신 유지

위험도 지도는 장애물의 정확한 위치를 추정하는 지도가 아니라 AGV가 측정한 위치에서의 전방 거리 기반 위험도를 표시하는 모니터링 지도입니다.

| 구성 요소 | 역할 |
|---|---|
| `RiskMapManager` | 맵 초기화, 그리드 관리 및 위험도 데이터 갱신 |
| `RiskMapWidget` | 주행 경로, 히트맵, AGV 위치·방향·ID 렌더링 |
| `AGVWebSocketClient` | AGV 상태 및 위험도 메시지 수신·전달 |
| `WBP_RiskMap` | 위험도 지도 위젯 |
| `WBP_RiskMapButton` | 위험도 지도 열기 버튼 |
| `WBP_RiskMapPanel` | 지도 팝업, 범례 및 닫기 버튼 |

### 8. 초음파 센서 기반 위험도 산정

HC-SR04의 거리 측정값을 ESP32에서 USB Serial(115200 baud)로 전송하고, Python 모듈에서 거리 필터링 및 위험도를 계산합니다. 현재 ESP32와 PC 간 통신 및 위험도 계산을 검증했으며, JETANK에서의 실행과 중앙 서버 통합은 예정 단계입니다.

최근 3개 유효 거리의 중앙값과 현재 측정값 중 작은 값을 위험도 산정에 사용합니다. 유효 거리 범위는 2cm 이상 199cm 미만이며, 측정 실패 또는 범위 밖 데이터는 UNKNOWN으로 처리합니다.

| 거리 기준 | 위험도 | 상태 | 지도 색상 |
|---|---:|---|---|
| 40cm 초과 | 0 | CLEAR_AHEAD | 초록 |
| 30cm 초과 ~ 40cm 이하 | 25 | LOW | 연두 |
| 20cm 초과 ~ 30cm 이하 | 50 | 주의 | 노랑 |
| 10cm 초과 ~ 20cm 이하 | 75 | HIGH | 주황 |
| 2cm 이상 ~ 10cm 이하 | 100 | DANGER | 빨강 |
| 측정 실패 / 유효 범위 밖 | 미산정 | UNKNOWN | 기존 유효값 유지 / 미측정 영역 회색 |

위 기준은 개발 및 테스트용이며 실제 AGV의 속도, 제동 거리 및 센서 특성을 고려한 안전 기준 검증이 필요합니다. 위험도 지도는 충돌 방지 제어 또는 안전 인증 기능을 대체하지 않습니다.

### 9. AGV 작업 로그 및 이력 관리

- 위험도 지도와 분리된 작업 로그 화면 및 열기·닫기 버튼 구현
- SQLite 기반 작업 이벤트 영구 저장 및 서버 재시작 후 이력 조회
- HTTP REST API를 이용한 로그 조회 및 1초 주기 갱신
- 로그 ID 기반 증분 조회 및 중복 기록 방지
- AGV별, 이벤트 유형별 필터링 및 최신 로그 우선 표시
- 전체 로그 수, 집기 성공 횟수, 적재 성공 횟수 집계
- UTC 타임스탬프를 한국 시간(KST)으로 변환하여 표시
- 서버 연결 정상·끊김 상태 및 이벤트별 행 색상 표시
- 작업 로그 화면을 닫아도 기존 AGV WebSocket 통신과 서버 측 로그 기록 유지

| 이벤트 코드 | 화면 표시 | 색상 |
|---|---|---|
| `MOVE` | 이동 | 파랑 |
| `ACTION` | 행동 | 노랑 |
| `DEPARTURE` | 출발 | 보라 |
| `ARRIVAL` | 도착 | 청록 |
| `PICK_SUCCESS` | 집기 성공 | 초록 |
| `PLACE_SUCCESS` | 적재 성공 | 초록 |
| `PICK_FAILED` | 집기 실패 | 빨강 |
| `PLACE_FAILED` | 적재 실패 | 빨강 |

실패 이벤트는 UI에서 표시할 수 있으며, 현재 테스트 서버는 빈 슬롯이 없는 경우 적재 실패를 기록합니다. 실제 AGV의 집기·적재 성공 및 실패 응답 연동은 향후 작업입니다.

| 구성 요소 | 역할 |
|---|---|
| `AGVLogTypes` | 로그 데이터 구조 정의 |
| `AGVLogManager` | HTTP 요청, 로그 수신 및 관리 |
| `AGVLogWidget` | 필터링, 통계 집계 및 시간 변환 |
| `WBP_OperationLog` | 작업 로그 화면 |
| `WBP_OperationLogRow` | 개별 로그 행 및 이벤트 색상 표시 |
| `WBP_RiskMapButton` | 위험도 지도 및 작업 로그 열기 버튼 |
| `operation_log.py` | 테스트 서버 작업 이벤트 기록 |
| `operation_log_store.py` | SQLite 저장 및 조회 |
| `operation_log_api.py` | 로그 조회 REST API |

### 10. 정렬 공간 및 역할 분담 물류 시뮬레이션

- D01 미정렬 공간에서 상품 4종 집기
- D06 정렬 공간에 상품별 전용 선반 4개 구성
- 기존 선반 적재 로직을 재사용하고 고유 Shelf ID로 대상 선반 구분
- 정렬 선반별 4개 슬롯 중 0번, 1번에 초기 상품 생성
- AGV_01과 AGV_02의 역할 분담 및 병행 작업
- 테스트용 대기 시간으로 공유 작업 구역의 접근 시점 조정
- 작업 종료 후 각 충전소 복귀 및 방향 전환

## AGV 작업 시나리오

```text
D01 미정렬 공간
    │ AGV_01: 상품별 집기 및 운반
    ▼
D06 정렬 공간 (Milk / Tissue / Egg / Juice)
    │ AGV_02: 상품별 집기 및 운반
    ▼
D02 우유 / D03 휴지 / D04 계란 / D05 주스
```

| 상품 | D06 정렬 선반 ID | 최종 적재 위치 | 최종 선반 ID |
|---|---|---|---|
| Milk (우유) | `SHELF_SORTED_MILK` | D02 | `SHELF_MILK` |
| Tissue (휴지) | `SHELF_SORTED_TISSUE` | D03 | `SHELF_TISSUE` |
| Egg (계란) | `SHELF_SORTED_EGG` | D04 | `SHELF_EGG` |
| Juice (주스) | `SHELF_SORTED_JUICE` | D05 | `SHELF_JUICE` |

AGV_01은 D07에서 출발하여 D01에서 각 상품을 1개씩 집고 D06에 적재합니다. AGV_02는 D08에서 출발하여 D06의 상품을 종류별로 1개씩 집어 최종 선반에 적재합니다. 작업 종료 후 각 충전소로 복귀하도록 구성했습니다.

정렬 공간에는 상품별 초기 재고가 2개씩 있으므로 AGV_02가 집는 상품이 AGV_01이 방금 적재한 개별 상품과 반드시 동일한 것은 아닙니다.

### 초기 슬롯 및 예상 최종 재고

| 구역 | 초기 상태 (상품별) | 예상 최종 상태 (상품별) |
|---|---|---|
| D01 | 운반할 상품 1개 이상 | 1개 감소 |
| D06 | 슬롯 0, 1 점유 (2개) | 2개 유지 |
| D02~D05 | 빈 선반 | 1개 적재 |

### 시뮬레이션 테스트 결과

| 항목 | 결과 |
|---|---|
| AGV_01 D01 → D06 | 상품 4종 적재 테스트 성공 |
| AGV_02 D06 → 최종 선반 | 상품 4종 적재 테스트 성공 |
| 작업 로그 집기 성공 | 8건 |
| 작업 로그 적재 성공 | 8건 |

Unreal 에디터에서 두 AGV의 병행 작업을 확인했습니다. 로그 성공 횟수는 테스트 서버가 생성한 이벤트 기준이며 실제 AGV의 물리적 작업 결과나 Unreal의 성공 응답을 수집한 결과는 아닙니다.

이동 경로는 `warehouse_map.json`의 간선을 사용하며 `AGV_ROUTES`, `AGV_TASKS`로 설정합니다. 대기 시간은 테스트용 사전 계산 방식이며 실시간 충돌 회피 및 자동 최단 경로 탐색은 아직 적용되지 않았습니다.

기존 Red / Blue 및 분리 운반 시나리오는 초기 개발용 테스트이며, 위 역할 분담 시나리오가 최신 테스트 구성입니다.

## WebSocket 메시지 구조

### AGV 상태 메시지

서버에서 Unreal로 전송하는 AGV 상태 메시지 예시입니다.

```json
{
  "type": "robot.state",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_02",
    "mode": "external",
    "status": "moving",
    "current_node": "N06",
    "battery": 90,
    "x": 1.493,
    "y": 0.868,
    "yaw": 90.0
  }
}
```

### 상품 집기 이벤트

```json
{
  "type": "robot.action",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_02",
    "action": "grab",
    "result": "success",
    "product_type": "Milk"
  }
}
```

### 상품 적재 이벤트

```json
{
  "type": "robot.action",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_02",
    "action": "place",
    "result": "success",
    "shelf_id": "SHELF_MILK",
    "slot_index": 0
  }
}
```

현재 `robot.action`의 성공 결과는 테스트 서버에서 생성한 가상 작업 이벤트이며, 실제 AGV의 물리적 작업 성공을 검증한 결과는 아닙니다.

### 위험도 메시지

테스트 서버에서 Unreal로 전달하는 `robot.risk` 메시지의 예시입니다. 좌표는 `warehouse_map.json`과 동일한 미터 단위를 사용합니다.

```json
{
  "type": "robot.risk",
  "schema_version": "1.0",
  "data": {
    "agv_id": "AGV_01",
    "distance_cm": 15.2,
    "risk": 75,
    "status": "HIGH",
    "x": 0.466,
    "y": 0.148,
    "yaw": 90.0
  }
}
```

| 필드 | 설명 |
|---|---|
| `agv_id` | AGV 식별자 |
| `distance_cm` | 거리 측정값 (cm) |
| `risk` | 위험도 점수 (0~100) |
| `status` | 위험도 상태 |
| `x`, `y` | 측정 위치 (m) |
| `yaw` | AGV 방향 (도) |

실제 중앙 서버와의 메시지 규격 및 측정 시점의 위치 결합 방식은 통합 단계에서 확인할 예정입니다.

## 작업 로그 REST API

기본 조회 주소는 `http://127.0.0.1:8000/logs`입니다.

| 요청 예시 | 설명 |
|---|---|
| `GET /logs` | 전체 로그 조회 (페이지 단위) |
| `GET /logs?agv_id=AGV_01` | AGV_01 로그 조회 |
| `GET /logs?event_type=PICK_SUCCESS` | 집기 성공 이력 조회 |
| `GET /logs?event_type=PLACE_SUCCESS` | 적재 성공 이력 조회 |
| `GET /logs?after_id=100&limit=200` | ID 100 이후 로그 증분 조회 |
| `GET /logs?run_id=<run_id>` | 특정 시뮬레이션 실행 이력 조회 |

응답 구조 예시 (빈 로그):

```json
{
  "logs": [],
  "next_after_id": 0,
  "has_more": false
}
```

각 로그에는 `id`, `event_id`, `timestamp`, `run_id`, `agv_id`, `event_type`, `current_node`, `target_node`, `product_type`, `shelf_id`, `source`, `message`, `elapsed` 필드가 포함됩니다. 서버는 UTC 시간을 저장하고 Unreal에서 KST로 표시합니다. `source`를 통해 시뮬레이션 로그를 구분합니다.

SQLite DB 및 관련 임시 파일은 실행 시 생성되며 Git 관리 대상에서 제외합니다. 현재 테스트 서버의 성공 이벤트는 시뮬레이션 결과이며 실제 AGV 또는 Unreal의 작업 성공 응답을 확인한 결과가 아닙니다.

## 실행 및 테스트

### 1. Unreal Engine 실행

1. Unreal 프로젝트의 `.uproject` 파일을 엽니다.
2. AGV 및 창고 맵이 구성된 `Content/AGV/NewMap.umap` 레벨을 실행합니다.
3. AGV_01과 AGV_02의 이동 모드를 `External`로 설정합니다.
4. 선반 Actor의 `Shelf Id`를 위 상품별 선반 ID 표와 일치시킵니다. D06의 `Initial Occupied Slots`는 모두 0, 1로 설정하고 최종 선반은 비워 둡니다.
5. 상품과 선반의 위치 및 상품 유형을 확인합니다.
6. 레벨에 `RiskMapManager` Actor가 배치되어 있는지 확인합니다.
7. 레벨에 `AGVLogManager` Actor가 배치되어 있는지 확인합니다.
8. `AGVLogManager`의 Server URL을 `http://127.0.0.1:8000/logs`, Refresh Interval을 `1.0`으로 설정합니다.

### 2. Python 테스트 서버 실행

필요한 Python 패키지를 설치합니다.

```bash
pip install fastapi "uvicorn[standard]"
```

최신 역할 분담 테스트는 별도로 준비한 `agv_operation_log` 폴더에서 실행합니다. `test_ws_server_dual.py`, `warehouse_map.json`, `operation_log.py`, `operation_log_store.py`, `operation_log_api.py`가 필요합니다. 서버 파일은 현재 Unreal 저장소에 포함되지 않았습니다.

```bash
python test_ws_server_dual.py
```

위험도 지도 테스트에는 별도로 개발한 위험도 테스트 서버를 사용합니다. 해당 파일과 최신 `warehouse_map.json` 등 서버에 필요한 파일을 준비한 후 실행합니다.

```powershell
py test_ws_server_risk.py
```

위험도 테스트 서버는 개발용 별도 스크립트이며 Unreal 저장소에 포함되어 있는지는 확인이 필요합니다. 두 테스트 서버가 동일한 포트를 사용하는 경우 하나만 실행합니다.

기본 WebSocket 주소:

```text
ws://127.0.0.1:8000/ws/digital-twin
```

### 3. 동작 확인

- AGV_01과 AGV_02가 지정된 경로를 따라 이동하는지 확인
- 각 AGV가 작업 노드에서 상품을 집는지 확인
- 상품 유형에 맞는 선반으로 이동하는지 확인
- 지정된 슬롯에 상품이 적재되는지 확인
- 서버와 Unreal 간 상태 및 작업 이벤트가 정상적으로 전달되는지 확인

### 4. 위험도 지도 동작 확인

1. 위험도 테스트 서버를 실행하고 Unreal에서 Play를 시작합니다.
2. 화면의 위험도 지도 버튼을 클릭합니다.
3. AGV_01 및 AGV_02의 위치, 방향, ID가 이동에 따라 갱신되는지 확인합니다.
4. 모의 위험도 데이터에 따라 경로 색상과 공간 히트맵이 변경되는지 확인합니다.
5. 팝업을 닫았다 다시 열어도 지도 표시가 정상적으로 유지되는지 확인합니다.

현재 검증은 모의 WebSocket 데이터를 이용한 Unreal 에디터 테스트이며, 실제 센서부터 Unreal까지의 통합 테스트 및 최종 EXE 검증은 아직 완료되지 않았습니다.

테스트 서버의 `RESET_PROGRESS_ON_START`가 `True`이면 서버 재시작 시 이동 진행 상태를 초기화합니다.

### 5. 작업 로그 동작 확인

별도로 준비한 `agv_operation_log` 테스트 서버 폴더에서 실행합니다. 서버 코드는 현재 Unreal 저장소에 포함되지 않았습니다.

```powershell
python test_ws_server_dual.py
```

1. 브라우저에서 `http://127.0.0.1:8000/logs`에 접속하여 JSON 응답을 확인합니다.
2. Unreal에서 Play를 시작하고 작업 로그 버튼을 클릭합니다.
3. AGV 이동에 따라 로그가 추가되고 전체 로그 수가 갱신되는지 확인합니다.
4. AGV 및 이벤트 필터, 집기·적재 성공 집계, KST 시간 및 이벤트별 색상을 확인합니다.
5. 작업 로그 화면의 닫기 및 재열기 동작을 확인합니다.

기존 `test_ws_server_with_logs.py`는 분리 운반 테스트용이며 `test_ws_server_sorted.py`는 AGV_01의 정렬 공간 적재 단독 테스트용입니다. 최신 병행 작업은 `test_ws_server_dual.py`를 사용합니다. 작업 로그 테스트 서버와 위험도 테스트 서버는 별도 스크립트입니다. 동일한 8000 포트를 사용하므로 동시에 실행하지 않습니다. 두 기능의 중앙 서버 통합 검증은 향후 진행합니다.

## 개발 환경

| 구분 | 기술 |
|---|---|
| 게임 엔진 | Unreal Engine 5.7 |
| Unreal 개발 언어 | C++ / Blueprint |
| 3D 환경 | Static Mesh / Material / Texture / Text3D |
| 중앙 서버 테스트 | Python / FastAPI |
| 실시간 통신 | WebSocket |
| 작업 로그 조회 | HTTP REST API / Unreal HTTP Module |
| 작업 로그 저장 | SQLite |
| 창고 맵 데이터 | JSON |
| AGV 하드웨어 | Waveshare JETANK (연동 예정) |
| AGV–서버 통신 | MQTT (연동 예정) |
| 위험도 센서 | HC-SR04 / ESP32 |
| 센서 펌웨어 | Arduino IDE / C++ |
| 센서 데이터 처리 | Python / pyserial |
| MQTT 단독 테스트 | Mosquitto / Paho MQTT |
| 형상 관리 | Git / GitHub |

## 개발 진행 상태

### 구현 및 테스트 완료

- [x] JSON 기반 창고 맵 로드
- [x] 창고 노드 및 주행 경로 시각화
- [x] AGV 이동 모드 구현
- [x] WebSocket 기반 위치 동기화
- [x] AGV 2대 동시 이동
- [x] AGV별 독립적인 이동 경로 관리
- [x] 노드 도착 기반 작업 이벤트 생성
- [x] 초기 Red / Blue 상품 집기 및 적재 시뮬레이션
- [x] 우유·휴지·계란·주스 4종 상품 집기 및 적재
- [x] 창고 맵 디자인 개선 및 충전 구역 구성
- [x] D06 상품별 정렬 선반 4개 구성
- [x] AGV 2대 역할 분담 시뮬레이션 (집기 8건, 적재 8건 로그 확인)
- [x] 상품 유형별 선반 구분
- [x] 선반 슬롯 점유 검사
- [x] WebSocket 자동 재연결 및 타임아웃 감지
- [x] 테스트 서버 이동 진행 상태 저장

- [x] 2D 위험도 지도 및 5단계 색상 구현
- [x] 경로 색상과 공간 히트맵 결합
- [x] AGV 실시간 위치, 방향 및 ID 표시
- [x] 위험도 지도 팝업 열기·닫기·재열기
- [x] 모의 `robot.risk` 데이터 기반 지도 갱신 검증
- [x] ESP32 초음파 센서 거리 측정 및 PC USB Serial 수신 테스트
- [x] Python 거리 필터링 및 위험도 계산 테스트
- [x] MQTT 단독 송수신 테스트

- [x] 작업 로그 SQLite 저장 및 REST API 조회 테스트
- [x] 작업 로그 화면 및 AGV·이벤트 필터링
- [x] 전체 로그 및 집기·적재 성공 횟수 집계
- [x] 한국 시간 변환 및 이벤트별 색상 표시
- [x] 작업 로그 화면 열기·닫기 및 실시간 로그 갱신

### 향후 개발 예정

- [ ] 작업 로그 테스트 서버 코드 공유 및 팀 FastAPI 서버 통합
- [ ] 실제 AGV 작업 결과 기반 성공·실패 로그 기록
- [ ] 실제 AGV 2대의 위치·작업·위험도·로그 통합 검증

- [ ] Unreal에서 선반의 빈 슬롯 자동 선택
- [ ] Unreal → 중앙 서버 적재 결과 회신
- [ ] 중앙 서버의 선반 초기 재고 및 적재 상태 동기화
- [ ] 작업 이벤트별 성공·실패 응답 및 확인 처리
- [ ] 실제 Waveshare JETANK AGV 연동
- [ ] MQTT 기반 AGV 상태 및 작업 결과 수신
- [ ] 실제 AGV의 작업 결과 기반 디지털 트윈 동기화
- [ ] 자동 경로 탐색 및 경로 최적화
- [ ] 다중 AGV 충돌 방지 및 작업 관리
- [ ] ESP32와 JETANK 간 USB Serial 연결 및 수신 검증
- [ ] JETANK 위험도 계산 및 MQTT 전송 통합
- [ ] 중앙 서버의 위험도 수신 및 측정 위치 결합
- [ ] 실제 센서 데이터 기반 Unreal 위험도 지도 연동 검증
- [ ] 저장소에서 받은 프로젝트의 RiskMapManager 배치 및 실행 확인
- [ ] 최종 EXE 패키징 및 동작 검증

## 프로젝트 목표

본 프로젝트의 최종 목표는 실제 AGV의 이동 및 작업 정보를 중앙 서버에서 수집하고, Unreal Engine에서 창고 환경과 AGV의 상태 및 주행 위치별 위험도를 실시간으로 시각화하는 **AGV 디지털 트윈 시스템**을 구축하는 것입니다.

현재는 Python 테스트 서버를 이용해 미정렬 공간 → 정렬 공간 → 최종 선반의 역할 분담 물류 시나리오, 위험도 지도 시각화 및 작업 로그 조회를 검증했으며, 실제 AGV의 센서 및 위치 데이터와 작업 결과를 연동하는 시스템으로 확장할 계획입니다.
