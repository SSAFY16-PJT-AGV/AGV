# 초음파 위험도 지도 연결 제안

팀 합의 전인 선택 기능. 기존 관제 서버의 MQTT 연결과 로컬 WebSocket을 사용한다.
`AGV_RISK_SENSOR=1`일 때만 `agv/<시뮬레이션 로봇 ID>/risk_sensor`를 구독한다.
페이로드는 `{"distance_cm":"12.34"}` 또는 `{"distance_cm":"UNKNOWN"}`이고
보관(retain)하지 않는다. ID와 연결 대상은 송신기 실행 시 명시한다. 센서가 달린
실물 로봇의 ID나 실제 위치를 뜻하지 않으며, 센서 하나를 가상 로봇 하나에만 연결한다.

센서와 위치가 모두 최근에 수신되고, 서버의 기존 맵 변환이 적용된 위치가 있을 때만
거리와 위치를 결합한 `robot.risk`를 보낸다. UNKNOWN, 범위 밖, 보관 메시지,
연결 단절과 오래된 위치는 새 지도 기록에 사용하지 않는다. 거리 임계값은 기존
시험값이며 실제 안전 제어 근거가 아니다. 서버의 기존 인증과 WebSocket 제한은 유지한다.
모터 제어나 실물 위치 추정은 포함하지 않는다.

## 실행

기존 중앙 서버의 MQTT 설정과 WebSocket 설정을 그대로 사용하고, 서버 시작 전
`AGV_RISK_SENSOR=1`을 설정한다. 기존 로봇 매핑과 맵 변환이 활성화되어 있어야
하며 WebSocket은 기존처럼 로컬 접근 및 인증 설정을 따른다. `AGV_RISK_SENSOR`를
설정하지 않으면 새 MQTT 구독은 없다.

JETANK에는 Python 3.6 호환 `pyserial`과 `paho-mqtt<2`가 필요하다. 동일한 브로커와
인증·CA를 환경 변수 `MQTT_HOST`, `MQTT_PORT`, `MQTT_USERNAME`, `MQTT_PASSWORD`,
`MQTT_TLS_CA`로 지정한 뒤 다음을 실행한다. `sim-r1`은 시험으로 정한 가상 대상이다.

```sh
python3 -m server.tools.ultrasonic_sender --robot sim-r1 --device /dev/ttyUSB0
```

중앙 서버 브랜치의 송신 모듈을 로봇에 배치해야 하며, 자동 시작되지는 않는다.
종료는 Ctrl+C다. ESP32 직렬 프로토콜은 115200 baud의 cm 숫자 또는 UNKNOWN이다.
MQTT 전송자는 TLS와 계정이 필요한 환경에서 서버와 동일한 설정을 사용해야 한다.
송신이 끊기면 새 지점은 추가되지 않지만 이미 그려진 지도는 자동 삭제되지 않는다.
서버와 Unreal의 원본 `warehouse_map.json`은 맵 형상이 다를 수 있으므로 검증된
대응 변환이 없는 맵 간에 같은 노드명만 보고 값을 결합하지 않는다.

2026-12-09 격리 시험: ESP32와 JETANK의 실제 거리 10.56 cm가 중앙 서버의
MQTT 수신과 FastAPI WebSocket을 거쳐 Unreal AGV_01의 `RiskMap Updated` 로그로
도착했다. 가상 위치 (0.148, 0.508)m를 사용했고 렌더링 화면은 확인하지 않았다.
별도 시험으로 JETANK `/workspace/ultrasonic_sender.py`를 직접 실행해 10.98 cm가
중앙 서버의 WebSocket에 도착했다. 이 시험은 가상 위치 발행기와 임시 브로커를
썼으며 팀 운영 브로커, 실제 로봇의 위치·운행과는 연결하지 않았다. JETANK의
송신기는 자동 시작하지 않으며 기존 로봇 제어 코드에 합쳐지지 않았다.
