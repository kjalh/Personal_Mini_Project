# YOLO11s compose-v1 baseline

YOLO11n compose-v1 기준 실험과 동일한 데이터 분할, 640px 입력, 100 epoch,
patience 20, batch 16, seed 0을 사용합니다. 시작 가중치만 YOLO11s로 바꿉니다.

프로젝트 루트에서 실행:

```powershell
.\.venv\Scripts\python.exe experiments\yolo_11s__compose-v1__compose-baseline_s0\train.py
```

결과는 이 폴더의 `runs/train/`(학습 곡선과 `weights/best.pt`),
`runs/eval/`(최고 모델 재평가 그림), `runs/summary.json`에 저장됩니다.
`train-output.log`는 실행 콘솔 기록입니다. W&B 업로드는 하지 않습니다.
