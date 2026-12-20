# ArUco & QR 코드 인식 튜토리얼 (JUBJUB 분리배출 영역 정렬용)

`OpenCV`만으로 추가 모델/학습 없이 **마커 인식 → 3D 거리·방향 계산(`solvePnP`) → 마커 앞 N×M 배출 영역 계산**까지 바로 실행해 볼 수 있는 실습 폴더입니다.

## 파일 구성

| 파일 | 설명 |
|---|---|
| `01_aruco_generate_and_detect.py` | ArUco 마커 4종(`general/plastic/can/glass`) 생성 + 42° 하향 가상 바닥 카메라에서 인식 · 3D 자세 추정 · 앞쪽 `30×30 cm` 배출 영역 투영 데모 |
| `02_qr_vs_aruco_detect.py` | 일반 QR 코드(`cv2.QRCodeDetector`)의 인식 원리와 ArUco를 동일한 기울기·블러 조건에서 비교 |
| `03_webcam_live_demo.py` | PC 웹캠(또는 저장 이미지)에 스마트폰/A4 마커를 비춰 실시간으로 3D 축 + 배출 영역 확인 |

## 실행 방법

```powershell
cd c:\LANG_CHAIN_2026\final-project\parkkeeper-jupjup\members\hur-wan\study\aruco_qr_tutorial

# 1) 마커 4장 생성 + 가상 로봇 카메라 배출 영역 데모 실행
python 01_aruco_generate_and_detect.py

# 2) QR vs ArUco 비교 데모 실행
python 02_qr_vs_aruco_detect.py

# 3) 웹캠으로 스마트폰에 띄운 out/markers/aruco_id1_plastic.png 비춰보기
python 03_webcam_live_demo.py
```

## QR 코드 vs ArUco는 어떻게 인식할까?

1. **QR 코드 (`cv2.QRCodeDetector`)**
   - 모서리 3곳의 **파인더 패턴(흑:백:흑:백:흑 = 1:1:3:1:1 비율의 큰 네모)**을 찾아 위치와 방향을 잡습니다.
   - 4꼭짓점을 정사각형으로 편 뒤(원근 보정) 격자 비트를 읽고 리드-솔로몬 오류정정으로 문자열(`"JUBJUB:plastic"`)을 복원합니다.
   - 정보량은 많지만 작은 칸(21×21 이상)이 촘촘해 **멀리서·비스듬히 찍거나 조명이 번지면** 쉽게 실패합니다.
2. **ArUco (`cv2.aruco.ArucoDetector` + `cv2.solvePnP`)**
   - 굵은 검정 테두리 사각형을 찾고 내부 `4×4` 큰 칸만 읽어 숫자 ID(`0~49`)와 방향을 판독합니다.
   - `solvePnP(실제 마커 10cm 4점, 카메라 픽셀 4점, camera_info)` 한 번으로 **카메라 기준 3D 위치 `(x, y, z)`와 회전각**을 구합니다.
   - 마커 좌표계 앞쪽(`+Y`)으로 오프셋을 주면 **쓰레기에 가려지지 않는 마커 앞 `N×M` 영역 중심**을 바로 계산할 수 있습니다.
