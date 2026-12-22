"""Apply the approved room_04 data frame without changing server code/schema.
Run with --apply; otherwise only checks readiness. Writes a local JSON backup first.
"""
import argparse
import json
import math
import sys
from datetime import UTC, datetime
from pathlib import Path
from sqlalchemy import select
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / 'server'))
from app.core.db import SessionLocal
from app.models import Park, PatrolPoint, Route, RoutePoint, RecyclingStation, RobotTask, Robot, RobotState, Detection, RobotError
from app.services.robot_coordinates import to_geo, to_slam

R = 6371000
parser = argparse.ArgumentParser()
parser.add_argument('--catalog-id', type=int, default=1353)
parser.add_argument('--apply', action='store_true')
args = parser.parse_args()
with SessionLocal() as db:
    park = db.scalar(select(Park).where(Park.catalog_id == args.catalog_id, Park.status == 'approved').with_for_update(of=Park))
    if park is None: raise RuntimeError('Approved classroom park not found')
    if db.scalar(select(RobotTask.id).where(RobotTask.park_id == park.id, RobotTask.ended_at.is_(None))):
        raise RuntimeError('Stop: an active robot task exists')
    old = park.anchor_points
    if park.catalog.source_key == 'indoor:room_04' and not old:
        # The personal catalog uses a virtual origin, not the academy's GPS location.
        if any(db.scalar(select(model.id).where(model.park_id == park.id).limit(1))
               for model in (PatrolPoint, RecyclingStation, Robot)):
            raise RuntimeError('Initialize classroom anchors before adding points, stations or robots')
        lat0, lng0 = 37.5, 127.0
    else:
        if len(old) < 2: raise RuntimeError('Existing anchors required to preserve saved SLAM positions')
        lat0, lng0 = to_geo(old, 0, 0)
    anchors = [
      dict(name='room_04 origin',lat=lat0,lng=lng0,slam_x=0,slam_y=0),
      dict(name='room_04 east 10m',lat=lat0,lng=lng0+math.degrees(10/(R*math.cos(math.radians(lat0)))),slam_x=10,slam_y=0),
    ]
    def geo(x,y):
        lat,lng=to_geo(anchors,x,y)
        return dict(latitude=lat,longitude=lng)
    bounds=dict(southWest=geo(-1.19,-1.89),northEast=geo(8.56,9.06))
    area=dict(outer=[geo(-.63,-.71),geo(7.46,-.71),geo(7.46,7.95),geo(-.63,7.95),geo(-.63,-.71)],holes=[])
    points=list(db.scalars(select(PatrolPoint).where(PatrolPoint.park_id==park.id)))
    stations=list(db.scalars(select(RecyclingStation).where(RecyclingStation.park_id==park.id)))
    positions=[(row,to_slam(old,row.lat,row.lng)) for row in points+stations]
    active_point_ids=set(db.scalars(select(RoutePoint.point_id).join(Route,Route.id==RoutePoint.route_id).where(Route.park_id==park.id,Route.is_active.is_(True))))
    active_station_ids=set(db.scalars(select(Route.default_station_id).where(Route.park_id==park.id,Route.is_active.is_(True))))
    for row,p in positions:
        active=(isinstance(row,PatrolPoint) and row.id in active_point_ids) or (isinstance(row,RecyclingStation) and row.id in active_station_ids)
        if active and not (-.63<=p['x']<=7.46 and -.71<=p['y']<=7.95):
            raise RuntimeError(f'Active {row.__tablename__} {row.id} is outside the measured room; resolve before applying')
    def snapshot(row): return {col.name:getattr(row,col.name) for col in row.__table__.columns}
    states=list(db.scalars(select(RobotState).join(Robot,Robot.id==RobotState.robot_id).where(Robot.park_id==park.id)))
    detections=list(db.scalars(select(Detection).where(Detection.park_id==park.id)))
    errors=list(db.scalars(select(RobotError).where(RobotError.park_id==park.id)))
    if args.apply:
        backup=REPO/'data/db-backups'/('classroom-'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')+'.json')
        backup.parent.mkdir(parents=True,exist_ok=True)
        backup.write_text(json.dumps({'catalog':snapshot(park.catalog),'park':snapshot(park),'points':[snapshot(p) for p in points],'stations':[snapshot(s) for s in stations],'states':[snapshot(s) for s in states],'detections':[snapshot(s) for s in detections],'errors':[snapshot(s) for s in errors]},ensure_ascii=False,default=str,indent=2),encoding='utf-8')
        park.catalog.bounds=bounds
        park.catalog.area=area
        middle=geo(3.685,3.585)
        park.catalog.center_lat=middle['latitude']
        park.catalog.center_lng=middle['longitude']
        park.anchor_points=anchors
        for row,p in positions:
            row.lat,row.lng=to_geo(anchors,p['x'],p['y'])
        for row in states+detections+errors:
            if row.slam_x is not None and row.slam_y is not None:
                row.lat,row.lng=to_geo(anchors,row.slam_x,row.slam_y)
        db.flush()
        for row,p in positions:
            actual=to_slam(anchors,row.lat,row.lng)
            assert math.hypot(actual['x']-p['x'],actual['y']-p['y']) < 1e-6
        db.commit()
        print('APPLIED', 'park',park.id,'backup',str(backup))
    for x,y in [(3.685,3.585),(0,0),(-1.19,9.06),(8.56,-1.89)]:
        p=geo(x,y)
        actual=to_slam(anchors,p['latitude'],p['longitude'])
        assert math.hypot(actual['x']-x,actual['y']-y) < 1e-6
    print('VERIFIED: full extent 9.75x10.95m; room 8.09x8.66m; center (3.685,3.585); origin (0,0); saved SLAM positions preserved')
