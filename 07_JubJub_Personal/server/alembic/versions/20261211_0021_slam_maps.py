"""로봇이 올린 SLAM 지도와 금지구역(keepout)을 저장하고, 금지구역 검토 에이전트 실행(kind keepout)을 허용해요."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261211_0021"
down_revision = "20261209_0020"
branch_labels = None
depends_on = None

ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")
DOCUMENT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

RUN_KIND = "kind IN ('daily_report','reorder','advisor'{})"
RUN_TRIGGER = "trigger IN ('schedule','patrol_start','manual'{})"


def upgrade():
    op.create_table(
        "slam_maps",
        sa.Column("id", ID, sa.Identity(always=True), nullable=False),
        sa.Column("robot_id", ID, nullable=False),
        sa.Column("park_id", ID, nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("resolution", sa.Double(), nullable=False),
        sa.Column("origin_x", sa.Double(), nullable=False),
        sa.Column("origin_y", sa.Double(), nullable=False),
        sa.Column("origin_yaw", sa.Double(), nullable=False, server_default="0"),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("negate", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("occupied_thresh", sa.Double(), nullable=False),
        sa.Column("free_thresh", sa.Double(), nullable=False),
        sa.Column("image", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["robot_id"], ["robots.id"]),
        sa.ForeignKeyConstraint(["park_id"], ["parks.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("resolution > 0", name=op.f("ck_slam_maps_slam_map_resolution")),
        sa.CheckConstraint("width > 0 AND height > 0", name=op.f("ck_slam_maps_slam_map_size")),
    )
    op.create_index("ix_slam_maps_robot_created", "slam_maps", ["robot_id", "created_at"])
    op.create_table(
        "keepout_zones",
        sa.Column("id", ID, sa.Identity(always=True), nullable=False),
        sa.Column("slam_map_id", ID, nullable=False),
        sa.Column("robot_id", ID, nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False, server_default="proposed"),
        sa.Column("rects", DOCUMENT, nullable=False, server_default=sa.text("'[]'")),
        sa.Column("blocked_cells", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("agent_run_id", ID, nullable=True),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("decided_by", ID, nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["slam_map_id"], ["slam_maps.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["robot_id"], ["robots.id"]),
        sa.ForeignKeyConstraint(["agent_run_id"], ["agent_runs.id"]),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"]),
        sa.PrimaryKeyConstraint("id"),
        sa.CheckConstraint("source IN ('auto', 'agent', 'manual')", name=op.f("ck_keepout_zones_keepout_zone_source")),
        sa.CheckConstraint(
            "status IN ('proposed', 'applied', 'dismissed', 'replaced')",
            name=op.f("ck_keepout_zones_keepout_zone_status"),
        ),
    )
    op.create_index("ix_keepout_zones_robot_status", "keepout_zones", ["robot_id", "status"])
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE slam_maps ENABLE ROW LEVEL SECURITY")
        op.execute("ALTER TABLE keepout_zones ENABLE ROW LEVEL SECURITY")
        _run_checks(", 'keepout'", ", 'map_upload'")


def _run_checks(kind: str, trigger: str) -> None:
    """agent_runs의 kind·trigger 허용값을 바꿔요 (SQLite 테스트 DB는 모델로 만들어서 건너뛰어요)."""
    op.drop_constraint(op.f("ck_agent_runs_agent_run_kind"), "agent_runs", type_="check")
    op.create_check_constraint(op.f("ck_agent_runs_agent_run_kind"), "agent_runs", RUN_KIND.format(kind))
    op.drop_constraint(op.f("ck_agent_runs_agent_run_trigger"), "agent_runs", type_="check")
    op.create_check_constraint(op.f("ck_agent_runs_agent_run_trigger"), "agent_runs", RUN_TRIGGER.format(trigger))


def downgrade():
    if op.get_context().dialect.name == "postgresql":
        # 금지구역 검토 실행 기록은 되돌리기 전에 지워요 (keepout_zones가 가리키니 먼저 지워요)
        op.execute("DELETE FROM agent_steps WHERE run_id IN (SELECT id FROM agent_runs WHERE kind = 'keepout')")
    op.drop_index("ix_keepout_zones_robot_status", table_name="keepout_zones")
    op.drop_table("keepout_zones")
    op.drop_index("ix_slam_maps_robot_created", table_name="slam_maps")
    op.drop_table("slam_maps")
    if op.get_context().dialect.name == "postgresql":
        op.execute("DELETE FROM agent_runs WHERE kind = 'keepout'")
        _run_checks("", "")
