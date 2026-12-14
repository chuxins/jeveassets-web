"""Add email accounts: users.email / password_hash / last_login_at.

Revision ID: f3a91c2d7b44
Revises: d7a4c19e5b62

邮箱账号体系：一个邮箱 = 一套角色视图（见 app/services/accounts.py）。
老账号的 email 保持 NULL，可见性继续按 device_id 过滤，升级不丢数据。
"""
from alembic import op
import sqlalchemy as sa


revision = "f3a91c2d7b44"
down_revision = "d7a4c19e5b62"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("users") as batch:
        batch.add_column(sa.Column("email", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("password_hash", sa.String(length=255), nullable=True))
        batch.add_column(sa.Column("last_login_at", sa.DateTime(), nullable=True))
        # 唯一约束：一个邮箱只能对应一个账号（SQLite/PG 都允许多个 NULL）
        batch.create_index("ix_users_email", ["email"], unique=True)


def downgrade():
    with op.batch_alter_table("users") as batch:
        batch.drop_index("ix_users_email")
        batch.drop_column("last_login_at")
        batch.drop_column("password_hash")
        batch.drop_column("email")
