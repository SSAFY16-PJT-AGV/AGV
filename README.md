# 통신 최종 · Unreal 5.7

[서버와 Jetson 실행 순서](https://github.com/SSAFY16-PJT-AGV/AGV/blob/final/communication/server/docs/communication_final.md) · `final/communication`과 한 쌍입니다. 위치 관측과 표시를 확인한 버전입니다.

## AGV Digital Twin

**12월 22일 통합 실행** · [관제 서버와 함께 실행하는 방법](https://github.com/SSAFY16-PJT-AGV/AGV/blob/final/communication/server/docs/twin_start.md)

이 브랜치 `final/communication-unreal`을 `AGV-Twin`에, `final/communication`을 옆 폴더 `AGV-Server`에 받는다.
`AGV-Server`에서 `setup-live-twin.cmd`로 한 번 빌드하고 `start-live-unreal.cmd --mode demo`를 실행하면
격리 MQTT 관제와 NewMap이 함께 시작된다. `--mode pi`는 실물 카메라 관측용이다.
팀의 기존 AGV 2대 시연은 별도 `AGV-Logistics`를 준비해 `--mode logistics`로 실행한다.

Unreal Engine 5 기반 **AGV(Automated Guided Vehicle) 디지털 트윈 프로젝트**입니다.

창고 환경과 AGV의 이동 경로를 3D로 시각화하고, 중앙 서버에서 전달하는 위치 및 작업 이벤트를 바탕으로 가상 AGV의 움직임과 상품 집기·적재 작업을 동기화합니다. 또한 AGV의 위치와 거리 기반 위험도 데이터를 결합하여 창고 내 위험도를 실시간 2D 지도로 시각화합니다.

또한 별도의 작업 로그 화면에서 AGV별 이동·행동·출발·도착·집기·적재 이력을 조회하고, 작업 성공 횟수와 서버 연결 상태를 확인할 수 있습니다.

현재는 Python FastAPI 테스트 서버를 이용해 **입고 상품 분류 → 상품별 보관 선반 적재 → 고객 매대 재보충** 흐름을 검증했습니다. 서버에서 전송한 초기 재고 및 슬롯별 재고 변경 데이터를 바탕으로 상품을 생성·제거·교체하고, 정확한 선반 ID와 슬롯 번호를 지정한 집기·적재 동작을 시각화합니다.

2026년 12월 21일 기준, 최신 물류 시나리오를 Unreal 에디터에서 AGV 2대의 순차 작업으로 검증했습니다. 기존 위험도 지도, SQLite 기반 작업 로그 및 ESP32 초음파 센서 단독 검증 결과는 유지됩니다. Raspberry Pi 5 카메라를 통한 상품 인식 및 실제 Waveshare JETANK AGV와 팀 중앙 서버의 통합 연동은 예정 단계입니다.

## 실물 관제 연동 확인 (2026-12-22)

### Jetson 1번 실시간 위치 표시

Windows에서 관제와 Jetson 카메라 관측기가 실행 중이면 실물 연결 실행기에 `--show-observations`를 지정한다. 이미 실행 중인 8790 관제에는 서버 폴더에서 `start-live-unreal.cmd --mode connect --play --show-observations --web-port 8790 --settings .env.twin`으로 연결한다. 각 PC에 맞는 설정 파일과 프로젝트 경로를 사용한다.

3D 로봇은 `/ws/digital-twin`의 위치를 반영한다. 화면 왼쪽 아래에는 1번 로봇의 위치와 마지막 수신 후 경과 시간이 표시된다. HUD는 초당 한 번 `/control/status`에서 MQTT 상태와 최근 관측 지점을 읽고 표시 중인 로봇과 비교한다. 이 조회는 로봇을 이동시키거나 관측 유효 시간을 연장하지 않는다.

* `LIVE`는 3D 로봇이 수신한 위치에 도달했다는 뜻이다. 실제 로봇의 도착 여부는 주행 제어기에서 별도로 확인한다.
* `UPDATING`은 위치 반영 중이고 `WAITING FOR TWIN`은 관제에만 새 위치가 있는 상태다. 관측이 만료되면 `NO LIVE POSITION`과 마지막 위치를 구분해 표시한다.
* 위치 좌표가 유효하고 방향이 없는 경우 위험도 지도에 네모로 표시한다. 위치가 무효화되면 지도에서 해당 로봇을 지운다.

### 직접 연결 설정

관제 서버는 [final/communication](https://github.com/SSAFY16-PJT-AGV/AGV/tree/final/communication)의 재고·배차 소켓을 사용한다. 위 실행기는 포트와 토큰을 양쪽에 설정한다. 수동으로 실행할 때는 같은 PC에서 관제의 포트와 Unreal의 `ServerURL`을 일치시킨다. 기본 Blueprint 포트는 8000이며, 실행할 PowerShell에서 다음 환경변수로 8788을 명시할 수도 있다.

```powershell
$env:AGV_TWIN_URL = 'ws://127.0.0.1:8788/ws/digital-twin'
$env:AGV_TWIN_LIVE_INVENTORY = '1'
```

위 두 변수를 설정한 뒤 에디터를 새로 열고 `/Game/AGV/NewMap`에서 Play를 누른다. 이때 `BP_AGVWebSocketClient`가 자동으로 연결되고 `AGV_01`, `AGV_02`는 External 모드로 전환된다. 작업 시작 전에 연결을 확인해 `robot.state`, `robot.action`, `shelf.inventory`를 함께 받는다.

작업 로그 화면을 열면 `AGVLogManager`가 같은 포트의 `http://127.0.0.1:8788/logs`를 조회한다. `AGV_TWIN_URL`은 `127.0.0.1` 또는 `[::1]`과 포트, 위 경로만 허용한다. 미설정 시 기존 Blueprint URL과 자동 연결 설정을 사용한다.

서버와 에디터에 같은 토큰을 설정한다. Origin을 보내는 UE 소켓에는 `AGV_TWIN_UNREAL_TOKEN`이 필요하다. 서버가 `AGV_OBSERVATION_API_TOKEN`을 요구하면 소켓과 로그 조회에 Bearer 헤더로 전달한다. 인증 로그 조회는 Windows에서 명시한 로컬 URL로만 전송하며 프록시와 리디렉션을 차단한다. 아래 실행기로 설정 파일을 전달할 수 있다.

신규 수신 코드는 위치가 미확인이거나 연결이 끊기면 외부 보간을 멈추고 상태를 표시한다. Blueprint 배터리 UI는 `bServerBatteryKnown` 값이 false일 때 미확인 상태를 표시할 수 있다. 이 브랜치의 C++ 수정분은 원본 소스 기준 적용 및 통신 규격을 확인했으며, Unreal 5.7 빌드와 PIE에서 실제 3D 시각화 검증을 진행해야 한다.

### 1단계 고정 카메라 선반 재고 시각화 실물 검증

이 단계에서는 중앙 서버의 카메라 전용 모드(`robots: {}`, `dispatch_enabled: false`, `auto_observe: false`)를 사용한다. 카메라의 N02 관측은 `vision/shelf/N02` → 중앙 서버 → `/ws/digital-twin`의 `shelf.inventory` → `AAGVDisplayShelf` 순서로 전달되며 AGV 연결 및 `robot.action` 없이 상품을 생성하거나 제거할 수 있다.

| 실제 카메라/서버 매핑 | Unreal 레벨 매핑 |
|---|---|
| 선반 `N02`, 정차 노드 `D02` | `BP_MilkShelf`, `Shelf Id=SHELF_MILK` |
| 전역 슬롯 5, 선반 내 첫 번째 슬롯 | `slot_index=0`, `Slot_0` |
| 상품 ArUco 마커 30, `milk` | `product_type=Milk`, `BP_Project_Milk` |

1. Unreal Engine 5.7 및 Git LFS의 실제 `Content` 파일을 준비하고 수정된 C++ 모듈을 빌드한다. 소스만 내려받은 sparse checkout에서는 PIE를 실행할 수 없다. `Content/AGV/NewMap.umap`을 열고 `BP_AGVWebSocketClient` 액터가 하나만 있는지 확인한다.
2. 레벨에서 `BP_MilkShelf`의 `Shelf Id`가 정확히 `SHELF_MILK`로 설정되어 있고 중복 ID가 없는지, `BP_DisplayShelf`의 `Product Classes` Map에서 Milk 항목이 `BP_Project_Milk`(상품 종류 `Milk`)에 연결되어 있는지 확인한다. 실제 선반 첫 번째 슬롯과 `Slot_0`의 위치·방향을 비교한다.
3. 중앙 서버 PC에서 실제 카메라 전용 관제 설정으로 서버와 MQTT를 실행한다. 같은 PC에서 Unreal Editor를 새로 실행한다. 이미 열려 있던 Editor는 종료한 뒤 아래 실행기로 다시 열어 토큰과 URL 환경을 적용한다.

   ```powershell
   # 중앙 서버 저장소에서, 실제 설치 경로 및 설정 파일 경로로 변경
   .\.venv\Scripts\python.exe -m server.tools.live_unreal `
      --editor 'C:\Program Files\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor.exe' `
      --project 'C:\path\to\agvSimulation.uproject' `
      --settings 'data\field-broker\.env.controller' --web-port 8788
   ```

   실행기는 `AGV_TWIN_LIVE_INVENTORY=1`, 로컬 WebSocket URL 및 설정의 관측 토큰을 전달한다. 이 모드에서는 Blueprint의 초기 상품 생성이 생략되고 실제 관측을 받은 슬롯만 갱신된다. 잘못된 선반에 놓인 상품도 관측대로 시각화하며 기존 `CanAcceptProduct()`와 AGV 적재 검사에는 영향을 주지 않는다.
4. Play(PIE)를 시작하고 Output Log에 `[WebSocket] Connected to server` 및 각 선반의 `Live inventory: waiting for server observations`가 표시되는지 확인한다. 중앙 서버 관제에서 카메라가 N02를 관측하고 재고가 최신 상태임을 확인한다.
5. 실제 N02 전역 슬롯 5를 비운 상태에서 선반과 슬롯 마커가 카메라에 보이도록 유지한다. 빈 슬롯 확인 후 Output Log의 `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=false`와 해당 Unreal 슬롯이 비어 있는지 확인한다.
6. 슬롯 5에 마커 30이 붙은 Milk 상품을 놓고 카메라의 안정적인 관측을 기다린다. Output Log에서 `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=true` 및 `[SHELF_MILK] Inventory updated: Slot=0, Type=3`을 확인한다. 슬롯 0에 Milk 상품 액터 한 개가 생성되는지 확인하고 같은 상태를 계속 관측해도 상품 수가 증가하지 않는지 확인한다.
7. 상품을 다시 제거하고 슬롯 마커를 계속 보여 준다. 최신 빈 슬롯 관측 및 `[SHELF_MILK] Inventory cleared: Slot=0`, `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=false`를 확인한다. 슬롯의 상품 한 개가 사라져야 한다.
8. 재연결은 같은 PIE에서 화면을 유지하면서 WebSocket 연결을 끊고 다시 연결하거나 서버가 내려갔다 복구되는 조건에서 확인한다. 재연결 시 현재 확인된 재고 스냅샷을 다시 받으며 동일한 상품은 중복 생성하지 않는다. `Inventory Observation Received` 배열 또는 `HasReceivedInventoryObservation(0)`은 현재 연결에서 해당 슬롯의 유효한 메시지가 성공적으로 적용되었는지를 나타낸다. 연결이 끊어지면 수신 기록은 초기화하고 마지막 상품 모양은 유지한다.

카메라 미확인(`unknown`)이나 관측 기한 만료는 서버 관제에서 확인한다. `shelf.inventory`는 확인된 점유 상태만 전송하므로 화면에 처음부터 상품이 없거나 마지막으로 확인한 상품이 남아 있더라도, 그 모습만으로 실제 빈 슬롯이나 현재 재고를 판정할 수 없다. 카메라가 마커를 인식할 수 없어 미확인 상태인 경우에는 상품 제거로 판정하지 않는다.

검증 기록은 같은 시각의 실제 카메라 영상 또는 사진, 중앙 서버의 N02 슬롯 5 관측 상태, PIE 화면과 Output Log를 함께 저장한다. 빈 슬롯 → Milk 생성 → 다시 빈 슬롯의 세 상태 및 재연결 후 중복 상품 없음이 확인되어야 1단계 실물 시각화 검증을 통과한 것으로 기록한다. 서버의 WebSocket 프로브 성공은 통신 검증 결과이며 Unreal PIE 화면 및 실제 Pi 카메라까지의 검증은 각각 해당 장비에서 실행해 확인해야 한다.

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
              ├── 선반 슬롯별 초기 재고 및 실시간 변경 동기화
              ├── 혼합 입고 선반 / 상품별 보관 선반 / 고객 매대 관리
              ├── 실시간 위험도 지도 및 AGV 위치 표시
              └── 작업 로그 UI (HTTP REST API로 별도 조회)
```

현재 개발 단계에서는 실제 AGV 대신 **Python FastAPI 테스트 서버**가 가상의 AGV 위치, 작업 이벤트 및 위험도 데이터를 생성하여 Unreal Engine으로 전달합니다.

실제 AGV 연동 시에는 MQTT를 통해 수집한 AGV 상태, 작업 결과 및 위험도 데이터를 중앙 서버에서 처리하고 Unreal Engine에 전달하는 구조를 목표로 합니다. Raspberry Pi 5 카메라로 입고 선반과 고객 매대의 상품 전면 마커를 인식하여 재고를 파악하고, 부족한 상품의 보충 및 입고 상품 분류 작업을 자동으로 수행하는 것이 목표입니다. 카메라·서버 간 통신 규격과 AGV의 작업 배정 방식은 팀 통합 단계에서 확정합니다.

```text
[Raspberry Pi 5 카메라: 입고 선반 / 고객 매대]
              │ 상품 마커 및 슬롯 점유 상태 (연동 예정)
              ▼
[중앙 서버: 재고 상태 관리 및 작업 협조]
              │
              ├── 실제 AGV 작업 수행 및 결과 수집 (연동 예정)
              │
              └── WebSocket → Unreal Digital Twin
                    ├── shelf.inventory : 초기 재고 / 재고 변경
                    └── robot.action    : 실제 작업 결과 시각화
```

디지털 트윈은 현장 정보를 표현하는 역할로, 실제 AGV의 집기 여부나 충돌 안전성을 자체 판단하여 제어하지 않습니다.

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

기존 작업 로그 서버는 별도 SQLite 기반 테스트 코드이며, 팀 중앙 서버에 통합하기 전 단계입니다. 최신 물류 통합 테스트 서버도 동일한 `GET /logs` 응답 형식을 제공하지만 테스트 로그는 메모리에 임시 저장하며, 기존 운영 로그 DB에 기록하지 않습니다.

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
- 기존 원호형 선반 메시 및 상품 슬롯의 위치·회전 재사용
- D01 혼합 상품 입고 선반 1개, D02~D05 상품별 보관 선반 4개, D06 고객 매대 1개 구성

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

- AGV_01, AGV_02 동시 위치·상태 반영 지원
- AGV별 독립적인 이동 경로 설정
- 각 AGV의 위치 및 작업 상태 개별 관리
- 하나의 WebSocket 연결을 통한 다중 AGV 상태 전송
- 동일한 창고 맵에서 여러 AGV의 이동 시각화
- 기존 물류 시나리오의 병행 작업 검증 및 최신 재고 기반 시나리오의 순차 작업 검증 (최신 구조의 동시 작업은 추가 검증 예정)

### 4. 노드 기반 작업 이벤트 처리

AGV가 지정된 작업 노드에 도착하면 집기 또는 적재 이벤트를 발생시키는 테스트 기능을 구현했습니다.

- 기존 테스트 서버: `AGV_ROUTES`와 `AGV_TASKS`를 통한 이동 경로 및 작업 정의
- 최신 물류 통합 테스트 서버: `warehouse_map.json`의 간선 및 경유점을 이용한 최단 경로 계산과 도착 노드 기반 작업 실행
- 경로상 노드 도착 여부 판단
- `robot.action` 메시지를 이용한 작업 이벤트 전달
- AGV별 작업 순서 관리
- 테스트 시나리오의 각 작업 이벤트를 정해진 순서대로 1회 전송

집기·적재 이벤트는 고정된 작업 시각이 아니라 경로상의 작업 노드 도착을 기준으로 생성됩니다.

현재는 테스트 서버가 작업 성공 이벤트를 생성하며, 실제 AGV의 작업 성공 여부를 수신하는 기능은 향후 연동할 예정입니다.

### 5. 상품 집기 및 선반 적재

- Milk / Tissue / Egg / Juice 상품 유형 구분 및 상품별 Blueprint 클래스 등록
- 입고 선반, 단일 상품 보관 선반, 슬롯별 상품 지정 고객 매대의 적재 조건 구분
- `robot.action`의 선반 ID(`shelf_id`)와 슬롯 번호(`slot_index`)를 이용하여 정확한 상품 집기
- 서버에서 전달한 상품 종류와 실제 슬롯 상품이 일치하는지 검사
- AGV별 상품 운반 상태 시각화 및 중복 집기 제한
- 지정된 선반 슬롯의 위치·회전에 맞춘 상품 적재
- 선반 슬롯 점유 여부 확인 및 상품 유형 불일치, 점유된 슬롯의 적재 제한
- 집기 성공 시 출발 선반 슬롯을 비우고 상품을 AGV의 GrabPoint에 부착
- 적재 성공 시 도착 선반 슬롯을 점유하고 AGV 운반 상태 해제

기존에는 주변에서 같은 상품 종류의 가장 가까운 물체를 찾아 집었으나, 현재 WebSocket의 집기 성공 이벤트는 정확한 선반과 슬롯을 지정합니다. 실제 AGV의 작업 결과를 시각화할 때 위치 보간 오차로 인한 집기 실패를 방지하도록 외부 집기 함수에서는 별도 거리 검사를 하지 않습니다. 물리적인 집기 가능 여부 및 안전 판단은 실제 AGV에서 담당해야 합니다.

서버가 적재할 슬롯을 지정하며, `FindFirstEmptySlot()`은 선반 종류에 따른 적재 가능 여부와 점유 상태를 검사합니다. Unreal의 처리 성공·실패를 중앙 서버로 회신하는 프로토콜은 아직 구현되지 않았습니다.

### 6. 통신 및 연결 관리

- FastAPI 기반 WebSocket 테스트 서버
- JSON 메시지 송수신
- `robot.state` 메시지 처리
- `robot.route` 메시지 수신 및 처리
- `robot.action` 메시지 처리 (집기 시 선반 ID 및 슬롯 인덱스 필수)
- `shelf.inventory` 메시지를 통한 상품 생성·제거·교체 및 초기 재고 동기화
- `robot.risk` 메시지를 통한 위험도 데이터 수신 및 지도 갱신
- 연결 해제 및 재연결 처리
- 기존 테스트 서버의 이동 진행 상태 저장·복원 기능
- 최신 재고·물류 테스트 서버는 연결 시 새로운 시나리오 시작 (이전 진행 상태 복원 및 운반 중인 상품 복구는 미구현)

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

실패 이벤트는 UI에서 표시할 수 있으며, 기존 SQLite 기반 테스트 서버는 빈 슬롯이 없는 경우 적재 실패를 기록합니다. 최신 물류 테스트 서버의 로그는 가상의 작업 이벤트를 기록하며 메모리에 임시 저장됩니다. 실제 AGV의 집기·적재 성공 및 실패 응답 연동은 향후 작업입니다.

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

### 10. 선반 종류 및 재고 동기화

기존 D06의 상품별 정렬 선반 4개를 제거하고, 고객이 상품을 가져갈 수 있는 단일 고객 매대로 변경했습니다. D01 역시 상품 종류와 관계없이 입고 가능한 단일 선반으로 구성합니다. D02~D05의 기존 상품별 선반 및 충전구역 D07·D08은 유지합니다.

| 선반 모드 | 용도 |
|---|---|
| `SingleType` | 하나의 상품 종류만 적재하는 보관 선반 |
| `Mixed` | 여러 상품 종류를 자유롭게 적재하는 입고 선반 |
| `FixedSlots` | 슬롯마다 지정된 상품 종류만 적재하는 고객 매대 |

| 노드 | Blueprint | Shelf ID | 모드 | 용량 |
|---|---|---|---|---:|
| D01 | `BP_InputShelf` | `SHELF_INPUT` | Mixed | 4 |
| D02 | `BP_MilkShelf` | `SHELF_MILK` | SingleType (Milk) | 4 |
| D03 | `BP_TissueShelf` | `SHELF_TISSUE` | SingleType (Tissue) | 4 |
| D04 | `BP_EggShelf` | `SHELF_EGG` | SingleType (Egg) | 4 |
| D05 | `BP_JuiceShelf` | `SHELF_JUICE` | SingleType (Juice) | 4 |
| D06 | `BP_CustomerShelf` | `SHELF_CUSTOMER` | FixedSlots | 4 |
| D07 | AGV_01 충전구역 | — | — | — |
| D08 | AGV_02 충전구역 | — | — | — |

- 공통 부모 `BP_DisplayShelf`의 `ProductClasses` Map을 통한 상품별 Blueprint 클래스 관리
- `CanAcceptProduct()`를 통한 선반 및 슬롯별 적재 가능 상품 검사
- `SetSlotProduct()`를 통한 슬롯 상품 생성, 동일한 상품의 중복 생성 방지 및 종류 변경
- `ClearSlotProduct()`를 통한 빈 슬롯 반영 및 고객이 가져간 상품 제거
- `GetProductAtSlot()`을 통한 지정 슬롯 상품 조회
- `ApplyExternalGrabSuccessAtSlot()`을 통한 정확한 출발 슬롯의 상품 집기
- 서버 연결 시 전체 선반 24개 슬롯의 재고 동기화
- 이후 변경된 슬롯의 재고 상태를 WebSocket 메시지로 반영
- 기존 원호형 선반 모델 및 상품 방향 유지

고객 매대의 슬롯 순서는 현재 테스트 기준으로 0번 Milk, 1번 Tissue, 2번 Egg, 3번 Juice입니다. 실제 선반의 마커 ID·슬롯 번호·상품 종류 매핑은 팀 서버와 통일해야 합니다.

### 11. 역할 분담 및 고객 매대 재보충

- AGV_01: 무작위 입고 상품을 종류에 맞는 보관 선반으로 운반 및 적재
- AGV_02: 고객 매대에서 부족한 상품을 보관 선반에서 집어 해당 고객 매대 슬롯에 보충
- 테스트 서버에서 임의 고객 상품 제거 이벤트 및 재보충 작업 생성
- 작업 종료 후 각 AGV의 충전구역 복귀 및 맵 방향으로 회전

현재 가상의 카메라 인식 결과 및 가상의 집기·적재 성공 이벤트를 사용합니다. 실제 상품 마커 인식, 자율 작업 판단, 실시간 충돌 회피 및 동시 작업 배정은 팀 서버·장비 연동 단계에서 검증할 예정입니다.

## AGV 작업 시나리오

```text
D01 입고 선반 (혼합 상품)
    │ AGV_01: 상품 종류별 분류 및 운반
    ▼
D02 우유 / D03 휴지 / D04 계란 / D05 주스 보관 선반
    │ AGV_02: 고객 매대의 부족한 상품 집기 및 운반
    ▼
D06 고객 매대 (종류별 1개)
    │
    └── 고객 상품 제거 → 카메라 재고 확인 → 재보충
```

최신 통합 테스트 서버는 기존 맵 JSON을 읽어 간선 기반 이동 경로를 계산합니다. 공유 작업 구역에서 겹치는 변수를 제거하기 위해 AGV_01이 입고 분류 및 충전구역 복귀를 완료한 뒤 AGV_02가 고객 매대 재보충을 시작하도록 구성했습니다.

### 초기 재고 및 최종 재고 검증

| 구역 | 초기 슬롯 구성 (0~3) | AGV_01 작업 후 수량 | 최종 수량 |
|---|---|---:|---:|
| D01 입고 | Juice, Milk, Egg, Tissue | 0/4 | 0/4 |
| D02 우유 | Milk, Milk, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D03 휴지 | Tissue, Tissue, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D04 계란 | Egg, Egg, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D05 주스 | Juice, Juice, 빈 슬롯, 빈 슬롯 | 3/4 | 2/4 |
| D06 고객 매대 | Milk, Tissue, Egg, Juice | 4/4 | 4/4 |
| **전체** | **16개** | **16개** | **12개** |

AGV_01은 상품별 보관 선반의 2번 슬롯에 적재합니다. 이후 AGV_02는 동일한 상품 종류가 여러 개 있더라도 지정된 2번 슬롯의 상품을 정확하게 집어 고객 매대에 보충합니다. 고객 매대에서는 각 상품이 1개씩 제거되는 상황을 순차적으로 모의합니다.

### 2026-12-21 시뮬레이션 테스트 결과

| 항목 | 결과 |
|---|---|
| 초기 재고 24개 슬롯 및 혼합 상품 생성 | Unreal 에디터에서 정상 동작 확인 |
| 동일 재고 메시지 반복 수신 | 상품 중복 생성 방지 확인 |
| 고객 매대 상품 제거 및 재생성 | 정상 동작 확인 |
| 입고 상품 추가 및 교체 | 정상 동작 확인 |
| AGV_01 입고 → 보관 선반 | 상품 4종 집기·적재 시나리오 성공 |
| AGV_02 보관 → 고객 매대 | 상품 4종 재보충 시나리오 성공 |
| 정확한 슬롯 번호 기반 상품 집기 | 최신 통합 시나리오 정상 동작 확인 |
| 통합 테스트 서버 검증 | 경로 계산, WebSocket 메시지, 8회 집기·8회 적재, 최종 재고 및 REST 로그 검증 |
| 최신 구조의 두 AGV 동시 물류 작업 | 추가 테스트 예정 |
| 실제 카메라·AGV·팀 서버 통합 | 예정 |

위 성공 횟수는 Python 테스트 시나리오의 가상 작업 성공 이벤트 기준입니다. Unreal 에디터에서 시각적 동작을 확인했으나 실제 AGV의 물리적 성공 결과 수집이나 Unreal 처리 성공 응답의 중앙 서버 회신은 아직 검증하지 않았습니다.

기존의 D01 → D06 상품별 정렬 공간 → D02~D05 최종 선반 병행 테스트는 이전 개발 단계에서 검증한 시나리오입니다. 관련 서버 스크립트는 이전 레벨 구성 및 이전 집기 메시지 규격을 대상으로 하므로 최신 레벨에서 그대로 실행하지 않습니다.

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
    "agv_id": "AGV_01",
    "action": "grab",
    "result": "success",
    "product_type": "Milk",
    "shelf_id": "SHELF_INPUT",
    "slot_index": 1
  }
}
```

최신 집기 이벤트에는 상품 종류뿐 아니라 출발 선반 ID와 슬롯 번호(0~3)가 필수입니다. Unreal은 지정 슬롯에 해당 상품이 있는지 확인하여 실제 집기 성공 결과를 시각화합니다.

### 상품 적재 이벤트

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

적재 이벤트는 대상 선반 ID와 슬롯 번호를 지정하며 Unreal은 AGV가 들고 있는 상품을 해당 슬롯에 적재합니다. `product_type`은 통신 일관성을 위해 포함하며, 현재 적재 로직은 실제로 들고 있는 상품의 종류를 기준으로 검증합니다.

현재 `robot.action`의 성공 결과는 테스트 서버에서 생성한 가상 작업 이벤트이며, 실제 AGV의 물리적 작업 성공을 검증한 결과가 아닙니다.

### 선반 재고 메시지

상품이 존재할 때:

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

상품이 없을 때:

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

| 필드 | 설명 |
|---|---|
| `shelf_id` | 레벨에 설정된 고유 선반 ID |
| `slot_index` | 슬롯 번호 (0~3) |
| `occupied` | 상품 존재 여부 (Boolean) |
| `product_type` | Milk / Tissue / Egg / Juice (occupied가 true일 때 필수) |

테스트 서버는 초기 연결 시 모든 슬롯(24개)의 재고 상태를 전송합니다. 실제 관제에서는 확인된 슬롯만 전송하고, 이후에는 변경된 확인 상태를 갱신합니다. 카메라가 인식하지 못한 슬롯은 `occupied=false`로 전송하지 않으며 미확인 상태는 중앙 서버 관제에서 조회합니다.

집기·적재 성공 이벤트와 카메라 재고 변화가 서로 충돌하지 않도록 같은 작업에 대해서는 `robot.action`을 먼저 반영해야 합니다. 집기 성공 전 빈 슬롯 메시지를 적용하면 상품이 삭제될 수 있으며, 적재 성공 전 상품 생성 메시지를 적용하면 이미 점유된 슬롯으로 판단할 수 있습니다. 최신 테스트 서버는 기본적으로 작업 성공 이벤트만으로 집기·적재 결과를 갱신하고, 카메라에 의한 독립적인 재고 변화는 `shelf.inventory`로 반영합니다.

이 메시지 형식은 디지털 트윈 테스트에서 검증한 제안 규격입니다. 실제 팀 서버의 메시지 규격, 이벤트 순서·중복 방지·재연결 시 상태 복구를 별도로 협의해야 합니다.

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
| `GET /logs?run_id=<run_id>` | 특정 시뮬레이션 실행 이력 조회 (기존 SQLite 서버) |

응답 구조 예시 (빈 로그):

```json
{
  "logs": [],
  "next_after_id": 0,
  "has_more": false
}
```

각 로그에는 `id`, `event_id`, `timestamp`, `run_id`, `agv_id`, `event_type`, `current_node`, `target_node`, `product_type`, `shelf_id`, `source`, `message`, `elapsed` 필드가 포함됩니다. 서버는 UTC 시간을 저장하고 Unreal에서 KST로 표시합니다. `source`를 통해 시뮬레이션 로그를 구분합니다.

기존 SQLite 서버의 DB 및 관련 임시 파일은 실행 시 생성되며 Git 관리 대상에서 제외합니다. 최신 `test_ws_server_inventory_logistics.py`는 동일한 기본 조회 주소 및 증분 조회 방식(`after_id`, `limit`)을 제공하며 `agv_id`, `event_type` 필터를 지원합니다. 최신 서버의 로그는 메모리에서 관리하므로 서버 종료 시 사라지며 `run_id` 필터 및 SQLite 영구 저장은 이 스크립트의 범위에 포함되지 않습니다. 작업 성공 로그는 시뮬레이션 이벤트의 기록입니다.

## 실행 및 테스트

### 1. Unreal Engine 실행

1. Unreal 프로젝트의 `.uproject` 파일을 엽니다.
2. AGV 및 창고 맵이 구성된 `Content/AGV/NewMap.umap` 레벨을 실행합니다.
3. AGV_01과 AGV_02의 이동 모드를 `External`로 설정합니다.
4. 선반 Actor의 `Shelf Id`와 `Shelf Mode`를 최신 선반 구성 표와 일치시킵니다.
5. `BP_DisplayShelf`의 `Product Classes` Map에 Milk, Tissue, Egg, Juice 상품 Blueprint를 등록합니다.
6. 고객 매대의 `Slot Product Types` 배열을 4개로 설정하고 실제 상품 배치 순서와 일치시킵니다 (테스트 기준 Milk, Tissue, Egg, Juice).
7. 모든 선반의 `Initial Occupied Slots` 배열을 비웁니다. 초기 상품은 서버의 재고 메시지를 수신한 뒤 생성합니다.
8. 상품 위치와 슬롯 회전을 확인합니다.
9. 레벨에 `RiskMapManager`와 `AGVLogManager` Actor가 배치되어 있는지 확인합니다.
10. `AGVLogManager`의 Server URL을 `http://127.0.0.1:8000/logs`, Refresh Interval을 `1.0`으로 설정합니다.

### 2. Python 테스트 서버 실행

필요한 Python 패키지를 설치합니다.

```powershell
python -m pip install fastapi "uvicorn[standard]"
```

최신 테스트 서버 2종은 Unreal 저장소와 별도로 준비한 `C:\DigitalTwin_v1\Server` 폴더에서 실행합니다. 통합 테스트 서버가 사용하는 `warehouse_map.json`은 Unreal의 `Content/Data/warehouse_map.json`과 일치해야 합니다.

**재고 동기화 단독 테스트:**

```powershell
cd C:\DigitalTwin_v1\Server
python test_ws_server_inventory.py
```

초기 15개의 상품, 동일 재고 데이터 재수신, 고객 매대 제거·재생성, 입고 상품 추가·교체를 10초 간격으로 검증합니다. AGV 위치 및 작업 로그는 전송하지 않습니다.

**최신 재고·물류 통합 테스트:**

```powershell
cd C:\DigitalTwin_v1\Server
python test_ws_server_inventory_logistics.py
```

초기 재고 16개, AGV_01 입고 분류, AGV_02 고객 매대 재보충, 작업 로그 REST API 및 충전구역 복귀를 검증합니다. 기본 모의 주행 속도는 0.20m/s이며 전체 시나리오는 약 3~4분이 예상됩니다. 필요한 경우 `--speed` 옵션으로 테스트 속도를 지정할 수 있습니다.

기본 WebSocket 주소:

```text
ws://127.0.0.1:8000/ws/digital-twin
```

서버 실행 후 Unreal에서 Play를 시작합니다. 동일한 8000 포트를 사용하는 테스트 서버들은 동시에 실행할 수 없습니다. 중간 연결 해제 후 다시 테스트할 경우 운반 중인 상품과 서버 재고 불일치를 피하기 위해 PIE를 종료하고 새로 실행합니다.

### 3. 동작 확인

- 초기 재고 정보 수신 후 상품 종류 및 슬롯 위치가 정상적으로 표시되는지 확인
- 재고 메시지 재수신 시 중복 상품이 생성되지 않는지 확인
- AGV_01이 정확한 입고 상품을 집어 각 보관 선반의 2번 슬롯에 적재하는지 확인
- AGV_02가 보관 선반의 2번 슬롯에서 상품을 집어 고객 매대의 지정 슬롯에 보충하는지 확인
- 고객 상품 제거 이벤트에 따라 해당 상품만 사라지는지 확인
- D01 0/4, D02~D05 각각 2/4, D06 4/4 재고 상태 확인
- AGV_01과 AGV_02가 각각 D07·D08 충전 구역으로 복귀하는지 확인
- Output Log에서 집기·적재 성공 및 재고 메시지 처리 여부 확인

### 4. 위험도 지도 동작 확인

1. 별도로 준비한 위험도 테스트 서버(`test_ws_server_risk.py`)를 실행하고 Unreal에서 Play를 시작합니다. 해당 서버가 최신 선반 구조와 무관하게 위험도 시각화 메시지를 전송하는지 확인합니다.
2. 화면의 위험도 지도 버튼을 클릭합니다.
3. AGV_01 및 AGV_02의 위치, 방향, ID가 이동에 따라 갱신되는지 확인합니다.
4. 모의 위험도 데이터에 따라 경로 색상과 공간 히트맵이 변경되는지 확인합니다.
5. 팝업을 닫았다 다시 열어도 지도 표시가 정상적으로 유지되는지 확인합니다.

현재 검증은 모의 WebSocket 데이터를 이용한 Unreal 에디터 테스트이며, 실제 센서부터 Unreal까지의 통합 테스트 및 최종 EXE 검증은 아직 완료되지 않았습니다.

기존 이동 테스트 서버의 `RESET_PROGRESS_ON_START`가 `True`이면 서버 재시작 시 이동 진행 상태를 초기화합니다. 최신 재고·물류 테스트 서버는 연결마다 새 시나리오로 시작합니다.

### 5. 작업 로그 동작 확인

최신 재고·물류 통합 테스트 서버에 로그 조회 API가 포함되어 있습니다.

```powershell
python test_ws_server_inventory_logistics.py
```

1. 브라우저에서 `http://127.0.0.1:8000/logs`에 접속하여 JSON 응답을 확인합니다.
2. Unreal에서 Play를 시작하고 작업 로그 버튼을 클릭합니다.
3. AGV 이동에 따라 로그가 추가되고 전체 로그 수가 갱신되는지 확인합니다.
4. AGV 및 이벤트 필터, 집기·적재 성공 집계, KST 시간 및 이벤트별 색상을 확인합니다.
5. 작업 로그 화면의 닫기 및 재열기 동작을 확인합니다.

최신 서버의 테스트 로그는 임시 메모리 저장이며, 기존 `operation_log.py`, `operation_log_store.py`, `operation_log_api.py`의 SQLite 기반 영구 저장 기능은 별도로 유지합니다. 기존 `test_ws_server_with_logs.py`, `test_ws_server_sorted.py`, `test_ws_server_dual.py`는 이전 물류 구조 및 통신 규격의 테스트 서버입니다. 실제 팀 FastAPI 서버의 물류·재고·위험도·로그 통합 검증은 향후 진행합니다.

## 개발 환경

| 구분 | 기술 |
|---|---|
| 게임 엔진 | Unreal Engine 5.7 |
| Unreal 개발 언어 | C++ / Blueprint |
| 3D 환경 | Static Mesh / Material / Texture / Text3D |
| 중앙 서버 테스트 | Python / FastAPI |
| 실시간 통신 | WebSocket |
| 작업 로그 조회 | HTTP REST API / Unreal HTTP Module |
| 작업 로그 저장 | SQLite (기존), 메모리 임시 저장 (최신 통합 테스트) |
| 창고 맵 데이터 | JSON |
| AGV 하드웨어 | Waveshare JETANK (연동 예정) |
| AGV–서버 통신 | MQTT (연동 예정) |
| 위험도 센서 | HC-SR04 / ESP32 |
| 상품 인식 | Raspberry Pi 5 카메라 / 상품 전면 마커 (연동 예정) |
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
- [x] 이전 D06 정렬 공간을 활용한 AGV 2대 역할 분담 병행 시뮬레이션
- [x] D01 혼합 입고 선반·D02~D05 상품별 보관 선반·D06 고객 매대 구성
- [x] SingleType / Mixed / FixedSlots 선반 유형 및 슬롯별 적재 상품 검사
- [x] 서버 초기 재고 동기화 및 슬롯별 재고 변경 수신
- [x] 상품 종류별 Blueprint 클래스 등록 및 런타임 생성·제거·교체
- [x] 동일 슬롯·동일 상품 메시지 중복 생성 방지
- [x] 선반 ID 및 슬롯 번호 기반 정확한 집기·적재
- [x] 최신 물류 시나리오에서 AGV_01 입고 분류 및 AGV_02 고객 매대 재보충 순차 작업
- [x] 최신 테스트 서버의 경로 계산, 집기·적재 각 8건 및 최종 재고 검증
- [x] 상품 유형별 선반 구분
- [x] 선반 슬롯 점유 검사
- [x] WebSocket 자동 재연결 및 타임아웃 감지
- [x] 기존 테스트 서버 이동 진행 상태 저장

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

- [ ] 최신 선반 ID·슬롯·상품 마커 ID 및 WebSocket 메시지 규격 팀원과 확정
- [ ] Raspberry Pi 5 카메라 기반 입고 선반·고객 매대의 실제 재고 인식 및 중앙 서버 연동
- [ ] 실제 카메라의 미확인 상태, 상품 입고·고객 상품 제거에 따른 자동 작업 배정
- [ ] 최신 물류 구조에서 AGV 두 대 동시 작업 검증
- [ ] 작업 로그 테스트 서버 코드 공유 및 팀 FastAPI 서버 통합
- [ ] 실제 AGV 작업 결과 기반 성공·실패 로그 기록
- [ ] 실제 AGV 2대의 위치·작업·위험도·로그 통합 검증

- [ ] 팀 중앙 서버의 빈 슬롯 선택·예약 및 재고 상태 관리
- [ ] Unreal → 중앙 서버 작업 처리 성공·실패 회신
- [ ] 실제 중앙 서버의 초기 재고·변경 재고 동기화 통합 검증
- [ ] 중복·지연 작업 이벤트 처리 및 재연결 시 선반과 AGV 운반 상품 복구
- [ ] 작업 이벤트별 성공·실패 응답 및 확인 처리
- [ ] 실제 Waveshare JETANK AGV 연동
- [ ] MQTT 기반 AGV 상태 및 작업 결과 수신
- [ ] 실제 AGV의 작업 결과 기반 디지털 트윈 동기화
- [ ] 실제 중앙 서버의 자동 경로 탐색 및 경로 최적화 통합 검증
- [ ] 다중 AGV 충돌 방지 및 작업 관리
- [ ] ESP32와 JETANK 간 USB Serial 연결 및 수신 검증
- [ ] JETANK 위험도 계산 및 MQTT 전송 통합
- [ ] 중앙 서버의 위험도 수신 및 측정 위치 결합
- [ ] 실제 센서 데이터 기반 Unreal 위험도 지도 연동 검증
- [ ] 저장소에서 받은 프로젝트의 RiskMapManager 배치 및 실행 확인
- [ ] 최종 EXE 패키징 및 동작 검증

## 프로젝트 목표

본 프로젝트의 최종 목표는 실제 AGV의 이동 및 작업 정보를 중앙 서버에서 수집하고, Unreal Engine에서 창고 환경과 AGV의 상태 및 주행 위치별 위험도를 실시간으로 시각화하는 **AGV 디지털 트윈 시스템**을 구축하는 것입니다.

현재는 Python 테스트 서버를 이용해 혼합 상품 입고 → 상품별 보관 → 고객 매대 재보충 시나리오, 서버 재고 동기화, 정확한 슬롯 기반 집기·적재, 위험도 지도 시각화 및 작업 로그 조회를 검증했습니다. 최종적으로 실제 카메라 인식 결과, AGV의 센서 및 위치 데이터, 작업 성공·실패 결과를 중앙 서버에서 통합하고, 실제 현장의 재고와 작업 상태를 디지털 트윈에서 일관되게 모니터링할 수 있도록 확장할 계획입니다.
