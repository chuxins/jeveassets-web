"""ID→名称：把库里还是 Unknown 的物品/地点补上真名。"""
from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Asset, Character, ItemType, Location
from app.services.esi.base_getter import BaseGetter
from app.services.esi.client import EsiClient
from app.services.esi.getters.common import ensure_item_types, ensure_locations


class NamesGetter(BaseGetter):
    task = "names"
    default_ttl = 3600
    requires_character = False

    def fetch(self, client: EsiClient, character: Character | None) -> Any:
        return {"ok": True}

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:
        return []

    def persist(self, db: Session, character: Character | None, rows: list[dict[str, Any]]) -> int:
        asset_type_ids = {tid for (tid,) in db.execute(select(Asset.type_id).distinct())}
        asset_location_ids = {lid for (lid,) in db.execute(select(Asset.location_id).distinct())}
        known_types = {tid for (tid,) in db.execute(select(ItemType.type_id))}
        known_locs = {
            loc.location_id
            for loc in db.execute(select(Location)).scalars()
            if not loc.name.startswith("Unknown")
        }
        fixed = 0
        with EsiClient(db) as public:
            fixed += len(ensure_item_types(db, public, asset_type_ids - known_types))
            fixed += len(ensure_locations(db, public, asset_location_ids - known_locs))
        db.commit()
        return fixed


def placeholder_stats(db: Session) -> tuple[int, int]:
    item_unknown = int(
        db.scalar(select(ItemType.type_id).where(ItemType.name.like("Type #%")).limit(1)) is not None
    )
    loc_unknown = int(
        db.scalar(select(Location.location_id).where(Location.name.like("Unknown #%")).limit(1)) is not None
    )
    return item_unknown, loc_unknown