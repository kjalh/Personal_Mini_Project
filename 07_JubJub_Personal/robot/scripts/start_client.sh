#!/usr/bin/env bash
set -e

# 서버 연결 정보 및 A/B 슬롯 환경변수 로드
source "$HOME/.config/jubjub/robot.env"

: "${ROBOT_SERVER_URL:?ROBOT_SERVER_URL is missing}"
: "${ROBOT_ID:?ROBOT_ID is missing}"
: "${ROBOT_TOKEN:?ROBOT_TOKEN is missing}"

JUBJUB_WS="${JUBJUB_WS:-$HOME/jubjub_client_v2}"
JUBJUB_MODEL_PATH="${JUBJUB_MODEL_PATH:-$HOME/hurwan_ws/models/compose_v1_yolo11s_best.engine}"
JUBJUB_DETECTOR_HZ="${JUBJUB_DETECTOR_HZ:-4.0}"
JUBJUB_SERVER_DEBUG="${JUBJUB_SERVER_DEBUG:-true}"

source /opt/ros/humble/setup.bash
source "$HOME/ros2_ws/install/setup.bash"
source "$JUBJUB_WS/install/setup.bash"

exec ros2 launch jubjub_robot jubjub_robot.launch.py \
  model_path:="$JUBJUB_MODEL_PATH" \
  max_hz:="$JUBJUB_DETECTOR_HZ" \
  start_client:=true \
  debug:=true \
  server_debug:="$JUBJUB_SERVER_DEBUG" \
  log_file:="$JUBJUB_WS/logs/jubjub.log" \
  log_level:=DEBUG
