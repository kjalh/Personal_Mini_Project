"""RGB+Depth+CameraInfo를 받아 YOLO로 쓰레기를 찾고, 카메라 기준 3D 위치를 붙여 /trash_detections로 보낸다."""
import math
import time
from typing import Any

import cv2
import numpy as np
from cv_bridge import CvBridge
from geometry_msgs.msg import Point
from hurwan_robot_interfaces.msg import TrashDetection, TrashDetectionArray
from message_filters import ApproximateTimeSynchronizer, Subscriber
from numpy.typing import NDArray
from rclpy.node import Node
from rclpy.qos import qos_profile_sensor_data
from sensor_msgs.msg import CameraInfo, CompressedImage, Image
from std_msgs.msg import Header
from ultralytics import YOLO

try:
    from .common import spin
except ImportError:   # python3 trash_detector.py 로 바로 실행할 때
    from common import spin


class TrashDetector(Node):

    def __init__(self) -> None:
        super().__init__("trash_detector")
        self.declare_parameter("model_path", "")
        self.declare_parameter("confidence", 0.4)
        self.declare_parameter("max_hz", 2.0)            # 추론 최대 횟수/초
        self.declare_parameter("depth_unit_m", 0.001)    # 16UC1 depth 한 칸 = 1mm
        self.declare_parameter("min_depth_ratio", 0.3)   # 박스 안 유효 depth 비율 최소
        self.declare_parameter("debug", False)
        self.declare_parameter("rgb_topic", "/depth_cam/rgb/image_raw")
        self.declare_parameter("depth_topic", "/depth_cam/depth/image_raw")
        self.declare_parameter("info_topic", "/depth_cam/rgb/camera_info")

        model_path = self.get_parameter("model_path").value
        if not model_path:
            raise ValueError("model_path is required")
        self.model = YOLO(model_path, task="detect")
        self.bridge = CvBridge()
        self.last_inference_at: float | None = None

        self.detection_pub = self.create_publisher(TrashDetectionArray, "/trash_detections", 10)
        self.debug_pub = None
        if self.get_parameter("debug").value:
            self.debug_pub = self.create_publisher(CompressedImage, "/trash_debug/image", 10)

        # 세 토픽을 시각이 비슷한 것끼리 묶어서 받는다
        subs = [Subscriber(self, msg_type, self.get_parameter(name).value, qos_profile=qos_profile_sensor_data)
                for msg_type, name in ((Image, "rgb_topic"), (Image, "depth_topic"), (CameraInfo, "info_topic"))]
        self.sync = ApproximateTimeSynchronizer(subs, queue_size=10, slop=0.05)
        self.sync.registerCallback(self.on_frame)
        self.get_logger().info("TrashDetector started")

    def on_frame(self, rgb_msg: Image, depth_msg: Image, info_msg: CameraInfo) -> None:
        # 1. 너무 자주 추론하지 않기
        now = time.monotonic()
        max_hz = self.get_parameter("max_hz").value
        if not math.isfinite(max_hz) or max_hz <= 0:
            return
        if self.last_inference_at is not None and now - self.last_inference_at < 1.0 / max_hz:
            return
        self.last_inference_at = now

        # 2. ROS 이미지 → OpenCV. depth가 RGB와 크기·프레임이 다르면 안 쓴다
        rgb = self.bridge.imgmsg_to_cv2(rgb_msg, desired_encoding="bgr8")
        depth = self.bridge.imgmsg_to_cv2(depth_msg, desired_encoding="passthrough")
        if not (depth.ndim == 2 and depth.shape == rgb.shape[:2]
                and info_msg.width == rgb.shape[1] and info_msg.height == rgb.shape[0]
                and info_msg.header.frame_id == rgb_msg.header.frame_id):
            depth = None

        # 3. YOLO
        result = self.model.predict(source=rgb, conf=self.get_parameter("confidence").value, verbose=False)[0]

        # 4. 결과 하나씩 메시지로
        output = TrashDetectionArray()
        output.header = rgb_msg.header
        if result.boxes is not None:
            for box in result.boxes.cpu():
                class_id = int(box.cls.item())
                output.detections.append(self.make_detection(
                    class_id, result.names[class_id], float(box.conf.item()),
                    [int(v) for v in box.xyxy[0].tolist()], depth, depth_msg.encoding, info_msg))
        self.detection_pub.publish(output)

        if self.debug_pub is not None:
            self.publish_debug_image(rgb, rgb_msg.header)

    def make_detection(self, class_id: int, class_name: str, confidence: float, bbox: list[int],
                       depth: NDArray[Any] | None, depth_encoding: str, info_msg: CameraInfo) -> TrashDetection:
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

        depth_m, ratio = self.sample_depth(depth, bbox, depth_encoding)
        detection.depth_sample_ratio = ratio
        if depth_m is None:
            return detection
        detection.has_depth = True
        detection.depth_m = depth_m

        # 박스 가운데 픽셀 → 카메라 좌표
        x1, y1, x2, y2 = bbox
        point = self.project_to_camera((x1 + x2) / 2.0, (y1 + y2) / 2.0, depth_m, info_msg)
        if point is not None:
            detection.point_camera = point
            detection.has_point_camera = True
        return detection

    def sample_depth(self, depth: NDArray[Any], bbox: list[int], encoding: str) -> tuple[float | None, float]:
        """박스 가운데 50% 영역의 depth 중앙값(m)과 유효 비율."""
        height, width = depth.shape[:2]
        x1, y1, x2, y2 = bbox
        x1, x2 = max(0, min(x1, width)), max(0, min(x2, width))
        y1, y2 = max(0, min(y1, height)), max(0, min(y2, height))
        if x2 <= x1 or y2 <= y1:
            return None, 0.0

        mx, my = (x2 - x1) // 4, (y2 - y1) // 4
        region = depth[y1 + my: y2 - my, x1 + mx: x2 - mx]
        if region.size == 0:
            return None, 0.0

        if encoding == "16UC1":
            unit = self.get_parameter("depth_unit_m").value
        elif encoding == "32FC1":
            unit = 1.0
        else:
            return None, 0.0
        if not math.isfinite(unit) or unit <= 0:
            return None, 0.0

        values = region.astype(np.float64) * unit
        valid = values[np.isfinite(values) & (values > 0)]
        ratio = float(valid.size / region.size)
        if valid.size == 0 or ratio < self.get_parameter("min_depth_ratio").value:
            return None, ratio
        return float(np.median(valid)), ratio

    def project_to_camera(self, u: float, v: float, z: float, info_msg: CameraInfo) -> Point | None:
        """픽셀 (u, v)와 거리 z → 카메라 좌표 (x, y, z). 렌즈 왜곡이 있으면 풀어서 계산."""
        k = np.array(info_msg.k, dtype=np.float64).reshape(3, 3)
        fx, fy = k[0, 0], k[1, 1]
        if not np.isfinite(k).all() or fx <= 0 or fy <= 0:
            return None
        d = np.array(info_msg.d, dtype=np.float64)
        if not np.isfinite(d).all():
            return None

        if d.size == 0 or np.all(d == 0):
            x_norm, y_norm = (u - k[0, 2]) / fx, (v - k[1, 2]) / fy
        elif info_msg.distortion_model in ("plumb_bob", "rational_polynomial") and d.size in (4, 5, 8, 12, 14):
            x_norm, y_norm = cv2.undistortPoints(np.array([[[u, v]]], dtype=np.float64), k, d)[0, 0]
        else:
            return None

        x, y = float(x_norm * z), float(y_norm * z)
        if not all(math.isfinite(t) for t in (x, y, z)):
            return None
        return Point(x=x, y=y, z=float(z))

    def publish_debug_image(self, rgb: NDArray[Any], header: Header) -> None:
        image = self.bridge.cv2_to_compressed_imgmsg(rgb, dst_format="jpg")
        image.header = header
        if self.debug_pub is not None:
            self.debug_pub.publish(image)


def main(args: list[str] | None = None) -> None:
    spin(TrashDetector, args)


if __name__ == "__main__":
    main()
