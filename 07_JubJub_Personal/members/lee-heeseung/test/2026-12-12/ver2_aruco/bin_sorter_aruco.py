"""[ver2: ArUco 마커 인식] 박스에 붙은 마커(ID 0~3)를 카메라로 찾아 자동 투하 (못 찾으면 고정값 대체)."""
import asyncio, math, sys, time                      # 비동기 대기, 수학 계산, 실행 인자, 시간
import cv2, numpy as np                              # 영상 처리(OpenCV), 숫자 배열 계산(NumPy)
import rclpy                                         # ROS2 파이썬 라이브러리
from cv_bridge import CvBridge                       # ROS 카메라 영상 ↔ OpenCV 사진 변환기
from geometry_msgs.msg import Point, PointStamped    # 3차원 점(x, y, z) 좌표 형식
from hurwan_robot_interfaces.msg import TrashDetectionArray   # 카메라 쓰레기 탐지 결과 형식
from kinematics_msgs.srv import SetJointValue, SetRobotPose   # 팔 실제 높이 오차 보정(FK) 및 각도 계산(IK)
from rclpy.node import Node                          # ROS2 통신 단위(노드)
from rclpy.qos import qos_profile_sensor_data        # 카메라·센서 전용 통신 설정
from rclpy.time import Time                          # 최신 좌표 변환 시점 지정용
from sensor_msgs.msg import CameraInfo, Image        # 카메라 렌즈 정보, 원본 컬러 사진 형식
from servo_controller_msgs.msg import ServoPosition, ServosPosition  # 로봇팔·집게 모터 명령 형식
from tf2_geometry_msgs import do_transform_point     # 카메라 기준 좌표 → 로봇 기준 좌표 변환 도구
from tf2_ros import Buffer, TransformException, TransformListener    # 로봇 부위별 위치 관계(TF) 수신기

# ===== 설정 (실물 테스트할 때는 여기 숫자만 바꾸면 됨) =====
HOME_YAW, OPEN, CLOSE = 0.0, 130, 665                # 홈 기준 방향(0도), 집게 열기(130), 닫기(665)
TRAVEL  = (500, 747, 13, 167, 500)                   # 평소 주행할 때 팔 1~5번 모터 값
OBSERVE = (500, 677, 66, 134, 500)                   # 정면 앞쪽 박스를 내려다보는 관측 자세 (hurwan0629 공용)
BIN_OF = {"can": "left", "plastic": "left", "general": "right", "glass": "right"}  # 재질별 담기는 바구니
BINS = {                                             # 바구니별 팔 자세 3단계: (내려다보기, 턱 위 안전높이, 안쪽 집기)
    "left":  ((808, 543, 154, 74, 500), (808, 553, 80, 138, 500), (808, 402, 41, 265, 500)),
    "right": ((192, 543, 154, 74, 500), (192, 553, 80, 138, 500), (192, 402, 41, 265, 500)),
}
FALLBACK_ZONES = {                                   # 마커를 못 찾거나 팔 계산 실패 시 대신 쓸 고정 투하 자세
    "plastic": (650, 352, 255, 206, 500), "can":     (550, 352, 255, 206, 500),
    "glass":   (450, 352, 255, 206, 500), "general": (350, 352, 255, 206, 500),
}
MARKER_MAP = {0: "plastic", 1: "can", 2: "glass", 3: "general"}      # 마커 번호 → 쓰레기 재질 연결표
# 인쇄 마커 한 변(실측 후 입력), 박스 안쪽(실측 팔 앞쏠림 1.3cm 반영: 5.5-1.3=4.2cm), 위(+13cm)
MARKER_SIZE_M, BOX_IN_M, BOX_UP_Z = 0.05, 0.042, 0.13
MIN_DROP_Z, MAX_ARM_REACH = 0.17, 0.30                               # 박스 턱 충돌 방지 최소 높이(17cm), 팔 최대 길이(30cm)
# ============================================================


class BinSorterAruco:
    def __init__(self, node, go_to=None, dry_run=False):
        self.go_to, self.dry_run = go_to, dry_run                    # 바퀴 이동 함수, 무동작 테스트 여부
        self.bins, self.det, self.seq = {s: [] for s in BINS}, [], 0 # 바구니 장부, 최근 탐지, 프레임 번호
        self.bridge, self.rgb, self.cam_info = CvBridge(), None, None
        self.box_xyz, self.fk_offset = {}, (0.0, 0.0, 0.0)           # 찾은 박스 좌표, 로봇 실측 높이 오차 보정값
        self.tf_buffer = getattr(node, "tf_buffer", None) or Buffer()  # 기존 노드 TF 버퍼 재사용 (hurwan0629 중복 구독 방지)
        self.tf_listener = None if hasattr(node, "tf_buffer") else TransformListener(self.tf_buffer, node)
        self.pub = node.create_publisher(ServosPosition, "/servo_controller", 10)        # 팔·집게 명령 통로
        self.ik = node.create_client(SetRobotPose, "/kinematics/set_pose_target")        # 팔 각도 계산기(IK) 연결
        self.fk = node.create_client(SetJointValue, "/kinematics/set_joint_value_target")# 팔 높이 오차 확인(FK) 연결
        node.create_subscription(TrashDetectionArray, "/trash_detections", self._on_det, 10)                           # 쓰레기 탐지
        node.create_subscription(Image, "/depth_cam/rgb/image_raw", lambda m: setattr(self, "rgb", m), qos_profile_sensor_data)         # 원본 사진
        node.create_subscription(CameraInfo, "/depth_cam/rgb/camera_info", lambda m: setattr(self, "cam_info", m), qos_profile_sensor_data)  # 렌즈 정보

    def record(self, mat):                           # 순찰 중 바구니에 넣은 쓰레기 종류 기록
        if mat in BIN_OF: self.bins[BIN_OF[mat]].append(mat)

    def _on_det(self, msg):                          # 새 탐지 결과가 올 때마다 신뢰도 50% 이상만 저장
        self.det = [(d.class_name, d.confidence) for d in msg.detections if d.class_name in FALLBACK_ZONES and d.confidence >= 0.5]
        self.seq += 1

    async def _go(self, x, y, yaw):                  # 로봇 바퀴로 지정 위치·방향까지 이동
        if self.dry_run or not self.go_to:
            print(f"[DRY] 이동 ({x:.2f}, {y:.2f}, yaw={yaw:.2f})"); return True
        res = await self.go_to(x, y, yaw)
        return res is True or getattr(res, "value", None) == "succeeded"

    async def _call(self, cli, req, sec=2.5):        # ROS2 서비스(FK·IK) 호출 공통 대기 함수
        if not cli.service_is_ready(): return None
        fut, end = cli.call_async(req), time.monotonic() + sec
        while not fut.done() and time.monotonic() < end: await asyncio.sleep(0.02)
        return fut.result() if fut.done() else None

    async def move(self, *steps):                    # 팔·집게를 여러 단계로 순서대로 움직임
        for target, sec in steps:                    # target: 숫자 1개=집게(10번), 5개 묶음=팔(1~5번)
            pairs = [(10, target)] if isinstance(target, int) else list(zip((1, 2, 3, 4, 5), target))
            if self.dry_run:
                print("[DRY] 서보", pairs); continue
            end = time.monotonic() + 2.0             # 모터 제어 노드가 연결될 때까지 최대 2초 대기
            while not self.pub.get_subscription_count() and time.monotonic() < end: await asyncio.sleep(0.05)
            if not self.pub.get_subscription_count():
                print("[WARN] /servo_controller 구독자 없음"); return False
            self.pub.publish(ServosPosition(         # 모터 명령 전송
                duration=float(sec), position_unit="pulse",
                position=[ServoPosition(id=i, position=float(v)) for i, v in pairs],
            ))
            await asyncio.sleep(sec + 0.4)           # 동작 완료 대기
        return True

    async def _calibrate_fk_offset(self, pose):      # 실제 팔끝 위치(TF)와 계산기(FK)의 약 3cm 높이 차이 자동 보정
        try:
            t = self.tf_buffer.lookup_transform("base_footprint", "end_effector_link", Time()).transform.translation
            res = await self._call(self.fk, SetJointValue.Request(joint_value=[float(v) for v in pose]), 2.0)
            if res and res.success and res.solution:
                p = res.pose.position
                off = (t.x - p.x, t.y - p.y, t.z - p.z)
                if all(math.isfinite(v) for v in off): self.fk_offset = off
        except TransformException:
            pass

    async def scan_boxes(self, wait=1.5):            # [1단계] 정면 관측 후 못 찾은 마커가 있으면 좌·우로 고개 돌려 마저 찾기
        self.box_xyz.clear()
        ar, h = cv2.aruco, MARKER_SIZE_M / 2.0
        dic = ar.getPredefinedDictionary(ar.DICT_4X4_50)         # 4x4 ArUco 마커 사전
        # 마커 탐지기를 루프 밖에서 1번만 생성 (최신·구버전 OpenCV 모두 호환)
        det = (ar.ArucoDetector(dic, ar.DetectorParameters()).detectMarkers
               if hasattr(ar, "ArucoDetector") else lambda g: ar.detectMarkers(g, dic, parameters=ar.DetectorParameters_create()))
        obj = np.array([[-h, h, 0], [h, h, 0], [h, -h, 0], [-h, -h, 0]], dtype=np.float32)
        pnp_flag = getattr(cv2, "SOLVEPNP_IPPE_SQUARE", 0)       # 정사각형 평면 마커 전용 정밀 거리 계산 모드
        for yaw_p, dur in ((None, wait), (620, 1.0), (380, 1.0)):  # 정면 → (필요 시) 좌 → 우 순서로 탐색
            if len(self.box_xyz) >= len(MARKER_MAP): break
            if yaw_p is not None and not await self.move(((yaw_p,) + OBSERVE[1:], 1.0)): break
            self.rgb, end = None, time.monotonic() + dur         # 팔 이동 전 옛날 사진 버림 (좌표 꼬임 방지)
            while time.monotonic() < end and len(self.box_xyz) < len(MARKER_MAP):
                await asyncio.sleep(0.1)
                if self.rgb is None or self.cam_info is None: continue
                msg, self.rgb = self.rgb, None                   # 새 사진 1장만 꺼내 중복 계산 방지
                K = np.array(self.cam_info.k, dtype=np.float64).reshape(3, 3)
                D = np.array(self.cam_info.d, dtype=np.float64) if len(self.cam_info.d) else np.zeros(5)
                if K[0, 0] <= 0 or K[1, 1] <= 0: continue
                corners, ids, _ = det(cv2.cvtColor(self.bridge.imgmsg_to_cv2(msg, "bgr8"), cv2.COLOR_BGR2GRAY))
                if ids is None: continue
                try: tf = self.tf_buffer.lookup_transform("base_footprint", msg.header.frame_id, Time())
                except TransformException: continue
                for corner, mid in zip(corners, ids.flatten()):
                    mat = MARKER_MAP.get(int(mid))
                    if not mat: continue
                    ok, _, tvec = cv2.solvePnP(obj, corner[0].astype(np.float32), K, D, flags=pnp_flag)
                    if not ok: continue
                    tx, ty, tz = map(float, tvec.reshape(3))
                    if 0.10 <= tz <= 2.0 and all(math.isfinite(v) for v in (tx, ty, tz)):
                        bp = do_transform_point(PointStamped(header=msg.header, point=Point(x=tx, y=ty, z=tz)), tf).point
                        self.box_xyz[mat] = (bp.x, bp.y, bp.z)
        print("[ArUco] 찾은 박스:", {k: tuple(round(v, 3) for v in xyz) for k, xyz in self.box_xyz.items()})
        return self.box_xyz

    async def inspect(self, side):                   # [2단계] 바구니 안을 보고 어떤 쓰레기인지 2번 연속 확인
        if not await self.move((BINS[side][0], 1.5)): return False, None
        seen, mat, hit, end = self.seq, None, 0, time.monotonic() + 2.5
        while time.monotonic() < end:
            if self.seq != seen:
                seen = self.seq
                top = max(self.det, key=lambda x: x[1])[0] if self.det else None
                hit, mat = (hit + 1 if top and top == mat else int(bool(top))), top
                if hit >= 2: return True, mat
            await asyncio.sleep(0.05)
        return True, None

    async def drop(self, mat):                       # [3단계] 마커 위치로 각도 계산(IK) 후 투하 (실패 시 고정 자세 대체)
        xyz, pulses = self.box_xyz.get(mat), None
        if xyz:                                      # 마커보다 박스 안쪽(+4.2cm)·위(+13cm)를 투하 지점으로 계산
            r, (ox, oy, oz) = math.hypot(xyz[0], xyz[1]) or 1.0, self.fk_offset
            tx, ty, tz = xyz[0] + BOX_IN_M * (xyz[0] / r), xyz[1] + BOX_IN_M * (xyz[1] / r), max(xyz[2] + BOX_UP_Z, MIN_DROP_Z)
            if math.hypot(tx, ty) <= MAX_ARM_REACH:  # 팔이 닿는 거리(30cm 이내)일 때만 각도 계산 + 높이 오차 보정
                res = await self._call(self.ik, SetRobotPose.Request(
                    position=[float(tx - ox), float(ty - oy), float(tz - oz)], pitch=75.0, pitch_range=[-180.0, 180.0], resolution=5.0,
                ), 3.0)
                if res and res.success and len(res.pulse) == 5 and all(2 <= v <= 998 for v in res.pulse):
                    pulses = tuple(int(v) for v in res.pulse)
        print(f"[ArUco] {mat} {'IK 투하 -> ' + str(pulses) if pulses else '마커/IK 실패 -> 고정 펄스 대체'}")
        return (True, None) if await self.move((pulses or FALLBACK_ZONES[mat], 1.8), (OPEN, 1.0), (TRAVEL, 1.5)) else (False, "servo_unavailable")

    async def empty_at_home(self, home=None, sides=None):  # [전체 흐름] 홈 정렬 → 마커 스캔 → 바구니 비우기
        targets = sides or ([s for s in BINS if self.bins[s]] if any(self.bins.values()) else list(BINS))
        try:
            if home and not await self._go(*home): return False, "home_align_failed"  # 시작 지점 정렬
            if not await self.move((OBSERVE, 1.5)): return False, "servo_unavailable" # 앞쪽 박스가 잘 보이는 관측 자세
            await self._calibrate_fk_offset(OBSERVE) # 팔 실제 높이 오차 자동 보정
            await self.scan_boxes()                  # 박스 4개의 마커 위치 미리 스캔
            for side in targets:
                _, hover, pick = BINS[side]
                for _ in range(5):                   # 바구니당 최대 5개 반복
                    ok, mat = await self.inspect(side)  # 1) 바구니 안 재질 확인
                    if not ok: return False, "servo_unavailable"
                    if not mat: break
                    print(f"[{side}] -> {mat}")
                    # 2) 턱 위 → 안쪽 하강 → 집기 → 턱 위 상승
                    if not await self.move((OPEN, 1.0), (hover, 1.5), (pick, 1.2), (CLOSE, 1.0), (hover, 2.0)):
                        return False, "servo_unavailable"
                    ok, err = await self.drop(mat)   # 3) 해당 마커 박스 위에 투하
                    if not ok: return False, err
                    if mat in self.bins[side]: self.bins[side].remove(mat)
                self.bins[side].clear()
            return True, None
        finally:
            await self.move((TRAVEL, 1.5))           # 종료 시 항상 팔 기본 자세로 복귀


async def main():                                    # 단독 테스트: python3 bin_sorter_aruco.py [left|right] [--dry-run] [--scan-only]
    args = sys.argv[1:]
    rclpy.init(); node = Node("jubjub_bin_sorter_aruco")
    sorter = BinSorterAruco(node, dry_run="--dry-run" in args)
    async def spin():                                # 카메라·탐지·TF 메시지를 계속 받아오는 백그라운드 작업
        while rclpy.ok(): rclpy.spin_once(node, timeout_sec=0.05); await asyncio.sleep(0)
    t = asyncio.create_task(spin())
    try:
        if "--scan-only" in args:
            try: await sorter.move((OBSERVE, 1.5)); await sorter.scan_boxes(wait=3.0)
            finally: await sorter.move((TRAVEL, 1.5))  # 스캔 테스트 끝나도 항상 팔 기본 자세로 복귀
        else:
            print("결과:", await sorter.empty_at_home(sides=[a for a in args if a in BINS] or None))
    finally:                                         # 종료 시 깔끔하게 정리
        t.cancel(); await asyncio.gather(t, return_exceptions=True); node.destroy_node()
        if rclpy.ok(): rclpy.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
