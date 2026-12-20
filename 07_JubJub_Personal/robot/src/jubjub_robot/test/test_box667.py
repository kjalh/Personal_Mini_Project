import math
import unittest
import cv2
import numpy as np
from test_bin_sorter import render_synthetic_marker_image
from jubjub_robot import bin_sorter as b


class Box667(unittest.TestCase):
    def test_upright_projection(self):
        k=np.array([[358.48,0,318.16],[0,358.48,180.18],[0,0,1.]])
        for pitch in (0., .34, .58):
            tilt=cv2.Rodrigues(np.array([pitch,0.,0.]))[0]
            n=tilt@np.array([0.,-1.,0.])
            r=cv2.Rodrigues(tilt@np.diag([1.,-1.,-1.]))[0]
            centers={0:np.array([-.145,.165,.48]),3:np.array([.145,.165,.48])}
            img=render_synthetic_marker_image([(mid,r,tilt@c) for mid,c in centers.items()],k)
            result=b.detect_markers_drop_points_cam(img,k,np.zeros(5),floor_normal_cam=n,upright=True)
            self.assertEqual(set(result),{0,3},pitch)
            for mid,c in centers.items():
                measured=tilt.T@result[mid]
                self.assertLess(np.linalg.norm(measured-(c-[0,0,.21])),.025,(pitch,mid,measured))
            self.assertFalse(b.detect_markers_drop_points_cam(img,k,np.zeros(5),
                             floor_normal_cam=tilt@np.array([0.,0.,-1.]),upright=True))

    def test_approach(self):
        for x,y in ((.5,.15),(.30,0),(.27,.15),(.85,-.16)):
            for _ in range(6):
                if math.hypot(x,y)<=.285:
                    break
                dx,dy=b.box_step({0:(x,y,b.BOX_RELEASE)})
                self.assertTrue(.07<=math.hypot(dx,dy)<=.20)
                x-=dx
                y-=dy
                self.assertGreaterEqual(x-b.BOX_INSET,.20-1e-8)
            self.assertIsNotNone(b.stable_drop_point([(x,y,b.BOX_RELEASE)]*3))

    def test_reject_bad_targets(self):
        for x in (.18,1.21,float("nan")):
            self.assertIsNone(b.box_step({0:(x,0,b.BOX_RELEASE)}))
        self.assertIsNone(b.box_step({0:(.5,-.15,b.BOX_RELEASE),3:(.5,.15,b.BOX_RELEASE)}))
