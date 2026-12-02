"""逐字段对比 ESI 与库里的资产数据，确认抓取/转换有没有失真。"""
from __future__ import annotations

import sys

import httpx
from sqlalchemy import func, select

from app.core.config import settings
from app.db import SessionLocal, utcnow
from app.models import Asset, Character
from app.security import decrypt_str
from app.services.esi import oauth


def main() -> int:
    pk = int(sys.argv[1]) if len(sys.argv) > 1 else 3
    db = SessionLocal()
    try:
        c = db.get(Character, pk)
        token = decrypt_str(c.access_token)
        if c.token_expires and c.token_expires <= utcnow():
            token = oauth.refresh_character_token(c)
            db.commit()

        headers = {"Authorization": f"Bearer {token}", "User-Agent": settings.esi_user_agent}
        rows: list[dict] = []
        with httpx.Client(timeout=30, headers=headers) as cli:
            page = 1
            while page <= 30:
                resp = cli.get(
                    f"{settings.esi_base_url}/characters/{c.character_id}/assets/",
                    params={"page": page},
                )
                if resp.status_code != 200:
                    break
                chunk = resp.json()
                rows.extend(chunk)
                pages = int(resp.headers.get("x-pages", "1") or 1)
                if page >= pages:
                    break
                page += 1

        esi_qty = sum(int(x.get("quantity") or 1) for x in rows)
        esi_single = sum(1 for x in rows if x.get("is_singleton"))
        esi_types = len({x["type_id"] for x in rows})
        esi_flags = len({x.get("location_flag") for x in rows})

        db_rows = db.scalar(
            select(func.count()).select_from(Asset).where(Asset.character_id == c.id)
        )
        db_qty = db.scalar(
            select(func.coalesce(func.sum(Asset.quantity), 0)).where(
                Asset.character_id == c.id
            )
        )
        db_single = db.scalar(
            select(func.count())
            .select_from(Asset)
            .where(Asset.character_id == c.id, Asset.is_singleton.is_(True))
        )
        db_types = db.scalar(
            select(func.count(func.distinct(Asset.type_id))).where(
                Asset.character_id == c.id
            )
        )
        db_flags = db.scalar(
            select(func.count(func.distinct(Asset.location_flag))).where(
                Asset.character_id == c.id
            )
        )

        def line(label: str, esi: int, local: int) -> str:
            ok = "OK " if esi == local else "XX "
            return f"  {ok}{label:12} ESI {esi:>8} | 库里 {local:>8}"

        print(f"角色 {c.name} (esi={c.character_id})")
        print(line("条目数", len(rows), int(db_rows)))
        print(line("数量合计", esi_qty, int(db_qty)))
        print(line("单一件", esi_single, int(db_single)))
        print(line("不同 type", esi_types, int(db_types)))
        print(line("位置种类", esi_flags, int(db_flags)))
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
