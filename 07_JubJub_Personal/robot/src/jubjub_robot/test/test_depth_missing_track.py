import asyncio,unittest,math
from unittest.mock import AsyncMock,Mock,patch
from types import SimpleNamespace as N
import test_field_patrol as FP
from test_v2_collection_pipeline import make_track
from jubjub_robot.jubjub_manager import JubjubManager

class MissingTrack(unittest.IsolatedAsyncioTestCase):
 def setUp(self):
  c=FP.FieldPatrol();c.setUp();self.c=c;self.m=c.m;self.i=c.inputs
  self.ref=dict(c.target,material="plastic",class_name="plastic")
  self.i.candidate_matches_reference=Mock(return_value=True)
  self.values=[dict(self.ref,depth_m=.36),dict(self.ref,depth_m=.365)]
  self.i.refine_candidate=AsyncMock(side_effect=lambda _:self.values.pop(0))
 def candidate(self,n):
  return dict(class_id=self.ref["class_id"],class_name="plastic",confidence=.9,
              bbox=[231,180,361,260],has_depth=False,depth_m=0.,depth_sample_ratio=.05,
              frame_id="optical",stamp=dict(sec=20+n,nanosec=0))
 async def replay(self,mode="good",frames=6,side_retry=False):
  clock=N(monotonic=Mock(return_value=0.))
  rows=iter(range(frames))
  async def tick(dt):
   n=next(rows,None)
   clock.monotonic.return_value+=dt
   if n is None:clock.monotonic.return_value=9.;return
   c=self.candidate(n if mode!="duplicate" else 0)
   if mode=="relabel":c["class_id"]+=1
   if mode=="depth":c["has_depth"]=True
   if mode=="ambiguous":self.m.update_candidates([c,dict(c)]);return
   if mode=="stop" and n>=2:self.m.request_stop()
   self.m.update_candidates([c])
  with patch("jubjub_robot.jubjub_manager.time",clock),patch("jubjub_robot.jubjub_manager.asyncio.sleep",new=tick):
   return await self.m._refine_missing_track(self.ref,side_retry=side_retry)
 async def test_two_calibrations_new_point_and_preserve_track_identity(self):
  value=await self.replay()
  self.assertEqual(value["track_id"],self.ref["track_id"])
  self.assertEqual(self.i.refine_candidate.await_count,2)
  self.assertAlmostEqual(self.m._distance_to(value),.26)
  self.assertAlmostEqual(value["depth_m"],.365)
 async def test_ambiguous_duplicate_stopped_other_class_and_depth_not_promoted(self):
  for mode in ("ambiguous","duplicate","stop","relabel","depth"):
   self.setUp()
   with self.subTest(mode=mode):self.assertIsNone(await self.replay(mode))
 async def test_side_refinement_can_follow_contact_displacement_but_not_large_jump(self):
  for shift,accept in ((.20,True),(.31,False)):
   self.setUp()
   for item in self.values:item["odom_x"]+=shift;item["x"]+=shift
   value=await self.replay(side_retry=True)
   self.assertEqual(value is not None,accept)
  self.i.candidate_matches_reference.assert_called_with(unittest.mock.ANY,self.ref,tolerance_m=.15)
 async def test_projection_rejection_prevents_model_call(self):
  self.i.candidate_matches_reference.return_value=False
  self.assertIsNone(await self.replay())
  self.i.refine_candidate.assert_not_awaited()
 async def test_calibration_failure_stale_map_odom_disagreement_rejects(self):
  for which in ("none","nan","map_only","jump","height","inconsistent"):
   self.setUp()
   if which=="none":self.values=[None]
   if which=="nan":self.values[0]["depth_m"]=math.nan
   if which=="map_only":
    for k in ("odom_x","odom_y","odom_z"):self.values[0].pop(k,None)
   if which=="jump":self.values[0]["odom_x"]+=.3
   if which=="height":self.values[0]["odom_z"]=.2
   if which=="inconsistent":self.values[1]["depth_m"]+=.2
   with self.subTest(which=which):self.assertIsNone(await self.replay())
 async def test_model_distance_above_reach_uses_existing_approach(self):
  self.m._prepare_view=AsyncMock()
  self.m._observe_target=AsyncMock(return_value=None)
  value=dict(self.ref,x=.37,odom_x=.37,depth_m=.41)
  self.m._refine_missing_track=AsyncMock(return_value=value)
  self.m._correct_pick_distance=AsyncMock(return_value=None)
  self.assertIsNone(await self.m._confirm_for_pick(self.ref,0))
  self.m._correct_pick_distance.assert_awaited_once_with(value,0,.37)
 async def test_normal_3d_observation_never_calls_model(self):
  self.m._prepare_view=AsyncMock()
  self.m._observe_target=AsyncMock(return_value=self.ref)
  self.m._refine_missing_track=AsyncMock()
  self.assertEqual(await self.m._confirm_for_pick(self.ref,0),self.ref)
  self.m._refine_missing_track.assert_not_awaited()

class Projection(unittest.TestCase):
 def test_projection_uses_capture_and_odom_reference(self):
  from jubjub_robot.robot_inputs import RobotInputs
  point=N(x=0.,y=0.,z=.3)
  source=N(_refinement_camera_info=N(header=N(frame_id="optical"),width=640,height=360,k=[350,0,320,0,350,180,0,0,1]),
           is_track_fresh=lambda _:True,tf_buffer=N(lookup_transform=Mock(return_value="tf")))
  candidate=dict(frame_id="optical",stamp=dict(sec=11,nanosec=0),bbox=[280,150,360,220])
  ref=dict(x=99.,y=99.,z=99.,odom_x=0.,odom_y=0.,odom_z=.3)
  with patch("jubjub_robot.robot_inputs.do_transform_point",return_value=N(point=point)):
   self.assertTrue(RobotInputs.candidate_matches_reference(source,candidate,ref))
   self.assertEqual(source.tf_buffer.lookup_transform.call_args.args[:2],("optical","odom"))
   self.assertFalse(RobotInputs.candidate_matches_reference(source,{**candidate,"bbox":[0,0,20,20]},ref))
