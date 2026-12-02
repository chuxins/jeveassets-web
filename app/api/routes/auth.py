"""认证路由：ESI OAuth2（PKCE）+ 开发用 mock 登录。"""
from __future__ import annotations

import json
import logging
from urllib.parse import quote

from fastapi import APIRouter, Cookie, Depends, HTTPException, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.core.config import settings
from app.db import get_db
from app.models import Character, User
from app.schemas import CharacterOut, MeOut
from app.security import encrypt_str, read_session, sign_session
from app.services import mock
from app.services.esi import oauth, scopes as scope_defs

log = logging.getLogger(__name__)
router = APIRouter(tags=["auth"])


def _set_session(response: Response, user_id: int) -> None:
    token = sign_session({"uid": user_id})
    response.set_cookie(
        settings.session_cookie,
        token,
        max_age=settings.session_max_age,
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
        path="/",
    )


@router.get("/auth/login")
def login() -> RedirectResponse:
    if not settings.esi_configured():
        raise HTTPException(status_code=400, detail="未配置 ESI_CLIENT_ID/SECRET，请先用 /auth/mock 登录")
    url = oauth.create_authorize_url(settings.scope_list)
    return RedirectResponse(url, status_code=302)


@router.get("/auth/callback")
def callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> RedirectResponse:
    return _handle_callback(code, state, error, db, jeve_session)


@router.get("/callback", include_in_schema=False)
def callback_alias(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db: Session = Depends(get_db),
    jeve_session: str | None = Cookie(default=None, alias=settings.session_cookie),
) -> RedirectResponse:
    """EVE 开发者站点注册的 callback 是 `http://localhost/callback`（无 /auth 前缀）。

    redirect_uri 必须与注册值逐字节一致，所以这里给同一个处理逻辑挂一个别名，
    而不是要求用户去改开发者站点。
    """
    return _handle_callback(code, state, error, db, jeve_session)


def _session_uid(raw: str | None) -> int | None:
    """从会话 cookie 里取当前 user id；没有或不合法就返回 None。"""
    payload = read_session(raw)
    if not payload or "uid" not in payload:
        return None
    try:
        return int(payload["uid"])
    except (TypeError, ValueError):
        return None


def _resolve_user(db: Session, claims: dict, raw_session: str | None = None) -> User:
    """决定这次授权回来的角色挂到谁名下。

    这是**单操作者**工具：一个 Web 实例只服务一个人，所有授权的角色
    （哪怕是不同 EVE 账号的）都应该归到同一个 user 下，这样多角色才能一起看。

    以前按角色名找 user（`display_name == claims["name"]`），结果每登录一个
    新角色就新建一个 user——两个号永远互相看不见。这个逻辑已经改掉：

    1. 已有 session 的 user（在页面里点「＋ 添加角色」）→ 直接挂过去；
    2. 否则复用库里第一个 user（单用户部署，重新登录不该造新用户）；
    3. 库是空的才建第一个。
    """
    uid = _session_uid(raw_session)
    if uid:
        current = db.get(User, uid)
        if current is not None:
            return current

    existing = db.scalar(select(User).order_by(User.id).limit(1))
    if existing is not None:
        return existing

    name = str(claims.get("name") or "operator")
    user = User(display_name=name)
    db.add(user)
    db.flush()
    return user


def _handle_callback(
    code: str | None,
    state: str | None,
    error: str | None,
    db: Session,
    raw_session: str | None = None,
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
        character = db.scalar(select(Character).where(Character.character_id == character_id))
        target = _resolve_user(db, claims, raw_session)
        if character is None:
            character = Character(
                user_id=target.id,
                character_id=character_id,
                name=str(claims.get("name") or "Unknown"),
            )
            db.add(character)
            db.flush()
        else:
            # 已有角色重新授权：挂到别的 user 下（历史遗留）就一起并过来
            if character.user_id != target.id:
                character.user_id = target.id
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
    except Exception as exc:  # noqa: BLE001  落库失败也要给用户一句人话
        db.rollback()
        log.exception("回调落库失败")
        return _login_fail(f"保存角色失败：{exc}")

    response = RedirectResponse("/", status_code=302)
    _set_session(response, user.id)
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


def _login_fail(message: str) -> RedirectResponse:
    """登录失败一律回首页带上原因，前端在登录卡片上显示，不甩 500 白页。"""
    return RedirectResponse(f"/?login_error={quote(message)}", status_code=302)


@router.post("/auth/mock")
def mock_login(db: Session = Depends(get_db)) -> Response:
    if not settings.mock_mode:
        raise HTTPException(status_code=403, detail="Mock 模式未开启")
    mock.seed(db)
    user = mock.demo_user(db)
    response = Response(
        content=json.dumps(
            {"ok": True, "user": user.display_name, "user_id": user.id}, ensure_ascii=False
        ),
        media_type="application/json",
    )
    _set_session(response, user.id)
    return response


@router.post("/auth/logout")
def logout() -> Response:
    response = Response(content=json.dumps({"ok": True}), media_type="application/json")
    response.delete_cookie(settings.session_cookie, path="/")
    return response


@router.get("/api/me", response_model=MeOut)
def me(user: User = Depends(current_user), db: Session = Depends(get_db)) -> MeOut:
    from sqlalchemy import func

    from app.models import Asset, TaskState

    characters: list[CharacterOut] = []
    for character in db.scalars(select(Character).where(Character.user_id == user.id).order_by(Character.id)):
        asset_count = int(
            db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == character.id)) or 0
        )
        last_update = db.scalar(
            select(TaskState.last_run).where(
                TaskState.character_id == character.id, TaskState.task_type == "assets"
            )
        )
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
        display_name=user.display_name,
        mock_mode=settings.mock_mode,
        esi_configured=settings.esi_configured(),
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