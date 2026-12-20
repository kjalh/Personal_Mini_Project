"""02. 일반 QR 코드 인식 원리(cv2.QRCodeDetector) + ArUco 비교 데모.

실행:
    python 02_qr_vs_aruco_detect.py

핵심 비교:
    - QR 코드: 3개의 '파인더 패턴(모서리 큰 사각형 ㅁ)'으로 방향과 꼭짓점을 찾은 뒤,
               격자 셀을 흑/백 비트로 읽어 문자열(예: 'JUBJUB:plastic')을 복원한다.
               (정보량은 많지만 셀이 잘아서 멀어지거나 기울면 인식이 빨리 끊김)
    - ArUco  : 검정 사각 테두리 + 4x4 큰 격자에서 숫자 ID만 읽는다.
               (로봇 위치 정렬·비스듬한 바닥 촬영에 훨씬 유리)
"""

from pathlib import Path
import time

import cv2
import numpy as np


OUT_DIR = Path(__file__).resolve().parent / "out"


def make_qr_image(payload: str, scale: int = 12, quiet_zone: int = 40) -> np.ndarray:
    """OpenCV 내장 QRCodeEncoder로 QR 이미지를 생성한다."""
    encoder = cv2.QRCodeEncoder.create()
    raw = encoder.encode(payload)  # 21x21 등 1셀=1px 원본
    scaled = cv2.resize(raw, (0, 0), fx=scale, fy=scale, interpolation=cv2.INTER_NEAREST)
    return cv2.copyMakeBorder(scaled, quiet_zone, quiet_zone, quiet_zone, quiet_zone, cv2.BORDER_CONSTANT, value=255)


def make_aruco_image(marker_id: int, size_px: int = 252, quiet_zone: int = 40) -> np.ndarray:
    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    raw = cv2.aruco.generateImageMarker(aruco_dict, marker_id, size_px)
    return cv2.copyMakeBorder(raw, quiet_zone, quiet_zone, quiet_zone, quiet_zone, cv2.BORDER_CONSTANT, value=255)


def tilt_and_blur(gray: np.ndarray, tilt_ratio: float = 0.22, blur_k: int = 3) -> np.ndarray:
    """로봇이 비스듬히 내려다보고 살짝 흔들린 카메라 조건을 흉내낸다."""
    h, w = gray.shape
    canvas = np.full((460, 460), 215, dtype=np.uint8)
    src = np.array([[0, 0], [w, 0], [w, h], [0, h]], dtype=np.float32)
    dx = w * tilt_ratio
    dst = np.array(
        [
            [80 + dx, 90],
            [80 + w - dx, 90],
            [80 + w, 90 + h * 0.72],
            [80, 90 + h * 0.72],
        ],
        dtype=np.float32,
    )
    H = cv2.getPerspectiveTransform(src, dst)
    warped = cv2.warpPerspective(gray, H, (460, 460), borderValue=215)
    if blur_k >= 3:
        warped = cv2.GaussianBlur(warped, (blur_k, blur_k), 0)
    return warped


def detect_qr_step_by_step(img_bgr: np.ndarray) -> tuple[str, np.ndarray | None, float]:
    """QR 인식 3단계(위치 탐지 -> 원근 보정 -> 비트 디코딩)를 실행하고 소요시간(ms)을 측정한다."""
    qr_detector = cv2.QRCodeDetector()
    t0 = time.perf_counter()
    # 내부 동작:
    #   1) 1:1:3:1:1 흑백 비율로 3개 파인더 패턴(좌상·우상·좌하 큰 네모) 위치 탐색
    #   2) 4개 꼭짓점(points) 계산
    #   3) 정사각형으로 원근 보정(straight_qrcode) 후 리드-솔로몬 오류정정으로 문자열 복원
    decoded_text, points, _straight_qr = qr_detector.detectAndDecode(img_bgr)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    return decoded_text, points, elapsed_ms


def detect_aruco_step_by_step(img_bgr: np.ndarray) -> tuple[int | None, np.ndarray | None, float]:
    aruco_dict = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)
    detector = cv2.aruco.ArucoDetector(aruco_dict, cv2.aruco.DetectorParameters())
    gray = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2GRAY)
    t0 = time.perf_counter()
    corners, ids, _ = detector.detectMarkers(gray)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    if ids is None:
        return None, None, elapsed_ms
    return int(ids.flatten()[0]), corners[0], elapsed_ms


def make_comparison_row(
    qr_gray: np.ndarray,
    aruco_gray: np.ndarray,
    *,
    tag: str,
    tilt_ratio: float,
    blur_k: int,
) -> tuple[np.ndarray, str, int | None, float, float]:
    qr_scene = cv2.cvtColor(tilt_and_blur(qr_gray, tilt_ratio=tilt_ratio, blur_k=blur_k), cv2.COLOR_GRAY2BGR)
    aruco_scene = cv2.cvtColor(tilt_and_blur(aruco_gray, tilt_ratio=tilt_ratio, blur_k=blur_k), cv2.COLOR_GRAY2BGR)

    qr_text, qr_pts, qr_ms = detect_qr_step_by_step(qr_scene)
    aruco_id, aruco_pts, aruco_ms = detect_aruco_step_by_step(aruco_scene)

    if qr_pts is not None:
        pts = qr_pts.reshape(4, 2).astype(np.int32)
        cv2.polylines(qr_scene, [pts], True, (0, 170, 60), 3)
        for idx, (x, y) in enumerate(pts):
            cv2.circle(qr_scene, (int(x), int(y)), 5, (0, 0, 255), -1)
            cv2.putText(qr_scene, f"P{idx}", (int(x) + 6, int(y) - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 220), 2)
    cv2.putText(
        qr_scene,
        f"[{tag}] QR: '{qr_text or 'FAILED'}' ({qr_ms:.1f}ms)",
        (14, 36),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        (20, 110, 40) if qr_text else (20, 40, 180),
        2,
        cv2.LINE_AA,
    )

    if aruco_pts is not None:
        pts = aruco_pts.reshape(4, 2).astype(np.int32)
        cv2.polylines(aruco_scene, [pts], True, (255, 120, 30), 3)
        for idx, (x, y) in enumerate(pts):
            cv2.circle(aruco_scene, (int(x), int(y)), 5, (0, 0, 255), -1)
            cv2.putText(aruco_scene, f"P{idx}", (int(x) + 6, int(y) - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 220), 2)
    cv2.putText(
        aruco_scene,
        f"[{tag}] ArUco: ID={aruco_id} ({aruco_ms:.1f}ms)",
        (14, 36),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.64,
        (20, 110, 50) if aruco_id is not None else (20, 40, 180),
        2,
        cv2.LINE_AA,
    )
    return np.hstack([qr_scene, aruco_scene]), qr_text, aruco_id, qr_ms, aruco_ms


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    qr_gray = make_qr_image("JUBJUB:plastic")
    aruco_gray = make_aruco_image(marker_id=1)

    row_clean, qr1, ar1, qms1, ams1 = make_comparison_row(
        qr_gray, aruco_gray, tag="FRONT", tilt_ratio=0.0, blur_k=0
    )
    row_tilt, qr2, ar2, qms2, ams2 = make_comparison_row(
        qr_gray, aruco_gray, tag="TILT+BLUR", tilt_ratio=0.20, blur_k=3
    )

    combined = np.vstack([row_clean, row_tilt])
    out_path = OUT_DIR / "02_qr_vs_aruco_compare.png"
    cv2.imwrite(str(out_path), combined)

    print("=== QR vs ArUco 비교 결과 ===")
    print(f"  [정면]        QR={qr1!r} ({qms1:.2f}ms) | ArUco=ID {ar1} ({ams1:.2f}ms)")
    print(f"  [기울기+블러] QR={qr2!r} ({qms2:.2f}ms) | ArUco=ID {ar2} ({ams2:.2f}ms)")
    print(f"  - 비교 이미지 저장: {out_path}")


if __name__ == "__main__":
    main()
