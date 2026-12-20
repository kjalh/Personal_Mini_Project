#!/usr/bin/env bash
set -e

if [ -f "$HOME/.config/jubjub/robot.env" ]; then
  source "$HOME/.config/jubjub/robot.env"
fi

JUBJUB_WS="${JUBJUB_WS:-$HOME/jubjub_client_v2}"

source /opt/ros/humble/setup.bash
source "$HOME/ros2_ws/install/setup.bash"
source "$JUBJUB_WS/install/setup.bash"

exec ros2 launch jubjub_robot nav2_keepout.launch.py "$@"
