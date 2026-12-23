# 스마트 마트 통합 관제 · final/one-click

> [2호기 주행 관제와 검사 방법](FIELD-02.md) · **AGV.cmd → 02**에서 N01~N08 목적지를 선택합니다. 장비 없이 확인하려면 **02T**, 기체별 준비 상태는 **I**를 선택하세요.

관제 서버, 관제탑, AGV 주행 코드, ESP32 펌웨어와 [Unreal 5.7 프로젝트](AGV-Twin/)를 `final/one-click` 한 브랜치에서 관리합니다. PC의 `server.main:app` 하나가 관제 웹과 트윈에 같은 관측 결과를 전달합니다.

* [설치와 장비 등록](server/docs/one_click.md)을 마친 뒤 관측만 하려면 `START-LIVE.cmd`를 사용합니다.
* [실물 주행까지 연결](server/docs/integrated.md)하려면 **AGV.cmd 9번**에서 새 세션을 선택합니다. `START-INTEGRATED.cmd "<새 세션 경로>"`로도 실행할 수 있습니다. 별도 명령을 받기 전에는 출발하지 않습니다. 두 모드를 동시에 켜지 마세요.

```powershell
git lfs install
git clone --depth 1 --single-branch -b final/one-click https://github.com/SSAFY16-PJT-AGV/AGV.git AGV-One
cd AGV-One
.\AGV.cmd
```

* **집에서** 4번으로 로컬 MQTT 복구를 시험합니다. Unreal이 설치돼 있으면 7번으로 준비한 뒤 5번 물류 시연 또는 8번 모의 위험지도를 실행합니다.
* **첫 현장 연결** 6번에서 PC와 장비를 등록하고 Jetson의 USB 읽기 권한을 확인합니다. 3번은 Pi 없이 실제 초음파를 확인합니다.
* **촬영 시작** 등록한 PC에서 `START-LIVE.cmd`를 더블클릭하고 전용 키 암호를 한 번 입력합니다. [관제실](http://127.0.0.1:8790/control/)에서 **현장 장비 연결 → 웹캠 미리보기**를 누릅니다. 터미널 창 하나를 유지하세요.

마지막 현장 센서 원문은 77건 모두 `UNKNOWN`이었습니다. 거리 숫자와 같은 로봇의 위치가 함께 들어와야 실제 위험도 지도가 갱신됩니다. 아래는 기존 팀 기능별 개발 기록입니다. 촬영 준비에는 위의 단일 브랜치 안내를 따르세요.

**12월 22일 · 관제 웹에서 보관 수량과 보충할 고객 칸 지정**

서버는 앞줄 관측과 줄별 장부를 분리합니다. Pi에 연결한 실제 웹캠의 연습 마커를
MQTT로 받아 SQLite에 기록했습니다. 선반 보정, 실물 집기·적재, Unreal 화면은
현장 확인이 필요합니다. 격리 브로커에서는 가상 장비로 N01 → N02 → N06 운반과
트윈 메시지를 확인했습니다.

[선입선출 예시와 실행법](server/docs/live_replenishment.md) · [관제탑 두 대 설정](server/examples/live_two_towers.json) · [카메라 보정](vision/README.md) · [Unreal 프로젝트](AGV-Twin/)

## 이전 실물 점검 기록 · 2026-12-21

Raspberry Pi의 선반 웹캠과 JETANK 1대의 관측값을 MQTT로 받아 관제 웹과 디지털 트윈용 WebSocket까지 전달했습니다.
다음 목표는 **상품 마커와 바닥 색 패치를 실제로 읽고, 웹과 Unreal에서 같은 위치를 확인하는 것**입니다.

[실행 가이드](server/docs/control.md) · [N02 관제탑 출력 파일](hardware/N02-H2S/) · [실물 점검 기록](server/docs/field_check_2026-12-21.md) · [Unreal 브랜치](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/control-twin)

## 지금 어디까지 됐나요?

12월 21일 16시 13분부터 **30초 동안** 정지한 JETANK 1대와 임시로 설치한 C270을 함께 점검했습니다.

| 단계 | 상태 | 관측 결과 |
| --- | --- | --- |
| Pi 웹캠 → MQTT | 🟢 수신 확인 | 카메라 평균 23 fps, 마커 관측 메시지 30건 |
| JETANK → MQTT | 🟡 간헐적 지연 | 97건 모두 검은 선 감지. 최대 수신 간격 1.34초 |
| 관제 웹 → 상태 조회 | 🟢 확인 | 실물 관제에서 카메라 수신과 차량 1대의 선 감지 확인 |
| 상품 인식 | 🟡 설치 후 재시험 | 이번 측정에서 상품 마커 0건. 선반 칸 마커는 아직 미부착 |
| 차량 위치 | 🟡 위치 대기 | 색 패치와 주행 노드 보고 0건. 검은 선만으로 위치를 정하지 않음 |
| 서버 → 트윈 | 🟡 화면 검증 전 | 시험 클라이언트에서 WebSocket 150건 수신. UE 5.7 화면 대조 필요 |

> **관제에 ‘1대 수신 · 0대 확인’이 뜨면** 로봇 카메라 신호는 들어오고 위치를 결정할 정보는 아직 없는 상태입니다.
> 웹캠의 상품 검출 수가 0이어도 실제 재고가 없다고 판정하지 않습니다.

## 기존 MQTT 코드와 이번 변경

| 구분 | 코드와 토픽 | 이번 점검 범위 |
| --- | --- | --- |
| 팀 `main` 기준 | [FastAPI 서버](https://github.com/SSAFY16-PJT-AGV/AGV/blob/5d0e1618fdc0ebf6cc08c9fe8d728f72a77e7c2a/server/main.py)와 [MqttService](https://github.com/SSAFY16-PJT-AGV/AGV/blob/5d0e1618fdc0ebf6cc08c9fe8d728f72a77e7c2a/server/mqtt_client.py)의 `agv/+/state`, `agv/+/conn` 구독 | 기존 서버를 사용했습니다. 실제 주행 제어기의 상태 보고와 명령 응답은 검증 전입니다. |
| 이번 브랜치 | [기존 수신기 확장](server/mqtt_client.py)과 `vision/markers/N02`, `vision/jetson/+/patch` 추가 | Pi의 실제 Mosquitto를 통해 선반 웹캠과 Jetson 카메라의 관측 메시지를 수신했습니다. |

## 다음 현장 점검

- [ ] **관제탑 출력·설치** — [시험편](hardware/N02-H2S/build/01_H2S_Fit_Test.3mf)으로 결합을 확인하고 [본체 6개](hardware/N02-H2S/build/02_H2S_N02_Tower.3mf)를 출력해 C270을 고정합니다.
- [ ] **상품 인식** — 상품 마커 ID 30~33을 하나씩 보여 줍니다. 상품을 놓고 치울 때 해당 검출 수가 바뀌는지 확인합니다. 칸 마커 ID 5~8은 부착 후 따로 검사합니다.
- [ ] **차량 위치** — 정지 상태에서 JETANK 카메라에 검은 선과 파란 패치를 함께 보여 줍니다. [색상표](server/docs/map_tracking.md)에 따라 관제 지도에 `AGV_01`이 `N02`에 표시되는지 봅니다.
- [ ] **신호 안정성** — 같은 조건에서 다시 30초간 측정하고 위치를 숨기는 1.2초 기준을 넘는 구간이 있는지 확인합니다.
- [ ] **Unreal 연동** — UE 5.7에서 `NewMap`을 실행하고 웹과 같은 노드, 상품 검출 수, 신호 단절 시 위치 숨김을 확인합니다.

## 데이터는 어떻게 전달되나요?

```mermaid
flowchart LR
    P["Pi · C270<br/>상품·칸 마커"] -->|검출 결과| B["Pi · Mosquitto"]
    J["JETANK · Jetson<br/>검은 선·색 패치"] -->|SSH| R["PC 관측기"]
    R -->|패치 메시지| B
    B -->|MQTT · SSH 터널| S["FastAPI"]
    S -->|상태 조회| W["실물 관제 웹"]
    S -->|WebSocket| T["Unreal 연동 모듈<br/>화면 검증 예정"]
```

Pi는 선반과 상품을 봅니다. 차량은 Jetson이 보낸 패치와 노드로 추적합니다.
차체나 지도에 별도 마커를 붙이지 않습니다. 이 관제 화면은 조회 전용이며 실물 주행·배차·재고 변경 명령을 보내지 않습니다.

## Windows에서 실물 관제 시작하기

이 브랜치(`feature/control-dashboard`)의 루트에서 Python 3.12 가상환경을 준비합니다. Windows OpenSSH, Pi의 Mosquitto와 `mosquitto_pub`, Jetson의 `~/AGV` 팀 코드가 필요합니다.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r server/requirements.txt
```

루트에 Git에서 제외되는 `.env.pi`를 만들고 아래 예시의 계정과 호스트를 장비에 맞게 바꿉니다. 비밀번호는 SSH 창에만 입력합니다. 첫 연결은 [SSH 지문 확인 절차](server/docs/control.md)를 따릅니다.

```dotenv
PI_SSH_TARGET=pi@pi.example.invalid
PI_MQTT_PORT=1883
JETSON_01_SSH_TARGET=jetbot@jetson.example.invalid
```

| 순서 | 별도 창에서 실행 | 확인할 내용 |
| --- | --- | --- |
| 1 | [start-pi-control.cmd](start-pi-control.cmd) | [실물 관제 웹](http://127.0.0.1:8788/control/)에서 MQTT 구독 중 |
| 2 | [start-pi-camera.cmd](start-pi-camera.cmd) | N02 카메라 수신 중. OpenCV가 없으면 [설치 절차](server/docs/n02_vision.md) 참고 |
| 3 | [start-jetson-patch.cmd](start-jetson-patch.cmd) | 정지 점검용. Jupyter 등에서 카메라 점유를 해제한 뒤 실행 |
| 4 | [start-jetson-twin.cmd](start-jetson-twin.cmd) | 선택 사항. [별도 Unreal 브랜치 빌드](server/docs/map_tracking.md) 후 실행 |

주행 프로그램이 이미 카메라를 쓰거나 상태를 보내고 있다면 3단계를 건너뜁니다. 관측 중에는 실행 창을 유지하고 종료할 때는 관측기부터 역순으로 Ctrl+C를 누릅니다.

| 화면 | 주소 | 용도 |
| --- | --- | --- |
| 실물 관제 | [8788/control](http://127.0.0.1:8788/control/) · [상태 JSON](http://127.0.0.1:8788/control/status) | 실제 장비가 보낸 관측값 |
| 가상 주문 시연 | [8787/control](http://127.0.0.1:8787/control/) | [격리 브로커 준비](server/docs/control.md) 후 `start-control.cmd`로 실행 |

라즈베리파이 없이 실제 관제 서버의 자동 보충을 확인하려면 [통합 검증 절차](server/docs/live_pipeline_demo.md)를 따라 `start-live-demo.cmd`를 실행한다.

Pi 대신 교육장 PC의 MQTT 브로커·USB 카메라에 실제 장비를 연결할 때는 [Pi 없는 실물 연결 절차](server/docs/pi_free_field.md)를 따른다.

## V3 통합 검증 · 2026-12-14

검증한 AGV 코드 `ffdff3c`과 별도 Unreal 소스 `ab7151e`의 범위와 재현 방법은 [시연 검증 기록](docs/integration/demo-evidence.md)에 정리했습니다. [V3 규격](docs/integration/v3-contract.md)과 [Unreal 사본 준비](docs/integration/twin-baseline.md)를 함께 확인하세요.

현재 확인한 범위는 격리된 가상 주문과 모의 통신입니다. UE 5.7 빌드와 화면 리허설, [실물 전환 검증](docs/integration/physical-acceptance.md)이 남아 있습니다. 실물 실행은 기본으로 꺼져 있습니다.

## 구성

[설계 문서 v0.3](docs/design.md)을 기준으로 팀에서 담당하는 구성요소와 관련 자료를 정리했습니다.

| 폴더 | 내용 | 관련 자료 |
| --- | --- | --- |
| [agv](agv/README.md) | JETANK 구동, 선·패치 검출, 선반 인식, MQTT | [로봇 팀 PR #65](https://github.com/SSAFY16-PJT-AGV/AGV/pull/65) |
| [server](server/README.md) | FastAPI, MQTT, 관제 웹, 예약과 작업 관리 | [서버 팀 PR #66](https://github.com/SSAFY16-PJT-AGV/AGV/pull/66) |
| [vision](vision/) | C270 촬영과 ArUco 검출 결과 발행 | [N02 관측 규격](server/docs/n02_vision.md) |
| [hardware](hardware/N02-H2S/) | 선반 웹캠 관제탑 | [출력·조립 안내](hardware/N02-H2S/README.md) |
| [mapping](mapping/README.md) · [maps](maps/) | 매핑 도구와 맵 JSON | [실물 매트 v3](maps/mat_ssafy_v3.json) · [트윈 맵](maps/twin/warehouse_01.json) |
| [sim](sim/README.md) | 가상 AGV와 매트 카메라 | [매트 시뮬레이션](sim/mat/README.md) |

- Unreal 에셋은 같은 저장소의 [디지털 트윈 브랜치](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/digital-twin)에서 Git LFS로 관리합니다. 이번 관측 연동 코드는 [feature/control-twin](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/control-twin)에 있습니다.
- 녹화 영상, 실측 로그 같은 대용량 데이터는 git에 올리지 않고 팀 드라이브로 공유합니다.

## 문서

- [docs/design.md](docs/design.md): 설계 문서 v0.3 (아키텍처, MQTT 규격, 맵 데이터, 협동 매핑, 충돌 방지)
- [docs/roadmap.md](docs/roadmap.md): 8주 로드맵, GitHub Milestone·Issue 운영 계획
- [docs/mapping/patch-localization.md](docs/mapping/patch-localization.md): 색 패치 기반 위치 추정·매핑 (바닥 노드의 기본 방법)
- [docs/mapping/map-schema.md](docs/mapping/map-schema.md): 맵 JSON 형식 통일 제안 (서버·트윈·탐색기)
- [CLAUDE.md](CLAUDE.md): Claude Code 작업 시 공유하는 프로젝트 맥락·제약·규칙
