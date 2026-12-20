import math
import time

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
from ultralytics import YOLO


class TrashDetector(Node):

    def __init__(self) -> None:
        super().__init__("trash_detector")

        # Parameters
        self.declare_parameter("model_path", "")
        self.declare_parameter("confidence", 0.4)
        self.declare_parameter("max_hz", 2.0)
        self.declare_parameter("depth_unit_m", 0.001)
        self.declare_parameter("min_depth_ratio", 0.3)
        self.declare_parameter("debug", False)

        self.declare_parameter(
            "rgb_topic", "/depth_cam/rgb/image_raw"
        )
        self.declare_parameter(
            "depth_topic", "/depth_cam/depth/image_raw"
        )
        self.declare_parameter(
            "info_topic", "/depth_cam/rgb/camera_info"
        )

        model_path = self.get_parameter("model_path").value

        if not model_path:
            raise ValueError("model_path is required")

        self.model = YOLO(model_path, task="detect")
        self.bridge = CvBridge()
        self.last_inference_at: float | None = None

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

    # ----------------------------------------
    # Main callback
    # ----------------------------------------

    def on_frame(self, rgb_msg: Image, depth_msg: Image, info_msg: CameraInfo) -> None:

        # 1. Inference rate limit
        now = time.monotonic()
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
        result = self.model.predict(
            source=rgb,
            conf=self.get_parameter("confidence").value,
            verbose=False,
        )[0]

        # 4. Create output message
        output = TrashDetectionArray()
        output.header = rgb_msg.header

        # 5. Process each detection
        if result.boxes is not None:
            for box in result.boxes.cpu():

                class_id = int(box.cls.item())
                confidence = float(box.conf.item())

                bbox = [
                    int(v)
                    for v in box.xyxy[0].tolist()
                ]

                detection = self.make_detection(
                    class_id=class_id,
                    class_name=result.names[class_id],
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

        # Convert depth values to meters
        if encoding == "16UC1":
            unit = self.get_parameter("depth_unit_m").value

        elif encoding == "32FC1":
            unit = 1.0

        else:
            return None, 0.0

        if not math.isfinite(unit) or unit <= 0:
            return None, 0.0

        values = region.astype(np.float64) * unit

        # Remove invalid depth values
        valid = values[
            np.isfinite(values) & (values > 0)
        ]

        ratio = float(valid.size / region.size)

        min_ratio = self.get_parameter(
            "min_depth_ratio"
        ).value

        if valid.size == 0 or ratio < min_ratio:
            return None, ratio

        depth_m = float(np.median(valid))

        return depth_m, ratio

    # ----------------------------------------
    # Camera projection
    # ----------------------------------------

    def project_to_camera(self, u: float, v: float, z: float, info_msg: CameraInfo) -> Point | None:

        k = np.array(
            info_msg.k,
            dtype=np.float64,
        ).reshape(3, 3)

        fx = k[0, 0]
        fy = k[1, 1]

        if not np.isfinite(k).all():
            return None

        if fx <= 0 or fy <= 0:
            return None

        d = np.array(
            info_msg.d,
            dtype=np.float64,
        )

        if not np.isfinite(d).all():
            return None

        # Convert pixel coordinates to normalized coordinates
        if d.size == 0 or np.all(d == 0):

            x_norm = (u - k[0, 2]) / fx
            y_norm = (v - k[1, 2]) / fy

        elif (
            info_msg.distortion_model
            in ("plumb_bob", "rational_polynomial")
            and d.size in (4, 5, 8, 12, 14)
        ):

            pixel = np.array(
                [[[u, v]]],
                dtype=np.float64,
            )

            normalized = cv2.undistortPoints(
                pixel, k, d
            )

            x_norm, y_norm = normalized[0, 0]

        else:
            return None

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
