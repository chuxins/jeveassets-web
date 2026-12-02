"""验证「新设备登录角色后，旧设备自动下线」。

跑法：python scripts/check_kick_on_login.py [base_url]
"""
from __future__ import annotations

import sys

import httpx
from sqlalchemy import select

from app.api.deps import issue_session
from app.db import SessionLocal
from app.models import User, UserSession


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


def make_client(db, user: User, ua: str, kick: bool):
    resp = FakeResponse()
    session = issue_session(
        resp, FakeRequest(ua), db, user, raw_device=None, kick_others=kick
    )
    client = httpx.Client(
        base_url=BASE,
        timeout=15,
        cookies={
            "jeve_session": resp.cookies["jeve_session"],
            "jeve_device": resp.cookies["jeve_device"],
        },
    )
    return client, session


BASE = "http://localhost"


def main() -> int:
    global BASE
    if len(sys.argv) > 1:
        BASE = sys.argv[1]

    db = SessionLocal()
    made = []
    try:
        # 这个脚本会造 kick_others=True 的会话，也就是**踢掉该账号所有活跃会话**。
        # 在真实环境跑会把正在用的人踢下线（我踩过，用户所有会话被清空）。
        # 所以发现有人在用时默认拒绝，除非加 --force。
        active = list(
            db.scalars(select(UserSession).where(UserSession.revoked_at.is_(None)))
        )
        if active and "--force" not in sys.argv:
            print(f"检测到 {len(active)} 个活跃会话（可能有人正在用）。")
            print("这个脚本会把它们全部踢掉。确认要跑就加 --force。")
            for s in active:
                print(f"  {s.device_label}  {s.ip}  {s.last_seen_at}")
            return 2

        user = db.scalar(select(User).order_by(User.id))
        if user is None:
            print("库里没有用户，先登录一次")
            return 1

        print("1) 设备 A 登录（模拟普通会话，不踢）")
        ca, sa = make_client(db, user, "Mozilla/5.0 (Windows NT 10.0) Chrome/120 KickA", kick=False)
        made.append(sa.id)
        print(f"   A /api/me → {ca.get('/api/me').status_code}")

        print("2) 设备 A 再开一个会话（同一设备，不该互踢）")
        ca2, sa2 = make_client(db, user, "Mozilla/5.0 (Windows NT 10.0) Chrome/120 KickA", kick=False)
        made.append(sa2.id)
        print(f"   A2 /api/me → {ca2.get('/api/me').status_code}")

        print("3) 设备 B 登录**并授权角色**（kick_others=True）")
        cb, sb = make_client(db, user, "Mozilla/5.0 (iPhone) Safari/604 KickB", kick=True)
        made.append(sb.id)
        rb = cb.get("/api/me")
        print(f"   B /api/me → {rb.status_code}")

        print("4) 验证 A 被踢下线")
        ra = ca.get("/api/me")
        detail = ""
        try:
            detail = ra.json().get("detail", "")
        except Exception:  # noqa: BLE001
            pass
        print(f"   A  /api/me → {ra.status_code}  detail={detail!r}")
        ra2 = ca2.get("/api/me")
        print(f"   A2 /api/me → {ra2.status_code}")

        ok = (
            ra.status_code == 401
            and ra2.status_code == 401
            and rb.status_code == 200
            and "其他设备" in detail
        )
        print(f"\n结果: 新设备登录后旧设备下线 → {'通过' if ok else '失败'}")
        return 0 if ok else 1
    finally:
        for sid in made:
            row = db.get(UserSession, sid)
            if row is not None:
                db.delete(row)
        db.commit()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
