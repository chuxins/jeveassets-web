"""Add characters.unallocated_sp.

Revision ID: c1e7a3f4d209
Revises: b7d24e91c3af

游戏内「总技能点」包含未分配技能点（技能提取器提取后还没分配的那部分）：
实测 chuxins1 = 30,205,256（技能之和）+ 3,311,373（未分配）= 33,523,887。
只累加 skills 数组会永远比游戏内少一截，所以把 ESI 的 unallocated_sp 单独存下来。
"""
from alembic import op
import sqlalchemy as sa


revision = "c1e7a3f4d209"
down_revision = "b7d24e91c3af"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("characters") as batch:
        batch.add_column(
            sa.Column("unallocated_sp", sa.Integer(), nullable=False, server_default="0")
        )


def downgrade():
    with op.batch_alter_table("characters") as batch:
        batch.drop_column("unallocated_sp")
