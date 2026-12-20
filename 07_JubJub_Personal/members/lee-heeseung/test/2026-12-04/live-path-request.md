# 순찰 중 지나간 길 실시간 보기 (서버·앱 요청)

앱에서 순찰 **중에도** viewer.html처럼 지나간 길(실선)과 갈 경로(점선)를 보고 싶어요.
서버는 이미 순찰 위치를 메모리에 모으고 있어요(7010ad2b0). 그걸 조회 API로 꺼내 주기만 하면 돼요.

| 누가 | 할 일 |
|---|---|
| 로봇 | 없어요. 2초마다 보내는 `status`(state, patrol_id, position)를 서버가 이미 모아요. |
| 서버 | 조회 API가 진행 중 순찰의 점도 돌려주게 하고, 점 간격 설정을 0.2로 |
| 앱 | 순찰 중 그 API를 불러 실선으로, 순찰 경로는 점선으로 그리기 |

로봇이 경로를 따로 보내지 않는 이유: `status`는 정해진 칸 말고는 서버가 거절하고(`extra="forbid"`), 같은 위치를 서버가 이미 모으고 있어서예요.

## 1. 서버

### ① `server/app/services/patrol_path.py`: 진행 중 점 꺼내기 (파일 끝에 추가)

```python
def running_points(task_id):
    """진행 중 순찰이 지금까지 모은 점 (복사본)."""
    return [dict(point) for point in _buffers.get(task_id, [])]
```

### ② `server/app/services/patrol_history.py` `get_path`: 진행 중이면 메모리 점을 돌려주기

```diff
 from app.services.patrol import _park
+from app.services import patrol_path
 ...
-    path = db.get(PatrolPath, task.id) if task.ended_at else None
+    if task.ended_at:
+        path = db.get(PatrolPath, task.id)
+        points = path.points if path else []
+    else:
+        points = patrol_path.running_points(task.id)   # 진행 중: 메모리에 모으는 중인 점
 ...
-            for p in (path.points if path else [])
+            for p in points
```

### ③ 점 간격: `server/.env`와 `server/.env.example`

```
PATROL_PATH_MIN_STEP_M=0.2
```

- 지금 값 0.5면, 로봇(최고 0.2 m/s, status 2초마다)은 2초에 0.4 m라 한 번 걸러 들어가서 약 0.8 m 간격이에요. 모서리가 깎여 보여요.
- 0.2면 움직이는 동안 status마다 들어가서 약 0.2~0.4 m 간격이에요. 30분 순찰도 많아야 900점이라 상한 5000 안이에요.

### ④ 같이 고칠 것

- `server/PATROL_PATHS.md`: "경로가 없거나 진행 중인 순찰: 200과 `points: []`" 줄과 `PATROL_PATH_MIN_STEP_M=0.5` 줄
- 테스트 추가: 순찰 중 서로 떨어진 위치로 `status` 두 번 → 끝나기 전에 `GET /patrols/{id}/path`에 점 2개
- 위 코드는 문법만 확인했어요. 서버 테스트는 서버 쪽에서 돌려 주세요.

## 2. 앱 (교실 지도 화면)

1. 진행 중 순찰 번호는 `getRobotState`(`GET /robots/{id}/state`)의 `currentTaskId`예요.
2. 값이 있으면 2초마다(로봇 status 간격) `GET /patrols/{currentTaskId}/path`를 불러 `points`를 실선으로 그려요. 점마다 x/y와 latitude/longitude가 둘 다 있어요.
3. 갈 경로는 집에서 출발해 순찰 점을 seq 순서대로 지나 다시 집으로 오는 점선이에요. 로봇이 점 사이를 직선으로 가서 실제로 가는 길과 거의 같아요.
4. 지금 `app/src/screens/map/ClassroomCanvas.tsx`는 선을 안 그려요(`app/tests/classroomCanvas.test.cjs`가 polyline이 없는지 확인해요). 선을 넣으면 이 테스트도 고쳐야 해요.
5. 순찰이 끝나면 같은 API가 DB에 저장된 경로를 돌려줘요. "지난 순찰" 화면에도 그대로 써요.

## 3. 한계

- 로봇 status 2초 + 앱 조회 주기만큼 늦게 보여요.
- 서버를 다시 켜면 진행 중이던 경로는 사라지고, uvicorn 한 프로세스에서만 돼요. 지금 있는 한계 그대로예요.
