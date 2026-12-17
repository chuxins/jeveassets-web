"""认证路由：ESI OAuth2（PKCE）+ 开发用 mock 登录。"""
from __future__ import annotations

import json
import logging
from datetime import datetime
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_session, current_user, issue_session, revoke_session
from app.core.config import settings
from app.db import get_db, utcnow
from app.models import Character, User, UserSession
from app.schemas import CharacterOut, MeOut
from app.security import encrypt_str
from app.services import accounts, mock
from app.services import snapshot as snapshot_service
from app.services.esi import oauth, scopes as scope_defs

log = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])


class EmailLoginRequired(RuntimeError):
    """还没登录邮箱账号就来授权角色。回调会把用户送回登录页。"""


@router.get("/auth/login")
def login(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> RedirectResponse:
    if not settings.esi_configured():
        raise HTTPException(status_code=400, detail="未配置 ESI_CLIENT_ID/SECRET，请先用 /auth/mock 登录")
    # 角色要挂在某个账号下。已经有邮箱账号体系时，必须先登录，否则授权回来的
    # 角色会变成谁都认领不了的孤儿（隔离上线后不再猜「挂给谁」）。
    if accounts.count_email_users(db) and _session_uid(db, jeve_session) is None:
        return RedirectResponse("/?login_error=" + quote("请先用邮箱登录，再授权 EVE 角色"), status_code=302)
    url = oauth.create_authorize_url(settings.scope_list)
    return RedirectResponse(url, status_code=302)


@router.get("/auth/callback")
def callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    request: Request = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> RedirectResponse:
    return _handle_callback(code, state, error, db, request, jeve_session, jeve_device)


@router.get("/callback", include_in_schema=False)
def callback_alias(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    request: Request = None,  # type: ignore[assignment]
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> RedirectResponse:
    """EVE 开发者站点注册的 callback 是 `http://localhost/callback`（无 /auth 前缀）。

    redirect_uri 必须与注册值逐字节一致，所以这里给同一个处理逻辑挂一个别名，
    而不是要求用户去改开发者站点。
    """
    return _handle_callback(code, state, error, db, request, jeve_session, jeve_device)


def _session_uid(db: Session, raw: str | None) -> int | None:
    """从会话 cookie 里取当前 user id。

    cookie 现在就是一个随机会话 id，要查 `user_sessions` 才知道是谁；
    已失效（登出/被踢）的会话一律当没登录。
    """
    if not raw:
        return None
    session = db.get(UserSession, raw)
    if session is None or session.revoked_at is not None:
        return None
    return session.user_id


def _resolve_user(db: Session, claims: dict, raw_session: str | None = None, raw_device: str | None = None) -> User:
    """决定这次授权回来的角色挂到谁名下。

    **邮箱账号是唯一的归属依据**：谁登录的邮箱，角色就挂给谁。同一个人
    换设备登录同一个邮箱，角色自然跟着走；不同邮箱之间互不可见。

    只有一种例外——**引导阶段**：库里还没有任何邮箱账号（刚部署、还没注册），
    这时允许复用第一个老 user，否则连「第一次授权」都做不了。注册邮箱时
    `accounts.register` 会把那个唯一老账号接管过来，历史角色不会丢。
    """
    uid = _session_uid(db, raw_session)
    if uid:
        current = db.get(User, uid)
        if current is not None:
            return current

    if accounts.count_email_users(db) == 0 and accounts.total_users(db) <= 1:
        existing = db.scalar(select(User).order_by(User.id).limit(1))
        if existing is not None:
            return existing
        name = str(claims.get("name") or "operator")
        user = User(display_name=name)
        db.add(user)
        db.flush()
        return user

    raise EmailLoginRequired("请先用邮箱登录，再授权 EVE 角色")


def _handle_callback(
    code: str | None,
    state: str | None,
    error: str | None,
    db: Session,
    request: Request | None = None,
    raw_session: str | None = None,
    raw_device: str | None = None,
) -> RedirectResponse:
    # 用户在 EVE 授权页点了拒绝，或 EVE 自己出错（如 redirect_uri 不匹配）
    if error:
        log.warning("授权失败回跳: %s", error)
        return _login_fail(f"授权未完成：{error}")
    if not code or not state:
        return _login_fail("回调缺少 code 或 state 参数")

    try:
        pending = oauth.take_pending(state)
        token = oauth.exchange_code(code, pending.verifier)
        claims = oauth.decode_jwt_claims(token["access_token"])
        character_id = oauth.character_id_from_claims(claims)
    except oauth.OAuthError as exc:
        log.warning("换 token 失败: %s", exc)
        return _login_fail(str(exc))
    try:
        # 先定下设备 id：新角色要绑到这台设备上，不能等会话建完再回头补
        from app.security import new_device_id, read_device

        device_id = read_device(raw_device) or new_device_id()

        character = db.scalar(select(Character).where(Character.character_id == character_id))
        target = _resolve_user(db, claims, raw_session, raw_device)
        if not accounts.can_bind_character(db, target, character):
            # 角色是独占的：A 邮箱授权过的角色，B 邮箱再授权也不能改归属，
            # 否则知道角色 ID 就能把它从别人账号里搬走。
            owner = db.get(User, character.user_id)
            return _login_fail(
                f"角色 {claims.get('name') or character.name} 已绑定在 {accounts.describe_account(owner)} 下"
            )
        if character is None:
            character = Character(
                user_id=target.id,
                character_id=character_id,
                name=str(claims.get("name") or "Unknown"),
                device_id=device_id,
            )
            db.add(character)
            db.flush()
            log.info("新角色 %s 绑定到账号 %s（设备 %s…）", character.name, accounts.describe_account(target), device_id[:8])
            # 同一个 EVE 号以前在这个账号下留过快照（角色被删过）→ 把历史接回来，
            # 曲线继续画，不是从今天重新开始。
            rebound = snapshot_service.rebind_character(db, character)
            if rebound:
                log.info("角色 %s 的历史快照已接回（%s 条）", character.name, rebound)
        else:
            # 已有角色重新授权：挂到别的 user 下（历史遗留）就一起并过来
            if character.user_id != target.id:
                # 换成另一个账号 = 换主人。旧账号的曲线里不该再出现这个号，
                # 需求：删除旧快照、在新账号下重新建立。
                dropped = snapshot_service.drop_for_account(
                    db, character.user_id, character.character_id
                )
                if dropped:
                    log.info("角色 %s 换到账号 %s，清掉旧快照 %s 条", character.name, target.id, dropped)
                character.user_id = target.id
            # **只把这次授权的角色绑到这台设备**，不碰其他角色。
            #
            # 早期版本在这里顺手把「所有无主 / 失联角色」一起认领过来，
            # 结果用户只授权了 chuxins1，chuxins4 也跟着出现在同一台设备上——
            # 看起来像「一次登录登了两个号」。角色归哪台设备，只由
            # 「你在哪台设备上授权它」决定，别的一律不猜。
            character.device_id = device_id
            snapshot_service.rebind_character(db, character)
        user = target

        granted = oauth.store_tokens(character, token, pending.scopes)
        # 「请求了但没授予」的 scope 记进 missing_scopes，界面上能直接看到缺什么
        absent = [s for s in pending.scopes if s not in set(granted)]
        character.missing_scopes = json.dumps(
            sorted(
                set(scope_defs.missing_for_corp(granted))
                | {s for s in absent if s in scope_defs.BY_SCOPE}
            )
        )
        db.commit()
    except EmailLoginRequired as exc:
        db.rollback()
        log.info("授权回调被拒：尚未登录邮箱账号")
        return _login_fail(str(exc))
    except Exception as exc:  # noqa: BLE001  落库失败也要给用户一句人话
        db.rollback()
        log.exception("回调落库失败")
        return _login_fail(f"保存角色失败：{exc}")

    response = RedirectResponse(f"/?character={character.id}", status_code=302)
    if request is not None:
        # **不踢其他设备的会话**。
        #
        # 早期实现里这里是 kick_others=True：授权一个角色就把该账号
        # 所有加密会话全部撤销。问题是会话是**账号级**的——
        # 在 A 上授权 chuxins1，B 上正在用的 chuxins2 也会被踢下线，
        # 而用户根本不期望两个不同角色互相干扰。
        #
        # 独占其实靠下面这件事就够了：`character.device_id = 当前设备`。
        # 角色绑到 A 之后，B 自然看不到它（设备过滤），但 B 的会话还在、
        # 还能继续用自己那台设备上授权的角色。
        #
        # 真要「一台设备在线」的效果，把 SINGLE_DEVICE=1 打开即可。
        issue_session(
            response,
            request,
            db,
            user,
            raw_device,
            device_id=device_id,
            kick_others=settings.single_device,
        )
    _kickoff_refresh(character.id, db)
    return response


def _reset_failed_tasks(db: Session, character_id: int) -> int:
    """把该角色的失败任务重置为「现在就该跑」。

    失败任务会被退避 `ERROR_BACKOFF`（10 分钟）。刚授权完正处在这个窗口里，
    调度器会跳过它，表现成「明明授权了却一直没有数据」。
    """
    from datetime import timedelta

    from sqlalchemy import update

    from app.db import utcnow
    from app.models import TaskState

    reset = db.execute(
        update(TaskState)
        .where(TaskState.character_id == character_id, TaskState.status == "error")
        .values(next_update=utcnow() - timedelta(seconds=1), error=None)
    ).rowcount
    db.commit()
    return int(reset or 0)


def _kickoff_refresh(character_id: int, db: Session) -> None:
    """授权成功后立刻给这个角色排一次抓取。

    先重置失败任务（否则退避窗口内会被跳过），再起作业。
    失败不影响登录（作业起不来最多等调度器），所以整段吞异常。
    """
    try:
        from app.services import jobs
        from app.services.esi.tasks import CHARACTER_CHAIN

        reset = _reset_failed_tasks(db, character_id)
        if reset:
            log.info("授权后重置了 %s 个失败任务（角色 %s）", reset, character_id)

        handle = jobs.create_job(db, character_id, list(CHARACTER_CHAIN), origin="auth")
        jobs.start_job(handle.id, character_id, force=False)
        log.info("授权后触发了补抓作业 %s（角色 %s）", handle.id, character_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("授权后触发补抓失败（不影响登录）：%s", exc)


def _ensure_demo_data(db: Session) -> None:
    if not settings.mock_mode:  # 双保险：关闭 Mock 时绝不写演示数据
        return
    """演示登录前的数据准备：**只有空库才灌演示资产**。

    已经有真实角色的库再灌一遍，既没意义，也会把演示角色（Demo Trader）
    混进用户自己的角色列表里；本机这种批量写入不稳的机器上还会直接 500。
    """
    from sqlalchemy import func, select

    from app.models import Character

    if db.scalar(select(func.count()).select_from(Character)):
        log.info("演示登录：库里已有角色，跳过演示数据")
        return
    mock.seed(db)


def _login_fail(message: str) -> RedirectResponse:
    """登录失败一律回首页带上原因，前端在登录卡片上显示，不甩 500 白页。"""
    return RedirectResponse(f"/?login_error={quote(message)}", status_code=302)


def _demo_login_target(db: Session) -> tuple[User, str]:
    """演示登录登成谁、用哪台设备。

    单操作者工具：本地库里的角色都属于 operator，而角色是按设备隔离的。
    照搬「新建一个 demo 用户 + 新设备」会出现「登录成功但一个角色都看不到」，
    所以这里沿用已有角色的用户与设备；没有既有角色（空库）才落到 demo 用户上。

    设备的选取顺序：该用户角色上已有的 device_id → 新建一个。
    选出来的设备同时用于认领 device_id 为空的孤儿角色（真实授权回调里也是这么认领的）。
    """
    from collections import Counter

    from sqlalchemy import select

    from app.models import Character
    from app.security import new_device_id

    characters = list(
        db.scalars(select(Character).order_by(Character.user_id, Character.id))
    )
    if characters:
        owner_id = Counter(c.user_id for c in characters).most_common(1)[0][0]
        user = db.get(User, owner_id)
        if user is not None:
            known = Counter(c.device_id for c in characters if c.user_id == owner_id and c.device_id)
            device_id = known.most_common(1)[0][0] if known else new_device_id()
            for character in characters:
                if character.user_id == owner_id and not character.device_id:
                    character.device_id = device_id
            db.commit()
            return user, device_id

    user = mock.demo_user(db)
    device_id = new_device_id()
    for character in characters:
        if not character.device_id:
            character.device_id = device_id
    for character in db.scalars(select(Character).where(Character.user_id == user.id)):
        if not character.device_id:
            character.device_id = device_id
    db.commit()
    return user, device_id


def mock_login(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
    jeve_device: str | None = Cookie(default=None, alias=settings.device_cookie),
) -> Response:
    if not settings.mock_mode:
        raise HTTPException(status_code=403, detail="Mock 模式未开启")

    from app.security import new_device_id, read_device

    seeded: dict | None = None
    # 已经登录邮箱账号时，演示数据必须挂到**这个账号**下：
    # 否则点「演示登录」会把人切成另外一个用户，看起来像串号。
    uid = _session_uid(db, jeve_session)
    current = db.get(User, uid) if uid else None
    if current is not None and current.email:
        user = current
        device_id = read_device(jeve_device) or new_device_id()
        seeded = mock.seed(db, user=user)
    elif accounts.count_email_users(db) > 0:
        # 邮箱账号启用后，演示登录不能当后门用：否则任何人不输密码就能
        # 进到「角色最多的那个账号」，隔离就白做了。
        raise HTTPException(
            status_code=403,
            detail="本实例已启用邮箱账号：请先用邮箱登录，再点演示数据",
        )
    else:
        _ensure_demo_data(db)
        user, device_id = _demo_login_target(db)

    response = Response(
        content=json.dumps(
            {
                "ok": True,
                "user": accounts.describe_account(user),
                "user_id": user.id,
                "email": user.email,
                **({"seeded": seeded} if seeded else {}),
            },
            ensure_ascii=False,
        ),
        media_type="application/json",
    )
    # raw_device 传 None：演示登录要把 cookie 固定成本次选中的设备，
    # 否则浏览器里旧的 device cookie 和会话对不上，会被判「设备不匹配」踢回登录页
    issue_session(response, request, db, user, None, device_id=device_id)
    return response


def register_mock_login(router_instance, enabled: bool) -> None:
    """只在 MOCK_MODE=1 时挂载演示登录。

    生产环境关掉 Mock 时**不注册这条路由**：不是返回 403（那还留着一个可被探测、
    可被误开的后门），而是根本不存在。演示数据也只在空库时随它一起产生。
    """
    if not enabled:
        return
    router_instance.add_api_route(
        "/auth/mock", mock_login, methods=["POST"], name="mock_login", tags=["auth"]
    )


register_mock_login(router, settings.mock_mode)


@router.post("/auth/logout")
def logout(
    request: Request,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> Response:
    """登出：撤销这条会话（不是只删 cookie——那样服务端还以为有效）。"""
    revoke_session(db, jeve_session)
    response = Response(content=json.dumps({"ok": True}), media_type="application/json")
    response.delete_cookie(settings.session_cookie, path="/")
    return response


# ---------- 设备管理 ----------

@router.get("/sessions")
def list_sessions(
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """当前账号的所有活跃会话（= 已登录设备）。"""
    user, mine = pair
    rows = list(
        db.scalars(
            select(UserSession)
            .where(UserSession.user_id == user.id, UserSession.revoked_at.is_(None))
            .order_by(UserSession.last_seen_at.desc())
        )
    )
    data = [
        {
            "id": s.id,
            "device_label": s.device_label,
            "ip": s.ip,
            "user_agent": s.user_agent,
            "created_at": s.created_at,
            "last_seen_at": s.last_seen_at,
            "current": s.id == mine.id,
        }
        for s in rows
    ]
    return {"data": data, "meta": {"count": len(data), "single_device": settings.single_device}}


@router.delete("/sessions/{session_id}")
def revoke_one(
    session_id: str,
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """踢掉指定设备。踢自己等于登出。"""
    user, _ = pair
    row = db.get(UserSession, session_id)
    if row is None or row.user_id != user.id:
        raise HTTPException(status_code=404, detail="会话不存在")
    if row.revoked_at is None:
        row.revoked_at = utcnow()
        db.commit()
    return {"ok": True, "id": session_id, "self": session_id == pair[1].id}


@router.delete("/sessions")
def revoke_others(
    pair: tuple[User, UserSession] = Depends(current_session),
    db: Session = Depends(get_db),
) -> dict:
    """踢掉除当前设备以外的所有会话。"""
    user, mine = pair
    count = 0
    for row in db.scalars(
        select(UserSession).where(
            UserSession.user_id == user.id,
            UserSession.revoked_at.is_(None),
            UserSession.id != mine.id,
        )
    ):
        row.revoked_at = utcnow()
        count += 1
    db.commit()
    return {"ok": True, "revoked": count}


@router.get("/api/me", response_model=MeOut)
def me(user: User = Depends(current_user), db: Session = Depends(get_db)) -> MeOut:
    from sqlalchemy import func

    from app.models import Asset, TaskState

    characters: list[CharacterOut] = []
    # 走 user_characters 而不是直接查表：它会按当前设备过滤，
    # 保证换了设备看不到别人授权的角色
    from app.api.deps import user_characters

    visible = user_characters(db, user)
    ids = [c.id for c in visible]
    # 两条聚合查询代替「每个角色各查两次」的 N+1（52 个号以前是 104 次查询）
    asset_counts: dict[int, int] = {}
    last_updates: dict[int, datetime | None] = {}
    if ids:
        asset_counts = {
            cid: int(count)
            for cid, count in db.execute(
                select(Asset.character_id, func.count())
                .where(Asset.character_id.in_(ids))
                .group_by(Asset.character_id)
            )
        }
        last_updates = {
            cid: last_run
            for cid, last_run in db.execute(
                select(TaskState.character_id, TaskState.last_run).where(
                    TaskState.character_id.in_(ids), TaskState.task_type == "assets"
                )
            )
        }

    for character in visible:
        asset_count = asset_counts.get(character.id, 0)
        last_update = last_updates.get(character.id)
        characters.append(
            CharacterOut(
                id=character.id,
                character_id=character.character_id,
                name=character.name,
                corporation_name=character.corporation_name,
                is_corp=character.is_corp,
                scopes=json.loads(character.scopes_json or "[]"),
                missing_scopes=json.loads(character.missing_scopes or "[]"),
                invalid=character.invalid,
                token_ok=bool(character.access_token) and not character.invalid,
                asset_count=asset_count,
                last_assets_update=last_update,
            )
        )
    return MeOut(
        user_id=user.id,
        display_name=accounts.describe_account(user),
        mock_mode=settings.mock_mode,
        esi_configured=settings.esi_configured(),
        email=user.email,
        scope_mode=settings.scope_mode,
        characters=characters,
    )


@router.get("/api/meta/scopes")
def scope_list() -> dict:
    from app.services.i18n import zh_scope

    return {
        "data": [
            {
                "scope": s.scope,
                "label": zh_scope(s.scope),
                "group": s.group.value,
                "forced": s.forced,
            }
            for s in scope_defs.SCOPES
        ]
    }