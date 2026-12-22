# Jetson 패치·노드 위치와 디지털 트윈 연동

## Windows에서 실행

1. Git에서 제외한 AGV 폴더의 `.env.pi`에 기존 Pi 설정과 함께 `JETSON_01_SSH_TARGET=사용자명@호스트`를 둔다. 기본 대응은 physical-1 → AGV_01, physical-2 → AGV_02다. 팀에서 다른 MQTT ID를 쓰면 `AGV_JETSON_01`과 `AGV_JETSON_02`로 지정하고 관제와 관측기를 다시 시작한다. 비밀번호는 저장하지 않는다.
2. [start-pi-control.cmd](../../start-pi-control.cmd)를 실행하고 [관제 웹](http://127.0.0.1:8788/control/)을 연다. Pi 연결을 유지한다. 선반 관측을 함께 쓰려면 [카메라 실행](n02_vision.md)을 참고한다.
3. 이미 Jetson이 같은 Pi 브로커로 실제 주행 상태를 보내고 있다면 별도 패치 송신기를 실행하지 않는다. 사용 중인 카메라와 충돌할 수 있다. 송신기가 없는 정지 점검에서는 [start-jetson-patch.cmd](../../start-jetson-patch.cmd)를 실행한다. 두 번째 차량은 `JETSON_02_SSH_TARGET` 설정 후 `start-jetson-patch.cmd --slot 02`를 실행한다.
4. 처음 연결할 때는 해당 Jetson의 신뢰하는 세션에서 `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`를 실행해 지문을 대조한다. Windows SSH 창에서 직접 인증한다. Jetson의 `~/AGV` 아래 팀 코드와 Python 3.6의 OpenCV·GStreamer가 필요하다. 파일을 덮어쓰거나 모터와 서보를 초기화하지 않는다. 종료는 해당 관측 창에서 Ctrl+C다.
5. 카메라가 바닥을 보지 않으면 Jetson 터미널에서 `cd ~/AGV && python3 -m agv.tools.camtool arm --read`로 현재 각도와 기존 주행 자세를 확인한다. 이 명령은 조회 전용이다. 실제 자세 변경은 장비 담당자가 현장에서 확인한다.

| 색 | 주황 | 파랑 | 빨강 | 보라 | 초록 | 노랑 | 분홍 | 하늘 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 노드 | N01 | N02 | N03 | N04 | N05 | N06 | N07 | N08 |

선반과 상품의 마커를 로봇 위치로 변환하지 않는다. 색 패치 인식은 주행용 카메라 자세와 현장 색 보정에 의존한다. 다른 물체가 화면 아래의 인식 영역을 차지하면 오검출할 수 있다.

## Unreal 관측 모드

같은 저장소의 [feature/control-twin](https://github.com/SSAFY16-PJT-AGV/AGV/tree/feature/control-twin) 브랜치를 관제 폴더 옆에 준비한다. 이미 해당 작업 폴더가 있으면 복제를 생략한다. 관제 저장소 루트에서 실행한다.

```powershell
git clone --single-branch --branch feature/control-twin https://github.com/SSAFY16-PJT-AGV/AGV.git ../AGV-Twin
git -C ../AGV-Twin lfs pull
```

UE 5.7로 `../AGV-Twin/agvSimulation.uproject`를 빌드한다. 관제 웹을 먼저 시작한 뒤 [start-jetson-twin.cmd](../../start-jetson-twin.cmd)를 실행한다. 이 실행기는 이전 관제용 8789와 기본 8788 순으로 API를 확인하고 `AGV_MAP_TRACKING=1`, `AGV_VISION_URL`을 에디터에만 전달한다. 에디터나 프로젝트가 다른 위치라면 `--editor`와 `--project`로 경로를 지정한다. NewMap에서 Play를 누르고 위치가 확인된 AGV와 관제 지도를 대조한다.

기존 모의 주문 소켓은 이 모드에서 꺼진다. 실물 서버가 보낸 최근 노드는 바로 표시하고 진행률이 있는 구간만 보간한다. 방향을 모르면 차체의 이전 회전을 유지하고 2D 화살표는 숨긴다. 테스트 이름은 `AGV.Tracking.JetsonReports`다.

## 관측 규격 제안

설계 3장의 `agv/{id}/state`와 `agv/{id}/conn`을 그대로 구독한다.
Jetson의 검은 선 주행과 색 패치 인식이 위치 정보의 출처다. Pi의 선반·상품 카메라는 별도로 동작한다.
관제 GET /control/status의 `vision.tracking`과 /ws/vision/n02의
`vision.observation` 안 `data.tracking`에 같은 관측을 추가한다. 선반이 가려지거나
카메라가 꺼져도 차량 관측은 계속된다. 주문, 모터, 구역 예약, 재고에는 쓰지 않는다.

```json
{"map_id":"warehouse_01","state":"live","robots":[{"agv_id":"AGV_01","robot_id":"physical-1","current_node":"N01","source":"node","captured_at":1770000000.125,"x":0.466,"y":0.148,"yaw":null}]}
```

- `captured_at`은 상태의 `ts`(Unix 초)를 사용하며 이를 보고하지 않는 구형 로봇은 PC 수신 시각을 사용한다. 로봇과 PC의 시계를 동기화해야 한다. 1.2초 이상 지연되거나 PC보다 0.25초 넘게 앞선 보고는 위치를 갱신하지 않는다. 만료, 연결 해제, 오류, 미지원 맵이면 위치를 숨긴다. 다른 상태는 waiting, stale, disconnected, invalid이며 robots는 비어 있다.
- `node`는 마지막 보고 노드, `patch`는 색으로 대응한 지점, `pose`는 Jetson 진행률로 트윈 경로에서 계산한 추정 위치다. 단위는 m이며 yaw는 +x에서 +y로 도는 방향이 양수인 각도(도)다. 방향 미보고 시 null이다.
- `mat_ssafy_v3@v0`은 같은 이름의 노드에 대응한다. 트윈의 곡선과 실물 도안이 달라 구간 진행률을 트윈 선분 길이에 따라 옮긴다. `mat_ssafy_v2@v0`은 공통인 6색 패치와 해당 목적지만 지원한다. 미확인 분기점은 표시하지 않는다.

## 모터를 켜지 않고 색 패치 확인하기

팀의 serve 모드는 모터 활성화를 요구한다. 정지 점검용 송신기는 Jetson의 agv.linecam과 agv.hw 카메라만 사용한다.
PC가 SSH로 색과 검은 선 유무만 받아 Pi의 `vision/jetson/{robot_id}/patch`에 QoS 0, retain=false로 전달한다.
실제 주행 상태와 연결 보고를 대신 발행하지 않는다. AGV_PASSIVE_PATCH=1일 때만 이 관측을 사용한다.

```json
{"map_id":"mat_ssafy_v3@v0","captured_at":1770000000.125,"color":"blue","line":true}
```

색은 지도에 있는 소문자 8개 또는 null이다. 위치는 카메라가 바라보는 색 패치의 중심이다.
차체 중심이나 자세의 실측값은 아니다. 검은 선만 보이면 위치를 비우고 연결 상태만 보여 준다.
유효하고 최근인 주행 상태가 동시에 들어오면 주행 상태를 우선한다. 관제의 tracking.patch_readers에는
수신 중인 reader의 robot_id, color, line만 표시한다.
