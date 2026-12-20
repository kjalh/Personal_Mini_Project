# 작은 실내 SLAM 지도 만들기

JetRover 예제를 참고한 ROS 2 Humble용 패키지 `jubjub_mapping`이다.
이미 동작하는 라이다·오도메트리·TF·조이스틱에 SLAM만 붙인다.
로봇 드라이버, 조이스틱, 자율주행, 서버 연결은 실행하지 않는다.
`robot/JetRover` 원본은 변경하지 않는다. 주석을 단 학습용 사본은 날짜 폴더의 `annotated-examples`에 따로 보관한다.

로봇에 복사한 뒤 테스트하는 간단한 순서는 [robot-test-guide.md](robot-test-guide.md)를 참고한다.
`bash robot-test.sh build`, `bash robot-test.sh map`, `bash robot-test.sh save room-01`로 실행할 수 있다.

## 로봇 연결 없이 지금 확인하기

저장소 루트에서 실행한다. 이 명령은 ROS 없이 실행할 수 있으며 파일도 만들지 않는다.

```bash
python3 members/lee-heeseung/test/2026-11-18/jubjub-mapping/jubjub_mapping/save_map.py --name room-01 --dry-run
```

실제 지도는 나중에 라이다와 위치 데이터가 들어와야 만들어진다.
빈 지도나 가짜 지도를 실제 지도처럼 저장하지 않는다.

## 준비: 기존 로봇 워크스페이스 위에 빌드

아래는 **로봇 Ubuntu 터미널**에서 실행한다. 예시의 저장소 위치
`~/parkkeeper-jupjup`와 제조사 워크스페이스 `~/ros2_ws`는 실제 위치로 바꾼다.
ROS 배포판은 `echo $ROS_DISTRO`로 확인한다. 이 패키지는 저장소 예제와
Humble의 비 lifecycle `sync_slam_toolbox_node` 실행 방식을 기준으로 작성했다.
다른 배포판의 lifecycle 버전은 별도 확인이 필요하다.

```bash
source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash
mkdir -p ~/jubjub_mapping_ws
cd ~/jubjub_mapping_ws
colcon build --base-paths ~/parkkeeper-jupjup/members/lee-heeseung/test/2026-11-18/jubjub-mapping \
  --packages-select jubjub_mapping --symlink-install
source install/setup.bash
```

`slam_toolbox`, `nav2_map_server`, `rviz2`, `python3-yaml`이 필요하다.
제조사 환경에 없다면 Humble 기준 설치 명령은 다음과 같다.

```bash
sudo apt install ros-humble-slam-toolbox ros-humble-nav2-map-server \
  ros-humble-rviz2 python3-yaml
```

`JetRover` 전체를 colcon으로 검색하지 않는다. 이 저장소의 제조사 예제는
같은 이름의 `peripherals` 패키지가 기능별로 나뉘어 있어 통째로 빌드하면 충돌할 수 있다.

## 1. 기존 기본 구동 실행

평소 사용하던 라이다·오도메트리·조이스틱 구동을 실행한다.
매핑 또는 AMCL/자율주행이 이미 실행 중이면 먼저 종료한다.
`map → odom`을 여러 노드가 동시에 발행하지 않도록 한다.

기본 구동을 따로 실행할 방법이 필요하면, 로봇에 설치된 제조사 `slam` 패키지의
아래 launch를 사용할 수 있다. 이미 기본 구동 중이면 중복 실행하지 않는다.
이 launch는 팔 초기 자세·카메라·컨트롤러도 실행하므로 로봇 주변을 비워 둔다.

```bash
source ~/ros2_ws/install/setup.bash
ros2 launch "$(ros2 pkg prefix --share slam)/launch/include/robot.launch.py" \
  sim:=false use_joy:=true robot_name:=/ master_name:=/
```

위 명령은 로봇에 제조사 패키지와 해당 환경변수가 정상 설치됐다는 전제다.
`need_compile` 오류나 경로 오류가 나면 평소 제조사 실행 환경을 먼저 source한다.
새 패키지는 `need_compile`, `MASTER`, `HOST`나 `/home/ubuntu` 고정 경로에 의존하지 않는다.

기본 확인:

```bash
ros2 topic hz /scan
ros2 run tf2_ros tf2_echo odom base_footprint
```

라이다 토픽과 TF가 갱신되고 조이스틱 주행이 되면 다음 단계로 간다.
참고 예제의 이동 명령 토픽은 `/controller/cmd_vel`이다. 이 매핑 패키지는
이동 명령을 발행하지 않으므로 기존 조이스틱 제어를 그대로 쓴다.

## 2. 매핑 시작

다른 터미널에서 기존 환경과 새 패키지를 source한다.

```bash
source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash
source ~/jubjub_mapping_ws/install/setup.bash
ros2 launch jubjub_mapping indoor_mapping.launch.py
```

RViz의 Fixed Frame은 `map`, 지도는 `/map`, 라이다는 `/scan`이다.
먼저 작은 방 또는 복도 일부에서 천천히 외곽을 돌고 내부를 지난 뒤 출발점으로 돌아온다.
팔은 라이다를 가리지 않는 고정 자세로 두고 급회전·횡미끄러짐을 줄인다.
벽이 두 겹으로 보이면 더 넓게 돌기 전에 TF·오도메트리·시간을 확인한다.
실제 장비에서 지도가 갱신되고 벽과 스캔이 맞는지 확인한 뒤 저장한다.

화면 없는 실행:

```bash
ros2 launch jubjub_mapping indoor_mapping.launch.py rviz:=false
```

토픽·프레임이 다른 경우 모두 실제 값으로 지정할 수 있다.

```bash
ros2 launch jubjub_mapping indoor_mapping.launch.py \
  scan_topic:=/robot1/scan map_topic:=/robot1/map \
  map_frame:=robot1/map odom_frame:=robot1/odom base_frame:=robot1/base_footprint
```

사용자 정의 토픽·프레임을 쓰면 RViz의 Fixed Frame과 Map/LaserScan Topic도 같은 값으로 바꾼다.
센서 TF 트리 자체를 이 패키지가 만들거나 변경하지는 않는다.

## 3. 지도 저장

조이스틱을 놓고 로봇을 정지시킨 뒤, **매핑을 켜 둔 상태**로 다른 터미널에서 저장한다.
새 터미널에도 앞의 source 명령을 실행한다.

```bash
ros2 run jubjub_mapping save_map --name room-01
```

성공하면 기본 저장 위치는 다음과 같다.

```text
~/jubjub-maps/room-01/
├── map.yaml       지도 해상도·원점·이미지 경로
├── map.pgm        자율주행용 점유 격자 지도
└── session.json   파일 확인을 통과한 저장 기록 (UTC 시각)
```

`--name`을 생략하면 로컬 시각으로 `indoor-YYYYMMDD-HHMMSS` 이름을 만든다.
기존 이름은 덮어쓰지 않는다. 두 번째 시도는 `room-02`처럼 새 이름을 쓴다.
실패 시 종료 코드 1을 반환하고 부분 파일은 진단용으로 남기며 성공 기록은 만들지 않는다.
`session.json`은 저장 파일 생성 확인이며 지도 정합 품질을 보증하는 결과는 아니다.
YAML과 이미지는 같은 폴더로 함께 복사한다.

```bash
ros2 run jubjub_mapping save_map --name room-02 --output-dir ~/jubjub-maps \
  --map-topic /map --timeout 20
```

기본은 실시간 센서용이다. rosbag/Gazebo에서 `/clock`을 쓸 때만
launch에 `use_sim_time:=true`, 저장 명령에 `--use-sim-time`을 함께 지정한다.

## 4. 저장 지도 다시 불러보기

저장 성공 후 매핑 launch를 Ctrl+C로 종료한다. 새 터미널에서:

```bash
ros2 run nav2_map_server map_server --ros-args \
  -p yaml_filename:=$HOME/jubjub-maps/room-01/map.yaml
```

다른 터미널에서:

```bash
ros2 lifecycle set /map_server configure
ros2 lifecycle set /map_server activate
rviz2
```

RViz에서 Fixed Frame을 `map`으로 지정하고 Map 표시(`/map`, Transient Local)를 추가한다.
다시 불러온 지도가 원래 지도와 같은지 확인한다. 이 단계는 지도 파일 로딩 확인이고
로봇 위치 추정(AMCL)이나 자율주행은 다음 작업이다.

## 조정과 문제 해결

- 기본값은 5cm/cell, 지도 갱신 1초, 이동 10cm 또는 회전 0.2rad 후 스캔 처리다.
  `config/indoor.yaml`의 시작값이며 실제 장비에 맞춰 조정한다.
- `/map`이 안 나옴: `/scan` 수신, `odom → base_footprint → lidar_frame` TF,
  센서 시각과 `use_sim_time` 일치를 먼저 확인한다.
- 저장 시간 초과: 매핑을 종료하지 않았는지, `--map-topic`이 실제 지도 토픽인지 확인한다.
- 지도 겹침: 저속 주행, 바퀴 미끄러짐·오도메트리·라이다 설치 TF를 확인한다.
- 지도는 AMCL/Nav2용 이미지+YAML이다. SLAM을 이어서 편집할 pose graph는 별도 산출물이며
  이번 명령은 저장하지 않는다. 새로운 세션은 새 지도를 만든다.
- 로봇·ROS 없이 실행하는 테스트는 저장 실패·시간 초과·기존 지도 보호·파일 검증을 확인한다.
  실제 SLAM 정합과 RViz 실행은 로봇에서 확인해야 한다.

## 오프라인 테스트

Python과 PyYAML이 있는 환경에서 이 폴더로 이동한 뒤 실행한다.

```bash
python3 -m unittest discover -s tests -v
```

참고한 코드: `../../../../../robot/JetRover/08_자율주행_지도/slam/`의 launch·설정·map_save.py,
`../../../../../robot/JetRover/05_IMU_조이스틱/peripherals/launch/joystick_control.launch.py`.
원본의 고정 `map_01`·고정 경로·os.system 저장 대신, 명시적 출력 폴더와
반환 코드·시간 초과·출력 파일 검증을 사용한다.

공식 참고:
- https://github.com/SteveMacenski/slam_toolbox/tree/humble
- https://github.com/ros-navigation/navigation2/tree/humble/nav2_map_server
