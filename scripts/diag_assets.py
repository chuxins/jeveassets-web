"""诊断：手工跑一次真实 assets 抓取，逐段看是哪一步丢了数据。"""
from __future__ import annotations

import time

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character
from app.services.esi.client import EsiClient
from app.services.esi.getters.assets import AssetsGetter


def main() -> None:
    db = SessionLocal()
    try:
        char = db.scalar(select(Character).where(Character.id == 2))
        if char is None:
            print("找不到 char id=2")
            return
        print(f"角色 {char.name} ({char.character_id}) 是公司={char.is_corp}")

        getter = AssetsGetter()
        t0 = time.time()
        client = EsiClient(db, char)
        try:
            payload = getter.fetch(client, char)
            print(f"fetch:  {len(payload)} 条  ({time.time()-t0:.1f}s)  "
                  f"类型={type(payload[0]).__name__ if payload else '-'}")
            if payload:
                print("        第一条:", str(payload[0])[:160])

            rows = getter.convert(payload, char)
            print(f"convert: {len(rows)} 行")
            if rows:
                print("        第一行:", rows[0])
                print("        depth 分布:", {d: sum(1 for r in rows if r['depth'] == d) for d in range(4)})

            written = getter.persist(db, char, rows)
            print(f"persist: 写入 {written} 行  ({time.time()-t0:.1f}s)")
        finally:
            client.close()

        print("库里该角色行数:", db.scalar(select(Asset_count())) if False else
              db.execute(select(__import__("sqlalchemy").func.count()).select_from(
                  __import__("app.models", fromlist=["Asset"]).Asset).where(
                  __import__("app.models", fromlist=["Asset"]).Asset.character_id == char.id)).scalar())
    finally:
        db.close()


class Asset_count:
    pass


if __name__ == "__main__":
    main()