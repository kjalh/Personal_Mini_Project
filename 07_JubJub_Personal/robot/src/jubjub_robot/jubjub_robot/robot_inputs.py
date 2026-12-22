import asyncio
import math
import re
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from builtin_interfaces.msg import Time as TimeMsg
from .collection_geometry import MARKER_BOX_CLASS, MARKER_BOX_RADIUS_M
from .patrol_policy import MIN_DRIVE_VOLTAGE
from .motion_stop import StopMonitor
from .robot_types import DebugFrame, ImageCandidate, MapTrack, Pose, Stamp, TrackMetadata

if TYPE_CHECKING:
    from .robot_ports import TrackReceiver

from geometry_msgs.msg import PointStamped, PoseWithCovarianceStamped, Twist
from hurwan_robot_interfaces.msg import TrashDetectionArray, TrashTrack, TrashTrackArray
from hurwan_robot_interfaces.srv import RefineDepth
from message_filters import Subscriber, TimeSynchronizer
from nav_msgs.msg import OccupancyGrid, Path, Odometry

from rclpy.node import Node
from rclpy.qos import DurabilityPolicy, QoSProfile, qos_profile_sensor_data
from rclpy.time import Time

from sensor_msgs.msg import CameraInfo, CompressedImage
from std_msgs.msg import Bool, UInt16

from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener


KST = timezone(timedelta(hours=9))


def _cached_grid(owner, key: str, msg, builder):
    """Reuse parsed Grid wrappers until a new ROS message arrives."""
    cache = getattr(owner, "_grid_cache", None)
    if cache is not None:
        entry = cache.get(key)
        if entry is not None and entry[0] is msg:
            return entry[1]
    grid = builder(msg)
    if cache is not None:
        cache[key] = (msg, grid)
    return grid


def tf_error_kst(error: Exception) -> str:
    def replace(match: re.Match[str]) -> str:
        when = datetime.fromtimestamp(int(match[1]), KST)
        return f"{when:%Y-%m-%d %H:%M:%S}.{match[2].ljust(9, '0')} KST"

    return re.sub(r"\b(\d{10})\.(\d{1,9})\b", replace, str(error))


class RobotInputs(Node):

    MAX_AGE_SEC = 5.0
    FUTURE_TOLERANCE_SEC = 0.5
    MIN_MOTION_VOLTAGE = MIN_DRIVE_VOLTAGE

    def __init__(self, manager: "TrackReceiver", debug: bool = False) -> None:
        super().__init__("jubjub_robot_inputs")

        self.manager = manager
        self.observation_after_ns = 0
        self.marker_boxes: deque[tuple[float, float]] = deque(maxlen=8)  # map xy of seen drop boxes
        self.last_grasp_failure: str | None = None
        self._last_detection_ns = self._last_track_ns = -1
        self.stop_monitor = StopMonitor()
        self._subscribe_drive_commands()

        # Latest observations
        self.position: Pose | None = None
        self.odom_position: Pose | None = None
        self._local_odom: Pose | None = None
        self._odom_received_at = -math.inf
        self.map_grid: OccupancyGrid | None = None
        self.keepout_mask: OccupancyGrid | None = None
        self.global_costmap: OccupancyGrid | None = None
        self.drop_raw_costmap = None
        self.local_raw_costmap = None
        self._pose_stamp_ns = 0
        self.battery_voltage: float | None = None
        self._jpeg_bytes: bytes | None = None
        self._jpeg_raw = None
        self._grid_cache: dict[str, tuple[object, object]] = {}
        self.latest_plan: tuple[int, list[tuple[float, float]]] | None = None
        self.trail_patrol_id: int | None = None
        self.trail: list[tuple[float, float]] = []
        self.battery_received_at: float = 0.0
        self.lidar_healthy = False
        self.lidar_received_at = 0.0

        self.jpeg_received_at = 0.0
        self.tracks_received_at = 0.0
        self.latest_candidates: list[ImageCandidate] = []
        self.candidate_frames: deque[list[ImageCandidate]] = deque(maxlen=12)
        self._debug_detections = deque(maxlen=32) if debug else None
        self.refine_client = self.create_client(RefineDepth, "/jubjub/refine_depth")
        self.initial_pose_pub = self.create_publisher(PoseWithCovarianceStamped, "/initialpose", 10)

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
        self.create_subscription(Odometry, "/odom", self.on_odom, qos_profile_sensor_data)
        self.create_subscription(OccupancyGrid, "/map", self.on_map,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(Path, "/plan", self.on_plan, 1)
        self.create_subscription(OccupancyGrid, "/keepout_filter_mask", self.on_keepout,
                                 QoSProfile(depth=1, durability=DurabilityPolicy.TRANSIENT_LOCAL))
        self.create_subscription(OccupancyGrid, "/global_costmap/costmap", self.on_global_costmap, 1)
        from nav2_msgs.msg import Costmap
        self.create_subscription(Costmap, "/global_costmap/costmap_raw", self.on_raw_drop_costmap, 1)
        self.create_subscription(Costmap, "/local_costmap/costmap_raw", self.on_local_raw_costmap, 1)
        self.create_subscription(CameraInfo, "/depth_cam/rgb/camera_info", self.on_camera_info, qos_profile_sensor_data)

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
        self.create_subscription(TrashDetectionArray, "/trash_detections", self.on_detections, 10)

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

    def on_map(self, grid: OccupancyGrid) -> None:
        self.map_grid = grid

    def on_keepout(self, grid: OccupancyGrid) -> None:
        self.keepout_mask = grid

    def on_raw_drop_costmap(self, grid) -> None:
        self.drop_raw_costmap = grid

    def on_local_raw_costmap(self, grid) -> None:
        self.local_raw_costmap = grid

    def navigation_snapshot(self, after_ns=0):
        """Fresh map TF, odometry and published global costmap after a turn."""
        if not self.motion_ready() or not self.local_odom_ready():
            return None
        cost = self.global_costmap
        if cost is None or cost.header.frame_id != "map":
            return None
        stamp = lambda t: t.sec*10**9+t.nanosec
        now = self.get_clock().now().nanoseconds
        if (not 0 <= now-stamp(cost.header.stamp) <= 1_500_000_000
                or stamp(cost.header.stamp) < after_ns
                or not 0 <= now-self._pose_stamp_ns <= 500_000_000
                or self._pose_stamp_ns < after_ns-300_000_000):
            return None
        return dict(self.position)

    def navigation_grids(self):
        """Escape/alternate poses require independent local obstacle evidence."""
        from .navigation_geometry import raw_grid
        from .patrol_goal import Grid
        local = getattr(self, "local_raw_costmap", None)
        cost = self.global_costmap
        if (local is None or cost is None or self.map_grid is None or self.keepout_mask is None
                or not self.local_odom_ready() or not self.motion_ready()):
            return None
        now = self.get_clock().now().nanoseconds
        age = lambda g: now-(g.header.stamp.sec*10**9+g.header.stamp.nanosec)
        if not (0 <= age(local) <= 750_000_000 and 0 <= age(cost) <= 1_500_000_000
                and 0 <= now-self._pose_stamp_ns <= 500_000_000):
            return None
        try:
            return (
                _cached_grid(self, "keepout_mask", self.keepout_mask, Grid),
                _cached_grid(self, "global_costmap", cost, Grid),
                _cached_grid(self, "map_grid", self.map_grid, Grid),
                _cached_grid(self, "local_raw_costmap", local, raw_grid),
            )
        except (ValueError, TypeError, OverflowError):
            return None

    def raw_drop_path_clear(self, path) -> bool:
        """#331 recorded raw Nav2 costs. Values 253..255 are inscribed, lethal or unknown."""
        from types import SimpleNamespace
        from .patrol_goal import Grid
        grid = self.drop_raw_costmap
        if grid is None or not self.is_fresh(grid.header.stamp):
            return False
        def _build_raw(msg):
            meta = msg.metadata
            info = SimpleNamespace(width=meta.size_x, height=meta.size_y,
                                   origin=meta.origin, resolution=meta.resolution)
            return Grid(SimpleNamespace(header=msg.header, info=info, data=msg.data))
        try:
            raw = _cached_grid(self, "drop_raw_costmap", grid, _build_raw)
            return bool(path) and all(0 <= raw.sample(x, y) < 253 for x, y in path)
        except (ValueError, TypeError, OverflowError):
            return False

    def on_global_costmap(self, grid: OccupancyGrid) -> None:
        self.global_costmap = grid

    def on_plan(self, message: Path) -> None:
        patrol_id = self.manager.patrol_id
        if patrol_id is None or message.header.frame_id != "map" or not self.is_fresh(message.header.stamp):
            return
        points = [(p.pose.position.x, p.pose.position.y) for p in message.poses]
        if all(math.isfinite(x) and math.isfinite(y) for x, y in points):
            self.latest_plan = (patrol_id, points)

    def on_camera_info(self, message: CameraInfo) -> None:
        self._refinement_camera_info = message
        if message.width > 0 and message.height > 0:
            self.manager.image_size = (message.width, message.height)
            fx, fy = float(message.k[0]), float(message.k[4])
            self.manager.camera_focal_px = (
                (fx, fy) if all(math.isfinite(v) and v > 0 for v in (fx, fy)) else None
            )

    @property
    def jpeg(self) -> bytes | None:
        if self._jpeg_bytes is None and self._jpeg_raw is not None:
            self._jpeg_bytes = bytes(self._jpeg_raw)
            self._jpeg_raw = None
        return self._jpeg_bytes

    @jpeg.setter
    def jpeg(self, value: bytes | None) -> None:
        self._jpeg_bytes = value
        self._jpeg_raw = None

    def on_image(self, message: CompressedImage) -> None:
        if self.is_jpeg(message):
            self._jpeg_raw = message.data
            self._jpeg_bytes = None
            self.jpeg_received_at = time.monotonic()
            frames = getattr(self, "release_frames", None)
            if frames is not None and self.is_fresh(message.header.stamp):
                stamp = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
                if not frames or stamp > frames[-1][0]:
                    frames.append((stamp, self.jpeg))

    # ----------------------------------------
    # Trash tracks
    # ----------------------------------------

    def begin_observation(self) -> None:
        """Exclude queued frames captured before the base/arm stopped moving."""
        self.observation_after_ns = self.get_clock().now().nanoseconds
        self.latest_candidates = []
        self.candidate_frames.clear()

    def on_detections(self, message: TrashDetectionArray) -> None:
        # Debug overlays follow the camera capture even when collection intentionally
        # ignores frames captured before its current observation window.
        fresh = None
        cached = getattr(self, "_debug_detections", None)
        if cached is not None:
            fresh = self.is_fresh(message.header.stamp)
            if fresh:
                cached.append((self.stamp_data(message.header.stamp), message.header.frame_id, [
                    dict(class_id=int(d.class_id), class_name=d.class_name, confidence=float(d.confidence),
                         bbox=[int(v) for v in d.bbox], has_depth=bool(d.has_depth), depth_m=float(d.depth_m))
                    for d in message.detections]))
        capture_ns = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
        if (capture_ns < self.observation_after_ns
                or capture_ns <= getattr(self, "_last_detection_ns", -1)
                or not (self.is_fresh(message.header.stamp) if fresh is None else fresh)):
            return
        # Empty frames also count as evidence during pick verification.
        self._last_detection_ns = capture_ns
        stamp = self.stamp_data(message.header.stamp)
        candidates: list[ImageCandidate] = [
            {"stamp": stamp, "frame_id": message.header.frame_id,
             "bbox": [int(v) for v in d.bbox], "class_id": d.class_id,
             "class_name": d.class_name, "confidence": float(d.confidence),
             "depth_sample_ratio": float(d.depth_sample_ratio), "has_depth": bool(d.has_depth),
             "depth_m": float(d.depth_m)}
            for d in message.detections if d.class_name != MARKER_BOX_CLASS
        ]
        self.latest_candidates = candidates
        self.candidate_frames.append(candidates)
        self.manager.update_candidates(candidates)

    def candidate_for_track(self, track: MapTrack) -> ImageCandidate | None:
        return next((c for frame in reversed(self.candidate_frames) for c in frame
                     if c["stamp"] == track["last_seen"] and c["bbox"] == track["bbox"]
                     and c["class_id"] == track["class_id"]), None)

    def candidate_matches_reference(self, candidate: ImageCandidate, reference: MapTrack,
                                    *, tolerance_m: float = .06) -> bool:
        """Project the stored floor point with TF at this camera capture, not its old image box."""
        info = getattr(self, "_refinement_camera_info", None)
        if (not math.isfinite(tolerance_m) or not .0 < tolerance_m <= .30
                or info is None or not self.is_track_fresh(candidate["stamp"])
                or not candidate.get("frame_id") or info.header.frame_id != candidate["frame_id"]):
            return False
        local = all(k in reference and math.isfinite(reference[k]) for k in ("odom_x", "odom_y", "odom_z"))
        keys = ("odom_x", "odom_y", "odom_z") if local else ("x", "y", "z")
        try:
            stamp = TimeMsg(**candidate["stamp"])
            pt = PointStamped()
            pt.header.frame_id = "odom" if local else "map"
            pt.header.stamp = stamp
            pt.point.x, pt.point.y, pt.point.z = [reference[k] for k in keys]
            tf = self.tf_buffer.lookup_transform(candidate["frame_id"], pt.header.frame_id, Time.from_msg(stamp))
            camera = do_transform_point(pt, tf).point
            fx, fy, cx, cy = info.k[0], info.k[4], info.k[2], info.k[5]
            if not all(math.isfinite(v) for v in (fx, fy, cx, cy, camera.x, camera.y, camera.z)):
                return False
            if min(fx, fy) <= 0 or camera.z <= .05:
                return False
            u, v = fx*camera.x/camera.z+cx, fy*camera.y/camera.z+cy
            x1,y1,x2,y2 = candidate["bbox"]
            # Six centimetres allows a point on another part of the same object.
            # Post-contact side retries already allow a displaced floor target
            # within 30 cm. The calibrated 3D shift is checked again by the manager.
            cap = 50. if tolerance_m <= .06 else max(info.width, info.height)
            margin = min(cap, max(fx, fy)*tolerance_m/camera.z)
            return (0 <= u < info.width and 0 <= v < info.height
                    and x1-margin <= u <= x2+margin and y1-margin <= v <= y2+margin)
        except (TransformException, ValueError, TypeError, KeyError):
            return False

    async def refine_candidate(self, candidate: ImageCandidate) -> MapTrack | None:
        if not self.is_track_fresh(candidate["stamp"]) or not self.refine_client.service_is_ready():
            return None
        previous = getattr(self, "_pending_refine_future", None)
        if previous is not None and not previous.done():
            self.get_logger().info("depth_service_busy")
            return None
        from .navigator import await_ros_future
        request = RefineDepth.Request()
        request.image_header.frame_id = candidate["frame_id"]
        request.image_header.stamp = TimeMsg(**candidate["stamp"])
        request.bbox = candidate["bbox"]
        request.plan_grasp = False
        request.include_map = False
        started = time.monotonic()
        pending = {"timed_out": False}
        key = "%s.%09d" % (request.image_header.stamp.sec, request.image_header.stamp.nanosec)
        self.get_logger().info("depth_service_started capture=%s timeout_s=5" % key)
        try:
            future = self.refine_client.call_async(request)
            self._pending_refine_future = future
            def completed(_future):
                if pending["timed_out"]:
                    self.get_logger().warning("depth_service_late capture=%s elapsed_ms=%.1f" %
                                              (key, 1000*(time.monotonic()-started)))
            future.add_done_callback(completed)
            response = await asyncio.wait_for(await_ros_future(future), 5.0)
            self.get_logger().info("depth_service_response capture=%s elapsed_ms=%.1f" %
                                   (key, 1000*(time.monotonic()-started)))
            if not self.is_track_fresh(candidate["stamp"]):
                self.get_logger().info("depth_frame_stale_after_service")
                return None
            if response is None or not response.success:
                self.get_logger().warning(f"Depth refinement failed: {response.reason if response else 'no_response'}")
                return None
            transform = self.tf_buffer.lookup_transform(
                "map", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
            point = do_transform_point(PointStamped(header=request.image_header,
                                                    point=response.point_camera), transform).point
        except asyncio.CancelledError:
            pending["timed_out"] = True
            self.get_logger().warning("depth_service_cancelled capture=%s elapsed_ms=%.1f" %
                                      (key, 1000*(time.monotonic()-started)))
            raise
        except Exception as error:
            pending["timed_out"] = isinstance(error, asyncio.TimeoutError)
            self.get_logger().warning("Depth refinement unavailable: type=%s elapsed_ms=%.1f capture=%s detail=%s" %
                (type(error).__name__, 1000*(time.monotonic()-started), key, tf_error_kst(error)))
            return None
        if not all(math.isfinite(v) for v in (point.x, point.y, point.z, response.depth_m)):
            return None
        odom = {}
        try:
            transform = self.tf_buffer.lookup_transform(
                "odom", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
            local = do_transform_point(PointStamped(header=request.image_header,
                                                    point=response.point_camera), transform).point
            if all(math.isfinite(v) for v in (local.x, local.y, local.z)):
                odom = dict(odom_x=local.x, odom_y=local.y, odom_z=local.z)
        except TransformException:
            pass
        return {**odom, "track_id": -(candidate["stamp"]["sec"] * 10**9 + candidate["stamp"]["nanosec"]),
                "class_id": candidate["class_id"], "class_name": candidate["class_name"],
                "material": candidate["class_name"], "confidence": candidate["confidence"],
                "bbox": candidate["bbox"], "depth_m": float(response.depth_m),
                "depth_sample_ratio": candidate["depth_sample_ratio"], "observed": True,
                "last_seen": candidate["stamp"], "x": point.x, "y": point.y, "z": point.z}

    async def grasp_point(self, track: MapTrack) -> tuple[dict[str, float], float, float] | None:
        """Request one cached depth frame and return a measured grasp point and axis angle."""
        # Requests are serialized by the collection manager. Keep a refusal
        # distinct from a legacy adapter with no geometry service.
        self.last_grasp_failure = None

        def reject(reason):
            self.last_grasp_failure = reason
            self.get_logger().info(f"Grasp surface unavailable: {reason}")
            return None

        candidate = self.candidate_for_track(track)
        if candidate is None:
            return reject(f"grasp_frame_missing track={track.get('track_id')}")
        if not self.refine_client.service_is_ready():
            return reject("grasp_service_unavailable")
        previous = getattr(self, "_pending_refine_future", None)
        if previous is not None and not previous.done():
            return reject("grasp_service_busy")
        from .navigator import await_ros_future
        request = RefineDepth.Request()
        request.image_header.frame_id = candidate["frame_id"]
        request.image_header.stamp = TimeMsg(**candidate["stamp"])
        request.bbox = candidate["bbox"]
        request.plan_grasp = True
        request.include_map = False
        started = time.monotonic()
        pending = {"timed_out": False}
        key = "%s.%09d" % (request.image_header.stamp.sec, request.image_header.stamp.nanosec)
        self.get_logger().info("grasp_service_started capture=%s track=%s timeout_s=5" % (key, track.get("track_id")))
        try:
            future = self.refine_client.call_async(request)
            self._pending_refine_future = future
            def completed(_future):
                if pending["timed_out"]:
                    self.get_logger().warning("grasp_service_late capture=%s elapsed_ms=%.1f" %
                                              (key, 1000*(time.monotonic()-started)))
            future.add_done_callback(completed)
            response = await asyncio.wait_for(await_ros_future(future), 5.0)
            self.get_logger().info("grasp_service_response capture=%s elapsed_ms=%.1f" %
                                   (key, 1000*(time.monotonic()-started)))
            if not self.is_track_fresh(candidate["stamp"]):
                return reject("grasp_frame_stale_after_service")
            if response is None or not response.success or not response.grasp_valid:
                reason = response.reason if response and response.reason else "grasp_response_missing_reason"
                return reject(reason)
            transform = self.tf_buffer.lookup_transform(
                "map", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
            origin = PointStamped(header=request.image_header, point=response.grasp_point_camera)
            endpoint = PointStamped(header=request.image_header)
            endpoint.point.x = origin.point.x + response.grasp_axis_camera.x * .05
            endpoint.point.y = origin.point.y + response.grasp_axis_camera.y * .05
            endpoint.point.z = origin.point.z + response.grasp_axis_camera.z * .05
            position = do_transform_point(origin, transform).point
            end = do_transform_point(endpoint, transform).point
            angle = math.atan2(end.y - position.y, end.x - position.x)
            values = (position.x, position.y, position.z, angle, response.grasp_width_m)
            if not all(math.isfinite(value) for value in values):
                return reject("grasp_geometry_nonfinite")
            if not .025 - 1e-6 <= response.grasp_width_m <= .105 + 1e-6:
                return reject(f"grasp_width_out_of_range width={response.grasp_width_m:.3f}")
            if math.hypot(end.x - position.x, end.y - position.y) < .025:
                return reject("grasp_axis_horizontal_short")
            shift = math.dist((position.x, position.y), (track["x"], track["y"]))
            if shift > .06:
                return reject(f"grasp_point_shift_m={shift:.3f} limit=0.060")
            if not 0 <= position.z <= .14:
                return reject(f"grasp_height_m={position.z:.3f} limit=0-0.140")
            grasp_data: dict[str, float] = {"x": position.x, "y": position.y, "z": position.z}
            try:
                odom_tf = self.tf_buffer.lookup_transform(
                    "odom", candidate["frame_id"], Time.from_msg(request.image_header.stamp))
                odom_pos = do_transform_point(origin, odom_tf).point
                odom_end = do_transform_point(endpoint, odom_tf).point
                odom_angle = math.atan2(odom_end.y - odom_pos.y, odom_end.x - odom_pos.x)
                if all(math.isfinite(v) for v in (odom_pos.x, odom_pos.y, odom_pos.z, odom_angle)):
                    grasp_data["odom_x"] = odom_pos.x
                    grasp_data["odom_y"] = odom_pos.y
                    grasp_data["odom_z"] = odom_pos.z
                    grasp_data["odom_axis"] = odom_angle
            except TransformException:
                pass
            return grasp_data, angle, response.grasp_width_m
        except asyncio.CancelledError:
            pending["timed_out"] = True
            self.get_logger().warning("grasp_service_cancelled capture=%s elapsed_ms=%.1f" %
                                      (key, 1000*(time.monotonic()-started)))
            raise
        except Exception as error:
            pending["timed_out"] = isinstance(error, asyncio.TimeoutError)
            self.last_grasp_failure = "grasp_service_timeout" if pending["timed_out"] else "grasp_service_error"
            self.get_logger().warning("Grasp point unavailable: type=%s elapsed_ms=%.1f capture=%s detail=%s" %
                (type(error).__name__, 1000*(time.monotonic()-started), key, tf_error_kst(error)))
            return None

    def on_tracks(self, message: TrashTrackArray) -> None:
        capture_ns = message.header.stamp.sec * 10**9 + message.header.stamp.nanosec
        if capture_ns < self.observation_after_ns or capture_ns <= getattr(self, "_last_track_ns", -1):
            return

        if (
            message.header.frame_id != "odom"
            or not self.is_fresh(message.header.stamp)
        ):
            self.clear_tracks()
            return

        self._last_track_ns = capture_ns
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
            now = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            self.get_logger().warning(
                f"{now} KST Track TF odom->map unavailable: {tf_error_kst(error)}",
                throttle_duration_sec=5.0,
            )
            self.clear_tracks()
            return

        tracks: list[MapTrack] = []

        for track in message.tracks:
            if track.last_seen.sec*10**9 + track.last_seen.nanosec < self.observation_after_ns:
                continue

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
                "odom_x": float(track.position.x),
                "odom_y": float(track.position.y),
                "odom_z": float(track.position.z),
            }
            if track.class_name == MARKER_BOX_CLASS:
                if track.observed:
                    self.remember_marker_box(point.x, point.y)
                continue
            tracks.append(data)

        # The marker is unreadable from some views. Keep excluding the place where it was seen.
        for data in tracks:
            data["near_marker_box"] = any(
                math.hypot(data["x"] - x, data["y"] - y) <= MARKER_BOX_RADIUS_M for x, y in self.marker_boxes)

        self.tracks_received_at = time.monotonic()
        self.manager.update_tracks(tracks)

    def remember_marker_box(self, x: float, y: float) -> None:
        near = next((box for box in self.marker_boxes
                     if math.hypot(box[0] - x, box[1] - y) <= MARKER_BOX_RADIUS_M / 2), None)
        if near is None:
            self.get_logger().info(f"marker_box_seen map=({x:.2f},{y:.2f}); excluded from pickup")
        else:
            self.marker_boxes.remove(near)
        self.marker_boxes.append((x, y))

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

        matched = next((rows for stamp, frame, rows in reversed(getattr(self, "_debug_detections", None) or ())
                        if stamp == self.stamp_data(image.header.stamp) and frame == image.header.frame_id), None)
        return {
            **({"detections": matched} if matched is not None else {}),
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
                for track in tracks.tracks if track.observed and track.last_seen == image.header.stamp
            ],
        }

    # ----------------------------------------
    # Robot pose
    # ----------------------------------------

    def paired_pose(self):
        if not self.local_odom_ready():
            return None
        try:
            base = self.tf_buffer.lookup_transform("map", "base_footprint", Time())
            stamp = base.header.stamp
            ns = stamp.sec*10**9 + stamp.nanosec
            if not 0 <= self.get_clock().now().nanoseconds-ns <= 350_000_000:
                return None
            odom = self.tf_buffer.lookup_transform("odom", "base_footprint", Time.from_msg(stamp))
        except TransformException:
            return None

        def planar(tf):
            p, q = tf.transform.translation, tf.transform.rotation
            return dict(x=p.x, y=p.y, yaw=math.atan2(2*(q.w*q.z+q.x*q.y),1-2*(q.y*q.y+q.z*q.z)))

        pair = ns, planar(base), planar(odom)
        return pair if all(math.isfinite(v) for pose in pair[1:] for v in pose.values()) else None

    def refresh_pose(self) -> None:
        # Wheel odometry has its own freshness. AMCL can stop updating during
        # a lidar reconnect without invalidating a new wheel sample.
        independent = RobotInputs.local_odom_ready(self)
        self.odom_position = dict(self._local_odom) if independent else None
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
        self._pose_stamp_ns = transform.header.stamp.sec*10**9 + transform.header.stamp.nanosec
        if not independent:
            try:
                odom_tf = self.tf_buffer.lookup_transform("odom", "base_footprint", Time())
                if self.is_fresh(odom_tf.header.stamp):
                    ot = odom_tf.transform.translation
                    oq = odom_tf.transform.rotation
                    oyaw = math.atan2(2 * (oq.w * oq.z + oq.x * oq.y),
                                      1 - 2 * (oq.y * oq.y + oq.z * oq.z))
                    if all(math.isfinite(v) for v in (ot.x, ot.y, oyaw)):
                        self.odom_position = {"x": ot.x, "y": ot.y, "yaw": oyaw}
            except TransformException:
                pass

    def ready(self) -> bool:

        self.refresh_pose()

        return self.position is not None and RobotInputs.battery_ready(self)

    def battery_ready(self) -> bool:
        """Fresh battery feedback. Independent of the map pose, so it can be reported without one."""
        return (
            self.battery_voltage is not None
            and time.monotonic() - self.battery_received_at <= self.MAX_AGE_SEC
            and 0 < self.battery_voltage <= 100
        )

    def local_odom_ready(self) -> bool:
        return (getattr(self, "_local_odom", None) is not None
                and 0 <= time.monotonic() - getattr(self, "_odom_received_at", -math.inf) <= .3)

    def lidar_block_reason(self) -> str | None:
        if time.monotonic() - self.lidar_received_at > 3.0:
            return "lidar_heartbeat_missing"
        if not self.lidar_healthy:
            return "lidar_unhealthy"
        return None

    def sort_local_block_reason(self) -> str | None:
        if not RobotInputs.battery_ready(self):
            return "battery_feedback_unavailable"
        if self.battery_voltage < self.MIN_MOTION_VOLTAGE:
            return "low_battery"
        if not self.local_odom_ready():
            return "odometry_unavailable"
        return None

    def motion_ready(self) -> bool:
        return self.motion_block_reason() is None

    def motion_block_reason(self) -> str | None:
        if not self.ready():
            return "pose_or_battery_unavailable"
        if self.battery_voltage < self.MIN_MOTION_VOLTAGE:
            return "low_battery"
        return RobotInputs.lidar_block_reason(self)

    # ----------------------------------------
    # Utility methods
    # ----------------------------------------

    def is_fresh(self, stamp: TimeMsg) -> bool:

        now_ns = self.get_clock().now().nanoseconds
        source_ns = stamp.sec * 1_000_000_000 + stamp.nanosec
        age = (now_ns - source_ns) * 1e-9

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

    def _subscribe_drive_commands(self) -> None:
        # The chassis controller accepts both ROS entry points.
        for topic in ("/cmd_vel", "/controller/cmd_vel"):
            self.create_subscription(Twist, topic, self.on_velocity, qos_profile_sensor_data)

    def on_velocity(self, message: Twist) -> None:
        self.stop_monitor.command(time.monotonic(), message.linear.x, message.linear.y, message.angular.z)

    def on_odom(self, message: Odometry) -> None:
        stamp = message.header.stamp.sec*10**9 + message.header.stamp.nanosec
        age = (self.get_clock().now().nanoseconds-stamp)/1e9
        if not -.1 <= age <= .3:
            return
        p, q, v = message.pose.pose.position, message.pose.pose.orientation, message.twist.twist
        yaw = math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))
        if not .95 <= math.hypot(q.x, q.y, q.z, q.w) <= 1.05:
            self.odom_position = None
            self._local_odom = None
            self._odom_received_at = -math.inf
            self.stop_monitor.invalidate()
            return
        if self.stop_monitor.update(stamp, time.monotonic(), p.x, p.y, yaw,
                                    v.linear.x, v.linear.y, v.angular.z):
            self._local_odom = {"x": float(p.x), "y": float(p.y), "yaw": float(yaw)}
            self._odom_received_at = time.monotonic()
            self.odom_position = dict(self._local_odom)


    async def wait_stopped(self, timeout: float = 3.0) -> bool:
        started = time.monotonic()
        while time.monotonic()-started < timeout:
            if self.stop_monitor.stopped(started, time.monotonic()):
                self.get_logger().info('base_stop_confirmed stationary_window_s=0.5')
                return True
            await asyncio.sleep(.05)
        self.get_logger().warning('base_stop_unconfirmed: odometry stale or base still moving')
        return False

    def set_initial_pose(self, x: float, y: float, yaw: float = 0.0) -> None:
        """Publish AMCL initial pose to /initialpose (for server pose_reset command)."""
        msg = PoseWithCovarianceStamped()
        msg.header.frame_id = "map"
        msg.header.stamp = self.get_clock().now().to_msg()
        msg.pose.pose.position.x = float(x)
        msg.pose.pose.position.y = float(y)
        msg.pose.pose.orientation.z = math.sin(float(yaw) / 2.0)
        msg.pose.pose.orientation.w = math.cos(float(yaw) / 2.0)
        msg.pose.covariance[0] = 0.25
        msg.pose.covariance[7] = 0.25
        msg.pose.covariance[35] = 0.07
        self.initial_pose_pub.publish(msg)
        self.get_logger().info(f"Published /initialpose ({x:.3f}, {y:.3f}, yaw={yaw:.3f})")

    def reset_trail(self, patrol_id: int | None = None) -> None:
        self.trail_patrol_id = patrol_id
        self.trail = []

    def record_trail(self, patrol_id: int, step_m: float = 0.2) -> list[tuple[float, float]] | None:
        if self.position is None:
            return None
        if self.trail_patrol_id != patrol_id:
            self.trail_patrol_id = patrol_id
            self.trail = []
        pt = (round(float(self.position["x"]), 3), round(float(self.position["y"]), 3))
        if not self.trail or math.dist(self.trail[-1], pt) >= step_m:
            self.trail.append(pt)
            return list(self.trail)
        return None

