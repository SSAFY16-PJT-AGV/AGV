# N02 고정 카메라 관측 연동 제안

팀 설계 3장의 재고 메시지 `vision/shelf/{shelf_id}`는 수량, 부족 수량과 신뢰도를 요구한다.
기존 촬영 점검 API에는 이 근거가 없으므로 아래 관측은 독립된 선택 기능으로 한정한다.
구역 점유, 재고 확정, 실물 주문, 가상 동작 및 선반 슬롯 처리는 이 데이터를 사용하지 않는다.

## 카메라 웹 서비스 없이 C270 직접 연결

1. 먼저 [Pi 관제 실행](control.md)으로 MQTT 구독을 시작한다. [실물 관제 웹](http://127.0.0.1:8788/control/)을 열고 **구독 중**을 확인한다.
2. OpenCV와 NumPy가 이미 있으면 Windows에서 `start-pi-camera.cmd`를 실행한다. 필요한 경우에만 설치 기능이 있는 `setup-pi-camera.cmd`를 사용한다. 두 실행기 중 하나만 실행한다. 촬영 범위와 설치 여부를 확인하고 Enter를 누른 뒤 Windows OpenSSH 창에 직접 로그인한다. 이전에 등록한 장비 지문이 맞아야 한다.
3. 설치 실행기는 Pi에서 사용할 수 있는 기존 Python을 먼저 찾는다. 미설치 상태라면 64비트 Linux aarch64 CPython 3.13에 한해 PC에서 검증한 NumPy 2.2.6과 opencv-python-headless 4.12.0.88 휠을 임시로 전송한다. PC 준비는 AGV 폴더에서 `.\.venv\Scripts\python.exe -m vision.pi_wheels`로 한다. 휠은 Git에서 제외한 `.venv/n02-wheels`에 둔다. 양쪽에서 파일 크기와 SHA-256을 확인하고 Pi의 `~/.local/share/n02-camera/py3.13`에만 pip --no-index로 설치한다. 시스템 패키지나 인증서 설정은 변경하지 않는다.
4. 실행기는 Pi에서 C270의 V4L2 캡처 장치 하나를 확인하고 1280×720 MJPG를 요청한다. 영상은 Pi에서 처리하며 보관하거나 전송하지 않는다. 화면에 실제 해상도와 마커 검출 개수가 출력된다. ID 5~8과 30~33만 사용한다. 지도 또는 빈 화면을 볼 때 검출 수 0은 정상일 수 있다. 지도 위 로봇의 위치를 추정하지 않는다.
5. Pi와 PC가 SSH로 시각을 세 번 교환하여 왕복 시간이 가장 짧은 표본으로 이번 송신 프로세스의 프레임 시각만 맞춘다. 모든 왕복 시간이 1초 이상이면 시작하지 않는다. Pi 시계 자체는 변경하지 않으므로 운영체제 시간 동기화는 별도로 확인한다. 관제 웹에 **수신 중**이 보이면 프레임이 전달된 것이다.
6. 두 창을 유지한다. 송신을 멈출 때는 카메라 창에서 Ctrl+C를 누른다. MQTT 구독은 별도 관제 창에서 유지할 수 있다.

## 기존 HTTP 카메라 서비스가 있을 때

1. 기존 Pi 카메라 서비스의 HTTP 포트를 확인한다. 해당 포트의 `/api/status`는 `online`, `age_s`, `markers`를 제공해야 한다. 이 송신기는 카메라 장치를 직접 열지 않는다.
2. Windows에서 [Pi 관제 실행](control.md) 절차로 `start-pi-control.cmd`를 시작한다. [관제 웹](http://127.0.0.1:8788/control/)에서 N02 구독 상태를 확인한다.
3. 아래 두 송신 방법 중 하나만 실행한다. 이미 Pi의 송신기가 동작 중이면 중복 실행하지 않는다.
   - **Windows에서 실행**하려면 `start-n02-camera.cmd`를 열고 카메라 HTTP 포트와 Pi SSH 비밀번호를 각 프롬프트에 입력한다. 카메라 포트는 선택적으로 `.env.pi`의 `PI_CAMERA_PORT`에 저장할 수 있다. 두 번째 SSH 세션이 Windows 로컬 11884와 11885를 각각 Pi 카메라 API와 브로커로 연결한다. Windows에서 카메라 상태만 읽고 MQTT로 다시 전송한다. Pi에 파일 설치가 필요 없다.
   - **Pi 자체에서 실행**하려면 `vision/n02_publisher.py`를 Pi에 복사하고 기존 `mosquitto_pub` 또는 `paho-mqtt`를 사용한다. 아래 명령에서 포트는 실제 값으로 바꾼다.

```bash
python3 n02_publisher.py --url http://127.0.0.1:포트/api/status --once --dry-run
python3 n02_publisher.py --url http://127.0.0.1:포트/api/status
```

4. 웹에서 **수신 중**과 ID별 상태를 확인한다. **카메라 발행 대기**는 해당 토픽의 메시지가 아직 없음을, **카메라 응답 없음**은 송신기에서 유효한 프레임을 얻지 못했음을 뜻한다. Pi 자체에서 송신하면 Pi와 Windows의 시계도 맞춰야 한다. Ctrl+C로 각 실행기를 중지한다.
5. Unreal 5.7에서 N02VisionSubsystem을 포함해 프로젝트를 다시 빌드한다. 선반만 관측할 때는 에디터를 실행할 PowerShell에서 `$env:AGV_VISION_URL='ws://127.0.0.1:8788/ws/vision/n02'`를 설정하고 같은 셸에서 에디터를 열어 플레이한다. 차량도 표시하려면 [Unreal 관측 모드](map_tracking.md)를 사용한다.

## Pi 송신

기존 Pi의 GET /api/status 응답에서 마커만 읽고 `vision/markers/N02`에 1초 간격으로 QoS 1, retain=false로 전송한다.
JSON 예시의 captured_at은 프레임 시각(UTC Unix 초)이다. 오프라인일 때는 확인 시각과 빈 목록을 보낸다.

```json
{"shelf_id":"N02","captured_at":1770000000.125,"online":true,"fps":24,"markers":[{"id":5,"px":48.2},{"id":30,"px":null}]}
```

fps는 0~1000, px는 0~65535의 유한 수 또는 null이다. 마커는 64개 이하이며 ID는 5~8, 30~33이다.
중복은 그대로 전달한다. 카메라 영상이나 인증 정보는 전송하지 않는다.

칸 마커를 아직 붙이지 않았어도 상품 마커는 집계한다. 예를 들어 30번 2개와 33번 1개가 보이면
`slots`는 모두 `missing`이고 `counts`는 `[2, 0, 0, 1]`이다. 가려진 상품까지 포함한 재고나 칸별 배치는 알 수 없다.

## 관제 웹과 Unreal

관제 상태 API의 선택 필드 `vision`과 독립 루프백 WebSocket `/ws/vision/n02`에 동일한 관측을 제공한다.
메시지 예시에서 slots는 ID 5~8 순서, counts는 30 우유, 31 휴지, 32 계란, 33 주스의 마커 검출 수 순서다.

```json
{"type":"vision.observation","data":{"shelf_id":"N02","state":"live","fps":24,"slots":["ok","small","duplicate","missing"],"counts":[1,0,0,0]}}
```

한 칸에 같은 번호가 하나이며 짧은 변이 40px 이상인 경우만 ok다. 크기 미상은 unknown이다.
live 이외의 상태(waiting, offline, stale, disconnected, invalid)에서는 slots, counts를 빈 배열로 보내고 fps는 null이다.
3초가 넘은 프레임, 보관 메시지, 미연결 및 잘못된 페이로드의 값을 현황으로 표시하지 않는다.
관측 전용 소켓은 로컬 접속만 허용한다. Origin이 있으면 `http://127.0.0.1`과 Unreal 전용 헤더 `X-AGV-Vision-Client: unreal-n02`가 함께 필요하다. 해당 헤더는 인증 수단이 아니다. 관측 API 토큰 설정 시 동일한 Bearer 헤더가 필요하다.
Unreal은 `AGV_VISION_URL`에 설정한 로컬 소켓으로 별도 연결하며 상태 지연 또는 단절 시 이전 표시를 지운다.
