"""每日资产快照任务：把当前估值存一份到 asset_snapshots。

它不做网络请求，只读库算汇总，所以 `uses_esi = False`、`requires_character = False`。
调度器每天跑一次（TTL 24 小时）；用户点「更新数据」时也会顺带跑一次，
这样点完刷新就能立刻在曲线上看到今天这个点。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character
from app.services import snapshot as snapshot_service
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient

log = logging.getLogger(__name__)


class SnapshotGetter(BaseGetter):
    task = "snapshot"
    default_ttl = 86400
    requires_character = False
    uses_esi = False

    def fetch(self, client: EsiClient, character: Character | None) -> Any:  # pragma: no cover
        return None

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:  # pragma: no cover
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        return 0  # 写库在 _execute 里做

    def _execute(
        self,
        db: Session,
        client: EsiClient | None,
        character: Character | None,
        progress: Callable[[str, str], None] | None,
    ) -> tuple[int, Any, str]:
        results = snapshot_service.take(db)
        if not results:
            return 0, None, "没有可记账的资产（先抓一次资产）"
        if progress:
            for r in results:
                progress("info", f"快照 {r.day:%Y-%m-%d}：{r.as_text()}")
        # 下次不必等到明天：明天 00:00 之后再跑，别一天记好几个点
        tomorrow = snapshot_service.day_key() + timedelta(days=1)
        total = sum(r.total_items for r in results)
        return total, tomorrow, f"记账 {len(results)} 个角色"


__all__ = ["SnapshotGetter", "utcnow"]