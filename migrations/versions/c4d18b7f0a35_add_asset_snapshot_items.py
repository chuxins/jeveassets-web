"""Add asset snapshot item detail.

Revision ID: c4d18b7f0a35
Revises: b92e6f21a4d0
"""
from alembic import op
import sqlalchemy as sa

revision = "c4d18b7f0a35"
down_revision = "b92e6f21a4d0"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "asset_snapshot_items",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("character_id", sa.Integer(), nullable=False),
        sa.Column("day", sa.DateTime(), nullable=False),
        sa.Column("mode", sa.String(length=24), nullable=False),
        sa.Column("type_id", sa.BigInteger(), nullable=False),
        sa.Column("root_location_id", sa.BigInteger(), nullable=False),
        sa.Column("quantity", sa.BigInteger(), nullable=False),
        sa.Column("value", sa.Double(), nullable=False),
        sa.ForeignKeyConstraint(["character_id"], ["characters.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "character_id", "day", "mode", "type_id", "root_location_id",
            name="uq_snapshot_item",
        ),
    )
    with op.batch_alter_table("asset_snapshot_items") as batch:
        batch.create_index(batch.f("ix_asset_snapshot_items_character_id"), ["character_id"])
        batch.create_index(batch.f("ix_asset_snapshot_items_type_id"), ["type_id"])
        batch.create_index("ix_snapshot_item_day", ["day"])


def downgrade():
    with op.batch_alter_table("asset_snapshot_items") as batch:
        batch.drop_index("ix_snapshot_item_day")
        batch.drop_index(batch.f("ix_asset_snapshot_items_type_id"))
        batch.drop_index(batch.f("ix_asset_snapshot_items_character_id"))
    op.drop_table("asset_snapshot_items")
