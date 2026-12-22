# 실물 관제용 AGV 디지털 트윈 · Unreal 5.7

[단일 브랜치 실행 안내](../server/docs/one_click.md) · 상위 폴더의 `AGV.cmd`에서 실물 관제를 시작한다. 이 프로젝트는 Pi와 JETANK에서 수신한 위치, 센서 위험도, 선반 및 작업 결과를 창고 3D 환경에 표현한다.

초기 화면은 `NewMap`이다. 실물 위치가 확인되기 전에는 AGV 모델을 숨기고 초기 선반 상품은 생성하지 않는다. 기존 Blueprint 에셋은 유지하며, 저장된 이동 모드 또는 경로 설정으로 로봇을 자동 이동시키지 않는다. 실제 작업 성공 이벤트는 지정된 선반과 슬롯에만 반영한다.

## 실물 관제 연동 확인 (2026-12-22)

### Jetson 1번 실시간 위치 표시

Windows에서 `AGV.cmd`의 2번을 선택합니다. 관제가 열린 뒤 같은 터미널에서 `U`를 누르면 Unreal이 현재 세션에 연결됩니다. 1번은 웹 관제와 Unreal을 함께 엽니다.

3D 로봇은 `/ws/digital-twin`에서 유효한 실제 위치를 받았을 때만 표시된다. 신호가 끊기거나 만료되면 로봇과 운반 상품을 숨긴다. 화면 왼쪽 아래에는 1번 로봇의 위치와 마지막 수신 후 경과 시간이 표시된다. HUD는 초당 한 번 `/control/status`에서 MQTT 상태와 최근 관측 지점을 읽고 표시 중인 로봇과 비교한다. 이 조회는 로봇을 이동시키거나 관측 유효 시간을 연장하지 않는다.

* `LIVE`는 3D 로봇이 수신한 위치에 도달했다는 뜻이다. 실제 로봇의 도착 여부는 주행 제어기에서 별도로 확인한다.
* `UPDATING`은 위치 반영 중이고 `WAITING FOR TWIN`은 관제에만 새 위치가 있는 상태다. 관측이 만료되면 `NO LIVE POSITION`과 마지막 위치를 구분해 표시한다.
* 위치 좌표가 유효하고 방향이 없는 경우 위험도 지도에 네모로 표시한다. 위치가 무효화되면 지도에서 해당 로봇을 지운다.

### 직접 연결 설정

관제 서버는 실물 정보용 WebSocket을 사용한다. 위 실행기는 포트와 토큰을 양쪽에 설정한다. 직접 Editor를 열 때도 같은 PC에서 실행 중인 관제의 주소를 환경변수로 지정한다. 예시는 촬영 통합 실행기의 기본 관제 포트 8790이다.

```powershell
$env:AGV_TWIN_URL = 'ws://127.0.0.1:8790/ws/digital-twin'
$env:AGV_TWIN_LIVE_INVENTORY = '1'
```

위 두 변수를 설정한 뒤 에디터를 새로 열고 `/Game/AGV/NewMap`에서 Play를 누른다. 이때 `BP_AGVWebSocketClient`가 자동으로 연결되고 `AGV_01`, `AGV_02`는 실제 수신 위치만 반영한다. 작업 시작 전에 연결을 확인해 `robot.state`, `robot.action`, `shelf.inventory`를 함께 받는다.

작업 로그 화면을 열면 `AGVLogManager`가 같은 포트의 `http://127.0.0.1:8790/logs`를 조회한다. `AGV_TWIN_URL`은 `127.0.0.1` 또는 `[::1]`과 포트, 위 경로만 허용한다. 미설정 시 소켓과 작업 로그 조회가 연결되지 않으므로 AGV 모델은 숨겨진 상태로 남는다.

서버와 에디터에 같은 토큰을 설정한다. Origin을 보내는 UE 소켓에는 `AGV_TWIN_UNREAL_TOKEN`이 필요하다. 서버가 `AGV_OBSERVATION_API_TOKEN`을 요구하면 소켓과 로그 조회에 Bearer 헤더로 전달한다. 인증 로그 조회는 Windows에서 명시한 로컬 URL로만 전송하며 프록시와 리디렉션을 차단한다. 아래 실행기로 설정 파일을 전달할 수 있다.

신규 수신 코드는 위치가 미확인이거나 연결이 끊기면 외부 보간을 멈추고 상태를 표시한다. Blueprint 배터리 UI는 `bServerBatteryKnown` 값이 false일 때 미확인 상태를 표시할 수 있다. 실물 관제 연동을 검증하려면 Unreal 5.7 빌드와 PIE에서 아래 절차를 진행한다.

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

   실행기는 `AGV_TWIN_LIVE_INVENTORY=1`, 로컬 WebSocket URL 및 설정의 관측 토큰을 전달한다. Blueprint에 초기 재고가 저장되어 있어도 상품을 자동 생성하지 않고 실제 관측을 받은 슬롯만 갱신한다. 잘못된 선반에 놓인 상품도 관측대로 시각화하며 기존 `CanAcceptProduct()`와 AGV 적재 검사에는 영향을 주지 않는다.
4. Play(PIE)를 시작하고 Output Log에 `[WebSocket] Connected to server` 및 각 선반의 `Live inventory: waiting for server observations`가 표시되는지 확인한다. 중앙 서버 관제에서 카메라가 N02를 관측하고 재고가 최신 상태임을 확인한다.
5. 실제 N02 전역 슬롯 5를 비운 상태에서 선반과 슬롯 마커가 카메라에 보이도록 유지한다. 빈 슬롯 확인 후 Output Log의 `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=false`와 해당 Unreal 슬롯이 비어 있는지 확인한다.
6. 슬롯 5에 마커 30이 붙은 Milk 상품을 놓고 카메라의 안정적인 관측을 기다린다. Output Log에서 `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=true` 및 `[SHELF_MILK] Inventory updated: Slot=0, Type=3`을 확인한다. 슬롯 0에 Milk 상품 액터 한 개가 생성되는지 확인하고 같은 상태를 계속 관측해도 상품 수가 증가하지 않는지 확인한다.
7. 상품을 다시 제거하고 슬롯 마커를 계속 보여 준다. 최신 빈 슬롯 관측 및 `[SHELF_MILK] Inventory cleared: Slot=0`, `[Inventory] Applied: Shelf=SHELF_MILK, Slot=0, Occupied=false`를 확인한다. 슬롯의 상품 한 개가 사라져야 한다.
8. 재연결은 같은 PIE에서 화면을 유지하면서 WebSocket 연결을 끊고 다시 연결하거나 서버가 내려갔다 복구되는 조건에서 확인한다. 재연결 시 현재 확인된 재고 스냅샷을 다시 받으며 동일한 상품은 중복 생성하지 않는다. `Inventory Observation Received` 배열 또는 `HasReceivedInventoryObservation(0)`은 현재 연결에서 해당 슬롯의 유효한 메시지가 성공적으로 적용되었는지를 나타낸다. 연결이 끊어지면 수신 기록은 초기화하고 마지막 상품 모양은 유지한다.

카메라 미확인(`unknown`)이나 관측 기한 만료는 서버 관제에서 확인한다. `shelf.inventory`는 확인된 점유 상태만 전송하므로 화면에 처음부터 상품이 없거나 마지막으로 확인한 상품이 남아 있더라도, 그 모습만으로 실제 빈 슬롯이나 현재 재고를 판정할 수 없다. 카메라가 마커를 인식할 수 없어 미확인 상태인 경우에는 상품 제거로 판정하지 않는다.

검증 기록은 같은 시각의 실제 카메라 영상 또는 사진, 중앙 서버의 N02 슬롯 5 관측 상태, PIE 화면과 Output Log를 함께 저장한다. 빈 슬롯 → Milk 생성 → 다시 빈 슬롯의 세 상태 및 재연결 후 중복 상품 없음이 확인되어야 1단계 실물 시각화 검증을 통과한 것으로 기록한다. 서버의 WebSocket 프로브 성공은 통신 검증 결과이며 Unreal PIE 화면 및 실제 Pi 카메라까지의 검증은 각각 해당 장비에서 실행해 확인해야 한다.

## 선반 종류 및 재고 동기화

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
- 서버 연결 시 24개 슬롯 중 관측이 확인된 재고 동기화
- 이후 변경된 슬롯의 재고 상태를 WebSocket 메시지로 반영
- 기존 원호형 선반 모델 및 상품 방향 유지

고객 매대의 슬롯 순서는 0번 Milk, 1번 Tissue, 2번 Egg, 3번 Juice입니다. 실제 선반의 마커 ID·슬롯 번호·상품 종류 매핑은 팀 서버와 통일해야 합니다.

## 실시간 위험도 지도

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
    "battery_known": true,
    "position_valid": true,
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

`robot.action`은 중앙 서버에서 확인한 실물 작업 결과를 반영한다. 촬영용 관제 기본 설정에서는 실물 자동 배차가 비활성화되어 있다.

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

실물 관제에서는 24개 슬롯 중 확인된 슬롯만 전송하고, 이후에는 변경된 확인 상태를 갱신합니다. 카메라가 인식하지 못한 슬롯은 `occupied=false`로 전송하지 않으며 미확인 상태는 중앙 서버 관제에서 조회합니다.

집기·적재 성공 이벤트와 카메라 재고 변화가 서로 충돌하지 않도록 같은 작업에 대해서는 `robot.action`을 먼저 반영해야 합니다. 연결 복구로 같은 슬롯 변화가 이미 반영된 경우에도 상품은 중복 생성되지 않습니다. 카메라에 의한 독립적인 재고 변화는 `shelf.inventory`로 반영합니다.

실제 관측 상태와 검증된 작업 결과는 이 메시지 형식으로 전달된다. 연결 복구 시 서버 스냅샷에서 슬롯 재고와 운반 상태를 갱신한다.

### 위험도 메시지

중앙 서버에서 Unreal로 전달하는 `robot.risk` 메시지의 예시입니다. 좌표는 `warehouse_map.json`과 동일한 미터 단위를 사용합니다.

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

유효한 위치와 거리 측정이 함께 확인된 경우에만 중앙 서버가 이 메시지를 발행한다.

## 작업 로그와 검증

관제 서버와 같은 포트의 `/logs`가 작업 로그 화면에 연결된다. 로그 조회가 확인되면 AGV 필터, 작업 성공 이벤트 및 시간 표시를 대조한다.

실물 확인은 다음 수신 흐름을 기준으로 한다.

1. Pi MQTT 브로커, Jetson 카메라 및 ESP32 통신을 확인하고 `AGV.cmd`에서 실물 관제와 Unreal을 시작한다.
2. 연결 직후 측정된 실제 위치의 AGV만 표시되는지 확인한다. 두 번째 로봇의 장비 데이터가 없는 경우 두 번째 모델도 숨겨진다.
3. 위험도 지도에서 실제 거리·위치의 갱신을 확인한다. 미측정 구역은 회색이고 이전 유효 측정은 지도에 남는다.
4. 실제 카메라 관측에 따라 선반 상품이 생성·제거되고 동일 메시지를 반복 수신해도 중복 상품이 생기지 않는지 확인한다.
5. MQTT 또는 WebSocket이 단절되면 3D 위치가 숨겨지고 연결 이후 실제 위치를 다시 수신할 때만 표시되는지 확인한다.

## 개발 환경

- Unreal Engine 5.7, C++ / Blueprint
- Python / FastAPI 중앙 관제, MQTT / WebSocket / REST API
- Raspberry Pi, JETANK, ESP32, HC-SR04
- `Content/Data/warehouse_map.json` 창고 맵 및 Git LFS 에셋
