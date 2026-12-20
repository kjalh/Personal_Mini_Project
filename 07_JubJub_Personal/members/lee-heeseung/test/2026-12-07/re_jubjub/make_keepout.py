# 금지 구역 지도 만들기: 책상 줄 띠를 검정으로 칠한 keepout.pgm / keepout.yaml을 지도 옆에 만든다.
# Nav2 금지 구역 필터가 이 지도를 읽는다 (nav2_keepout.launch.py). 원래 지도는 그대로 둔다 (AMCL이 씀).
# 실행 (로봇, 지도마다 한 번): python3 make_keepout.py

import os

import cv2
import numpy as np
import yaml

# ===== 설정 =====
MAP = '/home/ubuntu/jubjub-maps/room_04/map.yaml'
# 금지 구역 띠 (x0, x1, y0, y1) m. ±99 = 벽 끝까지. 가운데 통로는 x 2.81~3.36
BANDS = [(-99, 2.81, 0.75, 2.06), (-99, 2.81, 2.36, 3.26), (-99, 2.81, 3.91, 4.86), (-99, 2.81, 5.31, 5.86),
         (3.36, 99, 0.21, 1.76), (3.36, 99, 2.16, 3.66), (3.36, 99, 4.11, 4.81), (3.36, 99, 5.36, 6.41)]
# ================

folder = os.path.dirname(MAP)
m = yaml.safe_load(open(MAP))
h, w = cv2.imread(os.path.join(folder, m['image']), cv2.IMREAD_GRAYSCALE).shape
res, (ox, oy, _) = m['resolution'], m['origin']

# 칸마다 가운데 좌표 (그림 맨 윗줄이 y가 가장 큼)
X, Y = np.meshgrid(ox + (np.arange(w) + 0.5) * res, oy + (h - 1 - np.arange(h) + 0.5) * res)
img = np.full((h, w), 255, np.uint8)   # 흰색 = 지나갈 수 있음
for x0, x1, y0, y1 in BANDS:
    img[(X >= x0) & (X <= x1) & (Y >= y0) & (Y <= y1)] = 0   # 검정 = 금지

cv2.imwrite(os.path.join(folder, 'keepout.pgm'), img)
with open(os.path.join(folder, 'keepout.yaml'), 'w') as f:   # 해상도·원점은 지도와 같게
    yaml.safe_dump({'image': 'keepout.pgm', 'mode': 'scale', 'resolution': res, 'origin': m['origin'],
                    'negate': 0, 'occupied_thresh': 0.65, 'free_thresh': 0.25}, f)
print('만듦:', os.path.join(folder, 'keepout.yaml'), '/ 금지 칸', int((img == 0).sum()))
