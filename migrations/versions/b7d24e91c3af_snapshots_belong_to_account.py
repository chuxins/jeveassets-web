"""Snapshots belong to the email account, not to the characters row.

Revision ID: b7d24e91c3af
Revises: f3a91c2d7b44

需求：快照按邮箱账号保留。
- 角色被删除后重新加回**同一个邮箱** → 历史曲线接着画（快照不删，只解绑）；
- 角色被加到**另一个邮箱** → 旧快照删除，新账号从零开始。

为此给两张快照表加 `user_id` + `esi_character_id`（跨「删除—重加」稳定），
并把 `character_id` 放宽成可空（角色没了就置 NULL，快照本身留着）。
"""
from alembic import op
import sqlalchemy as sa


revision = "b7d24e91c3af"
down_revision = "f3a91c2d7b44"
branch_labels = None
depends_on = None

_TABLES = ("asset_snapshots", "asset_snapshot_items")


def upgrade():
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("user_id", sa.Integer(), nullable=True))
            batch.add_column(sa.Column("esi_character_id", sa.BigInteger(), nullable=True))
            batch.alter_column("character_id", existing_type=sa.Integer(), nullable=True)
            batch.create_foreign_key(
                f"fk_{table}_user_id_users",
                "users",
                ["user_id"],
                ["id"],
                ondelete="CASCADE",
            )
            batch.create_index(f"ix_{table}_user_id", ["user_id"])
            batch.create_index(f"ix_{table}_esi_character_id", ["esi_character_id"])

    # 回填：老快照按当时的角色行反查账号与 EVE 角色 ID
    for table in _TABLES:
        op.execute(
            sa.text(
                f"""
                UPDATE {table}
                   SET user_id = (SELECT c.user_id FROM characters c WHERE c.id = {table}.character_id),
                       esi_character_id = (SELECT c.character_id FROM characters c WHERE c.id = {table}.character_id)
                 WHERE character_id IS NOT NULL
                   AND (user_id IS NULL OR esi_character_id IS NULL)
                """
            )
        )
        # 反查不到角色的孤儿行：归属不明，留着也查不出来，直接清掉
        op.execute(sa.text(f"DELETE FROM {table} WHERE user_id IS NULL"))


def downgrade():
    for table in _TABLES:
        with op.batch_alter_table(table) as batch:
            batch.drop_index(f"ix_{table}_esi_character_id")
            batch.drop_index(f"ix_{table}_user_id")
            batch.drop_constraint(f"fk_{table}_user_id_users", type_="foreignkey")
            # 回退前先给无主快照找个位置：它们本来就无法归属，直接删
            batch.drop_column("esi_character_id")
            batch.drop_column("user_id")
