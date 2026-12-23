# 서버 주문으로 원호형 선반에서 집고 놓기

물건을 드는 코드는 [ArcShelfController.run_stage](task/arc_shelf.py)에 있다.
`close`에서 4번 집게를 물품별 목표로 닫고, `lift`에서 2번 어깨를 올린다.
`verify_lift`에서는 원래 칸이 비었고 같은 물건이 집게에 있는지 새 관측으로 확인한다.
실험대 전용 좌표나 Jupyter 세션에 의존하지 않는다.

이 문서는 집게를 조작하는 `load`·`unload` 작업에 적용한다. [칸 번호로 팔 자세만 준비하는 명령](SLOT_POSE.md)은
집게를 움직이거나 물품을 들어 올리지 않는다. 해당 명령에는 선반 관측이나 이 문서의 파지 판정이 필요 없다.

## 들기 성공을 확인하는 시점

`step_ticks`는 한 번에 변경할 서보 목표의 최대 간격이다. 물품이 선반에서 떨어지는 시점은 칸과 물품에 따라 달라질 수 있다.
제어기는 2번 축을 실측한 `lift_q2`까지 올리며, 각 증분 사이에 같은 선반과 칸을 새로 관측한다.

| 시점 | 원래 칸의 `state` | 집게의 `carrying` | 다음 동작 |
| --- | --- | --- | --- |
| 집게를 닫고 상승하기 직전 | 주문한 물품 | `None` | 접촉을 확인하면 상승 시작 |
| 상승 중 물품이 선반에 남아 있을 때 | 주문한 물품 | `None` | 접촉을 유지하면서 다음 증분으로 진행 |
| 상승 중 물품이 선반에서 분리된 뒤 | `empty` | 주문한 물품 | 이후에도 분리 상태가 유지되어야 상승 계속 |
| 목표 높이에서 정지한 뒤 `verify_lift` | `empty` | 주문한 물품 | 새 관측과 서보 피드백이 일치해야 집기 성공 |

상승 도중의 판정은 내부에서 `lift_progress`로 구분한다. 서버 명령이나 작업 단계는 추가되지 않는다.
분리가 마지막 높이에서 처음 확인돼도 된다. 먼저 분리된 물품이 선반으로 돌아오거나, 물품이 바뀌거나,
칸이 `unknown`이 되면 추가 이동을 중단한다. 칸의 물품 마커가 사라진 것만으로는
[빈칸을 확정할 수 없다](../docs/perception/shelf-perception.md).

- 상승 전부터 마지막 확인까지 `gripped=True`와 `path_clear=True`가 필요하다. `supported`를 제공하면
  물품이 아직 선반에 있을 때는 `True`, 분리된 뒤에는 `False`여야 한다.
- 4번 축의 목표와 접촉 구간을 각 이동 직후와 관측 처리 후에 확인한다. 마지막에는 2번 축 목표가
  `lift_q2`와 일치하고 실제 위치 오차가 5틱 이내여야 한다.
- 서보가 멈춘 뒤 수신한 새 프레임만 쓴다. 다음 프레임을 기다리는 제한 시간은 1초다.
  관측 처리와 서보 재확인을 마칠 때 프레임 수신 후 0.5초가 지나면 해당 관측을 사용하지 않는다.
  실물에서는 카메라 지연과 서보 응답 시간을 함께 측정한다.
- 확인이 끊기면 `arm_state_unknown`으로 대기한다. 실제 집게와 물품 상태를 확인하기 전에는 재시도하지 않는다.

## 서버 주문

기존 [선반 작업 규격](../docs/protocol/shelf-task.md)의 `action_at_end`에 아래 객체 하나를 넣는다.
N02 선반 앞 D02에서 정지한 뒤 3번 칸의 우유를 집는 예다.

```json
{"type":"load","shelf":"N02","slot":3,"item":"milk"}
```

같은 지점을 전체 칸 번호로 지정하면 아래와 같다. 둘 중 하나만 보낸다.

```json
{"type":"pick","slot_id":7,"product_type":"milk"}
```

다음 주문에서 N02의 빈 1번 칸에 놓으려면 아래 동작을 사용한다.

```json
{"type":"unload","shelf":"N02","slot":1,"item":"milk"}
```

서버는 칸과 물품을 지정한다. 서보 목표와 속도는 로봇에서 관리한다.
기존 주문 처리기가 중복 주문을 걸러내고, 경로의 마지막 정지 지점에서만 작업을 시작한다.
한 주문은 한 번의 집기 또는 놓기다. 앞선 집기의 성공을 확인한 뒤 놓기 주문을 보낸다.

1. [decode_action](link/task_msgs.py)이 칸 번호와 경로 끝점을 대조한다.
2. [TaskExecutor](task/executor.py)가 관측한 물건 또는 빈칸을 확인하고 집기·놓기 명령을 만든다.
3. [OnboardCommandCycle](task/onboard_command_cycle.py)이 한 번에 한 동작만 실행한다.
4. [ArcShelfController](task/arc_shelf.py)가 해당 로봇의 [교정 기록](TEACH_SHELF.md) 중
   선반과 칸별로 가장 최근의 `grasp`를 읽는다. 높이를 확보한 뒤 받침 방향과 팔 뻗기, 카메라를 맞춘다.
   놓을 때는 목적지의 `place`와 그 칸의 `grasp`에 저장된 열림 폭을 사용한다.
5. 집기와 놓기가 확인되면 실행기가 선반을 다시 관측한다. 기존 링크가 `task` 결과와 `carrying` 상태를 보낸다.
   동작 도중 확인이 끊기면 `arm_state_unknown`에서 대기하고 자동 재시도하거나 집게를 열지 않는다.
   이 상태는 정상 완료가 아니다. 마지막 서보 목표가 남을 수 있어 실제 정지와 파지 상태를 확인해야 한다.

## JetBot 연결 조건

[run_arc_server](task/onboard_server_entry.py)는 로봇 쪽 시작 함수다. 기본값은 `enabled=False`다.
일반 `agv.explore --tasks`만 실행하면 이 제어기는 연결되지 않는다.
장비별 시작 코드에서 다음 인수를 제공한다. 예시의 변수들은 현장 시작 코드가 준비한다.

```python
from agv.task.onboard_server_entry import run_arc_server

run_arc_server(argv, robot_id, calibration, observe_target, permitted,
               enabled=commissioned)
```

- `argv`는 기존 주행기의 지도, 시작 지점, 카메라 등 현장 인수다. 시작 함수가 `--mode serve --tasks --robot`과 ID를 추가한다.
  차체 모터를 켜는 인수는 자동 추가하지 않는다.
- `agv/config/robots/<ID>/arc_shelf.json`에는 사용하는 선반과 칸의 실측 기록이 필요하다.
  프로그램을 시작할 때 한 번 읽는다. 미등록 칸에 다른 칸의 값을 대입하지 않는다.
- `permitted()`는 해당 작업의 유효성, 제어 연결, 정지 요청, 차체 정지와 경로 상태를 현장에서 확인하는 함수다.
  실행 중 허가가 사라지면 추가 쓰기를 중단한다. 포트 단독 점유도 별도로 검사한다.
- `calibration`은 현장 실측 사전이다. 축 번호 키는 문자열이다.

| 키 | 의미 |
| --- | --- |
| `robot`, `measured` | 로봇 ID와 실측 완료 여부 |
| `camera_pose`, `tolerance_mm`, `tolerance_deg` | 관측 좌표계 식별자와 기준점·방향 허용 오차 |
| `bounds`, `speeds` | 1~5번 축별 허용 틱 구간 [최소, 최대]와 검증된 속도 레지스터 값. 속도와 토크는 변경하지 않는다. |
| `lift_q2`, `step_ticks` | 회전과 들기에 사용할 2번 축 높이와 한 번에 계획할 증분(1~10틱) |
| `grips` | 물품명별 4번 축 닫기 목표 `goal`과 접촉 실측 구간 `contact` [최소, 최대] |
| `place_at_grasp` | 같은 위치에서 놓기가 검증된 경우에만 `true`로 설정하면 `place`가 없는 칸에서 그 칸의 `grasp` 사용 |
| `camera_poses` | 높이를 확보한 상태에서 이동이 검증된 [1번 틱, 5번 틱] 쌍의 목록. 관측·주행 자세와 일치해야 한다. |

`observe_target(sample, cmd)`는 카메라·센서에서 얻은 **독립적인 관측**을 반환해야 한다.
`sample`은 주행 카메라가 보낸 `frame`, `sequence`, `received_at`을 포함한다.
`cmd`는 찾을 대상이다. 주문값이나 집게 틱만으로 관측 결과를 만들지 않는다.

- [validate_target](task/target_binding.py)이 `sequence`, `camera_pose`, `depth_confirmed`, `shelf`,
  `slot`, `slot_id`, `item`, `center_mm`, `yaw_deg`를 대조한다. 물건이 움직여도 원래 칸의 기준점을 추적한다.
- `state`는 해당 칸의 물품명 또는 `empty`, `carrying`은 실제로 들린 물품명 또는 `None`이다.
  `gripped`는 집게와 물건의 접촉 여부다. 들기 시작 전에는 접촉해도 아직 선반에 물건이 있다.
- `path_clear`는 이동 경로, `aligned`는 물건이나 놓을 위치와 집게의 정렬, `supported`는 물건의 받침 여부다.
  각 동작에 필요한 항목은 새 관측에서 확인해야 한다. 내려놓을 때 받침이 확인되기 전에는 집게를 열지 않는다.

현재 저장된 집기 자세만으로는 파지·미끄러짐이나 경로가 확인되지 않는다. 이 저장소에는 해당 장비용
실측 프로필과 센서 판정 함수가 포함돼 있지 않다. 실물 검증 전에는 활성화하지 않는다.

## 장비 없는 검증

저장소 루트에서 아래 명령으로 모의 서보와 합성 프레임을 이용해 확인한다.
테스트의 틱, 속도, 영상 판정은 모의 장비 전용이다.

```sh
python3 -B -m unittest agv.tests.test_arc_shelf agv.tests.test_onboard_target_binding agv.tests.test_onboard_command_cycle agv.tests.test_link.TestOrderBook -v
```

[원호형 선반 테스트](tests/test_arc_shelf.py)는 1~10틱에서 집기와 놓기, 마지막 높이에서의 분리,
분리 후 미끄러짐과 관측 지연, 접촉 범위 이탈, 서버 주문에서 작업 실행기까지의 흐름을 검사한다.
실제 장비의 파지력과 분리 높이는 별도로 검증해야 한다.
