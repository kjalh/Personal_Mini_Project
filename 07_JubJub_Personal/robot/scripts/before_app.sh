#!/usr/bin/env bash

set -e

source /opt/ros/humble/setup.bash
source ~/ros2_ws/install/setup.bash

bash "$HOME/hurwan_ws/scripts/kill_demos.sh" --kill

exec bash "$HOME/hurwan_ws/scripts/navigation.sh"

