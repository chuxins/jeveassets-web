"""物品类型：P0 走本地 SDE（data/items.xml），与上游 io/local/ItemsReader 等价。

上游把 items.xml 随程序发布并在启动时读；Web 版一次性入库，之后只用 SQL 查。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Character
from app.services import sde
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient


class ItemTypesGetter(BaseGetter):
    task = "item_types"
    default_ttl = 86400
    requires_character = False

    def fetch(self, client: EsiClient, character: Character | None) -> Any:
        sde_dir = Path(settings.sde_dir) if settings.sde_dir else None
        if sde_dir is None or not (sde_dir / sde.ITEMS_FILE).exists():
            return {"skipped": True, "reason": f"SDE 目录不可用: {settings.sde_dir}"}
        return {"sde_dir": sde_dir}

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        sde_dir = Path(settings.sde_dir) if settings.sde_dir else None
        if sde_dir is None or not (sde_dir / sde.ITEMS_FILE).exists():
            return 0
        count = sde.import_items(db, sde_dir)
        sde.import_locations(db, sde_dir)
        sde.sync_prices_from_sde(db)
        return count