# 순찰 경로 저장 · 조회 (백엔드 전달)

앱 지도 탭에서 **끝난 순찰이 실제로 지나간 길**을 다시 보여 주려고 해요. 이 문서는 서버 쪽 작업 범위예요. 앱 화면은 따로 진행해요.

- 화면 예시: Figma 5페이지 "4. 지도" → [A-02 지도 - 지난 순찰 (예시)](https://www.figma.com/design/8jxiaGJ8smbceYuXug5roD/Untitled?node-id=540-3676)
  - 히트맵 칩을 "지난 순찰"로 바꿔요.
  - 날짜 → 그날 순찰 목록 → 고른 순찰 경로를 실선으로 그려요. 계획 경로는 점선으로 같이 보여요.

## 1. 정해진 방식

| 항목 | 결정 |
|---|---|
| 위치를 모으는 곳 | **서버** (로봇 웹소켓 `status` 수신부). 앱에서 모으지 않아요. 앱이 꺼져 있어도 순찰은 돌기 때문이에요. |
| 모으는 방법 | 순찰 중에는 **서버 메모리**에 리스트로 쌓아요. |
| 저장 시점 | **순찰이 끝날 때 한 번** DB에 저장해요. 화면에 보여 주는 건 끝난 기록뿐이라 실시간 저장은 필요 없어요. |
| 저장 형태 | 순찰 하나당 **한 행**, 점 목록은 **JSON 리스트 한 칸**이에요. 경로는 항상 통째로만 읽어요. |
| 점 간격 | 로봇은 **2초마다** `status`를 보내요 (`jubjub_client/.../main.py` `status_loop`, 시뮬레이터는 3초). 직전에 넣은 점에서 **0.5 m 이상** 움직였을 때만 넣어요. 서 있는 동안(줍기·지점 대기·길 막힘) 같은 자리 점이 쌓이지 않게 하려는 거예요. |
| 크기 | 기본 속도 0.3 m/s면 2초에 약 0.6 m라서, 움직이는 동안은 거의 다 들어가요. 30분 순찰은 많아야 900점, 약 50 KB예요. |

## 2. 점 형식

```json
{"t": "2026-12-04T07:00:02Z", "x": 1.20, "y": 0.35, "lat": 37.5435, "lng": 127.0334}
```

- `t`: 서버가 `status`를 받은 시각 (UTC).
- `x`, `y`: SLAM 좌표. 교실 지도처럼 위경도 없이 그리는 화면에서 써요.
- `lat`, `lng`: `_coordinates()`로 바꾼 값. 앵커가 없으면(`robot_anchors_required`) `null`이에요.
- x·y와 위경도를 **둘 다** 저장해요. 나중에 앵커가 바뀌어도 그 당시 위치가 그대로 남아요.

## 3. 테이블 (제안)

`robot_tasks`에 칼럼을 붙여도 되지만, 목록 조회 때 큰 JSON이 같이 읽히지 않도록 **별도 테이블**을 추천해요.

```
patrol_paths
  task_id      bigint  PK, FK → robot_tasks.id (ON DELETE CASCADE)
  points       DOCUMENT (JSON 리스트, 기본 '[]')
  point_count  int
  distance_m   double  (점 사이 거리 합, 목록에 "1.2 km"처럼 보여 줄 때)
  created_at   timestamptz default now()
```

- 모델은 `app/models/`에, 마이그레이션은 현재 head `20261203_0018` 다음 번호로 만들어요.
- 다른 테이블처럼 `ALTER TABLE ... ENABLE ROW LEVEL SECURITY`를 넣어요.
- JSON 타입은 `app.models.patrol.DOCUMENT`를 써요. `daily_reports`와 같은 방식이에요.

## 4. 모으기: `services/robot_protocol.py` `_status`

`_status`에서 위치를 갱신한 바로 뒤에 넣어요. 지금은 `robot_states`에 최신 위치 하나만 덮어써요.

```python
# 의사 코드
if payload.patrol_id is not None:           # working / returning 일 때만
    patrol_path.add_point(payload.patrol_id, received, x, y, lat, lng)
```

- `add_point`는 새 파일 `services/patrol_path.py`에 둬요. 모듈 수준 `dict[task_id, list]`에 쌓아요.
- 직전 점과 거리가 0.5 m 미만이면 버려요. 단, 리스트의 첫 점은 항상 넣어요.
- 메모리 보호용으로 순찰당 점 개수 상한(예: 5000)을 둬요.
- 거리 기준과 상한은 `Settings`와 `.env.example`에 같이 추가해요. 예: `PATROL_PATH_MIN_STEP_M=0.5`, `PATROL_PATH_MAX_POINTS=5000`.

## 5. 저장: 순찰이 끝나는 곳 전부

순찰이 끝나는 곳이 여러 군데예요. **하나라도 빠지면 그 순찰 경로는 사라져요.**

| 위치 | 상황 | 결과 |
|---|---|---|
| `robot_protocol.py` `_event` `patrol_end` (약 151줄) | 정상 종료, 관리자가 멈춤(`patrol_stop` 후 로봇이 `patrol_end stopped`를 보냄) | completed / stopped / aborted |
| `robot_protocol.py` `_status` `hello` (약 106줄) | 로봇이 다시 켜져서 진행 중 순찰을 정리 | aborted |
| `robot_protocol.py` `_event` `robot_error` (약 226줄) | 오류로 순찰 중단 | aborted |
| `robot_commands.py` `_missed` | 시작도 못 한 순찰 | missed: 경로가 없으니 저장하지 않아요 |

- 세 군데 모두 `task.result, task.ended_at = ...` 바로 뒤에서 `patrol_path.flush(db, task)`를 불러요.
  - `flush`는 메모리 리스트로 `PatrolPath`를 `db.add`해요.
  - 종료 처리와 **같은 트랜잭션**으로 커밋돼요.
- 메모리에서 지우는 건 **커밋이 성공한 뒤**에 해요. 커밋이 실패하면 다음 재시도 때 다시 저장할 수 있어요.
- 같은 순찰이 두 번 끝나도 안전해야 해요. 이미 행이 있으면 덮어쓰거나 건너뛰어요.
- `mark_offline`은 순찰을 끝내지 않아요. 그래서 버퍼를 그대로 둬요. 나중에 `hello`가 aborted로 정리할 때 저장돼요.

### 알고 있어야 할 한계

- **서버가 재시작되면** 진행 중이던 순찰의 버퍼가 사라져요. 그 순찰은 `points: []`예요. 1차에서는 이렇게 둬요. 필요하면 나중에 몇 분마다 중간 저장을 추가해요.
- 메모리 버퍼라서 **uvicorn 프로세스 하나**를 전제로 해요. 지금 README 실행법이 그래요. 워커를 여러 개로 늘리면 다시 생각해야 해요.

## 6. 조회 API 두 개

인증은 다른 업무 API처럼 `routers/api.py` 공통 라우터에 등록해요. 관리자 본인 공원만 볼 수 있어요(`services/patrol._park`).

### `GET /patrols?date=2026-12-04`

그날(한국 시간 00:00~다음 날 00:00) 공원 순찰 목록이에요. 최신이 먼저 와요.

- 날짜 범위는 `app/agent/stats.py`의 `day_range_kst()`를 다시 써요.
- `task_type = 'patrol'`만 포함하고, `missed`도 목록에는 보여 줘요.

```json
[
  {
    "id": "128",
    "robotName": "Jubi",
    "startedAt": "2026-12-04T07:00:00Z",
    "endedAt": "2026-12-04T07:24:10Z",
    "result": "completed",
    "pickups": 6,
    "failed": 0,
    "errors": 0,
    "distanceM": 412.5,
    "hasPath": true
  }
]
```

- 진행 중인 순찰은 `endedAt: null`, `result: "running"`, `hasPath: false`예요. 경로는 끝난 뒤에 생겨요.
- 미래 날짜는 400 `patrol_date_in_future`이고, `/reports/{date}`와 같은 규칙이에요.

### `GET /patrols/{taskId}/path`

```json
{
  "taskId": "128",
  "points": [{"t": "...", "x": 1.2, "y": 0.35, "latitude": 37.5435, "longitude": 127.0334}],
  "detections": [{"id": "...", "material": "plastic", "pickupResult": "collected", "x": 2.1, "y": 0.8, "latitude": 37.54, "longitude": 127.03, "time": "..."}],
  "errors": [{"code": "path_blocked", "action": "...", "x": 3.0, "y": 1.1, "latitude": 37.54, "longitude": 127.03, "time": "..."}]
}
```

- `detections`는 `Detection`(`task_id`로 찾기), `errors`는 `RobotError`(`task_id`로 찾기)에서 가져와요. 둘 다 이미 `slam_x/slam_y`와 `lat/lng`가 저장돼 있어요.
- `pickupResult`는 `collected` / `failed` / `null`(아직 결과 없음)이에요.

- 지도에 탐지·오류 마커를 같이 그리려고 한 번에 내려줘요.
- 위경도 키는 기존 앱 타입(`LatLng`: `latitude`, `longitude`)에 맞춰요.
- 다른 공원 순찰이거나 없는 순찰이면 404 `patrol_not_found`예요.
- 경로가 없으면 404가 아니라 `points: []`를 줘요. 기능 추가 전 순찰이나 재시작으로 잃은 순찰이 여기에 해당해요.

## 7. 테스트 (`tests/`, SQLite 픽스처)

- 순찰 중 `status` 여러 번 → `patrol_end` → `patrol_paths`에 한 행 저장, 점 개수 확인
- 0.5 m 미만 이동은 버려짐
- `patrol_id` 없는 `status`(idle)는 쌓이지 않음
- `robot_error`로 aborted, `hello`로 aborted 둘 다 저장됨
- 종료 커밋 실패 시 버퍼가 남아 있음
- `GET /patrols?date=`: KST 경계, 다른 공원 순찰 안 보임, 미래 날짜 400
- `GET /patrols/{id}/path`: 다른 공원 404, 경로 없으면 빈 리스트

## 8. 범위 밖

- 앱 화면 (지도 탭 "지난 순찰" 레이어): 앱 담당
- 오래된 경로 삭제(보관 기간): 필요해지면 따로
- API 명세(`server/API_SPEC.md`, Confluence API 명세서) 갱신: API가 확정되면 같이
