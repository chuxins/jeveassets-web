"""AI 洞察接口：生成资产摘要、回答关于资产的问题。

没配置（`AI_BASE_URL/KEY/MODEL` 任一为空）时一律 503，前端据此不显示面板；
模型调用失败 → 502，并把「超时/连不上/返回异常」的原因原样带出来。
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.core.config import settings
from app.db import get_db
from app.models import User
from app.services import ai as ai_service
from app.services import valuation

router = APIRouter(prefix="/api/ai", tags=["ai"])


class SummaryRequest(BaseModel):
    character_id: int | None = None
    mode: str = valuation.DEFAULT_MODE


class AskRequest(SummaryRequest):
    question: str = Field(min_length=1, max_length=500)


def _scope(db: Session, user: User, character_id: int | None, mode: str) -> tuple[list[int], str]:
    if not settings.ai_configured():
        raise HTTPException(
            status_code=503,
            detail="AI 未配置：请设置 AI_BASE_URL / AI_API_KEY / AI_MODEL",
        )
    characters = resolve_character_scope(db, user, character_id)
    if mode not in valuation.PRICE_MODES:
        mode = valuation.DEFAULT_MODE
    return [c.id for c in characters], mode


@router.get("/status")
def ai_status(_: User = Depends(current_user)) -> dict[str, Any]:
    return {
        "data": {
            "enabled": settings.ai_configured(),
            "model": settings.ai_model if settings.ai_configured() else "",
        }
    }


@router.post("/summary")
def ai_summary(
    payload: SummaryRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """生成一段资产洞察（结论 + 要点）。"""
    ids, mode = _scope(db, user, payload.character_id, payload.mode)
    try:
        result = ai_service.summarize(db, ids, mode)
    except ai_service.AiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": result}


@router.post("/ask")
def ai_ask(
    payload: AskRequest,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """就当前资产范围提问。"""
    ids, mode = _scope(db, user, payload.character_id, payload.mode)
    try:
        result = ai_service.ask(db, payload.question, ids, mode)
    except ai_service.AiError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    return {"data": result}
