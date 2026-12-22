import math
import time
from collections import deque
from pathlib import Path

import cv2
import numpy as np
from numpy.typing import NDArray
from typing import Any
from std_msgs.msg import Header
import rclpy

from cv_bridge import CvBridge
from geometry_msgs.msg import Point
from message_filters import (
    Subscriber,
    ApproximateTimeSynchronizer,
)
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import (
    Image,
    CameraInfo,
    CompressedImage,
)
from hurwan_robot_interfaces.msg import (
    TrashDetection,
    TrashDetectionArray,
)
from hurwan_robot_interfaces.srv import RefineDepth
from ultralytics import YOLO
from .depth_calibration import calibrate_depth
from .bin_sorter import box_marker_centers
from .collection_geometry import MARKER_BOX_CLASS, MARKER_BOX_CLASS_ID
from .grasp_surface import choose_grasp

_ONNX_SCALE = np.array(
    [1.0 / (255.0 * 0.229), 1.0 / (255.0 * 0.224), 1.0 / (255.0 * 0.225)],
    dtype=np.float32,
)
_ONNX_BIAS = np.array(
    [-0.485 / 0.229, -0.456 / 0.224, -0.406 / 0.225],
    dtype=np.float32,
)


class TrashDetector(Node):

    def __init__(self) -> None:
        super().__init__("trash_detector")

        # Parameters
        self.declare_parameter("model_path", "")
        self.declare_parameter("confidence", 0.4)
        self.declare_parameter("max_hz", 4.0)
        self.declare_parameter("depth_unit_m", 0.001)
        self.declare_parameter("min_depth_ratio", 0.3)
        self.declare_parameter("debug", False)
        self.declare_parameter("depth_model_path", "~/hurwan_ws/models/indoor_small.onnx")

        self.declare_parameter(
            "rgb_topic", "/depth_cam/rgb/image_raw"
        )
        self.declare_parameter(
            "depth_topic", "/depth_cam/depth/image_raw"
        )
        self.declare_parameter(
            "info_topic", "/depth_cam/rgb/camera_info"
        )

        self._confidence = float(self.get_parameter("confidence").value)
        self._max_hz = float(self.get_parameter("max_hz").value)
        self._depth_unit_m = float(self.get_parameter("depth_unit_m").value)
        self._min_depth_ratio = float(self.get_parameter("min_depth_ratio").value)
        self._depth_model_path = str(self.get_parameter("depth_model_path").value)
        self._cam_proj_cache = None
        self.add_on_set_parameters_callback(self._on_parameters_set)

        model_path = self.get_parameter("model_path").value

        if not model_path:
            raise ValueError("model_path is required")

        self.model = YOLO(model_path, task="detect")
        self.bridge = CvBridge()
        self.last_inference_at: float | None = None
        self.depth_model = None
        self.frame_cache = deque(maxlen=12)
        self.create_service(RefineDepth, "/jubjub/refine_depth", self.refine_depth)

        # Publishers
        self.detection_pub = self.create_publisher(
            TrashDetectionArray,
            "/trash_detections",
            10,
        )

        self.debug_pub = None

        if self.get_parameter("debug").value:
            self.debug_pub = self.create_publisher(
                CompressedImage,
                "/trash_debug/image",
                10,
            )

        # Subscribers
        self.rgb_sub = Subscriber(
            self,
            Image,
            self.get_parameter("rgb_topic").value,
            qos_profile=qos_profile_sensor_data,
        )

        self.depth_sub = Subscriber(
            self,
            Image,
            self.get_parameter("depth_topic").value,
            qos_profile=qos_profile_sensor_data,
        )

        self.info_sub = Subscriber(
            self,
            CameraInfo,
            self.get_parameter("info_topic").value,
            qos_profile=qos_profile_sensor_data,
        )

        # Synchronization
        self.sync = ApproximateTimeSynchronizer(
            [
                self.rgb_sub,
                self.depth_sub,
                self.info_sub,
            ],
            queue_size=10,
            slop=0.05,
        )

        self.sync.registerCallback(self.on_frame)

        self.get_logger().info("TrashDetector started")

    def _on_parameters_set(self, params):
        from rcl_interfaces.msg import SetParametersResult

        for param in params:
            if param.name == "confidence":
                self._confidence = float(param.value)
            elif param.name == "max_hz":
                self._max_hz = float(param.value)
            elif param.name == "depth_unit_m":
                self._depth_unit_m = float(param.value)
            elif param.name == "min_depth_ratio":
                self._min_depth_ratio = float(param.value)
            elif param.name == "depth_model_path":
                self._depth_model_path = str(param.value)
        return SetParametersResult(successful=True)

    # ----------------------------------------
    # Main callback
    # ----------------------------------------

    def on_frame(self, rgb_msg: Image, depth_msg: Image, info_msg: CameraInfo) -> None:

        # 1. Inference rate limit
        now = time.monotonic()
        max_hz = getattr(self, "_max_hz", None)
        if max_hz is None:
            max_hz = self.get_parameter("max_hz").value

        if not math.isfinite(max_hz) or max_hz <= 0:
            return

        if self.last_inference_at is not None:
            if now - self.last_inference_at < 1.0 / max_hz:
                return

        self.last_inference_at = now

        # 2. Convert ROS messages
        rgb = self.bridge.imgmsg_to_cv2(
            rgb_msg,
            desired_encoding="bgr8",
        )

        depth = self.bridge.imgmsg_to_cv2(
            depth_msg,
            desired_encoding="passthrough",
        )

        # Check basic RGB/Depth compatibility
        depth_compatible = (
            depth.ndim == 2
            and depth.shape == rgb.shape[:2]
            and info_msg.width == rgb.shape[1]
            and info_msg.height == rgb.shape[0]
            and info_msg.header.frame_id
                == rgb_msg.header.frame_id
        )

        if not depth_compatible:
            depth = None

        # 3. YOLO inference
        confidence_thr = getattr(self, "_confidence", None)
        if confidence_thr is None:
            confidence_thr = self.get_parameter("confidence").value
        result = self.model.predict(
            source=rgb,
            conf=confidence_thr,
            # Keep only the strongest label for nearly identical boxes across materials.
            agnostic_nms=True,
            verbose=False,
        )[0]

        # 4. Create output message
        output = TrashDetectionArray()
        output.header = rgb_msg.header
        if depth is not None:
            self.frame_cache.append((rgb_msg.header, rgb, depth, depth_msg.encoding, info_msg))

        # 5. Process each detection (batch GPU->CPU transfer once per frame)
        if result.boxes is not None and len(result.boxes):
            boxes_cpu = result.boxes.cpu()
            cls_arr = boxes_cpu.cls.numpy()
            conf_arr = boxes_cpu.conf.numpy()
            xyxy_arr = boxes_cpu.xyxy.numpy()
            names = result.names
            # The drop box itself looks like trash. A box that shows its marker is relabelled,
            # so the robot can remember where it stands instead of picking it up.
            markers = box_marker_centers(rgb)
            for idx in range(len(cls_arr)):
                class_id = int(cls_arr[idx])
                confidence = float(conf_arr[idx])
                x1, y1, x2, y2 = xyxy_arr[idx]
                bbox = [int(x1), int(y1), int(x2), int(y2)]

                class_name = names[class_id]
                if any(x1 <= u <= x2 and y1 <= v <= y2 for u, v in markers):
                    class_id, class_name = MARKER_BOX_CLASS_ID, MARKER_BOX_CLASS

                detection = self.make_detection(
                    class_id=class_id,
                    class_name=class_name,
                    confidence=confidence,
                    bbox=bbox,
                    depth=depth,
                    depth_encoding=depth_msg.encoding,
                    info_msg=info_msg,
                )

                output.detections.append(detection)

        # 6. Publish detection array
        self.detection_pub.publish(output)

        # 7. Publish source image for debugging
        if self.debug_pub is not None:
            self.publish_debug_image(
                rgb,
                rgb_msg.header,
            )

    def _refinement_stage(self, name, action):
        started = time.monotonic()
        status = "ok"
        try:
            return action()
        except Exception as error:
            status = type(error).__name__
            raise
        finally:
            self.get_logger().info("refine_stage name=%s elapsed_ms=%.1f status=%s" %
                                   (name, 1000*(time.monotonic()-started), status))

    def refine_depth(self, request, response):
        started = time.monotonic()
        stamp = request.image_header.stamp
        key = "%s.%09d" % (stamp.sec, stamp.nanosec)
        self.get_logger().info("refine_started capture=%s plan_grasp=%s include_map=%s" %
                               (key, request.plan_grasp, request.include_map))
        try:
            return self._refine_depth(request, response)
        except Exception as error:
            self.get_logger().error("refine_error capture=%s type=%s detail=%s" %
                                    (key, type(error).__name__, str(error)[:120]))
            raise
        finally:
            self.get_logger().info("refine_finished capture=%s elapsed_ms=%.1f success=%s grasp_valid=%s reason=%s" %
                (key, 1000*(time.monotonic()-started), response.success,
                 response.grasp_valid, response.reason))

    def _refine_depth(self, request, response):
        """Refine one cached detection frame only when explicitly requested."""
        frame = next((item for item in reversed(self.frame_cache)
                      if item[0].stamp == request.image_header.stamp
                      and item[0].frame_id == request.image_header.frame_id), None)
        if frame is None:
            response.reason = "frame_expired"
            return response
        header, bgr, depth, encoding, info = frame
        age = (self.get_clock().now().nanoseconds -
               (header.stamp.sec * 10**9 + header.stamp.nanosec)) / 1e9
        if age < -0.5 or age > 3.0:
            response.reason = "frame_stale"
            return response
        if bgr.shape[1] * 9 != bgr.shape[0] * 16 or encoding not in ("16UC1", "32FC1"):
            response.reason = "frame_incompatible"
            return response
        if encoding == "16UC1":
            unit = getattr(self, "_depth_unit_m", None)
            if unit is None:
                unit = self.get_parameter("depth_unit_m").value
        else:
            unit = 1.0
        if not math.isfinite(unit) or unit <= 0:
            response.reason = "depth_unit_invalid"
            return response
        measured = depth.astype(np.float32) * unit
        bbox = list(request.bbox)
        if (bbox[0] < 0 or bbox[1] < 0 or bbox[2] > depth.shape[1]
            or bbox[3] > depth.shape[0] or bbox[2] <= bbox[0] or bbox[3] <= bbox[1]):
            response.reason = "bbox_invalid"
            return response
        sensor, ratio = self.sample_depth(depth, bbox, encoding)
        response.sensor_ratio = ratio
        response.sensor_depth_m = sensor or 0.0
        measured_valid = np.isfinite(measured) & (measured > 0)
        if request.plan_grasp and not request.include_map:
            # This is the same measured/RGB planner already used after model
            # exceptions. Its internal geometry/coverage/width guards still apply.
            try:
                grasp, measured_reason = self._refinement_stage(
                    "measured_grasp", lambda: choose_grasp(measured, measured_valid, bbox, info.k, bgr=bgr))
            except Exception as error:
                grasp, measured_reason = None, "%s: %s" % (type(error).__name__, str(error)[:100])
            if grasp is not None:
                position, axis, width = grasp
                response.success = True
                response.depth_m = float(position[2])
                response.point_camera = Point(x=position[0], y=position[1], z=position[2])
                response.grasp_point_camera = Point(x=position[0], y=position[1], z=position[2])
                response.grasp_axis_camera.x, response.grasp_axis_camera.y, response.grasp_axis_camera.z = axis
                response.grasp_width_m = width
                response.grasp_valid = True
                self.get_logger().info("grasp_source measured_rgb")
                return response
            self.get_logger().info("grasp_measured_rejected reason=%s" % measured_reason)
        try:
            if self.depth_model is None:
                import onnxruntime as ort
                options = ort.SessionOptions()
                options.intra_op_num_threads = 2
                options.inter_op_num_threads = 1
                options.enable_cpu_mem_arena = False
                depth_model_path = getattr(self, "_depth_model_path", None)
                if depth_model_path is None:
                    depth_model_path = self.get_parameter("depth_model_path").value
                self.depth_model = self._refinement_stage("onnx_init", lambda: ort.InferenceSession(
                    str(Path(depth_model_path).expanduser()),
                    options, providers=["CPUExecutionProvider"]))
            rgb = cv2.cvtColor(cv2.resize(bgr, (448, 252), interpolation=cv2.INTER_CUBIC), cv2.COLOR_BGR2RGB)
            image = rgb.astype(np.float32) * _ONNX_SCALE + _ONNX_BIAS
            prediction = self._refinement_stage("onnx_run", lambda: self.depth_model.run(
                ["depth"], {"image": np.ascontiguousarray(image.transpose(2, 0, 1)[None])}))[0]
            if prediction.shape != (1, 252, 448):
                raise ValueError("model_output_invalid")
            prediction = cv2.resize(prediction[0], (depth.shape[1], depth.shape[0]))
            aligned, stats = self._refinement_stage("calibration", lambda: calibrate_depth(measured, prediction))
            merged = np.where(measured_valid, measured, aligned)
            corrected, valid_ratio = self.sample_depth(merged, bbox, "32FC1")
            if corrected is None or valid_ratio < .95:
                raise ValueError("corrected_region_incomplete")
            x1, y1, x2, y2 = bbox
            point = self.project_to_camera((x1 + x2) / 2, (y1 + y2) / 2, corrected, info)
            if point is None:
                raise ValueError("camera_projection_failed")
            if request.plan_grasp:
                grasp, reason = self._refinement_stage("merged_grasp", lambda: choose_grasp(merged, measured_valid, bbox, info.k, bgr=bgr))
                if grasp is not None:
                    position, axis, width = grasp
                    response.grasp_point_camera = Point(x=position[0], y=position[1], z=position[2])
                    response.grasp_axis_camera.x, response.grasp_axis_camera.y, response.grasp_axis_camera.z = axis
                    response.grasp_width_m = width
                    response.grasp_valid = True
                else:
                    response.reason = reason
            if request.include_map:
                response.aligned_depth = self.bridge.cv2_to_imgmsg(
                    aligned.astype(np.float32), encoding="32FC1")
                response.aligned_depth.header = header
        except Exception as error:
            if request.plan_grasp and not request.include_map:
                grasp, grasp_reason = self._refinement_stage(
                    "fallback_grasp", lambda: choose_grasp(measured, measured_valid, bbox, info.k, bgr=bgr))
                if grasp is not None:
                    position, axis, width = grasp
                    response.success = True
                    response.depth_m = float(position[2])
                    response.point_camera = Point(x=position[0], y=position[1], z=position[2])
                    response.grasp_point_camera = Point(x=position[0], y=position[1], z=position[2])
                    response.grasp_axis_camera.x, response.grasp_axis_camera.y, response.grasp_axis_camera.z = axis
                    response.grasp_width_m = width
                    response.grasp_valid = True
                    self.get_logger().info(
                        f"Grasp planned with measured depth+RGB (calibration skipped: {error})",
                        throttle_duration_sec=2.0,
                    )
                    return response
                response.reason = f"{str(error)[:60]}; {grasp_reason}"[:120]
            else:
                response.reason = str(error)[:120]
            self.get_logger().warning(f"Depth refinement skipped: {type(error).__name__}: {error}", throttle_duration_sec=10.0)
            return response
        response.success = True
        response.depth_m = corrected
        response.point_camera = point
        response.fit_error_m = stats["median_error"]
        response.fit_scale = stats["scale"]
        response.fit_offset = stats["offset"]
        response.fit_anchors = stats["anchors"]
        return response

    # ----------------------------------------
    # Build one detection
    # ----------------------------------------

    def make_detection(
        self,
        class_id: int,
        class_name: str,
        confidence: float,
        bbox: list[int],
        depth: NDArray[Any] | None,
        depth_encoding: str,
        info_msg: CameraInfo,
    ) -> TrashDetection:

        detection = TrashDetection()

        detection.class_id = class_id
        detection.class_name = class_name
        detection.confidence = confidence
        detection.bbox = bbox

        detection.has_depth = False
        detection.has_point_camera = False
        detection.depth_sample_ratio = 0.0

        if depth is None:
            return detection

        # Estimate depth inside bounding box
        depth_m, ratio = self.sample_depth(
            depth,
            bbox,
            depth_encoding,
        )

        detection.depth_sample_ratio = ratio

        if depth_m is None:
            return detection

        detection.has_depth = True
        detection.depth_m = depth_m

        # Bounding box center
        x1, y1, x2, y2 = bbox

        u = (x1 + x2) / 2.0
        v = (y1 + y2) / 2.0

        # Convert image coordinates to camera coordinates
        point = self.project_to_camera(
            u, v, depth_m, info_msg
        )

        if point is not None:
            detection.point_camera = point
            detection.has_point_camera = True

        return detection

    # ----------------------------------------
    # Depth estimation
    # ----------------------------------------

    def sample_depth(self, depth: NDArray[Any], bbox: list[int], encoding: str) -> tuple[float | None, float]:

        height, width = depth.shape[:2]
        x1, y1, x2, y2 = bbox

        # Clip bounding box to image bounds
        x1 = max(0, min(x1, width))
        x2 = max(0, min(x2, width))
        y1 = max(0, min(y1, height))
        y2 = max(0, min(y2, height))

        if x2 <= x1 or y2 <= y1:
            return None, 0.0

        # Use the central 50% of the bounding box
        margin_x = (x2 - x1) // 4
        margin_y = (y2 - y1) // 4

        region = depth[
            y1 + margin_y : y2 - margin_y,
            x1 + margin_x : x2 - margin_x,
        ]

        if region.size == 0:
            return None, 0.0

        # Filter invalid depth values before widening to float64 / multiplying by unit
        if encoding == "16UC1":
            unit = getattr(self, "_depth_unit_m", None)
            if unit is None:
                unit = self.get_parameter("depth_unit_m").value
            if not math.isfinite(unit) or unit <= 0:
                return None, 0.0
            valid = region[region > 0]
            ratio = float(valid.size / region.size)
            min_ratio = getattr(self, "_min_depth_ratio", None)
            if min_ratio is None:
                min_ratio = self.get_parameter("min_depth_ratio").value
            if valid.size == 0 or ratio < min_ratio:
                return None, ratio
            return float(np.median(valid)) * unit, ratio

        elif encoding == "32FC1":
            valid = region[np.isfinite(region) & (region > 0)]
            ratio = float(valid.size / region.size)
            min_ratio = getattr(self, "_min_depth_ratio", None)
            if min_ratio is None:
                min_ratio = self.get_parameter("min_depth_ratio").value
            if valid.size == 0 or ratio < min_ratio:
                return None, ratio
            return float(np.median(valid)), ratio

        else:
            return None, 0.0

    # ----------------------------------------
    # Camera projection
    # ----------------------------------------

    def project_to_camera(self, u: float, v: float, z: float, info_msg: CameraInfo) -> Point | None:

        cam_key = (tuple(info_msg.k), tuple(info_msg.d), info_msg.distortion_model)
        cache = getattr(self, "_cam_proj_cache", None)
        if cache is None or cache[0] != cam_key:
            k = np.array(info_msg.k, dtype=np.float64).reshape(3, 3)
            fx = float(k[0, 0])
            fy = float(k[1, 1])
            d = np.array(info_msg.d, dtype=np.float64)
            if not np.isfinite(k).all() or fx <= 0 or fy <= 0 or not np.isfinite(d).all():
                parsed = None
            elif d.size == 0 or np.all(d == 0):
                parsed = (False, k, d, fx, fy, float(k[0, 2]), float(k[1, 2]))
            elif (
                info_msg.distortion_model
                in ("plumb_bob", "rational_polynomial")
                and d.size in (4, 5, 8, 12, 14)
            ):
                parsed = (True, k, d, fx, fy, float(k[0, 2]), float(k[1, 2]))
            else:
                parsed = None
            self._cam_proj_cache = (cam_key, parsed)
        else:
            parsed = cache[1]

        if parsed is None:
            return None

        use_undistort, k, d, fx, fy, cx, cy = parsed

        # Convert pixel coordinates to normalized coordinates
        if not use_undistort:
            x_norm = (u - cx) / fx
            y_norm = (v - cy) / fy
        else:
            pixel = np.array([[[u, v]]], dtype=np.float64)
            normalized = cv2.undistortPoints(pixel, k, d)
            x_norm, y_norm = normalized[0, 0]

        x = float(x_norm * z)
        y = float(y_norm * z)

        if not all(math.isfinite(t) for t in (x, y, z)):
            return None

        return Point(
            x=x,
            y=y,
            z=float(z),
        )

    # ----------------------------------------
    # Debug image
    # ----------------------------------------

    def publish_debug_image(self, rgb: NDArray[Any], header: Header) -> None:

        image = self.bridge.cv2_to_compressed_imgmsg(
            rgb,
            dst_format="jpg",
        )

        image.header = header

        if self.debug_pub is not None:
            self.debug_pub.publish(image)


def main(args: list[str] | None = None) -> None:

    rclpy.init(args=args)
    node = None

    try:
        node = TrashDetector()
        rclpy.spin(node)

    except KeyboardInterrupt:
        pass

    finally:
        if node is not None:
            node.destroy_node()

        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
