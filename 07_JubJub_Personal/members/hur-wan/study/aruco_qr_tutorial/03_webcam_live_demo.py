"""03. 웹캠(또는 사진 파일)으로 ArUco + 배출 영역(N×M)을 실시간 확인하는 데모.

사용법:
    1) 먼저 `python 01_aruco_generate_and_detect.py` 실행해서 out/markers/ 에 마커 PNG 생성
    2) 스마트폰 화면에 마커 PNG를 띄우거나 A4에 인쇄
    3) 웹캠 실시간 테스트:
           python 03_webcam_live_demo.py
       (웹캠이 없을 때 저장 이미지로 테스트):
           python 03_webcam_live_demo.py --image out/01_aruco_drop_zone_demo.png

종료: 창에서 'q' 또는 ESC 키
"""

import argparse
from pathlib import Path
import importlib.util

import cv2
import numpy as np


def load_demo_module():
    path = Path(__file__).resolve().parent / "01_aruco_generate_and_detect.py"
    spec = importlib.util.spec_from_file_location("aruco_demo_01", path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def approx_camera_matrix(width: int, height: int) -> tuple[np.ndarray, np.ndarray]:
    """캘리브레이션 없는 일반 웹캠용 근사 내부 파라미터 (실제 로봇은 /camera_info 사용)."""
    f = float(max(width, height)) * 0.9
    K = np.array([[f, 0.0, width / 2.0], [0.0, f, height / 2.0], [0.0, 0.0, 1.0]], dtype=np.float64)
    return K, np.zeros((5, 1), dtype=np.float64)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--camera", type=int, default=0, help="웹캠 인덱스 (기본 0)")
    parser.add_argument("--image", type=str, default="", help="웹캠 대신 테스트할 이미지 경로")
    args = parser.parse_args()

    demo = load_demo_module()

    if args.image:
        frame = cv2.imread(args.image)
        if frame is None:
            raise FileNotFoundError(f"이미지를 읽을 수 없습니다: {args.image}")
        K, D = approx_camera_matrix(frame.shape[1], frame.shape[0])
        vis, results = demo.detect_aruco_and_drop_zones(frame, K, D)
        print("인식 결과:", results)
        cv2.imshow("ArUco Drop Zone (Image Mode - press any key)", vis)
        cv2.waitKey(0)
        cv2.destroyAllWindows()
        return

    cap = cv2.VideoCapture(args.camera)
    if not cap.isOpened():
        raise RuntimeError(f"웹캠({args.camera})을 열 수 없습니다. --image 옵션으로 테스트해 보세요.")

    print("실시간 웹캠 시작! (종료: q 또는 ESC)")
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        K, D = approx_camera_matrix(frame.shape[1], frame.shape[0])
        vis, results = demo.detect_aruco_and_drop_zones(frame, K, D)
        cv2.putText(
            vis,
            f"Detected: {len(results)} | Press 'q' to quit",
            (16, 34),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (30, 35, 80),
            2,
            cv2.LINE_AA,
        )
        cv2.imshow("ArUco Live Drop Zone Demo", vis)
        key = cv2.waitKey(1) & 0xFF
        if key in (ord("q"), 27):
            break

    cap.release()
    cv2.destroyAllWindows()


if __name__ == "__main__":
    main()
