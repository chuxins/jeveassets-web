"""更新作业：触发抓取、查询状态、SSE 进度。"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import current_user, user_characters
from app.db import get_db
from app.models import User, UpdateJob
from app.schemas import JobOut, UpdateRequest
from app.services import jobs
from app.services.esi import tasks as task_defs

router = APIRouter(prefix="/api", tags=["update"])


@router.get("/update/tasks")
def list_tasks() -> dict:
    return {
        "data": [
            {
                "key": t.key,
                "label": t.label,
                "default_ttl": t.default_ttl,
                "implemented": t.key in jobs.GETTERS,
            }
            for t in task_defs.TASK_DEFS
        ]
    }


@router.post("/update", response_model=JobOut)
def trigger_update(
    payload: UpdateRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> JobOut:
    try:
        wanted = task_defs.resolve(payload.tasks)
    except KeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    characters = user_characters(db, user)
    if payload.character_id is not None:
        characters = [c for c in characters if c.id == payload.character_id]
        if not characters:
            raise HTTPException(status_code=403, detail="角色不属于当前用户")

    # 不带 character_id = 更新所有角色。一个作业内按顺序跑完，
    # 复用同一条连接、也避免多个作业同时打 ESI 错误配额。
    character_ids = [c.id for c in characters]
    handle = jobs.create_job(db, character_ids or None, wanted, user_id=user.id,
                             device_id=getattr(user, "_device_id", None), force=payload.force)
    jobs.start_job(handle.id, character_ids or None, payload.force)
    return JobOut(**handle.to_dict())


def _visible_job(db: Session, user: User, job_id: str) -> UpdateJob:
    row = db.get(UpdateJob, job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    if row.user_id != user.id or row.device_id != getattr(user, "_device_id", None):
        raise HTTPException(status_code=403, detail="作业不属于当前设备")
    ids = set(jobs._row_ids(row))
    if not ids.issubset({c.id for c in user_characters(db, user)}):
        raise HTTPException(status_code=403, detail="作业角色不属于当前设备")
    return row


@router.get("/update/{job_id}", response_model=JobOut)
def job_status(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> JobOut:
    _visible_job(db, user, job_id)
    data = jobs.job_from_db(db, job_id)
    if data is None:
        raise HTTPException(status_code=404, detail="作业不存在")
    return JobOut(**data)


@router.get("/update/{job_id}/events")
def job_events(job_id: str, user: User = Depends(current_user), db: Session = Depends(get_db)) -> StreamingResponse:
    _visible_job(db, user, job_id)
    return StreamingResponse(
        iter(jobs.sse_events(job_id)),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )