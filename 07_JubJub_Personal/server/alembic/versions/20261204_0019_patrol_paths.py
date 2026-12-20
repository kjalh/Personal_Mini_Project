"""종료된 순찰 경로를 별도로 저장해요."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "20261204_0019"
down_revision = "20261203_0018"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "patrol_paths",
        sa.Column("task_id", sa.BigInteger().with_variant(sa.Integer(), "sqlite"), nullable=False),
        sa.Column("points", sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
                  nullable=False, server_default=sa.text("'[]'")),
        sa.Column("point_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("distance_m", sa.Double(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["task_id"], ["robot_tasks.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("task_id"),
        sa.CheckConstraint("point_count >= 0", name="patrol_path_point_count"),
        sa.CheckConstraint("distance_m >= 0", name="patrol_path_distance"),
    )
    if op.get_context().dialect.name == "postgresql":
        op.execute("ALTER TABLE patrol_paths ENABLE ROW LEVEL SECURITY")


def downgrade():
    op.drop_table("patrol_paths")
