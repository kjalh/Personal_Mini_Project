"""Close confirmation with synthetic, timestamped camera updates."""

import asyncio
import unittest

from jubjub_robot.jubjub_manager import JubjubManager
from test_v2_collection_pipeline import FakeAdapter, FakeInputs, make_track


class DemoTracking(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.manager = JubjubManager(FakeAdapter(), inputs=FakeInputs())
        self.ref = make_track(1, 1)

    async def observe(self, *frames, **options):
        task = asyncio.create_task(self.manager._observe_target(
            self.ref, timeout=.15, required_count=2, allow_material_change=True, **options))
        for frame in frames:
            await asyncio.sleep(.01)
            self.manager.update_tracks(frame)
        return await task

    async def test_reassigned_after_occlusion_uses_latest_detection(self):
        final = make_track(9, 4, x=.41, odom_x=.26)
        found = await self.observe([make_track(7, 2)], [], [final])
        self.assertEqual(found, final)

    async def test_material_flicker_still_requires_grasp_surface(self):
        found = await self.observe([make_track(1, 2, material="general", confidence=.51)],
                                   [make_track(1, 3)])
        self.assertEqual(found["material"], "plastic")
        self.assertTrue(found.get("material_changed"))

    async def test_reassigned_with_material_flip_keeps_stronger_reference(self):
        found = await self.observe([make_track(1, 2)],
                                   [make_track(8, 3, material="general", confidence=.51)])
        self.assertEqual(found, dict(make_track(8, 3, material="general", confidence=.51),
                                     material="plastic", material_changed=True))

    async def test_neighbor_cannot_replace_missing_reference_by_persistence(self):
        self.assertIsNone(await self.observe([make_track(7, 2, y=.09)],
                                             [make_track(7, 3, y=.09)]))

    async def test_two_neighbors_do_not_elect_nearest_replacement(self):
        self.assertIsNone(await self.observe(*[
            [make_track(7, stamp, y=.01), make_track(9, stamp, y=-.02)] for stamp in (2, 3)]))

    async def test_ambiguous_first_frame_cannot_bridge_to_neighbor(self):
        self.assertIsNone(await self.observe([make_track(1, 2), make_track(7, 2, y=.01)],
                                             [make_track(7, 3, y=.01)]))

    async def test_id_reuse_with_class_and_position_jump_is_not_flicker(self):
        self.assertIsNone(await self.observe([make_track(1, 2)],
                                             [make_track(1, 3, y=.09, material="general")]))

    async def test_id_change_needs_unique_close_overlapping_boxes_and_odom(self):
        no_odom = make_track(9, 3)
        del no_odom["odom_x"]
        for frame in ([make_track(9, 3), make_track(8, 3)], [make_track(9, 3, y=.05)],
                      [dict(make_track(9, 3), bbox=[230, 120, 290, 180])], [no_odom]):
            with self.subTest(frame=frame):
                self.manager.update_tracks([])
                self.assertIsNone(await self.observe([make_track(7, 2)], frame))

    async def test_cached_replacement_and_one_new_frame_do_not_confirm(self):
        self.manager.update_tracks([make_track(8, 2)])
        self.assertIsNone(await self.observe([make_track(8, 3)]))

    async def test_duplicate_capture_and_prediction_are_not_new_sightings(self):
        self.assertIsNone(await self.observe([make_track(1, 2)], [make_track(9, 2)],
                                             [dict(make_track(9, 3), observed=False)]))

    async def test_expired_first_frame_does_not_confirm(self):
        self.manager.inputs.is_track_fresh = lambda stamp: (
            stamp["sec"] >= self.manager.latest_tracks[0]["last_seen"]["sec"])
        self.assertIsNone(await self.observe([make_track(1, 2)], [make_track(1, 3)]))

    async def test_side_retry_does_not_gain_id_switch(self):
        self.assertIsNone(await self.observe([make_track(7, 2)], [make_track(9, 3)], side_retry=True))
