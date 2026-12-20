#!/usr/bin/env bash
# Jetson A/B 스위치: Slot A (기존 jubjub_client + yolo11n 4Hz) 10초 원복
set -euo pipefail

ENV_FILE="$HOME/.config/jubjub/robot.env"
grep -vE '^export (JUBJUB_WS|JUBJUB_MODEL_PATH|JUBJUB_DETECTOR_HZ)=' "$ENV_FILE" > "${ENV_FILE}.tmp" || true
cat >> "${ENV_FILE}.tmp" <<'EOF'
export JUBJUB_WS="/home/ubuntu/jubjub_client"
export JUBJUB_MODEL_PATH="/home/ubuntu/hurwan_ws/models/compose_v1_best.engine"
export JUBJUB_DETECTOR_HZ="4.0"
EOF
mv "${ENV_FILE}.tmp" "$ENV_FILE"

sudo -n systemctl restart jubjub_navigation.service jubjub_lidar_watchdog.service jubjub_kinematics.service jubjub_client.service
sleep 10
systemctl is-active start_app_node jubjub_navigation jubjub_lidar_watchdog jubjub_kinematics jubjub_client
