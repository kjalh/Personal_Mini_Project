import unittest

import numpy as np

from jubjub_robot.grasp_surface import choose_grasp


class GraspSurfaceTest(unittest.TestCase):
    def test_selects_metric_width_on_raised_patch(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 250:390] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [240, 80, 400, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNotNone(result)
        self.assertIsNone(reason)
        point, axis, width = result
        self.assertTrue(.08 <= width <= .10)
        self.assertAlmostEqual(point[2], .48, places=3)
        self.assertAlmostEqual(np.linalg.norm(axis), 1, places=3)

    def test_selects_five_cm_section(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 280:360] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [270, 80, 370, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNotNone(result)
        self.assertIsNone(reason)
        self.assertTrue(.04 <= result[2] <= .06)

    def test_rejects_patch_narrower_than_four_cm(self):
        depth = np.full((360, 640), .5, np.float32)
        depth[90:270, 302:338] = .48
        result, reason = choose_grasp(depth, np.ones_like(depth, dtype=bool),
                                      [290, 80, 350, 280], [600, 0, 320, 0, 600, 180, 0, 0, 1])
        self.assertIsNone(result)
        self.assertTrue(reason.startswith("grasp_width_out_of_range"), reason)

    def test_rgb_fallback_extracts_tilted_transparent_cup_waist(self):
        import cv2
        import math

        # Flat floor depth + sparse measured_valid simulates a transparent plastic cup where depth-surface fails.
        depth = np.full((360, 640), .40, np.float32)
        measured_valid = np.zeros_like(depth, dtype=bool)
        bgr = np.full((360, 640, 3), 115, np.uint8)
        # Draw a tilted hollow cup outline (long ~130px, short waist ~72px at ~30 deg)
        rect = ((320.0, 180.0), (130.0, 72.0), 30.0)
        box = np.int32(cv2.boxPoints(rect))
        cv2.polylines(bgr, [box], True, (220, 220, 220), 3)
        cv2.line(bgr, tuple(box[0]), tuple(box[3]), (245, 245, 245), 4)
        xs, ys = box[:, 0], box[:, 1]
        bbox = [int(xs.min()) - 4, int(ys.min()) - 4, int(xs.max()) + 4, int(ys.max()) + 4]
        cam = [358.5, 0, 320.0, 0, 358.5, 180.0, 0, 0, 1]

        result, reason = choose_grasp(depth, measured_valid, bbox, cam, bgr=bgr)
        self.assertIsNotNone(result, reason)
        self.assertIsNone(reason)
        point, axis, width = result
        self.assertAlmostEqual(point[2], .40, places=3)
        self.assertTrue(.06 <= width <= .105, f"unexpected width={width}")
        # Short (jaw pinch) axis should be perpendicular to 30 deg -> ~120 deg (or -60 deg)
        angle_deg = math.degrees(math.atan2(axis[1], axis[0])) % 180.0
        self.assertLess(min(abs(angle_deg - 120.0), 180.0 - abs(angle_deg - 120.0)), 12.0, f"angle={angle_deg}")

    def test_rgb_fallback_rejects_too_wide_tray(self):
        import cv2

        depth = np.full((360, 640), .52, np.float32)
        measured_valid = np.zeros_like(depth, dtype=bool)
        bgr = np.full((360, 640, 3), 115, np.uint8)
        # 130x120 px at 0.52m with fx=358.5 -> ~17.4 cm wide (exceeds 10.5 cm gripper limit)
        cv2.rectangle(bgr, (255, 120), (385, 240), (220, 220, 220), 3)
        cam = [358.5, 0, 320.0, 0, 358.5, 180.0, 0, 0, 1]
        result, reason = choose_grasp(depth, measured_valid, [250, 115, 390, 245], cam, bgr=bgr)
        self.assertIsNone(result)
        self.assertIn("grasp_rgb_width_out_of_range", reason)

    def test_depth_calibration_cutoff_is_5cm(self):
        from jubjub_robot.depth_calibration import calibrate_depth

        rng = np.random.default_rng(7)
        pred = np.linspace(0.2, 0.8, 360 * 640, dtype=np.float32).reshape(360, 640)
        # 3.5 cm median error -> MUST PASS under new 5.0 cm cutoff (would have failed at 3.0 cm!)
        noise_ok = rng.choice([-0.035, 0.035], size=pred.shape).astype(np.float32)
        measured_ok = (0.5 * pred + 0.15 + noise_ok).astype(np.float32)
        aligned, stats = calibrate_depth(measured_ok, pred)
        self.assertTrue(np.isfinite(aligned).all())
        self.assertLessEqual(stats["median_error"], 0.05)

        # 6.0 cm median error -> MUST STILL REJECT
        noise_bad = rng.choice([-0.060, 0.060], size=pred.shape).astype(np.float32)
        measured_bad = (0.5 * pred + 0.15 + noise_bad).astype(np.float32)
        with self.assertRaises(ValueError):
            calibrate_depth(measured_bad, pred)

    def test_calibrated_model_depth_works_when_ir_sensor_is_sparse(self):
        # Transparent cup: Orbbec IR measured_valid is 0 on the cup, but calibrated model depth is filled.
        depth = np.full((360, 640), 0.37, np.float32)
        depth[110:250, 275:365] = 0.30  # ~7 cm raised cup
        measured_valid = np.ones_like(depth, dtype=bool)
        measured_valid[110:250, 275:365] = False  # 0 IR points on transparent cup!
        result, reason = choose_grasp(
            depth, measured_valid, [265, 100, 375, 260], [358.5, 0, 320, 0, 358.5, 180, 0, 0, 1]
        )
        self.assertIsNotNone(result, reason)
        self.assertIsNone(reason)
        point, _, width = result
        self.assertAlmostEqual(point[2], 0.30, places=3)
        self.assertTrue(0.04 <= width <= 0.10, f"unexpected width={width}")

    def test_compute_grasp_heights_adapts_to_object_height(self):
        from jubjub_robot.collection_geometry import compute_grasp_heights

        self.assertEqual(compute_grasp_heights(0.030), (0.135, 0.025))
        hover_cup, grasp_cup = compute_grasp_heights(0.070)
        self.assertAlmostEqual(grasp_cup, 0.055, places=4)
        self.assertAlmostEqual(hover_cup, 0.160, places=4)
        hover_tall, grasp_tall = compute_grasp_heights(0.110)
        self.assertAlmostEqual(grasp_tall, 0.065, places=4)
        self.assertAlmostEqual(hover_tall, 0.170, places=4)


if __name__ == "__main__":
    unittest.main()
