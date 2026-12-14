# V3 통합 계약

| 계약 | 값과 처리 |
|---|---|
| 차량 원본 | `maps/mat_ssafy_v3.json`과 `server/examples/mat_ssafy_v3.json`의 파싱 결과 동일. `mat_ssafy_v3@v0`, 20노드·22간선 |
| 시연 전용 | `field_unreal_v3_sim.json` → `mat_ssafy_v3_simulated_waits.json`, UE 입력 `mat_ssafy_v3_unreal_sim.json`. 가상 대기점을 실물에 적용하지 않음 |
| 단위 | `pos`·`length_mm`는 mm, `x/y`·`length_m`는 m. UE 좌표 변환은 경계에서 한 번만 수행 |
| 선반 | N01 공급, N02 우유, N03 휴지, N04 달걀, N05 주스, N06 자동 배정 제외. 작업 정지점은 각각 D01~D06 |
| 칸 | 전역 `slot_id` 1~24, 차량 `slot` 1~4, UE `slot_index = (slot_id - 1) % 4`. 예시로 5번은 N02의 1번 칸, UE 인덱스 0 |
| 식별자 | 가상 `sim-r1/r2` → `AGV_01/02`. 실물 `physical-1/2`를 가상 ID로 변환하지 않음 |
| 주문 | 최상위 필드는 `order_id, seq, map_id, nodes, released_until, action_at_end` 6개. 로봇의 `load/unload`와 서버의 `pick/place`를 경계에서 변환 |


server.tests.test_v3_integration_contract와 기존 주문·선반 매핑 시험 16개 통과. 방향별 비용 336건의 차이는 0.000001 mm 이내였고 정지점 간 경로 56건을 차량에서 수용했다. 지도 지문 불일치, 좌표 단위 오류, 다른 월드, 순번 재사용 및 칸 충돌은 각각 거부한다. 최초 순번은 1, 노드 2~256개, ID 128자 및 MQTT 주문 64 KiB 이내다.
