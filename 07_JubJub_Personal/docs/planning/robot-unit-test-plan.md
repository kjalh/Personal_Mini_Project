# JUBJUB 로봇 단위 테스트 목록 (실제 코드 기준)

- 작성일: 2026-12-03
- 조사 방법: 로봇(`ubuntu@192.168.0.234`)에서 **읽기 전용** 명령(`cat`, `grep`, `ros2 node/topic/service/action list`, `ros2 interface show`, `ros2 topic echo --once`)만 사용했어요. 로봇 파일은 고치지 않았어요.
- 흐름: 뎁스로 물체 거리 측정 → 가야 할 곳 계산 → 재질 판단 → 팔 길이 계산 후 집기 → 수거함에 버리기

## 0. 읽는 법

### 경로 약어

| 약어 | 실제 위치 (로봇) | 내용 |
|------|------------------|------|
| `JR/` | `~/jubjub_client/src/jubjub_robot/jubjub_robot/` | **현재 실행 중인 팀 코드** (2026-12-03 수정본). 검출·추적·순찰·서버 연결 |
| `JR-test/` | `~/jubjub_client/src/jubjub_robot/test/` | 이미 있는 단위 테스트 |
| `MSG/` | `~/jubjub_client/src/hurwan_robot_interfaces/msg/` | 팀 메시지 정의 |
| `LAUNCH` | `~/jubjub_client/src/jubjub_robot/launch/jubjub_robot.launch.py` | 검출기·추적기·클라이언트 실행 |
| `HS/` | `~/hs_robot_test/` | 팔·집게 실험 스크립트 (아직 `JR/`과 연결 안 됨) |
| `NAV2` | `~/ros2_ws/src/navigation/config/nav2_params.yaml` | Nav2 설정 (제조사 + 팀 수정) |
| `server/…`, `app/…` | 로컬 저장소 `C:\harwoon\최프\jubjub` | 서버·앱 코드 |

### 표의 칸

- **대상**: 노드 / 토픽 / 서비스 / 함수 이름과 파일. 코드가 없으면 비워 두고 테스트명에 `(미구현)`을 붙였어요.
- **허용 오차**: 코드에 있는 상수는 그대로 적었고, 팀이 정해야 하는 값은 `(제안)`이라고 표시했어요.
- **구분**: `단위` = 가짜 메시지·모의 객체로 함수 하나만 검사 / `통합` = 실제 노드나 실물 로봇이 필요함.
- ✅ 표시 = `JR-test/`에 이미 같은 내용의 테스트가 있음.

### 지금 로봇에서 확인한 실행 상태 (2026-12-03)

- 실행 중인 팀 노드: `/trash_detector`, `/trash_tracker`, `/jubjub_robot_inputs`(클라이언트 안의 노드), `/lidar_watchdog`
- 제조사 노드 중 관련된 것: `/depth_cam/depth_cam`, `/kinematics`, `/servo_manager`, `/controller_manager`, `/arm_controller`, `/gripper_controller`, Nav2 일체(`/bt_navigator`, `/controller_server`, `/planner_server`, `/amcl` 등)
- 카메라: `/depth_cam/rgb/image_raw`(rgb8), `/depth_cam/depth/image_raw`(16UC1) 모두 **640×360**, frame_id **`depth_cam_color_optical_frame`** 동일 → depth가 이미 컬러 영상에 맞춰(정렬되어) 나옴. camera_info의 distortion_model은 `rational_polynomial`
- 검출 모델: `/trash_detector`의 `model_path` = `/home/ubuntu/hurwan_ws/models/compose_v1_best.engine`, `confidence` = 0.4
- TF 체인(2026-01 스냅숏 `robot/1112_orion-nano/ros2_snapshot_*/frames_*.gv` 기준): `map → odom → base_footprint → base_link → link1 → servo_link1 → link2 → link3 → link4 → camera_connect_link → depth_cam_link → depth_cam_depth_frame → depth_cam_color_frame → depth_cam_color_optical_frame`, 그리고 `link5 → end_effector_link`
  - **카메라가 팔(link4)에 달려 있어서 팔 자세가 바뀌면 카메라→base_link 변환도 바뀌어요.** 4번 영역 테스트에서 꼭 확인해야 해요.

### 참고에서 뺀 코드

- `~/hurwan_ws/` : `JR/`의 이전 버전
- `~/hurwan_claude_assignment_ws/` : 샌드박스용(`ComputeArmIK.srv`, `PickAndStore.action`, `arm_ik.py` 등). 실제 로봇 흐름에는 연결되어 있지 않아서 대상에 넣지 않았어요.
- `~/jubjub_backup_20261202/`, `JR/*.before_*` : 백업 파일

---

## 1. 센서 입력

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| RGB·depth·camera_info 동기 수신 | `JR/trash_detector.py` `TrashDetector.__init__`의 `ApproximateTimeSynchronizer(queue_size=10, slop=0.05)` → `on_frame` / 토픽 `/depth_cam/rgb/image_raw`, `/depth_cam/depth/image_raw`, `/depth_cam/rgb/camera_info` (파라미터 `rgb_topic`, `depth_topic`, `info_topic`) | 세 메시지 stamp 차이 0.03 s인 묶음, 0.08 s인 묶음 | 0.03 s 묶음만 `on_frame` 호출 | slop 0.05 s | 단위 |
| 추론 속도 제한 | `TrashDetector.on_frame` 1단계, 파라미터 `max_hz`(기본 2.0) | 0.1 s 간격 프레임 10개 / `max_hz`=0, NaN | 처리 횟수 ≤ 2~3회 / 0회(모두 건너뜀) | 1/`max_hz` s | 단위 |
| RGB-depth 정렬 확인 (코드 검사) | `TrashDetector.on_frame`의 `depth_compatible` (depth 2차원, 크기 = RGB 크기, camera_info 크기 = RGB 크기, camera_info frame_id = RGB frame_id) | ① 정상 ② depth 크기 다름 ③ camera_info frame_id 다름 | ①은 depth 사용 / ②③은 `depth=None` → `has_depth=False`인 검출만 발행 | 정확 일치 | 단위 |
| RGB-depth 정렬 상태 (실기) | 토픽 `/depth_cam/rgb/image_raw`, `/depth_cam/depth/image_raw`, `/depth_cam/rgb/camera_info` | `ros2 topic echo --once` | 세 토픽 640×360, frame_id 모두 `depth_cam_color_optical_frame` | 정확 일치 | 통합 |
| 정렬 픽셀 오차 측정 (미구현) | | 모서리가 뚜렷한 물체 | RGB 경계와 depth 경계의 픽셀 차이 | (제안) ≤ 3 px | 통합 |
| depth 단위 변환 | `TrashDetector.sample_depth`의 encoding 분기, 파라미터 `depth_unit_m`(기본 0.001) | 16UC1 값 1000 / 32FC1 값 1.0 / encoding `mono8` / `depth_unit_m`=0 | 1.0 m / 1.0 m / `(None, 0.0)` / `(None, 0.0)` | 1e-6 m | 단위 |
| 무효값(0/NaN) 처리 | `TrashDetector.sample_depth` (`isfinite & >0`만 유효, 파라미터 `min_depth_ratio` 기본 0.3) | 영역의 80%가 0 / NaN 섞임 / 전부 0 | `(None, 0.2)` / NaN 빼고 중앙값 / `(None, 0.0)` | 비율 1e-6 | 단위 |
| depth 실패해도 검출은 유지 | `TrashDetector.make_detection` | `depth=None` | class_id·class_name·confidence·bbox는 채우고 `has_depth=False`, `has_point_camera=False`, `depth_sample_ratio=0.0` | 정확 일치 | 단위 |
| 카메라 내부 파라미터 사용 | `TrashDetector.project_to_camera` (`info_msg.k`, `info_msg.d`, `distortion_model`) | K에 NaN / fx=0 / d 모두 0 / `rational_polynomial`+d 8개 / `equidistant` | None / None / 핀홀 공식 / `cv2.undistortPoints` 경로 / None | 1e-6 | 단위 |
| camera_info 값 확인 (실기) | 토픽 `/depth_cam/rgb/camera_info` | `ros2 topic echo --once` | fx, fy > 0, d 길이 8(`rational_polynomial`) | - | 통합 |
| 캘리브레이션 파일 로딩 (미구현) | | | 코드는 camera_info 토픽만 씀. 별도 파일 로딩 없음 | - | - |
| 팔 스크립트 프레임 짝짓기 | `HS/arm_control.py` `ArmControl._on_rgb`, `_on_depth`, `_on_info`, `_next_frame`, `wait_for_camera` (토픽 `/depth_cam/depth/camera_info` 사용) | depth·camera_info 없이 RGB만 들어옴 | 프레임이 만들어지지 않고 5 s 후 빠진 토픽 이름이 담긴 `RuntimeError` | timeout 5.0 s | 단위 |

## 2. 뎁스로 거리 재기

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 픽셀+depth → 3D 좌표 (핀홀) | `JR/trash_detector.py` `TrashDetector.project_to_camera` | u = cx + 0.1·fx, v = cy, z = 1.0, d 모두 0 | `Point(0.1, 0.0, 1.0)` | 1e-6 m | 단위 |
| 왜곡 보정 경로 | `TrashDetector.project_to_camera` (`cv2.undistortPoints`) | 영상 중심 픽셀, 작은 d 값 | x, y ≈ 0, z 그대로 | 1e-4 m | 단위 |
| bbox 기준점 = 중심 | `TrashDetector.make_detection` (u = (x1+x2)/2, v = (y1+y2)/2) | bbox [100, 100, 200, 300] | (150, 200)으로 투영 | 정확 일치 | 단위 |
| bbox 중앙 50% 영역 depth 중앙값 | `TrashDetector.sample_depth` (가장자리 1/4씩 잘라 냄, `np.median`) | bbox 바깥쪽 1/4은 배경 3.0 m, 가운데는 0.8 m | 0.8 m | 1e-6 m | 단위 |
| bbox가 영상 밖으로 나감 | `TrashDetector.sample_depth` (영상 크기로 클리핑) | [-50, -50, 100, 100] / [700, 0, 800, 100] | 잘린 영역으로 계산 / `(None, 0.0)` | - | 단위 |
| 측정 범위 밖 처리 — 검출 노드 (미구현) | | 0.1 m, 10 m 물체 | 0 이하만 버리고 최소·최대 거리 제한은 없음 | (제안) 0.15~3.0 m 밖은 버리기 | 단위 |
| 측정 범위 밖 처리 — 팔 스크립트 | `HS/arm_control.py` `ArmControl.read_distance` (중심 10×10 픽셀, 0 < 값 < 10000 mm, 평균) | 영역 전부 0 / 전부 12000 / 정상 500 | None / None / 0.5 m | 0.001 m | 단위 |
| 근접 측정 보호(LDP) 끄기 | `ArmControl.disable_ldp` → 서비스 `/depth_cam/set_ldp_enable` (`std_srvs/srv/SetBool`, data=false) | 서비스 없음 (모의) | 경고 후 건너뜀 | - | 단위 (실제 서비스 호출 금지, 카메라 설정이 바뀜) |
| 실측 거리 오차 | `/trash_detections`의 `TrashDetection.depth_m` (`sample_depth` 결과) | 줄자로 잰 0.3 / 0.5 / 1.0 / 1.5 m 물체 | depth_m과 실측값 차이 | (제안) 1 m 이하 ±2 cm, 1 m 초과 ±3% | 통합 (실기) |
| 실측 3D 위치 오차 | `/trash_detections`의 `point_camera` | 0.5 m 앞, 좌우 ±0.2 m 물체 | x, y, z와 실측값 차이 | (제안) ±3 cm | 통합 (실기) |
| 팔 스크립트 표면→중심 보정 | `ArmControl.to_arm_frame` (거리 += `radius`(기본 0.015) + 0.015, x −= 0.01) | 거리 0.20 m, radius 0.015 | 계산에 쓰는 거리 0.23 m, x 0.01 m 감소 | 1e-6 m | 단위 |

## 3. 물체 인식과 선택

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 검출 메시지 형식 | `MSG/TrashDetection.msg`, `MSG/TrashDetectionArray.msg` / 토픽 `/trash_detections` | `ros2 interface show hurwan_robot_interfaces/msg/TrashDetection` | 필드: `class_id`, `class_name`, `confidence`, `bbox`(int32[4], x1y1x2y2 원본 픽셀), `depth_sample_ratio`, `has_depth`, `depth_m`, `has_point_camera`, `point_camera`. 배열 header = RGB header | 정확 일치 | 단위 |
| YOLO 결과 → 메시지 변환 | `TrashDetector.on_frame` 4~6단계 (`result.boxes`, `result.names`) | 가짜 결과 2개 | detections 2개, 값 보존, `class_name = result.names[class_id]` | 정확 일치 | 단위 (YOLO 모의) |
| 신뢰도 기준 — 검출 | 파라미터 `confidence`(기본 0.4) → `model.predict(conf=…)` | 0.39 / 0.41 | 0.39 제외, 0.41 포함 | 기준값 0.4 | 단위 |
| 신뢰도 기준 — 수거 대상 | `JR/jubjub_manager.py` `JubjubManager._select_target` (0.5 ≤ confidence ≤ 1.0) | 0.45 / 0.5 / 1.2 / NaN | 0.5만 후보 | 기준값 0.5 | 단위 |
| 재질 허용 목록 | `JubjubManager._select_target` (material ∈ plastic, can, glass, general) | material "paper" | 후보 제외 | 정확 일치 | 단위 |
| 추적 ID 유지 | `JR/trash_tracker.py` `TrashTracker.match_tracks` (파라미터 `match_distance_m` 0.35, 같은 class_id끼리, 가까운 순 탐욕 매칭) | 기존 트랙 (0,0,0) + 새 관측 0.2 m / 0.5 m / 다른 class 0.1 m | 같은 ID / 새 ID / 새 ID | 0.35 m | 단위 |
| 트랙 만료 | `TrashTracker.remove_expired_tracks` (파라미터 `track_ttl_sec` 5.0) | 마지막 관측 5.1 s 전 트랙 | 삭제 | 5.0 s | 단위 |
| 여러 개일 때 선택 규칙 | `JubjubManager._select_target` → `min(cost, distance, track_id)`, `_collection_cost` = 현재→물체 + 물체→목표점 − 현재→목표점 | 후보 3개 (우회 비용·거리 다르게) | 우회 비용이 가장 작은 것, 같으면 가까운 것, 같으면 작은 track_id | 1e-9 | 단위 |
| 선택 범위 제한 | `JubjubManager` 상수 `max_target_distance_m`=1.0, `max_detour_m`=2.0, `max_collection_attempts`=3, `handled_tracks` | 1.1 m 떨어진 물체 / 누적 우회 1.9 m + 0.2 m / 3회 시도 후 / 이미 처리한 ID | 모두 None | 경계값 정확 | 단위 |
| 오래된 데이터 거르기 | `JR/robot_inputs.py` `RobotInputs.is_fresh` (`MAX_AGE_SEC` 5.0, `FUTURE_TOLERANCE_SEC` 0.5), `is_track_fresh` / `_select_target`의 영상·트랙 5 s 검사 | stamp 6 s 전 / 1 s 미래 / 2 s 전 | False / False / True | 5.0 s, 0.5 s | 단위 |
| 멈춘 뒤 2회 더 확인 | `JubjubManager._confirm_track` (3 s 안에 더 새로운 관측 2회, 로봇과 0.25 m 이내) | 새 관측 1회 / 2회 / 0.3 m 거리 | None / 트랙 반환 / None | 3.0 s, 0.25 m | 단위 |
| 미검출 처리 | `TrashDetector.on_frame`(박스가 없어도 빈 배열 발행) → `TrashTracker.transform_detections`(빈 리스트) → `RobotInputs.on_tracks`(빈 tracks면 `manager.update_tracks([])`) | 물체 없는 프레임 | 빈 `/trash_detections` 발행, 순찰 계속 | - | 단위 |
| 잘못된 트랙 배열 버리기 | `RobotInputs.on_tracks` → `clear_tracks` | header.frame_id ≠ "odom" / stamp 오래됨 | `latest_tracks = []`, `tracks_received_at = 0` | - | 단위 |

## 4. 좌표 변환 (카메라 → base_link → 팔 기준 → map)

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 카메라 → odom | `JR/trash_tracker.py` `TrashTracker.transform_detections` (`lookup_transform("odom", header.frame_id, stamp)` + `do_transform_point`) | Buffer에 알려진 TF를 넣은 모의 | 계산한 odom 좌표와 같음 | 1e-6 m | 단위 |
| TF 없을 때 | `TrashTracker.transform_detections` (`TransformException`) | TF 없음 | 경고 후 None → 이번 프레임은 트랙 발행 안 함 | - | 단위 |
| depth 없는 검출 제외 | `TrashTracker.transform_detections` | `has_depth=False` 또는 `has_point_camera=False` | 변환 대상에서 빠짐 | - | 단위 |
| 변환 결과 NaN 제외 | `TrashTracker.transform_detections`, `RobotInputs.on_tracks` (`isfinite`) | NaN 좌표 | 해당 항목만 빠짐 | - | 단위 |
| odom → map | `JR/robot_inputs.py` `RobotInputs.on_tracks` (`lookup_transform("map", "odom", stamp)`) | 알려진 TF | `MapTrack`의 x, y, z가 map 기준, `material = class_name` | 1e-6 m | 단위 |
| odom → map TF 없음 | `RobotInputs.on_tracks` → `clear_tracks` | TF 없음 | 트랙 비움, 경고(5 s마다) | - | 단위 |
| 로봇 위치 (map → base_footprint) | `RobotInputs.refresh_pose` (최신 TF, 쿼터니언 → yaw) | yaw 90° 쿼터니언 / 오래된 stamp / NaN | yaw = π/2 / position None / position None | 1e-6 rad | 단위 |
| 카메라 → base_link (팔 자세 영향) | TF `base_link → … → link4 → camera_connect_link → depth_cam_link → depth_cam_color_optical_frame` (`/robot_state_publisher`, `/joint_states`) | 같은 물체를 팔 자세 2가지에서 관측 | 두 경우 map 좌표가 같음 | (제안) ±3 cm | 통합 (실기) |
| 카메라 → 팔 기준 | `HS/arm_control.py` `ArmControl.to_arm_frame` (`HAND2CAM` 행렬 + 서비스 `/kinematics/get_current_pose`) | 손끝 자세를 고정한 모의 응답 + 픽셀·거리 | 손으로 계산한 팔 기준 xyz와 같음 | 1e-6 m | 단위 (서비스 모의) |
| map 트랙 → 팔 기준 좌표 (미구현) | | `MapTrack` | `JR/`의 map 좌표를 팔이 쓰는 좌표로 바꾸는 코드 없음 (`JR/`과 `HS/arm_control.py`가 연결 안 됨) | - | - |
| 실측 map 좌표 정확도 | `/trash_tracks` + `RobotInputs.on_tracks` | 바닥에 표시한 위치의 물체 | map 좌표와 표시 위치 차이 | (제안) ±5 cm | 통합 (실기) |

## 5. 가야 할 곳 계산

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 물체 앞 정지 지점 | `JR/jubjub_manager.py` `JubjubManager._approach_and_pick` (거리 > 0.25 m면 물체 0.20 m 앞, `scale = (d − 0.20)/d`) | 로봇 (0,0), 물체 (1,0) / 물체 (0.2,0) | 목표 (0.8, 0) / 이동 없이 바로 확인 단계 | 1e-6 m | 단위 |
| 팔 도달 거리 기반 정지 지점 (미구현) | | 팔 길이·차체 크기 | 0.20 m는 임시값 (코드 주석: footprint와 arm reach 검증 전) | - | - |
| 접근 방향(yaw) | `JR/navigator.py` `Navigator.go_to` (yaw = atan2(목표 − 현재), 쿼터니언 z = sin(yaw/2), w = cos(yaw/2), frame "map") | 현재 (0,0), 목표 (1,1) | yaw 45° | 1e-6 rad | 단위 |
| 목표 보내기 전 검사 | `Navigator.go_to` | 이미 이동 중 / Nav2 준비 안 됨 / `motion_ready()` False / 목표 NaN | 모두 `NavigationResult.FAILED`, 목표 안 보냄 | - | 단위 |
| 장애물 위 목표 회피 (미구현) | | 벽·장애물 칸 안의 목표 | 목표가 costmap 장애물 안인지 검사하는 코드 없음 (Nav2 서비스 `/is_path_valid`, `/global_costmap/get_costmap`은 있으나 팀 코드에서 안 씀) | - | - |
| 재질별 수거함 위치 매핑 (미구현) | | material | 수거함 좌표표 없음 | - | - |
| Nav2 결과 처리 | `Navigator.go_to` (`GoalStatus.STATUS_SUCCEEDED` → SUCCEEDED, `STATUS_CANCELED` → CANCELED, 그 외 → FAILED, 거절 → FAILED) / 액션 `/navigate_to_pose` (`nav2_msgs/action/NavigateToPose`) | 모의 액션 응답 4가지 | 각각 맞는 `NavigationResult` | 정확 일치 | 단위 |
| 결과를 모를 때 막기 | `Navigator.go_to` 예외 → `_faulted = True` → `ready()` False | 결과 대기 중 예외 | 다음 목표 거절 | - | 단위 |
| 수락 직전 취소 요청 | `Navigator.go_to` + `Navigator.cancel` (`cancel_requested`) | 수락 전에 cancel 호출 | 수락 직후 취소 요청 전송 | - | 단위 |
| 취소 시간 제한 | `Navigator.cancel` (5.0 s), `JubjubManager._cancel_move` (10.0 s) | 취소 응답 없음 | TimeoutError | 5.0 s / 10.0 s | 단위 |
| Nav2 목표 시간 초과 (미구현) | | 오래 걸리는 목표 | `go_to`에는 자체 시간 제한이 없음. Nav2 BT 쪽 설정(`NAV2`의 `bt_loop_duration` 10, `default_server_timeout` 20)에만 의존 | - | - |
| 지점 실패 시 1회 재시도 | `JubjubManager.run_patrol` (FAILED면 `_visit_point` 한 번 더) | 첫 시도 FAILED, 두 번째 SUCCEEDED | `point_arrived` result "arrived" | - | 단위 |
| 연속 2지점 건너뜀 → 귀환 ✅ | `JubjubManager.run_patrol` (skipped ≥ 2 → error `path_blocked` → `return_home("aborted")`) — `JR-test/test_patrol_recovery.py::test_two_skipped_points_return_home` | 두 지점 연속 FAILED | path_blocked 이벤트, 귀환 | - | 단위 |
| 귀환 재시도와 실패 ✅ | `JubjubManager.return_home` (최대 2회, 준비 대기 0.5 s × 60), `_finish_return_failure` — `test_canceled_return_clears_task_only_after_server_ack` | 귀환 2회 실패 / 취소 | error `return_failed`(action "stopped"), state ERROR | 30 s 대기 | 단위 |
| 실기 도착 정확도 | 액션 `/navigate_to_pose` + `/amcl_pose` | 표시한 목표점 | 도착 위치 차이 | (제안) ±0.15 m, `NAV2` goal checker 값과 맞추기 | 통합 (실기) |

## 6. 재질 판단

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 클래스별 정확도 | 모델 `/home/ubuntu/hurwan_ws/models/compose_v1_best.engine` (`/trash_detector` 파라미터 `model_path`) | 클래스별 라벨된 시험 이미지 | 클래스별 precision / recall (평가 스크립트는 아직 없음) | (제안) 클래스별 recall ≥ 0.85 | 통합 (오프라인) |
| 같은 입력 같은 결과 | `TrashDetector.on_frame` → `model.predict` | 같은 이미지 10회 | 같은 class, 같은 bbox | confidence 차 ≤ 1e-3 (제안) | 통합 |
| 모델 클래스 이름 = 서버 재질 | 모델 `names` ↔ `JubjubManager._select_target` 목록 ↔ 서버 `DetectionInput.material` (`server/app/schemas/robot_protocol.py`) | 모델 `names` 목록 | plastic, can, glass, general과 철자까지 같음 (다르면 모든 물체가 수거 후보에서 빠짐) | 정확 일치 | 단위 |
| 재질 = 클래스 이름 | `RobotInputs.on_tracks` (`"material": track.class_name`) | class_name "can" | material "can" | 정확 일치 | 단위 |
| 트랙의 재질 고정 | `TrashTracker.match_tracks` (다른 class_id와는 매칭 안 함) | 같은 위치에서 class가 바뀐 관측 | 새 트랙 ID | - | 단위 |
| 재질이 바뀌면 수거 중단 | `JubjubManager._approach_and_pick`(`target_lost`), `handle_detection`(`target_not_ready`) | 접근 중 material 변경 | 수거 안 함 / pick_result failed, reason `target_not_ready` | - | 단위 |
| 낮은 신뢰도 → 미분류 (미구현) | | confidence 0.3~0.5 | "미분류" 상태가 없음. 0.4 미만은 검출에서 빠지고 0.5 미만은 수거 후보에서만 빠짐 | - | - |
| 재질 → 수거함 매핑 (미구현) | | material | 매핑표 없음 | - | - |

## 7. 팔 길이(도달 범위) 계산

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| IK 요청 | `HS/arm_control.py` `ArmControl.solve` → 서비스 `/kinematics/set_pose_target` (`kinematics_msgs/srv/SetRobotPose`: position, pitch, pitch_range [-180, 180], resolution 1.0 → `pulse[]`) | 팔 기준 앞 0.15 m, 바닥 높이 | pulse 5개 이상 반환 | - | 통합 (`/kinematics` 노드 필요, 팔은 안 움직임) |
| 도달 불가 판정 | `ArmControl.solve` (pulse 5개 미만 → None), `ArmControl.pick` (None → False) | 팔 기준 1 m 앞 | None, `pick` False | - | 통합 |
| 응답의 success 사용 여부 | `ArmControl.solve` | `success=False`인데 pulse 5개인 모의 응답 | 지금 코드는 `success`·`solution` 필드를 보지 않고 pulse 길이만 봄 → 테스트로 동작 확인 필요 | - | 단위 (서비스 모의) |
| 접근 각도(pitch) 선택 | `ArmControl.pick` (z < 0.2 → 80°, 아니면 30°) | z 0.10 / 0.25 | 80 / 30 | 정확 일치 | 단위 |
| 서보 값 범위 | `HS/gripper.py` `main` (`--value` 0~1000 검사), `HS/arm_control.py` `Tracker.update` (yaw 0~1000, pitch 100~720으로 자름) | --value 1200 / PID 출력이 범위를 넘음 | SystemExit / 경계값으로 자름 | 정확 일치 | 단위 |
| 매니저 쪽 거리 조건 | `JubjubManager._confirm_track`, `handle_detection` (로봇–물체 ≤ 0.25 m) | 0.3 m | 수거 안 함, reason `target_not_ready` | 0.25 m | 단위 |
| 작업 공간 사전 판단 (미구현) | | 목표 xyz | IK 서비스 결과 말고 미리 범위를 거르는 코드 없음 | - | - |
| 관절 범위 확인 (미구현) | | IK 결과 | 팀 코드에 관절 범위 검사 없음 (제조사 서비스 `/kinematics/get_joint_range`는 있으나 안 씀) | - | - |
| FK ↔ IK 왕복 일치 (미구현) | | 목표 xyz → IK → FK | 팀 코드에 없음 (FK는 `/kinematics/get_current_pose`, IK는 `/kinematics/set_pose_target`로 만들 수 있음) | (제안) ±1 cm | - |
| 도달 불가 시 재위치 요청 (미구현) | | 도달 불가 결과 | `arm_control.py`는 메시지만 출력, `JR/`은 `PickExecutor.ready()`가 False라 수거 단계 자체가 꺼져 있음 | - | - |

## 8. 집기

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 그리퍼 열기·닫기 명령 | `HS/gripper.py` `main` (10번 서보, `OPEN`=200, `CLOSE`=600) → 토픽 `/servo_controller` (`servo_controller_msgs/msg/ServosPosition`, `set_servo_position`) | open / close / test | 서보 10에 200 / 600 / 600 후 200, duration 0.5 s | 서보 값 정확 | 단위 (발행 모의) |
| 제어 노드 없음 | `HS/gripper.py` `main` (5 s 안에 구독자 0) | `/servo_controller` 구독자 없음 | SystemExit | 5.0 s | 단위 |
| 서보 실제 위치 확인 | 토픽 `/controller_manager/servo_states` (`servo_controller_msgs/msg/ServoStateList`, `HS/arm_test.py` `on_states`에서 사용) | 명령 후 상태 | 명령값과 실제값 차이 | (제안) ±20 pulse | 통합 (실기) |
| 시작 자세 | `ArmControl.face_front` (`FRONT_POSE` = (1,500),(2,720),(3,100),(4,120),(5,500), 집게 200) | gripper=200 | 서보 6개 명령, duration 1.0 s | 정확 일치 | 단위 |
| 추적 후 위치 확정 | `ArmControl.track_and_locate` (1·4번 서보 변화 < 3인 상태가 2 s 유지되면 위치 계산, `timeout` 기본 60 s) | 멈춘 물체 / 물체 없음 | 팔 기준 xyz / None | 2.0 s | 단위 (프레임 모의) |
| 접근 → 집기 → 들기 순서 | `ArmControl.pick` (① 1번만 회전 1.0 s ② 1~5번 뻗기 1.5 s ③ 집게 `grip` 0.5 s ④ z + 0.03 m IK 후 1.0 s) | 모의 `solve` | `move` 호출 순서와 값이 위와 같음 | 정확 일치 | 단위 |
| 물체 크기에 맞는 열림 폭 (미구현) | | 물체 크기 | 닫힘 값은 `--grip` 고정(기본 600), `radius`는 거리 보정에만 씀 | - | - |
| 집었는지 확인 (미구현) | | 집기 후 | 집게 센서 없음 (코드 출력문에도 확인 못 한다고 적혀 있음) | - | - |
| 집기 실패 시 재시도 (미구현) | | 실패 | 집기 단위 재시도 없음 (순찰 단위 수거 시도 제한 `max_collection_attempts`=3만 있음) | - | - |
| 수거 실행 경계 | `JR/pick_executor.py` `PickExecutor.ready()` (항상 False), `pick()` (RuntimeError) | - | `_select_target`가 None → 수거 시도 안 함 | - | 단위 |
| 수거 결과 보고 | `JubjubManager.handle_detection` (detection 이벤트 → state PICKING → `pick` → pick_result collected/failed, reason ≤ 1000자 → state PATROLLING) | 모의 pick 성공·실패 | 이벤트 2개 순서대로, 상태 복귀 | 정확 일치 | 단위 |
| 반복 실패 오류 보고 (미구현) | | 연속 실패 | 서버 코드 `pick_failed_repeatedly`는 있지만 로봇이 보내는 곳이 없음 | - | - |

## 9. 버리기

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 수거함까지 이동 (미구현) | | material | 수거함 위치·이동 코드 없음 | - | - |
| 놓는 자세 (미구현) | | | 놓는 자세 값 없음 (`HS/arm_control.py`는 제조사 예제에서 "옆에 내려놓기"를 뺐다고 적혀 있음) | - | - |
| 놓을 때 그리퍼 열기 (미구현) | | | 놓기 순서 안의 열기 동작 없음 (열기 자체는 `HS/gripper.py open`으로 가능) | - | - |
| 원래 자세 복귀 | `HS/arm_control.py` `ArmControl.face_front` | gripper=None | 1~5번 `FRONT_POSE`로 복귀 | 정확 일치 | 단위 |
| 비우기 상태 (미구현) | | | `RobotState.EMPTYING`은 정의만 있고 쓰는 곳이 없음 | - | - |

## 10. 전체 흐름과 예외

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| 로컬 상태 → 서버 상태 | `JR/jubjub_manager.py` `to_server_state` | PATROLLING, PICKING, RETURNING, IDLE, ERROR | working, working, returning, idle, error | 정확 일치 | 단위 |
| 순찰 시작 수락 조건 | `JubjubManager.accept_start` | 종료 중 / 이미 작업 중 / Nav2 준비 안 됨 / 위치·라이다·배터리 미준비 / patrol_id ≤ 0 / x NaN / seq 중복 / 정상 | `shutting_down` / `already_working` / `navigation_not_ready` / `map_pose_lidar_or_battery_not_ready` / `invalid_patrol_route` ×3 / 수락 + seq 순 정렬 + PATROLLING | 정확 일치 | 단위 |
| 순찰 정지 명령 | `JubjubManager.accept_stop` | 다른 patrol_id / 같은 patrol_id | `no_active_patrol` / `request_stop` 후 수락 | - | 단위 |
| 상태 전이 전체 | `JubjubManager.run_patrol`, `_visit_point`, `_move_until_target`, `return_home` | 모의 Navigator로 3지점 순찰 | IDLE → PATROLLING → RETURNING → IDLE, `point_arrived` 3개 후 `patrol_end` "completed" | - | 단위 |
| 순찰 중 정지 | `_move_until_target` (stop_event) → `_cancel_move` | 이동 중 정지 | 취소 후 귀환, `patrol_end` "stopped" | 10 s | 단위 |
| 예상 못 한 취소 | `run_patrol` (CANCELED, 정지 요청 없음) | Nav2가 취소로 끝남 | error `device_failure`, `return_home("aborted")` | - | 단위 |
| 순찰 task 예외 | `run_patrol`의 except (가능하면 `return_home("aborted")`), `_patrol_done` → ERROR | 이동 중 예외 | 귀환 시도, 안 되면 state ERROR | - | 단위 |
| 센서 끊김 시 안전 정지 (라이다·배터리·위치) ✅ | `JR/main.py` `motion_safety_loop` (0.2 s 주기: 이동 중 `motion_ready()` False → `request_stop` + `navigator.cancel` + `wait_idle` 10 s) / `RobotInputs.motion_ready` (lidar 신호 3 s 이내, 배터리 ≥ `MIN_MOTION_VOLTAGE` 10.0 V, 위치 있음) — `JR-test/test_lidar_watchdog.py::test_motion_requires_fresh_lidar_and_voltage` | 이동 중 라이다 신호 끊김 / 9.5 V / TF 끊김 | 0.2 s 안에 정지 요청, 취소 전송 | 0.2 s, 3.0 s, 10.0 V | 단위 |
| 라이다 상태 감시 ✅ | `JR/lidar_watchdog.py` `LidarWatchdog.check_health` (`/scan_raw`, `/scan` 구독, `scan_timeout` 2.0 s, `/jubjub/lidar_healthy` 발행, 상태 HEALTHY / DRIVER_FAULT / FILTER_FAULT / INCONSISTENT) — `test_stale_scan_restarts_only_driver_after_device_returns`, `test_missing_filtered_scan_restarts_only_filter_with_cooldown` | 두 토픽 끊김 / `/scan`만 끊김 | False 발행 + 드라이버만 재시작 / 필터만 재시작, 10 s 쿨다운 | 2.0 s, 10 s | 단위 |
| 재시작 대상 프로세스 선택 ✅ | `lidar_driver_pids`, `lidar_filter_pids` — `test_only_sllidar_process_is_selected`, `test_only_filter_executable_is_selected` | 가짜 `/proc` | `sllidar_node`, `scan_to_scan_filter_chain`만 선택 | 정확 일치 | 단위 |
| 배터리 값 처리 | `RobotInputs.on_battery` (`/ros_robot_controller/battery`, UInt16 mV ÷ 1000), `ready` (0 < V ≤ 100, 5 s 이내) | 12000 / 0 / 6 s 전 값 | 12.0 V ready / not ready / not ready | 0.001 V | 단위 |
| 카메라 끊김 시 정지 (미구현) | | 이동 중 카메라 끊김 | 카메라가 끊기면 수거 후보만 막히고(영상 5 s 검사) 주행은 계속됨 | - | - |
| 시작 시 준비 대기 | `JR/main.py` `main` (`inputs.ready()`가 될 때까지 0.5 s마다 확인, ROS spin이 멈추면 RuntimeError) | 위치·배터리 없음 | 서버에 접속하지 않고 대기 | - | 단위 |
| 복구 필요 플래그 | `main` (환경변수 `ROBOT_RECOVERY_REQUIRED=1` → state ERROR) | 플래그 1 | 새 순찰 `already_working`으로 거절 | - | 단위 |
| 종료 시 정리 | `main`의 finally (`request_shutdown`, `navigator.cancel` 6 s, `wait_idle` 10 s, 순찰 task 15 s) | 종료 신호 | 취소 순서대로 정리 | 6 / 10 / 15 s | 단위 |
| 비상 정지 (미구현) | | 버튼·명령 | 팀 코드에 비상 정지 입력 없음 (제조사 토픽 `/ros_robot_controller/button`, 서비스 `/stop_motor`는 있으나 안 씀) | - | - |
| 팔 동작 중 중단 | `HS/arm_control.py` `main` (KeyboardInterrupt → 더 움직이지 않음) | Ctrl+C | 추가 서보 명령 없음 (이미 보낸 명령이 멈춘다는 보장은 없다고 코드에 적혀 있음) | - | 단위 |

## 11. 서버·프론트 연동

| 테스트명 | 대상 | 입력 | 기대 결과 | 허용 오차 | 구분 |
|---|---|---|---|---|---|
| status 메시지 형식 | `JR/server_adapter.py` `ServerAdapter.send_status` + `JubjubManager.status_data` (state, patrol_id, position{x, y, yaw}, battery_voltage), 2.0 s 주기 `JR/main.py` `status_loop` ↔ 서버 `Status` (`server/app/schemas/robot_protocol.py`) | 상태별 status_data | 서버 스키마 검증 통과 (working·returning은 patrol_id 필수, idle은 patrol_id 없음) | 정확 일치 | 단위 (계약) |
| hello 응답 대기 ✅ | `ServerAdapter.send_hello` (`HELLO_ACK_TIMEOUT_SECONDS` 10, ACK 전 명령 최대 100개 보관, `robot_task_finished` → `TaskAlreadyFinished`) + `pending_count` — `JR-test/test_reconnect.py` 3개 | ACK / 명령 먼저 옴 / 거절 / 끝난 작업 | 정상 / ACK 뒤 명령 큐에 넣음 / ValueError / `reconcile_finished_patrol` | 10 s | 단위 |
| 이벤트 전송과 재전송 ✅ | `ServerAdapter.send_event` (종류 5개만, ACK 10 s, 같은 message_id로 재전송, 연결될 때까지 대기) — `JR-test/test_patrol_recovery.py::test_event_waits_for_connection_and_reuses_message_id` | 연결 끊김 중 이벤트 | 연결 후 같은 ID로 전송 | 10 s | 단위 |
| NaN 전송 막기 | `ServerAdapter.send_event`, `send_debug_frame` (`json.dumps(allow_nan=False)`) | 값에 NaN | ValueError | - | 단위 |
| 이벤트 순서 보장 ✅ | `JubjubManager.queue_event` (`event_tail` 연결) — `test_offline_point_report_does_not_delay_home_goal` | 이벤트 3개 | 보낸 순서대로 전달, 귀환 이동은 기다리지 않음 | - | 단위 |
| detection 이벤트 형식 | `JubjubManager.handle_detection` (detection_id UUID, patrol_id, material, confidence, position{x, y}, image base64) ↔ 서버 `DetectionInput` | 모의 트랙 + JPEG | 서버 스키마 검증 통과 | 정확 일치 | 단위 (계약) |
| point_arrived 형식 | `JubjubManager.run_patrol` (arrived / skipped + reason "navigation_failed") ↔ 서버 `PointArrived` | 두 경우 | 검증 통과 (skipped에만 reason) | 정확 일치 | 단위 (계약) |
| error 이벤트 코드 | `JubjubManager.queue_error`, `_report_error` (로봇이 보내는 코드: `device_failure`, `path_blocked`, `return_failed`) ↔ 서버 `ErrorInput.code` | 각 코드 | 검증 통과, 위치 없으면 보내지 않고 로그만 | 정확 일치 | 단위 (계약) |
| 명령 ACK | `make_ack` (result accepted/rejected + reason), `JubjubManager.handle_command` (모르는 명령 → `unsupported_command`, ACK 전송 실패 시 patrol_start 되돌림) | patrol_start / 알 수 없는 type / ACK 실패 | ACK 형식 맞음 / rejected / state IDLE로 복구 | 정확 일치 | 단위 |
| 명령 봉투 검증 | `ServerAdapter._queue_command` (message_id UUID, data dict) | message_id "abc" | 예외, 큐에 안 들어감 | - | 단위 |
| 재연결 ✅ | `ServerAdapter.run` (실패 후 3.0 s 뒤 다시 연결, 대기 중 이벤트는 ConnectionError) — `test_disconnect_reconnects_with_current_hello` | 연결 끊김 | 현재 상태로 hello 다시 보냄 | 3.0 s | 단위 |
| 프론트 명령 전달 (끝에서 끝까지) | 앱 `startPatrol` / `stopPatrol` (`app/src/api/robotProtocol.ts`) → 서버 `POST /robots/{robot_id}/patrol/start`·`/stop` (`server/app/routers/robot_protocol.py`) → WebSocket `patrol_start`·`patrol_stop` → `ServerAdapter.receive_loop` → `JubjubManager.handle_command` | 앱에서 시작 버튼 | 로봇 ACK accepted, 상태 working | (제안) 2 s 안에 ACK | 통합 |
| 프론트 상태 표시 | 앱 `getRobotState` → 서버 `GET /robots/{robot_id}/state` | 로봇 status 수신 중 | 앱에 상태·위치·배터리 표시 | (제안) 5 s 안에 반영 | 통합 |
| 디버그 프레임 | `ServerAdapter.send_debug_frame` (JPEG 1 MB 제한, 서버는 아직 `debug_frame`을 받지 않음 — `~/jubjub_client/README.md`) | 1.1 MB JPEG | ValueError | 1,000,000 B | 단위 |

---

## 읽다가 발견한 점 (코드는 고치지 않았어요)

1. **팔과 순찰 코드가 아직 따로 있어요.** `JR/`의 `PickExecutor.ready()`는 항상 False이고, 팔 코드는 `HS/arm_control.py`(색상 기반 검출, 실물 미검증이라고 적힘)에만 있어요. 그래서 7~9번 영역 테스트는 지금은 `HS/` 스크립트 기준으로만 쓸 수 있어요.
2. **카메라가 팔(link4)에 달려 있어요.** 팔 자세가 바뀌면 카메라→base_link 변환이 바뀌어요. 검출할 때의 팔 자세와 `joint_states` 시각이 맞는지 4번 영역 통합 테스트로 확인해야 해요.
3. **`ArmControl.solve`는 IK 응답의 `success`·`solution` 필드를 보지 않아요.** pulse 개수로만 판단해요.
4. **모델 클래스 이름이 서버의 4개 재질 이름(plastic, can, glass, general)과 철자까지 같아야 해요.** 다르면 모든 물체가 수거 후보에서 빠져요. 6번 영역에 테스트를 넣었어요.
5. **검출 노드에는 depth 최대 거리 제한이 없어요.** 2번 영역에 (미구현)으로 넣었어요.
6. **status 주기는 코드상 2.0 s예요** (`JR/main.py` `status_loop`).
7. `RobotState.EMPTYING`, 서버 오류 코드 `pick_failed_repeatedly`·`low_battery`는 정의만 있고 로봇이 쓰지 않아요.
8. `lidar_watchdog`는 `LAUNCH`에 들어 있지 않고 따로 실행되고 있어요.
