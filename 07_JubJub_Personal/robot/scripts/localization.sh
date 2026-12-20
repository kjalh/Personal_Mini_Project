#!/usr/bin/env bash

CONTAINER=jubjub_localization_container
MAP_DIR="$HOME/jubjub-maps"
NAV_DIR="$HOME/ros2_ws/src/navigation"
PARAMS="$NAV_DIR/config/nav2_params.yaml"

case "$1" in
  container)
    exec ros2 run rclcpp_components component_container_isolated \
      --ros-args -r __node:="$CONTAINER"
    ;;

  load)
    MAP_NAME="${2:-room_03}"

    exec ros2 launch "$NAV_DIR/launch/include/localization.launch.py" \
      container_name:="$CONTAINER" \
      map:="$MAP_DIR/$MAP_NAME/map.yaml" \
      params_file:="$PARAMS" \
      namespace:=/ \
      use_namespace:=false \
      use_sim_time:=false \
      autostart:=true
    ;;

  nav)
    exec ros2 launch "$NAV_DIR/launch/include/navigation_base.launch.py" \
      container_name:="$CONTAINER" \
      params_file:="$PARAMS" \
      namespace:=/ \
      use_namespace:=false \
      use_sim_time:=false \
      use_teb:=true \
      autostart:=true
    ;;

  check)
    echo "=== Components ==="
    ros2 component list

    echo "=== Lifecycle ==="
    for node in $(ros2 lifecycle nodes); do
      echo "$node"
      ros2 lifecycle get "$node"
    done

    echo "=== Map ==="
    ros2 topic info /map -v

    echo "=== Actions ==="
    ros2 action list -t

    echo "=== Robot Pose ==="
    exec ros2 run tf2_ros tf2_echo map base_footprint
    ;;

  *)
    echo "Usage: $0 {container|load|nav|check} [map_name]"
    ;;
esac
