# 실물 통신 관측 · 2단계

[통신 설계](../../docs/design.md#3-통신-설계)를 따른다. 2단계 격리 시험에서는 차량 제어 프로그램을 시작하지 않는다. 시험 송신기의 상태 값으로 `OBSERVATION_ONLY`를 제안한다. 이 값은 장비에서 지도 파일을 읽고 해당 세션의 통신 점검 프로그램이 동작 중임을 의미한다. 운행 중 차량의 실제 위치, 정지, 배터리, 화물, 마지막 주문은 알 수 없어 null로 남긴다. 시험용 ID와 세션은 실제 운행 설정으로 저장하지 않는다. 상태 경로의 임의 집기·적재나 후단 이탈을 만들지 않는다.

`AGV_PHYSICAL_OBSERVE=1`과 독립 `AGV_PHYSICAL_DB`를 설정하면 기존 state·conn과 task·shelf에 더해 physical-1과 physical-2의 event를 QoS 1로 관측한다. 로컬 `GET /robots/physical-observations`는 관측 전용이다. 직접 루프백 연결과 설정된 관측 토큰을 검사한다. `received_at`은 서버 수신 시각(Unix 초), `ts`는 장비 보고 시각, `age_seconds`는 단조 시계로 계산한 경과 시간이다. `fresh`는 2초 안에 유효한 상태를 받았다는 의미다. 장비 시각의 정확성이나 물리적 위치를 보증하지 않는다.

주문과 세션이 일치하는 rear_clear 보고만 진단에 표시한다. 이 경로는 작업 생성, 재고 변경, 실제 후단 이탈 판정, 예약 해제, 재출발을 수행하지 않는다. 실제 이벤트의 증거와 송신 허가는 분리한다. 기존 복구 감시기는 여전히 루프백 전용이다.

## 결과를 읽는 방법

| 필드 | 의미 |
|---|---|
| `enabled` / `connected` / `ready` | 실물 관측 설정 / 서버의 브로커 연결 / 요청한 구독과 QoS 승인. 구독 승인만으로 계정별 메시지 전달을 보증할 수 없다. |
| `robots["physical-1"].connection_report` | 마지막으로 받은 실시간 online·offline 보고. 서버 연결이 끊기면 null이다. 등록된 ID가 목록에 있어도 수신 전이라면 `received_at`은 null이다. |
| `fresh` / `received_at` | 마지막 유효 상태의 유효 기간과 PC 수신 시각이다. online이 다시 오면 다음 상태가 올 때까지 false다. offline 또는 서버 단절 직후에도 false다. |
| `robot_session` / `ts` | 같은 장비 세션에서 시간 순서를 비교한다. 이전에 관측한 세션으로의 복귀와 역순·중복 상태는 버린다. 세션 이력은 프로세스 메모리에만 있다. |
| `event` / `counts` | 현재 주문·세션·지도·순번·정차점이 맞는 QoS 1 보고만 표시한다. 상태와 이벤트의 2초 제한은 별개다. 중복은 유효 기간을 늘리지 않는다. 같은 ID의 본문이 바뀌거나 같은 구간에 다른 ID가 오면 충돌로 집계하고 표시를 지운다. |
| `dispatch_enabled` | 이 경로는 항상 false다. 진단 응답을 동작 허가로 사용할 수 없다. |

메모리에 보관하는 세션, 세션별 이전 주문과 구간 이력은 각각 최대 4,096개다. 한도에 이르면 해당 이력에 새 항목을 추가해야 하는 보고를 거부한다. 작업·선반 보고에는 별도의 `PhysicalTaskInbox`가 쓰인다. 명시적으로 설정한 주문 연결은 offline, 브로커 단절, 보고된 지도·세션·주문 불일치 시 해제된다. 상태 수신으로 새 연결을 만들지 않는다.

## 격리 시험 범위

- [차량 점검 모듈](../../agv/observation_probe.py)의 `observe(root, host, port, ca, cert, key)`는 검증된 V3 지도와 전용 상호 TLS 인증서가 필요하다. `root`는 사본의 최상위 Path다. 장비별 개인키와 브로커 주소는 코드에 넣지 않는다.
- 점검용 브로커는 송신 계정의 `agv/physical-1/state`와 `agv/physical-1/conn` 쓰기, 관측 계정의 두 토픽 읽기만 허용한다. 점검 모듈은 구독 없이 online, 약 0.2초 간격의 상태 10건, offline을 보내고 종료한다. 저장 메시지를 남기지 않는다. 이번 점검에서는 인증서를 별도로 지정한 Paho 클라이언트를 `MqttService`에 주입했다.
- 팀 브로커 설정은 [서버 실행 안내](../README.md)를 따른다. 관측 API는 직접 루프백으로만 열고 프록시 헤더 처리를 끈다. 토큰을 설정했다면 요청에 Bearer 인증이 필요하다. 점검 모듈의 계정과 실제 운행 ID를 공유하지 않는다.
- 로컬 대역 시험은 저장소 루트에서 `python -m unittest server.tests.test_physical_observations server.tests.test_physical_task_inbox agv.tests.test_observation_probe`로 실행한다. TLS 브로커 시험은 [검증 환경](../../docs/integration/demo-evidence.md#재현-방법)에서 `server.tests.test_mosquitto_tls_reconcile_acl`을 추가한다.
