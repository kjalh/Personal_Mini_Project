import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from jubjub_robot.trash_tracker import TrashTracker


class TrashTrackerTfTest(unittest.TestCase):
    def test_small_tf_delay_is_retried_without_warning(self):
        message = SimpleNamespace(header=SimpleNamespace(
            stamp=SimpleNamespace(sec=1, nanosec=0)))
        tracker = Mock()
        tracker.pending_detection = message
        tracker.pending_since = 10.0
        tracker.last_processed_stamp = 0
        tracker._process_detections.side_effect = [False, True]

        with patch("jubjub_robot.trash_tracker.time.monotonic", side_effect=[10.02, 10.04]):
            TrashTracker.retry_pending(tracker)
            self.assertIs(tracker.pending_detection, message)
            TrashTracker.retry_pending(tracker)

        self.assertIsNone(tracker.pending_detection)
        tracker.get_logger.return_value.warning.assert_not_called()

    def test_persistent_tf_failure_warns_after_deadline(self):
        tracker = Mock()
        tracker.pending_detection = SimpleNamespace(header=SimpleNamespace(
            stamp=SimpleNamespace(sec=1, nanosec=0)))
        tracker.pending_since = 10.0
        tracker.last_processed_stamp = 0
        tracker.pending_tf_error = "TF still missing"

        with patch("jubjub_robot.trash_tracker.time.monotonic", return_value=10.26):
            TrashTracker.retry_pending(tracker)

        self.assertIsNone(tracker.pending_detection)
        tracker.get_logger.return_value.warning.assert_called_once()
