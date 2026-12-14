# 스마트 마트 물류 자동화 시스템

AGV 주행, 재고 인식, 관제 서버와 디지털 트윈을 함께 개발하는 팀 저장소입니다.

## V3 통합 검증 · 2026-12-14

검증한 AGV 코드 `ffdff3c`과 별도 Unreal 소스 `ab7151e`의 범위와 재현 방법은 [시연 검증 기록](docs/integration/demo-evidence.md)에 정리했습니다. [V3 규격](docs/integration/v3-contract.md)과 [Unreal 사본 준비](docs/integration/twin-baseline.md)를 함께 확인하세요.

현재 확인한 범위는 격리된 가상 주문과 모의 통신입니다. UE 5.7 빌드와 화면 리허설, [실물 전환 검증](docs/integration/physical-acceptance.md)이 남아 있습니다. 실물 실행은 기본으로 꺼져 있습니다.

## 구성

[설계 문서 v0.3](docs/design.md)의 아키텍처를 따라 구성요소별로 최상위 폴더를 둡니다. 폴더는 해당 작업을 시작할 때 만듭니다.

| 폴더 | 내용 | 상태 |
| --- | --- | --- |
| `agv/` | JETANK 차체 제어, 라인 주행, 색 패치·분기 검출, 선반 마커 PnP, MQTT 어댑터 | #58(`feature/field-run`)에서 진행 중: 라인 주행, goto, MQTT serve |
| `server/` | 중앙 관제 서버: 작업 배정, 경로, 구역 예약, MQTT 로거 | `feature/server-communication`에서 진행 중 |
| `mapping/` | 탐색 기반 매핑: 캘리브레이션, 관측 수집, pose graph 최적화 | #58(`feature/field-run`)에서 진행 중(위상 맵·뷰어, 도안 맵) |
| `vision/` | 판매대 고정 카메라 YOLO 재고 감지 | 예정 |
| `sim/` | Python 가상 AGV, 로그 재생기 | `feature/server-communication`(가상 AGV), #58(`sim/mat/` 가상 매트 카메라) |
| `maps/` | 맵 JSON (샘플, 실측) | #58에 실제 매트 맵(`mat_ssafy_v2.json`)·시뮬레이션 예시 |
| `docs/` | 설계 문서, 로드맵, 보조 문서(`docs/mapping/`) | main에 있음 |

- 언리얼 디지털 트윈은 바이너리 에셋(Git LFS) 때문에 별도 레포로 관리합니다. 메시지·맵 JSON 규격은 이 레포의 `docs/design.md`를 기준으로 합니다.
- 녹화 영상, 실측 로그 같은 대용량 데이터는 git에 올리지 않고 팀 드라이브로 공유합니다.

## 문서

- [docs/design.md](docs/design.md): 설계 문서 v0.3 (아키텍처, MQTT 규격, 맵 데이터, 협동 매핑, 충돌 방지)
- [docs/roadmap.md](docs/roadmap.md): 8주 로드맵, GitHub Milestone·Issue 운영 계획
- [docs/mapping/patch-localization.md](docs/mapping/patch-localization.md): 색 패치 기반 위치 추정·매핑 (바닥 노드의 기본 방법)
- [docs/mapping/map-schema.md](docs/mapping/map-schema.md): 맵 JSON 형식 통일 제안 (서버·트윈·탐색기)
- [CLAUDE.md](CLAUDE.md): Claude Code 작업 시 공유하는 프로젝트 맥락·제약·규칙
