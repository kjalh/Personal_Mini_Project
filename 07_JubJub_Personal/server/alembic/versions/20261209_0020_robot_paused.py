"""순찰 중지 후 그 자리에 멈춘 로봇 상태(paused)를 추가해요."""

from alembic import op
import sqlalchemy as sa

revision = "20261209_0020"
down_revision = "20261204_0019"
branch_labels = None
depends_on = None

OLD = "status IN ('idle','working','returning','emptying','offline','error')"
NEW = "status IN ('idle','working','returning','paused','emptying','offline','error')"


def upgrade():
    op.drop_constraint(op.f("ck_robot_states_robot_state_status"), "robot_states", type_="check")
    op.create_check_constraint(op.f("ck_robot_states_robot_state_status"), "robot_states", NEW)


def downgrade():
    # 멈춘 로봇을 임의의 상태로 바꾸지 않고 정리한 뒤 되돌리도록 해요.
    op.execute(
        sa.text("""
DO $$ BEGIN
    IF EXISTS (SELECT 1 FROM robot_states WHERE status = 'paused') THEN
        RAISE EXCEPTION 'Cannot downgrade while a robot is paused';
    END IF;
END $$;
""")
    )
    op.drop_constraint(op.f("ck_robot_states_robot_state_status"), "robot_states", type_="check")
    op.create_check_constraint(op.f("ck_robot_states_robot_state_status"), "robot_states", OLD)
