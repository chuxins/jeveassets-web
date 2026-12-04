"""价格与调度：看价格健康度、手动触一次刷新、观察调度器状态。"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db import get_db
from app.models import User
from app.services import jobs
from app.services.price.refresh import price_status as read_price_status
from app.services.scheduler import scheduler

router = APIRouter(prefix="/api", tags=["prices"])


@router.get("/prices/status")
def price_status(_: User = Depends(current_user), db: Session = Depends(get_db)) -> dict[str, Any]:
    return {"data": read_price_status(db)}


@router.post("/prices/refresh")
def price_refresh_now(
    force: bool = Query(default=False, description="忽略 TTL，立刻重抓"),
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """建一个只含 prices 的作业；真正的抓取在后台线程里跑，进度走 SSE。"""
    handle = jobs.create_job(db, None, ["prices"], origin="manual", user_id=user.id,
                             device_id=getattr(user, "_device_id", None), force=force)
    jobs.start_job(handle.id, None, force=force)
    return {"data": {"job_id": handle.id, "status": handle.status}}


@router.get("/scheduler/status")
def scheduler_status(_: User = Depends(current_user)) -> dict[str, Any]:
    return {"data": scheduler.status()}


@router.post("/scheduler/tick")
def scheduler_tick_now(_: User = Depends(current_user)) -> dict[str, Any]:
    """手动催一次调度扫描（调试用；正常情况由循环自己走）。"""
    started = scheduler.tick()
    return {"data": {"started": started, "status": scheduler.status()}}