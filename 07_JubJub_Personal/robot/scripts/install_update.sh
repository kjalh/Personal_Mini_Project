#!/usr/bin/env bash
# 로봇에서 실행: PC가 보낸 소스를 비교(check)하거나 백업 후 설치(apply)하고, 이전 상태로 되돌린다(rollback).
# PC에서는 robot/scripts/deploy_robot.ps1 이 이 파일을 보내고 실행한다.
set -euo pipefail

MODE="${1:-check}"
WS="${JUBJUB_WS:-$HOME/jubjub_client_v2}"
INCOMING="$HOME/jubjub_update"
BACKUPS="$HOME/jubjub_backups"
PACKAGES=(hurwan_robot_interfaces jubjub_robot)

[ -d "$WS/src" ] || { echo "작업 공간이 없습니다: $WS/src"; exit 1; }

# Windows checkouts may carry CRLF. Install the same LF files the repository stores.
if [ -d "$INCOMING/src" ] && [ "$MODE" != rollback ]; then
  find "$INCOMING/src" -type f -exec sed -i 's/\r$//' {} +
fi

restore() {
  local from="$1"
  [ -n "$from" ] && [ -d "$from/src" ] && [ -d "$from/install" ] || { echo "백업이 올바르지 않습니다: $from"; return 1; }
  rm -rf "$WS/src" "$WS/install" "$WS/build"
  cp -a "$from/src" "$WS/src"
  cp -a "$from/install" "$WS/install"
  echo "이전 코드로 되돌렸습니다: $from"
}

case "$MODE" in
  check)
    echo "== 로봇의 코드와 새 코드의 차이 (아무것도 바꾸지 않음) =="
    for pkg in "${PACKAGES[@]}"; do
      diff -rq -x __pycache__ -x .pytest_cache "$WS/src/$pkg" "$INCOMING/src/$pkg" || true
    done
    tar -C "$WS" --exclude __pycache__ -czf "$HOME/jubjub_current.tar.gz" src
    echo "== 끝. 'Only in $WS' 로 나온 파일은 로봇에만 있어서 설치하면 빠집니다(백업에는 남음) =="
    ;;
  apply)
    for pkg in "${PACKAGES[@]}"; do
      [ -f "$INCOMING/src/$pkg/package.xml" ] || { echo "받은 소스가 불완전합니다: $pkg"; exit 1; }
    done
    [ -d "$WS/install" ] || { echo "되돌릴 설치본이 없습니다: $WS/install"; exit 1; }
    backup="$BACKUPS/$(date +%Y%m%d-%H%M%S)"
    mkdir -p "$backup"
    cp -a "$WS/src" "$WS/install" "$backup/"
    echo "백업: $backup"
    sudo systemctl stop jubjub_client
    # `if ( ... )` would ignore set -e inside, so a failed build would look successful.
    set +e
    (
      set -e
      for pkg in "${PACKAGES[@]}"; do
        rm -rf "$WS/src/$pkg" "$WS/build/$pkg" "$WS/install/$pkg"
        cp -a "$INCOMING/src/$pkg" "$WS/src/$pkg"
      done
      set +u  # ROS setup files read unset variables
      source /opt/ros/humble/setup.bash
      source "$HOME/ros2_ws/install/setup.bash"
      cd "$WS"
      colcon build --packages-select "${PACKAGES[@]}"
      source "$WS/install/setup.bash"
      python3 -c "import jubjub_robot.main, jubjub_robot.trash_detector, jubjub_robot.trash_tracker"
    )
    built=$?
    set -e
    if [ "$built" -eq 0 ]; then
      sudo systemctl start jubjub_client
      echo "설치 완료. jubjub_client를 다시 시작했습니다."
    else
      echo "빌드나 불러오기에 실패했습니다."
      restore "$backup"
      sudo systemctl start jubjub_client
      exit 1
    fi
    ;;
  rollback)
    last="$(ls -1d "$BACKUPS"/*/ 2>/dev/null | tail -n 1 || true)"
    [ -n "$last" ] || { echo "백업이 없습니다."; exit 1; }
    sudo systemctl stop jubjub_client
    restore "${last%/}"
    sudo systemctl start jubjub_client
    ;;
  *) echo "Usage: $0 {check|apply|rollback}"; exit 2 ;;
esac
