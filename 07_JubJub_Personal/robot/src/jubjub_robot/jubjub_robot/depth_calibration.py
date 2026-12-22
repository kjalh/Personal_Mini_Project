"""Fit relative model depth to measured sensor depth in metres."""

import numpy as np


def calibrate_depth(measured, prediction):
    from scipy.optimize import least_squares
    if measured.shape != prediction.shape:
        raise ValueError("센서와 모델 영상 크기가 다릅니다.")
    x, y = prediction[::8, ::8], measured[::8, ::8]
    valid = np.isfinite(x) & (x > 0) & np.isfinite(y) & (y > 0)
    x, y = x[valid].astype(float), y[valid].astype(float)
    if len(x) < 64 or np.ptp(np.percentile(x, [10, 90])) < .01 or np.ptp(np.percentile(y, [10, 90])) < .02:
        raise ValueError("깊이가 다양한 센서 기준점이 부족합니다.")
    jac_matrix = np.column_stack((x, np.ones(len(x), dtype=np.float64)))
    scale, offset = least_squares(
        lambda ab: ab[0] * x + ab[1] - y,
        [float(np.median(y / x)), 0.0],
        jac=lambda _ab: jac_matrix,
        bounds=([0.0, -np.inf], np.inf),
        loss="huber",
        f_scale=0.01,
    ).x
    error = float(np.median(np.abs(scale * x + offset - y)))
    if not np.isfinite(error) or error > .05 or scale <= 0:
        raise ValueError("센서와 모델의 깊이 차이가 커서 보정할 수 없습니다.")
    aligned = scale * prediction + offset
    aligned[~np.isfinite(prediction) | (prediction <= 0) | ~np.isfinite(aligned) | (aligned <= 0)] = np.nan
    return aligned, dict(anchors=len(x), scale=float(scale), offset=float(offset), median_error=error)
