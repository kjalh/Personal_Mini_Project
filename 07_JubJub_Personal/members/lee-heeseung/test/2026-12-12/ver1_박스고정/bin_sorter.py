"""[ver1: 고정 위치] 시작 지점(home) 복귀 후 양쪽 바구니 쓰레기를 고정된 4종 구역으로 분리배출."""
import asyncio, sys, time                            # 비동기 대기, 실행 인자, 시간
import rclpy                                         # ROS2 파이썬 라이브러리
from rclpy.node import Node                          # ROS2 통신 단위(노드)
from hurwan_robot_interfaces.msg import TrashDetectionArray   # 카메라 쓰레기 탐지 결과 형식
from servo_controller_msgs.msg import ServoPosition, ServosPosition  # 로봇팔·집게 모터 명령 형식

# ===== 설정 (실물 테스트할 때는 여기 숫자만 바꾸면 됨) =====
HOME_YAW, OPEN, CLOSE = 0.0, 130, 665                # 홈 기준 방향(0도), 집게 열기(130), 닫기(665)
TRAVEL = (500, 747, 13, 167, 500)                    # 평소 주행할 때 팔 1~5번 모터 위치값(펄스)
BIN_OF = {"can": "left", "plastic": "left", "general": "right", "glass": "right"}  # 재질별 담기는 바구니
BINS = {                                             # 바구니별 팔 자세 3단계: (내려다보기, 턱 위 안전높이, 안쪽 집기)
    "left":  ((808, 543, 154, 74, 500), (808, 553, 80, 138, 500), (808, 402, 41, 265, 500)),
    "right": ((192, 543, 154, 74, 500), (192, 553, 80, 138, 500), (192, 402, 41, 265, 500)),
}
ZONES = {                                            # 재질별 고정 투하 팔 자세 (홈 앞 반경 25cm 부채꼴 4박스)
    "plastic": (650, 352, 255, 206, 500), "can":     (550, 352, 255, 206, 500),
    "glass":   (450, 352, 255, 206, 500), "general": (350, 352, 255, 206, 500),
}
# ============================================================


class BinSorter:
    def __init__(self, node, go_to=None, dry_run=False):
        self.go_to, self.dry_run = go_to, dry_run                    # 바퀴 이동 함수, 무동작 테스트 여부
        self.bins, self.det, self.seq = {s: [] for s in BINS}, [], 0 # 바구니 장부, 최근 탐지 목록, 프레임 번호
        self.pub = node.create_publisher(ServosPosition, "/servo_controller", 10)  # 팔·집게 명령 보내는 통로
        node.create_subscription(TrashDetectionArray, "/trash_detections", self._on_det, 10)  # 카메라 탐지 받는 통로

    def record(self, mat):                           # 순찰 중 쓰레기를 바구니에 넣었을 때 종류를 기록
        if mat in BIN_OF: self.bins[BIN_OF[mat]].append(mat)

    def _on_det(self, msg):                          # 새 카메라 탐지 결과가 올 때마다 자동 실행
        # 4종 재질에 해당하고 AI 확신도(confidence)가 50% 이상인 것만 남김
        self.det = [(d.class_name, d.confidence) for d in msg.detections if d.class_name in ZONES and d.confidence >= 0.5]
        self.seq += 1                                # 새 사진이 들어왔음을 숫자로 표시

    async def _go(self, x, y, yaw):                  # 로봇 바퀴로 시작 지점(x, y, 방향) 정렬 이동
        if self.dry_run or not self.go_to:           # 테스트 모드거나 이동 기능이 없으면 글자만 출력
            print(f"[DRY] 이동 ({x:.2f}, {y:.2f}, yaw={yaw:.2f})"); return True
        res = await self.go_to(x, y, yaw)            # 실제 Nav2 이동 요청
        return res is True or getattr(res, "value", None) == "succeeded"  # True 또는 'succeeded'면 성공

    async def move(self, *steps):                    # 팔·집게를 여러 단계로 순서대로 움직임
        for target, sec in steps:                    # target: 숫자 1개면 집게(10번), 5개 묶음이면 팔(1~5번)
            pairs = [(10, target)] if isinstance(target, int) else list(zip((1, 2, 3, 4, 5), target))
            if self.dry_run:                         # 무동작 테스트면 실제로 안 움직이고 값만 출력
                print("[DRY] 서보", pairs); continue
            end = time.monotonic() + 2.0             # 모터 제어 노드가 연결될 때까지 최대 2초 대기
            while not self.pub.get_subscription_count() and time.monotonic() < end: await asyncio.sleep(0.05)
            if not self.pub.get_subscription_count():
                print("[WARN] /servo_controller 구독자 없음"); return False
            self.pub.publish(ServosPosition(         # 모터에 목표 위치와 이동 시간(sec) 전송
                duration=float(sec), position_unit="pulse",
                position=[ServoPosition(id=i, position=float(v)) for i, v in pairs],
            ))
            await asyncio.sleep(sec + 0.4)           # 움직임이 완전히 끝날 때까지 기다림
        return True

    async def inspect(self, side):                   # [1단계] 바구니 안을 보고 어떤 쓰레기인지 판별
        if not await self.move((BINS[side][0], 1.5)): return False, None  # 팔 이동 실패 시 서보 오류 보고
        seen, mat, hit, end = self.seq, None, 0, time.monotonic() + 2.5   # 이동 전 옛날 사진 무시, 최대 2.5초 탐색
        while time.monotonic() < end:
            if self.seq != seen:                     # 새 카메라 사진이 들어왔을 때만 검사
                seen = self.seq
                top = max(self.det, key=lambda x: x[1])[0] if self.det else None  # 확신도 1등 재질 선택
                hit, mat = (hit + 1 if top and top == mat else int(bool(top))), top  # 연속 일치 횟수 계산
                if hit >= 2: return True, mat        # 2번 연속 같은 재질로 보이면 확정 (오탐 방지)
            await asyncio.sleep(0.05)
        return True, None                            # 끝까지 안 보이면 바구니가 비었다고 판단

    async def drop(self, mat):                       # [2단계] 해당 재질 박스로 팔 뻗어 투하 → 기본 자세 복귀
        return (True, None) if await self.move((ZONES[mat], 1.8), (OPEN, 1.0), (TRAVEL, 1.5)) else (False, "servo_unavailable")

    async def empty_at_home(self, home=None, sides=None):  # [전체 흐름] 홈 정렬 → 양쪽 바구니 비우기 → 팔 접기
        # 지정된 바구니가 없으면, 기록상 쓰레기가 들어있는 쪽만 선택 (기록 없으면 양쪽 다 확인)
        targets = sides or ([s for s in BINS if self.bins[s]] if any(self.bins.values()) else list(BINS))
        try:
            if home and not await self._go(*home): return False, "home_align_failed"  # 시작 지점 위치·방향 정렬
            for side in targets:                     # 왼쪽/오른쪽 바구니 차례로 비우기
                _, hover, pick = BINS[side]          # 턱 위 안전 높이(hover)와 안쪽 집기 자세(pick)
                for _ in range(5):                   # 무한 반복 방지: 한 바구니당 최대 5개까지만 시도
                    ok, mat = await self.inspect(side)  # 1) 바구니 안 재질 확인
                    if not ok: return False, "servo_unavailable"
                    if not mat: break                #    비어 있으면 다음 바구니로 이동
                    print(f"[{side}] -> {mat}")
                    # 2) 집게 열기 → 턱 위로 이동 → 수직 하강 → 집기 → 턱 위로 천천히 상승 (턱 걸림 방지)
                    if not await self.move((OPEN, 1.0), (hover, 1.5), (pick, 1.2), (CLOSE, 1.0), (hover, 2.0)):
                        return False, "servo_unavailable"
                    ok, err = await self.drop(mat)   # 3) 해당 재질 구역에 버리기
                    if not ok: return False, err
                    if mat in self.bins[side]: self.bins[side].remove(mat)  # 버린 항목 장부에서 제거
                self.bins[side].clear()              # 다 비운 바구니 장부 정리
            return True, None
        finally:
            await self.move((TRAVEL, 1.5))           # 성공하든 에러가 나든 마지막엔 항상 팔을 안전하게 접음


async def main():                                    # 단독 테스트 실행: python3 bin_sorter.py [left|right] [--dry-run]
    args = sys.argv[1:]
    rclpy.init(); node = Node("jubjub_bin_sorter")   # ROS2 시작 및 테스트용 노드 생성
    sorter = BinSorter(node, dry_run="--dry-run" in args)
    async def spin():                                # 카메라 탐지 메시지를 계속 받아오는 백그라운드 작업
        while rclpy.ok(): rclpy.spin_once(node, timeout_sec=0.05); await asyncio.sleep(0)
    t = asyncio.create_task(spin())
    try:
        print("결과:", await sorter.empty_at_home(sides=[a for a in args if a in BINS] or None))
    finally:                                         # 종료 시 백그라운드 작업과 ROS2 깔끔하게 정리
        t.cancel(); await asyncio.gather(t, return_exceptions=True); node.destroy_node()
        if rclpy.ok(): rclpy.shutdown()


if __name__ == "__main__":
    asyncio.run(main())
