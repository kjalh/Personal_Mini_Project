import tempfile
import time
import unittest
import signal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jubjub_robot.lidar_watchdog import LidarWatchdog, lidar_driver_pids, lidar_filter_pids
from jubjub_robot.robot_inputs import RobotInputs


class TestLidarDriverSelection(unittest.TestCase):
    def test_only_sllidar_process_is_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, name in ((101, "sllidar_node"), (102, "controller"), (103, "sllidar_node_extra")):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "comm").write_text(name + "\n")
            self.assertEqual(lidar_driver_pids(proc), [101])

    def test_only_filter_executable_is_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = Path(directory)
            for pid, executable in ((201, "/opt/ros/scan_to_scan_filter_chain"),
                                    (202, "/opt/ros/sllidar_node"),
                                    (203, "/opt/ros/other")):
                entry = proc / str(pid)
                entry.mkdir()
                (entry / "cmdline").write_bytes(
                    executable.encode() + b"\0--name=scan_to_scan_filter_chain\0"
                )
            self.assertEqual(lidar_filter_pids(proc), [201])

    def test_motion_requires_fresh_lidar_and_voltage(self):
        inputs = SimpleNamespace(
            ready=lambda: True, lidar_healthy=True,
            lidar_received_at=time.monotonic(), battery_voltage=9.6,
            MIN_MOTION_VOLTAGE=10.0,
        )
        inputs.motion_block_reason = lambda: RobotInputs.motion_block_reason(inputs)
        self.assertEqual(inputs.motion_block_reason(), "low_battery")
        self.assertFalse(RobotInputs.motion_ready(inputs))
        inputs.battery_voltage = 10.559
        self.assertTrue(RobotInputs.motion_ready(inputs))
        inputs.lidar_received_at -= 4.0
        self.assertFalse(RobotInputs.motion_ready(inputs))
        self.assertEqual(inputs.motion_block_reason(), "lidar_heartbeat_missing")
        inputs.lidar_received_at = time.monotonic()
        inputs.lidar_healthy = False
        self.assertEqual(inputs.motion_block_reason(), "lidar_unhealthy")
        inputs.battery_voltage = 9.6
        self.assertEqual(inputs.motion_block_reason(), "low_battery")
        inputs.ready = lambda: False
        self.assertEqual(inputs.motion_block_reason(), "pose_or_battery_unavailable")

    def test_stale_scan_restarts_only_driver_after_device_returns(self):
        watchdog = SimpleNamespace(
            last_raw_scan_at=0.0, last_scan_at=0.0, scan_timeout=2.0,
            started_at=0.0, last_restart_at=0.0, state=None,
            fault_since=None, fault_reported=False,
            health_pub=Mock(), get_logger=lambda: Mock(),
            is_fresh=lambda seen, now: seen is not None and now - seen < 2.0,
        )
        with (patch("jubjub_robot.lidar_watchdog.time.monotonic", return_value=20.0),
              patch("jubjub_robot.lidar_watchdog.Path.exists", return_value=True),
              patch("jubjub_robot.lidar_watchdog.lidar_driver_pids", return_value=[101]),
              patch("jubjub_robot.lidar_watchdog.os.kill") as kill):
            LidarWatchdog.check_health(watchdog)
            kill.assert_called_once_with(101, signal.SIGINT)

    def test_missing_filtered_scan_restarts_only_filter_with_cooldown(self):
        watchdog = SimpleNamespace(
            last_raw_scan_at=19.0, last_scan_at=0.0, scan_timeout=2.0,
            started_at=0.0, last_restart_at=0.0, last_filter_restart_at=0.0,
            fault_since=None, fault_reported=False,
            state=None, health_pub=Mock(), get_logger=lambda: Mock(),
            is_fresh=lambda seen, now: seen is not None and now - seen < 2.0,
        )
        with (patch("jubjub_robot.lidar_watchdog.time.monotonic", side_effect=[20.0, 22.0]),
              patch("jubjub_robot.lidar_watchdog.lidar_filter_pids", return_value=[201]),
              patch("jubjub_robot.lidar_watchdog.lidar_driver_pids") as driver_pids,
              patch("jubjub_robot.lidar_watchdog.os.kill") as kill):
            LidarWatchdog.check_health(watchdog)
            watchdog.last_raw_scan_at = 21.0
            LidarWatchdog.check_health(watchdog)
            kill.assert_called_once_with(201, signal.SIGTERM)
            driver_pids.assert_not_called()
            self.assertEqual(watchdog.state, "FILTER_FAULT")
            self.assertFalse(watchdog.health_pub.publish.call_args.args[0].data)

    def test_recovery_timeout_logged_once_and_reset_after_recovery(self):
        log = Mock()
        watchdog = SimpleNamespace(
            last_raw_scan_at=None, last_scan_at=None, scan_timeout=2.0,
            started_at=0.0, last_restart_at=0.0, last_filter_restart_at=0.0,
            fault_since=None, fault_reported=False, state=None,
            health_pub=Mock(), get_logger=lambda: log,
            is_fresh=lambda seen, now: seen is not None and now - seen < 2.0,
        )
        with (patch("jubjub_robot.lidar_watchdog.time.monotonic", side_effect=[20.0, 199.0, 200.0, 201.0, 202.0]),
              patch("jubjub_robot.lidar_watchdog.Path.exists", return_value=False)):
            for _ in range(4):
                LidarWatchdog.check_health(watchdog)
            self.assertEqual(log.error.call_count, 1)
            self.assertIn("LIDAR_RECOVERY_TIMEOUT", log.error.call_args.args[0])
            watchdog.last_raw_scan_at = 202.0
            watchdog.last_scan_at = 202.0
            LidarWatchdog.check_health(watchdog)
        self.assertIsNone(watchdog.fault_since)
        self.assertFalse(watchdog.fault_reported)
        self.assertIn("LIDAR_RECOVERED", log.info.call_args_list[0].args[0])
