# 실물 카메라·관제·자동 보충 통합

기존 `feature/control-dashboard`에서 실제 비전 재고, 실물 주문 전송, 작업
결과 및 트윈 표시를 하나의 `server.main:app` 수명주기에 연결한다.

| 입력 | 기존/추가 서버 기능 | 출력 |
|---|---|---|
| Pi ArUco, `vision/shelf/N02` | 실물 SQLite 재고와 24칸 상태 | 재고 부족 및 슬롯 예약 |
| 실제 로봇 state/conn | 기존 방향 기반 경로 계산, 전체 경로 예약 및 AllocationStore의 주문 장부 | `agv/physical-*/order` |
| 실제 rear_clear/task/shelf | 실물 작업·구간 완료 검증 | 다음 주문, 재고 및 Unreal 갱신 |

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
