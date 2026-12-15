# V3 에디터 수신 전용 스트림

[통신 설계](../../docs/design.md)와 [실물 관측 가이드](physical_observations.md)의 MQTT 메시지를 유지한다. 여기서 제안하는 `editor.v1`은 PC 내부에서만 쓰는 화면 표시 형식이다. 팀의 실물 운행 규격 합의와 현장 검증은 별도로 남아 있다.

## 실행

이 작업 환경에는 저장소와 같은 상위 폴더에 별도 UE 5.7 프로젝트 `AGV-editor`가 있다. 서버 의존성은 저장소의 `.venv`에 설치한다. 에디터 Python은 이 환경에서 WebSocket 클라이언트를 읽는다. 서버 저장소만 복제하면 관제 레벨과 실행기는 포함되지 않는다.

| 에디터 실행 옵션 | 서버 동작 | 1호와 2호의 입력 |
|---|---|---|
| `-Mode Replay` | 실행기가 전용 루프백 서버를 연다. 기본 포트 18765, MQTT 미사용 | [42초 합성 경로](../examples/editor_routes.json), 모의 점유·거리·단절 |
| `-Mode Simulation` | 이미 실행 중인 서버의 `AGV_TWIN_EDITOR_MODE=SIMULATION` | `sim-r1`, `sim-r2` |
| `-Mode Physical` | 이미 실행 중인 서버의 `AGV_TWIN_EDITOR_MODE=PHYSICAL` | `physical-1`, `physical-2` |

저장소 루트에서 아래와 같이 재생한다. 이 모드에는 실제 장비나 MQTT 설정이 필요 없다. 종료하고 곧바로 다시 열 때는 이전 서버가 자동 종료될 때까지 약 45초 기다리거나 `-Port`로 별도 포트를 사용한다.

```powershell
& ../AGV-editor/Open-Live.ps1 -Mode Replay
```

실시간 입력은 [서버 실행 안내](../README.md)에 따라 **해당 환경의 MQTT 관측 설정을 먼저 확인**한다. 아래 예시는 격리된 가상 서버를 연다. 관측 토큰을 설정한 경우 에디터 프로세스에도 같은 환경 변수를 전달한다. 토큰은 파일이나 명령행에 기록하지 않는다.

```powershell
$env:AGV_TWIN_WEBSOCKET = '1'
$env:AGV_TWIN_EDITOR_MODE = 'SIMULATION'
& ./.venv/Scripts/python.exe -m uvicorn server.main:app --host 127.0.0.1 --port 8000 --workers 1 --no-proxy-headers
```

다른 PowerShell에서 `& ../AGV-editor/Open-Live.ps1 -Mode Simulation -Port 8000`으로 연다. 이 명령은 차량이나 가상 월드를 시작하지 않는다. 점유 정보에는 같은 서버의 V3 가상 런타임이 필요하다. 거리 입력은 가상 환경에서만 `AGV_RISK_SENSOR=1`로 연다.

실물 관측은 별도 환경에서 `AGV_TWIN_EDITOR_MODE=PHYSICAL`, `AGV_TWIN_WEBSOCKET=1`, `AGV_PHYSICAL_OBSERVE=1` 및 독립 `AGV_PHYSICAL_DB` 경로를 설정한다. 가상 런타임과 실행 옵션은 끈다. 서버를 시작한 뒤 `& ../AGV-editor/Open-Live.ps1 -Mode Physical -Port 8000`으로 관측한다. 점검용 `OBSERVATION_ONLY`는 연결만 확인하므로 위치가 나오지 않는다. 실물의 예약·거리 정보는 이 버전에서 제공하지 않는다.

## 표시 규칙

- 에디터가 `ws://127.0.0.1:<port>/ws/digital-twin?view=editor-v1`에 직접 연결한다. 서버는 루프백 주소와 Host를 검사하고 Origin 및 전달 헤더를 거부한다. `AGV_OBSERVATION_API_TOKEN`이 있으면 Bearer 인증도 확인한다. 앱 메시지를 보내면 1008로 닫힌다. 주문, 월드 등록 및 동작 결과 보고를 처리하지 않는다. 쿼리가 없는 기존 C++ 경로는 기존 규격을 유지한다.
- 약 0.1초 간격으로 `type=editor.v1`, `map_id=mat_ssafy_v3@v0`, `mode`, `sent_at`(Unix 초), `robots` 두 행을 전송한다. 재생은 `elapsed`와 `duration`(초)을 더한다. 에디터는 모드·지도·전송 시각을 확인한다. 연결이 끊어지면 마지막 좌표를 숨기고 재접속한다.
- 각 행에는 `id`, `link`, `status`, `node`, `position`(m, 각도는 도), `age`(서버 수신 후 초), `battery`, `plan`, `held`, `waiting_for`, `reason`, `risk`가 있다. 미측정 배터리·방향은 null이다. 화면 좌표는 mm, UE 월드 좌표는 cm다. 위치 수명은 1초이며 오래된 상태, 다른 지도, 단절된 장비에 좌표를 붙이지 않는다.
- 계획 경로와 점유는 구분한다. 현재 노드가 가상 경로에서 한 번만 식별될 때 다음 노드를 읽고, 그 외에는 보고된 다음 노드와 해제 한계를 사용한다. 가상 서버의 점유와 대기 그래프가 같은 소유자를 가리킬 때만 대기 사유를 표시한다. 패널에는 다음 노드와 점유 노드를 각각 최대 3개까지 표시한다. 점유를 모르면 null이다. 단절 자체로 예약을 해제하지 않는다.
- 위험도는 방향을 포함한 위치와 거리의 서버 수신 시각이 0.25초 이내이고 두 입력 모두 1초 이내인 경우에만 계산한다. 유효 거리는 2cm 이상 199cm 미만이다. 15cm 예시의 위험도는 75다. 누적 위험 지도와 실물 센서 입력은 검증 범위 밖이다.

## 검증

저장소 루트에서 `python -m unittest server.tests.test_editor_stream server.tests.test_editor_broker -v`로 검사한다. 브로커 시험은 [통합 검증 환경](../../docs/integration/demo-evidence.md)에 맞춰 `AMQTT_TEST_PATH`를 지정해야 실행된다. 합성 상태를 루프백 MQTT와 실제 WebSocket으로 보내며, 물리 장비나 팀 브로커를 사용하지 않는다.
