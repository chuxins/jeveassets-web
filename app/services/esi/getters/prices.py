"""价格任务：把 `services/price/refresh` 接进作业体系。

不需要角色、不需要 ESI token——所以 `requires_character=False`、
`uses_esi=False`，状态存 `global_task_state`，TTL 用 Fuzzwork 的 1 小时。
"""
from __future__ import annotations

from datetime import timedelta

from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.price.base import FUZZWORK
from app.services.price.refresh import refresh


class PricesGetter(BaseGetter):
    task = "prices"
    default_ttl = FUZZWORK.default_ttl
    requires_character = False
    uses_esi = False

    def _execute(  # type: ignore[override]
        self,
        db: Session,
        client: EsiClient | None,
        character: Character | None,
        progress,
    ) -> tuple[int, None, str]:
        report = refresh(db, progress=progress)
        if report.requested == 0:
            return 0, None, "没有需要定价的物品（先抓资产）"
        return report.written, None, report.as_text()

    def run(self, db: Session, character: Character | None = None, force: bool = False, progress=None):
        result = super().run(db, character=None, force=force, progress=progress)
        if result.status == "ok":
            # 价格 TTL 由 Fuzzwork 刷新节奏决定，不用 ESI 的 expires
            result.next_update = utcnow() + timedelta(seconds=self.default_ttl)
        return result