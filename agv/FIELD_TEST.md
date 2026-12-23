# 실기체 현장 시험 매뉴얼 (2m × 1m 맵)

이 순서대로 하면 기본 보정부터 막다른 길 되돌아 나오기, 급한 가지(V자) 들어가기, 자율 탐색, 완성된 맵에서 목표 패치로 가기(9단계)까지 하나씩 확인할 수 있다. 각 단계는 **명령 → 통과 기준 → 안 되면 고칠 값** 순서다. 앞 단계를 통과해야 다음 단계 결과를 믿을 수 있다.

보정 명령의 자세한 설명은 [README.md](README.md)의 "현장 순서"에 있다. 이 문서는 시험 순서와 판정 기준을 다룬다.

**지금 쓰는 맵은 도안으로 만든 `maps/mat_ssafy_v3.json`이다**(2026-11-25 새 배치, 트윈 ID N01~N08. `mapping/README.md` 맨 위). 새 매트는 패치가 8색(분홍 N07·하늘 N08 충전 자리 추가)이라 2단계 색 보정을 새 매트에서 다시 해야 한다. 로봇 탐색으로 맵을 만드는 6단계는 뒤로 미뤘다. 목표 패치로 가기(goto)를 시험하려면 1~3단계(카메라 자세, 색, 속도 보정)만 하면 된다.

**탐색으로 맵 파일을 뽑을 때**: 0 → 1(카메라 자세·패치 길이·판정 지점 거리) → 2(첫 바퀴 `lap` + 색 보정) → 3(확인 바퀴 `lap`) → 6(자율 탐색 + `build_map`). 2·3·6단계 모두 사람이 갈림길을 고르지 않는다. 4·5단계(막다른 길, V자)는 6단계 자율 탐색이 그 자리에서 막힐 때 돌아와서 한다. 카메라 자세와 색은 한 번 저장하면 다음 날에도 그대로 쓰므로, 두 번째부터는 0 → 3 → 6만 하면 된다(조명이 크게 바뀌었으면 2도).

## 0. 준비

**가져갈 것**: 줄자, 마스킹테이프(시작 위치 표시), 노트북(영상 재생·맵 뷰어), 충전된 배터리

**Jetson에서 코드 받기** (저장소 루트):

```
git remote set-url origin https://github.com/SSAFY16-PJT-AGV/AGV.git   # 저장소 주소가 바뀜(한 번만)
git fetch origin
git checkout feature/field-run
git pull
python3 -m unittest discover -s agv/tests      # sim/mat/이 없으면 시뮬레이션 테스트는 건너뜀
```

**로봇 ID (젯슨마다 처음 한 번)**: 로봇이 두 대라 현장 값(카메라 자세, 색, 판정 지점 거리, trim, 렌즈 보정값)을 로봇마다 따로 둔다. 젯슨에서 한 번 로봇 ID를 정하면 `agv/config/robot_id`(git에 안 올림)에 적히고, 이후 모든 명령이 `agv/config/robots/<ID>/`의 설정을 공통 설정(`agv/config/explore.json`) 위에 덮어 읽는다. 현장 도구(`camtool arm`의 `p`, `autocolor --write`, `calib --write`)도 그 로봇 폴더에 쓴다. serve 모드의 MQTT 로봇 ID도 이것이다.

```
python3 -m agv.tools.robotcfg init physical-1               # 2호기는 physical-2
python3 -m agv.tools.robotcfg init physical-1 --move-local  # 예전처럼 공통 파일에 현장 값을 저장해 둔 젯슨(1호기)
python3 -m agv.tools.robotcfg show                          # 지금 로봇 ID·설정 파일·현장 값 확인
```

`--move-local`은 공통 파일에서 git 원래 내용과 다른 값만 로봇 파일로 옮기고 공통 파일은 원래대로 되돌린다(바꾸기 전 파일은 `explore.json.before-robotcfg`). `git stash`로 치워 둔 설정이 있으면 `git stash pop`을 먼저 한다. 렌즈 보정값(`agv/config/camera_calib.json`)도 로봇 폴더로 옮긴다. 명령마다 `--robot physical-2`로 바꿔 줄 수도 있다(환경 변수 `AGV_ROBOT_ID`도 됨). 시작할 때 `로봇 physical-1(...) - 설정 ...` 줄로 어느 설정을 읽었는지 보인다.

로봇 폴더 파일은 그 젯슨에서만 고치므로 `git pull`과 부딪히지 않는다. 공통 파일(`agv/config/explore.json`)을 현장에서 고쳤다면 예전처럼 치워 두고 받는다.

```
git stash          # 현장에서 바꾼 설정 잠깐 치우기
git pull
git stash pop      # 되돌리기. 충돌이 나면 agv/config/explore.json에서 <<<< 표시 부분을 골라 고친다
```

로봇 폴더 값을 잃지 않으려면 가끔 커밋해 올리거나(`git add agv/config/robots/physical-1 && git commit`) 노트북으로 복사해 둔다.

**모터 (처음 한 번 확인)**: JetPack 4.5 JetBot 이미지는 `jetbot` 라이브러리가 도커 컨테이너 안에만 있어서 SSH 터미널의 python3에서는 `No module named 'jetbot'`이 난다. 이때는 모터 보드(PCA9685, I2C)를 바로 움직이는 내장 드라이버로 바꿔 쓴다. 시작할 때 `모터: pca9685@0x60`이 나오면 그것이다(`jetbot`이 있으면 `모터: jetbot`).

- `I2C 라이브러리가 없어요`: `sudo apt install python3-smbus`(또는 `pip3 install --user smbus2`)
- `I2C 버스 1을 못 열었어요`: `sudo usermod -aG i2c $USER` 후 다시 로그인
- `모터 보드를 못 찾았어요`: `sudo i2cdetect -y -r 1`로 `60`(또는 `40`)이 보이는지 확인. 다른 주소면 설정 `robot.motor_i2c_addr`에 적는다(예: `"0x40"`)
- 바퀴가 반대로 돌면 `robot.invert_left/right`, 한쪽으로 쏠리면 `robot.trim`. 드라이버를 고정하려면 `robot.motor_driver`를 `jetbot`이나 `pca9685`로

**팔 서보 라이브러리 (처음 한 번)**: 카메라 자세(`camtool arm`)는 Waveshare 서보 라이브러리 `SCSCtrl`을 쓴다. `서보를 못 써요: SCSCtrl ... 못 찾았어요`가 나오면 설치한다.

```
cd ~ && git clone https://github.com/waveshare/JETANK.git
cd ~/JETANK && pip3 install --user .      # pyserial도 같이 설치됨. 설치 없이 ~/JETANK에 받아만 둬도 찾아 씀
python3 -m agv.tools.camtool arm --read   # 확인: 1·2·3·5번 각도가 숫자로 나오면 됨
```

- `접근 권한이 없어요`: `sudo chmod 666 /dev/ttyTHS1`(재부팅하면 풀림). 계속 쓰려면 JETANK의 `config.sh`처럼 udev 규칙(`KERNEL=="ttyTHS1",MODE="0666"`)을 넣는다.
- 각도가 `?`로 나오거나 서보가 반응하지 않음: 시리얼 콘솔이 포트를 잡고 있을 수 있다. `sudo systemctl stop nvgetty && sudo systemctl disable nvgetty` 후 재부팅. 주피터에서 서보 노트북을 열어 두었으면 그 커널을 끈다.
- JETANK의 `config.sh`를 통째로 돌리지는 않는다. 카메라 색 보정 파일(`camera_overrides.isp`)을 바꾸고 재부팅까지 해서, 색 보정을 다시 해야 할 수 있다.

**안전**
- `ask`·`drive`·`lap` 모드는 `--enable-motors`를 붙여야만 바퀴가 돈다.
- **Ctrl+C**를 누르면 모터를 세우고 기록을 닫는다. 첫 주행은 손을 로봇 옆에 두고 한다.
- 주피터 노트북 커널이 카메라를 잡고 있으면 먼저 끈다.

**실시간 화면**: 아래 모든 `agv.explore` 명령에 `--view`를 붙이면, 터미널에 나온 `http://<젯슨 IP>:8080`을 노트북·폰 브라우저로 열어 검출 화면·주행 상태·이벤트를 실시간으로 볼 수 있다. 화면의 **정지** 버튼은 Ctrl+C와 같다. 접속이 안 되면 `ssh -L 8080:localhost:8080 <사용자>@<젯슨 IP>`로 접속한 뒤 `http://localhost:8080`을 연다. ask 모드의 갈림길 질문은 여전히 SSH 터미널에서 답한다(웹 화면에도 "질문 대기"가 뜬다).

**방향 약속**: 이 문서에서 위·아래·왼쪽·오른쪽은 **도안을 본 방향**이다. 로봇은 도안에서 시계 방향으로 돈다.

큰 바퀴 순서(시계 방향, 새 매트 `ssafy_v3`, 2026-11-25. 괄호는 트윈 노드 ID):

- **위 선**: 주황(N01) → 갈라짐(J02, 안쪽 왼쪽 세로선이 오른쪽으로 내려감) → 보라(N04, 안쪽 오른쪽 세로선이 올라와 패치 위에서 합류 J03) → 초록(N05)
- **오른쪽 변**: 하늘(N08, agv02 충전)
- **아래 선**: 노랑(N06) → 갈라짐(J06, 안쪽 오른쪽 세로선이 오른쪽으로 올라감) → 빨강(N03, 안쪽 왼쪽 세로선이 내려와 패치 위에서 합류 J07) → 파랑(N02) → 왼쪽 변 분홍(N07, agv01 충전)을 올라가 주황

예전 매트(`ssafy_v2`)에 있던 S자 선·렌즈·X자 교차·V자는 새 매트에서 지웠다. 정확한 기대 맵은 뷰어(`mapping/viewer/index.html`)에 `maps/mat_ssafy_v3.json`을 열어 본다.

로봇 진행 방향으로 보면 스퍼는 모두 바깥쪽(**왼쪽**)이고, 안쪽 세로선으로 가는 가지는 **오른쪽**이다. 반대 방향(반시계)으로 달리면 스퍼는 오른쪽에 보인다(9-6단계).

## 1. 기본 보정

| 순서 | 명령 | 통과 기준 |
| --- | --- | --- |
| 카메라 자세 (처음 한 번) | 로봇을 라인 위에 놓고 `python3 -m agv.tools.camtool arm --view` → 브라우저 화면을 보며 키보드로 팔·카메라 각도를 맞춤 → `p`로 저장 → `q` | 화면 아래 절반 가운데에 라인이 보이고 가로줄마다 초록 점이 하나씩 찍힘(상태 표의 "선 하나로 보이는 줄"이 거의 전부). 저장하면 `arm.servo_angles`에 들어가고, 이후 탐색·사진 찍기는 시작할 때 자동으로 이 자세로 맞춘다 |
| 자세 확인 | `python3 -m agv.tools.camtool snap` | 시작할 때 `카메라 자세를 저장한 값으로 맞췄어요`가 나오고, `data/snap/debug.png`가 위와 같음 |
| 패치 길이 | 패치의 진행 방향 길이를 자로 잼 | 그 값을 `patch.length_mm`에 적음. 주행 중 패치마다 속도를 자동으로 다시 잰다(속도 측정 불필요). 길이가 다른 패치(새 매트 충전 패치 분홍·하늘, 도안 14.9cm)는 `patch.length_mm_by_color`에 색별로 |
| 판정 지점 거리 | `snap`의 파란 가로줄이 바닥 어디인지 줄자로 잼 | 그 값을 `geom.ctrl_ahead_mm`에 적음(궤도 가운데 기준) |
| 렌즈 보정 (다음 단계용) | `python3 -m agv.tools.camtool snap --count 25 --out data/calib`(보드를 화면 곳곳으로, 기울여 가며) → `python3 -m agv.tools.calib data/calib` → 확인 후 `--write` | 장마다 `보드 O`가 15장 이상, 재투영 오차 1px 아래, 화면 덮은 비율 60% 이상, `calib_check.png`에서 곧은 선이 곧게 펴짐. 지금 주행에는 안 씀 |
| 바닥 좌표계 사진 (다음 단계용) | 패치가 앞 15~25cm에 통째로 보이게 라인 위에 세우고 `python3 -m agv.tools.camtool ground --enable-motors --out data/ground` | `raw_*.png` 9장 모두에서 패치 네 모서리가 화면 안에 보임 |

패치 색은 2단계의 첫 한 바퀴 영상으로 잡는다.

카메라 자세는 한 번 저장하면 다음 날·다음 현장에서도 그대로 쓴다. 판정 지점 거리, 렌즈 보정, 바닥 사진은 그 카메라 시야에서 잰 값이라서 **자세를 다시 저장하면서 1번(받침 좌우)이나 5번(카메라 상하)을 바꿨으면 이 셋을 다시 잰다**(`camtool arm`이 저장할 때 목록을 보여 준다). 카메라는 팔 끝이 아니라 아래쪽 회전 받침에 달려 있어서, 2·3번(팔 관절)만 바꿨으면 시야가 그대로라 다시 잴 필요가 없다(화면에 팔이 들어오지 않는지만 본다). 렌즈 보정은 찍을 때 자세를 같이 기록해서, 나중에 자세가 바뀌면 주행 시작 때 경고한다.

- 팔을 손으로 맞추는 게 편하면 `camtool arm`에서 `f`(힘 빼기) → 손으로 맞춤 → `f`(그 자리 고정) → `p`. 힘을 빼면 팔이 처지니 받친다.
- 주피터 등 다른 방법으로 맞춰 두었으면 `python3 -m agv.tools.camtool arm --save-now`로 지금 자세를 그대로 저장한다.
- 팔이 걸려 저장한 자세로 못 가면 시작할 때 `[주의] 카메라 자세가 저장한 값과 ...도 달라요`가 나온다. 팔 주변을 확인한다.
- 팔을 건드리지 않고 실행하려면 `--no-arm`.

> 속도(`patch.length_mm`로 자동 보정)와 `geom.ctrl_ahead_mm`은 막다른 길에서 후진하는 거리와 V자에서 회전을 시작하는 지점을 정한다. `ctrl_ahead_mm`을 대충 넣으면 4·5단계가 어긋난다.

## 2. 첫 한 바퀴 — 선 따라 돌며 녹화하고 색 자동 보정

라인 추종은 검은 선만 보므로 패치 색 설정이 맞지 않아도 돈다. 그래서 첫 바퀴는 로봇이 직접 돌게 하고, 그 녹화 영상으로 색을 잡는다. 사람이 갈림길을 고를 필요는 없다.

라인 밝기 문턱은 프레임마다 자동으로 잡는다(`line.v_auto`). 화면에서 가장 어두운 쪽(테이프)과 매트 밝기를 재서 그 사이에 둔다. 어두운 방(매트 108·테이프 20)과 밝은 곳(매트 210·테이프 90) 모두 맞는 것을 녹화 영상으로 확인했다. 웹 화면 상태 줄의 `라인 문턱`에 그 프레임의 테이프·매트 밝기와 문턱이 나온다. `line.v_max`·`v_dark`는 `v_auto`를 `false`로 끌 때만 쓴다.

```
python3 -m agv.explore --mode lap --enable-motors --record --view
```

주황 패치 조금 앞에 **시계 방향**으로 놓는다. `lap` 모드는 다음처럼 돈다.
- 갈림길에서는 늘 왼쪽으로 간다. 시계 방향으로 돌면 바깥 큰 고리가 왼쪽이라서 패치를 다 지난다(새 매트 8개, 예전 매트 6개).
- 급한 가지(V자)에는 들어가지 않는다.
- 막다른 길에 들어가면 되돌아 나온다.
- 패치 색을 아직 모르니 패치로 끝을 판단하지 않는다. 갈라짐·합류·교차가 나온 순서와 간격이 다시 똑같이 나오면 한 바퀴를 돌아온 것으로 보고 스스로 멈춘다(`종료: lap_closed`). 보통 한 바퀴 반쯤(이 맵은 40초 안팎) 돈 뒤에 멈춘다.
- 못 알아보면 240초(`--max-time`)에 멈춘다. 그 전에 주황으로 돌아온 걸 봤으면 Ctrl+C나 웹 화면의 **정지**로 멈춰도 된다. 영상만 있으면 된다.
- 반시계 방향으로 놓았으면 `--lap-side right`.

색이 아직 안 맞아 이 주행의 패치 이벤트는 틀릴 수 있다. 맵을 만들지 말고 색 보정용으로만 쓴다. 그다음 색을 잡는다:

```
python3 -m agv.tools.autocolor data/runs/<시각>            # 결과 확인
python3 -m agv.tools.autocolor data/runs/<시각> --write    # 괜찮으면 로봇 설정(config/robots/<ID>/explore.json)에 저장
```

**통과 기준**
- [ ] 곡선과 교차에서 선을 놓치지 않고 한 바퀴를 돈다. `runlog`에 `gap reason=line_lost`가 없어야 한다.
- [ ] 노랑 위 교차를 지날 때 꺾이지 않고 직진한다.
- [ ] 바깥 큰 고리를 돌아 패치를 다 지나고(새 매트 8개), `종료: lap_closed`로 스스로 멈춘다(`한 바퀴를 돌아왔어요(한 바퀴 ...m)`가 줄자로 잰 바깥 고리 길이와 비슷하다).
- [ ] (예전 매트만) 오른쪽 아래 모서리에서 V자를 보고(`runlog`의 `vee_seen side=right`) 들어가지 않고 모서리를 그대로 돈다. 새 매트는 `vee_seen`이 안 나와야 한다.
- [ ] `autocolor`에서 매트의 색이 다 잡히고(새 매트 8색: 빨강·주황·노랑·초록·하늘·파랑·보라·분홍. 분홍-보라, 하늘-파랑이 색상값이 가까우니 이름표를 꼭 확인), `autocolor.png` 이름표가 실제 패치와 맞고, "새 설정" 패치 순서가 실제로 지나간 순서와 같다.

**안 되면**
- **흔들리거나 선을 놓침**: `follow.base_speed`를 0.3에서 0.25로 낮추고 `follow.kp`를 조정한다.
- **오른쪽(또는 한쪽)으로만 꺾을 때 멈춤**: 실물 주행 기록에서 왼쪽 회전은 되고 오른쪽 회전(왼쪽 궤도가 밀어야 함)만 멈췄다. 직진은 된다. 바닥에서 한쪽 궤도만 돌려 보고 양쪽을 비교한다. 한쪽만 돌릴 때 못 움직이면 `follow.min_track`을 0.2로 준다. 안쪽 궤도를 세우지 않고 양쪽이 같이 밀며 크게 돈다.
- **곡선·모서리에서 멈춰 섬(모터 소리는 나는데 안 돎)**: 궤도가 바닥에 비벼 회전할 힘이 모자란 것이다. 이제 화면이 안 바뀌면 출력을 스스로 올린다(상태 줄 `모터 L / R ... (회전 중 멈춤 -> 출력 x1.xx)`, `runlog`의 `stall_boost`). 그래도 서 있으면 `python3 -m agv.tools.camtool turn --enable-motors`로 한쪽 궤도 출력을 0.3부터 0.8까지 올려 보며 언제 돌기 시작하는지 본다. 0.6보다 커야 돌면 배터리 충전, 궤도 장력, 매트 표면(비닐이 미끄럽지 않고 끈적이는지)을 확인한다.
- **패치 위에서 갑자기 옆으로 꺾여 제자리에서 돎**: 패치 가장자리를 선으로 본 것이다. `라인 문턱` 줄에서 테이프·매트 밝기가 제대로 잡히는지 본다. 웹 화면에서 패치 가장자리에 초록 점이 찍히면 `line.v_split`(기본 0.25)을 0.2로 낮춘다.
- **바깥 모서리에서 선이 화면 옆으로 나감**: 그쪽으로 제자리 회전하며 다시 찾는다(화면 상태 줄 `라인 놓침`, `runlog`의 `line_search`). 회전해도 못 찾고 4초 뒤 멈추면 `recover.pivot_speed`가 너무 작아 궤도가 안 도는 것인지 본다. 모서리마다 찾기가 나오면 `follow.base_speed`를 낮춘다. 예전처럼 매트 밖 바닥 쪽으로 계속 돌면 `data/runs/<시각>` 폴더를 통째로 공유한다.
- **보라 패치 위에서 크게 흔들림**: 어두운 보라가 선으로 잡히는 것이다. 그 자리에서 멈추고 아래 "손으로 밀기"로 색을 먼저 잡는다. `autocolor`가 이 문턱(`line.v_dark`)도 같이 맞춘다.
- **색이 틀림**: 바닥·신발 같은 다른 색이 화면에 들어왔는지 보고 다시 찍는다. 매트에 일부 색만 있으면 `--colors`로 알려 준다.

- **안쪽 고리로 빠짐**: 반시계 방향으로 놓았거나 갈라짐의 좌우가 반대로 잡힌 것이다. 방향을 확인하고, 그래도 빠지면 아래 "사람이 고르기"로 돈다.
- **한 바퀴를 돌아도 안 멈춤**: 갈라짐·합류를 바퀴마다 다르게 본 것이다. 주황으로 돌아온 뒤 Ctrl+C로 멈추면 된다(색 보정에는 지장 없음). `runlog`로 바퀴마다 이벤트가 어떻게 달랐는지 본다.

**대안 1: 갈림길을 사람이 고르기 (`ask`)**

`lap` 모드가 엉뚱한 쪽으로 가면 `--mode ask`로 돌며 갈림길에서 직접 고른다. 주황으로 돌아오면 Ctrl+C로 멈춘다.

| 갈림길 | 고를 쪽 |
| --- | --- |
| 주황 뒤 갈림길(J02), 노랑 뒤 갈림길(J06) | `l` (바깥 고리 그대로. `r`은 안쪽 세로선으로 가로질러 패치 몇 개를 건너뜀) |
| 스퍼를 갈림길로 물을 때 | 원래 길 쪽 |

**대안 2: 손으로 밀기 (모터 없이)**

모터가 아직 준비되지 않았거나 선을 따라가지 못하면, 로봇을 손으로 밀어 한 바퀴 녹화해도 된다.

```
python3 -m agv.explore --mode passive --record --view
```

주황 앞에 두고 도안의 시계 방향으로 바깥쪽 큰 고리를 한 바퀴 민다. 한 바퀴를 7~10초쯤(초당 15cm 안팎)으로 실제 주행 속도와 비슷하게 민다. 그다음 위와 같이 `autocolor`를 돌린다. 손으로 밀 때도 V자 판정이 기록된다(`runlog`의 `vee_seen`). 다만 판정이 프레임 수 기준이라 너무 천천히 밀면 놓칠 수 있다.

## 3. 색 확인 + 속도 보정 — 한 바퀴 더

```
python3 -m agv.explore --mode lap --enable-motors --record --view
python3 -m agv.tools.runlog data/runs/<시각>
```

2단계와 같은 명령으로 한 바퀴 더 돈다. 색을 잡은 뒤라 시작할 때 `속도 보정: 켬`이 나온다. 이번에는 보정한 색으로 패치를 제대로 잡는지, 패치로 속도가 보정되는지 본다. 이 주행은 맵을 만들 때 써도 된다(바깥 고리만 돌아서 맵이 그 고리뿐이지만, 모양 계산 확인용으로 좋다).

**통과 기준**
- [ ] `본 색`에 매트의 색이 모두, 지나간 순서대로 나온다.
- [ ] 노랑 근처에 `cross`가 나온다. 노랑 패치 위에서 S자 선과 교차해 패치 속성으로 흡수될 수도 있다.
- [ ] (예전 매트만) 오른쪽 아래 모서리에서 `vee_seen side=right`가 **한 번** 나온다. `cont`는 4 이상이어야 하며, 시뮬레이션에서는 9~13이었다. 새 매트는 안 나온다.
- [ ] "속도 보정(패치)" 칸에서 받아들인 측정이 한 바퀴에 3번 이상이고, 잰 값들이 서로 10% 안이다.

**안 되면**
- **속도 보정이 계속 `[버림: turn]`**: 패치 근처에서 흔들리는 것이니 2단계의 흔들림 조정을 먼저 한다.
- **속도 보정이 `[버림: spread]`**: 패치 색이 고르게 안 잡히는 것이니 2단계 색 보정을 다시 한다.
- **엣지 길이가 통째로 어긋남**: 줄자로 잰 패치 사이 거리와 맵 엣지 길이가 통째로 몇 % 어긋나면 `patch.length_mm`를 다시 잰다.
- **모서리에서 `vee_seen`이 없음**: 7절 "영상으로 값 맞추기"를 참고한다.

## 4. 막다른 길 되돌아 나오기 (파랑 스퍼)

**시작 위치**: 아래 가로선, 빨강과 파랑 사이에 왼쪽(파랑 쪽)을 보게 놓는다. (예전 매트: 왼쪽 고리 오른쪽 변의 중간쯤, 아래를 보게.)

```
python3 -m agv.explore --mode ask --enable-motors --record --view
```

1. 파랑 근처에서 갈림길을 물으면 **`l`(스퍼 쪽)**을 고른다.
2. 로봇은 스퍼 끝에서 멈추고, 후진하고, 제자리에서 돌아 원래 선으로 돌아와 분홍 쪽으로 간다.

스퍼를 갈림길이 아니라 `tee`로 보고 그냥 지나가면 묻지 않는다. 이것도 정상이다. 이 단계는 갈림길로 물어볼 때만 시험할 수 있다.

**통과 기준** (`runlog`의 "막다른 길" 칸, 3~5번 반복)
- [ ] `dead_end side=left spur_mm=…`가 나오고, 줄자로 잰 스퍼 길이와 ±5cm 안이다.
- [ ] `되돌아 나오기 완료 1 / 시작 1`이다.
- [ ] 그 뒤 `patch color=blue`가 나온다(원래 선으로 복귀).

**안 되면**

| 증상 | 고칠 값 (로봇 설정 `config/robots/<ID>/explore.json`의 `recover`) |
| --- | --- |
| 스퍼 끝을 못 알아보고 매트 밖으로 나감 | `end_frames` 3 → 2. 스퍼가 600mm보다 길면 `window_mm`를 늘림 |
| 후진이 비뚤어짐 | `k_slope` 0.04 → 0.03(흔들림) 또는 0.05(덜 따라감). `reverse_speed`를 낮춤 |
| 갈림길보다 덜 물러나서 회전 뒤 스퍼로 다시 들어감 | `back_extra_mm` 10 → 30. 후진이 전진보다 느린 로봇일수록 늘린다 |
| 회전이 너무 지나치거나 덜 돎 | `pivot_speed` 0.22 → 0.18, `pivot_center` 0.15 → 0.10 |

## 5. 급한 가지(V자) 들어가기 (S자 선 시작점) — 예전 매트만

새 매트(`ssafy_v3`)에는 V자가 없으니 건너뛴다.

**시작 위치**: 오른쪽 고리 오른쪽 변에서, 오른쪽 아래 모서리보다 40cm쯤 위에 놓고 아래를 보게 한다. 테이프로 표시해 두고 매번 같은 자리에서 시작한다.

```
python3 -m agv.explore --mode ask --enable-motors --record --view
```

모서리에 다가가면 `갈림길이에요(급한 가지(V자)가 오른쪽에 있음)`이라고 묻는다.

**5-1. `r`(가지로 들어가기)** — 3~5번 반복
- [ ] 묻는 위치에서 10cm 남짓 더 가서 선이 만나는 점 위에 서고, 오른쪽으로 제자리 회전한다.
- [ ] 회전 뒤 **S자 선**을 탄다. 노랑 패치를 비스듬히 지나 교차하는 쪽이다. 원래 모서리 곡선(아래 선)을 다시 타면 실패다.
- [ ] `runlog` "V자" 칸에서 `들어가기 완료 1 / 회전 시작 1`이다.

**5-2. `l`(원래 길 계속)** — 2~3번 반복
- [ ] 멈칫하지 않고 모서리를 돌아 아래 선을 따라 노랑으로 간다.

**안 되면**

| 증상 | 원인·고칠 값 |
| --- | --- |
| 아예 묻지 않음 | `vee_seen`이 없으면 7절 방법으로 `junction.vee_max_frames`(5)·`vee_cont_px`(4)를 맞춘다 |
| 만나는 점보다 일찍 또는 늦게 회전 | `geom.ctrl_ahead_mm` 측정을 다시 한다. 속도 보정이 아직 한 번도 안 됐으면(`runlog`) 패치를 하나 지난 뒤 시험한다 |
| 회전 뒤 원래 곡선을 탐 | `recover.pivot_speed`를 낮추고 `pivot_center`를 0.10으로 줄인다 |
| 회전 뒤 S자 선을 지나쳐 계속 돎 | `pivot_center`를 0.20으로 늘린다 |
| 그래도 불안정 | 이 가지만 시작 각도를 20~30도로 완만하게 다시 붙이면 일반 갈림길로 처리된다(시뮬레이션 수정안 `ssafy_v2_fix`) |

## 6. 자율 탐색 + 맵 만들기

**시작 위치**: 주황 패치 조금 앞, 시계 방향을 보게 놓는다.

```
python3 -m agv.explore --mode drive --enable-motors --record --max-time 400 --view
python3 -m agv.tools.runlog data/runs/<시각>
python3 mapping/build_map.py data/runs/<시각>/events.jsonl -o maps/field_v2.json --map-id field_v2
```

`maps/field_v2.json`을 노트북의 `mapping/viewer/index.html`에 끌어다 놓는다. 언리얼 트윈에서 보려면 노트북에서 `--twin <트윈 프로젝트 폴더>`를 붙여 다시 실행하면 `Content/Data/warehouse_map.json`으로 복사된다(`mapping/README.md`의 "디지털 트윈(언리얼)에서 보기").

`build_map`은 Jetson에서 돌려도 되고, 폴더를 노트북으로 옮겨 돌려도 된다. 이때 `events.jsonl`과 `trace.jsonl`이 같은 폴더에 있어야 한다. 여러 번 돈 주행을 합치려면 `events.jsonl`을 여러 개 넣는다.

`build_map`은 같은 폴더의 `trace.jsonl`(프레임마다 남긴 이동거리·회전 기록)로 맵 모양을 계산한다. 터미널에 `좌표: 주행 궤적으로 계산`과 `모양 계산: 실효 궤도 폭 ...` 줄이 나와야 한다. 렌즈 보정 없이 패치 위치가 몇 cm 안으로 맞는 것이 목표다. 패치 가운데를 맞추려면 `patch.length_mm`가 설정에 들어 있어야 한다(3단계 속도 보정과 같은 값).

**통과 기준**
- [ ] `종료 이유: explore_explored`가 나온다. `max_laps`나 `line_lost`면 실패다.
- [ ] `build_map` 결과가 시뮬레이션 기대값과 같다: 패치 6, 갈라짐 3, 합쳐짐 3, 교차 2(같은 자리 한 쌍). 스퍼(T)는 0~1개다.
- [ ] `explore.complete`가 true다(미탐색 가지 없음).
- [ ] 큰 구간 길이(파랑→주황, 초록→모서리)를 줄자로 잰 값과 비교해 ±5% 안이다.
- [ ] 뷰어에서 맵이 매트와 비슷한 모양으로 그려진다(왼쪽 아래 `주행 궤적으로 계산한 좌표·곡선`). 매트 사진과 겹쳐 보거나, 패치 가운데끼리 거리 두세 개를 줄자로 재서 맵 좌표 거리와 비교한다(±5cm 안).
- [ ] `모양 계산` 줄의 `같은 노드 방문 위치 차이 평균`이 30mm 아래, 최대가 80mm 아래다. 실효 궤도 폭은 보통 실제 궤도 간격의 1.2~2배다.

모양이 이상할 때
- `[주의] 실효 궤도 폭이 잘 정해지지 않음`: 고리가 너무 적다. 같은 맵을 한두 바퀴 더 돈다(`--max-laps`를 늘림).
- 방문 위치 차이 최대가 크다: 그 노드의 판정이 틀렸을 가능성이 크다. `runlog`로 그 무렵 이벤트를 보고, 뷰어 이벤트 표에서 어느 관측이 그 노드로 묶였는지 확인한다.
- 전체가 조금 크거나 작다: 축척은 이동거리(패치 속도 보정)에서 온다. `speed_cal`이 몇 번 됐는지 `runlog`로 확인한다.
- `trace.jsonl이 없어서 엣지 길이로 추정한 배치를 씀`: `events.jsonl`만 옮겼거나, 손으로 민(passive) 주행이거나, 녹화 영상을 다시 돌린 결과다. 모터로 달린 원래 주행 폴더로 만든다.

(예전 매트) `보라에서 나가는 길 2개` 경고는 보라 스퍼가 렌즈 분기에 가까워서 생긴다. 시뮬레이션에서도 가끔 나므로 이 경고 하나만 있으면 통과로 본다. 새 매트는 `J03 합류 검출 누락`, `J07 합류 검출 누락` 경고 둘이 늘 난다(합류점이 보라·빨강 패치 위에 겹쳐 합류가 패치에 묻힘, 맵 만들 때 자동으로 고침).

## 7. 영상으로 값 맞추기 (노트북)

`--record`로 찍은 `camera.mp4`를 노트북에서 다시 돌리면 로봇 없이 문턱값을 바꿔 볼 수 있다. 녹화 fps가 주행과 같아서 프레임 수 기준 판정도 그대로 재현된다.

```
cp data/runs/<시각>/config_used.json /tmp/try.json   # 그 주행에 쓴 설정. junction.vee_cont_px 등을 고쳐 본다
python3 -m agv.explore --camera video:data/runs/<시각>/camera.mp4 --config /tmp/try.json --out data/replay
# --view를 붙이면 브라우저(http://localhost:8080)에서 실제 속도로 보면서 재생
python3 -m agv.tools.runlog data/replay --all
```

- **모서리에서 `vee_seen`이 안 나옴**: `--all`로 그 시각 근처에 `merge`가 찍혔는지 본다. 찍혔다면 옆 선이 천천히 붙은 것이다. 이때는 `vee_max_frames`를 7로 올려 본다.
- **엉뚱한 곳에서 `vee_seen`**: 그 `cont` 값보다 `vee_cont_px`를 높인다. 단, 모서리의 `cont`보다는 낮게 유지한다.
- 고친 값은 로봇마다 다르면 `agv/config/robots/<ID>/explore.json`, 두 대 공통이면 `agv/config/explore.json`의 `junction` 아래에 적는다(`DEFAULT_CONFIG`를 덮어씀).
- 영상 재생은 모터를 쓰지 않아 `trace.jsonl`이 없으므로, 재생 결과로 만든 맵은 모양을 계산하지 않는다(엣지 길이로 추정한 배치). 맵 모양은 원래 주행 폴더로 만든다.

## 8. 결과 공유

시험한 주행마다 `data/runs/<시각>/` 폴더를 통째로 압축해 공유한다. 폴더에는 `events.jsonl`, `trace.jsonl`(맵 모양 계산용 회전 기록), `config_used.json`, `camera.mp4`, `debug/`가 있다. 어느 단계 시험인지와 통과 여부를 한 줄 적는다. 영상이 있으면 노트북에서 그대로 재현해 원인을 찾을 수 있다. 렌즈 보정·바닥 좌표계 사진(`data/calib/`, `data/ground/`)도 같이 공유하면 다음 단계(카메라로 바닥 mm 좌표를 재서 맵 모양을 더 정확하게)를 바로 이어서 만들 수 있다. 만든 맵 파일(`maps/*.json`)과 `agv/config/explore.json`(현장에서 저장한 카메라 자세·색)도 같이 올린다.

## 9. 완성된 맵에서 목표 패치로 가기 (goto)

로봇 코드는 `feature/field-run` 브랜치 하나에 모여 있다(예전 `feature/topo-mapping`·`feature/goto-nav`·`feature/robot-mqtt`는 모두 이 브랜치에 합쳐졌고 지웠다). goto와 실물 주행 수정(모터 드라이버, 라인 문턱 자동, 패치 가장자리·매트 밖 바닥 무시, 급커브 라인 찾기, 회전 멈춤 보정), 서버 주문 serve 모드가 다 들어 있다. Jetson이 예전 브랜치에 있으면 `git stash && git fetch origin --prune && git checkout feature/field-run && git pull && git stash pop`.

맵은 매트 도안으로 만든 `maps/mat_ssafy_v3.json`을 쓴다(예전 배치 매트면 `mat_ssafy_v2.json`, 노드 이름도 그 맵의 것). 탐색으로 만든 맵(6단계)이 있으면 그것도 된다. 시뮬레이션 맵(`maps/sim_ssafy_v2.json`)은 실제 매트와 길이가 달라서 실기체에는 쓰지 않는다. 1~3단계(카메라 자세, 색, 속도 보정)는 끝나 있어야 한다. 로봇은 패치 색과 갈림길로 위치를 알기 때문이다. 특히 `patch.length_mm`(패치 진행 방향 길이)가 있어야 패치마다 속도를 다시 재서 위치가 안 밀린다.

새 매트(`mat_ssafy_v3`) 배치: 시계 방향으로 위 가로선에 N01 주황 → J02 갈라짐(안쪽 왼쪽 세로선이 오른쪽으로 내려감) → N04 보라(J03 합류가 패치에 겹침) → N05 초록 → 오른쪽 세로선 N08 하늘(agv02 충전) → 아래 가로선 N06 노랑 → J06 갈라짐(안쪽 오른쪽 세로선이 오른쪽으로 올라감) → N03 빨강(J07 합류가 패치에 겹침) → N02 파랑 → 왼쪽 세로선 N07 분홍(agv01 충전) → N01. 스퍼는 모두 매트 바깥쪽(시계 방향이면 왼쪽)이고 스퍼 끝 노드는 D01~D08(N0k의 스퍼가 D0k).

**9-1. 모터 없이 위치 추적 확인** — 손으로 바깥쪽 큰 고리를 한 바퀴 민다.

```
python3 -m agv.explore --mode passive --map maps/mat_ssafy_v3.json --record --view
python3 -m agv.tools.runlog data/runs/<시각>
```

- [ ] "이동(goto)" 칸에서 `다시 위치 잡음`이 0~1, `맵과 안 맞은 이벤트`가 2 이하다. 손으로 밀 때는 갈림길에서 어느 쪽으로 갔는지를 화면으로만 판단해 가끔 틀리는데, 다음 패치에서 바로잡으면(다시 위치 잡음 1) 괜찮다.
- [ ] 웹 화면의 "위치"가 지나간 패치마다 맞게 바뀐다.

**9-2. 안쪽 왼쪽 세로선** — 주황(N01) 패치 조금 앞, 시계 방향. 3번 반복.

```
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to N03 --enable-motors --record --view
```

- [ ] 주황 뒤 J02에서 **오른쪽**(안쪽 세로선으로 내려감)을 고르고, 아래 가로선에 합류하자마자 빨강(N03) 위에서 멈춘다. `종료 이유: nav_arrived`.
- [ ] 빨강 스퍼에 들어가지 않는다.
- [ ] 멈춘 자리: 차체 가운데와 패치 가운데가 ±3cm 안(줄자).

**9-3. 안쪽 오른쪽 세로선** — 노랑(N06) 패치 조금 앞, 시계 방향(아래 가로선에서 왼쪽을 봄). 3번 반복.

```
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N06 --route N06,J06,J03,N04 --enable-motors --record --view
```

- [ ] J06에서 오른쪽(안쪽 세로선으로 올라감)을 고르고, 위 가로선에 합류하자마자 보라(N04)에서 멈춘다.

**9-4. 시작 위치 없이** — 아무 패치 앞에나 놓고 `--start` 없이 `--to N02`. 웹 화면의 "위치"가 처음 보이는 패치에서 "모름"에서 바뀌고, 파랑에서 멈추면 통과.

**9-5. 스퍼 끝에 주차했다가 빠져나오기** — 스퍼마다 3번씩.

```
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D01 --then N04 --enable-motors --record --view
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D07 --then N01 --enable-motors --record --view
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D02 --then N01 --enable-motors --record --view
python3 -m agv.tools.runlog data/runs/<시각>      # "이동(goto)" 칸의 스퍼 줄
```

- [ ] 주황(첫 줄)은 출발하자마자 패치 가운데쯤에서 왼쪽으로 제자리 회전해 스퍼를 타고(`스퍼 진입 left쪽 (옆 스퍼로 봄)`), 스퍼 끝 조금 앞에 선다.
- [ ] 선 자리: 차체 가운데가 스퍼 선 위(옆으로 ±2cm), 선 끝에서 0~4cm 앞(줄자). 차체 뒤쪽이 본선에서 얼마나 떨어졌는지도 잰다(위 README "스퍼 길이와 비켜 서기").
- [ ] 3초 뒤 후진해 본선으로 돌아와 이어 가서 `--then` 목표에 선다. `스퍼: 주차 1, 빠져나옴 1 / 후진 시작 1`, `종료 이유: nav_arrived`.
- [ ] 충전 스퍼(D07 분홍): 주황에서 유턴해 분홍까지 갔다가 스퍼에 들어간다. 분홍 패치는 14.9cm라 `runlog` 속도 보정 줄의 길이가 149로 나와야 한다(`patch.length_mm_by_color`).
- [ ] D02로 갈 때는 분홍을 지나 왼쪽 위 모서리를 돈 직후 주황 스퍼(모서리 끝에서 약 17cm)를 지난다(`--then N01`로 돌아올 때). 모서리를 막 돌아 비스듬한 채로 스퍼를 보는 자리라, 예전 스퍼 검출은 시뮬레이션에서 여러 번 놓쳤다(지금은 고침). 여기서 `스퍼를 못 봐서 한 바퀴` 가 나오면 영상과 함께 알려 준다.

**9-6. 반대 방향과 유턴** — goto를 시작할 때 `양방향, 패치 가운데·스퍼 끝에서 유턴`이 나오는지 본다. 각 3번.

```
# 반시계: 주황 앞에 반대(도안 왼쪽)를 보게 놓고 분홍까지
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --reverse --to N07 --enable-motors --record --view
# 보라에 섰다가 주황으로: 보라 가운데에서 유턴
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to N04 --then N01 --enable-motors --record --view
# 빨강 스퍼에 주차했다가 되돌아 나와 주황으로
python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D03 --then N01 --enable-motors --record --view
```

- [ ] 반시계: 스퍼가 오른쪽에 보이고(`tee side=right`), 합류(J03·J07)가 반대로는 갈림길로 보여도 바깥 고리 쪽 가지를 탄다. `다시 위치 잡음 0`.
- [ ] 유턴: 보라 가운데에서 스퍼 반대쪽으로 돌아 왔던 선을 거꾸로 탄다. `유턴: 지시 1, 완료 1`.
- [ ] 빨강 스퍼: `스퍼에서 나가기: …쪽으로 돌아 되돌아감`이 나오고 주황에 선다.

**안 되면**

| 증상 | 확인할 것 |
| --- | --- |
| 유턴하다 90도쯤에서 멈추고 옆 선을 탐 | 선이 화면에서 다 사라지는 순간이 없는 자리(가까운 다른 선)다. 그 패치에서 유턴하지 않게 맵에서 `uturn`을 지우거나 다른 패치를 목표로 한다 |
| 유턴·스퍼 탈출 직후 반대 가지를 탐 | 회전 직후 그 갈림길이 화면에 어떻게 보이는지 영상으로 본다(7절). 가지가 조향 줄에서 두 줄로 안 갈라져 보이면 고른 쪽이 안 먹는다 |
| 스퍼를 못 보고 지나감(`스퍼를 못 봐서 한 바퀴 돌아 다시`) | 7절처럼 영상으로 그 패치 근처 `tee`가 나오는지 본다. 스퍼 테이프가 짧거나 흐리면 `tee.ext_k`를 낮춘다 |
| 갈림 지점보다 일찍/늦게 회전해 스퍼 옆에 섬 | `geom.ctrl_ahead_mm` 측정을 다시 한다. `runlog` 스퍼 진입 줄에 "늦음"이 크면 그 앞 패치에서 교차 판정 때문에 늦게 본 것 |
| 선 끝을 넘어가거나 너무 앞에 섬 | `recover.park_back_mm`(기본 20)를 늘리거나 줄인다. `스퍼 끝 봄: 잰 스퍼 길이`가 줄자 값과 많이 다르면 `ctrl_ahead_mm`이 틀린 것 |
| 빠져나올 때 회전 뒤 스퍼로 다시 들어감 | 4단계 표의 `back_extra_mm`(후진 거리) |
| 갈림길에서 엉뚱한 쪽 | `runlog`의 갈림길 줄: 해석 노드가 맞는지, 손해(남은 거리)가 맵 길이와 맞는지. 해석이 틀리면 그 앞 이벤트가 맵과 안 맞은 것 |
| 위치를 자주 다시 잡음 | 맵을 만든 뒤 테이프를 바꿨거나 색 보정이 달라짐. 맵을 다시 만든다 |
| 패치 앞이나 뒤에 섬 | `--stop-offset`(mm)으로 조정. 속도 보정이 안 됐으면(`runlog` 속도 보정 칸) 거리도 틀린다 |
| `nav_gave_up` | 목표로 가는 갈림길을 계속 반대로 탐: 위 "엉뚱한 쪽"과 같음 |

## 10. 선반 인식 (집기·놓기 팔 동작 빼고)

선반 칸 상태를 카메라로 보고 서버에 보고하는 데까지 시험한다. 실제로 집고 놓는 팔 동작은 팔 담당 코드(`agv/task/grip.py`)가 들어온 뒤에 한다. 설계는 [docs/perception/shelf-perception.md](../docs/perception/shelf-perception.md), 메시지는 [docs/protocol/shelf-task.md](../docs/protocol/shelf-task.md).

선반 하나(N01용)로 10-1~10-5를 먼저 끝내고, 선반이 더 생기면 10-6을 한다. 1단계 렌즈 보정과 9단계(goto, 스퍼 주차)가 끝나 있어야 한다.

**미리 노트북에서 연습**(실물 없이 같은 순서·같은 출력): 브로커를 띄우고 터미널 둘에서
```bash
python3 sim/link_demo.py --host 127.0.0.1 --tasks                     # 가상 로봇(가상 창고·가상 팔)
python3 sim/link_demo.py --dispatch-only --robot-id sim-r1 --host 127.0.0.1 \
    --dispatch N01,D01 --action '{"type":"observe","shelf":"N01"}'      # 배차기
```

**10-0. 마커 인쇄와 붙이기** (노트북)

```bash
python3 -m agv.tools.markers           # data/markers/markers.pdf (shelves_*.png, items_*.png)
```

- [ ] **실제 크기(100%, "페이지 맞춤" 끔)**로 무광 종이에 인쇄하고, 페이지 아래 100mm 눈금을 자로 잰다(±1mm). 다르면 프린터 설정을 고친다. 마커 한 변(검은 테두리 바깥)이 25mm인지도 잰다.
- [ ] 선반 띠: 그 선반의 띠(N01은 ID 1~4)를 점선대로 통째로 잘라 선반 앞판에 붙인다. 마커 가운데가 윗면 모서리에서 18mm 아래, 칸 1이 선반을 마주 볼 때 왼쪽. 띠를 자르지 않고 통째로 붙여야 칸 간격(70mm)이 맞는다.
- [ ] 물건: 박스 앞면(로봇 쪽) 가운데에 바로 세워 붙인다(우유 30, 휴지 31, 계란 32, 주스 33). 다른 면에는 안 붙인다.
- [ ] 흰 여백을 자르거나 그 위에 글씨를 쓰지 않았다. 들뜬 곳이 없다.

**10-1. 선반 놓기**

1. 9단계처럼 로봇을 N01 스퍼 끝에 주차시킨다: `python3 -m agv.explore --mode goto --map maps/mat_ssafy_v3.json --start N01 --to D01 --enable-motors`.
2. 멈춘 자리에서 **차체 회전 중심(궤도 가운데)부터 170mm 앞**에 선반 앞 모서리가 오게, 스퍼 선과 직각으로 선반을 놓는다. 바닥에 테이프로 선반 자리를 표시한다.
3. 같은 주차를 2번 더 해서 멈추는 자리가 얼마나 흔들리는지 잰다(앞뒤·좌우 mm, 비틀림). 이 값이 팔이 감당해야 할 오차다.

- [ ] 주차 3번이 앞뒤 ±15mm, 좌우 ±10mm, 비틀림 ±5도 안. 넘으면 결과를 적어 둔다(인식은 되지만 팔 쪽이 어려워짐).

**10-2. 관측 자세 찾기** — 로봇을 스퍼 끝에 세운 채로(모터 꺼도 됨)

```bash
python3 -m agv.tools.shelfcheck --shelf N01 --sweep -45,-35,-25,-15,-5 --save-observe
```

5번(카메라 상하)을 바꿔 가며 10장씩 보고, 가장 잘 보인 각도를 로봇 설정(`config/robots/<ID>/perception.json`의 `observe_pose`)에 저장한다. 끝나면 주행 자세로 돌아간다.

- [ ] 가장 잘 보인 각도에서 `선반 찾음 10장`, `본 마커 ID`에 1~4가 다 있다.
- [ ] `debug_*.png`에서 마커 네 개가 초록 테두리로 잡히고 칸 판정 글자가 맞다.
- [ ] 끝난 뒤 카메라가 라인을 보는 자세로 돌아왔다(`camtool snap`의 화면이 1단계와 같음).

**10-3. 칸 판정**

이 시험은 영상으로 선반을 관측할 때만 한다. [칸 번호로 팔 자세 준비](SLOT_POSE.md)에는 필요 없다. 아래 명령은 저장한 사진으로 시험한다. 로봇 ID와 지도, 선반, 사진 경로, 촬영 당시 1번·5번 축 각도를 실제 값으로 바꾼다. 한 폴더에는 같은 위치와 자세에서 한 배치를 찍은 서로 다른 원본 사진 10장을 준비한다.

```bash
python3 -B -m agv.tools.shelfcheck --robot physical-1 --map maps/mat_ssafy_v3.json --shelf N01 --no-arm --camera "image:$PHOTO_DIR/raw_*.png" --pan "$PAN" --tilt "$TILT" --frames 10
```

| 놓는 법 | 기대 결과 |
| --- | --- |
| 다 비움, 기준 사진 없음 | 네 칸 모두 `unknown` |
| 다 비움, [빈칸 기준 사진 등록](../docs/perception/shelf-perception.md) 후 별도 촬영 | 배경이 10장 모두 일치한 칸만 `empty` |
| 칸 1 우유, 칸 3 주스 | `1=milk 3=juice`. 칸 2와 4는 빈칸이 확인되면 `empty`, 나머지는 `unknown` |
| 네 칸 다(우유·휴지·계란·주스) | 그대로 |
| 칸 2 휴지를 칸 안쪽 끝까지 밀어 둠(앞 모서리에서 15mm 안쪽) | `2=tissue` |
| 칸 4에 박스를 둔 채 물품 마커만 가리고 칸 앞면 마커는 보이게 함 | `4=unknown` |
| 기준 사진과 다른 각도, 배경 가림, 요청한 사진 수 미달 | 확인하지 못한 칸은 `unknown` |

- [ ] 물품 종류 오판과 물품이 있는데 `empty`로 나온 경우가 모두 0건이다. 오판한 기준값은 제거하고 촬영 조건을 점검한다.
- [ ] `판정`이 장당 1000ms 안(젯슨). 느리면 시간을 적어 둔다.
- [ ] `하얗게 날아감`, `검게 묻힘`이 각각 5% 아래. 조명이 바뀌는 자리(창가 등)면 시간대를 바꿔 한 번 더.

**10-4. 위치 정확도** (팔로 집을 때 쓸 값)

shelfcheck 출력의 `선반 앞 모서리 가운데: 앞 …mm, 왼쪽 …mm, 비틀림 …도`를 줄자로 잰 값과 비교한다(차체 회전 중심 기준, 왼쪽이 +).

- [ ] 앞·왼쪽 모두 줄자와 10mm 안, 비틀림 3도 안.
- 오차가 크면 렌즈 보정(1단계)을 확인하고 1번 축 위치 `s1_axis_x_mm`, 카메라 높이 `camera_z_mm`, 1번 축에서 카메라까지 거리 `camera_x_from_s1_mm`를 다시 잰다. 로봇 파일 `config/robots/<ID>/perception.json`의 `robot_geom`에 기록한다. 앞뒤만 일정하게 어긋나면 `camera_x_from_s1_mm`, 높이에 따라 어긋나면 `camera_z_mm`이나 `tilt_offset_deg`를 확인한다. 보정 후 빈칸 기준 사진과 10-3의 결과를 다시 확인한다.

**10-5. 비뚤게 섰을 때**

로봇을 스퍼 끝에서 손으로 좌우 2cm 옮기거나 10도 돌려 놓고 10-3을 한 번씩 한다. `--pan 20`, `--pan -20`(1번을 돌려 봄)도 해 본다.

- [ ] 틀린 판정은 0. 화면 밖으로 나간 칸만 `unknown`.

**10-6. 서버 주문으로 보기** — 젯슨에서 선반 작업을 켠 serve, 노트북에서 배차기

```bash
# 젯슨: 로봇은 N01 앞(라인 위)에 놓음
MQTT_HOST=<노트북 IP> python3 -m agv.explore --mode serve --map maps/mat_ssafy_v3.json --start N01 --tasks --enable-motors --view
# 노트북
python3 sim/link_demo.py --dispatch-only --robot-id physical-1 --host 127.0.0.1 \
    --dispatch N01,D01 --action '{"type":"observe","shelf":"N01"}' \
    --then "D01,N01,J02;J02,J07,N03,N02,N07,N01,D01" --then-action '{"type":"load","shelf":"N01","slot":1}'
```

(한 주문 안에서 같은 노드를 두 번 지나는 경로는 스퍼 끝이 있으면 안 받으므로, 한 바퀴를 J02에서 끊어 두 작업으로 보낸다.)

- [ ] 첫 작업: D01에 주차 → 카메라가 선반을 봄 → 배차기에 `선반 N01(before): …`(실제와 같음), `작업 결과 … observe N01: done`. 상태가 `WORKING`이었다가 `IDLE`.
- [ ] 카메라가 주행 자세로 돌아오고, 둘째·셋째 작업으로 스퍼를 빠져나와 안쪽 왼쪽 세로선을 거쳐 한 바퀴 돌아 다시 D01에 주차한다.
- [ ] 셋째 작업(집기)은 팔 동작이 아직 없으니 `failed (arm_unavailable)`로 끝나고, 선반 상태(before)는 맞게 온다. 로봇은 다음 주문을 받을 수 있다(`IDLE`).
- [ ] 선반을 치우고 첫 작업을 다시 하면 `failed (shelf_not_seen)`.
- [ ] 경로가 스퍼 끝에서 끝나지 않는 작업 주문(예: `--dispatch N01,J02` + action)은 배차기에 `[거절] … must end at that shelf's spur end`.

선반이 더 있으면 N03(휴지, 스퍼가 합류 바로 뒤라 비뚤게 주차될 수 있음)에서 한 번 더 한다. 칸이 화면 밖이면 로봇 기록(`events.jsonl`)에 `task_pan`(1번을 그 칸 쪽으로 돌려 다시 봄)이 나와야 한다.

**안 되면**

| 증상 | 확인할 것 |
| --- | --- |
| 마커를 하나도 못 찾음 | 10-2 각도 범위를 넓혀 다시. `raw_*.png`에 선반이 보이는지. 밝기(`하얗게 날아감`/`검게 묻힘`)가 크면 조명. 주행 해상도에서만 안 되면 `--full`로 비교해 보고 결과를 알려 줌 |
| 칸 마커는 찾는데 물건이 `unknown` | 물건 마커가 비스듬하거나 광택 반사. 무광, 바로 세워 붙였는지 |
| 다른 물건으로 판정 | 박스에 붙인 마커 ID 확인(물건 이름 옆 id). 박스 다른 면에도 마커가 있으면 뗌 |
| `다른 선반(…)의 칸 마커만 보여요` | 선반 띠를 다른 선반 것으로 붙임 |
| 선반 위치가 줄자와 1cm 넘게 다름 | 10-4 |
| 서버 주문이 `[거절]` | 젯슨에서 `--tasks`를 켰는지, 경로가 그 선반의 스퍼 끝(D0k)에서 끝나는지 |
| 작업 뒤 라인을 못 따라감 | 주행 자세로 안 돌아옴: 저장한 카메라 자세(`camtool arm --read`)와 비교. 팔이 걸렸는지 |
| `timeout` | 서보 통신. `camtool arm --read`로 1·5번이 읽히는지 |

시험한 폴더(`data/shelfcheck/<시각>/`, `data/runs/<시각>/`)와 배차기 기록(`data/link_demo/dispatch.jsonl`)을 같이 공유한다. `raw_*.png`가 있으면 노트북에서 `shelfcheck --camera "image:<폴더>/raw_*.png" --no-arm`으로 그대로 다시 볼 수 있다.

## 11. 실물 집기·놓기 드라이버 확인

2026-12-22 기준 `feature/bench-grip`의 팀 실험 기록이 있다. 2026-12-17 physical-2에서 4cm 박스를 146mm 받침에 놓고 인식, 접근, 집기, 40mm 들기, 다시 인식, 제자리에 내려놓기까지 성공했다. 이 브랜치에는 1번 서보 방향·정지 대기 수정과 physical-2 전용 렌즈·관절 보정값도 포함되어 있다. PR은 아직 병합 전이며 선반 작업용 `agv/task/grip.py`, 운반 자세, 선반에서의 실제 집기·놓기는 후속 작업으로 명시되어 있다. [PR #68 실험 기록](https://github.com/SSAFY16-PJT-AGV/AGV/pull/68)

- [팀 시험 코드 `agv/tools/benchgrip.py`, 커밋 `ed680238`](https://github.com/SSAFY16-PJT-AGV/AGV/blob/ed680238b4ac2b3c801063d5fffd45c203ca6542/agv/tools/benchgrip.py)
- [physical-2 전용 보정 설정](https://github.com/SSAFY16-PJT-AGV/AGV/tree/ed680238b4ac2b3c801063d5fffd45c203ca6542/agv/config/robots/physical-2)

### Jetson에서 구동 없이 확인

AGV 저장소 루트에서 아래 명령은 파일, 현재 브랜치, 장치의 존재만 확인한다. 팔 서보 라이브러리나 로봇 제어 모듈을 import하지 않는다.

```bash
git symbolic-ref --short HEAD
git rev-parse HEAD
git status --short -- agv/task agv/config/robots
find agv -type f \( -name 'grip.py' -o -iname '*gripper*.py' -o -name 'benchgrip.py' \) -print
git grep -n -E '^def (grip|pick|place)\(' -- '*.py' || true
printf 'AGV_ROBOT_ID=%s\n' "${AGV_ROBOT_ID:-}"
if [ -f agv/config/robot_id ]; then cat agv/config/robot_id; fi
if [ -d agv/config/robots ]; then
  find agv/config/robots -maxdepth 2 -type f \( -name perception.json -o -name camera_calib.json -o -name explore.json \) -print
fi
ls -l /dev/ttyTHS1
for d in "${SCSCTRL_PATH:-}" "$HOME/JETANK" "$HOME/jetbot/JETANK" "$HOME/Notebooks/JETANK" /workspace/JETANK /workspace/jetbot/notebooks/JETANK; do
  if [ -n "$d" ] && [ -f "$d/SCSCtrl/TTLServo.py" ]; then printf '%s\n' "$d/SCSCtrl/TTLServo.py"; fi
done
python3 - <<'PY'
import ast
from importlib.util import find_spec
from pathlib import Path

spec = find_spec('SCSCtrl')
print('SCSCtrl package:', spec.origin if spec else 'absent from standard import path')
path = Path('agv/task/grip.py')
if path.is_file():
    tree = ast.parse(path.read_text(encoding='utf-8-sig'))
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == 'grip':
            print('grip parameters:', [arg.arg for arg in node.args.args])
else:
    print('agv/task/grip.py absent')
PY
```

`benchgrip look`도 관측 자세에서 1·5번 서보를 움직일 수 있으므로 위 확인에는 사용하지 않는다. physical-2의 보정치는 physical-1에 그대로 적용하지 않는다.

### 현재 serve가 요구하는 계약

`agv/explore.py`의 `_make_tasks()`는 `agv.task.grip.grip`을 선택적으로 불러 `ThreadedArm(grip_fn=...)`에 건넨다. `agv/task/executor.py`의 `act` 단계가 넘기는 명령은 아래 형식이다.

| 필드 | 의미 |
| --- | --- |
| `op` | `pick` 또는 `place` |
| `slot` | 해당 선반 안의 1~4번 칸 |
| `center_mm` | 차체 회전 중심을 기준으로 `[x, y, z]` mm. 앞, 왼쪽, 위가 +. 집을 때 z는 잡을 높이, 놓을 때 z는 선반 윗면 |
| `yaw_deg`, `shelf_yaw_deg` | 물체 및 선반 방향(도), 관측에 따라 `None` 가능 |
| 반환값 | 실제 동작이 끝난 뒤 `(True, None)` 또는 `(False, 실패 이유 문자열)` |

팔 드라이버는 해당 로봇의 보정값으로 좌표를 변환하고 집기·놓기 동작과 실제 결과를 판정한다. 완료 후 카메라로 목표 칸을 다시 볼 수 있어야 하며, 집은 물체는 주행 자세에서도 유지해야 한다. `TaskExecutor`는 30초에 팔 명령을 타임아웃 처리하지만 `ThreadedArm`은 실행 중인 함수를 취소하지 않으므로, 드라이버의 제한 시간과 안전한 정지 동작을 실물 시험에서 검증한다.

`grip_fn`이 없으면 `pick_place` 기능은 `false`로 보고되고 집기·놓기는 `arm_unavailable`이다. 현장에서는 10절 선반 관측·위치 보정, 팀 브랜치의 서보 방향·정지 대기 수정, 해당 로봇의 그리퍼·카메라 보정, 실제 선반에서 집기·운반·다른 칸에 놓기 검증을 끝내고 자동 주문을 시작한다.
