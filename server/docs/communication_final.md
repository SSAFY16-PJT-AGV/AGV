# 통신 최종 · 2026년 12월 22일

실물 Jetson 1번 카메라에서 읽은 위치를 Pi의 MQTT 브로커와 관제 서버를 거쳐 Unreal 5.7의 NewMap과 위험도 지도에 표시하는 버전이다. 실물 주행·팔 동작·자동 배차는 켜지 않는다. 초음파 위험도 색상은 별도 통합 단계다.

| 구성 | 브랜치 | 받을 폴더 |
|---|---|---|
| 관제 서버와 Jetson 관측기 | `final/communication` | AGV-Server |
| Unreal 5.7 | [final/communication-unreal](https://github.com/SSAFY16-PJT-AGV/AGV/tree/final/communication-unreal) | AGV-Twin |

## 준비와 실행

1. Windows에 Python 3.12, Git LFS, UE 5.7, Visual Studio C++ 게임 개발 도구를 설치한다. 두 폴더를 같은 영문 경로 아래 준비한다. [설치 상세](twin_start.md)

   ```powershell
   git lfs install
   $repo = 'https://github.com/SSAFY16-PJT-AGV/AGV.git'
   git clone --depth 1 -b final/communication $repo AGV-Server
   git clone --depth 1 -b final/communication-unreal $repo AGV-Twin
   git -C AGV-Twin lfs pull
   Set-Location AGV-Server
   .\setup-live-twin.cmd
   ```

2. Pi에서 MQTT 브로커를 켠다. Jetson 1번의 `~/AGV`에 팀의 `agv` 패키지와 실물 카메라 환경이 필요하다. 카메라를 다른 주행 프로그램이 사용하고 있으면 관측기와 동시에 실행하지 않는다.
3. 서버 폴더의 로컬 `.env.pi`에 아래 예시의 계정과 호스트를 실제 값으로 바꿔 적는다. 비밀번호는 SSH 창에서 입력한다. 최초 연결 시 장비에서 확인한 SSH 호스트 키 지문과 대조한다.

   ```dotenv
   PI_SSH_TARGET=user@pi-host
   PI_MQTT_PORT=1883
   JETSON_01_SSH_TARGET=user@jetson-host
   AGV_JETSON_01=physical-1
   ```

4. 서버 폴더에서 `start-live-unreal.cmd --mode pi`를 실행한다. Pi 인증 후 [관제 화면](http://127.0.0.1:8788/control/)과 Unreal 연결을 확인한다. 기본 웹 포트는 8788, MQTT 터널은 11883이다. 이 PC에서 따로 운영한 8790 관제와 동시에 열지 않는다.
5. 서버 폴더의 두 번째 창에서 `start-jetson-patch.cmd --slot 01`을 실행한다. Enter 후 Jetson에 로그인한다. 기본 모드는 패치 기준점만 표시한다. 차체 거리 보정을 쓸 경우 아래 대체 명령을 **하나만** 실행한다.

## 차체 거리 보정

현장에 사용한 보정값은 [기준 자세](../examples/jetson-01-n06.json)와 [보라색 현장 추정치](../examples/jetson-01-n04.json)로 제공한다. 동일한 Jetson 1번, 같은 팔 자세, 5번 카메라 24.8° ±1°, 한 변 약 156 mm인 패치가 전제다. 새 장비에서는 현장 치수와 각도를 다시 확인한다. 보정 파일은 대상 장비와 자세를 검증한 뒤 PC의 `.env.pi`에 아래 예시처럼 연결한다. 장비 주소나 로봇 ID가 바뀌면 자동 실행에서는 패치 중심으로 표시하고 수동 보정 실행은 중단된다. 장비를 다시 등록할 때도 보정 설정을 해제한다.

```dotenv
JETSON_01_SSH_TARGET=user@jetson-host
AGV_JETSON_01=physical-1
AGV_RANGE_CALIBRATION_TARGET=user@jetson-host
AGV_RANGE_CALIBRATION_ROBOT=physical-1
AGV_LOOP_FORWARD=1
```

아래 명령은 기존 보정 파일을 덮어쓰지 않는다.

```powershell
foreach ($file in 'jetson-01-n06.json','jetson-01-n04.json') {
    if (!(Test-Path "data/$file")) { Copy-Item "server/examples/$file" "data/$file" }
}
.\start-jetson-patch.cmd --slot 01 --loop-forward
```

주황 → 보라 → 초록 → 하늘 → 노랑 → 빨강 → 파랑 → 분홍 → 주황 방향을 가정한다. 역방향, 급커브, 선반을 정면으로 보는 자세에서는 이 가정을 사용할 수 없다. 기존 노란색 오른쪽 진입만 보정할 때는 `--loop-forward` 대신 `--n06-right`를 사용한다.

카메라 외곽을 어안 렌즈 모델과 바닥 평면 변환으로 차체 중심 좌표계에 옮긴다. 먼 변까지 거리에서 패치 반 길이인 78 mm를 빼고 같은 색 연속 3회 중 축별 변동 폭이 35 mm 이하일 때 중앙값을 쓴다. 보라색은 주황 쪽에서 접근하는 한 자세에서 사용자가 추정한 100~150 mm를 기준으로 삼았다. 전방 거리 = 125 + (현재 추정 거리 − 259) mm다. 원본 기준에서 78 mm를 초과해 벗어나면 보류한다. 다른 색에는 이 보정량을 적용하지 않는다.

N04 중심 (1256, 148) mm에서 전방 125 mm, 오른쪽 −7 mm를 빼면 차체 중심은 (1131, 155) mm다. 17시 12분 Unreal 수신 기록에서 (1.131, 0.155) m를 확인했다. 위치 표시용 추정치이며 자율주행 정지점 정밀도를 검증한 값은 아니다.

## 검증과 신호 중단

* 관측용 MQTT 토픽은 `vision/jetson/<robot_id>/patch`다. 선택 필드 `approach_mm`, `lateral_mm`, `heading_deg`는 전방 거리, 우측 거리, 가정한 진행 방향이다. 기존 노란색 방식은 방향을 180°로 해석한다. 거리 키가 없으면 노드 중심이고 값이 null이면 위치를 보류한다. 공식 주행 상태와 재고에 사용하지 않는다.
* [관제 상태](http://127.0.0.1:8788/control/status)의 `vision.tracking.robots`와 Unreal 왼쪽 아래의 `LIVE` 및 로봇 위 `01 N04` 표시를 확인한다. 서버는 같은 PC의 `/ws/digital-twin`으로 `robot.state`를 전달한다. 방향 미확인 시 위험도 지도에 화살표 없이 네모로 표시한다.
* 1.2초가 지난 관측과 검은 선만 보이는 프레임은 현재 위치에서 제외한다. `NO LIVE POSITION` 또는 `LAST`는 마지막 표시만 남은 상태다. 새 관측이 유효해지면 자동으로 갱신된다.
* [주문 해석 시험](jetson_order_check.md)은 별도 진단이다. 실물 모터를 구동하거나 파지를 확인하지 않는다.
