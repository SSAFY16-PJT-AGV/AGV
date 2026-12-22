# Jetson 주문 수신 점검 · 비구동

실제 Jetson에서 진단 MQTT 주문 두 건을 수신하고 해석 결과를 대조했습니다. 기본 시험은 **우유 집기 주문(N02 첫 칸, ID 5) → 적재 주문(N06 첫 칸, ID 21)** 입니다. 모터·팔·카메라를 열지 않으며 재고와 운반 기록을 변경하지 않습니다.

## 1. 팀원 PC에서 처음 한 번

1. Windows OpenSSH 클라이언트와 Jetson의 `python3`(3.6 이상), SSH 역방향 포워딩 권한을 확인합니다. [통합 설치](twin_start.md)를 마쳤으면 아래의 Python 전용 설치는 건너뜁니다.
2. `AGV-Server\.env.pi`에 `JETSON_01_SSH_TARGET=user@jetson-host`를 한 줄 추가합니다. 실제 Jetson 계정과 호스트로 바꾸고 기존 Pi 설정은 유지합니다. 비밀번호는 로그인 창에만 입력합니다.
3. 점검기는 Windows OpenSSH가 이미 신뢰하는 호스트만 허용합니다. 처음에는 신뢰할 수 있는 Jetson 터미널에서 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`로 지문을 확인합니다. PC PowerShell에서 `ssh -o HostKeyAlgorithms=ssh-ed25519 user@jetson-host exit`을 실행하고 지문이 일치할 때만 승인합니다. MobaXterm의 호스트 등록은 별도입니다.

**Unreal 없이 점검만 할 때**는 Python 3.12가 설치된 PC의 `AGV-Server` 폴더에서 PowerShell로 준비합니다. 기존 `.venv`가 있으면 첫 줄을 건너뜁니다. Jetson에 전달할 Paho 1.6.1은 서버용 Paho 2.1.0과 분리합니다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server\requirements.txt
.\.venv\Scripts\python.exe -m pip install --upgrade --target .venv\broker-deps amqtt==0.11.3
.\.venv\Scripts\python.exe -m pip install --upgrade --no-deps --target .venv\jetson-check-deps paho-mqtt==1.6.1
```

## 2. 실행과 성공 기준

ZIP 최상위의 **`05-JETSON-CHECK.cmd`** 를 열거나 `AGV-Server`에서 `.\start-jetson-check.cmd`를 실행합니다. Pi와 Unreal 없이도 콘솔에서 확인할 수 있습니다.

- **성공**은 `수신 대조 OK` 두 번과 마지막 `주문 2건 해석 일치`입니다. 한 건만 보이거나 실패하면 SSH 대상, 장치 모델과 포워딩 권한을 확인합니다. 로그인과 수신을 합쳐 3분 안에 끝나지 않으면 점검 연결이 닫힙니다.
- **다른 상품**은 예를 들어 `.\start-jetson-check.cmd --product tissue --lane 2`로 확인합니다. 상품은 `milk`, `tissue`, `egg`, `juice`, 보관 줄은 왼쪽부터 1~4입니다.
- **PC 자체 시험**은 `.\start-jetson-check.cmd --self-test`입니다. SSH를 사용하지 않고 관제의 Jetson 점검 기록도 갱신하지 않습니다.

## 3. 관제 웹에서 보기

같은 PC와 같은 `AGV-Server` 폴더에서 [Pi 관측 모드](twin_start.md#3-실물-카메라와-기존-관제)를 실행해 둡니다. [관제 웹](http://127.0.0.1:8788/control/)의 **Jetson 주문 수신 점검**에서 방금 실행한 시각, 집기·적재 주문 두 건과 칸 번호를 대조합니다. 60초가 지나면 ‘지난 점검’으로 표시합니다. 점검 종료 시 SSH와 임시 브로커를 닫으므로 이 기록으로 현재 로봇의 연결이나 운반 완료를 판단할 수 없습니다.

`server.tools.pi_control`의 실물 모드는 `AGV_JETSON_CHECK_FILE`을 `data/jetson-order-check.json`의 절대 경로로 자동 지정합니다. 별도 관제 프로세스는 시작 전에 같은 절대 경로를 환경변수로 지정해야 표시됩니다.

점검기는 PC의 임시 로컬 브로커와 SSH 터널로 `agv-check/{session}/order`에만 발행합니다(QoS 1, retain=false). Jetson 임시 폴더의 팀 v3 맵과 `OrderBook.check`, `decode_action`으로 두 주문을 해석합니다. 서버는 SSH로 받은 두 회신과 정상 종료를 확인합니다. Pi 브로커와 운영 주문 토픽은 사용하지 않으며 기존 제어 서비스와 실제 이동 경로는 별도 검증이 필요합니다.
