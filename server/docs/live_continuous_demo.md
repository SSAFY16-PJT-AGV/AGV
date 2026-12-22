# 고정 카메라 한 대의 연속 물류 검증

[기존 가상 물류 시험](live_pipeline_demo.md)과 같은 Python 환경을 사용한다.
기본 브로커는 격리된 aMQTT이며 실제 Mosquitto도 선택할 수 있다.

AGV 저장소 루트에서 실행한다.

```powershell
.\start-live-continuous.cmd
```

원하는 경우 출력 경로를 `--out`, 최대 작업 시간을 `--timeout`으로
지정한다. 기본 출력은 `data/live-continuous-날짜-시간/`이며, 웹 포트를
생략하면 사용 가능한 루프백 포트를 할당한다. 기존 브로커와 장비는 사용하지
않는다. 관제 웹과 Unreal을 함께 확인하는 경우 시작 지연 동안 연결한다.
Unreal의 네이티브 Origin/토큰 연결이 필요한 경우 기존 시험과 동일하게
새 `AGV_TWIN_UNREAL_TOKEN`을 설정하고 `--unreal-auth`를 추가한다.

실제 PC 네트워크를 통한 MQTT 통신을 확인하려면 Mosquitto와 OpenSSL을
준비하고 현장 PC의 사설 IPv4를 `--broker-host`로 지정한다. 시험 전용
TLS 인증서, 관제·로봇·카메라 계정과 토픽 권한을 생성한다.

```powershell
$env:AGV_TWIN_UNREAL_TOKEN = .\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"
.\.venv\Scripts\python.exe -m server.tools.live_continuous_demo --mosquitto-exe 'C:\path\to\mosquitto.exe' `
  --openssl-exe 'C:\path\to\openssl.exe' --broker-host 192.168.0.11 --web-port 8788 --unreal-auth
```

이 방식은 관제 PC의 지정 주소에 새 브로커를 열고 카메라·로봇·관제가
모두 그 주소로 직접 접속한다. 검증을 종료하면 브로커와 임시 시험 인증
파일을 정리한다.

N02 고정 카메라 한 대가 가상 창고의 실제 상태를 사용해 빈 칸과 우유
ArUco 영상을 생성하고, 기존 선반 인식기가 분류한 관측을 계속 MQTT로
전송한다. N01과 N06은 로봇이 직접 관측한다.
로봇은 현장 예시와 같은 N07 위치 및 E11 진입 방향에서 시작한다.
기본 회귀 시험의 로봇 상태 허용 시간은 3초다. 외부 트윈 접속을 기다리는
시연에서는 가상 로봇의 선반 영상 렌더링과 Unreal이 같은 PC에서 실행되므로
가상 로봇 상태에만 10초를 적용한다. 실물 설정과 기본 시험은 변경하지 않는다.

1. N01 관측, 충전 스퍼 D07로 이동, 입고 슬롯 1 집기
2. N02 슬롯 5 적재
3. N06 관측, N02 슬롯 5 집기
4. N06 슬롯 21 적재

서버는 카메라 관측 5초, 로봇 상태 3초의 현장 신선도 기준으로 자동
보충과 배송을 계획한다. 두 작업의 실제 MQTT 결과가 완료되고 슬롯
예약이 해제되며, Unreal 규격 WebSocket에서 네 집기·적재 액션과
각 재고 변경 순서를 확인해야 통과한다. 계속 실행되는 관제 로직은
두 작업이 완료된 직후 다음 N01 관측 경로를 배정할 수 있다. 이 경우
시험 기록에 다음 관측 경로를 그대로 남긴다.

- `run.json`의 `passed`, 두 작업, MQTT 결과·이벤트 ID, 슬롯 및 경로 예약 이력,
  두 Unreal 메시지 검증 결과
- `camera.jsonl`의 N02 슬롯별 관측, `timeline.jsonl`의 관제 상태·신선도 변화
- `twin.jsonl`의 수신 WebSocket 원문, `robot/`의 가상 로봇 기록과 창고 상태
- `final-status.json`의 완료 시점 관제 상태

검증 종료 후 시험용 서버, 브로커, 가상 로봇이 정리된다. 실물 카메라 보정,
팔 구동, 실제 매트 주행과 Unreal 화면 렌더링 검증은 현장 장비가 준비된
후 수행한다.
