"""Add killmail loss cache.

Revision ID: d7a4c19e5b62
Revises: c4d18b7f0a35
"""
from alembic import op
import sqlalchemy as sa

revision = "d7a4c19e5b62"
down_revision = "c4d18b7f0a35"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "killmail_losses",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("character_id", sa.Integer(), nullable=False),
        sa.Column("esi_character_id", sa.BigInteger(), nullable=False),
        sa.Column("killmail_id", sa.BigInteger(), nullable=False),
        sa.Column("killmail_hash", sa.String(length=64), nullable=False),
        sa.Column("ship_type_id", sa.BigInteger(), nullable=False),
        sa.Column("killed_at", sa.DateTime(), nullable=False),
        sa.Column("solar_system_id", sa.BigInteger(), nullable=True),
        sa.Column("total_value", sa.Double(), nullable=False),
        sa.Column("fitted_json", sa.Text(), nullable=False),
        sa.Column("url", sa.String(length=255), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["character_id"], ["characters.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("killmail_id", name="uq_killmail_id"),
    )
    with op.batch_alter_table("killmail_losses") as batch:
        batch.create_index(batch.f("ix_killmail_losses_character_id"), ["character_id"])
        batch.create_index(batch.f("ix_killmail_losses_ship_type_id"), ["ship_type_id"])
        batch.create_index("ix_killmail_char_time", ["character_id", "killed_at"])


def downgrade():
    with op.batch_alter_table("killmail_losses") as batch:
        batch.drop_index("ix_killmail_char_time")
        batch.drop_index(batch.f("ix_killmail_losses_ship_type_id"))
        batch.drop_index(batch.f("ix_killmail_losses_character_id"))
    op.drop_table("killmail_losses")
