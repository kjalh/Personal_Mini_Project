#!/usr/bin/env bash
# Jetson에서 YOLO11s best.pt -> FP16 TensorRT (.engine) 변환 + 속도 벤치마크
set -euo pipefail

PT_PATH="${1:-$HOME/hurwan_ws/models/compose_v1_yolo11s_best.pt}"
OUT_ENGINE="${2:-$HOME/hurwan_ws/models/compose_v1_yolo11s_best.engine}"

if [ ! -f "$PT_PATH" ]; then
  echo "ERROR: PT file not found: $PT_PATH" >&2
  exit 1
fi

echo "[1/2] Exporting FP16 TensorRT engine from $PT_PATH ..."
python3 - "$PT_PATH" "$OUT_ENGINE" <<'PY'
import shutil
import sys
import time
from pathlib import Path
import numpy as np
from ultralytics import YOLO

pt_path = Path(sys.argv[1])
out_engine = Path(sys.argv[2])

model = YOLO(str(pt_path))
exported = Path(model.export(format="engine", imgsz=640, half=True, device=0, workspace=0.5))
if exported.resolve() != out_engine.resolve():
    shutil.move(str(exported), str(out_engine))
print(f"Engine saved: {out_engine} ({out_engine.stat().st_size / (1024*1024):.1f} MiB)")

print("[2/2] Benchmarking 10 warm frames (640x480) ...")
trt = YOLO(str(out_engine), task="detect")
dummy = np.zeros((480, 640, 3), dtype=np.uint8)
for _ in range(3):
    trt.predict(dummy, imgsz=640, verbose=False)
times = []
for _ in range(10):
    t0 = time.perf_counter()
    trt.predict(dummy, imgsz=640, verbose=False)
    times.append((time.perf_counter() - t0) * 1000.0)
avg_ms = sum(times) / len(times)
print(f"Inference latency: avg={avg_ms:.1f} ms (max theoretical {1000.0/avg_ms:.1f} Hz)")
PY
