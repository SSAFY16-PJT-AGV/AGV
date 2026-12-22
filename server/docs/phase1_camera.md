# 1단계 · Pi 웹캠 선반 인식과 Unreal 재고 동기화

오전 첫 시험은 N02 카메라 한 대의 관측으로 실제 관제 서버와 Unreal 재고를
갱신한다. [전용 설정](../examples/live_camera_phase1.json)은 로봇 등록 0대,
자동 배차 및 자동 관측 비활성화 상태이며 별도 SQLite 장부를 사용한다.

검증 경로는 Pi C270 웹캠 → ArUco 슬롯 판정 → MQTT
`vision/shelf/N02` → 기존 `server.main:app` → `/ws/digital-twin`이다.

## 1. Pi 연결 및 카메라 보정

Windows 저장소 루트의 `.env.pi`를 확인한다. 기존 MobaXterm 로그인 정보에
맞게 사용자 이름과 IP를 수정한다. Pi 로컬 Mosquitto 포트와 설정 파일의
절대 경로를 확인한다.

```dotenv
PI_SSH_TARGET=pi@pi.example.invalid
PI_MQTT_PORT=1883
PI_INVENTORY_CONFIG=/home/pi/agv-calibration/n02.json
AGV_LIVE_CONFIG=server/examples/live_camera_phase1.json
```

`start-phase1-control.cmd`는 1단계 설정을 직접 사용한다. Unreal과 관제에서
같은 `AGV_TWIN_UNREAL_TOKEN`을 사용한다. 준비된 `.env.pi`에 있는 토큰을
사용하면 된다. 비밀번호와 토큰은 화면 공유 및 Git에 올리지 않는다.
USB 카메라가 여러 대이면 Pi에서 장치를 확인한 뒤 같은 파일에
`PI_CAMERA_DEVICE=/dev/video0`과 같이 실제 장치 경로를 지정한다.

같은 카메라를 여는 기존 프로그램을 종료하고, N02 선반 4칸을 모두 비운다.
칸 마커 5, 6, 7, 8을 각각 한 번씩 충분한 크기로 보이게 배치하고, 실제 빈
배경에 구분 가능한 무늬가 보이게 한다. 카메라의 위치·해상도·조명은 이후
관측에서도 유지한다.

Pi SSH 터미널에서 `mkdir -p /home/pi/agv-calibration`을 실행하고 PC에서
아래 명령으로 실제 참조 사진을 촬영한다. SSH 장비 지문은 기존에 알고 있는
값과 대조한다. Windows OpenSSH의 등록 정보는 MobaXterm과 별개이므로, 아래
참조 촬영 전에 Windows PowerShell에서 실제 주소로 `ssh pi@pi.example.invalid`를
실행하여 등록된 지문과 로그인 가능 여부를 확인하고 Pi 셸을 종료한다.

```powershell
New-Item -ItemType Directory -Force data/n02-calibration
.\.venv\Scripts\python.exe -m server.tools.pi_camera --reference-out /home/pi/agv-calibration/n02_empty.png
scp pi@pi.example.invalid:/home/pi/agv-calibration/n02_empty.png .\data\n02-calibration\
.\.venv\Scripts\python.exe -m vision.shelf_inventory --inspect .\data\n02-calibration\n02_empty.png |
  Set-Content -Encoding utf8 .\data\n02-calibration\markers.json
Start-Process .\vision\shelf_calibration.html
```

Pi에 OpenCV·NumPy가 없으면 [기존 오프라인 설치 절차](n02_vision.md)를
사용한다. 보정 편집기 [shelf_calibration.html](../../vision/shelf_calibration.html)에서
참조 사진과 마커 검사 JSON을 선택한다. 선반 N02, 카메라 ID
`shelf-n02-camera`를 설정하고 사진에서 4개의 슬롯 내부 ROI를 지정한다.
각 ROI에 물품이 놓일 영역을 포함하고 칸 앞면 마커와 다른 칸을 포함하지 않는다.
내보낸 `n02.json`을 참조 사진과 같은 PC 폴더에 저장한다.

```powershell
.\.venv\Scripts\python.exe -m vision.shelf_inventory --check-config .\data\n02-calibration\n02.json --preview-out .\data\n02-calibration\preview.png
scp .\data\n02-calibration\n02.json pi@pi.example.invalid:/home/pi/agv-calibration/
```

보정 확인에서 네 칸의 `empty_reference_ready`가 true이고 미리보기의 칸 ID와
실제 위치가 일치하는지 확인한다. SCP의 예제 호스트는 실제 Pi 주소로 변경한다.

## 2. 실제 관제·카메라·Unreal 실행

PC의 별도 PowerShell 창에서 아래 순서대로 실행한다. 기존 Pi 로컬 브로커가
실행 중이어야 한다.

```powershell
.\start-phase1-control.cmd
```

SSH 인증 후 로컬 포트 11883을 Pi 브로커로 연결하고 실제 관제 서버를
8788에서 시작한다. [관제 화면](http://127.0.0.1:8788/control/)에서
실물 재고의 MQTT 구독 상태를 확인한다.

```powershell
.\start-pi-camera.cmd
```

카메라 창의 `published` 상태를 확인한다. 카메라 연결이 끊기거나 칸을
판정할 수 없으면 미확인으로 표시되며, 임의의 빈칸으로 전환하지 않는다.

최신 Unreal 네이티브 코드의 프로젝트를 다음 명령으로 실행한다. 경로는
현장에서 사용할 Editor 및 프로젝트의 실제 경로로 변경한다.

```powershell
.\start-live-unreal.cmd --editor 'C:\path\to\UnrealEditor.exe' --project 'C:\path\to\AGV.uproject' --settings .env.pi --web-port 8788
```

실행기가 `AGV_TWIN_LIVE_INVENTORY=1`과 동일한 인증 설정을 넘긴다.
Unreal에는 도착한 확정 카메라 메시지의 N02 선반 상태가 반영된다.

Pi SSH 터널 없이 실제 브로커에 직접 연결할 경우에는
[현장 브로커 절차](pi_free_field.md)에서 `--config server/examples/live_camera_phase1.json`을
사용한다. 로봇 계정과 주문 발행 ACL은 생성되지 않는다.

```powershell
.\start-phase1-direct.cmd --settings data/field-broker/.env.controller --web-port 8788
.\start-live-unreal.cmd --editor 'C:\path\to\UnrealEditor.exe' --project 'C:\path\to\AGV.uproject' --settings data/field-broker/.env.controller --web-port 8788
```

## 3. 1단계 확인 순서

아래 실행기는 실제 관제 서버의 재고 상태와 Unreal 규격 WebSocket을 함께
검증한다. Pi SSH 연결의 경우 다음과 같이 실행한다.

```powershell
.\.venv\Scripts\python.exe -m server.tools.phase1_shelf_probe --web-port 8788 --slot-id 5 --product milk --settings .env.pi --unreal-auth
```

직접 연결의 경우 `--settings data/field-broker/.env.controller`를 지정한다.
서버 설정에 인증 토큰이 없으면 `--unreal-auth`를 생략한다. 다른 N02 슬롯을
확인하려면 `--slot-id`에 5부터 8까지의 실제 글로벌 슬롯 ID를 지정한다.

1. 슬롯 5가 실제로 비어 있는 상태에서 확인 메시지를 기다린다.
2. 우유 상품 마커 30이 카메라에 보이도록 같은 슬롯에 물품을 놓는다.
3. 우유 상태 확인 후 물품을 제거한다.

각 확정 판정은 기본적으로 1초 간격 3장의 일치 관측을 요구한다. 관제의
카메라 출처, 신선한 재고 관측, 새 `shelf.inventory` 메시지가 모두 순서대로
맞아야 통과한다. 정확한 물품 추가·제거 장면은 별도로 Unreal 화면에서 확인한다.
검증 결과는 `data/phase1-shelf-날짜-시간.json`에 기록된다.

## 격리 소프트웨어 검증

별도 실제 Mosquitto TLS 브로커에 연결해 가상 참조 영상으로 생산 카메라의
실제 ArUco 인식과 송신 코드, 관제 및 native WebSocket을 검증할 수 있다.
테스트는 실제 웹캠·로봇을 열지 않는다.

```powershell
$env:MOSQUITTO_EXE = 'C:\path\to\mosquitto.exe'
$env:OPENSSL_EXE = 'C:\path\to\openssl.exe'
.\.venv\Scripts\python.exe -m unittest server.tests.test_phase1_shelf_probe server.tests.test_phase1_camera_mqtt -v
```

실제 PC의 사설 IP를 통해 별도 MQTT 브로커를 검증하려면 테스트 실행 전에
`AGV_FIELD_TEST_HOST`를 해당 인터페이스 주소로 지정한다.
