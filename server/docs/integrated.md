# 관제탑과 AGV를 함께 연결하기

`final/one-click` 안의 앱 `server.main:app` 한 개가 PC에서 관제 웹, 실물 주행 명령, 재고와 Unreal을 처리한다. 서버와 트윈을 따로 내려받을 필요가 없다.

| 연결 | 맡은 일 |
|---|---|
| Pi MQTT → SSH 터널 → PC | 관제탑의 선반 관측과 재고 갱신 |
| Jetson ↔ 상호 TLS MQTT ↔ PC | 주행 주문·정지 요청, 차량 상태·관측·이벤트 |
| PC `127.0.0.1:8790` | [관제 웹](http://127.0.0.1:8790/control/), `/ws/digital-twin`, `/status`, `/command` |

두 MQTT 경로는 권한이 다르다. Pi 쪽에서 같은 이름의 차량 위치를 보내도 서버는 전용 주행 연결로 확인한 차량 보고를 사용한다. 위치를 잃으면 트윈에서 오래된 위치를 현재 위치로 표시하지 않는다. 거리 추정치는 표시용이다.

## 준비

1. [장비 등록](one_click.md)을 마친다. 아래 절차는 `physical-1` 한 대에서 팔을 사용하지 않는 기본 주행을 다룬다. 선반의 칸을 향한 자세와 자동 복귀가 필요할 때는 [칸별 준비 설정](../../agv/SLOT_POSE.md)을 적용한다. 집게와 자동 배차는 이 명령으로 작동하지 않는다. Pi와 Jetson에 이 브랜치와 호환되는 코드와 장비별 보정값이 있어야 한다.
2. PC에 PowerShell 7.4 이상과 Mosquitto를 준비한다. 기본 경로는 `.venv/mqtt-tools/mosquitto.exe`다. 다른 곳에 설치했다면 실행 창에서 `$env:AGV_TRANSIT_MOSQUITTO`에 실행 파일의 절대 경로를 지정한다. `START-LIVE.cmd`나 별도 주행 서버가 같은 장비 또는 포트를 사용 중이면 먼저 종료한다.
3. Jetson에서 개인 키와 이름이 `CN=receiver`인 인증서 서명 요청서(CSR)를 만든다. 개인 키는 Jetson에만 두고 공개 요청서를 PC로 옮긴다. PC와 장비 시각을 확인한다. PC의 PowerShell 7에서 다음을 실행한다.

```powershell
$pc = Read-Host "Jetson에서 접속할 PC의 IPv4 주소"
$csr = Read-Host "차량이 만든 CSR의 로컬 경로"
$session = Join-Path $PWD (".field/" + [guid]::NewGuid().ToString("N"))
.\server\New-TransitSession.ps1 -OutputDir $session -TeamServe -EditorPort 8790 -BrokerIP $pc -ReceiverCsr $csr
Get-FileHash "$session/tls.zip" -Algorithm SHA256
$session
```

기본은 주문마다 본선 색상 패치 또는 등록된 선반 가지 끝의 ID를 지정한다. 패치 ID는 본선에 정차하고 선반 가지 끝 ID는 본선에서 선반 쪽으로 진입해 정차한다. 진입 방향은 지도와 도착 방향에서 계산한다. 이동 주문은 팔과 집게를 작동시키지 않는다. 충전 구역과 연결이 모호한 가지 끝은 선반 목적지로 사용할 수 없다.

`physical-1` 이동·준비 주문의 패치 간 경로는 별도 옵션 없이 [색패치 경로표](../../mapping/patch_routes/README.md)와 자동으로 대조한다. 관제가 확인한 출발 방향으로 기존 경로를 계산한 뒤, 각 패치 구간의 노드와 방향별 간선이 경로표와 정확히 일치할 때 그 경로를 주문에 넣는다. 충전소·선반 가지 진출입과 `released_until`은 기존 관제와 주행기가 관리한다. 예를 들어 D07에서 N04로 가는 주문은 `D07 → N07 → N01 → J02 → J03 → N04`다. 지도 파일, 로드된 서버 지도 또는 경로표가 일치하지 않으면 주문을 발행하지 않는다. 패치 사이 구간이 없는 경로도 지도 일치를 검사한다.

서버의 `maps/mat_ssafy_v3.json`, `server/examples/mat_ssafy_v3.json`과 `mapping/patch_routes/`가 같은 배포본이어야 한다. 현장 차량의 지도와 설정이 호환되는지도 별도로 확인한다. 2호기의 기록 시간과 구동 설정은 1호기 명령에 사용하지 않는다. 경로표 연결 자체는 모터를 켜거나 차량에 주문을 보내지 않으며, 실물 경로의 성공을 보장하지 않는다.

경로를 미리 지정하려면 세션 생성 명령에 `-Stops $destination` 또는 `-Stops $via,$destination`을 추가한다. 두 변수에는 지도 노드 ID를 넣는다. 중간 정차 뒤에는 정차 증거가 확인되면 다음 구간이 자동으로 허가된다.

가지 끝에서 출발하려면 첫 허가 구간에 T자를 지난 뒤 탈 본선까지 포함해야 한다. 바로 앞 T자만 목적지나 첫 정차점으로 지정하면 출구를 결정할 수 없어 서버가 전송 전에 거절한다. 이때는 새 수신기 연결 없이 다른 목적지를 지정할 수 있다. 단, 세션 생성 시 `-Stops`로 고정한 경로를 바꾸려면 새 세션이 필요하다.

## 실행과 확인

1. Jetson에 `tls.zip`만 전달해 SHA-256을 비교하고 새 폴더에 푼다. 세션 폴더 전체나 PC의 키 파일을 전달하지 않는다. PC의 **AGV.cmd 9번**에 새 세션 경로를 입력하거나 다음 명령을 실행한다. 시작만으로 차량이 움직이지 않는다.

   ```powershell
   .\START-INTEGRATED.cmd "$session"
   ```

2. PC 창을 유지한다. Jetson에서 압축을 푼 폴더를 작업 위치로 두고 `python3 relay.py <차량 개인 키 경로>`를 실행한다. 중계기는 차량 내부의 `127.0.0.1:28959`만 연다. 이 세션에서 차량 카메라는 주행 수신기가 전담한다.
3. 처음에는 가지 끝에서 본선을 향해 정렬하고 정지 영상에서 T자와 세로선, 패치를 확인한다. [차량 수신기](../../agv/README.md#서버-주문으로-움직이기-serve) `agv.explore`에 `--mode serve --robot physical-1 --map maps/mat_ssafy_v3.json --no-arm --mqtt-host 127.0.0.1 --mqtt-port 28959`와 실제 배치에 맞는 `--start` 가지 끝 ID, 시간 제한을 지정한다. 본선의 패치 ID만 `--start`로 주면 정차 증거가 없어 새 주문을 시작할 수 없다. 실물 모터는 별도 활성화가 필요하다. 현장에서 회전·정지 공간과 전원 차단 수단을 확보한 상태에서만 활성화한다. 관제 프로세스는 차량 수신기를 자동 실행하지 않는다.
4. PC에서 두 번째 PowerShell 창을 열고 저장소 루트에서 상태를 읽는다.

   ```powershell
   $session = Read-Host "시작할 때 출력된 세션 폴더 경로"
   .\server\Send-Transit.ps1 -Folder $session -Command 상태
   ```

   관제 웹에서 Pi 연결과 차량 위치를 확인한다. 첫 출발 전에 `broker`와 `editor`가 참이고 `phase=READY`, `last.status=IDLE`, `last.hold_ready=true`여야 한다. `editor`는 내부 감시 스트림의 수신 상태다. Unreal 화면 표시는 별도로 확인한다. 실제 차체 위치와 방향이 일치할 때만 주문한다.
5. 목적지 선택 모드에서 출발 지시를 받으면 다음 명령을 한 번 실행한다.

   ```powershell
   $target = Read-Host "목적지 패치 또는 선반 가지 끝 ID"
   $order = .\server\Send-Transit.ps1 -Folder $session -Command 이동 -Destination $target
   $order
   ```

   `-Stops`로 만든 세션은 목적지 인자 없이 `-Command 이동`으로 제출한다. 목적지 선택 모드의 다음 주문은 `PARKED`와 실제 정차를 확인한 뒤 새 목적지와 `-AfterOrder $order.order_id`를 함께 지정한다. 시작 노드와 진입 방향, 지도에서 경로를 계산한다. 응답이 불확실하면 재전송하지 말고 상태와 차량을 확인한다.

## 정지와 종료

```powershell
.\server\Send-Transit.ps1 -Folder $session -Command 정지
.\server\Send-Transit.ps1 -Folder $session -Command 상태
```

`HOLDING`은 정지 요청 단계다. 원격 정지가 늦어질 수 있으므로 위험 시 현장에서 즉시 전원을 차단한다. 차량 오류가 나더라도 관제 앱은 유지된다. 복구하려면 정지와 수신기 종료를 확인한 뒤 연결된 브로커에서 `-Command 초기화`로 이전 수신기 세션을 폐기하고 새 수신기와 위치를 확인한다. 브로커 자체가 종료됐다면 새 세션이 필요하다.

차량 정지와 수신기 종료를 확인하고 PC 실행 창에서 Ctrl+C로 서버를 닫는다. 세션 폴더는 재사용하지 않는다. `arrivals.jsonl`, `route.jsonl`, `submitted.json`은 차량의 `events.jsonl`과 대조한다. 개인 키나 인증 정보가 있는 폴더를 저장소에 올리지 않는다.
