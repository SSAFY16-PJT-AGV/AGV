# Pi 없이 실제 장비 통신을 준비하기

현장 PC에서 관제 서버를 직접 실행하고 실제 JETANK, USB 선반 카메라 및
Unreal을 연결할 수 있다. Pi가 사용 가능하면 기존 Pi 카메라와 브로커 운용
절차를 그대로 사용할 수 있다.

## 1. MQTT 브로커 선택

교육장에 이미 사용 중인 MQTT 브로커가 있으면 해당 IP, 포트 및 팀에서 받은
장비별 인증 정보를 사용한다. [관제 서버 직접 접속](#2-관제-서버)을 진행한다.

Pi 없이 새 브로커가 필요한 경우에는 관제 PC에서 [Eclipse Mosquitto](https://mosquitto.org/download/)와
OpenSSL 1.1.1 이상 실행 파일을 준비한다. Mosquitto의 Windows 설정 경로는
ASCII 문자의 쓰기 가능한 디렉터리를 사용한다. `ipconfig`로 실제 JETANK가 연결할 수 있는
교육장 네트워크의 PC IPv4 주소를 확인한다. 예시 `192.168.0.11`은 테스트 주소이며
현장 주소에 맞춰 입력한다.

실물 첫 시연에서 차량 한 대와 N02 카메라 하나를 사용할 수 있는
[예시 설정](../examples/live_replenishment_one_robot.json)은 `dispatch_enabled=false`로 제공하며
초기 위치는 N07 분홍 패치 직전의 E11 정방향 진입을 전제로 한다. D07은 이후
주차에 사용하는 스퍼다. 현재 실물 serve 실행기는 스퍼 끝 D07에 정지한 상태로
초기화하는 경로가 없으므로 최초 자세를 현장에서 N07 진입 방향에 맞춘다.
실제 로봇의 시작 노드, 진입
간선, MQTT ID 및 카메라 ID를 대조한다. 현장용 사본을 만들면 현재 파일의
상대 경로를 사본 위치에 맞춰 수정한다.

```powershell
$live = Get-Content server/examples/live_replenishment_one_robot.json -Raw | ConvertFrom-Json
$live.map_file = (Resolve-Path maps/mat_ssafy_v3.json).Path
$live.route_database = 'field-routes.sqlite3'
$live.inventory_database = 'field-inventory.sqlite3'
New-Item -ItemType Directory -Force data
$live | ConvertTo-Json -Depth 10 | Set-Content -Encoding utf8 data/field-live.json
```

실물 설정과 주소가 준비되면 아래와 같이 PC에서 MQTT TLS 브로커를 실행한다.
`--mosquitto-exe`, `--openssl-exe`는 각각 준비한 실행 파일 경로로 지정한다.

```powershell
.\start-field-broker.cmd --host 192.168.0.11 --port 8883 `
  --config data/field-live.json --out data/field-broker `
  --mosquitto-exe 'C:\path\to\mosquitto.exe' `
  --openssl-exe 'C:\path\to\openssl.exe'
```

실행기는 새 디렉터리에 TLS 인증서와 장비별 ACL, 인증 정보, 접속 설정 파일을
생성한다. `data/field-broker/manifest.json`에 장비와 설정 파일의 대응 관계가
있다. 생성된 계정은 관제만 주문을 발행하고, 각 로봇은 자신의 주문을 구독하며
각 카메라는 담당 선반을 발행하도록 제한된다. 인증 정보와 브로커 개인키는
Git에서 제외되는 `data` 폴더에 보관한다. 각 장비에는 자신의 설정 파일과
공개 인증서 `broker.crt`만 전달한다.

생성한 브로커를 같은 주소·포트에서 재시작하려면 준비된 `mosquitto.exe`에
`-c data/field-broker/mosquitto.conf`를 지정한다. PC IP가 바뀌면 새 디렉터리에
현장용 인증서와 설정을 다시 생성하고 장비의 연결 정보를 갱신한다.

## 2. 관제 서버

브로커가 실행 중인 새 PowerShell에서 실제 관제 서버를 연결한다.

```powershell
.\start-direct-control.cmd --settings data/field-broker/.env.controller --web-port 8788
```

기존 교육장 브로커를 쓰는 경우 `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`,
`MQTT_PASSWORD`, `MQTT_TLS_CA`를 환경변수 또는 별도 설정 파일로 지정한다.
실물 설정 경로도 지정한다. 인증 설정이 있는 MQTT는 검증된 CA를 사용한다.

| 계정 | 발행 허용 | 구독 허용 |
|---|---|---|
| 관제 | 등록 로봇의 `agv/{id}/order` | `agv/+/state`, `agv/+/conn`, 등록 로봇의 `event`, `task`, `shelf`, 등록 선반 `vision/shelf/{shelf}`, `vision/markers/N02` |
| 각 로봇 | 자신의 `agv/{id}/state`, `conn`, `event`, `task`, `shelf` | 자신의 `agv/{id}/order` |
| 각 카메라 | 담당 `vision/shelf/{shelf}`, N02 카메라의 `vision/markers/N02` | 카메라 역할에 필요한 별도 구독 없음 |

기존 모터 주행 위주 ACL을 사용하는 경우 로봇의 실제 집기·적재와 관측 결과를 위한
`task`, `shelf` 발행 권한 및 카메라의 선반 관측 권한을 확인한다. 기존 오프라인
로봇 ACL 검토기에 `--live-inventory` 옵션을 지정하면 해당 실물 계약과 비교한다.

```powershell
.\start-direct-control.cmd --mqtt-host '실제-브로커-IP' --mqtt-port 8883 --config data/field-live.json
```

[관제 웹](http://127.0.0.1:8788/control/) 및 `/live/status`에서 MQTT 연결과
구독, 실제 로봇 상태, 재고를 확인한다. 웹과 WebSocket은 관제 PC의 루프백을
사용하며, JETANK와 카메라는 지정한 MQTT 브로커 주소에서 접속한다.

## 3. USB 웹캠 (Windows PC)

C270 등 USB 웹캠을 PC에 연결하고 선반에 고정한다. Windows에서 해당 USB 카메라의
OpenCV 인덱스를 확인해 명시한다. 예시는 인덱스 1을 사용한다. [기존 선반 보정 절차](../../vision/README.md)에
따라 알려진 빈 선반 이미지와 슬롯 ROI·카메라 ID를 준비한다.

```powershell
New-Item -ItemType Directory -Force data/n02-calibration
.\.venv\Scripts\python.exe -m vision.n02_camera --camera-index 1 --reference-out data/n02-calibration/empty.png
```

카메라 보정 JSON에 기록한 `camera_id`는 실제 관제 설정과 일치해야 한다.
N02의 계정은 앞서 만든 `manifest.json`에서 확인한다. 다른 Windows 캡처 백엔드가
필요하면 `--windows-backend msmf`를 지정할 수 있다.

```powershell
.\.venv\Scripts\python.exe -m vision.n02_camera --start --camera-index 1 `
  --inventory-config data/n02-calibration/n02.json `
  --mqtt-settings data/field-broker/.env.camera-1
```

실제 USB 영상의 마커와 배경을 인식해 기존 `vision/markers/N02` 및
`vision/shelf/N02`를 전송한다. 카메라 프로세스 종료 시 미확인 재고와 오프라인
마커 관측을 전송한다. 선반을 이동하거나 카메라 해상도가 바뀌면 보정한다.

## 4. JETANK 및 Unreal

JETANK에서 최신 관제 통합 브랜치의 팀 로봇 코드와 실제 구동기 설정을 준비한다.
자신의 `.env.robot-*` 설정 파일과 공개 `broker.crt`를 전달받아 해당 파일에서
`MQTT_TLS_CA` 경로를 실제 인증서 위치로 맞춘다. 현장 로봇의 `MQTT_HOST`는
관제 PC의 브로커 주소다. Pi, Jetson 및 관제 PC의 OS 시간을 동기화한다.
실물 팔의 `grip(cmd)` 구현과 캘리브레이션이 필요하며, 관제에서 확인되는
`task_capabilities.pick_place`가 true인 상태에서만 집기·적재를 배정한다.

Jetson의 AGV 저장소에서 설정 파일과 인증서를 준비하고 다음 조회 절차를 진행한다.
아래 `~/agv-field`는 실제 전달 경로에 맞춘다.

```bash
set -a
. ~/agv-field/.env.robot-1
set +a
export MQTT_TLS_CA="$HOME/agv-field/broker.crt"
python3 -m agv.tools.robotcfg show --robot physical-1
date -u
python3 - <<'PY'
import os, socket, ssl
host = os.environ['MQTT_HOST']
context = ssl.create_default_context(cafile=os.environ['MQTT_TLS_CA'])
with socket.create_connection((host, int(os.environ['MQTT_PORT'])), timeout=5) as sock:
    with context.wrap_socket(sock, server_hostname=host):
        print('MQTT TLS connection OK')
PY
```

팀 Jetson Python 3.6 환경에는 `paho-mqtt<2`를 사용한다. 실제 팔의 드라이버·보정
현황은 [실물 시험 절차 11절](../../agv/FIELD_TEST.md)을 참고한다. 현장 담당자가
초기 자세와 장비 상태를 확인하고 시험 주행을 시작할 때 팀 serve 모드를 실행한다.

```bash
python3 -m agv.explore --robot physical-1 --mode serve --map maps/mat_ssafy_v3.json --start N07 --tasks --enable-motors
```

Unreal은 [feature/live-replenishment-twin](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/live-replenishment-twin)
브랜치를 Git LFS로 받아 UE 5.7에서 빌드한다. 관제 PC에 설치된 Unreal Editor 및
실제 팀 프로젝트 경로를 사용한다.

```powershell
.\start-live-unreal.cmd --editor 'C:\path\to\UnrealEditor.exe' `
  --project 'C:\path\to\agvSimulation.uproject' `
  --settings data/field-broker/.env.controller --web-port 8788
```

실행기는 관제와 같은 Unreal 인증 정보 및 `ws://127.0.0.1:8788/ws/digital-twin`
주소만 UE 환경으로 전달한다. 새 네이티브 수신기를 사용하는 액터의 AGV ID가
`AGV_01`(또는 설정한 매핑)이고 External 이동 모드인지 확인한다. 작업을 시작하기
전에 팀 레벨을 열고 Play를 누른다. WebSocket 액터의 `bConnectOnBeginPlay`와
관제 화면의 네이티브 트윈 소켓 접속 수를 확인한다. 기존 브로커를 사용하는
경우에도 관제와 Unreal 실행 환경에 동일한 `AGV_TWIN_UNREAL_TOKEN`을 설정할 수 있다.
UE 빌드와 실제
3D 집기·적재 표시 검증은 현장 장비에서 수행한다.

Unreal이 별도 PC에 있다면 관제 PC에 접근 가능한 SSH 서버가 준비된 경우
Unreal PC에서 다음과 같이 로컬 포워딩을 열고 같은 Unreal 실행 주소를 사용한다.
실제 SSH 계정과 서버 주소에 맞추며 팀에서 확인한 호스트 키로 접속한다.

```powershell
ssh -N -L 127.0.0.1:8788:127.0.0.1:8788 user@control-pc
```

관제 설정의 Unreal 인증 토큰을 Unreal PC 실행 환경에 전달해야 한다. 이
경로는 현장에서 SSH 연결 및 네이티브 트윈 수신을 함께 확인한다.

## 5. 검증 순서

1. 관제와 실제 장비의 상태·재고 수신을 먼저 확인한다. 카메라 재고는 실제 선반과
   일치해야 하며, 로봇의 보고 위치·진입 간선·맵 ID는 실제 배치와 맞춰야 한다.
2. 팔 담당자의 실제 동작 및 안전한 이동 구역을 확인한다. 테스트는 한 대부터 진행한다.
   확인 완료 후에 `data/field-live.json`의 `dispatch_enabled`를 `true`로 설정하고 관제를 다시 시작한다.
3. N01에서 우유를 집어 N02로 분류한 뒤 비어 있는 N06 고객 슬롯을 채우는 순서를
   확인한다. 집기/적재 결과, 서버 재고, Unreal 재고 및 로봇 이동을 대조한다.
4. `unknown` 작업은 원인과 물리 상태를 확인한다. 열린 경로와 슬롯 예약을 유지하는
   관제 동작은 작업 결과가 불명인 상태에서의 추가 이동을 제한한다. 실제 JETANK의
   `link_lost` 정지 래치는 MQTT 연결 복구 후에도 남고, 새 로봇 세션이 기존 주차
   기록과 다르면 관제도 새 배차를 보류한다. 장비와 저널의 동일 작업·위치를 현장에서
   확인하고 다시 연결하는 절차가 필요하다. 실행 중인 로컬 팔 동작은 기존
   `ThreadedArm`의 중단 인터페이스가 없어 통신 단절 후 완료될 수 있다. 팔 및
   운반 물품을 현장에서 확인하고 불명 작업 기록을 보존한다.

실물 장비 준비 전에는 [장비 없는 통합 검증](live_pipeline_demo.md)을 사용해 동일한
관제 코드 및 MQTT·WebSocket을 시험할 수 있다. TLS Mosquitto 옵션은 실제 네트워크
인터페이스에 별도의 시험용 브로커를 생성하고 가상 장비들을 연결한다.
N02 카메라 한 대만 있는 구성의 자동 관측과 두 연속 작업은 [연속 물류 검증](live_continuous_demo.md)으로 재현할 수 있다.
