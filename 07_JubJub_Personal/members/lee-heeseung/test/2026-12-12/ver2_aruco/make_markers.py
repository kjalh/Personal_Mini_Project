"""분리수거 박스 부착용 ArUco 마커(네모 바둑판 스티커) 4장 PNG 생성기."""
from pathlib import Path                             # 파일·폴더 경로 다루는 도구
import cv2                                           # 이미지 생성·저장 도구(OpenCV)
import numpy as np                                   # 흰 배경 도화지 만들기용(NumPy)

# ===== 설정 =====
MARKERS = {0: "plastic", 1: "can", 2: "glass", 3: "general"}  # 마커 번호별 쓰레기 종류
MARKER_PX = 400                                      # 검은 마커 본체 픽셀 크기 (인쇄할 때 한 변 5cm로 출력)
MARGIN_PX = 100                                      # 바깥 흰 여백 (여백이 있어야 카메라가 잘 읽음)
OUT_DIR = Path(__file__).parent / "markers"          # 완성된 그림을 저장할 폴더
# ================

ar = cv2.aruco
dic = ar.getPredefinedDictionary(ar.DICT_4X4_50)     # 4x4 칸짜리 ArUco 마커 사전 불러오기
OUT_DIR.mkdir(exist_ok=True)                         # markers 폴더가 없으면 자동 생성

for mid, name in MARKERS.items():                    # 0번부터 3번까지 4장 순서대로 제작
    # OpenCV 버전에 맞춰 4x4 흑백 마커 무늬 생성
    tag = ar.generateImageMarker(dic, mid, MARKER_PX) if hasattr(ar, "generateImageMarker") else ar.drawMarker(dic, mid, MARKER_PX)
    # 여백 + 아래 글씨 공간까지 포함한 흰색(255) 도화지 준비
    canvas = np.full((MARKER_PX + MARGIN_PX * 2 + 60, MARKER_PX + MARGIN_PX * 2), 255, dtype=np.uint8)
    canvas[MARGIN_PX:MARGIN_PX + MARKER_PX, MARGIN_PX:MARGIN_PX + MARKER_PX] = tag  # 가운데에 마커 붙이기
    cv2.putText(canvas, f"ID {mid}: {name}", (MARGIN_PX, MARKER_PX + MARGIN_PX * 2 + 40),
                cv2.FONT_HERSHEY_SIMPLEX, 1.2, 0, 3, cv2.LINE_AA)                   # 흰 여백 바깥 아래에 번호·재질 글씨 쓰기
    out = OUT_DIR / f"{mid}_{name}.png"
    cv2.imwrite(str(out), canvas)                    # PNG 이미지 파일로 저장
    print("생성:", out)
