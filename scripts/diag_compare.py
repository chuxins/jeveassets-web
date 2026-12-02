"""对比 ESI 实际资产数与库里的数量，并列出差异。

用法：python scripts/diag_compare.py [character_pk]
"""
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
        if c is None:
            print(f"角色 {pk} 不存在")
            return 1
        token = decrypt_str(c.access_token)
        if not token:
            print("没有 token")
            return 1
        if c.token_expires and c.token_expires <= utcnow():
            token = oauth.refresh_character_token(c)
            db.commit()
            print("token 已刷新")

        headers = {"Authorization": f"Bearer {token}", "User-Agent": settings.esi_user_agent}
        base = settings.esi_base_url
        url = f"{base}/characters/{c.character_id}/assets/"

        total = 0
        pages = 1
        page = 1
        remote_ids: set[int] = set()
        with httpx.Client(timeout=30, headers=headers) as cli:
            while page <= 30:
                resp = cli.get(url, params={"page": page})
                if resp.status_code != 200:
                    print(f"HTTP {resp.status_code}: {resp.text[:150]}")
                    break
                data = resp.json()
                if page == 1:
                    pages = int(resp.headers.get("x-pages", "1") or 1)
                    print(f"ESI 报告 X-Pages = {pages}")
                for item in data:
                    remote_ids.add(int(item["item_id"]))
                total += len(data)
                print(f"  第 {page} 页: {len(data)} 条（累计 {total}）")
                if page >= pages:
                    break
                page += 1

        local_ids = {
            int(v) for (v,) in db.execute(select(Asset.item_id).where(Asset.character_id == c.id))
        }
        print()
        print(f"ESI 实际 : {total} 条")
        print(f"库里     : {len(local_ids)} 条")
        missing = remote_ids - local_ids
        extra = local_ids - remote_ids
        print(f"ESI 有但库里没有: {len(missing)}")
        print(f"库里有但 ESI 没有: {len(extra)}")
        if missing:
            print("  缺失样例:", sorted(missing)[:6])
        if extra:
            print("  多余样例:", sorted(extra)[:6])
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
