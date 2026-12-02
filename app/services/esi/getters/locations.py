"""地点：SDE 导入 + ESI /universe/names 补名（结构/建筑）。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Asset, Character, Location
from app.services import sde
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.esi.getters.common import ensure_locations


class LocationsGetter(BaseGetter):
    task = "locations"
    default_ttl = 3600
    requires_character = False

    def fetch(self, client: EsiClient, character: Character | None) -> Any:
        sde_dir = Path(settings.sde_dir) if settings.sde_dir else None
        return {"sde_dir": sde_dir}

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        count = 0
        sde_dir = Path(settings.sde_dir) if settings.sde_dir else None
        if sde_dir is not None and (sde_dir / sde.LOCATIONS_FILE).exists():
            count = sde.import_locations(db, sde_dir)

        # 资产里出现但 SDE 没有的地点（玩家建筑/新结构）→ 用 ESI 解析
        known_ids = {lid for (lid,) in db.execute(select(Location.location_id))}
        asset_ids = {lid for (lid,) in db.execute(select(Asset.location_id).distinct())}
        unknown = asset_ids - known_ids
        if unknown:
            with EsiClient(db) as public:
                ensure_locations(db, public, unknown)
            count += len(unknown)
        db.commit()
        return count