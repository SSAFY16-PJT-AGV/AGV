# 장비 없이 실물 관제 파이프라인 검증

라즈베리파이, JETANK, Unreal Editor 없이 `server.main:app`을 독립 실행한다.
가상 고정 카메라가 실제 ArUco 인식 결과를 MQTT로 전송하고 관제 서버의 자동
보충 계획, 슬롯·경로 예약, 주문 발행 및 완료 처리를 거친다. 가상 JETANK는
기존 `MqttLink`, `LinkController`, `Navigator`, `TaskExecutor`와 매트·창고
시뮬레이터를 사용한다. 실제 WebSocket 클라이언트가 Unreal과 동일한 메시지
규격으로 주행, 집기, 적재 및 재고 변경 순서를 검증한다.

## Windows에서 실행

AGV 저장소 루트에서 Python 3.12 가상환경을 준비한다. 이미 아래 의존성이
설치된 `.venv`가 있으면 설치 명령을 생략한다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server/requirements.txt numpy opencv-python-headless
.\.venv\Scripts\python.exe -m pip install --target .venv\broker-deps amqtt==0.11.3
```

aMQTT는 `websockets` 의존성 버전이 관제 서버와 다르므로 별도의 경로에 설치한다.

```powershell
.\start-live-demo.cmd
```

기본 시나리오는 N01 입고 슬롯 1의 우유를 N02 우유 보관 슬롯 5에 운반한다.
서버가 준비되면 [관제 화면](http://127.0.0.1:8788/control/)을 연다. 실행기는
20초 후 관측을 시작하며 성공 후 화면 확인을 위해 120초간 서버를 유지한다.
재고 관측 및 로봇은 실물과 별개인 루프백 브로커 및 새 SQLite DB를 사용한다.
실물 장비와 연결되거나 기존 `.env`의 브로커 정보를 사용하지 않는다.

| 시나리오 | 실행 옵션 | 물류 구간 |
|---|---|---|
| 우유 보충 (기본) | `--scenario warehouse-milk` | N01 슬롯 1 → N02 슬롯 5 |
| 휴지 보충 | `--scenario warehouse-sort` | N01 슬롯 2 → N03 슬롯 9 |
| 고객 매대 보충 | `--scenario customer-restock` | N02 슬롯 5 → N06 슬롯 21 |

직접 실행해 대기 시간이나 포트를 조정할 수 있다.

```powershell
.\.venv\Scripts\python.exe -m server.tools.live_pipeline_demo --scenario warehouse-milk --web-port 8788 --start-delay 20 --hold-seconds 120
```

실제 Mosquitto 실행 파일과 OpenSSL이 준비돼 있으면 TLS와 장비별 권한을 구성한
시험 브로커를 사용할 수 있다. `--broker-host`에 관제 PC의 실제 사설 IPv4를
지정하면 각 시험 프로세스가 해당 네트워크 주소로 MQTT 접속한다. 인증서와
시험 전용 계정은 새 임시 폴더에서 생성하고 검증이 끝나면 제거한다.

```powershell
.\.venv\Scripts\python.exe -m server.tools.live_pipeline_demo --scenario customer-restock `
  --mosquitto-exe 'C:\path\to\mosquitto.exe' --openssl-exe 'C:\path\to\openssl.exe' `
  --broker-host 192.168.0.11 --web-port 8788
```

이 경우 MQTT 통신은 실제 PC 네트워크 주소와 TLS·ACL을 사용하며 카메라·JETANK는
가상 장비다. 교육장의 실제 장비를 연결하려면 [Pi 없는 실물 연결](pi_free_field.md)을 활용한다.

성공 기준은 중앙 관제의 `completed`, 집기·적재 결과 각각 `done`, 출발 슬롯
`empty`, 도착 슬롯 `occupied`와 올바른 품목, 활성 경로와 슬롯 예약 각각 0건,
가상 창고 및 Unreal 메시지의 최종 재고 일치다. 우유 시나리오는 기존
`/ws/vision/n02`의 네 마커 상태 및 카메라 상품 수까지 검증한다.
`data/live-demo-날짜-시간/run.json`의 `passed: true`로 확인할 수 있다.

현장 구성과 같이 N02 고정 카메라 하나로 입고→보관→고객 매대까지 연속으로
실행하는 [자동 관측 및 연속 물류 검증](live_continuous_demo.md)도 준비돼 있다.

가상 카메라는 픽업 주문을 감지하면 송신을 중지한다. 고정된 초기 영상이
완료된 로봇 재고를 덮어쓰지 않도록 하는 시험 동작이다. 따라서 N02 카메라
상태가 이후 stale로 바뀌고 재고의 신선도 표시는 시간 제한에 따라 갱신된다.
최종 확인 결과는 `final-status.json`에 저장된다.

## Unreal 현장 확인

같은 PC의 Unreal 프로젝트에서 물류 WebSocket을
`ws://127.0.0.1:8788/ws/digital-twin`으로 연결하고 AGV 액터 ID를 `AGV_01`로
설정한다. `robot.state`, `robot.action`, `shelf.inventory` 수신기를 활성화한다.
관측 전용 `AGV_MAP_TRACKING=1` 모드는 이전 물류 소켓을 끌 수 있으므로
집기 및 적재 확인 시 물류 소켓이 연결되는지 대조한다.

기존 [로컬 인증 패치](unreal_local_auth.patch)가 적용된 팀 테스트 사본이
8000번 포트를 요구하는 경우에는 Unreal Editor와 관제 서버를 실행할
같은 PowerShell에서 매 시험마다 새 토큰을 생성한다.

```powershell
$env:AGV_TWIN_UNREAL_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
# 같은 셸에서 준비된 UE 프로젝트를 실행한 뒤 아래 명령을 수행한다.
.\.venv\Scripts\python.exe -m server.tools.live_pipeline_demo --scenario warehouse-milk --web-port 8000 --start-delay 60 --hold-seconds 120 --unreal-auth
```

이때 웹 화면은 `http://127.0.0.1:8000/control/`다. Unreal의 물류 소켓은
`ws://127.0.0.1:8000/ws/digital-twin`을 사용한다. Origin을 보내는 클라이언트는
`Origin: http://127.0.0.1`과 `X-AGV-Twin-Token` 헤더를 함께 전달해야 한다.
토큰 값은 파일이나 로그에 저장하지 않는다. 물류 작업이 시작되기 전에 Unreal
소켓이 연결돼야 두 액션을 모두 화면에서 확인할 수 있다.

## 기록

- `run.json` 전체 판정, 재고·작업 결과 및 메시지 카운트
- `status-timeline.jsonl`, `final-status.json`, `control-status.json` 관제 상태
- `camera.log`, `legacy-vision.json` 실제 마커 분류 및 관측 WebSocket 확인
- `robot/mqtt.jsonl`, `robot/events.jsonl`, `robot/result.json`, `robot/world.json` 로봇 메시지, 가상 주행 및 창고 상태
- `twin.json` Unreal 규격 WebSocket 수신 검증

2026-12-22 검증에서는 휴지 N01→N03와 우유 N01→N02 시나리오가 모두
완료됐다. 우유 시나리오는 8000번 포트에서 Unreal Origin/토큰 헤더를 적용한
웹소켓으로도 한 번 더 완료됐다.

초기 고객 매대 N02→N06 시험에서 확인한 J07 역방향 분기 및 목적지 선반 진입
문제를 수정했다. 이후 실제 Mosquitto TLS 브로커를 PC의 LAN IP에 실행하고
N02 슬롯 5→N06 슬롯 21을 완료했다. 30개 선반 간 서버 계산 경로의 가상 주행과
가상 카메라·팔을 이용한 30개 집기/적재 시나리오도 통과했다.
실물 카메라 보정, 실물 팔 구동, 실제 Unreal 3D 표시 및 물리 주행은 현장 장비
준비 후 검증한다.
