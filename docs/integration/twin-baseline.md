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

Content의 LFS 포인터 472개가 가리키는 원본은 총 1,015,425,726바이트다. 추출본에는 포인터만 있다. UE 5.7 에디터를 찾지 못해 LFS 바이너리 및 장면, 빌드, 24칸 렌더링과 실제 WebSocket 동작은 검증하지 못했다. 이 폴더는 패치 대조 전용이다. 실험용 에디터 사본에는 LFS 원본과 mat_ssafy_v3_unreal_sim.json, create_v3_unreal_scene.py, create_team_shelf_ue_scene.py, verify_team_shelf_ue_scene.py가 필요하다.
