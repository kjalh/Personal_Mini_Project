import math
import time
from threading import Thread
from builtin_interfaces.msg import Time as TimeMsg

from dataclasses import dataclass

import rclpy

from rclpy.executors import SingleThreadedExecutor
from rclpy.node import Node
from rclpy.qos import QoSProfile, ReliabilityPolicy
from rclpy.time import Time

from geometry_msgs.msg import Point, PointStamped

from tf2_ros import (
    Buffer,
    TransformListener,
    TransformException,
)
from tf2_geometry_msgs import do_transform_point

from hurwan_robot_interfaces.msg import (
    TrashDetection,
    TrashDetectionArray,
    TrashTrack,
    TrashTrackArray,
)


@dataclass
class TrackState:
    message: TrashTrack
    last_seen_at: float


def calibrate_debug_depth(measured, prediction):
    """Keep the existing debug import working."""
    from .depth_calibration import calibrate_depth
    return calibrate_depth(measured, prediction)


class TrashTracker(Node):

    def __init__(self) -> None:
        super().__init__("trash_tracker")

        # Parameters
        self.declare_parameter("match_distance_m", 0.35)
        self.declare_parameter("track_ttl_sec", 5.0)
        self._match_distance_m = float(self.get_parameter("match_distance_m").value)
        self._track_ttl_sec = float(self.get_parameter("track_ttl_sec").value)
        self.add_on_set_parameters_callback(self._on_parameters_set)

        # Tracking state
        self.next_track_id = 1
        self.tracks: dict[int, TrackState] = {}
        self.pending_detection: TrashDetectionArray | None = None
        self.pending_since = 0.0
        self.pending_tf_error: str | None = None
        self.last_processed_stamp = 0

        # TF
        self.tf_buffer = Buffer()
        self.tf_node = Node("trash_tracker_tf")
        self.tf_listener = TransformListener(
            self.tf_buffer, self.tf_node,
            qos=QoSProfile(depth=10, reliability=ReliabilityPolicy.BEST_EFFORT),
        )
        self.tf_executor = SingleThreadedExecutor()
        self.tf_executor.add_node(self.tf_node)
        self.tf_thread = Thread(target=self.tf_executor.spin, daemon=True)
        self.tf_thread.start()

        # Publisher / Subscriber
        self.track_pub = self.create_publisher(
            TrashTrackArray,
            "/trash_tracks",
            10,
        )

        self.create_subscription(
            TrashDetectionArray,
            "/trash_detections",
            self.on_detections,
            10,
        )
        self.create_timer(.02, self.retry_pending)

        self.get_logger().info("TrashTracker started")

    def _on_parameters_set(self, params):
        from rcl_interfaces.msg import SetParametersResult

        for param in params:
            if param.name == "match_distance_m":
                self._match_distance_m = float(param.value)
            elif param.name == "track_ttl_sec":
                self._track_ttl_sec = float(param.value)
        return SetParametersResult(successful=True)

    # ----------------------------------------
    # Main callback
    # ----------------------------------------

    def on_detections(self, message: TrashDetectionArray) -> None:
        if not self._process_detections(message):
            self.pending_detection = message
            self.pending_since = time.monotonic()

    def retry_pending(self) -> None:
        message = self.pending_detection
        if message is None:
            return
        stamp = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
        if stamp <= self.last_processed_stamp:
            self.pending_detection = None
            return
        if time.monotonic() - self.pending_since > .25:
            self.get_logger().warning(
                f"TF unavailable after 0.25 s: {self.pending_tf_error}",
                throttle_duration_sec=5.0,
            )
            self.pending_detection = None
            return
        if self._process_detections(message):
            self.pending_detection = None

    def _process_detections(self, message: TrashDetectionArray) -> bool:
        stamp = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
        if stamp <= self.last_processed_stamp:
            return True

        now = time.monotonic()

        # 1. Transform detections into odom
        observations = self.transform_detections(message)

        if observations is None:
            return False
        self.last_processed_stamp = stamp

        # 2. Remove expired tracks
        self.remove_expired_tracks(now)

        # 3. Mark existing tracks as unobserved
        for state in self.tracks.values():
            state.message.observed = False

        # 4. Match observations with existing tracks
        matches = self.match_tracks(observations)

        # 5. Update matched tracks or create new tracks
        for index, (detection, point) in enumerate(
            observations
        ):

            track_id = matches.get(index)

            if track_id is None:
                track_id = self.next_track_id
                self.next_track_id += 1

            self.update_track(
                track_id,
                detection,
                point,
                message.header.stamp,
                now,
            )

        # 6. Publish current tracking state
        self.publish_tracks(message.header.stamp)
        return True

    # ----------------------------------------
    # Coordinate transformation
    # ----------------------------------------

    def transform_detections(self, message: TrashDetectionArray) -> list[tuple[TrashDetection, Point]] | None:

        detections = [
            detection
            for detection in message.detections
            if detection.has_depth
            and detection.has_point_camera
        ]

        if not detections:
            return []

        try:
            transform = self.tf_buffer.lookup_transform(
                "odom",
                message.header.frame_id,
                Time.from_msg(message.header.stamp),
            )

        except TransformException as error:
            self.pending_tf_error = str(error)
            return None

        observations: list[tuple[TrashDetection, Point]] = []

        for detection in detections:

            stamped_point = PointStamped(
                header=message.header,
                point=detection.point_camera,
            )

            point = do_transform_point(
                stamped_point,
                transform,
            ).point

            if not all(
                math.isfinite(value)
                for value in (point.x, point.y, point.z)
            ):
                continue

            observations.append(
                (detection, point)
            )

        return observations

    # ----------------------------------------
    # Remove expired tracks
    # ----------------------------------------

    def remove_expired_tracks(self, now: float) -> None:

        ttl = getattr(self, "_track_ttl_sec", None)
        if ttl is None:
            ttl = self.get_parameter("track_ttl_sec").value

        expired_ids = [
            track_id
            for track_id, state in self.tracks.items()
            if now - state.last_seen_at > ttl
        ]

        for track_id in expired_ids:
            del self.tracks[track_id]

    # ----------------------------------------
    # Match observations to tracks
    # ----------------------------------------

    def match_tracks(self, observations: list[tuple[TrashDetection, Point]]) -> dict[int, int]:

        threshold = getattr(self, "_match_distance_m", None)
        if threshold is None:
            threshold = self.get_parameter("match_distance_m").value
        threshold_sq = threshold * threshold

        candidates: list[tuple[float, int, int]] = []

        for index, (detection, point) in enumerate(
            observations
        ):
            px, py, pz = point.x, point.y, point.z
            cls_id = detection.class_id

            for track_id, state in self.tracks.items():

                track = state.message

                if track.class_id != cls_id:
                    continue

                tp = track.position
                dx = px - tp.x
                dy = py - tp.y
                dz = pz - tp.z
                dist_sq = dx * dx + dy * dy + dz * dz

                if dist_sq <= threshold_sq:

                    candidates.append(
                        (dist_sq, index, track_id)
                    )

        candidates.sort()

        matches: dict[int, int] = {}
        used_track_ids: set[int] = set()

        for distance, index, track_id in candidates:

            if index in matches:
                continue

            if track_id in used_track_ids:
                continue

            matches[index] = track_id
            used_track_ids.add(track_id)

        return matches

    # ----------------------------------------
    # Update or create a track
    # ----------------------------------------

    def update_track(
        self,
        track_id: int,
        detection: TrashDetection,
        point: Point,
        stamp: TimeMsg,
        now: float,
    ) -> None:

        track = TrashTrack()

        track.track_id = track_id
        track.class_id = detection.class_id
        track.class_name = detection.class_name
        track.confidence = detection.confidence

        track.bbox = [int(v) for v in detection.bbox]
        track.depth_m = detection.depth_m
        track.depth_sample_ratio = (
            detection.depth_sample_ratio
        )

        track.position = point

        track.observed = True
        track.last_seen = stamp

        self.tracks[track_id] = TrackState(
            message=track,
            last_seen_at=now,
        )

    # ----------------------------------------
    # Publish tracks
    # ----------------------------------------

    def publish_tracks(self, stamp: TimeMsg) -> None:

        output = TrashTrackArray()

        output.header.stamp = stamp
        output.header.frame_id = "odom"

        output.tracks = [
            state.message
            for state in self.tracks.values()
        ]

        self.track_pub.publish(output)

    # ----------------------------------------
    # Distance calculation
    # ----------------------------------------

    @staticmethod
    def distance(a: Point, b: Point) -> float:

        return math.sqrt(
            (a.x - b.x) ** 2
            + (a.y - b.y) ** 2
            + (a.z - b.z) ** 2
        )


def main(args: list[str] | None = None) -> None:

    rclpy.init(args=args)
    node = None

    try:
        node = TrashTracker()
        rclpy.spin(node)

    except KeyboardInterrupt:
        pass

    finally:
        if node is not None:
            node.tf_executor.shutdown()
            node.tf_thread.join()
            del node.tf_listener
            node.tf_node.destroy_node()
            node.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
