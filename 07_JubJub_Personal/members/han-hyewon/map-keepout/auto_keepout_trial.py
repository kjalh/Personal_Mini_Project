"""코드만으로 금지구역을 찾아 로봇의 실제 keepout과 겹치는 정도를 재는 시험 스크립트예요.

실행: python auto_keepout_trial.py <map.pgm> <keepout.pgm>
필요: numpy, Pillow (2026-12-11 room_04로 시험했어요)
"""

import sys
from collections import deque

import numpy as np
from PIL import Image

RES, OX, OY = 0.05, -1.19, -1.89  # room_04 map.yaml

img = np.array(Image.open(sys.argv[1]))
answer = np.array(Image.open(sys.argv[2])) < 128  # 로봇이 쓰는 금지구역(검정)
occ, free = img < 100, img > 250
known = occ | free
h, w = occ.shape


def label(m):
    # 8방향으로 이어진 칸끼리 같은 번호를 붙여요
    lab = np.zeros(m.shape, int)
    n = 0
    for s in zip(*np.nonzero(m)):
        if lab[s]:
            continue
        n += 1
        lab[s] = n
        q = deque([s])
        while q:
            r, c = q.popleft()
            for dr in (-1, 0, 1):
                for dc in (-1, 0, 1):
                    rr, cc = r + dr, c + dc
                    if 0 <= rr < h and 0 <= cc < w and m[rr, cc] and not lab[rr, cc]:
                        lab[rr, cc] = n
                        q.append((rr, cc))
    return lab, n


def dilate(m, k):
    out = m.copy()
    p = np.pad(m, k)
    for dr in range(-k, k + 1):
        for dc in range(-k, k + 1):
            out |= p[k + dr : k + dr + h, k + dc : k + dc + w]
    return out


lab, _ = label(occ)
sizes = np.bincount(lab.ravel())


def run(max_dot, k, min_dots):
    # 1) 작은 점만 고르고 2) k칸 부풀려 묶고 3) 점이 많은 무리마다 감싸는 사각형
    dots = occ & (sizes[lab] <= max_dot)
    glab, gn = label(dilate(dots, k))
    zone = np.zeros_like(occ)
    boxes = []
    for i in range(1, gn + 1):
        cells = (glab == i) & dots
        if cells.sum() < min_dots:
            continue
        rr, cc = np.nonzero(cells)
        r0, r1, c0, c1 = rr.min(), rr.max(), cc.min(), cc.max()
        zone[r0 : r1 + 1, c0 : c1 + 1] = True
        boxes.append((OX + c0 * RES, OX + (c1 + 1) * RES, OY + (h - 1 - r1) * RES, OY + (h - r0) * RES))
    a, b = zone & known, answer & known
    return (a & b).sum() / (a | b).sum(), boxes, zone


results = sorted(
    ((run(md, k, mn)[0], md, k, mn) for md in (20, 40, 80, 150) for k in (2, 3, 4, 5, 6, 8) for mn in (3, 10, 30)),
    reverse=True,
)
for iou, md, k, mn in results[:5]:
    print(f"IoU {iou:.3f}  점 크기 <= {md}칸, 묶는 거리 {k * RES * 2:.2f}m, 무리 최소 점 {mn}개")

iou, boxes, zone = run(*results[0][1:])
for x0, x1, y0, y1 in boxes:
    print(f"x {x0:.2f}~{x1:.2f}  y {y0:.2f}~{y1:.2f}")
rgb = np.stack([np.where(occ, 0, np.where(free, 254, 205))] * 3, -1).astype(np.uint8)
rgb[zone & ~answer & known] = [120, 160, 255]  # 자동만 (파랑)
rgb[answer & ~zone & known] = [255, 170, 170]  # 로봇만 (빨강)
rgb[zone & answer & known] = [150, 220, 150]  # 둘 다 (초록)
rgb[occ] = 0
Image.fromarray(rgb).resize((w * 4, h * 4), Image.NEAREST).save("auto-vs-keepout.png")
