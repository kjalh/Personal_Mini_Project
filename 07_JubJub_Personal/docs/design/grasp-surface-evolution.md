# `grasp_surface` 파지점·파지각 추정 파이프라인 진화 및 시행착오 정리

> **대상 독자**: 팀원 공유·발표 자료·인수인계 참고용  
> **관련 패키지**: `robot/src/jubjub_robot/` (`grasp_surface.py`, `depth_calibration.py`, `trash_detector.py`, `collection_geometry.py`, `pick_executor.py`)  
> **작성 기준일**: 2026-12-14 (`hurwan0629` 브랜치)

---

## 1. 문제 배경: 왜 YOLO `bbox` 중심만으로는 집기 실패가 잦았는가?

초기 수거 흐름은 YOLO가 탐지한 2D `bbox` 중심점의 깊이(Depth)를 3D 좌표로 역투영해 집게를 중립 각도(`0°`)로 내리는 방식이었습니다. 하지만 실제 로봇(JetRover 5-DOF 팔 + 2지 집게, 최대 벌림 폭 약 `10 cm`) 현장 테스트에서 다음 네 가지 문제가 반복됐습니다.

1. **파지 각도 불일치**: 대각선으로 누운 플라스틱 컵이나 직사각 트레이를 중립 각도로 접근하면 집게가 긴 축 방향을 밀쳐 굴려버립니다.
2. **투명 물체 IR 깊이 결측**: Orbbec RGB-D 카메라의 적외선(IR) 깊이 센서는 투명 플라스틱 컵·비닐·유리 표면에서 반사/투과가 일어나 **검은 구멍(`0`, 결측)** 이 생깁니다.
3. **고정 파지 높이의 한계**: 바닥 기준 고정 높이(`1 cm` → `3 cm`)로 내리면, 서 있는 컵이나 두꺼운 용기의 상단 테두리를 짓누르거나 반대로 납작한 쓰레기를 헛집습니다.
4. **Jetson 온보드 연산 제약**: 순찰 중 실시간 4 Hz 탐지 루프를 유지해야 하므로, 무거운 3D 세그멘테이션이나 매 프레임 단안 깊이 모델 추론은 불가능했습니다.

---

## 2. 단계별 시행착오 및 해결 과정 (Timeline)

### Stage 1. 센서 Depth + YOLO `bbox` + 바닥 평면 피팅 + SVD 단면 탐색 (`2026-12-08`)
- **아이디어**: `bbox` 바깥 테두리 픽셀로 경사진 카메라 기준 **바닥 평면**을 반복 최소제곱(IRLS, 3회)으로 추정한 뒤, 바닥보다 `0.8 cm` 이상 솟아오른(`raised`) 최대 연결 영역만 분리합니다.
- **단면 선택**: 분리된 3D 점군에 **SVD(주성분 분석)** 를 적용해 물체의 긴 축(`axes[0]`)과 짧은 축(`axes[1]`)을 구하고, 긴 축을 따라 9개 단면(15%~85% 구간)을 잘라 집게 허용 폭(`4~10 cm`) 안에서 가장 안정적인 폭(`9 cm` 근접 + 점 수 최대)의 중심점과 집게 방향을 선택했습니다.
- **한계**: 불투명 물체(구긴 종이, 캔 등)에서는 잘 동작했지만, **투명 플라스틱 컵**에서는 IR 깊이 값이 비어 `grasp_depth_sparse` / `grasp_raised_area_small`로 탈락했습니다.

### Stage 2. 단안 깊이 모델(`Depth Anything V2`) 도입 + Huber 선형 보정 (`2026-12-08`)
- **아이디어**: IR 결측 구멍을 메우기 위해 경량 ONNX 모델(`indoor_small.onnx`, 입력 `448×252`, CPU 2스레드)을 **수거 직전 정지 관측(서비스 요청 시에만 on-demand)** 으로 실행하도록 설계했습니다. (주행 중 4 Hz 루프 부하 0)
- **단위 보정(`depth_calibration.py`)**: 단안 모델 출력은 상대 깊이(scale/shift 미정)이므로, 동일 프레임의 유효한 Orbbec IR 픽셀(8×8 격자 샘플, 최소 64개 앵커)에 대해 **Huber loss 선형 회귀(`scale * pred + offset`)** 를 수행해 미터(`m`) 단위로 정렬한 뒤, 센서가 유효한 픽셀은 실측값을 유지하고 결측 구멍만 모델값으로 채우는 `merged = np.where(measured_valid, measured, aligned)` 방식을 구축했습니다.
- **한계**:
  1. 초기 보정 오차 컷이 `3.0 cm`로 빡빡해 투명 컵·반사 바닥 장면에서 보정 자체가 거절되는 경우가 잦았습니다.
  2. 보정이 실패하거나, 모델 깊이가 컵을 충분히 튀어나오게 복원하지 못하면 여전히 집게 각도 산출이 실패해 `0°` 중립 파지로 떨어졌습니다.

### Stage 3. RGB 윤곽선 폴백 추가: Lab 색차 + CLAHE Sobel 엣지 + `cv2.minAreaRect` (`2026-12-11`, `r3`)
- **아이디어**: Depth 기반 SVD 단면 탐색이 실패할 때, **같은 `choose_grasp()` 호출 안에서 즉시 RGB 윤곽선 기반으로 폴백** 하도록 2단 구조(`_choose_grasp_from_depth` → `_choose_grasp_from_rgb`)를 도입했습니다.
- **전경 추출 결합**:
  - **Lab 색차(`d_lab > 1.3`)**: `bbox` 바깥 테두리 바닥의 Lab 중앙값·MAD 대비 색/밝기 차이를 계산해 불투명·유색 쓰레기 분리.
  - **CLAHE + Sobel 기울기(`grad > grad_thr`)**: `CLAHE(clipLimit=2.5, tileGridSize=(4,4))`로 국소 대비를 증폭한 뒤 Sobel 엣지를 추출해 **투명 컵의 얇은 테두리와 굴절 윤곽**까지 검출.
  - 모폴로지 연산(Close `9×9` → Open `3×3`) + 연결 영역 필터링으로 잡음 제거.
- **짧은 폭 파지 정렬**: 추출된 전경 점군에 `cv2.minAreaRect()`를 씌워 **짧은 변 방향(`short_vec`)** 을 집게 양날이 물어야 하는 방향(jaw pinch axis)으로 삼고, 중심부 깊이(`z_center`)로 3D 카메라 좌표와 실제 폭(`m`)을 역투영합니다.
- **현장 안전 가드 2종**:
  - **커버리지 가드(`coverage < 0.35`)**: 서 있는 투명 컵에서 상단 림 하이라이트 조각만 검출돼 엉뚱한 구석을 집는 현상을 막기 위해, 회전 사각형 면적이 `bbox`의 35% 미만이면 `bbox` 전체 중심·축으로 안전 복귀.
  - **물리 폭 가드(`2.5 ~ 10.5 cm`)**: 집게 최대 벌림 폭을 초과하는 넓은 트레이 등은 무리하게 쥐지 않도록 거부.
- **보정 실패 이중 안전망(`trash_detector.py`)**: `Depth Anything V2` 보정이 예외로 실패해도 `except` 블록에서 센서 실측 Depth + RGB 폴백만으로 파지 계획을 이어갈 수 있도록 연결했습니다.

### Stage 4. 현장 로그(#155~#158) 기반 임계값 튜닝 및 핵심 모순 버그 수정 (`2026-12-11`, `r4` / `r6` / `r8`)
실기 순찰 테스트에서 발견된 세 가지 구체적 문제를 순차 해결했습니다.

1. **기본 파지 높이 상향 (`r4`, `c77ca5c9c`)**: 바닥 `1 cm`로 찍던 기본 높이가 컵 옆면을 눌러 튕겨내는 문제를 확인해 `3 cm`로 상향.
2. **보정 오차 컷 및 높이 상한 완화 (`r6`, `ada1851e6`)**:
   - `depth_calibration.py`: 중앙 오차 허용치를 `3.0 cm → 5.0 cm`로 완화 (Patrol #158 투명 컵 실측 오차 `2.72~2.83 cm` 안정 통과).
   - `grasp_surface.py`: `raised` 물체 높이 상한을 `12 cm → 16 cm`로 상향 (세워진 키 큰 컵이 상한 초과로 잘리는 현상 방지).
3. **보정 모델 깊이 거부 모순 수정 (`r8`, `357355206`)**:
   - **원인**: `merged` 깊이맵으로 투명 컵의 3D 형상을 어렵게 복원해 놓고, 직후 `observed = measured_valid[yy, xx]; if observed.sum() < 8: return None` 코드가 **원본 IR 픽셀 수만 다시 검사**해 모델 복원 결과를 스스로 버리고 있었습니다.
   - **수정**: 원본 IR 픽셀이 8개 이상이면 센서 실측 픽셀을 우선 쓰고, 투명 물체처럼 IR 구멍이 뚫린 경우(`observed.sum() < 8`)에는 보정된 연결 영역 점군 전체(`use_points`)를 그대로 SVD 단면 계산에 활용하도록 수정했습니다.

### Stage 5. 3D 표면 높이(`p.z`) 기반 동적 파지 높이 및 들어올림 여유 확보 (`2026-12-11` ~ `12-14`, `r8` / `4239ba12d`)
- **동적 `grasp_z` (`collection_geometry.py` `compute_grasp_heights`)**:
  - `grasp_surface`가 측정한 물체 표면 높이 `p.z`(`base_footprint` 기준)를 `pick_executor.py`에 직접 연결했습니다.
  - 공식:
    - $\text{grasp\_z} = \text{clip}(p_z - 0.015,\; 0.025,\; 0.065)\;\text{m}$ (표면보다 `1.5 cm` 아래 몸통을 잡되, 바닥 충돌 방지 하한 `2.5 cm` ~ 과도 상승 상한 `6.5 cm`)
    - $\text{hover\_z} = \max(0.135,\; \text{grasp\_z} + 0.105)\;\text{m}$ (`4239ba12d`에서 기존 대비 `+5 cm` 상향해 들어올릴 때 주변 장애물·컵 걸림 방지)
- **손목 서보(Servo #5) 각도 변환 (`pick_executor.py`)**:
  - 카메라 기준 파지 축(`grasp_axis_camera`)을 TF로 `base_footprint` 평면에 투영한 뒤, 팔이 뻗는 방위각(`arm_bearing = atan2(p.y, p.x)`)과 비교해 집게 날이 물체 짧은 폭을 수직으로 감싸도록 5번 서보 펄스를 계산합니다.

---

## 3. 현재 파지 파이프라인 전체 구조

```mermaid
flowchart TD
    IN["정지 관측 프레임 입력<br/>RGB + Orbbec IR Depth + YOLO bbox"] --> CAL{"Depth Anything V2<br/>indoor_small.onnx + Huber 보정<br/>(median err <= 5.0 cm)"}

    CAL -- "성공" --> MERGE["merged = IR 실측 우선 + 결측부 모델 보정"]
    CAL -- "실패 (예외 폴백)" --> RAW["measured = IR 실측만 사용"]

    MERGE --> D1["1차: _choose_grasp_from_depth<br/>바닥 평면 IRLS 피팅 -> raised (0.8~16 cm)<br/>-> SVD 9-단면 폭 4~10 cm 탐색"]
    RAW --> D1

    D1 -- "성공" --> OUT["3D 파지점 + 짧은 폭 축 + 폭(m)"]
    D1 -- "실패 (투명/깊이 희박)" --> R1["2차: _choose_grasp_from_rgb<br/>Lab 바닥 색차 + CLAHE Sobel 엣지<br/>-> minAreaRect 짧은 축 추출<br/>(coverage >= 35%, width 2.5~10.5 cm)"]

    R1 -- "성공" --> OUT
    R1 -- "실패" --> FB["pick_executor 기본 중심·중립각 폴백"]

    OUT --> EXEC["pick_executor.py<br/>TF 변환(base_footprint) -> Servo #5 손목 정렬<br/>-> compute_grasp_heights(p.z) 동적 hover_z / grasp_z -> IK 수거"]
```

---

## 4. 주요 파라미터 요약표

| 모듈 | 항목 | 현재 값 | 설정 이유 |
|---|---|---|---|
| `depth_calibration.py` | 격자 샘플 / 최소 앵커 | `8×8` stride, `>= 64` | Jetson CPU 부담 최소화 + 안정 회귀 |
| `depth_calibration.py` | 회귀 손실 / 허용 오차 | Huber(`f_scale=1 cm`), `<= 5.0 cm` | 투명 컵·반사 바닥(`2.7~2.8 cm`) 안정 통과 |
| `grasp_surface.py` (Depth) | 물체 높이 필터 (`raised`) | `0.8 cm ~ 16.0 cm` | 바닥 잡음 배제 + 서 있는 큰 컵 포함 |
| `grasp_surface.py` (Depth) | 허용 파지 폭 / 선호 폭 | `4.0 ~ 10.0 cm` (`9.0 cm` 선호) | 2지 집게 최대 벌림 폭 내 안정 파지 |
| `grasp_surface.py` (RGB) | Lab 색차 / CLAHE 엣지 | `d_lab > 1.3` \| `grad > p88*1.15+10` | 불투명 색차 + 투명 컵 림/벽면 동시 검출 |
| `grasp_surface.py` (RGB) | 커버리지 / 폭 가드 | `coverage >= 0.35`, `2.5 ~ 10.5 cm` | 림 하이라이트 오집기·초대형 트레이 방지 |
| `collection_geometry.py` | 동적 파지·호버 높이 | `grasp_z ∈ [2.5, 6.5] cm`, `hover_z >= 13.5 cm` | 물체 키에 맞춘 몸통 파지 + 여유 들어올림 |

---

## 5. 실측 검증 결과 요약

- **RGB + CLAHE `minAreaRect` 오프라인 12프레임 벤치마크** (실기 Patrol #155 및 12/10 수집 프레임):
  - **연산 속도**: 장당 **`2.3 ~ 9.3 ms`** (CPU 실시간 처리에 부담 없음).
  - **대각선/가로 누운 투명 컵**: 기존 중립 `0°` 밀침 케이스에서 허리 직각 각도(`118°`, `158°`, `90°`) 정확 정렬.
  - **IR 깊이 완전 실패(`0.00 m`, 유효 비율 `12%`) 유리/투명 컵**: RGB 윤곽선만으로 허리 가로 정렬 성공.
- **Patrol #158 투명 컵 `indoor_small.onnx` 보정 실측 비교**:
  - 서 있는 컵(`01:03`, `track=48`): 보정 중앙 오차 **`2.72 cm`** (`5.0 cm` 컷 통과), 추정 상단 높이 `5.8 cm`.
  - 누운 컵(`03:10`, `track=62`): 보정 중앙 오차 **`2.83 cm`**, 중앙 복원 높이 **`7.2 cm`** (로봇 로그 `grasp_surface z = 7.0 cm`와 거의 일치).
- **Patrol #162 ~ #305 실기 수거 및 단위 테스트**:
  - `test_grasp_surface.py` 8종(Depth 단면, 좁은 물체 거부, 기울어진 투명 컵 RGB 폴백, 넓은 트레이 거부, 5 cm 보정 컷, IR 결측 + 보정 깊이 허용, `compute_grasp_heights`) 포함 로봇 전체 단위 테스트 통과.

---

## 6. GitHub 참고 링크 및 확인 시 참고사항

### 6-1. 핵심 소스 파일 (`hurwan0629` 브랜치)
- **파지점·파지각 추정 (Depth SVD + RGB Lab/CLAHE `minAreaRect`)**:  
  [`robot/src/jubjub_robot/jubjub_robot/grasp_surface.py`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/grasp_surface.py)
  - Depth 바닥 평면 피팅 + SVD 9-단면 탐색: [`#L7-L82`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/grasp_surface.py#L7-L82)
  - RGB Lab 색차 + CLAHE Sobel + `minAreaRect` 폴백: [`#L85-L216`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/grasp_surface.py#L85-L216)
  - 통합 진입점 `choose_grasp()`: [`#L219-L231`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/grasp_surface.py#L219-L231)
- **단안 깊이 Huber 선형 보정 (`calibrate_depth`)**:  
  [`robot/src/jubjub_robot/jubjub_robot/depth_calibration.py`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/depth_calibration.py)
- **`indoor_small.onnx` 추론 + 깊이 병합 + 파지 서비스 연결**:  
  [`robot/src/jubjub_robot/jubjub_robot/trash_detector.py#L220-L316`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/trash_detector.py#L220-L316)
- **동적 파지·호버 높이 계산 (`compute_grasp_heights`)**:  
  [`robot/src/jubjub_robot/jubjub_robot/collection_geometry.py`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/collection_geometry.py)
- **손목 서보 회전 정렬 및 IK 수거 실행**:  
  [`robot/src/jubjub_robot/jubjub_robot/pick_executor.py#L315-L385`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/jubjub_robot/pick_executor.py#L315-L385)
- **단위 테스트 (8개 시나리오 검증)**:  
  [`robot/src/jubjub_robot/test/test_grasp_surface.py`](https://github.com/hurwan0629/parkkeeper-jupjup/blob/hurwan0629/robot/src/jubjub_robot/test/test_grasp_surface.py)

### 6-2. 주요 변경 이력 커밋 링크
| 날짜 | 커밋 | 핵심 내용 | GitHub 반영 상태 |
|---|---|---|---|
| 2026-12-08 | [`7560cce5c`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/7560cce5c) | 초기 Depth SVD `grasp_surface.py`(79줄) + `depth_calibration.py` 도입 | 푸시 완료 |
| 2026-12-11 | [`04856908a`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/04856908a) | `jubjub_client_v2` 신설 + RGB Lab/CLAHE `minAreaRect` 폴백 추가 | 푸시 완료 |
| 2026-12-11 | [`c77ca5c9c`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/c77ca5c9c) | 바닥 기본 `grasp_z` `1 cm → 3 cm` 상향 | 푸시 완료 |
| 2026-12-11 | [`ada1851e6`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/ada1851e6) | 깊이 보정 오차 컷 `3 cm → 5 cm`, `raised` 상한 `12 cm → 16 cm` | 푸시 완료 |
| 2026-12-11 | [`357355206`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/357355206) | 보정 모델 깊이 거부 버그 수정 + `compute_grasp_heights(p.z)` 동적 높이 도입 | 푸시 완료 |
| 2026-12-14 | [`c8cf3459a`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/c8cf3459a) | `members/hur-wan/robot/jubjub_client_v2/` → 루트 `robot/` 승격(`git mv`) | 푸시 완료 |
| 2026-12-14 | [`4239ba12d`](https://github.com/hurwan0629/parkkeeper-jupjup/commit/4239ba12d) | `hover_z` `+5 cm` 상향(`max(0.135, grasp_z + 0.105)`) 및 집기 속도 튜닝 | **로컬 커밋 (푸시 후 활성화)** |

### 6-3. Git 링크 열람 시 참고사항
1. **브랜치 기준**: 위 파일 링크는 현재 개발 브랜치인 `hurwan0629` 기준입니다. 추후 `hurwan0629 → dev → main` PR 병합이 완료되면 URL의 `blob/hurwan0629/` 부분을 `blob/main/`으로 바꿔도 동일하게 열람할 수 있습니다.
2. **과거 커밋의 파일 경로 차이**: `c8cf3459a`(2026-12-14) 이전 커밋(`7560cce5c`~`357355206`)에서는 파일이 `members/hur-wan/robot/jubjub_client_v2/src/...` (초기에는 `jubjub_client/src/...`) 아래에 있었습니다. `git mv`로 이동했으므로 로컬에서 전체 수정 이력을 이어서 보려면 `--follow` 옵션을 사용하세요:
   ```bash
   git log --follow -p -- robot/src/jubjub_robot/jubjub_robot/grasp_surface.py
   ```
3. **미푸시 커밋 안내**: 작성 시점 기준 `origin/hurwan0629`는 `c8cf3459a`까지 반영되어 있습니다. `grasp_surface.py`와 `depth_calibration.py`는 원격과 100% 동일하지만, `collection_geometry.py`의 `hover_z +5 cm` 변경(`4239ba12d`)과 이 문서 파일은 `git push origin hurwan0629`를 실행한 뒤 GitHub에서 최신 내용이 반영됩니다.
4. **ONNX 모델 가중치 위치**: `indoor_small.onnx` 파일은 용량 문제로 Git 저장소에 포함하지 않고 Jetson 로컬 경로(`~/hurwan_ws/models/indoor_small.onnx`)에 배치해 사용합니다.
