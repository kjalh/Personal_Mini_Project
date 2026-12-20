#!/usr/bin/env bash
# Jetson A/B 스위치: Slot B (jubjub_client_v2 + yolo11s 4Hz) 활성화
set -euo pipefail

BACKUP_DIR="$HOME/hurwan_ws/scripts/backup_v1_20261211"
mkdir -p "$BACKUP_DIR"
for f in start_client.sh navigation.sh start_lidar_watchdog.sh; do
  if [ -f "$HOME/hurwan_ws/scripts/$f" ] && [ ! -f "$BACKUP_DIR/$f" ]; then
    cp "$HOME/hurwan_ws/scripts/$f" "$BACKUP_DIR/$f"
  fi
  cp "$HOME/jubjub_client_v2/scripts/$f" "$HOME/hurwan_ws/scripts/$f"
  chmod +x "$HOME/hurwan_ws/scripts/$f"
done

ENV_FILE="$HOME/.config/jubjub/robot.env"
if [ ! -f "${ENV_FILE}.bak_20261211" ]; then
  cp "$ENV_FILE" "${ENV_FILE}.bak_20261211"
fi

grep -vE '^export (JUBJUB_WS|JUBJUB_MODEL_PATH|JUBJUB_DETECTOR_HZ)=' "$ENV_FILE" > "${ENV_FILE}.tmp" || true
cat >> "${ENV_FILE}.tmp" <<'EOF'
export JUBJUB_WS="/home/ubuntu/jubjub_client_v2"
export JUBJUB_MODEL_PATH="/home/ubuntu/hurwan_ws/models/compose_v1_yolo11s_best.engine"
export JUBJUB_DETECTOR_HZ="4.0"
EOF
mv "${ENV_FILE}.tmp" "$ENV_FILE"

sudo -n systemctl start start_app_node.service
sleep 5
sudo -n systemctl restart jubjub_navigation.service jubjub_lidar_watchdog.service jubjub_kinematics.service jubjub_client.service
sleep 12

echo "=== SERVICES ==="
systemctl is-active start_app_node jubjub_navigation jubjub_lidar_watchdog jubjub_kinematics jubjub_client
echo "=== MEM & DISK ==="
free -h
df -h /
