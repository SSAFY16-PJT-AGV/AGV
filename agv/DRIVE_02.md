# Jetson 2호기 빈 차 주행

저장소 루트에서 실행한다. 시작 위치는 실제로 정차한 가지 끝 `D01`~`D08` 중 하나다. 아래 예시는 차량이 2호기 충전 가지 끝 `D08`에 있고 전면이 하늘색 패치 `N08`을 향한 경우다. 본선이나 다른 위치에서 이 예시를 그대로 사용하면 관제에 잘못된 위치를 보고한다.

## 1. PC 또는 Jetson에서 파일 확인

```bash
python3 -B -m agv.tools.drive_02 check --start D08
```

파일을 읽어 2호기 설정, 렌즈 촬영 조건, 지도 버전, 가지 출발 방향과 패치 색 설정을 확인한다. 카메라·모터·팔·브로커는 열지 않는다. 로컬 ID가 없는 PC에서도 사용한다. 파일을 정상으로 읽으면 종료 코드는 0이다. **`serve 차단`이 표시되면 실측값을 먼저 등록한다.** 파일 점검으로 실물 위치나 측정 정확도를 보증할 수 없다.

## 2. 현장에서 2호기 확인

1. Jetson의 기존 실측 파일을 보존하고 [2호기 전용 설정](config/robots/physical-2/explore.json)과 대조한다. `python3 -B -m agv.tools.robotcfg show`로 ID를 확인한다. 2호기를 새로 설치했고 ID가 없을 때만 `python3 -B -m agv.tools.robotcfg init physical-2`로 등록한다. `agv/config/robot_id`와 환경변수 `AGV_ROBOT_ID`가 다르면 원인을 확인한다.
2. 빈 차를 정지시키고 카메라 미리보기·패치 관측기·집기 도구 등 다른 제어기를 종료한 뒤 아래에서 현재 각도와 정지 영상을 확인한다. 카메라를 공유하지 않는다. `data/snap/debug.png`에 본선 T자, 그 아래 세로선 하나, 시작점의 패치가 보여야 한다.

   ```bash
   python3 -B -m agv.tools.camtool --robot physical-2 arm --read
   python3 -B -m agv.tools.camtool --robot physical-2 snap --no-arm
   ```

3. [현장 보정 절차](FIELD_TEST.md)에 따라 2호기의 실제 카메라 자세·조명에서 패치 색과 좌우 모터 방향·직진 보정을 확인한다. `check`에 표시되는 시작 패치 색과 정지 영상의 판정이 일치하는지 확인한다. 공통 색 구간으로 맞게 잡히면 그대로 사용한다. 틀리면 2호기 녹화 영상에 `python3 -B -m agv.tools.autocolor <영상경로> --robot physical-2`를 실행해 검출 순서와 그림을 확인하고 맞을 때만 `--write`를 붙여 저장한다.

[팀이 저장한 2호기 측정값](https://github.com/SSAFY16-PJT-AGV/AGV/tree/ed680238b4ac2b3c801063d5fffd45c203ca6542/agv/config/robots/physical-2)에서 렌즈 파일과 대조용 자세를 가져왔다. 렌즈 촬영 때와 저장한 자세가 다르다. 주행은 화상에서 선과 패치를 추적하며 렌즈 수치로 바닥 거리를 계산하지 않는다. `drive_02`는 팔을 움직이지 않는다. 예를 들어 5번 현재값이 24.8°이고 보정 기준이 37.9°라면 13.1° 차이로 출발이 차단된다. 자세가 달라졌으면 실제 주행 자세에서 다시 보정한다.

## 3. 2호기 주행 거리와 속도 보정

현재 자세에서 측정한 기존 2호기 기록이 있으면 대조해 사용한다. 없으면 아래 값을 재고 **측정 때와 동일한 자세로** 저장한다. 공통 설정의 초기값과 다른 기체의 측정값을 그대로 옮기지 않는다.

| 항목 | 측정 기준 |
| --- | --- |
| `--ctrl-mm` | 궤도 가운데 회전 중심에서 `debug.png`의 파란 조향선이 놓이는 바닥 지점까지의 전방 거리(mm) |
| `--patch-mm` | 패치 진입 판정 시 같은 중심에서 패치의 가까운 가장자리까지의 전방 거리(mm) |
| `--patch-length-mm` | 일반 패치의 진행 방향 길이(mm). 길이가 다른 색은 `patch.length_mm_by_color`도 확인한다. 분홍·하늘색만 기록하면 자동 속도 보정이 켜지지 않는다. |
| `--speed-mm-s` | 일반 패치 길이를 쓸 수 없을 때 같은 `follow.base_speed`로 직진한 실측 거리(mm)를 시간(초)으로 나눈 값 |

선과 패치의 판정 거리는 둘 다 필요하다. 일반 패치 길이와 속도는 적어도 하나가 필요하다. 패치 길이만 넣으면 첫 유효한 패치 측정까지는 초기 속도를 사용한다. 아래는 Jetson의 Bash에서 패치 길이를 저장하는 예다.

```bash
read -r -p '조향선 거리(mm) ' CTRL_MM
read -r -p '패치 판정 거리(mm) ' PATCH_MM
read -r -p '일반 패치 길이(mm) ' LENGTH_MM
python3 -B -m agv.tools.drive_02 calibrate --ctrl-mm "$CTRL_MM" --patch-mm "$PATCH_MM" --patch-length-mm "$LENGTH_MM" --write
python3 -B -m agv.tools.drive_02 check --start D08
```

속도를 직접 기록할 때는 마지막 측정 입력을 `read -r -p '직진 속도(mm/s) ' SPEED_MM_S`로 바꾸고 `--patch-length-mm "$LENGTH_MM"` 자리에 `--speed-mm-s "$SPEED_MM_S"`를 넣는다. `calibrate`는 장비의 1·5번 각도를 읽어 `arm.drive_measured_deg`에 기록하고 두 거리와 선택한 항목만 바꾼다. 기존 `arm.servo_angles`를 유지하며, 저장 전 2호기 파일을 같은 폴더에 `.bak-<시각>`으로 백업한다. 기존 실측 파일에는 `arm.drive_measured_deg`가 없으면 `arm.servo_angles`를 자세 대조에 쓴다.

## 4. 관제와 연결

[통합 관제](../server/docs/integrated.md)에서 **physical-2 전용** 세션(`-TeamServe -Slot 02`)을 준비한다. 2호기에서 같은 세션의 `relay.py`를 기체 개인 키로 실행하고 창을 유지한다. 로컬 수신기는 `127.0.0.1:28959`에만 연결한다. 다른 MQTT 인증 환경변수와 격리 복구 설정이 있는 셸은 사용하지 않는다. Python 3.6에서는 OpenCV, NumPy, 모터 드라이버, 서보 위치 조회용 SCSCtrl과 `paho-mqtt<2`가 필요하다.

현장 담당자가 회전·정지 공간과 즉시 전원을 차단할 수단을 확보한 뒤에만 아래 명령을 실행한다. 120초는 주문 대기까지 포함한 예시다. 실제 시작 위치가 다르면 두 명령의 `--start`와 확인 입력을 함께 바꾼다.

```bash
python3 -B -m agv.tools.drive_02 serve --start D08 --max-time 120 --enable-motors
```

현장 터미널에서 `physical-2 D08`을 입력하면 현재 1·5번 서보 위치를 읽는다. 측정 때와 3° 넘게 다르거나 읽지 못하면 시작하지 않는다. 일치하면 기존 `agv.explore` 수신기가 `--no-arm`으로 시작되어 서버의 첫 유효한 빈 차 주문까지 대기한다. 관제에서 2호기·지도 `mat_ssafy_v3@v0`·시작 위치·정지 상태와 정지 요청 구독 준비를 확인한다. 첫 허가 구간에는 T자 다음의 본선이 포함되어야 한다. 예컨대 `D08 → N08 → N06`이 가능하고 `D08 → N08`만 보내면 거절된다. 집기·놓기는 별도 절차다.

연결이 끊기거나 위치가 불분명하면 현장에서 정지를 확인한다. 회전·후진 중에는 정지 요청 처리가 늦어질 수 있다. 긴급하면 현장 전원을 차단한다. 정상 종료는 차량 정지 확인 후 수신기에서 Ctrl+C를 누르고 중계기와 관제를 종료한다.
