"""设备级角色隔离的端到端验证（需要服务在跑）。

模拟两台设备各自登录，确认 A 授权过的角色在 B 上看不到。
"""
from __future__ import annotations

import sys

import httpx
from sqlalchemy import select

from app.api.deps import issue_session
from app.db import SessionLocal
from app.models import Character, User


class FakeRequest:
    class _Client:
        host = "127.0.0.1"

    def __init__(self, ua: str) -> None:
        self.headers = {"user-agent": ua}
        self.client = self._Client()


class FakeResponse:
    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def set_cookie(self, key: str, value: str, **_: object) -> None:
        self.cookies[key] = value


def login(db, user: User, ua: str) -> httpx.Client:
    """建一个会话，等价于登录，返回带着 cookie 的 client。"""
    resp = FakeResponse()
    session = issue_session(resp, FakeRequest(ua), db, user, raw_device=None)
    return (
        httpx.Client(
            base_url=BASE,
            timeout=15,
            cookies={
                "jeve_session": resp.cookies["jeve_session"],
                "jeve_device": resp.cookies["jeve_device"],
            },
        ),
        session,
    )


BASE = "http://localhost"


def main() -> int:
    global BASE
    if len(sys.argv) > 1:
        BASE = sys.argv[1]

    db = SessionLocal()
    made_sessions = []
    try:
        user = db.scalar(select(User).order_by(User.id))
        if user is None:
            print("库里没有用户，先登录一次")
            return 1

        chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
        print(f"账号 {user.display_name}，库里 {len(chars)} 个角色")
        for c in chars:
            print(f"  {c.name:12} device={(c.device_id[:8] + '…') if c.device_id else '未绑定'}")

        print("\n--- 设备 A 登录 ---")
        ca, sa = login(db, user, "Mozilla/5.0 (Windows NT 10.0) Chrome/120 DeviceA")
        made_sessions.append(sa.id)
        # 登录后才知道这台设备真实的 device_id，再把它当作「A 上授权过」的标记
        device_a = sa.device_id
        print(f"  设备 A = {device_a[:8]}…")
        for c in chars:
            c.device_id = device_a
        db.commit()

        ra = ca.get("/api/me").json()
        names_a = [c["name"] for c in ra["characters"]]
        print(f"  看到 {len(names_a)} 个角色: {names_a}")

        print("--- 设备 B 登录 ---")
        cb, sb = login(db, user, "Mozilla/5.0 (iPhone) Safari/604 DeviceB")
        made_sessions.append(sb.id)
        rb = cb.get("/api/me").json()
        names_b = [c["name"] for c in rb["characters"]]
        print(f"  看到 {len(names_b)} 个角色: {names_b}")

        ok = len(names_a) == len(chars) and len(names_b) == 0
        print(f"\n隔离结果: A 看得见 / B 看不见 → {'通过' if ok else '失败'}")

        # 资产、合同、钱包这些也得一起拦住
        for path in ("/api/assets", "/api/contracts", "/api/wallet", "/api/characters/health"):
            rb2 = cb.get(path)
            total = 0
            try:
                body = rb2.json()
                if isinstance(body, dict):
                    total = (body.get("meta") or {}).get("total") or len(body.get("data") or [])
            except Exception:  # noqa: BLE001
                pass
            print(f"  B 访问 {path:26} → {rb2.status_code}  条目 {total}")

        return 0 if ok else 1
    finally:
        for sid in made_sessions:
            from app.models import UserSession

            row = db.get(UserSession, sid)
            if row is not None:
                db.delete(row)
        # 还原角色绑定，别把测试标记留在库里
        for c in db.scalars(select(Character)):
            if c.device_id and c.device_id not in {
                r.device_id for r in db.scalars(select(__import__("app.models", fromlist=["UserSession"]).UserSession))
            }:
                c.device_id = None
        db.commit()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
