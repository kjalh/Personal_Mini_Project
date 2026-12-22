# JetRover 자율 수거 로봇

[줍줍 홈](../README.md) · [문서 목록](../docs/README.md)

JetRover Mecanum의 Jetson Orin Nano에서 ROS 2 Humble로 주행, 물체 추적, 집기, 복귀와 분리배출을 제어합니다. [연결 시뮬레이터](simulator/README.md)는 서버 통신만 확인할 때 사용합니다.

## 패키지와 장치

| 구성 | 입력과 출력 | 구현 |
|---|---|---|
| 센서 | 2D LiDAR, 배터리, 카메라, 지도와 차체 사이의 좌표 변환 | [robot_inputs.py](src/jubjub_robot/jubjub_robot/robot_inputs.py) |
| 위치 추정과 주행 | AMCL 위치와 Nav2 경로, TEB 제어, 금지구역 | [navigator.py](src/jubjub_robot/jubjub_robot/navigator.py) · [설정](src/jubjub_robot/config/) |
| 비전 | RGB-D 영상 → 탐지 상자 → 추적 대상과 집기 후보 | [탐지](src/jubjub_robot/jubjub_robot/trash_detector.py) · [추적](src/jubjub_robot/jubjub_robot/trash_tracker.py) |
| 로봇팔 | 집기 지점과 그리퍼 상태 → 물체 이동과 수납 | [집기 지점](src/jubjub_robot/jubjub_robot/grasp_surface.py) · [실행](src/jubjub_robot/jubjub_robot/pick_executor.py) |
| 순찰 | 서버 명령 → 지점 이동 → 수거 → 복귀 | [관리자](src/jubjub_robot/jubjub_robot/jubjub_manager.py) · [서버 연결](src/jubjub_robot/jubjub_robot/server_adapter.py) |

[메시지와 서비스 정의](src/hurwan_robot_interfaces/)는 탐지·추적 결과 및 근거리 깊이 재측정에 사용합니다. [실행 파일](src/jubjub_robot/launch/)에서 노드의 시작 설정을 확인할 수 있습니다.

## 탐지에서 수납까지

같은 물체가 여러 프레임에 나타나면 추적 결과를 이용해 접근 후보를 정합니다. 차체가 멈춘 뒤 가까이서 다시 관찰하고 RGB 윤곽과 깊이로 집을 지점을 추정합니다. 이 때문에 탐지 화면에 상자가 표시된 시점과 실제 수거 시점은 다를 수 있습니다. [집기 지점 설계 기록](../docs/design/grasp-surface-evolution.md)에 투명 용기를 다룬 과정이 있습니다.

## 복귀 후 분리배출

| 인식 클래스 | 차체 바구니 | 배출 상자 마커 |
|---|---|---|
| plastic · can | 왼쪽 | ArUco ID 0 |
| general · glass | 오른쪽 | ArUco ID 3 |

[배출 제어](src/jubjub_robot/jubjub_robot/bin_sorter.py)는 두 마커의 상대 위치로 중앙과 방향을 추정합니다. 차체 이동 후 새로 관측한 좌표에서 박스 안쪽 투하점을 찾고 [팔 경로](src/jubjub_robot/jubjub_robot/bin_clearance.py)를 검사합니다. 양쪽 모두 닿으면 한 자리에서 차례로 배출합니다. 거리가 맞지 않으면 조건에 따라 다시 접근하며 배출하지 못한 수량은 남겨 둡니다.

[순찰 #676 재현](src/jubjub_robot/test/test_center676.py)에서는 마지막 관측값 기준 전방 약 2.5 cm, 오른쪽 약 9.9 cm, 우회전 약 5.3°로 한 번 정렬했습니다. 이후 두 배출 사이 차체 이동은 0회였습니다. 이 값은 특정 관측값을 사용한 모의 결과입니다. 현장에 고정값으로 적용하지 않습니다.

## 워크스페이스와 서비스

[서비스 설정](service/)과 [셸 스크립트](scripts/)는 PC 보관본입니다. 설치 대상의 홈 경로, 장치 설정과 모델 파일을 먼저 대조하세요.

| 서비스 | 진입점 | 용도 |
|---|---|---|
| [start_app_node](service/start_app_node.service) | [추가 설정](service/start_app_node.service.d/10-jubjub.conf) · [prepare_jubjub.sh](scripts/prepare_jubjub.sh) | 장치 초기화와 실행 준비 |
| [jubjub_navigation](service/jubjub_navigation.service) | [before_app.sh](scripts/before_app.sh) → [navigation.sh](scripts/navigation.sh) | 주행 노드 |
| [jubjub_kinematics](service/jubjub_kinematics.service) | [start_kinematics.sh](scripts/start_kinematics.sh) | 팔 기구학 서비스 |
| [jubjub_lidar_watchdog](service/jubjub_lidar_watchdog.service) | [start_lidar_watchdog.sh](scripts/start_lidar_watchdog.sh) | LiDAR 상태 감시 |
| [jubjub_client](service/jubjub_client.service) | [start_client.sh](scripts/start_client.sh) | 탐지와 서버 연결 |

기본 구성은 저장소의 `robot/src/`를 `~/jubjub_client_v2/src/`로, 실행 스크립트를 `~/hurwan_ws/scripts/`로 배치합니다. JetRover의 기본 ROS 작업 공간과 장치 드라이버가 준비된 환경에서 빌드합니다.

```bash
source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash
cd ~/jubjub_client_v2
colcon build --packages-select hurwan_robot_interfaces jubjub_robot
source install/setup.bash
```

`~/.config/jubjub/robot.env`에 `ROBOT_SERVER_URL`, `ROBOT_ID`, `ROBOT_TOKEN`을 설정합니다. `JUBJUB_WS`와 `JUBJUB_MODEL_PATH`는 실제 설치 위치를 사용합니다. `JUBJUB_DETECTOR_HZ`의 스크립트 기본값은 4 Hz입니다. 이 값은 탐지 주기 설정입니다.

직접 투하 모드는 같은 파일에서 켜고, 상자 크기(m)는 마커가 붙은 면을 정면으로 보고 잰 값을 넣습니다. 아래 크기는 기본값이라 같은 상자면 생략해도 됩니다.

```bash
export JUBJUB_DIRECT_DROP=1
export JUBJUB_BOX_WIDTH_M=0.25
export JUBJUB_BOX_DEPTH_M=0.14
export JUBJUB_BOX_HEIGHT_M=0.11
```

PC에서 로봇으로 코드를 보낼 때는 저장소 루트의 PowerShell에서 아래를 실행합니다. 기본은 비교만 하고, `-Apply`는 백업 후 설치하며 빌드에 실패하면 이전 코드로 되돌립니다. `-Rollback`은 직전 백업으로 복구합니다.

```powershell
powershell -ExecutionPolicy Bypass -File robot\scripts\deploy_robot.ps1
```

## 시험과 문제 확인

실기 없이도 저장소 루트에서 아래 일부 테스트를 PowerShell로 실행할 수 있습니다. Python 의존성은 [패키지 정의](src/jubjub_robot/package.xml)를 참고하세요.

```powershell
$env:PYTHONPATH = "$PWD\robot\src\jubjub_robot"
cd robot\src\jubjub_robot\test
python -m unittest test_bin_sorter test_v2_collection_pipeline test_server_protocol test_grasp_surface test_patrol_recovery test_reconnect test_patrol_goal test_motion_stop
```


Center676의 전체 PC 회귀 시험 533개는 별도 ROS 모의 환경에서 실행했습니다. 위 명령은 일부 모듈만 선택합니다.

- **마커 확인** — ROS 환경을 불러온 Jetson에서 `python3 -m jubjub_robot.bin_sorter --passive`로 현재 카메라 자세에서 관찰합니다.
- **연결 확인** — `systemctl status jubjub_client`와 `journalctl -u jubjub_client -n 80`으로 서비스 상태와 WebSocket 인증 결과를 따로 확인합니다.
- **배출 미완료** — 마커 관측, 거리, 팔 경로와 남은 바구니 수량을 순서대로 대조합니다. 관련 [현장 기록](../docs/design/2026-12-14-field-failures.md)을 참고합니다.

## 시뮬레이션 참고 자료 (JetRover)
- [시뮬레이션 이미지 폴더](https://drive.google.com/drive/folders/1tD5CuBKmY62W7dzyX23-HC1CpBzeYZwH)
- [시뮬레이션 테스트 패키지](https://drive.google.com/drive/folders/1SsiugYT111TLhzDmZMGeMNDNiohCqvq-)
- [jetrover_description.zip (URDF 모델)](https://drive.google.com/file/d/14EeY2gpbnWMhvyH23gg_6Mt7WwMQ7z8W/view)
- [robot_gazebo.zip (Gazebo 실행 패키지)](https://drive.google.com/file/d/1bjLgUojN2e67r5vVVvaZZsZFOKaSANN6/view)
- [hiwonder_moveit_config.zip (MoveIt 설정)](https://drive.google.com/file/d/1RGCtEEE9xZ9NZWYiWJ4UIOY3Jldd7UFM/view)
