"""两台设备各授权不同角色，应该互不干扰。

跑法：python scripts/check_multi_device.py [base_url]
"""
from __future__ import annotations

import sys

import httpx
from sqlalchemy import select

from app.api.deps import issue_session, user_characters
from app.core.config import settings
from app.db import SessionLocal
from app.models import Character, User, UserSession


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


BASE = "http://localhost"


def login(db, user: User, ua: str):
    resp = FakeResponse()
    session = issue_session(
        resp,
        FakeRequest(ua),
        db,
        user,
        raw_device=None,
        kick_others=settings.single_device,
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


def main() -> int:
    global BASE
    if len(sys.argv) > 1:
        BASE = sys.argv[1]

    db = SessionLocal()
    made = []
    originals: dict[int, str | None] = {}
    try:
        user = db.scalar(select(User).order_by(User.id))
        chars = list(db.scalars(select(Character).where(Character.user_id == user.id)))
        if len(chars) < 2:
            print(f"只有 {len(chars)} 个角色，需要至少 2 个才能测")
            return 1

        for c in chars:
            originals[c.id] = c.device_id

        c1, c2 = chars[0], chars[1]
        print(f"用 {c1.name}（设备 A）和 {c2.name}（设备 B）测试")
        print(f"SINGLE_DEVICE = {settings.single_device}\n")

        print("1) 设备 A 登录并授权", c1.name)
        ca, sa = login(db, user, "Mozilla/5.0 (Windows NT 10.0) Chrome/120 MultiA")
        made.append(sa.id)
        c1.device_id = sa.device_id
        db.commit()

        print("2) 设备 B 登录并授权", c2.name)
        cb, sb = login(db, user, "Mozilla/5.0 (iPhone) Safari/604 MultiB")
        made.append(sb.id)
        c2.device_id = sb.device_id
        db.commit()

        print("3) 检查两个会话是否都还活着")
        ra = ca.get("/api/me")
        rb = cb.get("/api/me")
        print(f"   A /api/me → {ra.status_code}")
        print(f"   B /api/me → {rb.status_code}")

        names_a = [x["name"] for x in ra.json().get("characters", [])] if ra.status_code == 200 else []
        names_b = [x["name"] for x in rb.json().get("characters", [])] if rb.status_code == 200 else []
        print(f"   A 看到: {names_a}")
        print(f"   B 看到: {names_b}")

        ok = (
            ra.status_code == 200
            and rb.status_code == 200
            and c1.name in names_a
            and c2.name not in names_a
            and c2.name in names_b
            and c1.name not in names_b
        )
        print(f"\n结果: {'通过——两台设备各看各的，互不踢' if ok else '失败'}")
        return 0 if ok else 1
    finally:
        for sid in made:
            row = db.get(UserSession, sid)
            if row is not None:
                db.delete(row)
        for c in db.scalars(select(Character)):
            if c.id in originals:
                c.device_id = originals[c.id]
        db.commit()
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())