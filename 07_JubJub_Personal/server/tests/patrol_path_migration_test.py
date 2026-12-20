import importlib.util
from io import StringIO
from pathlib import Path

from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

from app.core.db import Base


def migration():
    path = Path(__file__).parents[1] / "alembic/versions/20261204_0019_patrol_paths.py"
    spec = importlib.util.spec_from_file_location("patrol_path_migration", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_postgres_path_sql_enables_rls_and_cascade():
    output = StringIO()
    with Operations.context(
        MigrationContext.configure(dialect_name="postgresql", opts={"as_sql": True, "output_buffer": output})
    ):
        migration().upgrade()
        migration().downgrade()
    sql = output.getvalue()
    assert "points JSONB DEFAULT '[]' NOT NULL" in sql
    assert "REFERENCES robot_tasks (id) ON DELETE CASCADE" in sql
    assert "ALTER TABLE patrol_paths ENABLE ROW LEVEL SECURITY" in sql
    assert "DROP TABLE patrol_paths" in sql


def test_sqlite_migration_matches_model_and_defaults():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        Base.metadata.tables["patrol_paths"].drop(connection)
        with Operations.context(MigrationContext.configure(connection)):
            migration().upgrade()
            assert compare_metadata(MigrationContext.configure(connection), Base.metadata) == []
            connection.execute(
                text("INSERT INTO robot_tasks (id,park_id,robot_id,task_type) VALUES (1,1,1,'station_move')")
            )
            connection.execute(text("INSERT INTO patrol_paths (task_id) VALUES (1)"))
            row = connection.execute(text("SELECT points,point_count,distance_m FROM patrol_paths")).one()
            assert tuple(row) == ("[]", 0, 0)
            migration().downgrade()
            assert "patrol_paths" not in inspect(connection).get_table_names()
    engine.dispose()


def test_path_deleted_with_task():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.exec_driver_sql("PRAGMA foreign_keys=ON")
        connection.exec_driver_sql("CREATE TABLE robot_tasks (id INTEGER PRIMARY KEY)")
        with Operations.context(MigrationContext.configure(connection)):
            migration().upgrade()
        connection.exec_driver_sql("INSERT INTO robot_tasks VALUES (1)")
        connection.exec_driver_sql("INSERT INTO patrol_paths (task_id) VALUES (1)")
        connection.exec_driver_sql("DELETE FROM robot_tasks WHERE id=1")
        assert connection.exec_driver_sql("SELECT count(*) FROM patrol_paths").scalar_one() == 0
    engine.dispose()
