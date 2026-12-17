"""Add item_types.published（区分已发布 / 占位技能）。

Revision ID: d4b8c1a60f27
Revises: c1e7a3f4d209

SDE 的 items.xml 不带 published 标记，ESI /universe/types/{id} 才有。
技能目录按 SDE 全量列时会多出十几个客户端根本不显示的条目
（飞船操控学 SDE 104 个、游戏内 91 个），要靠这一列过滤。
"""
from alembic import op
import sqlalchemy as sa


revision = "d4b8c1a60f27"
down_revision = "c1e7a3f4d209"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("item_types") as batch:
        batch.add_column(sa.Column("published", sa.Boolean(), nullable=True))


def downgrade():
    with op.batch_alter_table("item_types") as batch:
        batch.drop_column("published")
