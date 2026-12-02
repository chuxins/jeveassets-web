"""诊断：拿库里真实角色的 token 直接打 ESI，看资产接口到底返回什么。"""
from __future__ import annotations

import json

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.db import SessionLocal
from app.models import Character
from app.services.esi import oauth


def main() -> None:
    db = SessionLocal()
    try:
        # 挑一个有真实 token 的角色（access_token 以 eyJ 开头的 JWT）
        char = None
        for c in db.scalars(select(Character)):
            plain = oauth.decrypt_str(c.access_token) if hasattr(oauth, "decrypt_str") else None
            from app.security import decrypt_str

            plain = decrypt_str(c.access_token)
            if plain and plain.startswith("eyJ"):
                char = c
        if char is None:
            print("没有真实 token 的角色")
            return

        print(f"角色 {char.name} ({char.character_id})")

        from app.security import decrypt_str

        from app.db import utcnow

        token = decrypt_str(char.access_token)
        if char.token_expires and char.token_expires <= utcnow():
            print("access_token 已过期，用 refresh_token 换新的…")
            token = oauth.refresh_character_token(char)
            db.commit()
            print("  已刷新并写回库")

        headers = {"Authorization": f"Bearer {token}", "User-Agent": settings.esi_user_agent}
        base = settings.esi_base_url.rstrip("/")

        with httpx.Client(timeout=30) as c:
            r = c.get(f"{base}/characters/{char.character_id}/assets/",
                      headers=headers, params={"page": 1})
            print(f"\nGET /characters/{char.character_id}/assets/  ->  HTTP {r.status_code}")
            print("  X-Pages:", r.headers.get("x-pages"))
            print("  Error-Limit-Remain:", r.headers.get("x-esi-error-limit-remain"))
            body = r.text
            print("  正文长度:", len(body), "前 200 字:", body[:200])
            try:
                data = r.json()
                print("  条目数:", len(data) if isinstance(data, list) else type(data).__name__)
                if isinstance(data, list) and data:
                    print("  第一条:", json.dumps(data[0], ensure_ascii=False)[:300])
            except ValueError:
                pass

            r2 = c.get(f"{base}/characters/{char.character_id}/", headers=headers)
            print(f"\nGET /characters/{char.character_id}/  ->  HTTP {r2.status_code}")
            if r2.status_code == 200:
                j = r2.json()
                print("  角色:", j.get("name"), "| 公司:", j.get("corporation_id"), "| 生日:", j.get("birthday"))
    finally:
        db.close()


if __name__ == "__main__":
    main()