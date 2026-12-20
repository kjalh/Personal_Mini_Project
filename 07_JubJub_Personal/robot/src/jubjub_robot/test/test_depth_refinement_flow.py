import unittest
import asyncio
from unittest.mock import AsyncMock, Mock

import numpy as np
from geometry_msgs.msg import Point, TransformStamped, Vector3

from jubjub_robot.depth_calibration import calibrate_depth
from jubjub_robot.jubjub_manager import JubjubManager
from jubjub_robot.robot_inputs import RobotInputs


def candidate(nanosec, has_depth=False):
    return {"stamp": {"sec": 100, "nanosec": nanosec}, "frame_id": "camera",
            "bbox": [100, 100, 200, 200], "class_id": 0, "class_name": "general",
            "confidence": .8, "depth_sample_ratio": .2 if not has_depth else .5,
            "has_depth": has_depth}


class TestDepthRefinement(unittest.IsolatedAsyncioTestCase):
    async def test_grasp_axis_must_have_horizontal_direction(self):
        candidate_frame = {"frame_id": "map", "stamp": {"sec": 1, "nanosec": 0},
                           "bbox": [100, 100, 200, 200]}
        response = Mock(success=True, grasp_valid=True, reason="", grasp_width_m=.09,
                        grasp_point_camera=Point(x=.2, y=.1, z=.03),
                        grasp_axis_camera=Vector3(z=1.0))
        client = Mock()
        client.service_is_ready.return_value = True

        def call_async(_request):
            future = asyncio.get_running_loop().create_future()
            future.set_result(response)
            return future

        client.call_async.side_effect = call_async
        transform = TransformStamped()
        transform.transform.rotation.w = 1.0
        inputs = Mock(candidate_for_track=lambda _: candidate_frame,
                      refine_client=client, tf_buffer=Mock())
        inputs.tf_buffer.lookup_transform.return_value = transform
        track = {"x": .2, "y": .1}
        response.grasp_valid = False
        response.reason = "grasp_width_out_of_range min=0.046 max=0.053 allowed=0.04-0.10"
        self.assertIsNone(await RobotInputs.grasp_point(inputs, track))
        inputs.get_logger().info.assert_called_with(f"Grasp surface unavailable: {response.reason}")
        response.grasp_valid = True
        self.assertIsNone(await RobotInputs.grasp_point(inputs, track))
        response.grasp_axis_camera = Vector3(x=1.0)
        self.assertEqual((await RobotInputs.grasp_point(inputs, track))[1], 0.0)

    async def test_confirm_track_waits_until_target_is_within_30_cm(self):
        inputs = Mock(position={"x": 0, "y": 0})
        inputs.ready.return_value = True
        inputs.is_track_fresh.return_value = True
        manager = JubjubManager(object(), inputs=inputs)
        initial = {"track_id": 7, "material": "general", "confidence": .8,
                   "observed": True, "last_seen": {"sec": 100, "nanosec": 1},
                   "x": .31, "y": 0, "z": .03}
        manager._prepare_view = AsyncMock()
        manager._approach_target = AsyncMock(return_value=True)
        task = asyncio.create_task(manager._confirm_for_pick(initial, 0))
        await asyncio.sleep(.01)  # enter observation before publishing the first frame
        for stamp in (2, 3):
            manager.latest_tracks = [{**initial, "last_seen": {"sec": 100, "nanosec": stamp}}]
            await asyncio.sleep(.06)
        self.assertFalse(task.done())
        for stamp in (4, 5):
            manager.latest_tracks = [{**initial, "x": .29,
                                      "last_seen": {"sec": 100, "nanosec": stamp}}]
            await asyncio.sleep(.06)
        confirmed = await asyncio.wait_for(task, .5)
        self.assertEqual(confirmed["last_seen"]["nanosec"], 5)
        manager._approach_target.assert_awaited_once()

    def test_model_is_scaled_to_sensor_and_holes_are_filled(self):
        prediction = np.tile(np.linspace(.2, .8, 448), (252, 1)).astype(np.float32)
        measured = prediction * 1.2 + .03
        measured[:, 180:260] = 0
        aligned, stats = calibrate_depth(measured, prediction)
        self.assertGreater(stats["anchors"], 64)
        self.assertLess(stats["median_error"], .03)
        self.assertAlmostEqual(float(np.median(aligned[:, 180:260])),
                               float(np.median(prediction[:, 180:260] * 1.2 + .03)), places=2)

    def test_2d_candidate_needs_two_observations(self):
        inputs = Mock()
        inputs.ready.return_value = True
        inputs.is_track_fresh.return_value = True
        picker = Mock()
        picker.ready.return_value = True
        manager = JubjubManager(object(), pick_executor=picker, inputs=inputs, enable_2d_candidate=True)
        manager.image_size = (640, 360)
        manager.update_candidates([candidate(1)])
        self.assertIsNone(manager._select_image_candidate())
        manager.update_candidates([candidate(2)])
        self.assertEqual(manager._select_image_candidate()["stamp"]["nanosec"], 2)

    async def test_low_ratio_requests_model_and_rejects_large_shift(self):
        track = {"last_seen": {"sec": 100, "nanosec": 1}, "depth_sample_ratio": .5,
                 "x": .3, "y": .0, "z": .02, "depth_m": .3, "track_id": 7}

        class Inputs:
            def is_track_fresh(self, _stamp):
                return True

            def candidate_for_track(self, _track):
                return candidate(1, has_depth=True)

            async def refine_candidate(self, _candidate):
                return {"x": .31, "y": .0, "z": .01, "depth_m": .32}

        inputs = Inputs()
        manager = JubjubManager(object(), inputs=inputs, enable_depth_refinement=True)
        track.update(odom_x=.28, odom_y=.02, odom_z=.04)
        refined = await manager.refine_target(track)
        self.assertNotIn("odom_x", refined)
        self.assertAlmostEqual(refined["x"], .31)
        self.assertAlmostEqual(refined["depth_m"], .32)
        inputs.refine_candidate = lambda _candidate: far_point()
        self.assertIsNone(await manager.refine_target(track))

    async def test_pick_result_waits_for_two_new_frames_without_target(self):
        track = {"track_id": 7, "class_id": 0, "material": "general", "confidence": .9,
                 "bbox": [100, 100, 200, 200], "observed": True,
                 "last_seen": {"sec": 100, "nanosec": 1}, "x": .25, "y": 0, "z": .04}
        inputs = Mock(jpeg=b"image", position={"x": 0, "y": 0})
        inputs.grasp_point = AsyncMock(return_value=None)
        inputs.ready.return_value = True
        inputs.is_track_fresh.return_value = True
        picker = Mock()
        picker.ready.return_value = True
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(True, None))
        adapter = Mock()
        adapter.send_event = AsyncMock()
        manager = JubjubManager(adapter, pick_executor=picker, inputs=inputs)
        manager.latest_tracks = [track]
        manager.refine_target = AsyncMock(return_value=track)
        task = asyncio.create_task(manager.handle_detection(track))
        for _ in range(100):
            if picker.pick.await_count:
                break
            await asyncio.sleep(.01)
        self.assertEqual(picker.pick.await_count, 1)
        manager.update_candidates([candidate(2, has_depth=True)])
        await asyncio.sleep(.1)
        manager.update_candidates([])
        await asyncio.sleep(.1)
        self.assertFalse(task.done())
        manager.update_candidates([])
        await asyncio.wait_for(task, 1.0)
        picker.deposit.assert_awaited_once_with("general")
        self.assertEqual(adapter.send_event.await_args_list[-1].args[1]["result"], "collected")

    async def test_deposit_failure_is_not_reported_as_collected(self):
        track = {"track_id": 7, "class_id": 0, "material": "general", "confidence": .9,
                 "bbox": [100, 100, 200, 200], "observed": True,
                 "last_seen": {"sec": 100, "nanosec": 1}, "x": .25, "y": 0, "z": .04}
        inputs = Mock(jpeg=b"image", position={"x": 0, "y": 0})
        inputs.grasp_point = AsyncMock(return_value=None)
        inputs.ready.return_value = True
        inputs.is_track_fresh.return_value = True
        picker = Mock()
        picker.ready.return_value = True
        picker.pick = AsyncMock(return_value=(True, None))
        picker.deposit = AsyncMock(return_value=(False, "deposit_unreachable"))
        adapter = Mock()
        adapter.send_event = AsyncMock()
        manager = JubjubManager(adapter, pick_executor=picker, inputs=inputs)
        manager.latest_tracks = [track]
        manager.refine_target = AsyncMock(return_value=track)
        task = asyncio.create_task(manager.handle_detection(track))
        for _ in range(100):
            if picker.pick.await_count:
                break
            await asyncio.sleep(.01)
        manager.update_candidates([])
        await asyncio.sleep(.1)
        manager.update_candidates([])
        with self.assertRaisesRegex(RuntimeError, "deposit_unreachable"):
            await asyncio.wait_for(task, 1.0)
        self.assertTrue(manager.stop_requested)
        result = adapter.send_event.await_args_list[-1].args[1]
        self.assertEqual(result["result"], "failed")
        self.assertEqual(result["reason"], "deposit_unreachable")


async def far_point():
    return {"x": .8, "y": .0, "z": .01, "depth_m": .8}


if __name__ == "__main__":
    unittest.main()
