# 순찰 경로 메시지 (로봇 → 서버)

로봇은 순찰 중에 경로 두 가지를 WebSocket으로 보내요. 다른 로봇 메시지와 같은 연결을 쓰고, 겉모양도 같아요.
지금 서버(dev)는 이 두 type을 몰라서 `422 robot_message_invalid`로 답해요.

| type | 뜻 | 언제 |
|---|---|---|
| `patrol_route` | 지나갈 경로 | 순찰을 시작할 때 1번 |
| `patrol_trail` | 지나간 경로 | 0.2 m 움직일 때마다, 그때까지의 점을 **전부** |

## 모양

```json
{
  "type": "patrol_trail",
  "message_id": "b71e0c94-5d2a-4f3e-8c1b-2a9d7e6f5c30",
  "occurred_at": "2026-12-06T07:12:01.004512+00:00",
  "data": {
    "patrol_id": 12,
    "points": [{"x": 0.0021, "y": -0.0013}, {"x": 0.2034, "y": 0.0102}, {"x": 0.4051, "y": 0.0188}]
  }
}
```

`patrol_route`는 `type`만 다르고 모양이 같아요.

- `patrol_id`: `patrol_start`로 받은 순찰 번호예요. status의 `patrol_id`와 같아요.
- `points`: 지도 좌표 `{x, y}`의 목록이고, 단위는 m예요. `status.position`과 같은 좌표예요.
  - `patrol_route`: 지금 자리 → 순찰 점들(seq 순서, 복도를 따라 꺾이는 곳마다) → 집
  - `patrol_trail`: 이번 순찰에서 지나간 점 전부예요. 0.2 m 간격이라 100 m를 가면 점 500개, 메시지 하나에 26 KB쯤이에요.

## 알아 둘 것

- `patrol_trail`은 매번 처음부터 전부 보내요. 마지막으로 받은 것 하나만 쓰면 돼요. 중간 메시지는 빠질 수 있어요.
- `patrol_end`를 보낸 뒤나 다시 연결된 뒤에, 이미 끝난 순찰의 마지막 경로가 올 수 있어요.
- 로봇은 답(ACK)을 기다리지 않아요. 에러로 답한다면 code를 `robot_message_invalid`로 해 주세요. 다른 code를 받으면 로봇이 ACK를 기다리던 이벤트를 버려요.
