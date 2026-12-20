import math
import unittest
from types import SimpleNamespace as NS

import numpy as np

from jubjub_robot.patrol_goal import approach_allowed, patrol_goal


def grid(cells, yaw=0.0):
    origin = NS(position=NS(x=0.0, y=0.0),
                orientation=NS(w=math.cos(yaw/2), z=math.sin(yaw/2), x=0., y=0.))
    h, w = cells.shape
    return NS(header=NS(frame_id="map"), info=NS(origin=origin, height=h, width=w, resolution=.1),
              data=cells.ravel())


class PatrolGoalTests(unittest.TestCase):
    def setUp(self):
        self.mask = np.zeros((35, 40), dtype=np.int8)
        self.mask[:, 20:25] = 100
        self.cost = np.zeros_like(self.mask)
        self.start = (.75, 1.75)
        self.goal = (2.44, 1.76)

    def test_selects_nearest_reachable_center_with_arrival_clearance(self):
        point = patrol_goal(grid(self.mask), grid(self.cost), self.start, self.goal)
        self.assertAlmostEqual(point[0], 1.65)
        self.assertAlmostEqual(point[1], 1.75)

    def test_unmasked_goals_keep_exact_coordinates(self):
        self.assertEqual(patrol_goal(grid(self.mask), None, self.start, self.start), self.start)

    def test_blocked_pick_goal_is_not_projected_or_dispatched(self):
        self.assertFalse(approach_allowed(grid(self.mask), grid(self.cost), self.goal))
        for value in (-1, 99, 100):
            self.cost[17, 7] = value
            self.assertFalse(approach_allowed(grid(self.mask), grid(self.cost), self.start))
        self.cost[17, 7] = 0
        self.assertTrue(approach_allowed(grid(self.mask), grid(self.cost), self.start))

    def test_no_motion_when_start_blocked_or_maps_missing(self):
        self.cost[:, :15] = -1
        self.assertIsNone(patrol_goal(grid(self.mask), grid(self.cost), self.start, self.goal))
        self.assertIsNone(patrol_goal(None, grid(self.cost), self.start, self.goal))
        self.assertIsNone(patrol_goal(grid(self.mask), None, self.start, self.goal))
        self.assertIsNone(patrol_goal(grid(self.mask), grid(self.cost), self.start, (-1., 0.)))

    def test_costmap_wall_and_rotated_origin(self):
        self.cost[:, 15] = 100
        # A ninety-degree rotation maps (x,y) to (-y,x).
        point = patrol_goal(grid(self.mask, math.pi/2), grid(self.cost, math.pi/2),
                            (-1.75, .75), (-1.76, 2.44))
        self.assertAlmostEqual(point[0], -1.75)
        self.assertAlmostEqual(point[1], 1.45)
