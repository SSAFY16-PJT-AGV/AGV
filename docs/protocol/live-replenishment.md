# 실물 재고 보충 연동 제안

기존 `feature/control-dashboard`의 FastAPI와 Mosquitto, 팀 v3 맵, 로봇의
`serve --tasks` 및 Unreal 메시지를 사용한다. 기존 관측 토픽은 계속 제공한다.

`vision/shelf/{shelf_id}`는 팀 설계의 비전 토픽이다. 실제 슬롯 데이터는 QoS 1,
non-retained JSON으로 발행한다. `captured_at`은 UTC Unix 초다.

```json
{"camera_id":"pi-n02","capture_id":"capture-123","captured_at":1797872400.0,
 "shelf_id":"N02","slots":[
 {"slot_id":5,"state":"occupied","product_type":"milk","marker_id":30},
 {"slot_id":6,"state":"empty","product_type":null,"marker_id":null},
 {"slot_id":7,"state":"unknown","product_type":null,"marker_id":null},
 {"slot_id":8,"state":"unknown","product_type":null,"marker_id":null}]}
```

고정 카메라는 `unknown` 판정을 유지할 수 있고, 해당 칸의 보충을 생성하지 않는다.
서버에서는 카메라 ID와 선반 대응, 메시지 중복, 관측 시각 및 네 칸의 ID를 검사한다.

실물 로봇 `state`에는 `task_capabilities`를 추가하는 제안이다. `observe`는
선반 작업 실행기, `pick_place`는 실제 팔 함수를 구성한 경우 true다.
예: `"task_capabilities":{"observe":true,"pick_place":true}`.
실물 배차는 `pick_place=true`의 최신 상태에서만 자동 주문을 준비한다.
이는 실제 팔의 동작 검증을 대신하지 않는다. 현장에서 구동기를 확인한 뒤 켠다.

`order`, `event`, `task`, `shelf`의 기존 형식은 유지한다. 서버는 기존 v3
맵의 실제 대기 지점까지 하나의 전체 경로를 예약한다. 발행 전 영속 장부를
기록하고, 수신 확인과 동일 주문·세션의 정지 및 작업 결과를 대조한다.
불명 결과는 슬롯과 경로 점유를 유지한다. 반복 경로·중간 대기점·실물
자동 우회 및 서버 재시작 후 무인 재개는 추가 현장 검증 대상으로 남는다.

Unreal에는 실제 `robot.state`, 성공한 `robot.action`, `shelf.inventory`를
기존 `/ws/digital-twin` 주소의 명시적 실물 모드 또는 `/ws/live-digital-twin`
주소에서 전달한다. 위치는 기존 실물 맵 투영을 사용한다. 재고의 기준은
서버의 실제 카메라 관측과 검증한 실물 작업 결과다.
