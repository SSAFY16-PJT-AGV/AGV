# 선반 작업 메시지 (로봇 쪽 제안, 2026-11-26)

서버가 로봇에게 "선반 앞으로 가서 어느 칸의 물건을 집어라 / 놓아라 / 보기만 해라"를 시키고, 로봇이 결과와
선반 상태를 보고하는 메시지다. 서버 담당과 아직 맞추지 않은 **로봇 쪽 제안**이다. 형식이 바뀌면
`agv/link/task_msgs.py` 한 파일만 고치면 된다(로봇 안쪽 로직은 `agv/task/`의 객체만 본다).

## 흐름

1. 서버가 기존 주문(`agv/{id}/order`)을 보낸다. 경로는 **선반의 스퍼 끝(D0k)에서 끝나고**, 끝 동작
   `action_at_end`에 선반 작업을 넣는다.
2. 로봇은 지금처럼 이동하고, 해제 노드마다 `rear_clear` 이벤트를 보낸다.
3. 마지막 노드(스퍼 끝)에 서면 선반 작업을 시작한다. 상태 메시지의 `status`가 `WORKING`이 된다.
   - 카메라(1·5번)를 관측 자세로 → 칸 보기(여러 장) → 필요한 칸이 안 보이면 1번을 돌려 다시 보기
   - 할 일 결정 → 팔로 집기/놓기 → 다시 보기(확인) → 주행 자세로
4. 끝나면 선반 관측(작업 전·후, `agv/{id}/shelf`)과 작업 결과(`agv/{id}/task`)를 보낸다.
   그다음 작업이 끝난 것으로 보고 `status`는 `IDLE`이 되어 새 주문을 받는다.
5. 실패해도(칸이 비었음 등) 작업은 끝난 것이다. 로봇은 그 자리에 서 있고, 다음 일은 서버가 정한다.

작업하는 동안 같은 작업의 다른 주문이나 새 주문은 거절한다(`rejected`: "robot is busy with a shelf task").

## 주문의 끝 동작 `action_at_end`

| 필드 | 값 | 설명 |
| --- | --- | --- |
| `type` | `load` \| `unload` \| `observe` \| `none` | 집기 / 놓기 / 보기만 / 없음. 모르는 종류는 무시(지금처럼) |
| `shelf` | `"N01"`~`"N06"` | 선반 = 맵의 선반 패치 노드. 없으면 경로 마지막 스퍼 끝의 부모 패치 |
| `slot` | 1~4 | `load`·`unload`에 필요. 칸 1은 선반을 마주 본 로봇의 왼쪽 |
| `item` | `"milk"` \| `"tissue"` \| `"egg"` \| `"juice"` | 선택. `load`: 이 물건이어야 집음(없으면 아무거나), `unload`: 이걸 들고 있어야 놓음 |

서버 선반 모델(`server/team_shelf_order_slots.py`)의 이름도 그대로 받는다: `type` `pick`/`place`(= `load`/`unload`), `slot_id`(전체 칸 번호 1~24 = 칸 마커 ID, `shelf`·`slot` 대신. N0k의 칸 j = 4(k-1)+j), `product_type`(= `item`). 예: `{"type": "pick", "slot_id": 10, "product_type": "tissue"}`는 N03 칸 2에서 휴지 집기.

```json
{"order_id": "T7", "seq": 1, "map_id": "mat_ssafy_v3@v0",
 "nodes": ["N05", "N08", "N06", "J06", "J07", "N03", "N02", "N07", "N01", "D01"], "released_until": "D01",
 "action_at_end": {"type": "load", "shelf": "N01", "slot": 2, "item": "tissue"}}
```

경로가 그 선반의 스퍼 끝에서 끝나지 않으면 주문을 거절한다(`rejected.reason`에 이유).

## 작업 결과 `agv/{id}/task` (QoS 1)

교시 자세를 사용하는 1호기의 서보 피드백 모드는 선반 마커를 인식하지 않는다.
이 모드는 팔 위치와 집게 접촉 구간으로 명령 수행 여부만 확인한다. 제안 필드
`verification: {"method":"servo_feedback", "payload_confirmed":false}`는
물품의 실제 들림·놓임이 독립적으로 확인되지 않았음을 표시한다. `shelf_state`는
`null`이다. 작업이 불확실하면 `failed`와 이유를 보고하고 로봇의 작업은 복구 전까지
유지한다. 현재 서버 재고 장부는 선반 관측이 없는 성공을 자동 확정하지 않는다.

```json
{"type": "task_result", "event_id": "9a9b77ec8f674d34-t3", "robot_session": "9a9b77ec8f674d34",
 "ts": 1795662394.3, "map_id": "mat_ssafy_v3@v0", "order_id": "T7",
 "action": "load", "shelf": "N01", "slot": 2, "slot_id": 2, "item": "tissue",
 "result": "done", "reason": null, "carrying": "tissue",
 "shelf_state": {"shelf": "N01", "seen": true, "wrong_shelf": null,
                 "slots": [{"slot": 1, "slot_id": 1, "state": "occupied", "product_type": "milk", "item": "milk", "marker_id": 30},
                           {"slot": 2, "slot_id": 2, "state": "empty", "product_type": null, "item": "empty"},
                           {"slot": 3, "slot_id": 3, "state": "occupied", "product_type": "egg", "item": "egg", "marker_id": 32},
                           {"slot": 4, "slot_id": 4, "state": "occupied", "product_type": "juice", "item": "juice", "marker_id": 33}]}}
```

- `result`: `done` | `failed`. `carrying`: 작업이 끝난 뒤 들고 있는 물건(없으면 null). `slot_id`: 작업한 칸의 전체 번호.
- `shelf_state`: 작업 뒤 본 선반(못 봤으면 작업 전).
- `reason`(실패 이유):

| 코드 | 뜻 |
| --- | --- |
| `bad_task` | 칸 번호가 범위 밖 등 |
| `shelf_not_seen` | 선반(그 선반의 칸 마커)을 못 찾음 |
| `wrong_shelf` | 다른 선반의 마커만 보임(`shelf_state.wrong_shelf`에 그 선반) |
| `slot_unknown` | 그 칸을 판단할 수 없음(가려짐, 화면 밖, 마커 중복, 빈칸 근거 부족, 관측 충돌) |
| `slot_empty` | 집을 칸이 비어 있음 |
| `wrong_item` | 집을 칸에 다른 물건 |
| `slot_occupied` | 놓을 칸에 이미 물건 |
| `already_carrying` | 집으려는데 이미 들고 있음(한 번에 하나) |
| `not_carrying` | 놓으려는데 안 들고 있거나 다른 물건을 들고 있음 |
| `arm_unavailable` | 팔 동작이 연결되지 않음(지금 실물: 팔 담당 코드 전) |
| `arm_failed`, 그 밖의 팔 이유(`grip_missed` 등) | 팔이 실패를 알림 |
| `verify_failed` | 동작 후 예상한 상태를 확인하지 못함. 집은 뒤 목표 칸이 `unknown`인 경우도 포함 |
| `timeout` | 팔 동작이 제한 시간(30초)을 넘김 |

## 선반 관측 `agv/{id}/shelf` (QoS 1)

작업마다 작업 전(`before`)과 작업 후(`after`, 보기만이면 없음)에 한 번씩.

```json
{"type": "shelf_state", "event_id": "9a9b77ec8f674d34-t2", "robot_session": "9a9b77ec8f674d34",
 "ts": 1795662390.1, "map_id": "mat_ssafy_v3@v0", "order_id": "T7", "phase": "before",
 "shelf": "N01", "seen": true, "wrong_shelf": null,
 "slots": [{"slot": 1, "slot_id": 1, "state": "occupied", "product_type": "milk", "item": "milk", "marker_id": 30},
           {"slot": 2, "slot_id": 2, "state": "occupied", "product_type": "tissue", "item": "tissue", "marker_id": 31},
           {"slot": 3, "slot_id": 3, "state": "empty", "product_type": null, "item": "empty"},
           {"slot": 4, "slot_id": 4, "state": "unknown", "product_type": null, "item": "unknown"}]}
```

칸마다 서버 선반 모델과 같은 `slot_id`·`state`·`product_type`과, 읽기 쉬운 `item`을 같이 보낸다.

| 필드 | 값 |
| --- | --- |
| `slot` | 선반 안 칸 1~4 (칸 1은 선반을 마주 본 로봇의 왼쪽) |
| `slot_id` | 전체 칸 번호 1~24 (= 칸 마커 ID, 서버 `slot_layout()`과 같음) |
| `state` | `occupied`(물품 식별) \| `empty`([빈칸 확인 조건](../perception/shelf-perception.md) 충족) \| `unknown`(확인 불가 또는 관측 충돌) |
| `product_type` | `occupied`일 때 물건 종류, 아니면 null |
| `item` | 물건 종류 \| `empty` \| `unknown` (위 둘을 한 칸으로) |
| `marker_id` | `occupied`일 때 본 물건 마커 ID |

`{"slot_id", "state", "product_type"}`만 골라 쓰면 서버의 `apply_snapshot` 행과 같은 모양이다. 한 선반의 관측은 전체 24칸 중 4칸에만 해당한다. 물품 마커가 누락되고 빈칸을 따로 확인할 수 없으면 `state=unknown`, `product_type=null`로 전송한다. 이전에 비어 있던 칸도 이번 관측이 `unknown`이면 놓기나 보충의 근거로 쓰지 않는다. 집은 뒤 해당 칸을 확인할 수 없으면 `verify_failed`로 보고한다.

## 상태 메시지 `agv/{id}/state`에 더한 것

| 필드 | 값 |
| --- | --- |
| `status` | 기존 넷(IDLE, MOVING, WAITING, ERROR)에 `WORKING`(선반 작업 중) |
| `carrying` | 들고 있는 물건 종류 또는 null(예전에는 늘 null) |
| `task` | 작업 중이면 `{"action", "shelf", "slot", "phase"}`, 아니면 null. phase: `observe_pose`, `look_before`, `pan`, `act`, `look_after`, `drive_pose` |

## 서버 쪽과 다른 점 / 맞출 것

- 서버 가상 주행 쪽은 `{"type": "load"}`, `{"type": "unload", "shelf": "S2"}`를, 팀 선반 모델(Unreal 슬롯 동작, 11/26~)은
  `pick`/`place`, `slot_id` 1~24, `product_type`, 정지 노드 D0k를 쓴다. 로봇은 둘 다 받고, 칸 관측도 팀 선반 모델 모양으로 보낸다.
  상품→선반은 서버와 같다(우유 N02, 휴지 N03, 계란 N04, 주스 N05, 집는 곳 N01).
- 실물 작업 보고는 아래의 격리 장부에서만 관측한다. 실제 운행 및 재동기화 승인은 별도 절차로 남긴다.
- 기존 `event` 토픽에는 새 종류를 보내지 않는다(서버가 모르는 종류를 오류로 봄). 그래서 토픽을 둘 더 썼다.
- 결과·관측은 QoS 1이라 두 번 갈 수 있다. `event_id`로 중복을 거른다.

## 격리 관측과 인계

`AGV_PHYSICAL_OBSERVE=1`일 때만 서버가 `physical-1`, `physical-2`의 task와 shelf를 QoS 1로 추가 구독한다.
`AGV_PHYSICAL_DB`에는 관측 전용 SQLite 파일을 지정한다. 신뢰하는 주문 장부에서
`bind(robot_id, session, order_id)`로 활성 주문을 등록한다. 독립 관측 시
`AGV_PHYSICAL_BINDINGS`에 로봇 ID를 키로 하고 [세션, 주문 ID]를 값으로 하는 JSON 객체를 제공할 수 있다.
수신 메시지로 세션을 등록하지 않는다. 끊긴 연결은 재등록 전까지 보류한다.

지도는 mat_ssafy_v3@v0으로 한정한다. retained, 다른 주문과 이전 세션은 거부한다.
로봇 ID·세션·이벤트 ID가 같고 토픽이나 내용이 다르면 충돌을 기록하고 인계를 막는다.
task_result에는 seq가 없다. task_result의 shelf_state는 작업 전 관측일 수 있어 별도의
phase=after와 일치해야 한다. 4칸 보고를 전체 24칸 재고 스냅샷에 적용하지 않는다.
unknown, 잘못된 선반, 결측, 상충 결과는 자동 확정하지 않는다.
`AGV_PHYSICAL_EXECUTE=1`은 별도 모의 시험용이다. 실물 송신기는 연결하지 않는다.
