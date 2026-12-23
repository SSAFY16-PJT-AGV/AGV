# 2호기 단독 집기 검사

## 장비 없이 계산

저장소 루트에서 NumPy와 OpenCV가 설치된 Python으로 실행한다. 가상환경을 사용한다면 해당 환경의 Python을 선택한다.

```powershell
python -B -m agv.tools.benchgrip grip --robot physical-2 --dry-run
python -B -m unittest agv.tests.test_benchgrip agv.tests.test_benchgrip_live
```

기본 입력은 146mm 받침에 놓인 40mm 상자와 우유 마커 30번을 합성한 영상 세 장이다. `look`은 위치를 추정하고 `reach`는 접근 각도를 계산한다. `grip`은 물체에 접근해 들어 올린 뒤 제자리에 놓는 순서의 각도를 계산한다. `--dry-run`을 생략해도 계산만 한다. 실제 카메라·서보·모터·MQTT에는 연결하지 않는다.

사진이 있으면 원래 촬영 자세의 1번·5번 서보 각도를 각각 `--pan`과 `--tilt`에 넣는다. 아래는 관측 자세 기본값을 사용한 예시다.

```powershell
python -B -m agv.tools.benchgrip look --robot physical-2 --camera "image:raw_*.png" --id 30 --pan 0 --tilt -25
```

각 사진에는 선택한 상품 마커가 하나만 있어야 한다. 손상된 사진, 마커 누락·중복, 허용 범위 이탈은 실패로 처리한다. `box.center_mm`은 차체 회전 중심을 원점으로 앞·왼쪽·위 방향 좌표를 나타내며, `plan.problems`는 범위 검사 결과다. `close_limit`은 닫힘 끝의 이론값이다. 물체 접촉과 실제 파지 여부는 확인할 수 없으므로 `physical_grip_verified`는 항상 거짓이다.

## 보정 범위

[팀의 2호기 단독 시험 코드](https://github.com/SSAFY16-PJT-AGV/AGV/tree/ed680238b4ac2b3c801063d5fffd45c203ca6542/agv)의 마커 위치 추정, 역기구학, 관절 방향과 [2호기 보정 파일 세 개](config/bench/physical-2/)를 사용한다. 이 도구에서만 1번 서보 양수를 오른쪽으로 해석한다. 공통 설정이나 주행용 로봇 설정은 바꾸지 않는다.

이 결과로는 실물 주문의 집기·놓기 기능을 켤 수 없다. 현장 선반 작업에는 [기체별 실측 자세](TEACH_SHELF.md)와 대상·파지 확인, 제어권·동작 허가 검증이 별도로 필요하다.

## Jetson 2에서 읽기 전용 점검

별도 도구 [benchgrip_live.py](tools/benchgrip_live.py)를 Jetson 2의 저장소 루트에서 실행한다.
장비의 `agv/config/robot_id`가 `physical-2`이고 `AGV_ROBOT_ID`와 충돌이 없어야 한다.
차체를 정지하고 주행을 차단한 뒤 서보 포트와 내장 카메라를 사용하는 다른 프로그램을 종료한다.
기존 SCSCtrl, pyserial, OpenCV GStreamer와 CSI 0번 카메라가 필요하다.

```sh
python3 -B -m agv.tools.benchgrip_live --inspect --id 30
python3 -B -m agv.tools.benchgrip_live --inspect --id 30 --slot-id 7
```

첫 명령은 상품만 확인한다. 둘째 명령은 N02의 왼쪽에서 세 번째 칸에 붙인 고정 마커 7도 검사한다.
상품은 우유 30, 휴지 31, 계란 32, 주스 33 중 하나만 화면에 둔다.
다섯 축 상태를 읽고 실제 1·5축 각도로 1280×720 영상 세 장을 해석한다.
마커는 렌즈 보정과 영상을 함께 640×360으로 축소해 검출하고 독립 판정기에는 원본을 전달한다.
누락·중복·반복 영상, 움직임, 범위 이탈, 상품 위치 표준편차 3mm 초과는 실패다.
토크와 목표 위치를 바꾸지 않으며, 정지 판정은 서보에 한정된다. 차체 정지나 실제 파지를 인증하지 않는다.

## 실물 1회 집기와 제자리 놓기 준비

**현재 저장소에는 2호기 선반 실측, 동작 프로필과 현장 센서 판정기가 없다. 아래 조건을 충족하기 전에는 실행이 차단된다.**

1. 같은 기체의 해당 칸에 대해 [원호형 선반 교정](TEACH_SHELF.md) 절차를 따른다.
   예를 들어 N02의 세 번째 칸에서 `3 grasp`와 `3 place`를 각각 실측한다.
   서보가 켜진 축을 손으로 강제 이동하지 않는다. 이 도구는 실측 기록만 저장한다.

   ```sh
   python3 -B -m agv.tools.teach_shelf --robot physical-2 --shelf N02
   python3 -B -m agv.tools.teach_shelf --robot physical-2 --shelf N02 --list
   python3 -B -m agv.tools.benchgrip_live --inspect --id 30 --slot-id 7
   ```

2. `agv/config/robots/physical-2/arc_shelf.json`의 기록을 검토한다.
   [비활성 양식](config/bench/physical-2/bench_grip.example.json)을 참고해 같은 폴더에 별도 `bench_grip.json`을 작성한다.
   2호기 장착 상태와 보정값을 검증한 후에만 `measured`를 참으로 기록한다.
   `calibration_sha256`은 마지막 검사에서 출력한 인식 설정·렌즈·교정 이력의 일치 확인용 값이다.
   실측 자체를 증명하지 않는다. 하나라도 변경되면 다시 검토한다.

   | 실측 항목 | 필요한 값 |
   | --- | --- |
   | `slot_id`, `item` | 검사할 전역 칸 번호와 물품명. 예시에서는 7과 `milk` |
   | `camera_pose`, `tolerance_mm`, `tolerance_deg` | 검증된 카메라 좌표계 식별자와 양수인 위치·방향 허용 오차 |
   | `center_mm`, `yaw_deg` | 차체 기준 고정 칸 마커의 앞·왼쪽·위 좌표와 방향 |
   | `box_center_mm`, `box_yaw_deg` | 같은 좌표계에서 받침에 놓인 상품의 집을 점과 방향 |
   | `bounds`, `speeds` | 각 축 허용 틱 구간과 검증된 현재 속도 레지스터 값 |
   | `lift_q2`, `step_ticks` | 검증한 2축 상승 위치와 단계별 증분 1~10틱 |
   | `grips` | 상품명별로 4축 닫기 목표 `goal`과 실측 접촉 구간 `contact` 두 틱 값 |

3. 현장 장비 담당자가 [기존 제어기 계약](ARC_SHELF.md)에 맞는 Python 모듈 `agv_bench_site_02`를 Jetson에 제공해야 한다.
   `permitted()`는 현재 작업 허가, 제어 연결, 비상 정지 요청, 차체 정지와 이동 경로를 계속 확인한다.
   `observe_target(sample, cmd)`는 매번 새 영상과 독립 센서에서 대상, 고정 칸, 깊이, 정렬, 받침, 접촉, 들림과 놓임을 판정한다.
   두 함수는 장비에 명령을 보내지 않아야 한다. 명령값, 마커 유무나 관절 틱으로 파지 성공을 대신 판정하지 않는다.
   고정 칸 마커는 동작 내내, 상품 마커는 집기 전과 최종 놓임 확인 시 반드시 보여야 한다.
   집게가 상품 마커를 가리면 새 관측에서 접촉 중인 원래 상품, 빈칸과 동일 상품의 파지,
   또는 놓인 상품의 받침과 빈 집게를 단계에 맞게 확인해야 한다.
   과거 상품 좌표를 재사용하지 않는다. 다른 상품이나 중복 마커가 보이면 중단한다.

준비된 장비에서 감독자가 실제 1회 동작을 승인할 때만 다음 명령을 사용한다.

```sh
python3 -B -m agv.tools.benchgrip_live --execute --id 30 --slot-id 7
```

터미널에서 대상이 맞는지 확인하고 표시된 문구를 직접 입력해야 한다. 승인 뒤 정지와 카메라를 다시 검사한다.
[ArcShelfController](task/arc_shelf.py)가 같은 칸에서 집기와 놓기를 한 번씩 처리한다.
오류나 허가 상실 시 추가 명령을 중단한다. 자동 재시도·원점 복귀·토크 전환은 없다.
마지막 목표가 남거나 장치 응답이 지연될 수 있으므로 실패 시 현장에서 실제 정지와 물건 상태를 확인한다.
이 절차는 서버 주문 처리나 주행을 시작하지 않는다.
