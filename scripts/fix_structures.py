"""一次性把「被 ESI 标成 item 其实是建筑」的地点解析出来。

背景：ESI 对「建筑个人机库里的物品」有时返回 `location_type: "item"` +
`location_id: <建筑id>`。之前我们按 location_type 过滤，把整栋建筑当成看不见的
容器，界面上显示成「外部容器 #1055164044511」。
"""
from __future__ import annotations

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.db import SessionLocal, init_db, utcnow
from app.models import Asset, Character, Location
from app.security import decrypt_str
from app.services.esi import oauth

STRUCTURE_MIN = 1_000_000_000_000


def main() -> int:
    init_db()
    db = SessionLocal()
    try:
        char = db.scalar(
            select(Character)
            .where(Character.invalid.is_(False), Character.access_token.is_not(None))
            .order_by(Character.id)
            .limit(1)
        )
        if char is None:
            print("没有可用角色（需要 token 才能查建筑）")
            return 1
        token = decrypt_str(char.access_token)
        if char.token_expires and char.token_expires <= utcnow():
            token = oauth.refresh_character_token(char)
            db.commit()
            print("access_token 已刷新")

        used = {
            int(v)
            for (v,) in db.execute(select(Asset.location_id).distinct())
            if v is not None and int(v) >= STRUCTURE_MIN
        }
        known = {
            int(v)
            for (v,) in db.execute(
                select(Location.location_id).where(Location.location_id >= STRUCTURE_MIN)
            )
        }
        todo = sorted(used - known)
        print(f"资产用到的建筑 id: {len(used)} 个，库里已有 {len(known)} 个，待解析 {len(todo)} 个")

        ok = 0
        with httpx.Client(
            timeout=20,
            headers={"Authorization": f"Bearer {token}", "User-Agent": settings.esi_user_agent},
        ) as client:
            for sid in todo:
                try:
                    resp = client.get(
                        f"{settings.esi_base_url}/universe/structures/{sid}/",
                        params={"language": "zh", "datasource": "tranquility"},
                    )
                    if resp.status_code != 200:
                        print(f"  {sid}: HTTP {resp.status_code}")
                        continue
                    payload = resp.json()
                except (httpx.HTTPError, ValueError) as exc:
                    print(f"  {sid}: {exc}")
                    continue
                name = str(payload.get("name") or "").strip()
                if not name:
                    continue
                system_id = payload.get("solar_system_id")
                row = db.get(Location, sid)
                if row is None:
                    db.add(
                        Location(
                            location_id=sid,
                            name=name,
                            kind="structure",
                            system_id=int(system_id) if system_id else None,
                        )
                    )
                else:
                    row.name = name
                    row.kind = "structure"
                    if system_id:
                        row.system_id = int(system_id)
                ok += 1
                print(f"  {sid} → {name}  (星系 {system_id})")
        db.commit()
        print(f"\n解析成功 {ok} 个建筑")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())