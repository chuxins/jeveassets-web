"""路由依赖：会话解析与角色归属校验。

会话是**服务端**的：cookie 里只有随机 id，状态在 `user_sessions` 表里。
这样才能做到三件事：

1. **踢出设备**——把 `revoked_at` 写上，那个 cookie 立刻作废；
2. **设备绑定**——会话记着 `device_id`，cookie 被复制到别的机器也没用；
3. **单设备模式**——新登录时把同一账号的其他会话全部撤销。

以前用的是签名 cookie（`sign_session({"uid": ...})`），签发不需要落库、
也就收不回来：换设备、丢手机、cookie 泄露，都只能等 14 天过期。
"""
from __future__ import annotations

from datetime import timedelta

from fastapi import Cookie, Depends, HTTPException, Request, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import get_db, utcnow
from app.models import Character, User, UserSession
from app.security import new_device_id, new_session_id, read_device, sign_device

# 同一会话两次刷新 last_seen 的最小间隔，避免每个请求都写库
TOUCH_INTERVAL = timedelta(minutes=2)


def _extract_device(request: Request, raw_device: str | None) -> tuple[str, bool]:
    """返回 (device_id, 是不是新生成的)。

    优先用 device cookie；没有就按 UA + IP 算一个稳定指纹并标记为「需要下发」。
    不用纯指纹是因为同一台机器换网络（IP 变）就会被当成新设备——
    有 cookie 就认 cookie，cookie 只是辅助。
    """
    known = read_device(raw_device)
    if known:
        return known, False
    # 没有 device cookie：用 UA 生成一个，稍后由调用方 Set-Cookie 下发
    return new_device_id(), True


def issue_session(
    response: Response,
    request: Request,
    db: Session,
    user: User,
    raw_device: str | None,
    device_id: str | None = None,
    kick_others: bool | None = None,
) -> UserSession:
    """登录成功后建会话，并把 session + device 两个 cookie 写到响应上。

    `device_id` 可以由调用方先算好传进来——授权回调需要提前知道设备 id，
    才能把新角色绑到这台设备上（而不是等会话建完再回头补）。

    `kick_others`：要不要把同账号的其他会话踢下线。
    - 授权角色时传 True：「新设备登录了角色，旧设备该下线」；
    - 其它情况跟随 `SINGLE_DEVICE` 配置。

    为什么不在所有登录里都踢：同一个浏览器的多个标签共享一个 session，
    脚本一次建好几个会话也会互相踢，那属于误伤。
    """
    if device_id is None:
        device_id, fresh_device = _extract_device(request, raw_device)
    else:
        fresh_device = read_device(raw_device) is None

    ua = request.headers.get("user-agent")
    ip = request.client.host if request.client else None

    should_kick = settings.single_device if kick_others is None else kick_others
    if should_kick:
        for old in db.scalars(
            select(UserSession).where(
                UserSession.user_id == user.id, UserSession.revoked_at.is_(None)
            )
        ):
            old.revoked_at = utcnow()
        db.commit()

    from app.security import describe_device

    session = UserSession(
        id=new_session_id(),
        user_id=user.id,
        device_id=device_id,
        device_label=describe_device(ua),
        ip=ip,
        user_agent=(ua or "")[:400] or None,
    )
    db.add(session)
    db.commit()

    response.set_cookie(
        settings.session_cookie,
        session.id,
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )
    if fresh_device:
        response.set_cookie(
            settings.device_cookie,
            sign_device(device_id),
            max_age=settings.device_max_age,
            httponly=True,
            samesite="lax",
            secure=settings.cookie_secure,
            path="/",
        )
    return session


def revoke_session(db: Session, session_id: str | None) -> None:
    if not session_id:
        return
    row = db.get(UserSession, session_id)
    if row is not None and row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()


def _resolve(
    db: Session, raw_session: str | None, raw_device: str | None
) -> tuple[User | None, UserSession | None, str]:
    """cookie → (user, session, 拒绝原因)。

    拒绝原因要区分开：前端拿到 401 时要能告诉用户是「没登录」还是
    「你在别处登录了，这台被顶下来」——后者莫名其妙跳回登录页最让人困惑。
    """
    if not raw_session:
        return None, None, "no_session"
    session = db.get(UserSession, raw_session)
    if session is None:
        return None, None, "no_session"
    if session.revoked_at is not None:
        return None, session, "revoked"

    if utcnow() - session.created_at >= timedelta(seconds=settings.session_max_age):
        return None, session, "expired"

    # 设备绑定默认关闭：换浏览器、清 cookie、换手机都不该把会话判死。
    # 身份边界是邮箱账号；device 只用来在「设备」面板里认人。
    # 需要严格模式（cookie 抄到别处即失效）时设 DEVICE_BINDING=1。
    if settings.device_binding:
        known = read_device(raw_device)
        if not known or known != session.device_id:
            return None, session, "device_mismatch"

    user = db.get(User, session.user_id)
    if user is None:
        return None, session, "no_user"

    # 把设备 id 挂在 user 对象上（临时属性，不入库）。
    # 这样 user_characters / resolve_character_scope 能直接读到它，
    # 25 个调用点一行都不用改。
    user._device_id = session.device_id  # type: ignore[attr-defined]

    # 滑动续期：隔一会儿才写一次库
    now = utcnow()
    if session.last_seen_at is None or now - session.last_seen_at > TOUCH_INTERVAL:
        session.last_seen_at = now
        db.commit()
    return user, session, ""


# 拒绝原因 → 给用户看的一句话
REJECT_DETAIL = {
    "no_session": "未登录或会话已失效",
    "expired": "会话已过期，请重新登录",
    "revoked": "账号已在其他设备登录，此设备已下线",
    "device_mismatch": "会话与本设备不匹配，请重新登录",
    "no_user": "账号不存在",
}


def current_user(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> User:
    user, _session, reject = _resolve(db, jeve_session, jeve_device)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=REJECT_DETAIL.get(reject, "未登录"),
        )
    return user


def current_session(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> tuple[User, UserSession]:
    """需要知道「当前是哪个设备」的接口用这个（比如列出/踢出设备）。"""
    user, session, reject = _resolve(db, jeve_session, jeve_device)
    if user is None or session is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=REJECT_DETAIL.get(reject, "未登录"),
        )
    return user, session


def optional_user(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> User | None:
    user, _session, _reject = _resolve(db, jeve_session, jeve_device)
    return user


def scope_by_device(user: User) -> bool:
    """这个账号的可见性要不要按设备过滤。

    三种模式（`SCOPE_MODE`）：

    - `auto`（默认）：有邮箱 → 按邮箱（跨设备一致）；没邮箱的老账号 → 按设备；
    - `email`：一律按邮箱，无邮箱账号当单一操作者，看全部；
    - `device`：保留老行为，一律按设备。
    """
    mode = (settings.scope_mode or "auto").strip().lower()
    if mode == "device":
        return True
    if mode == "email":
        return False
    return not bool(getattr(user, "email", None))


def user_characters(db: Session, user: User) -> list[Character]:
    """当前账号能看到的角色。

    隔离有两种维度，按账号情况自动选择：

    - **邮箱账号**（`User.email` 非空）：角色挂在 user_id 上，认账号不认设备。
      同一个邮箱换台电脑、换个浏览器登录，看到的还是同一套角色——这解决了
      「换设备就看不到自己的号」的老毛病，也让不同邮箱之间天然互不可见。
    - **老账号**（没有邮箱）：角色绑定在授权它的那台设备上
      （`Character.device_id`），换设备就看不到别人的角色。

    抓取不经过这里，调度器照旧抓所有角色，数据不会因为你不看它就变旧。

    `device_id` 为空的老角色在**授权回调**里认领，这里不做认领——两个设备
    同时访问会互相抢。
    """
    rows = list(
        db.scalars(select(Character).where(Character.user_id == user.id).order_by(Character.id))
    )
    if not scope_by_device(user):
        return rows
    device_id = getattr(user, "_device_id", None)
    if device_id is None:
        # 没有设备上下文（CLI 脚本、测试）→ 不过滤
        return rows
    return [c for c in rows if c.device_id == device_id]


def all_user_characters(db: Session, user: User) -> list[Character]:
    """该账号的全部角色，跨设备。调度器 / 汇总统计用。"""
    return list(
        db.scalars(select(Character).where(Character.user_id == user.id).order_by(Character.id))
    )


def resolve_character_scope(
    db: Session,
    user: User,
    character_id: int | None,
) -> list[Character]:
    """返回本次查询可见的角色集合；越权直接 403。"""
    owned = user_characters(db, user)
    owned_ids = {c.id for c in owned}
    if character_id is None:
        return owned
    if character_id not in owned_ids:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="角色不属于当前用户")
    return [c for c in owned if c.id == character_id]
