"""Find a measured, graspable cross section using depth + RGB contour cues."""

import cv2
import numpy as np


def _choose_grasp_from_depth(depth_m, measured_valid, bbox, camera_matrix):
    """Depth-surface cross section (preferred for opaque objects with dense depth)."""
    x1, y1, x2, y2 = map(int, bbox)
    height, width = depth_m.shape
    margin = max(12, min(x2 - x1, y2 - y1) // 4)
    left, top = max(0, x1 - margin), max(0, y1 - margin)
    right, bottom = min(width, x2 + margin), min(height, y2 + margin)
    yy, xx = np.mgrid[top:bottom:2, left:right:2]
    z = depth_m[top:bottom:2, left:right:2]
    valid = np.isfinite(z) & (z > .15) & (z < 1.2)
    inside = (xx >= x1) & (xx < x2) & (yy >= y1) & (yy < y2)
    floor = valid & ~inside
    if floor.sum() < 60 or (valid & inside).sum() < 20:
        return None, f"grasp_depth_sparse floor={floor.sum()} object={(valid & inside).sum()}"

    # The floor depth changes across a downward-facing camera image.
    design = np.column_stack((xx[floor], yy[floor], np.ones(floor.sum())))
    samples = z[floor]
    for _ in range(3):
        plane = np.linalg.lstsq(design, samples, rcond=None)[0]
        inliers = np.abs(samples - design @ plane) < .012
        if inliers.sum() < 50:
            return None, f"grasp_floor_fit_sparse inliers={inliers.sum()}"
        design, samples = design[inliers], samples[inliers]
    floor_z = plane[0] * xx + plane[1] * yy + plane[2]
    raised = (inside & valid & ((floor_z - z) > .008)
              & ((floor_z - z) < .16)).astype(np.uint8)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(raised, connectivity=8)
    ranked = sorted(range(1, count), key=lambda i: stats[i, cv2.CC_STAT_AREA], reverse=True)
    if not ranked or stats[ranked[0], cv2.CC_STAT_AREA] < 20:
        area = stats[ranked[0], cv2.CC_STAT_AREA] if ranked else 0
        return None, f"grasp_raised_area_small area={area}"
    if len(ranked) > 1 and stats[ranked[1], cv2.CC_STAT_AREA] > .65 * stats[ranked[0], cv2.CC_STAT_AREA]:
        return None, (f"grasp_raised_area_fragmented first={stats[ranked[0], cv2.CC_STAT_AREA]} "
                      f"second={stats[ranked[1], cv2.CC_STAT_AREA]}")

    yy, xx, z = yy[labels == ranked[0]], xx[labels == ranked[0]], z[labels == ranked[0]]
    # Reconstructed depth is already calibrated against IR. A few measured
    # pixels on just one edge must not redefine the width of the whole object.
    observed = measured_valid[yy, xx].astype(bool)
    pixels = np.column_stack((xx, yy)).astype(np.float32)
    _, _, axes = np.linalg.svd(pixels - pixels.mean(axis=0), full_matrices=False)
    along, across = pixels @ axes[0], pixels @ axes[1]
    fx, fy, cx, cy = camera_matrix[0], camera_matrix[4], camera_matrix[2], camera_matrix[5]
    if fx <= 0 or fy <= 0:
        return None, f"grasp_camera_intrinsics_invalid fx={fx} fy={fy}"
    points = np.column_stack(((xx - cx) * z / fx, (yy - cy) * z / fy, z))
    span = np.percentile(along, 90) - np.percentile(along, 10)
    candidates = []
    widths = []
    mid = np.median(along)
    for center in np.linspace(*np.percentile(along, [15, 85]), 9):
        strip = np.abs(along - center) <= max(3, span / 18)
        if strip.sum() < 8:
            continue
        transverse = across[strip]
        lo, hi = np.percentile(transverse, [10, 90])
        # Both edges must belong to a continuous section. Never bridge a
        # background gap between two branches of a folded or U-shaped object.
        if np.diff(np.sort(transverse)).max() > max(5., .15 * (hi - lo)):
            continue
        center_px = axes[0] * center + axes[1] * (.5 * (lo + hi))
        # Project the two edges at the same longitudinal position. Using the
        # first pixel nearest each percentile can tilt the wrist on a diagonal.
        def edge(t):
            uv = axes[0] * center + axes[1] * t
            near = strip & (np.abs(across - t) <= max(2., (hi - lo) * .07))
            if not near.any():
                return None
            ir = near & observed
            depth = float(np.median(z[ir if ir.sum() >= 4 else near]))
            return np.array([(uv[0] - cx) * depth / fx, (uv[1] - cy) * depth / fy, depth])

        first, last = edge(lo), edge(hi)
        if first is None or last is None:
            continue
        axis = last - first
        section_width = float(np.linalg.norm(axis))
        widths.append(section_width)
        if not .04 <= section_width <= .10:
            continue
        indices = np.flatnonzero(strip)
        dist = np.linalg.norm(pixels[strip] - center_px, axis=1)
        if dist.min() > max(3., .10 * (hi - lo)):
            continue
        # Prefer a supported centre, away from end caps. Use the median
        # height near the centre so a single depth spike cannot set the lift.
        neighborhood = indices[dist <= max(4., .10 * (hi - lo))]
        point = np.median(points[neighborhood], axis=0)
        # Respect the same 60 mm lateral correction limit as RobotInputs.
        # A remote end of a fork is not a supported central pinch.
        box_center = np.array([.5 * (x1 + x2), .5 * (y1 + y2)])
        offset = point[2] * (center_px - box_center) / [fx, fy]
        if np.linalg.norm(offset) > .06:
            continue
        support = observed[strip].mean()
        score = abs(center - mid) / max(span, 1.) + .05 * (1. - support)
        candidates.append((score, -int(strip.sum()), point, axis / section_width, section_width))
    if not candidates:
        if not widths:
            return None, "grasp_strips_sparse measured_sections=0/9"
        return None, f"grasp_width_out_of_range min={min(widths):.3f} max={max(widths):.3f} allowed=0.04-0.10"
    _, _, point, axis, section_width = min(candidates, key=lambda item: item[:2])
    return (tuple(map(float, point)), tuple(map(float, axis)), section_width), None


def _choose_grasp_from_rgb(depth_m, bgr, bbox, camera_matrix):
    """RGB Lab-diff + CLAHE-gradient minAreaRect grasp estimator for transparent/sparse-depth targets."""
    if bgr is None or bgr.ndim != 3 or bgr.shape[:2] != depth_m.shape:
        return None, "grasp_rgb_unavailable"
    fx, fy, cx, cy = camera_matrix[0], camera_matrix[4], camera_matrix[2], camera_matrix[5]
    if fx <= 0 or fy <= 0:
        return None, f"grasp_camera_intrinsics_invalid fx={fx} fy={fy}"

    height, width = bgr.shape[:2]
    x1, y1, x2, y2 = map(int, bbox)
    x1, y1 = max(0, x1), max(0, y1)
    x2, y2 = min(width, x2), min(height, y2)
    bw, bh = x2 - x1, y2 - y1
    if bw < 8 or bh < 8:
        return None, "grasp_rgb_bbox_too_small"
    bbox_area = float(bw * bh)

    margin = max(14, min(bw, bh) // 4)
    left, top = max(0, x1 - margin), max(0, y1 - margin)
    right, bottom = min(width, x2 + margin), min(height, y2 + margin)
    patch = bgr[top:bottom, left:right]
    ph, pw = patch.shape[:2]
    ix1, iy1, ix2, iy2 = x1 - left, y1 - top, x2 - left, y2 - top

    inside = np.zeros((ph, pw), dtype=bool)
    inside[iy1:iy2, ix1:ix2] = True
    border = ~inside
    if border.sum() < 40:
        return None, "grasp_rgb_border_sparse"

    # 1. Color/lightness deviation from surrounding floor ring
    lab = cv2.cvtColor(patch, cv2.COLOR_BGR2LAB).astype(np.float32)
    border_lab = lab[border]
    floor_med = np.median(border_lab, axis=0)
    floor_mad = np.median(np.abs(border_lab - floor_med), axis=0) + 2.0
    d_lab = np.linalg.norm(
        (lab - floor_med) / np.maximum(floor_mad * 2.5, np.array([10.0, 5.0, 5.0], dtype=np.float32)),
        axis=2,
    )

    # 2. CLAHE-boosted gradient magnitude (detects faint walls/rims of transparent plastic cups)
    gray = cv2.cvtColor(patch, cv2.COLOR_BGR2GRAY)
    clahe = cv2.createCLAHE(clipLimit=2.5, tileGridSize=(4, 4)).apply(gray)
    blur = cv2.GaussianBlur(clahe, (3, 3), 0)
    gx = cv2.Sobel(blur, cv2.CV_32F, 1, 0, ksize=3)
    gy = cv2.Sobel(blur, cv2.CV_32F, 0, 1, ksize=3)
    grad = np.hypot(gx, gy)
    grad_thr = float(np.percentile(grad[border], 88)) * 1.15 + 10.0

    inner_mask = np.zeros((ph, pw), dtype=bool)
    pad = 2
    if bh > 2 * pad and bw > 2 * pad:
        inner_mask[iy1 + pad : iy2 - pad, ix1 + pad : ix2 - pad] = True
    else:
        inner_mask = inside

    fg_raw = (((d_lab > 1.3) | (grad > grad_thr)) & inner_mask).astype(np.uint8) * 255
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    fg = cv2.morphologyEx(fg_raw, cv2.MORPH_CLOSE, k_close)
    fg = cv2.morphologyEx(fg, cv2.MORPH_OPEN, k_open)

    num, labels, stats, _ = cv2.connectedComponentsWithStats(fg, connectivity=8)
    valid_ids = [i for i in range(1, num) if stats[i, cv2.CC_STAT_AREA] >= max(18, bbox_area * 0.008)]
    if valid_ids:
        valid_ids.sort(key=lambda i: stats[i, cv2.CC_STAT_AREA], reverse=True)
        max_a = stats[valid_ids[0], cv2.CC_STAT_AREA]
        if len(valid_ids) > 1 and stats[valid_ids[1], cv2.CC_STAT_AREA] >= .65 * max_a:
            return None, "grasp_rgb_ambiguous_components"
        keep = [i for i in valid_ids if stats[i, cv2.CC_STAT_AREA] >= 0.08 * max_a]
        mask_clean = np.isin(labels, keep).astype(np.uint8) * 255
    else:
        mask_clean = fg_raw

    pts_yx = np.argwhere(mask_clean > 0)
    if len(pts_yx) < 15:
        return None, f"grasp_rgb_foreground_sparse pixels={len(pts_yx)}"

    pts_xy = pts_yx[:, ::-1].astype(np.float32)
    rect = cv2.minAreaRect(pts_xy)
    (rcx, rcy), (rw, rh), _ = rect
    coverage = (rw * rh) / bbox_area
    if coverage < 0.35:
        # A single highlight or floor seam does not measure two jaw edges.
        return None, f"grasp_rgb_coverage_low ratio={coverage:.3f}"
    box_pts = cv2.boxPoints(rect)

    v0 = box_pts[1] - box_pts[0]
    v1 = box_pts[2] - box_pts[1]
    l0, l1 = float(np.linalg.norm(v0)), float(np.linalg.norm(v1))
    if l0 >= l1:
        short_vec, short_len = v1 / max(l1, 1e-6), l1
    else:
        short_vec, short_len = v0 / max(l0, 1e-6), l0

    cx_px = float(rcx + left)
    cy_px = float(rcy + top)

    # Sample merged depth (sensor + calibrated monocular depth) near the grasp center
    rad = max(8, int(short_len * 0.25))
    wy1, wy2 = max(0, int(cy_px) - rad), min(height, int(cy_px) + rad + 1)
    wx1, wx2 = max(0, int(cx_px) - rad), min(width, int(cx_px) + rad + 1)
    local_d = depth_m[wy1:wy2, wx1:wx2]
    local_valid = local_d[np.isfinite(local_d) & (local_d > .15) & (local_d < 1.2)]
    if local_valid.size >= 10:
        z_center = float(np.median(local_valid))
    else:
        box_d = depth_m[y1:y2, x1:x2]
        box_valid = box_d[np.isfinite(box_d) & (box_d > .15) & (box_d < 1.2)]
        if box_valid.size < 10:
            return None, "grasp_rgb_depth_missing"
        z_center = float(np.median(box_valid))

    # Project grasp center and jaw-pinch axis (short width) into 3D camera frame
    point_3d = (
        float((cx_px - cx) * z_center / fx),
        float((cy_px - cy) * z_center / fy),
        z_center,
    )
    axis_3d = np.array(
        [
            float(short_vec[0] * short_len * z_center / fx),
            float(short_vec[1] * short_len * z_center / fy),
            0.0,
        ],
        dtype=np.float64,
    )
    section_width = float(np.linalg.norm(axis_3d))
    if not .025 <= section_width <= .105:
        return None, f"grasp_rgb_width_out_of_range width={section_width:.3f} allowed=0.025-0.105"
    unit_axis = tuple(map(float, axis_3d / section_width))
    return (point_3d, unit_axis, section_width), None


def choose_grasp(depth_m, measured_valid, bbox, camera_matrix, bgr=None):
    """Return ((camera point, jaw axis, width in metres), reason).

    Uses depth surface geometry first, and seamlessly falls back to RGB CLAHE +
    minAreaRect inside the same call when depth on transparent objects is sparse.
    """
    if (len(camera_matrix) < 6 or not np.isfinite(np.asarray(camera_matrix)).all()
            or camera_matrix[0] <= 0 or camera_matrix[4] <= 0):
        return None, "grasp_camera_intrinsics_invalid"
    if (len(bbox) != 4 or not np.isfinite(bbox).all()
            or not 0 <= bbox[0] < bbox[2] <= depth_m.shape[1]
            or not 0 <= bbox[1] < bbox[3] <= depth_m.shape[0]):
        return None, "grasp_bbox_invalid"
    result, depth_reason = _choose_grasp_from_depth(depth_m, measured_valid, bbox, camera_matrix)
    if result is not None or bgr is None:
        return result, depth_reason
    rgb_result, rgb_reason = _choose_grasp_from_rgb(depth_m, bgr, bbox, camera_matrix)
    if rgb_result is not None:
        return rgb_result, None
    return None, f"{depth_reason}; {rgb_reason}"
