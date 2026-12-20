# JubJub 로봇 개발 이력 · 공부 지도 · 핵심 용어 사전

`2026-12-08 ~ 2026-12-12` 동안 진행된 로봇(`jubjub_client` → `jubjub_client_v2`)의 브랜치·태그 변화, 실기 시행착오, 6장 코드 리딩 지도, 그리고 자주 마주치는 핵심 개념을 한곳에 모은 복습용 문서입니다.

---

## 1. 브랜치·태그·실기 테스트 진화 다이어그램

```mermaid
flowchart TD
    B0["12/08~09 기반 통합\n6e0c8cb13 복도 순찰 + 수거 v1 통합"]

    subgraph D10["12/10 v1 현장 개선 기록 (local/robot-history-20261210)"]
        S1["stage 1: 01-before\nb2d746e79"]
        S2["stage 2: 02-improvements\nc883c29a4"]
        S3["stage 3: 03-selective-rollback\nbda8278fb"]
        S4["stage 4: 04-detector-4hz\nbd506425e (YOLO11s 4Hz)"]
        S1 --> S2 --> S3 --> S4
    end

    V1["12/11 v1 스냅샷 보존\n941e4d834"]

    subgraph D11A["12/11 v2 신규 구축 및 수거 튜닝 (local/jubjub-v2-20261211)"]
        R3["r3 (04856908a)\nv2 신설: odom 재확인, RGB grasp\nheld 판정, TEB 마진\n[실기 #155~#157]"]
        R4["r4 (c77ca5c9c)\n바닥 집기 기본 z: 1cm -> 3cm"]
        R5["r5 (8ff612408)\n정상 복귀 중 수거 복원"]
        R6["r6 (ada1851e6)\n깊이 보정 컷 5cm + 다중 타깃 캐싱\n[실기 #158: 캐시/대각선 재시도 성공]"]
        R3 --> R4 --> R5 --> R6
    end

    MG["12/11 16:25 hurwan0629 병합\nc5fb09dcc"]

    subgraph D11B["12/11~12 hurwan0629 주행·프로토콜·정밀도 개선"]
        R7["r7 (de00e6d81)\nTEB lookahead 1.05m\n팀 서버 5종 명령 정렬\n[실기 #159~#160: 복귀 TEB 거부 0건]"]
        R8["r8 (357355206) - Jetson 배포 중\nTEB 장애물 여유 20cm\n높이 적응형 grasp_z + 라이다 대기\n[실기 #162: 좁은 복도 1트 통과]"]
        R9["r9 (8697ff992)\nMIN_DRIVE_VOLTAGE 9.8V\nStage 3 conf>=0.40 + 높은 conf 재질 유지\n[테스트 54/54 OK]"]
        R7 --> R8 --> R9
    end

    R9B["exp/r9b-far-confirm-fallback (fc36638cd)\n실험안: 59도 정반사 0탐지 시\nStage 2 (47도) odom 좌표 폴백 집기\n[테스트 56/56 OK]"]

    B0 --> S1
    B0 --> V1
    S4 --> R3
    V1 --> MG
    R6 --> MG
    MG --> R7
    R9 -. 실험 분기 .-> R9B
```

---

## 2. 버전별 "왜 고쳤는가?" (실기 문제 → 코드 해결)

| 버전 / 태그 | 실기에서 발견된 문제 | 수정한 핵심 파일 및 내용 | 검증 결과 |
|---|---|---|---|
| **12/10 04**<br>`robot/20261210-04-detector-4hz` | Jetson 메모리/CPU 과부하 및 탐지 지연 | `trash_detector.py` YOLO11s TensorRT + 4 Hz 제한 (`compose-v1` 18,936장, mAP50 0.828) | 안정 추론 확보 |
| **r3**<br>`robot/v2-20261211-r3` | AMCL `map` 점프로 접근 후 타깃 유실, 투명 컵 IR depth 구멍, 들어올린 컵을 바닥 물체로 오인, 측면 수거함이 화면에 잡힘 | `jubjub_client_v2` 신설: `odom` 재확인, RGB 윤곽선 `grasp_surface.py`, `held` 근접 판정, 카메라 `+3 cm` 전진(`TRAVEL 47°`, `OBSERVE 59°`) | 순찰 #155~#157 실기 검증 |
| **r4**<br>`robot/v2-20261211-r4-z3cm` | 컵 벽면을 너무 낮게(`1 cm`) 눌러 튕겨나감 | `grasp_surface.py` 기본 바닥 집기 높이 `3 cm` 상향 | 눌림 완화 |
| **r5**<br>`robot/v2-20261211-r5-return-collect` | 정상 복귀 중 눈앞의 쓰레기를 그냥 통과 | `jubjub_manager.py` `completed` 복귀 시 `allow_collection=True` 복원 | 정상 복귀 수거 복구 |
| **r6**<br>`robot/v2-20261211-r6-calib5cm-cache` | 컵 깊이 보정이 3 cm 컷 초과로 탈락, 두 물체 동시 발견 시 두 번째 물체 망각 | `depth_calibration.py` 컷 `5 cm`, `jubjub_manager.py` `pending_tracks` 위치 캐싱(60s, 1.2m, 최대 5개) | 순찰 #158: 캐시 재방문 + 대각선 재시도 성공 |
| **r7**<br>`robot/v2-20261211-r7-teb-protocol` | 빈 복도 복귀 시 TEB 거부 반복(`lookahead 3.0 m` > `1.5 m` costmap), 팀 서버 `pause/resume/pose_reset` 불일치, `recovery_heartbeat`로 WS 4000 끊김 | `nav2_controller_teb_v2.yaml` `lookahead 1.05 m`, `server_adapter.py`/`jubjub_manager.py`/`robot_inputs.py` 5종 명령 + `/initialpose` + `patrol_trail`, `main.py` heartbeat 기본 off | 순찰 #159~#160: 복귀 TEB 거부 0건, 프로토콜 동작 확인 |
| **r8**<br>`robot/v2-20261211-r8-margin20-graspz` | 좁은 세로 복도(`21~23 cm`)에서 TEB `26 cm` 막힘, 물체 높이별 `z` 미적용, 라이다 순간 깜빡임에 `prepare_view` 즉시 실패 | TEB `radius 0.15 + min_obstacle_dist 0.05 = 20 cm`, `collection_geometry.py` `compute_grasp_heights(p.z)`, `pick_executor.py` 20초 라이다 대기, `grasp_surface.py` 투명 물체 보정 depth 허용 | 순찰 #162: 좁은 복도 1트 통과, TEB 거부 1건·후진 0회, 동적 `grasp_z` 수거 성공 |
| **r9**<br>`robot/v2-20261212-r9-confirm-batt` | #162 `02:05` `10.375 V` 순간 강하로 조기 저전압 복귀(8m 요구 `10.376 V`), `00:22` `conf 0.46` 탈락, `00:38` `plastic→general` 탈락 | `patrol_policy.py` `MIN_DRIVE_VOLTAGE 9.8 V`, `jubjub_manager.py` Stage 3 한정 `conf>=0.40` + `material` 변경 허용(더 높은 `conf` 쪽 재질 유지) | 단위 테스트 54/54 OK |
| **r9b (실험)**<br>`robot/v2-20261212-r9b-far-fallback` | #162 `00:20`/`00:36`처럼 `59°` 천장 조명 정반사로 투명 비닐/트레이가 아예 `탐지 0개`가 되는 케이스 | `jubjub_manager.py`/`pick_executor.py`/`robot_types.py`: Stage 3 타임아웃 시 Stage 2(`47°`) 정지 관측(`conf>=0.60`, `0.18~0.30m`) `odom` 좌표로 폴백 집기 | 단위 테스트 56/56 OK |

---

## 3. 1~2장 복습 요약 (이미 끝낸 부분)

### 1장 핵심 (`main.py`, `jubjub_robot.launch.py`, `lidar_watchdog.py`)
- **`main.py` = 부품 5개 조립 + 5개 비동기 루프**
  - 부품: `adapter`(서버 통신), `inputs`(ROS 감각), `navigator`(Nav2 다리), `pick_executor`(팔), `manager`(두뇌).
  - 루프: `spin_ros`(ROS 콜백 처리 + `await asyncio.sleep(0)`으로 제어권 양보), `server_adapter`, `command_loop`, `status_loop`(2초 보고 + 5초 서보 체크), `motion_safety`(0.2초 안전 감시).
  - `asyncio.wait(tasks, return_when=FIRST_COMPLETED)` → 5개 중 하나라도 죽으면 `task.result()`로 예외를 터뜨려 `finally:` 안전 정지로 진입.
  - `finally:`에서는 `command_loop`만 먼저 꺼서 새 명령을 막고, **`spin_ros`는 Nav2 취소 콜백을 받아야 하므로 살려둔 채** `navigator.cancel()` → `wait_idle()` 완료 후 전체 종료.
- **프로세스 구조 (`jubjub_robot.launch.py`)**:
  - 부모 `ros2 launch` 프로세스가 `trash_detector`(`respawn=True`), `trash_tracker`(`respawn=True`), `jubjub_client`(`main.py`) 3개 OS 프로세스를 관리. `jubjub_client`가 죽으면 `OnProcessExit`가 launch 전체를 종료하고 systemd가 재시작.

### 2장 핵심 (`robot_inputs.py`, `patrol_policy.py`, `jubjub_manager.py` 앞부분)
- **`ready()` vs `motion_block_reason()`**:
  - `ready()` = 위치·배터리 있음(서버 상태 보고 가능 여부).
  - `motion_block_reason()` = 움직여도 안전한가(`pose_or_battery_unavailable` → `low_battery (<9.8V)` → `lidar_heartbeat_missing (>3s)` → `lidar_unhealthy` → `None`).
- **감시 → 주행 중단 전파**:
  - `motion_safety_loop`(0.2초) → `manager.check_motion(reason, driving=navigator.moving)`
    - `driving=True` + 라이다/저전압 이상 ⇒ `pause_event.set()`
    - `voltage <= 9.8 + home_distance * 0.047` ⇒ `stop_event.set()`
  - 주행 중인 `_move_once()`가 `asyncio.wait({move_task, pause_wait, user_pause_wait, stop_wait, perception_wait}, return_when=FIRST_COMPLETED)`로 감시하다가 즉시 깨어나 `_cancel_move()` 실행. (`returning=True`일 땐 이미 켜진 `stop_event`에 복귀가 취소되지 않도록 `stop_wait` 제외!)
- **좌표계 2개**:
  - `self.position` = `TF(map → base_footprint)` → 먼 이동·순찰·서버 보고용 (AMCL 보정 시 점프 가능).
  - `self.odom_position` = `TF(odom → base_footprint)` → 근거리 정밀 거리·재확인·팔 뻗기용 (단거리에서 연속적, 점프 없음). `_distance_to()`는 `odom` 우선 → 없으면 `map` → 없으면 `None`.

---

## 4. 남은 공부 지도 (3장 ~ 6장)

| 챕터 | 볼 파일과 구간 | 핵심 포인트 |
|---|---|---|
| **3장 (다음!)** | `server_adapter.py`, `jubjub_manager.py` `L362-L680` | `handle_command()` 1개부터 시작: `patrol_start / stop / resume / return / pose_reset`이 `RobotState`와 이벤트를 어떻게 바꾸는가 |
| **4장** | `navigator.py`, `jubjub_manager.py` `L684-L1004` | `run_patrol → _visit_point → _move_until_target → _move_once` 4겹 주행·복구 구조 |
| **5장** | `jubjub_manager.py` `L1010-L1559` | 수거 Stage 1~3: `_select_target`, `pending_tracks` 캐시, `_approach_and_pick`, `_confirm_for_pick`, `_observe_target` |
| **6장** | `jubjub_manager.py` `L1565-L1902`, `grasp_surface.py`, `pick_executor.py`, `depth_calibration.py` | 수거 Stage 4: `handle_detection`, RGB/Depth 집기 지점·각도·높이, `_pick_visual_status`, `_side_retry_target` |

---

## 5. 핵심 용어 10개 한 줄 사전

1. **`lookahead` (`max_global_plan_lookahead_dist`)**: 전역 경로 중 앞으로 몇 m 앞까지 내다보고 조향할지 정하는 거리. `local_costmap` 반경(`1.5 m`)보다 크면 지도 밖을 보려다 TEB가 경로를 거부함 → `1.05 m`로 조정.
2. **`local_costmap`**: 로봇 주변 `3 m × 3 m`(반경 `1.5 m`)의 실시간 장애물 비용 지도.
3. **`TF` (Transform Tree)**: ROS 2에서 `map → odom → base_footprint → depth_cam` 등 좌표계 간 상대 위치·회전을 실시간으로 변환해 주는 트리.
4. **`map` vs `odom`**: `map`은 지도 기준 절대 좌표(점프 가능), `odom`은 바퀴+IMU 기준 상대 좌표(단거리 연속, 점프 없음).
5. **`rclpy.spin_once()` + `await asyncio.sleep(0)`**: ROS 콜백을 1번 처리하고 `asyncio` 이벤트 루프에 제어권을 양보해 다른 비동기 루프가 굶지 않게 하는 패턴.
6. **`asyncio.wait(waiters, return_when=FIRST_COMPLETED)`**: 여러 태스크/이벤트 중 가장 먼저 끝나는 것 1개가 나올 때 즉시 깨어나는 비동기 패턴 (`main.py`와 `_move_once`의 핵심 뼈대).
7. **`time.monotonic()`**: 시스템 시계 점프(NTP 동기화)의 영향을 받지 않고 부팅 후 계속 증가하는 상대 초 시계(타임아웃 계산용).
8. **`SIGINT` vs `SIGTERM` (`sllidar_node`)**: ROS 2 C++ 노드(`rclcpp`)는 `SIGINT`(Ctrl+C)에 시리얼 포트 정리·안전 종료 핸들러가 붙어 있어 `SIGTERM`보다 깔끔히 종료됨.
9. **`grasp_surface.py`**: 탐지된 `bbox` 안의 Depth(IR + 보정 단안 깊이) 또는 RGB 윤곽선에서 로봇팔이 집기 좋은 중심점·집기 각도·높이(`z`)를 뽑아내는 모듈.
10. **`YOLO11s` (`compose-v1`)**: 6개 공개 데이터셋(HOWA, Drinking Waste, TOD, PlastOPol, TACO, CLICK; 총 18,936장)을 4클래스(`general/plastic/can/glass`)로 통합 학습한 탐지 모델(mAP50 `0.828`, Jetson TensorRT 4 Hz).
