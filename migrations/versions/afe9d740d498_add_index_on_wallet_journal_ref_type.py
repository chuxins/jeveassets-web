"""add index on assets.root_location_id and wallet_journal.ref_type

Revision ID: afe9d740d498
Revises: 126bb2429ef1
Create Date: 2026-12-02 12:19:00.498435

**为什么这个迁移改过一版，而且不再用 autogenerate 的草稿**

autogenerate 除了两个索引，还顺手想「对齐」`prices.*` 和 `update_jobs.origin`
的 `nullable` / `server_default`——那是 `_migrate()` 手写 ALTER 留下的漂移。
但这些列都带 DEFAULT 或被代码显式赋值，差异不影响运行；而 SQLite 上
`alter_column` 靠 batch 模式「建新表 → 拷数据 → 换名」，**DDL 不参与事务**
（alembic 自己也打了 "Will assume non-transactional DDL"），中途失败会留下
「索引已建、版本未记」的半应用状态，之后每次重试都撞
`index ix_assets_root_loc already exists`。

线上部署时就是这么炸的。现在改成只做幂等的索引创建——
`CREATE INDEX IF NOT EXISTS` 是 SQLite 支持的，重跑多少次都安全。

真要收紧约束，应该单独写一个能容忍半应用状态的手工迁移，
而不是混在加索引里。
"""
from typing import Sequence, Union

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "afe9d740d498"
down_revision: Union[str, Sequence[str], None] = "126bb2429ef1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.execute("CREATE INDEX IF NOT EXISTS ix_assets_root_loc ON assets (root_location_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_journal_ref_type ON wallet_journal (ref_type)")


def downgrade() -> None:
    """Downgrade schema."""
    op.execute("DROP INDEX IF EXISTS ix_journal_ref_type")
    op.execute("DROP INDEX IF EXISTS ix_assets_root_loc")
