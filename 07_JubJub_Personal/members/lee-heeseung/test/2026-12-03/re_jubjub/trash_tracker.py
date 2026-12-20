"""/trash_detections를 odom 좌표로 바꿔, 가까운 것끼리 같은 번호(track_id)로 이어서 /trash_tracks로 보낸다."""
import math
import time
from dataclasses import dataclass

from builtin_interfaces.msg import Time as TimeMsg
from geometry_msgs.msg import Point, PointStamped
from hurwan_robot_interfaces.msg import TrashDetection, TrashDetectionArray, TrashTrack, TrashTrackArray
from rclpy.node import Node
from rclpy.time import Time
from tf2_geometry_msgs import do_transform_point
from tf2_ros import Buffer, TransformException, TransformListener

try:
    from .common import spin
except ImportError:   # python3 trash_tracker.py 로 바로 실행할 때
    from common import spin


@dataclass
class TrackState:
    message: TrashTrack
    last_seen_at: float


def distance(a: Point, b: Point) -> float:
    return math.dist((a.x, a.y, a.z), (b.x, b.y, b.z))


class TrashTracker(Node):

    def __init__(self) -> None:
        super().__init__("trash_tracker")
        self.declare_parameter("match_distance_m", 0.35)   # 이 거리 안이면 같은 쓰레기
        self.declare_parameter("track_ttl_sec", 5.0)       # 이 시간 안 보이면 지운다

        self.next_track_id = 1
        self.tracks: dict[int, TrackState] = {}

        self.tf_buffer = Buffer()
        self.tf_listener = TransformListener(self.tf_buffer, self)
        self.track_pub = self.create_publisher(TrashTrackArray, "/trash_tracks", 10)
        self.create_subscription(TrashDetectionArray, "/trash_detections", self.on_detections, 10)
        self.get_logger().info("TrashTracker started")

    def on_detections(self, message: TrashDetectionArray) -> None:
        now = time.monotonic()
        observations = self.transform_detections(message)   # 1. odom 좌표로
        if observations is None:
            return
        self.remove_expired_tracks(now)                      # 2. 오래된 track 지우기
        for state in self.tracks.values():                   # 3. 일단 전부 '안 보임'
            state.message.observed = False
        matches = self.match_tracks(observations)            # 4. 기존 track과 짝짓기
        for index, (detection, point) in enumerate(observations):   # 5. 갱신 또는 새로 만들기
            track_id = matches.get(index)
            if track_id is None:
                track_id = self.next_track_id
                self.next_track_id += 1
            self.update_track(track_id, detection, point, message.header.stamp, now)
        self.publish_tracks(message.header.stamp)            # 6. 보내기

    def transform_detections(self, message: TrashDetectionArray) -> list[tuple[TrashDetection, Point]] | None:
        """3D 위치가 있는 detection만 odom 좌표로. TF가 없으면 None."""
        detections = [d for d in message.detections if d.has_depth and d.has_point_camera]
        if not detections:
            return []
        try:
            transform = self.tf_buffer.lookup_transform("odom", message.header.frame_id,
                                                        Time.from_msg(message.header.stamp))
        except TransformException as error:
            self.get_logger().warning(f"TF unavailable: {error}")
            return None

        observations: list[tuple[TrashDetection, Point]] = []
        for detection in detections:
            point = do_transform_point(PointStamped(header=message.header, point=detection.point_camera),
                                       transform).point
            if all(math.isfinite(v) for v in (point.x, point.y, point.z)):
                observations.append((detection, point))
        return observations

    def remove_expired_tracks(self, now: float) -> None:
        ttl = self.get_parameter("track_ttl_sec").value
        for track_id in [i for i, s in self.tracks.items() if now - s.last_seen_at > ttl]:
            del self.tracks[track_id]

    def match_tracks(self, observations: list[tuple[TrashDetection, Point]]) -> dict[int, int]:
        """같은 종류 + 가까운 순서로 하나씩 짝짓는다. {observation 번호: track_id}"""
        threshold = self.get_parameter("match_distance_m").value
        candidates: list[tuple[float, int, int]] = []
        for index, (detection, point) in enumerate(observations):
            for track_id, state in self.tracks.items():
                if state.message.class_id != detection.class_id:
                    continue
                d = distance(point, state.message.position)
                if d <= threshold:
                    candidates.append((d, index, track_id))
        candidates.sort()

        matches: dict[int, int] = {}
        used_track_ids: set[int] = set()
        for _, index, track_id in candidates:
            if index not in matches and track_id not in used_track_ids:
                matches[index] = track_id
                used_track_ids.add(track_id)
        return matches

    def update_track(self, track_id: int, detection: TrashDetection, point: Point,
                     stamp: TimeMsg, now: float) -> None:
        track = TrashTrack()
        track.track_id = track_id
        track.class_id = detection.class_id
        track.class_name = detection.class_name
        track.confidence = detection.confidence
        track.bbox = [int(v) for v in detection.bbox]
        track.depth_m = detection.depth_m
        track.depth_sample_ratio = detection.depth_sample_ratio
        track.position = point
        track.observed = True
        track.last_seen = stamp
        self.tracks[track_id] = TrackState(message=track, last_seen_at=now)

    def publish_tracks(self, stamp: TimeMsg) -> None:
        output = TrashTrackArray()
        output.header.stamp = stamp
        output.header.frame_id = "odom"
        output.tracks = [state.message for state in self.tracks.values()]
        self.track_pub.publish(output)


def main(args: list[str] | None = None) -> None:
    spin(TrashTracker, args)


if __name__ == "__main__":
    main()
