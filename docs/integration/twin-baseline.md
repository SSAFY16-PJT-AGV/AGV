# 6선반 UE 소스 기준

- main 5d0e161의 server.tests.test_v3_unreal_patch_stack 및 server.tests.test_team_shelf_unreal_patch_stack 두 시험이 3.172초에 통과했다.
- ce23ec88f8caceb90eaea73931801bb7d0ff99bd를 독립 폴더 AGV-twin-baseline에 추출했다. server/docs의 다음 패치를 각각 git apply --check로 확인한 뒤 순차 적용했다. 1번과 6번은 --unidiff-zero를 사용했다.
1. unreal_local_auth.patch
2. unreal_action_ack.patch
3. unreal_action_position_guard.patch
4. unreal_shelf_inventory.patch
5. unreal_world_recovery.patch
6. unreal_pickup_inventory.patch
7. unreal_v3_scene_guard.patch
8. unreal_v3_display_scale.patch
9. unreal_v3_camera.patch
10. unreal_team_slot_milk_pilot.patch
11. unreal_team_shelf_four_product.patch

## 복구한 파일과 최신 UE 소스

| 독립 사본 | 원본 폴더와 해시가 일치한 파일 | GitHub LFS에서 추가 확보 | SHA-256 일치 |
|---|---:|---:|---:|
| AGV-twin-baseline · 위 11개 패치 비교용 | 327 | 145 | 472 / 472 |
| AGV-twin · integration/twin-v3 | 423 | 6 | 429 / 429 |

각 포인터의 객체 ID와 복구한 파일의 SHA-256을 비교했다. 두 사본은 원본과 Content를 공유하지 않는다. 최신 사본은 `git lfs fsck --objects HEAD`를 통과했고 기반 커밋 대비 Content 변경이 없다.

최신 사본은 `feature/digital-twin`의 `7b08c2522e90126e4dc5a2d6680de60783627a27`에 `9d57ee2`, `ab7151ed8308877088d8b7edf71e5a128f2cc7d3`을 순서대로 적용했다. 세션 인증, 선반 상태와 동작 응답, 로봇 위치와 V3 표시 배율 및 자동화 시험을 소스에 반영했다. 위 11개 패치를 다시 적용하지 않는다.

## 에디터에서 남은 검증

이 PC에서 UE 5.7 에디터를 찾지 못했다. 두 사본 모두 기본 월드 `warehouse_01`을 유지한다. 이 상태로 V3 주문 시연을 실행하면 안 된다. 기존 사용자 맵과 UI 자산을 보존하고 별도의 실험용 사본에서 다음 순서로 확인한다.

1. Editor 타깃을 빌드하고 최신 소스에서는 `AGV.TeamShelf` 자동화 시험을 실행한다. 누적 패치의 9번째 시점 빌드와 장면 생성도 별도 검증 대상이다.
2. `server/examples/mat_ssafy_v3_unreal_sim.json`으로 실험용 월드를 준비하고 `server/tools/create_v3_unreal_scene.py`, `create_team_shelf_ue_scene.py`, `verify_team_shelf_ue_scene.py`를 에디터에서 순서대로 실행한다. 6선반 24칸, 로봇 두 대, 카메라, 로그와 위험도 표시를 확인한다.
3. [시연 검증 기록](demo-evidence.md)의 픽업·배송 우회와 웹 보충 리허설을 실행한다. 현재 컴파일, 렌더링 및 실제 UE 연결은 미검증이다.
