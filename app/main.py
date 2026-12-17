"""FastAPI 应用装配。"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.core.config import settings
from app.db import init_db
from app.services.filter import FilterError
from app.services.jobs import JobQueueFull

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
# alembic 的噪音日志在 app/db.py 模块级就压掉了（web/bootstrap/脚本共用）
log = logging.getLogger("app")


@asynccontextmanager
async def lifespan(_: FastAPI):
    from app.services.jobs import resume_pending
    from app.services.scheduler import scheduler

    init_db()
    log.info("数据库已就绪：%s", settings.database_url)

    stats = resume_pending()
    if stats["interrupted"] or stats["resumed"]:
        log.info("作业恢复：中断 %s 个，续跑 %s 个", stats["interrupted"], stats["resumed"])

    await scheduler.start()
    try:
        yield
    finally:
        await scheduler.stop()


app = FastAPI(
    title="EVE资产管理器",
    description="jEveAssets 的 Web 重写版（P1a：真实市价 + 自动调度 + 中文界面）",
    version="0.2.0",
    lifespan=lifespan,
)


@app.middleware("http")
async def no_cache_frontend(request: Request, call_next):
    """前端文件一律走协商缓存。

    这是本地单页应用，改完就该立刻生效；默认的强缓存会让浏览器抱着旧
    app.js 不放，出现「按钮点了没反应」这种查半天的问题。
    """
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
    return response


@app.exception_handler(JobQueueFull)
def _queue_full(_: Request, exc: JobQueueFull) -> JSONResponse:
    return JSONResponse(status_code=429, content={"detail": str(exc)})


@app.exception_handler(FilterError)
def _filter_error(_: Request, exc: FilterError) -> JSONResponse:
    return JSONResponse(status_code=400, content={"error": {"code": "bad_filter", "message": str(exc)}})


@app.get("/healthz", include_in_schema=False)
def healthz() -> dict:
    return {
        "ok": True,
        "app": settings.app_name,
        "version": app.version,
        "mock_mode": settings.mock_mode,
        # 前端据此决定要不要显示 AI 面板
        "ai_enabled": settings.ai_configured(),
    }


from app.api.routes import ai as ai_routes  # noqa: E402
from app.api.routes import accounts as account_routes  # noqa: E402
from app.api.routes import assets as assets_routes  # noqa: E402
from app.api.routes import auth as auth_routes  # noqa: E402
from app.api.routes import characters as character_routes  # noqa: E402
from app.api.routes import contracts as contract_routes  # noqa: E402
from app.api.routes import meta as meta_routes  # noqa: E402
from app.api.routes import prices as price_routes  # noqa: E402
from app.api.routes import comparison as comparison_routes  # noqa: E402
from app.api.routes import skills as skill_routes  # noqa: E402
from app.api.routes import sessions as session_routes  # noqa: E402
from app.api.routes import settings as setting_routes  # noqa: E402
from app.api.routes import snapshots as snapshot_routes  # noqa: E402
from app.api.routes import update as update_routes  # noqa: E402
from app.api.routes import views as view_routes  # noqa: E402
from app.api.routes import wallet as wallet_routes  # noqa: E402

app.include_router(ai_routes.router)
app.include_router(account_routes.router)
app.include_router(auth_routes.router)
app.include_router(session_routes.router)
app.include_router(character_routes.router)
app.include_router(assets_routes.router)
app.include_router(update_routes.router)
app.include_router(meta_routes.router)
app.include_router(price_routes.router)
app.include_router(snapshot_routes.router)
app.include_router(view_routes.router)
app.include_router(wallet_routes.router)
app.include_router(contract_routes.router)
app.include_router(setting_routes.router)
app.include_router(skill_routes.router)
app.include_router(comparison_routes.router)

if settings.web_dir.exists():
    app.mount("/static", StaticFiles(directory=str(settings.web_dir)), name="static")


@app.get("/", include_in_schema=False)
def index():
    """首页：把 {{BUILD}} 换成前端文件的修改时间。

    改过 app.js / style.css 之后版本号自动变，浏览器一定会重新拉，
    不会再出现「代码是新的、浏览器还在跑旧 JS」这种假故障。
    """
    html = (settings.web_dir / "index.html").read_text(encoding="utf-8")
    try:
        stamp = max(
            (settings.web_dir / "app.js").stat().st_mtime,
            (settings.web_dir / "style.css").stat().st_mtime,
        )
        build = str(int(stamp))
    except OSError:
        build = "0"
    return HTMLResponse(html.replace("{{BUILD}}", build))
