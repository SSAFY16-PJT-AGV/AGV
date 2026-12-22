# 팀 브랜치 대조 · 2026-12-22

[AGV 저장소](https://github.com/SSAFY16-PJT-AGV/AGV)의 검토 시점 원격 브랜치 27개를 기준으로 파일 구성, 맵, 로봇·카메라 통신 규격을 대조했다. 아래 커밋은 각 브랜치의 검토 기준점이다.

## 통합 기준

- **서버**는 `feature/live-inventory-control`의 `5d147c4`에서 이어서 개발한다. 기존 `/control/`, 실물 MQTT, SQLite 재고·작업 장부를 유지한다. 후속 변경에서 팀 `a80de5a`의 로그 저장소와 `GET /logs`를 실물 작업 결과에 맞춰 적용한다.
- **Unreal**은 `67a094c`에서 새로 분기한 `feature/live-inventory-twin`에서 팀 관제 자동 연결과 작업 로그 조회를 연동한다. 이 새 브랜치는 아래 27개에 포함하지 않았다.
- **맵**은 실물 주행에 `maps/mat_ssafy_v3.json`(`mat_ssafy_v3@v0`)을 사용한다. Unreal과 팀 물류 서버의 `warehouse_map.json`은 같은 파일이다. 서버는 N01~N06의 칸 번호 1~24를 트윈의 선반 ID와 선반별 인덱스 0~3으로 변환한다.

## 브랜치별 검토

| 브랜치 | 커밋 | 역할과 적용 판단 |
|---|---|---|
| `control` | `61b88e9` | 초기 현장 주행 통합본. v3 이전 주행 흐름을 대조했다. |
| `docs/map-design` | `4fcf0c3` | 맵 생성 설계. 노드와 간선 정의를 참고했다. |
| `docs/mapping-patch-localization` | `f44d2f0` | 색 패치 위치 추정과 맵 형식의 제약을 확인했다. |
| `docs/project-plan` | `ee10f7b` | 팀 설계와 MQTT 토픽의 기준으로 사용했다. |
| `docs/shelf-perception` | `4aa563b` | 선반 인식 방식과 마커 결정 근거를 참고했다. |
| `feature/bench-grip` | `ed68023` | 단독 집기 시험과 서보 정지 확인을 참고했다. 주문용 그리퍼 드라이버는 별도다. |
| `feature/control-dashboard` | `a49b71a` | 기존 관제 웹과 Pi 마커 관측을 실물 통합 화면에서 재사용한다. |
| `feature/control-twin` | `082c0ae` | 카메라·차량 관측 모드의 표시와 접속 절차를 참고했다. |
| `feature/digital-twin` | `f5d751b` | 입고·보관·고객 매대, 칸별 재고, 집기·적재 표현을 계승한다. |
| `feature/field-run` | `7c57509` | v3 주행과 선반 작업 메시지를 대조했다. 작업 가능 여부 보고가 추가로 필요하다. |
| `feature/goto-nav` | `ca3eae5` | 목표 노드 주행의 초기 구현. 현재 실물 주문 처리는 후속 코드를 사용한다. |
| `feature/live-inventory-control` | `5d147c4` | 서버 기준 브랜치. 두 관제탑과 선입선출 줄별 수량을 검증된 작업 결과에 연결한다. |
| `feature/live-replenishment-integration` | `c2be915` | 실물 카메라·로봇·관제 통합의 기반. 한 카메라가 여러 보관대를 보는 기능은 후속 브랜치에 있다. |
| `feature/live-replenishment-twin` | `67a094c` | 트윈 기준 브랜치. 로봇이 없어도 서버가 확인한 선반 상태를 표시한다. |
| `feature/map-v3` | `389e721` | 현장 매트와 노드 ID의 기준. 실물 서버와 v3 맵 파일이 같다. |
| `feature/physical-review-safeguards` | `ce53357` | 통신 단절 후 장부 대조 절차를 참고했다. 불명 작업은 자동 재시작하지 않는다. |
| `feature/pick-place` | `70c2d09` | 로봇의 선반 관측과 작업 결과, 전역 칸 번호를 재사용한다. |
| `feature/risk-map-v2` | `d779f9d` | 위험도 지도와 WebSocket 표시용이다. 실제 이동 판단은 로봇과 서버가 담당한다. |
| `feature/robot-mqtt` | `ad6d85f` | 주문·상태·경로 이탈 보고의 원형. 선반 작업은 후속 구현이 필요하다. |
| `feature/robot-recovery` | `c85a11f` | 재접속 차단과 재동기화 검증을 참고했다. v3 맵 이전 코드다. |
| `feature/robot-recovery-integration` | `da794a6` | v3 주행과 재연결 처리의 결합을 확인했다. 선반 작업 메시지가 없다. |
| `feature/server-communication` | `1bf0279` | 관제 통신·경로 예약과 트윈 연동 코드를 이어 쓴다. |
| `feature/server-logistics-and-logging` | `a80de5a` | 물류 시연의 SQLite 로그 저장소와 증분 조회 API를 선별 적용한다. 성공 기록은 실물 작업 검증을 거친다. |
| `feature/server-physical-robot` | `45a6318` | 실물 로봇 통신 시험과 브로커 메시지 순서를 참고했다. |
| `feature/shelf-perception` | `d78a5b5` | 선반 6개와 칸 마커 1~24, 상품 마커 30~33의 배정을 유지한다. |
| `feature/topo-mapping` | `9b37cdc` | 초기 경로 탐색·매핑 구현. 현재 서버는 팀 확정 v3 맵을 읽는다. |
| `main` | `5d0e161` | 팀 병합 기준점. 로봇의 `task_capabilities` 보고는 실물 통합 브랜치에 있다. |

## 실물 연결 전 확인

- 관제탑 1은 고객 매대 N06, 관제탑 2는 보관대 N02~N05를 보정한 뒤 같은 브로커의 `vision/shelf/{shelf_id}`로 보낸다. 연습용 `vision/markers/N02`는 재고를 바꾸지 않는다.
- [두 관제탑 설정](../examples/live_two_towers.json)은 로봇 등록과 자동 배차가 꺼져 있다. Jetson의 맵·로봇 ID·작업 가능 여부, 서보 정지와 장비별 보정을 확인해야 한다. 검토한 브랜치에 주문용 `agv/task/grip.py`가 없어 실물 집기와 적재는 미검증이다.
- 집기 직후 빈칸을 확인하기 전에 다음 상품이 전진하면 성공을 판정할 수 없다. [실물 보충 안내](live_replenishment.md)에 따라 다음 상품의 전진을 늦추거나 별도 센서로 집기를 확인해야 한다.
