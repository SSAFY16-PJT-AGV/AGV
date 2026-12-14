# 2026-12-14 격리 시연 검증

## 주문과 복구

- CPython 3.12.16, AMQTT 0.11.3, Windows 루프백에서 server.tests.test_team_shelf_order_slots, test_team_shelf_twin_protocol, test_team_shelf_synthetic_replenishment_mqtt, test_team_shelf_web_idempotency 20개가 40.868초에 통과했다. 합성 부족 관측 → 승인 → MQTT 작업과 요청 키 중복 처리를 검사했다. 실제 YOLO 결과는 측정하지 않았다.
- server.tests.test_team_shelf_reroute_restart_integration, test_sim_reroute_terminal_restore, test_order_metrics 12개가 72.861초에 통과했다. WebSocket 월드 대역을 유지하고 N04에서 시험용으로 지연시켜 주스와 우유를 서로 다른 로봇에 배정했다. 픽업 다중 구간 우회 완료, 동작 4회, 서버 프로세스 재시작 직후 4회 유지, 휴지 주문 후 총 6회를 확인했다. 배송 우회는 종료 상태 복원 시험 범위다.
- sim/tests 전체 172개가 18.112초에 통과했다. ESP32 관측은 가상 위치와 합성 15cm를 사용해 격리 브로커 → FastAPI → WebSocket에서 AGV_01의 위험도 75를 확인했다. 실제 센서나 모터는 사용하지 않았다.
- 시나리오 근거는 로컬 sensor-and-demo0~3.log와 f1-probe.log에 남겼다. 시험 시간은 배송 소요 시간이 아니다. 렌더링, 화면 확인, 운영 지표, 실물 재고 변화량은 미측정이다.
