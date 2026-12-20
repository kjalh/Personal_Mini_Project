import unittest
from unittest.mock import AsyncMock
import test_field_patrol as FP
from jubjub_robot.robot_types import NavigationResult

class RetryDepth(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  c=FP.FieldPatrol();c.setUp()
  self.m,self.i,self.p=c.m,c.inputs,c.picker
  self.target=c.target
  self.m._observe_target=AsyncMock(return_value=None)
  self.m._refine_missing_track=AsyncMock(return_value=dict(self.target))
 def side(self):
  self.m._prepare_view=AsyncMock()
  self.p.verify_servos=AsyncMock(return_value=True)
  async def moved(point,**kw):
   self.i.position=dict(x=.04,y=-.14,yaw=kw["yaw"])
   self.i.odom_position=dict(self.i.position)
   return NavigationResult.SUCCEEDED,None
  self.m._move_until_target=moved
 async def test_stationary_depth_recovers_fresh_point(self):
  value=await self.m._stationary_retry_target(self.target)
  self.assertIsNotNone(value)
  self.assertEqual(value["track_id"],self.target["track_id"])
  self.m._refine_missing_track.assert_awaited_once_with(self.target)
 async def test_side_depth_recovers_after_real_pose_change(self):
  self.side()
  value=await self.m._side_retry_target(self.target)
  self.assertIsNotNone(value)
  self.m._refine_missing_track.assert_awaited_once_with(self.target, side_retry=True)
 async def test_normal_tracks_never_start_model_fallback(self):
  self.m._observe_target.return_value=self.target
  await self.m._stationary_retry_target(self.target)
  self.side()
  await self.m._side_retry_target(self.target)
  self.m._refine_missing_track.assert_not_awaited()
 async def test_refinement_failure_does_not_reuse_old_coordinates(self):
  self.m._refine_missing_track.return_value=None
  self.assertIsNone(await self.m._stationary_retry_target(self.target))
  self.side()
  self.assertIsNone(await self.m._side_retry_target(self.target))
  self.assertFalse(self.p.picked)
 async def test_stop_during_observation_prevents_refinement(self):
  async def observed(*args,**kw):
   self.m.request_stop()
   return None
  self.m._observe_target.side_effect=observed
  self.assertIsNone(await self.m._stationary_retry_target(self.target))
  self.m._refine_missing_track.assert_not_awaited()
 async def test_stop_during_refinement_prevents_pick(self):
  async def refine(*args):
   self.m.request_stop()
   return self.target
  self.m._refine_missing_track.side_effect=refine
  self.assertIsNone(await self.m._stationary_retry_target(self.target))
  self.assertFalse(self.p.picked)
 async def test_side_refined_point_outside_arm_reapproaches(self):
  self.side()
  self.m._refine_missing_track.return_value=dict(self.target,x=.36,odom_x=.36)
  self.m._correct_pick_distance=AsyncMock(return_value=self.target)
  self.assertIsNotNone(await self.m._side_retry_target(self.target))
  self.m._correct_pick_distance.assert_awaited_once()
 async def test_stationary_shifted_far_and_handled_still_reject(self):
  for row in [dict(self.target,x=.42,odom_x=.42),dict(self.target,x=.13,odom_x=.13)]:
   self.m._refine_missing_track.return_value=row
   self.assertIsNone(await self.m._stationary_retry_target(self.target))
  self.m._refine_missing_track.return_value=self.target
  self.m.handled_tracks.add(self.target["track_id"])
  self.assertIsNone(await self.m._stationary_retry_target(self.target))
