"""01. ArUco 마커 생성 -> 가상 바닥 카메라 투영 -> 인식 + 3D 자세 추정 -> 마커 앞 N×M 배출 영역 투영 데모.

실행:
    python 01_aruco_generate_and_detect.py

생성 결과 (out/ 폴더):
    - out/markers/aruco_id0_general.png ~ aruco_id3_glass.png  (실제 출력용 마커 4종)
    - out/01_aruco_drop_zone_demo.png                          (가상 47° 하향 카메라 인식 + N×M 배출영역 시각화)
"""

from pathlib import Path
import math

import cv2
import numpy as np


# 1) 사용할 ArUco 사전 (4x4 격자, ID 0~49 — 칸이 커서 멀리서도 가장 잘 잡힘)
ARUCO_DICT = cv2.aruco.getPredefinedDictionary(cv2.aruco.DICT_4X4_50)

# 2) 마커 ID -> 쓰레기 재질 매핑
ID_TO_MATERIAL = {
    0: "general",
    1: "plastic",
    2: "can",
    3: "glass",
}

# 3) 실제 물리 크기 설정 (단위: m)
MARKER_SIZE_M = 0.10      # 바닥에 붙일 마커 한 변 = 10 cm
ZONE_WIDTH_M = 0.30       # 배출 영역 가로(N) = 30 cm
ZONE_DEPTH_M = 0.30       # 배출 영역 세로(M) = 30 cm
ZONE_GAP_M = 0.05         # 마커 뒤쪽(=배출 영역 앞쪽) 여유 간격 = 5 cm

OUT_DIR = Path(__file__).resolve().parent / "out"
MARKER_DIR = OUT_DIR / "markers"


def make_printable_markers() -> dict[int, np.ndarray]:
    """실제 무광 A4에 인쇄해 쓸 수 있는 ArUco 마커 PNG 4장을 생성한다."""
    MARKER_DIR.mkdir(parents=True, exist_ok=True)
    markers: dict[int, np.ndarray] = {}

    for marker_id, material in ID_TO_MATERIAL.items():
        # 검은 패턴 생성 (400x400 px)
        img = cv2.aruco.generateImageMarker(ARUCO_DICT, marker_id, 400)
        # 흰색 여백(Quiet Zone) 필수: 여백이 없으면 검정 테두리를 못 찾음
        bordered = cv2.copyMakeBorder(img, 50, 50, 50, 50, cv2.BORDER_CONSTANT, value=255)
        markers[marker_id] = bordered

        # 인쇄용 파일에는 하단에 작은 라벨 추가 (마커 테두리와 충분히 떨어뜨림)
        printable = cv2.copyMakeBorder(bordered, 0, 50, 0, 0, cv2.BORDER_CONSTANT, value=255)
        cv2.putText(
            printable,
            f"ID {marker_id} : {material} (print {int(MARKER_SIZE_M * 100)}x{int(MARKER_SIZE_M * 100)}cm)",
            (30, 535),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.75,
            (0,),
            2,
            cv2.LINE_AA,
        )
        cv2.imwrite(str(MARKER_DIR / f"aruco_id{marker_id}_{material}.png"), printable)
    return markers


def synthesize_robot_floor_view(markers: dict[int, np.ndarray]) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """JetRover 카메라(높이 ~24cm, 47° 하향)가 바닥의 마커 2장을 바라보는 가상 이미지를 합성한다.

    실제 로봇에서는 이 함수 대신 `/depth_cam/rgb/image_raw` 와 `/depth_cam/rgb/camera_info` 를 그대로 쓴다.
    """
    w, h = 1280, 720
    # 가상 카메라 내부 파라미터 (Orbbec Dabai RGB 1280x720 수준)
    fx = fy = 900.0
    cx, cy = w / 2.0, h / 2.0
    camera_matrix = np.array([[fx, 0, cx], [0, fy, cy], [0, 0, 1]], dtype=np.float64)
    dist_coeffs = np.zeros((5, 1), dtype=np.float64)

    # 가상 바닥 텍스처 (회색 타일 + 줄눈)
    floor_w, floor_h = 1200, 1200  # 1 px = 1 mm -> 1.2 m x 1.2 m 바닥 영역
    floor = np.full((floor_h, floor_w, 3), (175, 178, 180), dtype=np.uint8)
    for g in range(0, floor_w, 300):
        cv2.line(floor, (g, 0), (g, floor_h), (140, 143, 145), 2)
        cv2.line(floor, (0, g), (floor_w, g), (140, 143, 145), 2)

    # 바닥에 마커 2개 붙이기 (ID 0: 왼쪽 general, ID 1: 오른쪽 plastic)
    # 100mm 마커 + 12.5mm 여백 => 총 125mm(=125px)로 배치
    placements = [
        (0, (360, 820)),  # 왼쪽 바닥 (x=-0.24m)
        (1, (840, 820)),  # 오른쪽 바닥 (x=+0.24m)
    ]
    for marker_id, (mx, my) in placements:
        patch = cv2.resize(markers[marker_id], (125, 125), interpolation=cv2.INTER_AREA)
        patch_bgr = cv2.cvtColor(patch, cv2.COLOR_GRAY2BGR)
        x0, y0 = mx - 62, my - 62
        floor[y0 : y0 + 125, x0 : x0 + 125] = patch_bgr

    # 바닥 3D 평면(Z=0) -> 하향 카메라 영상으로 투영
    # 바닥 좌표계: X=오른쪽, Y=앞(로봇 진행방향), Z=위
    # 바닥 이미지 픽셀 (u, v) -> 월드 (X=(u-600)/1000, Y=(1200-v)/1000, Z=0)
    cam_pos = np.array([0.0, -0.18, 0.38], dtype=np.float64)  # 로봇 앞 카메라 위치
    pitch_deg = 36.0  # 아래로 36° 내려다봄
    rad = math.radians(pitch_deg)
    # 카메라 축: +Z=전방 시선, +X=오른쪽, +Y=아래
    z_cam = np.array([0.0, math.cos(rad), -math.sin(rad)])
    x_cam = np.array([1.0, 0.0, 0.0])
    y_cam = np.cross(z_cam, x_cam)
    R_world_to_cam = np.vstack([x_cam, y_cam, z_cam])
    t_world_to_cam = -R_world_to_cam @ cam_pos.reshape(3, 1)

    # 바닥 네 모서리 픽셀과 그에 대응하는 카메라 투영 픽셀로 호모그래피 계산
    src_floor_px = np.array([[0, 0], [floor_w, 0], [floor_w, floor_h], [0, floor_h]], dtype=np.float32)
    world_pts = np.array(
        [[(u - 600) / 1000.0, (1200 - v) / 1000.0, 0.0] for u, v in src_floor_px],
        dtype=np.float64,
    )
    rvec_w, _ = cv2.Rodrigues(R_world_to_cam)
    dst_cam_px, _ = cv2.projectPoints(world_pts, rvec_w, t_world_to_cam, camera_matrix, dist_coeffs)
    H = cv2.getPerspectiveTransform(src_floor_px, dst_cam_px.reshape(4, 2).astype(np.float32))
    scene = cv2.warpPerspective(floor, H, (w, h), borderValue=(220, 222, 226))
    return scene, camera_matrix, dist_coeffs


def detect_aruco_and_drop_zones(
    frame: np.ndarray,
    camera_matrix: np.ndarray,
    dist_coeffs: np.ndarray,
) -> tuple[np.ndarray, list[dict]]:
    """ArUco 마커를 찾고, solvePnP로 3D 자세를 구한 뒤 '마커 앞 N×M 배출 영역'을 계산·시각화한다."""
    vis = frame.copy()
    gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)

    # 1) ArUco 감지기 생성 및 검출 (OpenCV 4.7+ / 5.x 표준 API)
    params = cv2.aruco.DetectorParameters()
    detector = cv2.aruco.ArucoDetector(ARUCO_DICT, params)
    corners, ids, _rejected = detector.detectMarkers(gray)

    results = []
    if ids is None:
        return vis, results

    # 마커 자체 좌표계에서의 4 꼭짓점 (단위: m, 순서: 좌상 -> 우상 -> 우하 -> 좌하)
    half = MARKER_SIZE_M / 2.0
    marker_obj_pts = np.array(
        [
            [-half, +half, 0.0],  # Top-Left
            [+half, +half, 0.0],  # Top-Right
            [+half, -half, 0.0],  # Bottom-Right
            [-half, -half, 0.0],  # Bottom-Left
        ],
        dtype=np.float64,
    )

    # 마커 앞(+Y 방향) N×M 배출 영역의 4 꼭짓점 + 중심점 (마커 좌표계 기준)
    # 마커 상단 테두리(y = +half)에서 ZONE_GAP_M 만큼 더 앞쪽에 영역을 배치
    y_near = half + ZONE_GAP_M
    y_far = y_near + ZONE_DEPTH_M
    x_half = ZONE_WIDTH_M / 2.0
    zone_pts_3d = np.array(
        [
            [-x_half, y_near, 0.0],
            [+x_half, y_near, 0.0],
            [+x_half, y_far, 0.0],
            [-x_half, y_far, 0.0],
            [0.0, (y_near + y_far) / 2.0, 0.0],  # 배출 영역 중심점 (drop_center)
        ],
        dtype=np.float64,
    )

    for corner, raw_id in zip(corners, ids.flatten()):
        marker_id = int(raw_id)
        material = ID_TO_MATERIAL.get(marker_id, f"unknown({marker_id})")
        img_pts = corner.reshape(4, 2).astype(np.float64)

        # 2) 핵심: 2D 픽셀 4점 + 실제 10cm 크기 -> 카메라 기준 3D 회전(rvec) & 위치(tvec)
        ok, rvec, tvec = cv2.solvePnP(
            marker_obj_pts,
            img_pts,
            camera_matrix,
            dist_coeffs,
            flags=cv2.SOLVEPNP_IPPE_SQUARE,
        )
        if not ok:
            continue

        # 3) 마커 좌표계의 배출 중심점을 카메라 3D 좌표계로 변환
        R_m2c, _ = cv2.Rodrigues(rvec)
        drop_center_marker = zone_pts_3d[4].reshape(3, 1)
        drop_center_cam = (R_m2c @ drop_center_marker + tvec).flatten()
        marker_dist_m = float(np.linalg.norm(tvec))
        drop_dist_m = float(np.linalg.norm(drop_center_cam))

        results.append(
            {
                "id": marker_id,
                "material": material,
                "marker_cam_xyz_m": tuple(round(float(v), 3) for v in tvec.flatten()),
                "drop_center_cam_xyz_m": tuple(round(float(v), 3) for v in drop_center_cam),
                "marker_dist_m": round(marker_dist_m, 3),
                "drop_dist_m": round(drop_dist_m, 3),
            }
        )

        # 4) 시각화: 마커 테두리, 3D 축(X=빨강, Y=초록, Z=파랑), 앞쪽 N×M 배출 영역 투영
        cv2.polylines(vis, [img_pts.astype(np.int32)], True, (255, 130, 40), 3)
        cv2.drawFrameAxes(vis, camera_matrix, dist_coeffs, rvec, tvec, 0.06, 2)

        proj_zone, _ = cv2.projectPoints(zone_pts_3d, rvec, tvec, camera_matrix, dist_coeffs)
        proj_zone = proj_zone.reshape(-1, 2).astype(np.int32)
        zone_poly = proj_zone[:4]
        zone_center_px = tuple(proj_zone[4])

        # 반투명 초록색으로 N×M 배출 영역 채우기
        overlay = vis.copy()
        cv2.fillPoly(overlay, [zone_poly], (70, 200, 120))
        cv2.addWeighted(overlay, 0.28, vis, 0.72, 0, vis)
        cv2.polylines(vis, [zone_poly], True, (30, 165, 85), 3)
        cv2.circle(vis, zone_center_px, 8, (0, 0, 240), -1)

        # 라벨 표시
        cv2.putText(
            vis,
            f"DROP ZONE [{material.upper()}]",
            (zone_center_px[0] - 115, zone_center_px[1] - 16),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.65,
            (15, 90, 40),
            2,
            cv2.LINE_AA,
        )
        cv2.putText(
            vis,
            f"ID={marker_id} | cam_d={marker_dist_m:.2f}m -> drop=({drop_center_cam[0]:+.2f},{drop_center_cam[2]:.2f}m)",
            (int(img_pts[3, 0]) - 65, int(img_pts[3, 1]) + 32),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.55,
            (30, 35, 65),
            2,
            cv2.LINE_AA,
        )

    return vis, results


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    markers = make_printable_markers()
    scene, camera_matrix, dist_coeffs = synthesize_robot_floor_view(markers)
    vis, results = detect_aruco_and_drop_zones(scene, camera_matrix, dist_coeffs)

    out_path = OUT_DIR / "01_aruco_drop_zone_demo.png"
    cv2.imwrite(str(out_path), vis)

    print("=== ArUco 인식 & N×M 배출 영역 계산 결과 ===")
    for r in results:
        print(
            f"  - ID={r['id']} ({r['material']:7s}) | "
            f"마커 3D(cam)={r['marker_cam_xyz_m']} (거리 {r['marker_dist_m']:.2f}m) -> "
            f"배출중심 3D(cam)={r['drop_center_cam_xyz_m']} (거리 {r['drop_dist_m']:.2f}m)"
        )
    print(f"\n저장 완료:")
    print(f"  - 데모 결과 이미지: {out_path}")
    print(f"  - 인쇄용 마커 4종 : {MARKER_DIR}")


if __name__ == "__main__":
    main()
