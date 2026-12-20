# 쓰레기 탐지 모델 실험

[줍줍 홈](../README.md) · [문서 목록](../docs/README.md)

한 장의 이미지에서 쓰레기 위치와 품목을 찾는 모델을 비교합니다. [데이터 분할](../data/compose/README.md)과 [기록 규격](WANDB.md)을 먼저 확인하세요.

## YOLO11n 비교 결과

각 `run/results.csv`에서 **검증 mAP50–95가 가장 높았던 에포크**를 골랐습니다. 정밀도와 재현율도 그 행의 값이며 소수점 넷째 자리까지 표시했습니다.

| 학습 순서 | 에포크 | 정밀도 | 재현율 | mAP50 | mAP50–95 |
|---|---:|---:|---:|---:|---:|
| [TACO 단독](yolo_11n__taco-v2_only__compare__s0/run/results.csv) | 27 | 0.3581 | 0.4187 | 0.3503 | 0.2488 |
| [AIHub → TACO](yolo_11n__aihub_living-v1_to_taco-v2__compare__s0/run/results.csv) | 8 | 0.4107 | 0.3911 | 0.3536 | 0.2550 |

이 비교에서는 AIHub를 먼저 학습한 모델이 정밀도와 mAP에서 앞섰고 TACO 단독 모델의 재현율이 더 높았습니다. 현장 YOLO11s의 수거 성공률은 별도로 측정해야 합니다.

## 실험별 진입점

| 목적 | 학습 코드 |
|---|---|
| 초기 기준 실험 | [YOLO11n TACO](01_yolo_11n_baseline-s0/train.py) |
| 다른 탐지기 동작 확인 | [D-FINE-N](dfine-n__taco-v1__smoke__s0/train.py) · [배치 변경](dfine-n__taco-v1__smoke-b8-w2__s0/train.py) |
| 데이터별 특징 학습 | [AIHub](yolo_11n__aihub_living-v1__trash_feature_training__s0/train.py) · [TACO](yolo_11n__taco-v2__trash_feature_training__s1/train.py) |
| 학습 순서 비교 | [AIHub → TACO](yolo_11n__aihub_living-v1_to_taco-v2__compare__s0/train.py) · [TACO 단독](yolo_11n__taco-v2_only__compare__s0/train.py) |
| 통합 데이터 비교 | [YOLO11n](yolo_11n__compose-v1__compose-baseline_s0/train.py) · [YOLO11s](yolo_11s__compose-v1__compose-baseline_s0/README.md) |

## YOLO11s 재현

[실험 설정](yolo_11s__compose-v1__compose-baseline_s0/train.py)은 입력 크기 640, 최대 100 epoch, batch 16, patience 20, seed 0을 사용합니다. [원본 이미지와 라벨](../data/README.md)을 준비한 뒤 저장소 루트에서 실행합니다.

```bash
python experiments/yolo_11s__compose-v1__compose-baseline_s0/train.py
```

모델 가중치와 `runs.zip`은 별도로 관리합니다. Jetson용 엔진은 [변환 스크립트](../robot/scripts/export_yolo11s_engine.sh)와 [클라이언트 설정](../robot/scripts/start_client.sh)을 확인하세요.

## 기존 실험 실행과 시각화

명령은 해당 실험 폴더에서 실행합니다. `train.py`는 학습을 실행하고, `visualize.py`는 시드로 고른 이미지의 정답과 예측을 PNG 그리드 한 장으로 저장합니다.

### 학습

- 일반 YOLO 실험: `python train.py`
- AIHub → TACO 비교 실험: `python train.py --stage aihub` 다음 `python train.py --stage taco`
- D-FINE 실험: `python train.py` (원래 실험 설정으로 새 `run/`에 저장)
- 초기 YOLO 기준 실험: `python train.py --dataset 원본/data.yaml` (원본 60클래스 데이터셋 필요)

### 시각화

- YOLO 비교 실험: `python visualize.py --model taco --dataset taco --split test --seed 1 --count 8`
- D-FINE 실험: `python visualize.py --dataset taco --split val --seed 1`

YOLO의 `--dataset`에는 `aihub`, `taco`, 또는 `data.yaml` 경로를 넣습니다. D-FINE에서 다른 COCO 데이터셋을 쓰려면 `--dataset annotations.json --images 이미지폴더`를 지정합니다. 같은 이름의 출력 파일은 덮어쓰지 않습니다.

> [W&B 실험 사이트 확인](https://forge.coreweave.com/wandb/hurwan0629-something/jupjup?nw=nwuserhurwan0629)
