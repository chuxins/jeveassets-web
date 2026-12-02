"""SQLite/PostgreSQL 通用的批量 upsert（避免按方言分叉业务代码）。"""
from __future__ import annotations

from typing import Any, Iterable, Sequence

from sqlalchemy import delete, select
from sqlalchemy.orm import Session


def _insert_for(db: Session, model):
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    else:
        from sqlalchemy.dialects.sqlite import insert
    return insert(model)


def upsert(
    db: Session,
    model,
    rows: Sequence[dict[str, Any]],
    index_elements: Iterable[str],
    update_fields: Iterable[str] | None = None,
    batch: int = 1000,
) -> int:
    if not rows:
        return 0
    index_elements = list(index_elements)
    update_fields = list(update_fields or [k for k in rows[0] if k not in index_elements])
    written = 0
    for start in range(0, len(rows), batch):
        chunk = rows[start : start + batch]
        stmt = _insert_for(db, model).values(chunk)
        stmt = stmt.on_conflict_do_update(
            index_elements=index_elements,
            set_={field: getattr(stmt.excluded, field) for field in update_fields},
        )
        db.execute(stmt)
        written += len(chunk)
    return written


def delete_missing(
    db: Session, model, where, key_column, keep_keys: Sequence[int], chunk: int = 500
) -> int:
    """删除 where 范围内、key 不在 keep_keys 里的行（用于「ESI 已不存在的资产」清理）。

    实现要点：先把库里现有的 key 取出来，算出**差集**，再按 key 分块 `IN (...)` 删除。
    不能写成「分块 NOT IN」——那样第一块会把后面几块的行误删，块之间互相抵消，
    最终把整批数据删光（keep_keys 超过一块时必现）。
    """
    existing = {key for (key,) in db.execute(select(key_column).where(where))}
    if not existing:
        return 0
    if not keep_keys:
        # 空结果 = 这个角色/范围里确实什么都没了，整段清掉
        return db.execute(delete(model).where(where)).rowcount or 0

    doomed = existing - set(int(k) for k in keep_keys)
    if not doomed:
        return 0
    deleted = 0
    targets = sorted(doomed)
    for start in range(0, len(targets), chunk):
        part = targets[start : start + chunk]
        deleted += db.execute(delete(model).where(where, key_column.in_(part))).rowcount or 0
    return deleted