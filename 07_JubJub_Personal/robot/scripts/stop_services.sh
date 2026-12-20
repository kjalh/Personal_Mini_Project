#!/usr/bin/env bash
# JubJub 로봇 서비스 일괄 종료 스크립트 (client → lidar_watchdog → navigation/keepout → kinematics)
# 실행: bash ~/hurwan_ws/scripts/stop_services.sh   (또는 ~/jubjub_client_v2/scripts/stop_services.sh)
set -euo pipefail

SERVICES=(
  jubjub_client.service
  jubjub_lidar_watchdog.service
  jubjub_navigation.service
  jubjub_kinematics.service
)

echo "[1/3] systemd JubJub 서비스 종료 중..."
for svc in "${SERVICES[@]}"; do
  if systemctl is-active --quiet "$svc" 2>/dev/null; then
    echo "  - stopping $svc"
    sudo systemctl stop "$svc"
  else
    echo "  - already inactive: $svc"
  fi
done

echo "[2/3] 수동 실행된 keepout / nav2 / jubjub 잔여 프로세스 정리..."
# SIGINT로 정상 종료 유도 (하드웨어 bringup은 건드리지 않음)
PATTERNS=(
  "jubjub_robot.launch.py"
  "nav2_keepout.launch.py"
  "filter_mask_server"
  "costmap_filter_info_server"
  "lifecycle_manager_costmap_filters"
  "nav2_container"
  "jubjub_robot/lidar_watchdog"
)
for pat in "${PATTERNS[@]}"; do
  if pgrep -f "$pat" >/dev/null 2>&1; then
    echo "  - sending SIGINT to: $pat"
    pkill -INT -f "$pat" || true
  fi
done

# 활성 사용자 녹화 유닛이 있으면 함께 중지
USER_UNITS=$(systemctl --user list-units --state=active --no-legend --plain 'jubjub-*' 2>/dev/null | awk '{print $1}' || true)
if [ -n "$USER_UNITS" ]; then
  echo "  - stopping user recorder units: $USER_UNITS"
  systemctl --user stop $USER_UNITS || true
fi

sleep 1

echo "[3/3] 최종 상태 확인"
for svc in "${SERVICES[@]}"; do
  printf "  %-32s %s\n" "$svc" "$(systemctl is-active "$svc" 2>/dev/null || true)"
done
