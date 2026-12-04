"""Persist job scope and execution options.

Revision ID: b92e6f21a4d0
Revises: 1ada1e5ab50a
"""
from alembic import op
import sqlalchemy as sa

revision = "b92e6f21a4d0"
down_revision = "1ada1e5ab50a"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("update_jobs") as batch:
        batch.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("device_id", sa.String(64), nullable=True))
        batch.add_column(sa.Column("character_ids_json", sa.Text(), nullable=False, server_default="[]"))
        batch.add_column(sa.Column("force", sa.Boolean(), nullable=False, server_default=sa.false()))
        batch.create_foreign_key("fk_update_jobs_user_id", "users", ["user_id"], ["id"], ondelete="CASCADE")
        batch.create_index("ix_update_jobs_user_id", ["user_id"])
    op.execute(sa.text("UPDATE update_jobs SET character_ids_json = '[' || CAST(character_id AS VARCHAR) || ']' WHERE character_id IS NOT NULL"))
    op.execute(sa.text("UPDATE update_jobs SET user_id = (SELECT user_id FROM characters WHERE characters.id = update_jobs.character_id), device_id = (SELECT device_id FROM characters WHERE characters.id = update_jobs.character_id) WHERE character_id IS NOT NULL"))

    with op.batch_alter_table("update_jobs") as batch:
        batch.alter_column("character_ids_json", server_default=None)
        batch.alter_column("force", server_default=None)


def downgrade():
    with op.batch_alter_table("update_jobs") as batch:
        batch.drop_index("ix_update_jobs_user_id")
        batch.drop_constraint("fk_update_jobs_user_id", type_="foreignkey")
        for column in ("force", "character_ids_json", "device_id", "user_id"):
            batch.drop_column(column)
