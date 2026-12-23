# 관제탑과 AGV를 함께 연결하기

`final/one-click` 안의 앱 `server.main:app` 한 개가 PC에서 관제 웹, 실물 주행 명령, 재고와 Unreal을 처리한다. 서버와 트윈을 따로 내려받을 필요가 없다.

| 연결 | 맡은 일 |
|---|---|
| Pi MQTT → SSH 터널 → PC | 관제탑의 선반 관측과 재고 갱신 |
| Jetson ↔ 상호 TLS MQTT ↔ PC | 주행 주문·정지 요청, 차량 상태·관측·이벤트 |
| PC `127.0.0.1:8790` | [관제 웹](http://127.0.0.1:8790/control/), `/ws/digital-twin`, `/status`, `/command` |

두 MQTT 경로는 권한이 다르다. Pi 쪽에서 같은 이름의 차량 위치를 보내도 서버는 전용 주행 연결로 확인한 차량 보고를 사용한다. 위치를 잃으면 트윈에서 오래된 위치를 현재 위치로 표시하지 않는다. 거리 추정치는 표시용이다.

## 준비

1. [장비 등록](one_click.md)을 마친다. 한 세션은 선택한 차량 한 대의 빈 차 이동만 허용한다. 이 경로에서 팔, 집게, 자동 배차는 작동하지 않는다. Pi와 Jetson에 이 브랜치와 호환되는 코드와 장비별 보정값이 있어야 한다. 기본값은 1번이다. 2번은 `.\AGV.cmd register --slot 02`로 등록한다. PC의 `.env.pi`에 `AGV_JETSON_02=physical-2`, `JETSON_02_SSH_TARGET`, `PI_SSH_TARGET`, `PI_MQTT_PORT`가 필요하다. 장비마다 다른 호스트를 지정하고 2번 Jetson 계정의 USB 직렬 장치 읽기 권한을 확인한다.
2. PC에 PowerShell 7.4 이상과 Mosquitto를 준비한다. 기본 경로는 `.venv/mqtt-tools/mosquitto.exe`다. 다른 곳에 설치했다면 실행 창에서 `$env:AGV_TRANSIT_MOSQUITTO`에 실행 파일의 절대 경로를 지정한다. `START-LIVE.cmd`나 별도 주행 서버가 같은 장비 또는 포트를 사용 중이면 먼저 종료한다.
3. 선택한 Jetson에서 개인 키와 이름이 `CN=receiver`인 인증서 서명 요청서(CSR)를 만든다. 개인 키는 해당 Jetson에만 두고 공개 요청서를 PC로 옮긴다. PC와 장비 시각을 확인한다. 다음은 PC의 PowerShell 7에서 2번 세션을 준비하는 예시다. 1번은 `-Slot 02`를 생략한다.

```powershell
$pc = Read-Host "Jetson에서 접속할 PC의 IPv4 주소"
$csr = Read-Host "차량이 만든 CSR의 로컬 경로"
$session = Join-Path $PWD (".field/" + [guid]::NewGuid().ToString("N"))
.\server\New-TransitSession.ps1 -OutputDir $session -TeamServe -Slot 02 -EditorPort 8790 -BrokerIP $pc -ReceiverCsr $csr
Get-FileHash "$session/tls.zip" -Algorithm SHA256
$session
```

기본은 주문마다 지도상의 색상 패치를 지정한다. 선반 가지 끝 진입이나 중간 정차가 필요하면 세션 생성 명령에 `-Stops $destination` 또는 `-Stops $via,$destination`을 추가한다. 두 변수에는 지도 노드 ID를 넣는다. 중간 정차 뒤에는 정차 증거가 확인되면 다음 구간이 자동으로 허가된다. 선반 진입은 빈 차 위치 이동만 수행하며 물건을 집지 않는다.

가지 끝에서 출발하려면 첫 허가 구간에 T자를 지난 뒤 탈 본선까지 포함해야 한다. 바로 앞 T자만 목적지나 첫 정차점으로 지정하면 출구를 결정할 수 없어 서버가 전송 전에 거절한다. 이때는 새 수신기 연결 없이 다른 목적지를 지정할 수 있다. 단, 세션 생성 시 `-Stops`로 고정한 경로를 바꾸려면 새 세션이 필요하다.

## 실행과 확인

1. 선택한 Jetson에 `tls.zip`만 전달해 SHA-256을 비교하고 새 폴더에 푼다. 세션 폴더 전체나 PC의 키 파일을 전달하지 않는다. 아래는 2번 실행 명령이다. 1번은 기존 **AGV.cmd 9번** 또는 `.\START-INTEGRATED.cmd "$session"`을 사용한다. 실행기와 세션 파일, MQTT 접근 권한에 적힌 기체가 다르면 중단한다. 차량이 바뀌면 새 세션을 만든다.

   ```powershell
   .\AGV.cmd integrated --transit-folder "$session" --slot 02
   ```

2. PC 창을 유지한다. Jetson에서 압축을 푼 폴더를 작업 위치로 두고 `python3 relay.py <차량 개인 키 경로>`를 실행한다. 중계기는 차량 내부의 `127.0.0.1:28959`만 연다. 이 세션에서 차량 카메라는 주행 수신기가 전담한다.
3. [2번 전용 주행 절차](../../agv/DRIVE_02.md)에 따라 실제로 정차한 가지 끝 ID를 확인한다. 예를 들어 2번 차량이 `D08`에서 `N08`을 향할 때만 `python3 -B -m agv.tools.drive_02 check --start D08`로 설정을 확인한다. 이 검사는 장비를 열지 않는다. 실측 보정, 차량 ID, 정지 영상과 카메라 자세를 검증하고 회전·정지 공간과 전원 차단 수단을 확보한다. 현장 주행 승인을 받은 뒤에만 같은 위치에서 `python3 -B -m agv.tools.drive_02 serve --start D08 --max-time 120 --enable-motors`로 수신기를 실행한다. 다른 가지 끝이면 두 명령에 해당 ID를 지정한다. 1번은 [기존 차량 수신기](../../agv/README.md#서버-주문으로-움직이기-serve)에서 `--robot physical-1 --no-arm`을 사용한다. 관제 프로세스는 수신기를 자동 실행하지 않는다.
4. PC에서 두 번째 PowerShell 창을 열고 저장소 루트에서 상태를 읽는다.

   ```powershell
   $session = Read-Host "시작할 때 출력된 세션 폴더 경로"
   .\server\Send-Transit.ps1 -Folder $session -Command 상태
   ```

   관제 웹에서 Pi 연결과 차량 위치를 확인한다. 2번 세션은 `robot.id=AGV_02`, 관제 웹 위치 표시는 `physical-2`여야 한다. 첫 출발 전에 `broker`와 `editor`가 참이고 `phase=READY`, `last.status=IDLE`, `last.hold_ready=true`여야 한다. `editor`는 내부 감시 스트림의 수신 상태다. Unreal 화면 표시는 별도로 확인한다. 실제 차체 위치와 방향이 일치할 때만 주문한다.
5. 목적지 선택 모드에서 출발 지시를 받으면 다음 명령을 한 번 실행한다.

   ```powershell
   $target = Read-Host "목적지 패치 ID"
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
