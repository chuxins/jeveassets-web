"""补齐物品中文名：并发打 ESI `/universe/types/{id}/?language=zh`。

ESI 的公共 universe 端点是只读、版本化的，不需要走 ESI 错误配额的串行闸门；
8 个并发对官方服务也是完全正常的用量。647 个物品约 15 秒。
"""
from __future__ import annotations

import argparse
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.db import SessionLocal, init_db
from app.models import ItemType
from app.services.esi.getters.type_names import missing_zh_types

WORKERS = 8
TIMEOUT = 20.0


def fetch_name(client: httpx.Client, type_id: int, retries: int = 2) -> tuple[int, str | None]:
    url = f"{settings.esi_base_url}/universe/types/{type_id}/"
    for attempt in range(retries + 1):
        try:
            resp = client.get(url, params={"language": "zh", "datasource": "tranquility"})
            if resp.status_code == 200:
                payload = resp.json()
                name = str(payload.get("name") or "").strip()
                return type_id, name or None
            if resp.status_code == 420 or resp.status_code == 429:
                continue
        except (httpx.HTTPError, ValueError):
            pass
        if attempt == retries:
            return type_id, None
    return type_id, None


def main() -> int:
    parser = argparse.ArgumentParser(description="补齐物品中文名")
    parser.add_argument("--limit", type=int, default=20000, help="最多补多少个")
    parser.add_argument("--workers", type=int, default=WORKERS)
    parser.add_argument("--all", action="store_true", help="不只补有资产引用的，补全库")
    args = parser.parse_args()

    init_db()
    db = SessionLocal()
    try:
        if args.all:
            todo = [
                int(t)
                for (t,) in db.execute(
                    select(ItemType.type_id).where(ItemType.name_zh.is_(None)).limit(args.limit)
                )
            ]
        else:
            todo = missing_zh_types(db, limit=args.limit)
        if not todo:
            print("没有需要补的物品")
            return 0
        print(f"待补 {len(todo)} 个，并发 {args.workers}", flush=True)

        done = 0
        hits: dict[int, str] = {}
        lock = threading.Lock()
        with httpx.Client(
            timeout=TIMEOUT,
            headers={"User-Agent": settings.esi_user_agent},
            limits=httpx.Limits(max_connections=args.workers + 2),
        ) as client:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(fetch_name, client, tid) for tid in todo]
                for future in as_completed(futures):
                    type_id, name = future.result()
                    if name:
                        hits[type_id] = name
                    with lock:
                        done += 1
                        if done % 100 == 0:
                            print(f"  进度 {done}/{len(todo)}，命中 {len(hits)}", flush=True)

        if not hits:
            print("一个都没拿到")
            return 1

        written = 0
        ids = list(hits)
        for start in range(0, len(ids), 500):
            part = ids[start : start + 500]
            for row in db.execute(select(ItemType).where(ItemType.type_id.in_(part))).scalars():
                name = hits.get(row.type_id)
                if name:
                    row.name_zh = name
                    written += 1
        db.commit()
        print(f"写入 {written} 个中文名", flush=True)

        sample = [
            (r.type_id, r.name, r.name_zh)
            for r in db.execute(
                select(ItemType).where(ItemType.name_zh.is_not(None)).limit(6)
            ).scalars()
        ]
        for tid, en, zh in sample:
            print(f"  {tid}: {en} → {zh}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())