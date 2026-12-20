# ROS 없이 PC에서 계산 함수만 확인하는 테스트: python -m unittest test_jubjub_autonav.py
# numpy가 없는 PC에서는 depth 테스트를 건너뛴다 (로봇에서는 전부 돈다).
import tempfile
import unittest
from pathlib import Path

import jubjub_autonav as m


class PoseTest(unittest.TestCase):
    def test_pose_close_handles_yaw_wrap(self):
        self.assertTrue(m.pose_close((0, 0, 179), (0.05, 0, -179)))
        self.assertFalse(m.pose_close((0, 0, 0), (0, 0, 45)))
        self.assertFalse(m.pose_close((0, 0, 0), (1.0, 0, 0)))


class PointsTest(unittest.TestCase):
    def test_save_load_route_and_start(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'room').mkdir()
            (Path(tmp) / 'room' / 'map.yaml').write_text('image: map.pgm\n')
            self.assertEqual(m.resolve_start({}), m.START_POSE)
            m.save_point('room', 'start', (0.5, 0.25, 90), map_dir=tmp)
            m.save_point('room', 'p1', (1, 2, 0), map_dir=tmp)
            points = m.load_points('room', map_dir=tmp)
            self.assertEqual(m.resolve_start(points), (0.5, 0.25, 90.0))
            self.assertEqual(m.resolve_route(points), ['p1'])
            with self.assertRaises(ValueError):
                m.resolve_route(points, ['nope'])

    def test_route_needs_points(self):
        with self.assertRaises(ValueError):
            m.resolve_route({'start': (0, 0, 0)})

    def test_save_requires_map(self):
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                m.save_point('none', 'p1', (0, 0, 0), map_dir=tmp)


class ParamsTest(unittest.TestCase):
    def make_params(self):
        scan = {'topic': '/scan'}
        return {
            'velocity_smoother': {'ros__parameters': {}},
            'amcl': {'ros__parameters': {}},
            'local_costmap': {'local_costmap': {'ros__parameters': {
                'voxel_layer': {'observation_sources': 'scan', 'scan': dict(scan)}}}},
            'global_costmap': {'global_costmap': {'ros__parameters': {
                'obstacle_layer': {'observation_sources': 'scan', 'scan': dict(scan)}}}},
        }

    def test_patch_sets_speed_and_start(self):
        out = m.patch_nav2_params(self.make_params())
        self.assertEqual(out['velocity_smoother']['ros__parameters']['max_velocity'][0], m.NAV_MAX_LINEAR)
        self.assertEqual(out['amcl']['ros__parameters']['initial_pose']['x'], m.START_POSE[0])

    def test_patch_adds_depth_obstacles_and_keeps_lidar(self):
        out = m.patch_nav2_params(self.make_params())
        for layer in (out['local_costmap']['local_costmap']['ros__parameters']['voxel_layer'],
                      out['global_costmap']['global_costmap']['ros__parameters']['obstacle_layer']):
            if m.USE_DEPTH_OBSTACLES:
                self.assertEqual(layer['observation_sources'], 'scan depth')
                self.assertEqual(layer['depth']['data_type'], 'PointCloud2')
                self.assertEqual(layer['depth']['min_obstacle_height'], m.DEPTH_OBS_MIN_HEIGHT)
            self.assertEqual(layer['scan']['topic'], '/scan')

    def test_parser(self):
        args = m.build_parser().parse_args(['patrol', '--route', 'p1,p2', '--laps', '2'])
        self.assertEqual((args.route, args.laps, args.map), ('p1,p2', 2, m.DEFAULT_MAP))
        args = m.build_parser().parse_args(['start', '--x', '1.5', '--yaw', '90'])
        self.assertEqual((args.x, args.y, args.yaw), (1.5, 0.0, 90.0))
        with self.assertRaises(SystemExit):
            m.build_parser().parse_args(['hunt'])   # 쓰레기 줍기 명령은 지웠음


class DepthTest(unittest.TestCase):
    def test_depth_to_points_subsamples_and_projects(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('numpy 없음')
        img = np.zeros((40, 40), dtype=np.uint16)
        img[:, :] = 1000            # 1 m
        img[0, 0] = 0               # 무효
        img[8, 8] = 9000            # 너무 멂
        pts = m.depth_to_points(img, fx=100.0, fy=100.0, cx=16.0, cy=16.0, stride=8)  # 격자(0,8,16,..) 위 중심
        self.assertEqual(len(pts), 25 - 2)  # 5x5 격자에서 무효 2개 제외
        center = pts[(np.abs(pts[:, 0]) < 1e-6) & (np.abs(pts[:, 1]) < 1e-6)]
        self.assertEqual(len(center), 1)
        self.assertAlmostEqual(float(center[0, 2]), 1.0, places=5)


if __name__ == '__main__':
    unittest.main()
