# 스마트 마트 관제실

## Pi의 로컬 Mosquitto 관측

Jetson 위치와 선반 카메라를 함께 보려면 [JETANK 위치와 Unreal 연결](map_tracking.md)을 참고한다.

선반 마커를 표시하려면 [N02 카메라 송신 및 Unreal 표시](n02_vision.md)를 참고한다.

Windows에서 `start-pi-control.cmd`를 실행한다. 이미 실행한 가상 주문 시연과 동시에 사용할 수 있다.
이 실행기는 저장소 루트의 Git 제외 파일 `.env.pi`에서 `PI_SSH_TARGET`(사용자@호스트)과 `PI_MQTT_PORT`(Pi의 브로커 포트)를 읽는다.
SSH 비밀번호를 파일이나 채팅에 적지 않는다.

1. 최초 접속 시 기존에 확인해 둔 MobaXterm의 Pi 세션에서 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`를 실행한다. ED25519 지문이 Windows SSH 창과 같을 때만 새 창에 `yes`를 입력한다. 다르거나 확인할 수 없으면 Ctrl+C로 중단한다.
2. SSH에서 비밀번호를 요구하면 그 창에 입력한다. Windows OpenSSH와 MobaXterm은 별도 세션이다. 시간 초과 시 실행기를 다시 연다.
3. [Pi 관제 웹](http://127.0.0.1:8788/control/)에서 **MQTT 브로커 · 구독 중**을 확인한다. 창은 계속 열어 둔다. Ctrl+C로 이 연결과 관제 서버를 종료할 수 있다.
4. [수신 진단](http://127.0.0.1:8788/robots/diagnostics)의 `ready`가 참이면 구독이 승인됐다. `robots`가 비어 있으면 구독한 토픽에서 상태나 연결 보고를 아직 받지 못했다. 별도 Jetson이 있다면 그 장비도 같은 브로커로 상태를 발행해야 한다. Windows의 터널은 다른 장비에 공유되지 않는다.

터널은 Windows의 127.0.0.1:11883에서 Pi의 127.0.0.1로 전달한다. 브로커의 리스너와 방화벽을 변경하지 않는다.
관제 프로세스는 `agv/+/state`, `agv/+/conn`, `vision/markers/N02`, `vision/jetson/+/patch`를 구독하고 명령은 발행하지 않는다.
터널 자체는 MQTT 접근 권한을 제한하지 않으므로 사용이 끝나면 종료한다.
기존 `.env`의 MQTT 인증 정보와 시뮬레이션 설정은 가져오지 않는다. 브로커에 별도 인증이 필요하면 인증 정책을 먼저 확인한다.
실물 로봇의 웹 상태 관측과 실물 좌표의 Unreal 표시, 배차는 별개다.

## 로컬 시연

아래 안내에 따라 Windows 가상환경에 서버와 격리 브로커를 준비한다.
8787 포트가 비어 있을 때 저장소 루트의 `start-control.cmd`를 실행한다.
[관제실](http://127.0.0.1:8787/control/)에서 **가상 주문 열기**를 누르고 상품을 선택한 뒤 주문한다.
두 탭을 함께 열면 집기와 적재 결과, MQTT 상태 변화를 대조할 수 있다.
종료할 때는 실행 창에서 Ctrl+C를 누른다. 매번 새 합성 세계가 시작되고 이전 시연 DB는 .venv 아래에 남는다.

새 PC에서는 Python 3.12 가상환경을 만들고 저장소 루트에서 다음을 실행한다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server/requirements.txt
.\.venv\Scripts\python.exe -m pip install --target .venv/broker-deps amqtt==0.11.3
.\start-control.cmd
```

## 통신 및 범위

- 서버의 MQTT 구독 결과를 웹은 400ms마다 GET /control/status로 읽는다. GET /control/map은 창고 노드와 간선을 제공한다. 두 API 모두 /robots의 루프백 및 선택적 토큰 검사를 사용한다.
- 최근 1초 이내에 수신한 비보존 상태만 사용한다. 통신 지연 또는 연결 해제 시 위치를 숨긴다. 배터리는 0~1 범위일 때만 퍼센트로 표시한다.
- 서버는 /ws/digital-twin으로 robot.state를 전송한다. 웹도 서버의 같은 변환 함수를 쓴다. 좌표는 m 단위다. WebSocket 연결 수는 클라이언트 개수이며 Unreal의 동작 성공을 뜻하지 않는다.
- 합성 모드에서는 서버 내부에서 집기와 적재를 처리한다. WebSocket 연결 대기 상태에서도 가상 주문이 가능하다. 관제실은 실물 명령을 발행하지 않는다.
- 일반 server.main:app에서는 /control/로 관측한다. AGV_TWIN_ROBOT_MAP에서 허용된 가상 ID와 검증된 좌표만 지도에 표시된다. 실제 맵과의 대응을 확인하기 전에는 실물 좌표를 대입하지 않는다.

## Unreal 연동

[feature/control-twin](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/control-twin)은 팀의 `feature/digital-twin` 커밋 `45c8797`에 [서버 가이드](../README.md)의 기본 연동 패치 6개를 적용한 브랜치다. 이 브랜치에서는 해당 패치를 다시 적용하지 않는다.
UE 5.7 환경에서 Git LFS 에셋을 받고 프로젝트를 빌드한 뒤 아래 명령을 AGV 루트에서 실행한다.
실제 Unreal 모드에는 로컬 8000 포트가 필요하다. 합성 모드의 8787은 별도 포트다.

```powershell
git -C ../AGV-Twin lfs pull
$editor = 'C:\Program Files\Epic Games\UE_5.7\Engine\Binaries\Win64\UnrealEditor.exe'
.\.venv\Scripts\python.exe -m server.tools.order_demo --map ../AGV-Twin/Content/Data/warehouse_map.json --editor $editor --project ../AGV-Twin/agvSimulation.uproject
```

실행기가 Unreal과 서버에 같은 일회성 인증 값을 전달한다. NewMap에서 플레이하고 http://127.0.0.1:8000/control/ 및 /order-demo/를 확인한다.
팀 트윈 버전의 선반 배치와 픽업 좌표, 액터 ID, 집기·적재 응답은 실제 에디터에서 확인해야 한다.
