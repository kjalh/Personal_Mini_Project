#!/usr/bin/env bash
# 로봇 Ubuntu에서 실행: bash robot-test.sh build|check|map|save|view
# 이미 작동하는 라이다·오도메트리·조이스틱에 붙이며, 구동부를 다시 켜지 않는다.
set -eo pipefail

PACKAGE_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
WORKSPACE="${JUBJUB_WS:-$HOME/jubjub_mapping_ws}"
ROS_SETUP="${ROS_SETUP:-/opt/ros/humble/setup.bash}"
ROBOT_SETUP="${ROBOT_SETUP:-$HOME/ros2_ws/install/setup.bash}"
ACTION="${1:-help}"
if [[ $# -gt 0 ]]; then shift; fi

if [[ "$ACTION" == help || "$ACTION" == --help ]]; then
    cat <<'HELP'
사용법 (로봇의 Ubuntu 터미널):
  bash robot-test.sh build           전용 워크스페이스에 패키지 빌드
  bash robot-test.sh check           라이다 토픽 수신 확인
  bash robot-test.sh map             SLAM + RViz 실행 (Ctrl+C로 종료)
  bash robot-test.sh map rviz:=false  화면 없이 SLAM 실행
  bash robot-test.sh save room-01    현재 지도를 새 폴더에 저장
  bash robot-test.sh view room-01    저장한 지도를 다시 발행

저장 위치: ~/jubjub-maps/지도이름/{map.yaml,map.pgm,session.json}
save는 매핑을 켜 둔 상태에서 다른 터미널로 실행한다.
view는 매핑 종료 후 실행한다. 로봇 위치 추정이나 자율주행은 시작하지 않는다.
환경변수: ROS_SETUP, ROBOT_SETUP, JUBJUB_WS, SCAN_TOPIC, MAP_TOPIC,
          MAP_FRAME, ODOM_FRAME, BASE_FRAME, MAPS_DIR
HELP
    exit 0
fi

case "$ACTION" in build|check|map|save|view) ;; *)
    echo "알 수 없는 명령: $ACTION (bash robot-test.sh help)" >&2; exit 2 ;;
esac
[[ -f "$ROS_SETUP" ]] || {
    echo "ROS 환경 파일이 없습니다: $ROS_SETUP" >&2; exit 1;
}
source "$ROS_SETUP"
[[ ! -f "$ROBOT_SETUP" ]] || source "$ROBOT_SETUP"
[[ "${ROS_DISTRO:-}" == humble ]] || {
    echo "이 테스트 패키지는 ROS 2 Humble 기준입니다. 현재: ${ROS_DISTRO:-unknown}" >&2
    exit 1
}

if [[ "$ACTION" == build ]]; then
    command -v colcon >/dev/null || {
        echo 'colcon이 필요합니다: sudo apt install python3-colcon-common-extensions' >&2
        exit 1
    }
    for dependency in slam_toolbox nav2_map_server rviz2; do
        ros2 pkg prefix "$dependency" >/dev/null || {
            echo '필요 패키지: sudo apt install ros-humble-slam-toolbox ros-humble-nav2-map-server ros-humble-rviz2 python3-yaml' >&2
            exit 1
        }
    done
    python3 -c 'import yaml, setuptools' || {
        echo 'sudo apt install python3-yaml python3-setuptools' >&2; exit 1;
    }
    mkdir -p "$WORKSPACE"
    cd "$WORKSPACE"
    # 다른 제조사 예제는 빌드하지 않고 이 패키지만 빌드한다.
    colcon build --base-paths "$PACKAGE_DIR" --packages-select jubjub_mapping --symlink-install
    echo '빌드 완료. 압축을 푼 폴더를 유지하고 bash robot-test.sh map을 실행하세요.'
    exit 0
fi

[[ -f "$WORKSPACE/install/setup.bash" ]] || {
    echo '먼저 bash robot-test.sh build를 실행하세요.' >&2; exit 1;
}
source "$WORKSPACE/install/setup.bash"
SCAN_TOPIC="${SCAN_TOPIC:-/scan}"
MAP_TOPIC="${MAP_TOPIC:-/map}"
MAP_FRAME="${MAP_FRAME:-map}"
ODOM_FRAME="${ODOM_FRAME:-odom}"
BASE_FRAME="${BASE_FRAME:-base_footprint}"
MAPS_DIR="${MAPS_DIR:-$HOME/jubjub-maps}"

case "$ACTION" in
    check)
        echo "라이다 메시지 1개 대기 (최대 15초): $SCAN_TOPIC"
        timeout 15 ros2 topic echo "$SCAN_TOPIC" sensor_msgs/msg/LaserScan --once --field header || {
            echo '수신 실패: 기존 라이다 구동, 토픽 이름, ROS_DOMAIN_ID를 확인하세요.' >&2
            exit 1
        }
        echo "라이다 수신 확인. TF는 별도로 확인: ros2 run tf2_ros tf2_echo $ODOM_FRAME $BASE_FRAME"
        ;;
    map)
        echo '기존 라이다·오도메트리·조이스틱을 먼저 켜고, 다른 SLAM/AMCL은 종료하세요.'
        echo '지도 저장은 이 창을 켜 둔 채 다른 터미널에서 실행합니다.'
        exec ros2 launch jubjub_mapping indoor_mapping.launch.py \
            "scan_topic:=$SCAN_TOPIC" "map_topic:=$MAP_TOPIC" \
            "map_frame:=$MAP_FRAME" "odom_frame:=$ODOM_FRAME" "base_frame:=$BASE_FRAME" "$@"
        ;;
    save)
        if [[ $# -gt 0 ]]; then
            NAME="$1"; shift
            exec ros2 run jubjub_mapping save_map --output-dir "$MAPS_DIR" \
                --map-topic "$MAP_TOPIC" --name "$NAME" "$@"
        else
            exec ros2 run jubjub_mapping save_map --output-dir "$MAPS_DIR" --map-topic "$MAP_TOPIC"
        fi
        ;;
    view)
        NAME="${1:-}"
        [[ "$NAME" =~ ^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$ ]] || {
            echo '지도 이름을 지정하세요: bash robot-test.sh view room-01' >&2; exit 2;
        }
        YAML_FILE="$MAPS_DIR/$NAME/map.yaml"
        [[ -f "$YAML_FILE" && -f "$MAPS_DIR/$NAME/session.json" ]] || {
            echo "정상 저장된 지도를 찾을 수 없습니다: $YAML_FILE" >&2; exit 1;
        }
        echo '매핑은 종료해야 합니다. 이 창은 지도 발행 서버로 계속 실행됩니다.'
        echo '다른 터미널에서 로봇 ROS 환경을 source한 후 순서대로 실행하세요:'
        echo '  ros2 lifecycle set /map_server configure'
        echo '  ros2 lifecycle set /map_server activate'
        echo '  rviz2'
        echo "RViz: Fixed Frame=$MAP_FRAME, Map Topic=$MAP_TOPIC, Durability=Transient Local"
        exec ros2 run nav2_map_server map_server --ros-args \
            -p "yaml_filename:=$YAML_FILE" -p "frame_id:=$MAP_FRAME" -r "map:=$MAP_TOPIC"
        ;;
esac
