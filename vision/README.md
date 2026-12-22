# 고정 선반 카메라 재고 관측

Pi의 C270 카메라 프로세스에서 기존 N02 마커 관측과 칸별 재고 관측을 함께 발행한다. 팀 ArUco 사전(DICT_4X4_50)과 마커 ID를 그대로 사용한다.

| 선반 | 용도 | 칸 마커 ID |
| --- | --- | --- |
| N01 | 미분류 상품 | 1~4 |
| N02 | 우유 | 5~8 |
| N03 | 휴지 | 9~12 |
| N04 | 계란 | 13~16 |
| N05 | 주스 | 17~20 |
| N06 | 고객 매대 | 21~24 |

물품 마커는 30(우유), 31(휴지), 32(계란), 33(주스)이다.

## 카메라 보정

라즈베리파이 대신 Windows PC에 C270을 직접 연결할 때에도 같은 인식·보정 코드를 사용한다. `--camera-index`로 연결한 USB 카메라를 명시하며, [PC 카메라와 MQTT 직접 연결 절차](../server/docs/pi_free_field.md#3-usb-웹캠-windows-pc)를 따른다.

1. C270를 고정하고 네 칸의 내부와 각 칸 앞면 마커가 모두 보이게 한다. 실제로 빈 선반을 준비한다.
2. 기존 카메라 송신기를 종료하고 빈 참조 사진을 Pi에 한 장 저장한다. 이 명령을 선택할 때만 이미지를 저장하며 MQTT에는 영상을 보내지 않는다.

Pi에 저장소가 이미 있으면 저장소 루트에서 실행한다.

```bash
mkdir -p ~/agv-calibration
python3 -m vision.n02_camera --reference-out ~/agv-calibration/n02_empty.png
```

기존 Windows SSH 실행기로 카메라 코드를 전송하는 방식이라면 Pi의 저장소를 새로 설치할 필요가 없다. Pi SSH 터미널에서 `mkdir -p ~/agv-calibration`을 한 번 실행하고, Windows의 AGV 저장소 루트에서 아래 명령을 실행한다. `/home/pi` 부분은 실제 Pi의 홈 경로로 바꾼다.

```powershell
New-Item -ItemType Directory -Force .\data\n02-calibration
.\.venv\Scripts\python.exe -m server.tools.pi_camera --reference-out /home/pi/agv-calibration/n02_empty.png
```

별도 Pi SSH 터미널에서 촬영하려면 같은 카메라 실행 번들을 Windows에서 만들고 전송할 수 있다.

```powershell
.\.venv\Scripts\python.exe -c "from pathlib import Path; from server.tools.pi_camera import bundle; Path('data/n02-calibration/camera.pyz').write_bytes(bundle())"
scp .\data\n02-calibration\camera.pyz pi@pi.example.invalid:/home/pi/agv-calibration/
```

Pi 터미널에서 기존 C270 실행기의 `N02 Python:`에 나온 인터프리터로 `camera.pyz`를 실행한다. 시스템 Python에 NumPy·OpenCV가 설치되어 있다면 다음과 같다.

```bash
python3 ~/agv-calibration/camera.pyz --reference-out ~/agv-calibration/n02_empty.png
```

Pi에서 NumPy·OpenCV 설치가 필요한 경우에는 기존 [오프라인 설치 절차](../server/docs/n02_vision.md)를 먼저 따른다. 참조 사진은 MobaXterm의 SFTP 파일 창이나 다음 SCP 명령으로 PC의 보정 폴더에 복사한다. 예제 호스트와 사용자 이름은 실제 장비에 맞춘다.

```powershell
scp pi@pi.example.invalid:/home/pi/agv-calibration/n02_empty.png .\data\n02-calibration\
.\.venv\Scripts\python.exe -m vision.shelf_inventory --inspect .\data\n02-calibration\n02_empty.png
```

출력으로 실제 해상도와 검출한 마커의 ID, 네 꼭짓점, 가장 짧은 변의 픽셀 길이를 확인할 수 있다.

3. 사진의 실제 픽셀 좌표에서 각 칸 내부 영역을 사각형으로 지정한다. 서로 겹치거나 칸 앞면 마커를 포함하면 안 된다. 칸마다 물체가 차지할 영역 전체와 물체가 없을 때 보이는 배경이 포함되어야 한다. 네 칸 마커가 하나씩 충분한 크기로 검출되는지 확인한다.

   PC에서 [오프라인 ROI 보정 도구](shelf_calibration.html)를 열면 빈 참조 사진 위에서 4개 칸을 드래그하여 보정 JSON을 만들 수 있다. `--inspect` 출력을 JSON 파일로 저장해 함께 불러오면 마커 겹침, 칸 크기와 배경 무늬를 먼저 확인할 수 있다. 저장한 설정은 다음 단계의 실제 인식기 검사로 최종 확인한다.
4. 아래 형식의 JSON을 PC의 참조 사진과 같은 폴더에 `n02.json`으로 저장한다. 좌표는 형식 설명용 예시이며 실제 거치 후 측정한 값으로 바꾼다. 다른 선반은 선반 ID, 카메라 ID, 칸 ID와 참조 사진·좌표를 해당 선반에 맞춘다.

```json
{
  "camera_id": "shelf-n02-camera",
  "shelf_id": "N02",
  "frame_size": [1280, 720],
  "empty_reference": "n02_empty.png",
  "slots": [
    {"slot_id": 5, "roi": [100, 170, 330, 460]},
    {"slot_id": 6, "roi": [350, 170, 580, 460]},
    {"slot_id": 7, "roi": [600, 170, 830, 460]},
    {"slot_id": 8, "roi": [850, 170, 1080, 460]}
  ]
}
```

ROI는 `[x0,y0,x1,y1]` 픽셀 좌표이다. `x1`, `y1`은 포함하지 않는 끝 좌표다. 카메라 움직임이나 해상도 변경이 있으면 보정해야 한다. 실제 설치에서는 빈 영역의 모든 부분에 구분 가능한 배경 무늬가 보이게 하라. 평면의 밝고 단색인 배경은 물건의 마커가 보이지 않더라도 빈칸으로 판정하지 않는다.

5. PC에서 JSON과 참조 사진을 대조하고, 각 ROI를 실제 칸 마커에 선으로 연결한 확인 이미지를 만든다.

```powershell
.\.venv\Scripts\python.exe -m vision.shelf_inventory --check-config .\data\n02-calibration\n02.json --preview-out .\data\n02-calibration\preview.png
```

각 칸의 `empty_reference_ready`가 true인지 확인하고, `preview.png`를 열어 네 칸의 ROI가 올바른 ID와 연결되었는지 살펴본다. 필요하면 좌표·거치·조명을 조정한다. 이 검사는 참조 사진과 설정을 검증하므로 Pi 카메라·브로커에 접속하지 않는다.

6. 보정 JSON을 실제 Pi의 참조 사진과 같은 폴더로 전송한다. 참조 사진과 JSON은 같은 이름으로 유지한다.

```powershell
scp .\data\n02-calibration\n02.json pi@pi.example.invalid:/home/pi/agv-calibration/
```

## 현장 실행

기존 Pi 환경(NumPy, OpenCV, Mosquitto 또는 Paho MQTT)과 현재 broker를 사용한다. 아래처럼 보정한 설정 파일을 지정하면 N02의 기존 마커 보고도 함께 발행한다.

```bash
python3 -m vision.n02_camera --start --inventory-config ~/agv-calibration/n02.json
```

여러 USB 카메라 중 하나를 선택해야 하면 `--device /dev/video0` 또는 해당 V4L2 장치 링크를 지정한다. MQTT 접속은 `MQTT_HOST`, `MQTT_PORT` 및 필요한 경우 `MQTT_USERNAME`, `MQTT_PASSWORD`, `MQTT_TLS_CA` 환경변수로 설정한다. 인증 정보를 사용하면 TLS CA가 필요하며 자격 증명은 명령 인수에 넣지 않는다.

기존 Windows SSH 실행기에서 보정 파일을 사용하는 경우 해당 Pi의 절대 경로를 `.env.pi`의 `PI_INVENTORY_CONFIG`로 지정하고 `start-pi-camera.cmd`를 실행한다.

```dotenv
PI_INVENTORY_CONFIG=/home/pi/agv-calibration/n02.json
```

서버의 `AGV_LIVE_CONFIG` 파일에는 같은 카메라 ID를 해당 선반에 대응시킨다(예제 `"cameras":{"N02":"shelf-n02-camera"}`). 다른 카메라 프로세스로 같은 카메라 장치를 동시에 열지 않는다. N02 이외의 설정을 사용하면 해당 선반의 재고 관측을 발행한다.

### 한 카메라로 보관 선반 4개 관측하기

N02~N05의 16칸이 한 화면에 들어오는 경우 빈 선반 전체를 촬영한 사진으로
선반마다 보정 JSON을 하나씩 만든다. 보정 도구에서 카메라 ID를 `tower-storage`로
지정한 뒤 선반을 바꿔 가며 각 선반의 4칸을 따로 저장한다. 같은 카메라의
`camera_id`와 `frame_size`는 모두 같아야 하고, 각 `shelf_id`는 달라야 한다.
칸 영역은 다른 선반의 영역과도 겹치면 안 된다. 모든 칸 마커가 선명한지,
비어 있는 각 칸의 배경이 구별되는지 보정 도구와 `--check-config`로 확인한다.

Pi에서 같은 프로세스에 `--inventory-config`를 반복한다. 아래 명령은 네 JSON을
현재 작업 폴더에서 읽는다. 최신 코드로 다시 만든 `camera.pyz`에도 같은 옵션을
줄 수 있다. Windows SSH 실행기의 `PI_INVENTORY_CONFIG`는 경로 하나만 전달한다.

```bash
python3 -m vision.n02_camera --start --inventory-config n02.json --inventory-config n03.json --inventory-config n04.json --inventory-config n05.json
```

서버 설정의 `cameras`에 실제 관측하는 선반을 등록한다. 다른 관제탑에 연결된
선반도 있다면 해당 항목은 유지한다.

```json
{"cameras":{"N02":"tower-storage","N03":"tower-storage","N04":"tower-storage","N05":"tower-storage","N06":"tower-display"}}
```

한 프레임에서 마커를 한 번 검출하고, 각 선반의 `vision/shelf/<shelf_id>`에
같은 촬영 시각과 서로 다른 `capture_id`로 4칸씩 전송한다. 여러 선반을 함께
촬영할 때 `vision/markers/N02`에는 N02 칸 마커와 N02 영역 안의 상품 마커만
포함한다. 한 선반의 발행이 실패하면 해당 선반의 연속 판정을 다시 시작한다.

## 판정 및 MQTT 메시지

- 카메라의 전체 마커 꼭짓점을 이용하여 한 개의 상품 마커가 하나의 칸 ROI 내부에 완전히 들어오는지 확인한다. 칸 마커가 보이지 않거나 중복, 이동, 작은 마커, 겹치는 상품, 알 수 없는 마커는 해당 칸을 `unknown`으로 표시한다.
- 물품 마커가 없을 때에는 빈 참조 사진과 실제 이미지가 일치해야 `empty`로 판정한다. 배경이 단색이거나 물체·그림자·반사로 가려지면 `unknown`이다. 배경의 가시성 및 실제 물체 없는 상태는 설치 후 사진으로 확인해야 한다.
- 기본값은 1초 간격 세 장 연속 일치한 경우에만 확정한다. 불일치, 인식 오류, 카메라 지연은 확인 전까지 `unknown`을 보고한다.
- 설치 현장에서 필요한 경우 JSON의 `stable_frames`, `anchor_tolerance_px`, `min_marker_px`, `empty_pixel_delta`, `empty_mean_delta`, `empty_changed_fraction`를 조정할 수 있다. 기본값은 각각 3, 8px, 40px, 25, 8, 0.025이다. 빈칸 오판 없이 실제 빈 상태를 확인한 후에만 보정값을 운용에 사용한다.

기존 `vision/markers/N02` 메시지는 그대로 유지한다. 재고 관측은 QoS 1, retain=false로 `vision/shelf/<shelf_id>`에 아래 JSON을 보낸다. 각 메시지는 독립 캡처 ID와 캡처 UTC Unix 초를 포함한다.

```json
{
  "camera_id": "shelf-n02-camera",
  "capture_id": "e39e391cfb0348a3bea1269e10ab8f7a",
  "captured_at": 1770000000.125,
  "shelf_id": "N02",
  "slots": [
    {"slot_id": 5, "state": "occupied", "product_type": "milk", "marker_id": 30},
    {"slot_id": 6, "state": "empty", "product_type": null, "marker_id": null},
    {"slot_id": 7, "state": "unknown", "product_type": null, "marker_id": null},
    {"slot_id": 8, "state": "unknown", "product_type": null, "marker_id": null}
  ]
}
```

Pi의 캡처 시간과 서버 시계를 동기화한다. 관측기는 재고 상태를 보고하고 작업·구간·적재 허가와 재고 저장은 중앙 서버가 담당한다.

## 소프트웨어 검사

```bash
python3 -m unittest vision.test_shelf_inventory vision.test_n02_camera vision.test_n02_publisher -v
```

합성 이미지와 가짜 카메라/MQTT 클라이언트를 쓰는 검사다. 실제 현장에서는 모든 칸에 물건을 놓았다 치우고 마커를 가린 상태, 비뚤어진 상태, 주행 중 가려지는 상태까지 확인한다.
