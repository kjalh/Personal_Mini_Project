import asyncio
import math
import unittest
from unittest.mock import AsyncMock
import numpy as np
import test_bin_clearance as t
from jubjub_robot import bin_sorter as b

INITIAL = {0:(.3865535056008022,-.11273577891957803,.22),3:(.3376132474890854,-.41469517838880154,.22)}
FINAL = {0:(.29127981947693127,.024776979960258072,.22),3:(.2639634796544557,-.2697861587121536,.22)}

def transform(points,dx,dy,turn=0.):
    c,s = math.cos(turn),math.sin(turn)
    return {m:((x-dx)*c+(y-dy)*s,(y-dy)*c-(x-dx)*s,z) for m,(x,y,z) in points.items()}

def fixture():
    f=t.BinClearance()
    f.setUp()
    f.sorter.fk_offset=(-.0045,0.,.0223)
    return f.sorter

def scan(s,points,n=7):
    pairs=[points]*n
    s._box_axes={}
    result={}
    for m,pt in points.items():
        raw,goal,reason=b.marker_assessment([pt]*7)
        s.last_marker_checks[m]=(7,raw,reason)
        if goal is not None:
            result[m]=goal
        axis=b.confirmed_box_axis(pairs,m,pt)
        if axis:
            s._box_axes[m]=(pt,axis)
    s._resolve_interiors(result,pairs)
    return result

async def replay(start):
    s=fixture()
    events=[]
    points=start
    async def observe(sides):
        return scan(s,points,0 if points is INITIAL else 7)
    async def move(dx,dy,turn=0.):
        nonlocal points
        events.append(('move',dx,dy,math.degrees(turn)))
        points=transform(points,dx,dy,turn)
        return True
    actual=None
    async def steps(*commands):
        nonlocal actual
        for pulses,duration in commands:
            if not isinstance(pulses,int):
                actual=pulses
        return True
    async def read(ids):
        return actual
    original=s._drop_to_side
    async def drop(side,goal):
        stages,offset=s._drop_paths[side]
        checks=t.validate(b.BIN_ARM_PULSES[side][0],stages,offset,s.clearance)
        events.append((side,t.tip(stages[-1],offset),checks[-1]['min_z']))
        return await original(side,goal)
    s.scan_for_sides=observe
    s._move_steps=steps
    s._read_positions=read
    s._drop_to_side=drop
    s._fresh_hover_frame=AsyncMock(return_value=np.zeros((360,640,3),np.uint8))
    s._transfer_grip=AsyncMock(return_value=600)
    s.record('plastic')
    s.record('general')
    result=await s.empty_with_approach(move)
    return result,events,points,s.sortable_sides()

class Center676(unittest.IsolatedAsyncioTestCase):
    async def test_both_stationary(self):
        for start,count in [(FINAL,1),(INITIAL,2)]:
            result,events,points,left=await replay(start)
            self.assertTrue(result[0],(result,events))
            self.assertFalse(left)
            self.assertEqual([e[0] for e in events],['move']*count+['left','right'])
            for side,tip,z in events[-2:]:
                self.assertTrue(b.inside_box(tip,points[b.MARKER_FOR_SIDE[side]],(1.,0.)))
                self.assertGreaterEqual(z,.20)

    def test_pair_required(self):
        pts=transform(FINAL,*b.center_step(FINAL))
        self.assertFalse(scan(fixture(),pts,2))
        self.assertFalse(scan(fixture(),{0:pts[0]}))
        self.assertIsNone(b.center_step({0:FINAL[3],3:FINAL[0]}))
        self.assertIsNone(b.center_step({0:(.4,.25,.22),3:(.4,-.25,.22)}))

    def test_keep_reachable(self):
        pts={0:(.255,.10,.22),3:(.255,-.10,.22)}
        self.assertEqual(scan(fixture(),pts),pts)

    async def test_mixed_distance_retries_once(self):
        s=fixture()
        s.record('plastic')
        s.record('general')
        async def observe():
            s.last_marker_checks={0:(7,(.246,.1,.22),None),3:(7,(.251,-.18,.22),'reach')}
            return False,'left:drop_too_close,right:marker_unconfirmed'
        s.empty_at_home=observe
        move=AsyncMock(return_value=True)
        self.assertFalse((await s.empty_with_approach(move))[0])
        self.assertEqual(move.await_count,1)
        self.assertLess(move.await_args.args[0],0.)

    async def test_imperfect_alignment(self):
        pts=transform(FINAL,*b.center_step(FINAL))
        result,events,_,left=await replay(transform(pts,0.,.008,0.))
        self.assertTrue(result[0],result)
        self.assertEqual([e[0] for e in events],['left','right'])

    def test_partial_instead_of_error(self):
        import test_field_patrol as field
        f=field.FieldPatrol()
        f.setUp()
        f.sorter.record('plastic')
        f.sorter.record('general')
        for reason in ('left:drop_too_close,right:marker_unconfirmed','left:marker_unconfirmed,right:marker_unconfirmed',
                       'drop_approach_budget_exhausted','drop_approach_unconfirmed'):
            report=f.m._sort_report((1,1),True,reason,approach_stopped=True)
            self.assertEqual(report[0],'sort_partial')
            self.assertEqual(f.m._basket_counts(),(1,1))
