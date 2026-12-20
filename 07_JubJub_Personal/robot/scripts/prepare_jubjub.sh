#!/usr/bin/env bash
set -euo pipefail

# start_app_node uses Type=simple: wait for its demo children, not just its launch PID.
names=(hand_trajectory ar_app line_following object_tracking hand_gesture joystick_control)
for _ in {1..60}; do
    ready=true
    for name in "${names[@]}"; do
        if ! pgrep -f "/${name}( |$)" >/dev/null; then
            ready=false
            break
        fi
    done
    if "$ready"; then break; fi
    sleep 1
done
if ! "$ready"; then
    echo "Some demo apps did not start; cleaning up the ones present" >&2
fi
bash "$HOME/hurwan_ws/scripts/kill_demos.sh" --kill
for name in "${names[@]}"; do
    if pgrep -f "/${name}( |$)" >/dev/null; then
        echo "Demo still running: $name" >&2
        exit 1
    fi
done
