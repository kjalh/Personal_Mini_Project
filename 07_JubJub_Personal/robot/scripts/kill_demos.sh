#!/usr/bin/env bash
# Hiwonder 데모 노드 끄기
# 사용: ./kill_demos.sh         → 미리보기만 (읽기 전용)
#       ./kill_demos.sh --kill  → 실제 종료
# 되돌리기: sudo systemctl restart start_app_node
NAMES=(hand_trajectory ar_app line_following object_tracking hand_gesture joystick_control)

avail() { free -m | awk 'NR==2{print $7}'; }
check() {
  for name in "${NAMES[@]}"; do
    pids=$(pgrep -f "/${name}( |$)")
    if [ -n "$pids" ]; then echo "[실행중] $name: $pids"; else echo "[없음]   $name"; fi
  done
}

check
[ "$1" != "--kill" ] && exit 0

before=$(avail)
for name in "${NAMES[@]}"; do pkill -f "/${name}( |$)"; done
sleep 3
echo "--- 3초 뒤 재확인 (다시 살아났으면 respawn 설정)"
check
echo "available: ${before}MB -> $(avail)MB"
