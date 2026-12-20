"""Train YOLO11s on the same compose-v1 split and settings as the YOLO11n baseline."""

from pathlib import Path
import json

from ultralytics import YOLO


ROOT = Path(__file__).resolve().parents[2]
EXPERIMENT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "compose" / "data.yaml"
WEIGHTS = ROOT / "members" / "hur-wan" / "yolo11n-study" / "yolo11s.pt"
RUNS = EXPERIMENT / "runs"

TRAIN_ARGS = dict(
    data=str(DATA),
    epochs=100,
    patience=20,
    imgsz=640,
    batch=16,
    device=0,
    seed=0,
    project=str(RUNS),
    name="train",
    exist_ok=True,
)


def main() -> None:
    if not DATA.is_file() or not WEIGHTS.is_file():
        raise FileNotFoundError(f"Missing dataset or weights: {DATA}, {WEIGHTS}")

    model = YOLO(str(WEIGHTS))
    model.train(**TRAIN_ARGS)

    best = YOLO(str(RUNS / "train" / "weights" / "best.pt"))
    metrics = best.val(
        data=str(DATA), split="val", imgsz=640, device=0,
        project=str(RUNS), name="eval", exist_ok=True,
    )
    summary = {
        "model": "yolo11s",
        "dataset": "compose-v1",
        "seed": 0,
        "precision": float(metrics.box.mp),
        "recall": float(metrics.box.mr),
        "map50": float(metrics.box.map50),
        "map50_95": float(metrics.box.map),
        "per_class_map50_95": dict(zip(
            ("general", "plastic", "can", "glass"),
            (float(value) for value in metrics.box.maps),
        )),
    }
    (RUNS / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(summary, flush=True)


if __name__ == "__main__":
    main()
