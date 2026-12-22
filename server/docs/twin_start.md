# AGV 서버와 Unreal 실행 안내 · 2026-12-22

**먼저 확인할 장면은 입고대 → 우유 보관대 → 고객 매대입니다.** 관제 웹에서 수량과 목표를 관리합니다. 카메라와 로봇이 MQTT로 서버와 통신하고, Unreal은 서버의 WebSocket으로 상태와 재고를 받아 표시합니다. 작업 내역은 같은 서버의 HTTP `/logs`에서 조회합니다.

## 1. 팀원 노트북 준비

Windows x64, Python 3.12와 `py` 실행기, Unreal Engine 5.7, Visual Studio 2022의 C++ 게임 개발 도구를 준비합니다. 팀 프로젝트의 `.vsconfig`에는 MSVC v143 14.44와 Windows SDK 22621이 있습니다. 초기 Python 패키지 설치에는 인터넷이 필요합니다.

**ZIP으로 받았다면** 전체를 `C:\AGV-SW-FINAL`처럼 짧은 경로에 풀고 폴더 구조를 유지합니다. `01-SETUP.cmd`를 한 번 실행합니다. 설치 성공 후 `02-MQTT-DEMO.cmd`를 실행하면 됩니다. 아래 Git 다운로드는 건너뜁니다. Jetson 주문 수신만 점검하려면 `AGV-Server\server\docs\jetson_order_check.md`의 Python 전용 설치로 충분합니다.

**Git으로 받는다면** Git LFS를 설치하고 새 폴더의 PowerShell에서 실행합니다. 서버와 트윈을 각각 한 번씩 받습니다. 세 번째 저장소는 팀 원본의 AGV 2대 시연을 할 때만 필요합니다.

```powershell
git lfs install
$repo = 'https://github.com/SSAFY16-PJT-AGV/AGV.git'
git clone --depth 1 -b feature/live-inventory-control $repo AGV-Server
git clone --depth 1 -b feature/live-inventory-twin $repo AGV-Twin
git -C AGV-Twin lfs pull
git clone --depth 1 -b feature/server-logistics-and-logging $repo AGV-Logistics
Set-Location AGV-Server
.\setup-live-twin.cmd
.\start-live-unreal.cmd --mode demo
```

설치기와 실행기는 기존 런처의 `C:\Program Files\Epic Games\UE_5.7`과 에픽 프리뷰의 `%USERPROFILE%\Epic Games\UE_5.7`을 자동으로 확인합니다. 다른 위치에 설치했다면 같은 PowerShell에서 `$env:AGV_UE_ROOT = 'D:\Epic Games\UE_5.7'`처럼 실제 경로를 먼저 지정합니다. 에픽에서 다운로드와 검증이 모두 끝나면 해당 창에서 설치·실행 명령을 사용합니다. 설치기는 맵과 외부 액터를 검사하고 Python 환경을 준비한 뒤 `agvSimulationEditor Win64 Development`를 빌드합니다.

## 2. 실행할 모드 한 가지 선택

| ZIP 실행 파일 | AGV-Server 폴더에서 실행 | 확인 범위 |
|---|---|---|
| 02-MQTT-DEMO.cmd | `.\start-live-unreal.cmd --mode demo` | 격리 MQTT, 중앙 관제, 가상 카메라·로봇 1대, SQLite, Unreal |
| 03-TEAM-DEMO.cmd | `.\start-live-unreal.cmd --mode logistics` | 팀 원본의 가상 AGV 2대 시나리오, HTTP 로그와 WebSocket. Pi와 MQTT는 사용하지 않음 |
| 04-PI-MONITOR.cmd | `.\start-live-unreal.cmd --mode pi` | Pi SSH, 실제 MQTT 관측, 웹과 Unreal. 로봇 미등록, 배차 꺼짐 |

실행기가 서버를 시작하고 [Unreal의 게임 실행 옵션](https://dev.epicgames.com/documentation/unreal-engine/running-unreal-engine)으로 `/Game/AGV/NewMap`을 엽니다. 프로젝트 파일을 직접 열면 서버와 연결 설정은 자동으로 시작되지 않습니다. 실행 중 콘솔을 유지합니다. 시연은 게임 창을 닫아 끝내고, Pi 모드는 콘솔에서도 Ctrl+C로 관제와 SSH를 종료합니다.

- **MQTT 시연**은 [관제 웹](http://127.0.0.1:8788/control/)을 열고 트윈 접속 수가 증가하는지 확인합니다. 외부 트윈 접속을 최대 15분 기다린 뒤 가상 장비가 출발합니다. 서버 검증용 소켓도 연결되므로 접속 수가 둘 이상일 수 있습니다. 초기 셰이더 준비가 길면 창을 유지합니다.
- **성공 기준**은 AGV_01의 N01 집기 → N02 적재 → N02 집기 → N06 적재입니다. 관제에서 완료 작업 2건을 확인하고 [작업 로그](http://127.0.0.1:8788/logs?after_id=0&limit=200)의 집기·적재 성공 4건 및 3D 장면을 대조합니다. `data/live-continuous-날짜-시간/run.json`에 서버 검증 결과가 남습니다. 이 시연은 고정 시나리오라 웹의 수량 입력을 숨깁니다.
- **팀 원본 시연**은 가상 AGV 2대와 초기 상품 16개를 사용합니다. 웹 관제는 제공하지 않습니다. WebSocket 연결 한 개만 허용하므로 다른 수신기를 먼저 연결하지 않습니다.
- **포트 충돌** 시 demo 또는 logistics에 `--web-port 18888`을 추가합니다. 웹 주소도 같은 포트로 바뀝니다. 기본 WebSocket은 `ws://127.0.0.1:8788/ws/digital-twin`입니다.

## 3. 실물 카메라와 기존 관제

Pi와 직접 연결하는 노트북에서는 `AGV-Server\.env.pi`를 새로 작성합니다. 아래 예시를 실제 사용자와 호스트로 바꿉니다. Pi의 MQTT 브로커와 카메라 발행기가 먼저 실행돼야 합니다. 로컬 8788과 11883을 비워 두고 Pi 모드를 실행합니다. SSH 지문을 대조한 뒤 로그인합니다. 인증 정보와 데이터베이스는 배포본에 들어 있지 않습니다.

```dotenv
PI_SSH_TARGET=user@pi-host
PI_MQTT_PORT=1883
```

상품에만 마커가 붙은 연습 환경에서는 기존 Pi 카메라가 실행 중인지 먼저 확인합니다. 이미 송신 중이면 관제만 연결합니다. 송신기가 꺼져 있다면 `AGV-Server\start-pi-count-camera.cmd`를 한 번 실행하고 창을 유지합니다. 상품 30~33번의 검출 수만 초당 한 번 SQLite의 `live_practice_samples`에 저장합니다. 관제에서 연습용 카메라로 확인하며, 선반 점유와 트윈의 실제 재고는 바뀌지 않습니다. 선반 보정은 배포본의 `AGV-Field\README.md`와 `output\pdf\AGV-ArUco-A4.pdf`를 참고하세요.

이미 관제 서버가 있다면 해당 PC 또는 그 서버로 SSH 포워딩한 노트북에서 아래처럼 트윈만 연결합니다. `.env.twin`에는 서버와 같은 `AGV_TWIN_UNREAL_TOKEN` 및 서버가 요구하는 경우 `AGV_OBSERVATION_API_TOKEN`을 둡니다. 포트는 로컬에서 관제에 접속하는 포트로 바꿉니다. 다른 PC의 127.0.0.1 주소는 이 노트북에서 직접 접속할 수 없습니다.

```powershell
.\start-live-unreal.cmd --mode connect --play --show-observations --web-port 8788 --settings .env.twin
```

Windows에서 `--mode pi`와 위의 `--show-observations` 연결은 팀 관제의 `/control/status`를 1초마다 읽습니다. Unreal 왼쪽 아래의 `Practice tags only`는 우유·휴지·계란·주스의 마커 검출 수입니다. 3초 이상 지난 값을 숨깁니다. `Last check`는 Jetson의 마지막 진단 수신 시각과 주문 칸 번호입니다. 60초가 지나면 `Past check`로 표시합니다. 이 두 줄은 선반 재고와 로봇 위치, 운반 성공 로그에 영향을 주지 않습니다. 데모 모드에서는 이 표시를 끕니다.

## 4. Jetson 주문 수신 점검 · 비구동

1. `AGV-Server\.env.pi`에 `JETSON_01_SSH_TARGET=user@jetson-host`를 실제 계정과 주소로 추가합니다. 최초 한 번은 Windows OpenSSH에서 [Jetson 점검 안내](jetson_order_check.md)에 따라 호스트 지문을 대조하고 등록합니다.
2. ZIP의 **`05-JETSON-CHECK.cmd`** 또는 `AGV-Server`의 `.\start-jetson-check.cmd`를 별도 창에서 실행합니다. 기본 우유 주문의 집기(N02 ID 5), 적재(N06 ID 21) 순으로 `수신 대조 OK` 두 번과 `주문 2건 해석 일치`를 확인합니다.
3. Pi 관측 모드가 같은 폴더에서 실행 중이면 [관제 웹](http://127.0.0.1:8788/control/)의 **Jetson 주문 수신 점검**에도 마지막 시각과 두 건이 표시됩니다. 독립 점검은 Pi와 Unreal 없이도 실행됩니다. 점검 후 진단 연결이 닫히며 로봇 주행·팔 구동·장부 변경은 없습니다.

## 5. 관제에서 수량 확인

1. [관제 웹](http://127.0.0.1:8788/control/)에서 N02~N05의 줄별 전체 수량을 입력하고 N06의 보충할 고객 칸을 선택합니다. N06은 우유·휴지·계란·주스 각 한 칸에 한 개씩입니다.
2. 관제탑 1은 고객 칸 N06, 관제탑 2는 보관대 N02~N05를 보정해 `vision/shelf/{선반ID}`로 보냅니다. 연습용 `vision/markers/N02`는 SQLite의 `live_practice_samples`에 기록하며 선반과 분리합니다. 보정 전 트윈의 재고가 비어 있거나 미확인으로 남을 수 있습니다.
3. 앞뒤로 우유가 5개면 첫 등록은 5개입니다. 신뢰할 수 있는 집기 결과가 도착하면 잔량 4개로 차감합니다. 같은 마커가 계속 보여도 반복 차감되지 않습니다. 손으로 수량을 바꾼 경우 웹에서 해당 줄을 다시 맞춥니다.
4. 피킹 직후 다음 물품이 즉시 밀려오면 카메라가 빈칸을 확인하기 어렵습니다. 다음 물품을 잠시 멈추거나 별도 센서로 확인해야 합니다. 실물 로봇 배차에는 작업용 그리퍼 코드와 현장 보정이 추가로 필요합니다.

[실물 재고와 FIFO 절차](https://github.com/SSAFY16-PJT-AGV/AGV/blob/feature/live-inventory-control/server/docs/live_replenishment.md) · [검토한 팀 브랜치 27개](https://github.com/SSAFY16-PJT-AGV/AGV/blob/feature/live-inventory-control/server/docs/branch_review_20261222.md)

## 검증 범위

개발자가 웹 테스트까지 다시 돌릴 때만 `AGV-Server`에서 `.\.venv\Scripts\python.exe -m pip install httpx==0.29.0`으로 테스트 클라이언트 의존성을 추가합니다. 관제와 시연은 설치기의 기본 환경에서 실행합니다.

실제 Pi 카메라의 연습 관측 → MQTT → 관제 → SQLite 저장을 확인했습니다. 실제 Jetson에서는 진단 MQTT 주문 2건의 수신과 해석을 확인했습니다. 격리 MQTT 시연은 가상 장비와 외부 인증 WebSocket 클라이언트로 운반 2건, 집기·적재 4회, 증분 로그 18건을 검증했습니다. 팀 원본 2대 시연도 외부 클라이언트로 집기 8회, 적재 8회와 복귀를 확인했습니다. 통합 변경 후 UE 5.7 전체 빌드와 3D 동작은 엔진이 설치된 노트북에서 확인해야 합니다.
