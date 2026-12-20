"""Close observation with a stationary camera and changing tracker IDs."""
import asyncio
import unittest

from jubjub_robot.jubjub_manager import JubjubManager
from test_v2_collection_pipeline import FakeAdapter, FakeInputs, FakeNavigator, FakePickExecutor, make_track


class CloseTrackingTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.manager = JubjubManager(FakeAdapter(), FakeNavigator(), FakePickExecutor(), FakeInputs())
        self.ref = make_track(1, 1)

    async def observe(self, *frames, **options):
        manager = self.manager
        task = asyncio.create_task(manager._observe_target(
            self.ref, timeout=.10, required_count=2, allow_material_change=True, **options,
        ))
        await asyncio.sleep(0)
        for frame in frames:
            manager.update_tracks(frame)
            while manager.perception_updated.is_set() and not task.done():
                await asyncio.sleep(0)
        return await task

    async def test_occluded_then_reassigned_returns_only_new_geometry(self):
        last = make_track(7, 3, x=.43, odom_x=.261)
        found = await self.observe([make_track(1, 2)], [], [last])
        self.assertEqual(found, last)

    async def test_flicker_back_to_reference_still_needs_grasp_surface(self):
        first = make_track(4, 2, material="general", confidence=.54)
        found = await self.observe([first], [make_track(4, 3)])
        self.assertIsNotNone(found)
        self.assertTrue(found.get("material_changed"))
        await self.manager.handle_detection(found)
        self.assertFalse(self.manager.pick_executor.picked)
        self.assertEqual(self.manager.adapter.events[-1][1]["reason"], "material_change_no_grasp_surface")

    async def test_reassignment_with_glare_keeps_existing_confidence_rule(self):
        found = await self.observe([make_track(4, 2)], [make_track(7, 3, material="general", confidence=.54)])
        self.assertIsNotNone(found)
        self.assertEqual(found["material"], "plastic")
        self.assertTrue(found["material_changed"])

    async def test_ambiguous_neighbors_cannot_supply_two_votes(self):
        self.assertIsNone(await self.observe(
            [make_track(4, 2), make_track(5, 2, y=.02)],
            [make_track(4, 3), make_track(5, 3, y=.02)],
        ))

    async def test_reassignment_requires_unique_fresh_overlapping_odom_matches(self):
        other = make_track(7, 3)
        for first, second in (
            ([make_track(1, 2), make_track(4, 2)], [other]),
            ([make_track(1, 2)], [other, make_track(4, 3)]),
            ([make_track(1, 2)], [dict(other, bbox=[181, 120, 241, 180])]),
            ([make_track(1, 2)], [dict(other, odom_x=float("nan"))]),
            ([make_track(1, 2)], [dict(other, odom_x=.29)]),
            ([make_track(1, 2, x=.32)], [make_track(7, 3, x=.32)]),
            ([make_track(1, 2)], [make_track(7, 2)]),
            ([make_track(1, 2)], [make_track(7, 5)]),
            ([make_track(1, 2)], [dict(other, observed=False)]),
        ):
            with self.subTest(first=first, second=second):
                self.manager.update_tracks([])
                self.assertIsNone(await self.observe(first, second))

    async def test_cached_reassigned_track_does_not_count_as_first_frame(self):
        self.manager.update_tracks([make_track(7, 2)])
        self.assertIsNone(await self.observe([make_track(7, 3)]))

    async def test_side_retry_does_not_mix_ids(self):
        self.assertIsNone(await self.observe([make_track(1, 2)], [make_track(7, 3)], side_retry=True))
