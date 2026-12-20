"""SLAM 지도·금지구역 마이그레이션(20261211_0021)이 모델과 같은지 확인해요."""

import importlib.util
from io import StringIO
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.core.db import Base


def migration():
    path = Path(__file__).parents[1] / "alembic/versions/20261211_0021_slam_maps.py"
    spec = importlib.util.spec_from_file_location("slam_maps_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_postgres_sql_uses_bytea_jsonb_and_rls():
    output = StringIO()
    with Operations.context(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    ):
        migration().upgrade()
        migration().downgrade()
    sql = output.getvalue()
    assert "image BYTEA NOT NULL" in sql
    assert "rects JSONB DEFAULT '[]' NOT NULL" in sql
    assert "REFERENCES slam_maps (id) ON DELETE CASCADE" in sql
    assert "ALTER TABLE slam_maps ENABLE ROW LEVEL SECURITY" in sql
    assert "ALTER TABLE keepout_zones ENABLE ROW LEVEL SECURITY" in sql
    assert "DROP TABLE keepout_zones" in sql and "DROP TABLE slam_maps" in sql


def test_sqlite_migration_matches_model_and_defaults():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        Base.metadata.tables["keepout_zones"].drop(connection)
        Base.metadata.tables["slam_maps"].drop(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration().upgrade()
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
            connection.execute(
                text(
                    "INSERT INTO slam_maps (robot_id,park_id,name,resolution,origin_x,origin_y,width,height,"
                    "occupied_thresh,free_thresh,image) VALUES (1,1,'room',0.05,0,0,1,1,0.65,0.25,x'00')"
                )
            )
            connection.execute(text("INSERT INTO keepout_zones (slam_map_id,robot_id,source) VALUES (1,1,'auto')"))
            row = connection.execute(text("SELECT status,rects,blocked_cells FROM keepout_zones")).one()
            assert tuple(row) == ("proposed", "[]", 0)
            migration().downgrade()
            assert not {"slam_maps", "keepout_zones"} & set(inspect(connection).get_table_names())
    engine.dispose()
