import asyncio,sys,types,unittest

# This module mutates dependency stubs, so never import it into a ROS suite.
# Only run_tests.py --stubs creates a fileless rclpy with the shared Msg type.
_ros=sys.modules.get('rclpy')
_node=sys.modules.get('rclpy.node')
_time=sys.modules.get('builtin_interfaces.msg')
if (_ros is None or getattr(_ros,'__file__',None)
    or _node is None or _time is None
    or getattr(_node,'Node',None) is not getattr(_time,'Time',None)
    or getattr(getattr(_node,'Node',None),'__name__',None)!='Msg'):
 raise unittest.SkipTest('Windows run_tests.py --stubs only; no real ROS dependency mutation')

from types import SimpleNamespace as N,MethodType
from unittest.mock import Mock,AsyncMock,patch
import numpy as np

# Load the real detector class without running a ROS node or YOLO constructor.
import std_msgs.msg,sensor_msgs.msg,message_filters,geometry_msgs.msg
class XYZ(N):
 def __init__(self,**kw):super().__init__(**dict(x=0.,y=0.,z=0.)|kw)
geometry_msgs.msg.Point=XYZ
geometry_msgs.msg.Vector3=XYZ
std_msgs.msg.Header=N
sensor_msgs.msg.Image=N
message_filters.ApproximateTimeSynchronizer=N
sys.modules.setdefault('cv_bridge',types.ModuleType('cv_bridge')).CvBridge=N
sys.modules.setdefault('ultralytics',types.ModuleType('ultralytics')).YOLO=N
from jubjub_robot.trash_detector import TrashDetector
from jubjub_robot.robot_inputs import RobotInputs
from tf2_ros import TransformException

GRASP=((0.,0.,.3),(1.,0.,0.),.06)

class Detector(unittest.TestCase):
 def setUp(self):
  header=N(stamp=N(sec=999,nanosec=0),frame_id='optical')
  self.bgr=np.zeros((360,640,3),np.uint8)
  self.depth=np.full((360,640),300,np.uint16)
  info=N(k=[350.,0.,320.,0.,350.,180.,0.,0.,1.])
  self.node=N(frame_cache=[(header,self.bgr,self.depth,'16UC1',info)],depth_model=None,
   get_clock=lambda:N(now=lambda:N(nanoseconds=1000*10**9)),get_logger=Mock(return_value=Mock()),
   get_parameter=lambda k:N(value={'depth_unit_m':.001,'min_depth_ratio':.3,'depth_model_path':'unused'}[k]),
   project_to_camera=Mock(return_value=N(x=0.,y=0.,z=.3)),
   bridge=N(cv2_to_imgmsg=lambda *a,**kw:N(header=None)))
  for name in ['_refine_depth','_refinement_stage','sample_depth']:
   setattr(self.node,name,MethodType(getattr(TrashDetector,name),self.node))
  self.req=N(image_header=header,bbox=[250,180,350,280],plan_grasp=True,include_map=False)
  self.res=N(success=False,grasp_valid=False,reason='',grasp_axis_camera=N(x=0.,y=0.,z=0.))
 def run_service(self):return TrashDetector.refine_depth(self.node,self.req,self.res)
 def model(self):
  self.node.depth_model=N(run=Mock(return_value=[np.ones((1,252,448),np.float32)]))
 def logs(self):return ' '.join(str(c.args)for c in self.node.get_logger().info.call_args_list)
 def test_measured_plan_returns_without_loading_or_running_onnx(self):
  with patch('jubjub_robot.trash_detector.choose_grasp',return_value=(GRASP,None)) as choose:
   self.assertTrue(self.run_service().grasp_valid)
   choose.assert_called_once()
  self.assertIsNone(self.node.depth_model)
  self.assertIn('grasp_source measured_rgb',self.logs())
  self.assertIn('refine_finished',self.logs())
 def test_sparse_measured_plan_still_uses_existing_model_and_calibration(self):
  self.depth[:]=0;self.model()
  with patch('jubjub_robot.trash_detector.choose_grasp',side_effect=[(None,'sparse'),(GRASP,None)]), \
       patch('jubjub_robot.trash_detector.calibrate_depth',return_value=(np.full((360,640),.3),{'median_error':.01,'scale':1.,'offset':0.,'anchors':100})):
   result=self.run_service()
  self.assertTrue(result.grasp_valid)
  self.node.depth_model.run.assert_called_once()
  self.assertIn('name=onnx_run',self.logs());self.assertIn('name=calibration',self.logs())
 def test_include_map_and_plain_depth_requests_do_not_take_measured_shortcut(self):
  for grasp in (True,False):
   self.setUp();self.req.include_map=True;self.req.plan_grasp=grasp;self.model()
   with patch('jubjub_robot.trash_detector.choose_grasp',return_value=(GRASP,None)), \
        patch('jubjub_robot.trash_detector.calibrate_depth',return_value=(np.full((360,640),.3),{'median_error':.01,'scale':1.,'offset':0.,'anchors':100})):
    self.assertTrue(self.run_service().success)
   self.node.depth_model.run.assert_called_once()
   self.assertNotIn('name=measured_grasp',self.logs())
 def test_model_exception_keeps_existing_measured_fallback(self):
  self.model();self.node.depth_model.run.side_effect=ValueError('injected')
  with patch('jubjub_robot.trash_detector.choose_grasp',side_effect=[(None,'sparse'),(GRASP,None)]):
   result=self.run_service()
  self.assertTrue(result.grasp_valid)
  self.assertIn('status=ValueError',self.logs())
 def test_no_geometry_is_not_promoted_and_expired_frame_has_no_model_call(self):
  self.model();self.node.depth_model.run.side_effect=ValueError('injected')
  with patch('jubjub_robot.trash_detector.choose_grasp',return_value=(None,'grasp_depth_sparse')):
   self.assertFalse(self.run_service().success)
  self.setUp();self.node.get_clock=lambda:N(now=lambda:N(nanoseconds=1004*10**9))
  with patch('jubjub_robot.trash_detector.choose_grasp')as choose:
   self.assertFalse(self.run_service().success);choose.assert_not_called()
  self.assertEqual(self.res.reason,'frame_stale')
 def test_actual_planner_measured_object_and_featureless_floor(self):
  self.depth[:]=500;self.depth[90:270,280:360]=480
  self.req.bbox=[270,80,370,280]
  self.node.frame_cache[0][4].k=[600.,0.,320.,0.,600.,180.,0.,0.,1.]
  self.assertTrue(self.run_service().grasp_valid)
  self.assertIsNone(self.node.depth_model)
  self.assertTrue(.04<=self.res.grasp_width_m<=.06)
  self.setUp();self.model();self.node.depth_model.run.side_effect=ValueError('injected')
  self.assertFalse(self.run_service().success)
  self.assertIn('grasp_raised_area_small',self.res.reason)
 def test_measured_planner_exception_continues_to_existing_model(self):
  self.model()
  with patch('jubjub_robot.trash_detector.choose_grasp',side_effect=[ValueError('injected'),(GRASP,None)]), \
       patch('jubjub_robot.trash_detector.calibrate_depth',return_value=(np.full((360,640),.3),{'median_error':.01,'scale':1.,'offset':0.,'anchors':100})):
   self.assertTrue(self.run_service().grasp_valid)
  self.node.depth_model.run.assert_called_once()

class Client(unittest.IsolatedAsyncioTestCase):
 async def asyncSetUp(self):
  self.setup_client()
 def setup_client(self):
  self.future=asyncio.get_running_loop().create_future()
  self.log=Mock()
  self.cand=dict(frame_id='optical',stamp={'sec':999,'nanosec':0},bbox=[250,180,350,280])
  self.node=Mock(candidate_for_track=lambda _:self.cand,is_track_fresh=lambda _:True,
                 get_logger=lambda:self.log,refine_client=N(service_is_ready=lambda:True,call_async=lambda _:self.future))
  self.node._pending_refine_future=None
  self.track=dict(track_id=7,x=0.,y=0.)
 async def test_timeout_reports_type_and_late_response(self):
  async def timeout(awaitable,_):
   awaitable.close()
   raise asyncio.TimeoutError()
  with patch('jubjub_robot.robot_inputs.asyncio.wait_for',new=timeout):
   self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_service_timeout')
  self.assertIn('type=TimeoutError',str(self.log.warning.call_args))
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_service_busy')
  self.future.set_result(None);await asyncio.sleep(0)
  self.assertIn('grasp_service_late',str(self.log.warning.call_args))
 async def test_stale_response_and_transform_failure_do_not_return_geometry(self):
  self.future.set_result(N(success=True,grasp_valid=True))
  self.node.is_track_fresh=lambda _:False
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_frame_stale_after_service')
  self.setup_client();self.future.set_result(N(success=True,grasp_valid=True))
  self.node.tf_buffer.lookup_transform.side_effect=TransformException('no map TF')
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_service_error')
 async def test_service_failure_stays_rejected(self):
  self.future.set_result(N(success=False,grasp_valid=False,reason='grasp_depth_sparse'))
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_depth_sparse')
 async def test_depth_and_grasp_requests_share_pending_guard(self):
  async def timeout(awaitable,_):
   awaitable.close()
   raise asyncio.TimeoutError()
  with patch('jubjub_robot.robot_inputs.asyncio.wait_for',new=timeout):
   self.assertIsNone(await RobotInputs.refine_candidate(self.node,self.cand))
  self.assertIn('type=TimeoutError',str(self.log.warning.call_args))
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_service_busy')
  self.assertIsNone(await RobotInputs.refine_candidate(self.node,self.cand))
  self.log.info.assert_called_with('depth_service_busy')
  self.future.set_result(None);await asyncio.sleep(0)
  self.assertIn('depth_service_late',str(self.log.warning.call_args))
 async def test_outer_cancellation_propagates_and_keeps_pending_guard(self):
  task=asyncio.create_task(RobotInputs.grasp_point(self.node,self.track))
  await asyncio.sleep(0);task.cancel()
  with self.assertRaises(asyncio.CancelledError):await task
  self.assertFalse(self.future.done())
  self.assertIsNone(await RobotInputs.refine_candidate(self.node,self.cand))
  self.log.info.assert_called_with('depth_service_busy')
  self.future.set_result(None);await asyncio.sleep(0)
  self.assertIn('grasp_service_late',str(self.log.warning.call_args))
 async def test_success_still_requires_existing_width_axis_shift_and_height_guards(self):
  cases=[({'grasp_width_m':.2},'grasp_width_out_of_range'),
         ({'grasp_axis_camera':N(x=0.,y=0.,z=1.)},'grasp_axis_horizontal_short'),
         ({'grasp_point_camera':N(x=.061,y=0.,z=.03)},'grasp_point_shift_m'),
         ({'grasp_point_camera':N(x=0.,y=0.,z=.15)},'grasp_height_m'),
         ({'grasp_point_camera':N(x=float('nan'),y=0.,z=.03)},'grasp_geometry_nonfinite'),
         ({},None)]
  for change,reason in cases:
   self.setup_client()
   response=N(**(dict(success=True,grasp_valid=True,grasp_width_m=.06,
     grasp_point_camera=N(x=0.,y=0.,z=.03),grasp_axis_camera=N(x=1.,y=0.,z=0.))|change))
   self.future.set_result(response)
   self.node.tf_buffer.lookup_transform.return_value=N(transform=N(
    translation=N(x=0.,y=0.,z=0.),rotation=N(x=0.,y=0.,z=0.,w=1.)))
   result=await RobotInputs.grasp_point(self.node,self.track)
   if reason:
    self.assertIsNone(result);self.assertTrue(self.node.last_grasp_failure.startswith(reason))
   else:self.assertIsNotNone(result)
 async def test_depth_outer_cancellation_is_not_swallowed(self):
  task=asyncio.create_task(RobotInputs.refine_candidate(self.node,self.cand))
  await asyncio.sleep(0);task.cancel()
  with self.assertRaises(asyncio.CancelledError):await task
  self.assertFalse(self.future.done())
  self.assertIsNone(await RobotInputs.grasp_point(self.node,self.track))
  self.assertEqual(self.node.last_grasp_failure,'grasp_service_busy')
  self.future.set_result(None);await asyncio.sleep(0)
  self.assertIn('depth_service_late',str(self.log.warning.call_args))
