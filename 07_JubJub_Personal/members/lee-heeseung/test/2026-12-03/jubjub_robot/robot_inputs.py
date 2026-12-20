import asyncio
import math
import time
from typing import TYPE_CHECKING

from builtin_interfaces.msg import Time as TimeMsg
from .robot_types import DebugFrame, MapTrack, Pose, Stamp, TrackMetadata

if TYPE_CHECKING:
    from .jubjub_manager import JubjubManager

from geometry_msgs.msg import PointStamped
from hurwan_robot_interfaces.msg import TrashTrack, TrashTrackArray
from message_filters import Subscriber, TimeSynchronizer

from rclpy.node import Node
from rclpy.time import Time

from sensor_msgs.msg import CompressedImage
from std_msgs.msg import Bool, UInt16

from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener


class RobotInputs(Node):

    MAX_AGE_SEC = 5.0
    FUTURE_TOLERANCE_SEC = 0.5
    MIN_MOTION_VOLTAGE = 10.0

    def __init__(self, manager: "JubjubManager", debug: bool = False) -> None:
        super().__init__("jubjub_robot_inputs")

        self.manager = manager

        # Latest observations
        self.position: Pose | None = None
        self.battery_voltage: float | None = None
        self.jpeg: bytes | None = None
        self.battery_received_at: float = 0.0
        self.lidar_healthy = False
        self.lidar_received_at = 0.0

        self.jpeg_received_at = 0.0
        self.tracks_received_at = 0.0

        # Debug state
        self.debug_frame: tuple[CompressedImage, TrashTrackArray] | None = None
        self.debug_received_at = 0.0
        self.debug_updated = asyncio.Event()

        # TF
        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(
            self.tf_buffer, self
        )

        # Subscribers
        self.create_subscription(
            UInt16,
            "/ros_robot_controller/battery",
            self.on_battery,
            10,
        )

        self.create_subscription(Bool, "/jubjub/lidar_healthy", self.on_lidar_health, 10)

        self.create_subscription(
            CompressedImage,
            "/depth_cam/rgb/image_raw/compressed",
            self.on_image,
            10,
        )

        self.tracks_sub = Subscriber(
            self,
            TrashTrackArray,
            "/trash_tracks",
            qos_profile=10,
        )

        self.tracks_sub.registerCallback(self.on_tracks)

        # Debug synchronization
        if debug:
            self.debug_image_sub = Subscriber(
                self,
                CompressedImage,
                "/trash_debug/image",
                qos_profile=10,
            )

            self.debug_sync = TimeSynchronizer(
                [self.debug_image_sub, self.tracks_sub],
                queue_size=10,
            )

            self.debug_sync.registerCallback(
                self.on_debug_frame
            )

    # ----------------------------------------
    # Battery / camera
    # ----------------------------------------

    def on_battery(self, message: UInt16) -> None:
        self.battery_voltage = message.data / 1000.0
        self.battery_received_at = time.monotonic()

    def on_lidar_health(self, message: Bool) -> None:
        self.lidar_healthy = message.data
        self.lidar_received_at = time.monotonic()

    def on_image(self, message: CompressedImage) -> None:
        if self.is_jpeg(message):
            self.jpeg = bytes(message.data)
            self.jpeg_received_at = time.monotonic()

    # ----------------------------------------
    # Trash tracks
    # ----------------------------------------

    def on_tracks(self, message: TrashTrackArray) -> None:

        if (
            message.header.frame_id != "odom"
            or not self.is_fresh(message.header.stamp)
        ):
            self.clear_tracks()
            return

        if not message.tracks:
            self.tracks_received_at = time.monotonic()
            self.manager.update_tracks([])
            return

        try:
            transform = self.tf_buffer.lookup_transform(
                "map",
                "odom",
                Time.from_msg(message.header.stamp),
            )

        except TransformException as error:
            self.get_logger().warning(f"Track TF odom->map unavailable: {error}", throttle_duration_sec=5.0)
            self.clear_tracks()
            return

        tracks: list[MapTrack] = []

        for track in message.tracks:

            point = do_transform_point(
                PointStamped(
                    header=message.header,
                    point=track.position,
                ),
                transform,
            ).point

            if not all(
                math.isfinite(v)
                for v in (point.x, point.y, point.z)
            ):
                continue

            data: MapTrack = {
                **self.track_data(track),
                "material": track.class_name,
                "x": point.x,
                "y": point.y,
                "z": point.z,
            }
            tracks.append(data)

        self.tracks_received_at = time.monotonic()
        self.manager.update_tracks(tracks)

    def clear_tracks(self) -> None:
        self.tracks_received_at = 0.0
        self.manager.update_tracks([])

    # ----------------------------------------
    # Debug frame
    # ----------------------------------------

    def on_debug_frame(self, image: CompressedImage, tracks: TrashTrackArray) -> None:

        if not self.is_jpeg(image):
            return

        if image.header.stamp != tracks.header.stamp:
            return

        if tracks.header.frame_id != "odom":
            return

        if not self.is_fresh(image.header.stamp):
            return

        self.debug_frame = (image, tracks)
        self.debug_received_at = time.monotonic()
        self.debug_updated.set()

    def get_debug_frame(self) -> DebugFrame | None:

        if self.debug_frame is None:
            return None

        if (
            time.monotonic() - self.debug_received_at
            > self.MAX_AGE_SEC
        ):
            return None

        image, tracks = self.debug_frame

        if not self.is_fresh(image.header.stamp):
            return None

        return {
            "stamp": self.stamp_data(image.header.stamp),
            "frame_id": tracks.header.frame_id,
            "image_frame_id": image.header.frame_id,
            "jpeg": bytes(image.data),

            "tracks": [
                {
                    **self.track_data(track),
                    "position": {
                        "x": track.position.x,
                        "y": track.position.y,
                        "z": track.position.z,
                    },
                }
                for track in tracks.tracks
            ],
        }

    # ----------------------------------------
    # Robot pose
    # ----------------------------------------

    def refresh_pose(self) -> None:

        try:
            transform = self.tf_buffer.lookup_transform(
                "map",
                "base_footprint",
                Time(),
            )

        except TransformException:
            self.position = None
            return

        if not self.is_fresh(transform.header.stamp):
            self.position = None
            return

        translation = transform.transform.translation
        rotation = transform.transform.rotation

        yaw = math.atan2(
            2 * (
                rotation.w * rotation.z
                + rotation.x * rotation.y
            ),
            1 - 2 * (
                rotation.y * rotation.y
                + rotation.z * rotation.z
            ),
        )

        if not all(
            math.isfinite(v)
            for v in (translation.x, translation.y, yaw)
        ):
            self.position = None
            return

        self.position = {
            "x": translation.x,
            "y": translation.y,
            "yaw": yaw,
        }

    def ready(self) -> bool:

        self.refresh_pose()

        return (
            self.position is not None
            and self.battery_voltage is not None
            and time.monotonic() - self.battery_received_at <= self.MAX_AGE_SEC
            and 0 < self.battery_voltage <= 100
        )

    def motion_ready(self) -> bool:
        return (
            self.ready()
            and self.lidar_healthy
            and time.monotonic() - self.lidar_received_at <= 3.0
            and self.battery_voltage >= self.MIN_MOTION_VOLTAGE
        )

    # ----------------------------------------
    # Utility methods
    # ----------------------------------------

    def is_fresh(self, stamp: TimeMsg) -> bool:

        now = self.get_clock().now()

        source_time = Time.from_msg(
            stamp,
            clock_type=now.clock_type,
        )

        age = (now - source_time).nanoseconds / 1e9

        return (
            -self.FUTURE_TOLERANCE_SEC
            <= age
            <= self.MAX_AGE_SEC
        )

    def is_track_fresh(self, stamp: Stamp) -> bool:
        return self.is_fresh(TimeMsg(sec=stamp["sec"], nanosec=stamp["nanosec"]))

    @staticmethod
    def is_jpeg(message: CompressedImage) -> bool:

        image_format = message.format.lower()

        return bool(message.data) and (
            "jpeg" in image_format
            or "jpg" in image_format
        )

    @staticmethod
    def stamp_data(stamp: TimeMsg) -> Stamp:

        return {
            "sec": stamp.sec,
            "nanosec": stamp.nanosec,
        }

    def track_data(self, track: TrashTrack) -> TrackMetadata:

        return {
            "track_id": track.track_id,
            "class_id": track.class_id,
            "class_name": track.class_name,
            "confidence": float(track.confidence),
            "bbox": [int(v) for v in track.bbox],
            "depth_m": float(track.depth_m),
            "depth_sample_ratio": float(
                track.depth_sample_ratio
            ),
            "observed": track.observed,
            "last_seen": self.stamp_data(track.last_seen),
        }
