# 로봇 통신·제어 API

DB `20261123_0015`(상태 `paused`는 `20261209_0020`)와 [로봇-서버 통신 문서](https://kdt-3team-finalterm.atlassian.net/wiki/x/AYC9)를 기준으로 구현했어요. 상태 `paused`를 쓰려면 DB에 `alembic upgrade head`(`20261209_0020`)가 필요해요.

## 기존 API 변경

- 로봇 상태는 `idle`, `working`, `returning`, `paused`, `emptying`, `offline`, `error`를 응답해요. `paused`는 순찰 중지로 그 자리에 멈춘 상태예요 (DB `20261209_0020`).
- 기존 로봇 조회에 `slamYaw`, `updatedAt`, `tokenIssuedAt`을 추가했어요. 배터리는 `batteryVoltage`만 제공하며 비율을 임의로 만들지 않아요.
- `POST /admin/robots`는 기존 로봇 응답에 `authToken`을 추가해요. 이 등록 응답에서만 원문을 볼 수 있어요.
- `POST /admin/robots/{robot_id}/token`은 `{robotId, authToken, tokenIssuedAt}`을 반환해요. 총관리자만 호출할 수 있고 기존 토큰과 연결은 만료돼요.
- 토큰 발급 응답은 `Cache-Control: no-store`예요. DB에는 SHA-256 해시만 저장하고 일반 로봇 조회에서는 원문·해시를 내보내지 않아요.

## 관리자용 API

사용자 JWT Bearer 인증이 필요해요. 하위관리자는 승인된 담당 공원의 로봇만, 총관리자는 전체 로봇을 조회·제어할 수 있어요.

| 메서드 | 경로 | 내용 |
|---|---|---|
| GET | `/robots/{robot_id}/state` | 기존 로봇 정보, currentTaskId, processedPoints |
| GET | `/robots/{robot_id}/tasks` | 작업 종류·경로·시작 이유·시각·결과 |
| GET | `/robots/{robot_id}/detections` | 탐지 UUID·분류·신뢰도·좌표·수거 결과 |
| GET | `/robots/{robot_id}/errors` | 오류 코드·행동·좌표·설명·시각 |
| GET | `/robots/{robot_id}/tasks/{task_id}/points` | 순찰 지점별 도착·건너뜀 기록 |
| GET | `/robots/{robot_id}/live-path` | 진행 중인 순찰의 지나갈 경로(route)·지나간 경로(trail) |
| GET | `/robots/{robot_id}/camera-url` | 연결된 로봇의 MJPEG 영상 주소 `{url}` |
| POST | `/robots/{robot_id}/patrol/start` | 활성 경로로 순찰 시작 요청 |
| POST | `/robots/{robot_id}/patrol/stop` | 진행 중 순찰 중지 (그 자리에 멈춤, paused) |
| POST | `/robots/{robot_id}/patrol/resume` | 멈춘 순찰 재개 |
| POST | `/robots/{robot_id}/patrol/return` | 멈춘 순찰을 끝내고 분리수거장 복귀 |
| POST | `/robots/{robot_id}/pose/reset` | 분리수거장으로 옮긴 로봇의 위치 초기화 |
| PUT | `/park/anchors` | 내 공원의 좌표 기준점 설정 |
| PUT | `/admin/parks/{park_id}/anchors` | 총관리자의 좌표 기준점 설정 |

목록은 `limit` 1~100(기본 20), `offset` 0 이상을 사용해요. ID는 응답에서 문자열이에요. 사진은 기존 `GET /detections/{id}/photo`로 임시 URL을 받아요. 담당 관리자와 총관리자만 조회할 수 있어요.

기준점 요청은 `{ "anchorPoints": [{"name":"기준점", "lat":37.5, "lng":127.0, "slam_x":0.0, "slam_y":0.0}, ...] }`예요. 서로 다른 두 위치가 필요하고 최대 20개까지 저장해요. 현재 변환은 앞의 두 점을 사용하며, 순찰 중에는 변경할 수 없어요.

시작 응답은 작업 기록과 로봇 응답의 `accepted`, `reason`을 포함해요. 연결이 없거나 대기 상태가 아니면 `result: missed`인 작업과 관리자 알림을 남겨요. 중지·재개·복귀·위치 초기화 응답은 `{taskId, accepted, reason}`이에요.

- 중지는 working·returning일 때만 보내요 (아니면 409 `robot_not_working`). `accepted: true`면 상태를 `paused`로 바꾸고 순찰 기록은 진행 중으로 둬요.
- 재개·복귀는 paused일 때만 보내요 (아니면 409 `robot_not_paused`). 수락하면 재개는 `working`, 복귀는 `returning`이 되고, 복귀의 실제 종료는 로봇의 `patrol_end`(stopped)를 기다려요.
- 위치 초기화는 working·returning이면 409 `robot_moving`이에요. 활성 경로의 분리수거장 좌표를 `pose_reset {position:{x,y,yaw:0}}`으로 보내요. 경로·분리수거장이 없으면 순찰 시작과 같은 `robot_route_required`·`robot_station_invalid`예요. 수락하면 진행 중인 순찰을 닫고(paused였으면 stopped, 그 외 aborted) 지나간 경로를 저장한 뒤 `idle`로 바꿔요. `taskId`는 닫은 순찰이에요 (없으면 null).
- 로봇이 거절하면 `accepted: false`와 로봇의 `reason`을 그대로 돌려주고 아무것도 바꾸지 않아요.

`live-path` 응답은 `{taskId, route, trail}`이에요. 점은 지난 순찰 경로와 같은 `{x, y, latitude, longitude}`이고, 좌표 기준점이 없으면 위경도는 null이에요. 진행 중인 순찰이 없거나 아직 받은 경로가 없으면 빈 목록이에요. 순찰 중에만 몇 초마다 불러 쓰도록 `state`와 분리했어요 (지나간 경로는 점이 수천 개일 수 있어요).

명령의 ack를 시간 안에 못 받으면 504 `robot_command_timeout`을 반환해요. 실제 로봇은 이미 출발했을 수 있으므로 시작 작업을 자동으로 missed로 바꾸거나 다시 명령하지 않아요. 진행 중 기록은 이후 hello/status/종료 기록으로 대조해요. 진행 중 기록이 있는 로봇은 offline이어도 재배정·회수하지 못해요.

## 로봇 WebSocket

`/ws/robots`에 다음 헤더로 접속해요.

```http
X-Robot-Id: 22
Authorization: Bearer <발급받은 로봇 토큰>
```

사용자 로그인 JWT가 아닌 로봇 토큰이에요. 인증 실패는 종료 코드 4401, 기존 연결 교체는 4001, 토큰 재발급은 4003이에요. 교체된 연결은 재접속하지 않아야 해요.

- 첫 메시지는 `hello`예요. message_id와 request_id는 UUID, occurred_at은 시간대가 있는 ISO 8601이에요.
- `hello`, `status`로 상태·SLAM 좌표·방향·전압을 갱신해요. 지도에서 위치를 못 잡았으면 `position`을 null로 보내요. 이때 좌표는 비우고 상태·전압은 갱신해요. offline은 로봇이 보낼 수 없어요. working·returning·paused는 patrol_id가 꼭 있어야 해요.
- `point_arrived`, `patrol_end`, `detection`, `pick_result`, `error`를 저장하고 ack(ok)를 보내요. status에는 ack를 보내지 않아요.
- `patrol_route`(지나갈 경로, 순찰 시작 때 1번)와 `patrol_trail`(지나간 경로, 0.2 m마다 전부)은 `{patrol_id, points:[{x,y}]}`예요. DB에 저장하지 않고 로봇마다 진행 중인 순찰의 최신 것 하나만 메모리에 둬요. ack를 보내지 않고, 끝난 순찰이나 다른 로봇의 순찰 번호로 온 경로는 조용히 버려요. 형식 오류·점 개수 초과(`ROBOT_LIVE_PATH_MAX_POINTS`)에는 항상 `robot_message_invalid`로 답해요. 서버를 재시작하면 지나갈 경로는 다음 순찰까지 비어 있어요.
- 결과 기록과 message_id 수신 기록은 같이 커밋해 재전송을 중복 저장하지 않아요. hello는 재접속 시 같은 UUID로 재전송돼도 최신 상태를 다시 반영해요.
- 과거 오류를 재전송하면 기록과 알림은 남기되 더 최신인 상태를 덮어쓰지 않아요.
- `pick_result`가 처음 `failed`로 저장되면 `unpickable` 알림(제목 "쓰레기를 줍지 못했어요", 본문 "재질 · 사유", 탐지 위치)을 남겨요. 같은 결과를 다시 보내도 알림은 한 번만 만들어요.
- `status`·`hello`의 `battery_voltage`가 `ROBOT_LOW_BATTERY_VOLTAGE`(기본 10.0V, 로봇 코드 MIN_VOLT와 같음) 아래로 처음 내려가면 `low_battery` 알림(제목 "로봇 배터리가 부족해요", 본문 "배터리 9.8V · 충전해 주세요", 로봇 위치)을 남겨요. 같은 로봇에 30분 안에는 다시 보내지 않아요.
- `point_arrived`가 처음 `skipped`로 저장되면 `point_skipped` 알림(제목 "순찰 지점을 건너뛰었어요", 본문 "지점 이름 · 사유", 지점 위치)을 남겨요.
- 오류·줍기 실패·지점 건너뜀 알림 본문은 한글로 바꿔요 (`device_failure` → 장치 고장, `grasp_failed` → 집지 못함 등). 모르는 영어 사유는 "사유 미상", 모르는 영어 설명은 빼요.
- 로봇이 보낸 순찰 ID와 지점 순서를 실제 소유 로봇·경로에 대조해요. 클라이언트가 임의의 robot_id를 메시지에 넣으면 검증 오류예요.
- JPEG를 검증한 뒤 `detections/{client_detection_id}.jpg`로 R2에 올려요. 저장에 실패하면 성공 ack를 보내지 않아요.
- 유효한 메시지가 10초간 없으면 연결을 닫고 offline으로 저장해요. 잘못된 메시지만 보내서 연결을 유지할 수는 없어요.
- 좌표 기준점이 없어도 hello/status의 SLAM 좌표는 저장해요. 위경도가 필수인 탐지·오류와 순찰 명령에는 기준점 설정이 필요해요.
- 잘못된 메시지에는 `{status,message,code}` 오류를 보내며 원문 사진·토큰은 오류에 포함하지 않아요.

### 앱 실시간 카메라

하단 `실시간` 탭에는 `지도 · 카메라 · 지난 순찰`이 있어요. 카메라에서 선택한 로봇의
`GET /robots/{robot_id}/camera-url`을 사용자 JWT로 호출하고, 반환된 URL의 MJPEG 영상을 표시해요.
다른 탭으로 이동하거나 앱이 백그라운드로 가면 영상 연결을 해제해요. 연결 실패 시 다시 연결할 수 있어요.

서버는 로봇 WebSocket 연결의 원격 IP로
`http://<robot-ip>:8080/stream?topic=/depth_cam/rgb/image_raw&width=480&height=360&quality=55`
주소를 만들어요. 로봇이 연결되지 않았으면 `503 robot_disconnected`를 반환해요.
로봇에서 해당 토픽의 영상 서버가 실행 중이어야 하며, 휴대폰에서 로봇 IP의 8080 포트에
직접 접근할 수 있어야 해요. 영상 자체를 API 서버가 중계하지는 않아요.

## 실행 설정

### 앱 실시간 경로 연결

예정 경로의 실제 입력은 로봇의 ROS `/plan` (`nav_msgs/msg/Path`)이에요.
희승이 브랜치의 `func_jubjub` 클라이언트가 토픽 변경을 `patrol_plan`으로 보내요.
서버는 이 메시지도 `{patrol_id, points:[{x,y}]}`로 받고, 최신 값만 메모리에 두며
ACK 없이 앱에 전달해요. HTTP 조회와 앱 WebSocket 응답에는 `plan` 배열로 들어가요.
앱은 이 `plan`만 실시간 예정 경로로 표시해요. `route`(기존 `patrol_route`)와
`trail`(`patrol_trail`)은 별도로 유지해서 서로 덮어쓰지 않아요.
빈 `patrol_plan`을 받으면 앱의 예정 경로를 지워요. 끝난 순찰·다른 로봇의 순찰은
버리고, 늦은 메시지·좌표 변환·점 개수 제한·인증 규칙은 기존 경로와 같아요.

앱은 `WS /ws/robots/{robot_id}/live-path`에 연결한 뒤 첫 메시지로
`{"token":"사용자 로그인 JWT"}`를 10초 안에 보내요. URL에는 토큰을 넣지 않아요.
담당 공원의 승인된 관리자와 총관리자만 구독할 수 있어요.

서버는 연결 직후 API 4-17과 같은 `{taskId, route, trail}` JSON을 보내고,
로봇 경로를 받으면 즉시 최신 값을 다시 보내요. 새 경로가 계산되어 같은
`patrol_id`로 더 최신 `occurred_at`의 `patrol_route`가 오면 기존 경로를 교체해요.
로봇이 재계산한 경로를 서버로 보내야 앱도 바뀐 경로를 표시할 수 있어요.
순찰 종료 시 빈 경로를 보내고, 앱이 재접속하면 최신 경로를 다시 받아요.
인증·권한은 전송마다 다시 확인하고, 유휴 연결은 30초마다 확인해요.
인증 실패는 4401, 권한 없음은 4403, 인증 후 예상하지 않은 메시지는 4400으로 닫아요.
앱은 인증·권한 실패를 제외한 연결 종료 시 1초부터 최대 30초 간격으로 다시 연결해요.
기존 HTTP 조회와 로봇용 `/ws/robots` 메시지 형식은 유지해요.

```dotenv
ROBOT_COMMAND_TIMEOUT_SECONDS=5
ROBOT_HEARTBEAT_TIMEOUT_SECONDS=10
ROBOT_SCHEDULE_ENABLED=false
ROBOT_LIVE_PATH_MAX_POINTS=20000
```

자동 순찰은 마지막 설정을 true로 바꾸고 서버를 재시작하면 켜져요. 한국 시간의 반복 요일과 시각을 5초마다 확인하고, 같은 로봇·분의 schedule 작업이 있으면 중복 실행하지 않아요. 실제 로봇에 명령을 보내므로 개발 기본값은 false예요.

연결은 프로세스 메모리에 있어 **Uvicorn worker 한 개**로 실행해야 해요. 여러 worker나 여러 서버 인스턴스에서 운영하려면 외부 연결 라우팅과 분산 실행 조정이 먼저 필요해요. 프록시에도 WebSocket upgrade 전달이 필요해요.

오류·순찰 누락·줍기 실패·배터리 부족·지점 건너뜀의 알림과 푸시 대기열은 생성하지만, 실제 푸시 전송은 기존 Expo 설정과 `python -m app.scripts.send_notification_pushes --watch` 워커를 사용해요.

## 검증 범위

테스트용 SQLite와 모의 WebSocket 로봇·R2를 사용해요. 공용 DB의 로봇 토큰을 발급하거나 실물 로봇을 움직이는 테스트는 하지 않아요. 실물 시연 전 좌표 기준점, R2, 로봇 인증 헤더와 메시지 형식을 맞춰야 해요.
