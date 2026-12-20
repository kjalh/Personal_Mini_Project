"""Preflight a loaded basket exit using archived arm FK and a stated load envelope.

Lengths reproduce archived manufacturer FK. Runtime FK must agree at every
planned endpoint before using this approximation between endpoints.
"""
from dataclasses import dataclass
import math


@dataclass(frozen=True)
class Clearance:
    lift_z: float = .306
    rim_z: float = .200
    load_hang: float = .070
    margin: float = .020
    outside_x: float = .180
    exit_x: float = .190
    max_lift_drift: float = .020
    fk_error: float = .008
    max_pulse_rate: float = 150.


def tip(pulses, offset=(0., 0., 0.)):
    if (len(pulses) != 5 or len(offset) != 3
            or not all(math.isfinite(v) for v in (*pulses, *offset))
            or not all(2 <= p <= 998 for p in pulses)):
        raise ValueError('clearance_joint_range')
    scale=math.pi/180*.24
    yaw=(pulses[0]-500)*scale
    a=0.;r=0.;z=.22736
    for pulse,length in zip(pulses[1:4],(.130,.130,.172)):
        a-=(pulse-500)*scale
        r+=length*math.sin(a);z+=length*math.cos(a)
    return r*math.cos(yaw)+offset[0],r*math.sin(yaw)+offset[1],z+offset[2]


def segment(start, goal, kind, offset, cfg=Clearance()):
    """Check the same joint interpolation the servo command requests, not a Cartesian line."""
    n=max(2,math.ceil(max(abs(a-b) for a,b in zip(start,goal))/4))
    origin=tip(start,offset)
    prior=origin
    lowest=math.inf
    for i in range(n+1):
        t=i/n
        xyz=tip(tuple(a+t*(b-a) for a,b in zip(start,goal)),offset)
        if not -.02 <= xyz[2] <= .45 or math.hypot(*xyz[:2])>.30:
            raise ValueError('clearance_workspace')
        if kind=='lift':
            if math.dist(xyz[:2],origin[:2])>cfg.max_lift_drift or xyz[2]<prior[2]-.003:
                raise ValueError('clearance_lift_drift')
        elif kind=='exit':
            if xyz[2] < cfg.rim_z+cfg.load_hang+cfg.margin:
                raise ValueError('clearance_load_below_rim')
        elif kind=='lower':
            if xyz[0]<cfg.outside_x:
                raise ValueError('clearance_lower_inside_basket')
        else:
            raise ValueError('clearance_phase')
        prior=xyz;lowest=min(lowest,xyz[2])
    return dict(samples=n+1,min_z=lowest)


def validate(hover, stages, offset, cfg=Clearance()):
    if len(stages)!=3:
        raise ValueError('clearance_stage_count')
    lift,exterior,drop=stages
    lifted=tip(lift,offset);outside=tip(exterior,offset)
    start=tip(hover,offset)
    if lifted[2]<cfg.lift_z-.008 or outside[0]<cfg.outside_x:
        raise ValueError('clearance_endpoint')
    if math.dist(start[:2],lifted[:2])>.012:
        raise ValueError('clearance_lift_not_vertical')
    checks=[]
    for a,b,kind in zip((hover,lift,exterior),stages,('lift','exit','lower')):
        checks.append(segment(a,b,kind,offset,cfg))
    # Retraction follows the exact reverse joint paths with an empty gripper.
    # Its envelope is bounded by the loaded route already checked above.
    return checks
