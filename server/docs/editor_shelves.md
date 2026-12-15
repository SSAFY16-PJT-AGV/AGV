# 에디터 가상 선반 시연

V3 가상 차량 두 대와 선반 24칸으로 웹 승인, 집기·적재, 우회 및 복구를 확인한다. 실물의 상품 감지, 물류 명령, 주행 성능을 검증하는 시험에는 사용할 수 없다.

## 시작하기

이 PC에서는 저장소 옆의 별도 Unreal 프로젝트 `../AGV-editor`에 AGVView와 에디터 Python 스크립트가 있다. 이 저장소만 복제하면 에디터 프로젝트는 포함되지 않는다. Windows에서 설치된 UE 5.7, 서버용 `.venv`, 격리된 aMQTT 의존성 `.venv/broker-deps`, 비어 있는 로컬 8000번 포트가 필요하다. 에디터에서 맵을 편집했다면 먼저 작업을 보존한다.

1. `../AGV-editor/Open-Orders.cmd`를 실행한다. 이 PC의 REPLAY 창을 재사용하거나 새로 연다. Play, 빌드, 패키징 과정은 없다.
2. [웹 화면](http://127.0.0.1:8000/order-demo/)에서 상품을 고르고 **가상 선반 확인**을 누른다. 부족한 상품이면 4초 안에 **선택 상품 보충 승인**을 누른다. 확인 결과가 만료된 경우 선반 확인만 다시 한다. 접수가 불명확한 경우 재주문하지 말고 이전 요청 ID와 기록을 확인한다. **가상 상품 주문**은 직접 주문 경로다.
3. 웹의 재고, 작업 기록과 에디터의 화물, 선반 번호를 대조한다. 작업 기록은 Enter로 펼칠 수 있다. 각 상품은 1개다. 직접 주문과 부족 승인 기록을 구별한다. 슬롯 번호는 1부터 시작한다.
4. 기본 60분 뒤 해당 웹 서버와 브로커가 닫히고 REPLAY로 돌아간다. 다음 실행은 새 시연이다. 활성 시연을 조기에 닫으려면 해당 실행 로그의 세션을 확인하고 해당 세션 폴더에 빈 `end` 파일을 만든다.

## 자동 검증

열린 AGVView가 REPLAY 상태일 때 저장소 루트에서 한 번에 한 명령씩 실행한다. 8000번 포트가 사용 중이면 별도의 프로세스를 종료하지 않고 중단한다.

```powershell
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --phase pickup --record
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --phase delivery --record
```

두 시험 모두 합성 부족 조회와 보충 승인 HTTP API를 호출한다. 픽업 시험은 주스와 우유를 배정하고 교차로에서 가상 1호의 진행 시간을 조절해 우회 조건을 만든다. 배송 시험은 가상 2호가 J03에 대기하는 전용 초기 배치를 사용한다. 1호가 주스를 운반한 뒤 2호가 달걀을 운반한다. 매트 형상, 구간 예약과 해제 규칙은 같다. 지정 구간 우회 기록을 DB에서 검증해야 통과한다.

서버만 재시작하고 같은 월드, 최초 주문 키, 24칸, 두 차량 자세와 화물, 네 동작의 ID를 대조한다. 휴지 보충을 추가한 뒤 여섯 동작이 웹 작업 기록과 일치해야 한다. 시연 중 실행되는 각 로컬 브로커와 DB는 세션별로 분리한다. 제어용 접속 키는 초기 연결에만 사용하고 로그에 기록하지 않는다.

장애 시험은 각각 별도 실행한다. 가상 웹 서버의 시험 프로세스 안에서 수신 자료 사본을 바꾸거나 응답을 누락하며, 브로커 종료는 그 실행에서 시작한 시험 브로커에만 적용한다.

```powershell
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --fault world
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --fault slot
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --fault reply
& ./.venv/Scripts/python.exe -B -m server.tools.editor_shelf_demo --fault broker
```

`BLOCKED`가 나오면 최대 45초 동안 화면을 확인할 수 있다. 다른 월드와 한 칸 차이는 복구 보류, 응답 유실은 저장된 집기 결과 불명, 브로커 단절은 시험 프로세스 종료와 연결 해제를 확인한다. 모두 신규 접수와 대기열이 닫혀야 하며, 동작이 더 발행되면 실패한다.

## 기록 위치

- `../AGV-editor/Saved/Sessions/<실행 ID>/`에 에디터 동작 기록, 상태 DB와 주요 시점 PNG를 남긴다. 정상 시험의 판정은 `result.json`, 장애 시험은 `fault.json`을 확인한다.
- `--record`를 주면 에디터 장면의 중간 렌더링 프레임도 남긴다. 디스크 공간을 아끼려면 생략한다. 녹화물과 DB는 Git에 넣지 않는다.
- `GET /order-demo/api/activity`는 로컬의 영속 가상 선반 시연에서 최근 주문 50건과 주문별 최근 이벤트 80개를 읽는다. 화면 표시와 조회를 위한 값이다. 미확인 결과로 재고 변동이나 완료를 확정하지 않는다.
