# N02 웹캠과 JETANK 1대의 실물 관제 점검

[진행 상황](../../README.md) · [실물 관제 실행](control.md) · [선반 카메라](n02_vision.md) · [차량 위치와 Unreal](map_tracking.md)

## 2026-12-21 현장 결과

정지한 JETANK 한 대와 임시 거치한 Pi 웹캠을 함께 연결했다. Pi의 Mosquitto를 Windows PC에서 SSH 터널로 구독했다. Jetson 카메라는 Jupyter에서 아래를 향하게 조정한 후 점유를 해제했다. 점검 중 주행 명령이나 재고 변경 요청은 보내지 않았다.

### 점검한 코드

- 팀 서버와 로봇 작업이 병합된 [main 기준 커밋](https://github.com/SSAFY16-PJT-AGV/AGV/commit/5d0e1618fdc0ebf6cc08c9fe8d728f72a77e7c2a)에서 시작해 관제·비전 기능을 로컬에 추가한 버전으로 측정했다.
- [Pi 송신기](../../vision/n02_camera.py)는 팀의 [ArUco 검출기](../../agv/perception/aruco.py)를 사용한다. [Jetson 관측기](../tools/jetson_reader.py)는 장비의 `~/AGV`에서 `agv.hw`와 `agv.linecam`을 가져온다. Jetson에 설치된 코드의 커밋은 따로 대조하지 않았다.
- Jetson에서 PC까지는 SSH로 결과를 읽고 [PC 중계기](../tools/jetson_patch.py)가 MQTT로 발행한다. Jetson 주행 제어기가 직접 브로커와 명령을 주고받는 경로는 후속 시험 대상이다.

### 수신 기록

**관측 구간**은 관제 PC 시각 16시 13분 27초부터 16시 13분 57초까지다. MQTT에서 보관 메시지를 제외하고 서로 다른 시각의 보고를 집계했다.

| 출처 | 측정값 | 해석 |
| --- | --- | --- |
| `vision/markers/N02` | 30건, 최대 간격 1.38초 | 웹캠은 평균 23.0 fps로 작동하고 약 1초마다 검출 결과를 발행했다. |
| 선반·상품 | 30건 모두 마커 목록이 비어 있음 | 칸 마커는 미부착 상태다. 상품 인식은 거치 후 위치·가림·조명과 ID를 함께 점검해야 한다. |
| `vision/jetson/physical-1/patch` | 97건, 최대 간격 1.34초 | 97건 모두 `line=true`, `color=null`이었다. 검은 선만으로는 노드를 고를 수 없다. |
| `agv/physical-1/state` | 0건 | 카메라 관측기만 사용했다. 주행 제어기의 위치·배터리·상태는 검증하지 않았다. |
| `GET /control/` 및 `GET /control/status` | HTTP 200, `source=mqtt`, `connected=true`, `ready=true` | 실물 관제 서버가 브로커를 구독했다. |
| `/ws/vision/n02` | 시험 클라이언트에서 150건 수신 | 차량 신호 139건, 지연으로 숨김 11건. 서버가 약 0.2초마다 보낸 상태이며 센서의 새 측정 횟수와 다르다. |

이전 20초 측정에서는 JETANK 메시지 간격이 최대 10.98초까지 벌어졌다. 마지막 30초에도 간헐적 지연이 있었다. 원인을 특정하지 못했으며 반복 측정이 필요하다. 웹캠 위치가 상품 미검출에 영향을 주는지도 아직 확인하지 못했다.

## 다음 점검의 판정 기준

| 대상 | 확인 순서 | 통과 기준 |
| --- | --- | --- |
| [N02 관제탑](../../hardware/N02-H2S/) | 시험편과 본체를 출력해 조립하고 광축을 선반 중앙에 맞춘다. | 상품을 양 끝과 중앙으로 옮겨도 해당 ID의 수가 증가하고 치우면 감소한다. |
| 선반 칸 | ID 5~8 부착 후 확인한다. | 각 ID가 하나씩 보이고 짧은 변이 40 px 이상이면 `ok`다. 부착 전에는 이 항목을 보류한다. |
| JETANK | 주행 프로그램과 카메라를 공유하지 않는 상태로 파랑과 빨강을 차례로 보여 준다. | 지도에 N02, N03이 차례로 표시된다. 색이 없고 주행 보고도 없으면 위치가 사라진다. |
| 지연 | 같은 위치에서 MQTT의 수신 간격과 `vision.tracking.state`를 다시 비교한다. | 신호가 유지되는 동안 `stale`이 반복되지 않고, 1.2초 이상 지난 위치는 숨긴다. |
| Unreal | UE 5.7로 빌드하고 `AGV.Tracking.JetsonReports`와 NewMap 플레이를 확인한다. | 웹과 Unreal의 차량 지점·상품 검출 수가 일치하고 오래된 위치가 사라진다. |

## 소프트웨어 검증

관제, 메시지 처리, 카메라 실행기, 격리 주문 시연과 합성 영상 관련 테스트 127개가 통과했다. 칸 마커 없이 상품 ID 30~33만 들어올 때의 집계도 포함한다. 실물 촬영 조건과 Unreal 빌드는 별도 확인 대상이다.

Windows에서 Python 3.12로 만든 **별도 테스트 가상환경**에 [서버 의존성](../requirements.txt)과 NumPy, OpenCV를 설치한다. 저장소 루트에서 다음 명령을 실행한다.

```powershell
python -m unittest server.tests.test_control server.tests.test_jetson_patch server.tests.test_map_tracking server.tests.test_n02_vision server.tests.test_passive_topic server.tests.test_pi_camera server.tests.test_pi_control server.tests.test_mqtt_client server.tests.test_order_demo_app server.tests.test_order_demo_launcher server.tests.test_order_demo_ui server.tests.test_twin_websocket vision.test_n02_camera vision.test_n02_publisher
```

OpenCV 또는 NumPy가 없으면 합성 영상 테스트가 건너뛰어지므로 결과의 `skipped`도 확인한다.
