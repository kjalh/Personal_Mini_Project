#!/usr/bin/env bash
set -eo pipefail

source /opt/ros/humble/setup.bash
source "$HOME/ros2_ws/install/setup.bash"
exec ros2 launch kinematics kinematics_node.launch.py
