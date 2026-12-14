# 2026-12-14 격리 시연 검증

**판정**　PC에서 가상 주문, 재시작 후 복구, 시험용 MQTT 전달을 확인했다. UE 5.7 화면 시연과 실물 운행은 미승인 상태다. 원본을 유지하고 독립 사본에서 검증했다.

| 대상 | 기준 |
|---|---|
| AGV | `main`의 `5d0e1618fdc0ebf6cc08c9fe8d728f72a77e7c2a` → `integration/agv-v3`의 검증 코드 `ffdff3cb7d9c53d697061c1d1a2500766d1dcfec` |
| UE | `integration/twin-v3`의 소스 `ab7151ed8308877088d8b7edf71e5a128f2cc7d3`. [별도 기준 사본의 패치 11개 및 LFS 검증](twin-baseline.md) |
| 차량 지도 | `mat_ssafy_v3.json`의 정규화한 JSON SHA-256 `49b7c415d60a2b6c1fcb8e107341f605872af39d5de2c5ae27ff375243879675` |
| 시연 전용 지도 | `mat_ssafy_v3_simulated_waits.json`의 정규화한 JSON SHA-256 `31212f98cd1bc38231c416d9feb2656ff2a0af490afc1cde7ee91d965afd361e` |
| 6선반 월드와 상품 매핑 | `load_team_shelf_mapping`의 식별자 `59bd1033f2e50d76af44bca902bb0123e6ce20b7c911bf21e3daf58e846c46e7` |

## 주문과 복구

- CPython 3.12.16, AMQTT 0.11.3, Windows 루프백에서 server.tests.test_team_shelf_order_slots, test_team_shelf_twin_protocol, test_team_shelf_synthetic_replenishment_mqtt, test_team_shelf_web_idempotency 20개가 40.868초에 통과했다. 합성 부족 관측 → 승인 → MQTT 작업과 요청 키 중복 처리를 검사했다. 실제 YOLO 결과는 측정하지 않았다.
- server.tests.test_team_shelf_reroute_restart_integration, test_sim_reroute_terminal_restore, test_order_metrics 12개가 72.861초에 통과했다. WebSocket 월드 대역을 유지하고 N04에서 시험용으로 지연시켜 주스와 우유를 서로 다른 로봇에 배정했다. 픽업 다중 구간 우회 완료, 동작 4회, 서버 프로세스 재시작 직후 4회 유지, 휴지 주문 후 총 6회를 확인했다. 배송 우회는 종료 상태 복원 시험 범위다.
- sim/tests 전체 172개가 18.112초에 통과했다. ESP32 관측은 가상 위치와 합성 15cm를 사용해 격리 브로커 → FastAPI → WebSocket에서 AGV_01의 위험도 75를 확인했다. 실제 센서나 모터는 사용하지 않았다.
- 앞 단계 시나리오의 근거는 로컬 `sensor-and-demo0~3.log`와 `f1-probe.log`에 남겼다. 시험 실행 시간과 개별 주문 소요 시간은 별도로 집계했다.

## 가상 주문 3건의 실측 결과

첫 측정에서 지표 요청이 HTTP 503을 반환했다. 주문 조회를 반복하는 코드가 이 오류까지 재시도해 180초 후 시간 초과로 나타났다. 6선반 전용 주문 저장소를 지표 계산에서 명시적으로 허용하고, 재시작 시험의 마지막에 API 응답을 직접 확인하도록 수정했다. 복구 확인 전 접근 차단은 유지한다.

수정 후 같은 가상 월드에서 주문 세 건을 처리했다. `GET /order-demo/api/metrics`에 완료 3건, 실패 0건, 미확인 0건, 유효하지 않은 시각 0건이 기록됐다. 초 단위로 저장한 세 표본의 평균은 배정 전 대기 1.67초, 활성 상태에서 완료까지 30.00초, 접수부터 완료까지 31.67초다. 시험용 지연을 포함한다. 공유 구간만의 대기 시간과 현장 성능은 미측정이다.

| 시점 | 가상 월드의 점유 슬롯 | 누적 집기·적재 |
|---|---|---:|
| 시작 | 1 우유, 2 휴지, 3 달걀, 4 주스 | 0 |
| 주스·우유 주문 완료 | 2 휴지, 3 달걀, 5 우유, 17 주스 | 4 |
| 서버만 재시작 | 2 휴지, 3 달걀, 5 우유, 17 주스 | 4 |
| 휴지 후속 주문 완료 | 3 달걀, 5 우유, 9 휴지, 17 주스 | 6 |

여섯 동작의 ID는 모두 달랐다. 주문 장부와 슬롯 장부가 분리돼 있어 지표 API는 24칸을 미확인으로 두고 재고 변화량을 추정하지 않는다. 위 표는 가상 월드 대역에서 별도로 기록했다. 근거는 로컬 `r1-synthetic-metrics.json`, `r1-synthetic-world.jsonl`, `r1-synthetic-run.log`다.

## 최종 회귀 결과

| 검사 | 통과 | 실패·오류 | 생략 | 근거 |
|---|---:|---:|---:|---|
| 서버 | 1,548 | 0 | 0 | 244개 모듈 1,547건과 별도 신규 루프백 시험 1건 |
| 시뮬레이터 | 172 | 0 | 0 | 전체 17.877초 |
| 차량 | 417 | 0 | 8 | 전체 425건 중 416건 통과 후 생략된 MQTT 1건 별도 통과 |

서버는 모듈 경로를 정렬한 뒤 여섯 묶음으로 나눠 각각 250, 242, 254, 280, 260, 261건을 실행했다. 같은 시험을 반복 실행한 결과는 합계에서 제외했다. 차량 전체 시험은 461.207초, 차량 MQTT 단독 시험은 4.976초였다. 생략된 8건에는 `agv/vision_inspection`의 실제 촬영 프레임이 필요하다. 변경한 차량 실행 모듈 22개의 Python 3.6 문법 호환성은 확인했으나 Jetson 런타임, 카메라와 팔은 미검증이다.

기준선과의 차이는 [최초 실행 기록](baseline-2026-12-14.md)을 참조한다. 최종 로그는 `.superpowers/sdd/2026-12-14-agv-main-integration/`의 `r1-server-0.log`부터 `r1-server-5.log`, `r1-fake-broker.log`, `last-sim.log`, `review-agv0.log`, `last-vehicle-mqtt.log`에 남겼다. 아래 명령은 같은 시험 범위를 순차 실행하는 방법이다.

## 재현 방법

Windows PowerShell에서 AGV 체크아웃 루트를 사용한다. [기준선의 Python 의존성](baseline-2026-12-14.md)과 격리된 Mosquitto 2.0.15, OpenSSL 3.5.10, Node.js, Git 과거 커밋 객체가 필요하다. 이 PC에서는 도구와 로그를 Git 추적에서 제외했다. 임시 경로는 영문 경로를 사용하고 아래 시험은 루프백 통신이 가능한 환경에서 실행한다.

```powershell
$root = (Get-Location).Path
$srv = Join-Path $root '.venv/Scripts/python.exe'
$agv = Join-Path $root '.venv-agv/Scripts/python.exe'
$env:PYTHONUTF8 = '1'
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:AGV_FIELD_REPO = $root
$env:AGV_SERVER_REPO = $root
$env:AGV_FIELD_V3_REPO = $root
$env:AGV_FIELD_ROBOT_ORDER_PATH = Join-Path $root 'agv/link/orders.py'
$env:AGV_FIELD_MAT_DEPS = Join-Path $root '.venv-agv/Lib/site-packages'
$env:AMQTT_TEST_PATH = Join-Path $root '.venv/broker-deps'
$tools = Join-Path $root '.venv/mqtt-tools'
$env:PATH = $tools + ';' + $env:PATH
$env:MOSQUITTO_EXE = Join-Path $tools 'mosquitto.exe'
$env:OPENSSL_CONF = '.venv/mqtt-tools/openssl.cnf'
& $srv -m unittest -v server.tests.test_team_shelf_reroute_restart_integration server.tests.test_order_metrics server.tests.test_physical_loopback
& $srv -m unittest discover -s server/tests -v
& $srv -m unittest discover -s sim/tests -v
& $agv -m unittest discover -s agv/tests -v
```

## 아직 실행하지 않은 리허설

[UE 준비 절차](twin-baseline.md)를 통과한 실험용 사본에서만 실행한다. `$editor`는 UnrealEditor 실행 파일, `$project`는 빌드한 agvSimulation.uproject의 절대 경로로 지정한다. 각 명령의 종료 코드와 결과를 확인한 뒤 다음 시험으로 진행한다.

```powershell
& $srv -m server.tools.team_shelf_rendered_test --unreal-editor $editor --uproject $project --two-orders
& $srv -m server.tools.team_shelf_rendered_restart_test --unreal-editor $editor --uproject $project
& $srv -m server.tools.team_shelf_rendered_reroute_restart_test --unreal-editor $editor --uproject $project --phase pickup
& $srv -m server.tools.team_shelf_rendered_reroute_restart_test --unreal-editor $editor --uproject $project --phase delivery
$state = Join-Path $root ('.venv/rehearsal-' + [guid]::NewGuid().ToString('N'))
& $srv -m server.tools.order_demo --team-shelves --map server/examples/mat_ssafy_v3_unreal_sim.json --field-config server/examples/field_unreal_v3_sim.json --state-dir $state --editor $editor --project $project
```

우회 증거 검사 4건은 오프라인에서 통과했다. 렌더링 시험에서 실제 우회 이력, 같은 월드의 24칸과 로봇 자세, 동작 ID를 확인해야 한다. 마지막에는 `/order-demo/`에서 두 품목의 부족 확인과 관리자 승인을 거쳐 두 로봇 배정부터 지정 칸의 재고 갱신까지 추적한다. 직접 주문 시험과 분리해 요청·주문·동작 ID를 기록한다.

## 중단과 복구

신규 발행을 중지하고 현재 주문, 점유, 월드, 저장소와 로그를 보존한다. 결과 불명 시 [실물 확인 절차](physical-acceptance.md)를 따른다. 재주문이나 DB 초기화로 복구하지 않는다. 변경을 취소할 때는 의존하는 기능부터 역순으로 검토해 `git revert`한다. 기존 상태 폴더는 일치하는 월드·지도·버전 조합에서만 사용한다.
