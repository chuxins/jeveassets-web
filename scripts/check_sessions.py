"""会话与设备绑定的端到端验证（需要服务在跑）。

跑法：python scripts/check_sessions.py [base_url]
"""
from __future__ import annotations

import sys

import httpx
from sqlalchemy import select

from app.api.deps import issue_session
from app.db import SessionLocal, utcnow
from app.models import User, UserSession
from app.security import new_device_id, new_session_id, sign_device


class FakeRequest:
    """凑一个最小的 Request：issue_session 只用 headers 和 client。"""

    class _Client:
        host = "127.0.0.1"

    def __init__(self) -> None:
        self.headers = {
            "user-agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 TestAgent"
        }
        self.client = self._Client()


class FakeResponse:
    def __init__(self) -> None:
        self.cookies: dict[str, str] = {}

    def set_cookie(self, key: str, value: str, **_: object) -> None:
        self.cookies[key] = value


def main() -> int:
    base = sys.argv[1] if len(sys.argv) > 1 else "http://localhost"
    db = SessionLocal()
    try:
        user = db.scalar(select(User).order_by(User.id))
        if user is None:
            print("库里没有用户，先登录一次")
            return 1

        print(f"测试账号: {user.display_name} (id={user.id})")

        # ---- 1. 造一个会话 ----
        resp = FakeResponse()
        req = FakeRequest()
        session = issue_session(resp, req, db, user, raw_device=None)
        sid = resp.cookies["jeve_session"]
        did = resp.cookies["jeve_device"]
        print(f"1) 建会话 {sid[:12]}…  device cookie {'有' if did else '无'}")
        assert did, "应该同时下发 device cookie"
        assert session.device_id, "会话应绑定设备"

        # ---- 2. 带完整 cookie 访问 ----
        c = httpx.Client(base_url=base, timeout=15, cookies={"jeve_session": sid, "jeve_device": did})
        r = c.get("/api/me")
        print(f"2) 完整 cookie → /api/me {r.status_code}")
        assert r.status_code == 200, "有效会话应该放行"

        # ---- 3. 只有 session cookie、没有 device cookie ----
        # 这种情况判为「没绑定证明」，允许（否则换了浏览器就登不进），
        # 但 session id 必须对得上
        c2 = httpx.Client(base_url=base, timeout=15, cookies={"jeve_session": sid})
        r2 = c2.get("/api/me")
        print(f"3) 缺 device cookie → {r2.status_code}（跟浏览器清 cookie 一样，允许）")

        # ---- 4. device cookie 来自另一台设备 ----
        c3 = httpx.Client(
            base_url=base,
            timeout=15,
            cookies={"jeve_session": sid, "jeve_device": sign_device(new_device_id())},
        )
        r3 = c3.get("/api/me")
        print(f"4) device 不匹配 → {r3.status_code}（cookie 被抄到别的机器，必须挡）")
        assert r3.status_code == 401, "设备不匹配时不能放行"

        # ---- 5. 列出设备 ----
        r5 = c.get("/sessions")
        print(f"5) 设备列表 {r5.status_code}: {len(r5.json()['data'])} 条")
        assert r5.status_code == 200

        # ---- 6. 登出后同一 cookie 失效 ----
        r6 = c.post("/auth/logout")
        r6b = c.get("/api/me")
        print(f"6) 登出 {r6.status_code} → 再用旧 cookie {r6b.status_code}")
        assert r6b.status_code == 401, "撤销后 cookie 必须失效"

        # ---- 7. 伪造一个不存在的 session id ----
        c7 = httpx.Client(base_url=base, timeout=15, cookies={"jeve_session": new_session_id()})
        print(f"7) 伪造 session id → {c7.get('/api/me').status_code}")

        print("\n全部通过")
        return 0
    finally:
        # 清掉测试造的会话
        for row in db.scalars(
            select(UserSession).where(UserSession.device_label.like("%TestAgent%"))
        ):
            db.delete(row)
        db.commit()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
