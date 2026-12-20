"""로봇 센서 값을 모아 둔다: 위치(TF), 배터리, 라이다 상태, 카메라, 쓰레기 track."""
import asyncio
import math
import time
from typing import TYPE_CHECKING

from builtin_interfaces.msg import Time as TimeMsg
from geometry_msgs.msg import PointStamped
from hurwan_robot_interfaces.msg import TrashTrack, TrashTrackArray
from message_filters import Subscriber, TimeSynchronizer
from rclpy.node import Node
from rclpy.time import Time
from sensor_msgs.msg import CompressedImage
from std_msgs.msg import Bool, UInt16
from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener

from .robot_types import DebugFrame, MapTrack, Pose, Stamp, TrackMetadata

if TYPE_CHECKING:
    from .jubjub_manager import JubjubManager


def stamp_data(stamp: TimeMsg) -> Stamp:
    return {"sec": stamp.sec, "nanosec": stamp.nanosec}


def is_jpeg(message: CompressedImage) -> bool:
    image_format = message.format.lower()
    return bool(message.data) and ("jpeg" in image_format or "jpg" in image_format)


def track_data(track: TrashTrack) -> TrackMetadata:
    return {
        "track_id": track.track_id,
        "class_id": track.class_id,
        "class_name": track.class_name,
        "confidence": float(track.confidence),
        "bbox": [int(v) for v in track.bbox],
        "depth_m": float(track.depth_m),
        "depth_sample_ratio": float(track.depth_sample_ratio),
        "observed": track.observed,
        "last_seen": stamp_data(track.last_seen),
    }


class RobotInputs(Node):

    MAX_AGE_SEC = 5.0            # 이보다 오래된 값은 안 믿는다
    FUTURE_TOLERANCE_SEC = 0.5   # 시계 차이로 미래 시각이 와도 이만큼은 봐준다
    MIN_MOTION_VOLTAGE = 10.0    # 이 전압 아래면 안 움직인다

    def __init__(self, manager: "JubjubManager", debug: bool = False) -> None:
        super().__init__("jubjub_robot_inputs")
        self.manager = manager

        # 최신 관측값
        self.position: Pose | None = None
        self.battery_voltage: float | None = None
        self.battery_received_at = 0.0
        self.lidar_healthy = False
        self.lidar_received_at = 0.0
        self.jpeg: bytes | None = None
        self.jpeg_received_at = 0.0
        self.tracks_received_at = 0.0

        # 디버그 화면
        self.debug_frame: tuple[CompressedImage, TrashTrackArray] | None = None
        self.debug_received_at = 0.0
        self.debug_updated = asyncio.Event()

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)

        self.create_subscription(UInt16, "/ros_robot_controller/battery", self.on_battery, 10)
        self.create_subscription(Bool, "/jubjub/lidar_healthy", self.on_lidar_health, 10)
        self.create_subscription(CompressedImage, "/depth_cam/rgb/image_raw/compressed", self.on_image, 10)
        self.tracks_sub = Subscriber(self, TrashTrackArray, "/trash_tracks", qos_profile=10)
        self.tracks_sub.registerCallback(self.on_tracks)

        if debug:   # 같은 시각의 디버그 이미지 + track을 짝지어 받는다
            self.debug_image_sub = Subscriber(self, CompressedImage, "/trash_debug/image", qos_profile=10)
            self.debug_sync = TimeSynchronizer([self.debug_image_sub, self.tracks_sub], queue_size=10)
            self.debug_sync.registerCallback(self.on_debug_frame)

    # ---- 배터리 / 라이다 / 카메라 ----

    def on_battery(self, message: UInt16) -> None:
        self.battery_voltage = message.data / 1000.0   # mV → V
        self.battery_received_at = time.monotonic()

    def on_lidar_health(self, message: Bool) -> None:
        self.lidar_healthy = message.data
        self.lidar_received_at = time.monotonic()

    def on_image(self, message: CompressedImage) -> None:
        if is_jpeg(message):
            self.jpeg = bytes(message.data)
            self.jpeg_received_at = time.monotonic()

    # ---- 쓰레기 track (odom → map 으로 바꿔서 manager에 넘김) ----

    def on_tracks(self, message: TrashTrackArray) -> None:
        if message.header.frame_id != "odom" or not self.is_fresh(message.header.stamp):
            self.clear_tracks()
            return
        if not message.tracks:
            self.tracks_received_at = time.monotonic()
            self.manager.update_tracks([])
            return
        try:
            transform = self.tf_buffer.lookup_transform("map", "odom", Time.from_msg(message.header.stamp))
        except TransformException as error:
            self.get_logger().warning(f"Track TF odom->map unavailable: {error}", throttle_duration_sec=5.0)
            self.clear_tracks()
            return

        tracks: list[MapTrack] = []
        for track in message.tracks:
            point = do_transform_point(PointStamped(header=message.header, point=track.position), transform).point
            if all(math.isfinite(v) for v in (point.x, point.y, point.z)):
                tracks.append({**track_data(track), "material": track.class_name,
                               "x": point.x, "y": point.y, "z": point.z})
        self.tracks_received_at = time.monotonic()
        self.manager.update_tracks(tracks)

    def clear_tracks(self) -> None:
        self.tracks_received_at = 0.0
        self.manager.update_tracks([])

    # ---- 디버그 화면 ----

    def on_debug_frame(self, image: CompressedImage, tracks: TrashTrackArray) -> None:
        if (is_jpeg(image) and image.header.stamp == tracks.header.stamp
                and tracks.header.frame_id == "odom" and self.is_fresh(image.header.stamp)):
            self.debug_frame = (image, tracks)
            self.debug_received_at = time.monotonic()
            self.debug_updated.set()

    def get_debug_frame(self) -> DebugFrame | None:
        if self.debug_frame is None or time.monotonic() - self.debug_received_at > self.MAX_AGE_SEC:
            return None
        image, tracks = self.debug_frame
        if not self.is_fresh(image.header.stamp):
            return None
        return {
            "stamp": stamp_data(image.header.stamp),
            "frame_id": tracks.header.frame_id,
            "image_frame_id": image.header.frame_id,
            "jpeg": bytes(image.data),
            "tracks": [{**track_data(t), "position": {"x": t.position.x, "y": t.position.y, "z": t.position.z}}
                       for t in tracks.tracks],
        }

    # ---- 로봇 위치 / 준비 상태 ----

    def refresh_pose(self) -> None:
        """map → base_footprint TF로 내 위치를 읽는다. 못 읽으면 None."""
        self.position = None
        try:
            transform = self.tf_buffer.lookup_transform("map", "base_footprint", Time())
        except TransformException:
            return
        if not self.is_fresh(transform.header.stamp):
            return
        t, q = transform.transform.translation, transform.transform.rotation
        yaw = math.atan2(2 * (q.w * q.z + q.x * q.y), 1 - 2 * (q.y * q.y + q.z * q.z))
        if all(math.isfinite(v) for v in (t.x, t.y, yaw)):
            self.position = {"x": t.x, "y": t.y, "yaw": yaw}

    def ready(self) -> bool:
        """위치와 (최신) 배터리 값이 있으면 준비됨."""
        self.refresh_pose()
        return (self.position is not None and self.battery_voltage is not None
                and time.monotonic() - self.battery_received_at <= self.MAX_AGE_SEC
                and 0 < self.battery_voltage <= 100)

    def motion_ready(self) -> bool:
        """움직여도 되는지: 준비됨 + 라이다 정상(3초 안) + 배터리 충분."""
        return (self.ready() and self.lidar_healthy
                and time.monotonic() - self.lidar_received_at <= 3.0
                and self.battery_voltage >= self.MIN_MOTION_VOLTAGE)

    # ---- 시각 확인 ----

    def is_fresh(self, stamp: TimeMsg) -> bool:
        now = self.get_clock().now()
        age = (now - Time.from_msg(stamp, clock_type=now.clock_type)).nanoseconds / 1e9
        return -self.FUTURE_TOLERANCE_SEC <= age <= self.MAX_AGE_SEC

    def is_track_fresh(self, stamp: Stamp) -> bool:
        return self.is_fresh(TimeMsg(sec=stamp["sec"], nanosec=stamp["nanosec"]))
