"""AI 洞察：把资产数据压成一小段事实，再让模型写成结论。

设计原则（这几条决定了实现的形状）：

1. **模型只看我们算好的数字**。总估值、品类构成、变动 Top、价格质量都由 SQL 算好，
   提示词里给的是成品事实——不让模型自己去「估」资产，避免一本正经地编。
2. **上下文有上限**。整库几万行不能塞进提示词；这里只提炼聚合结果，并硬截断
   （`AI_CONTEXT_LIMIT`）。
3. **没配就当没有**。`AI_BASE_URL/KEY/MODEL` 任一为空 → 接口 503、界面不显示面板，
   不影响任何既有功能。
4. **失败要说得清**。上游超时/报错原样归类成 `AiError`，路由层转 502 并带上简短原因，
   而不是让前端干等。
"""
from __future__ import annotations

import logging
import time
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Asset, Character, ItemType
from app.services import assets_query, snapshot as snapshot_service, valuation

log = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "你是 EVE Online 资产分析助手。规则：\n"
    "1) 只能使用用户提供的数据，不要编造数字、物品名或事件；数据里没有就说「数据里没有」。\n"
    "2) 用简体中文，先给结论，再给 3-6 条要点，必要时用短列表。\n"
    "3) 金额用 ISK，超过 1 亿自动换成「X.XX 亿」，超过 1 万亿用「X.XX 万亿」。\n"
    "4) 不做投资建议，不做道德评价，只解释数据。\n"
    "5) 全文控制在 400 字以内。"
)


class AiError(RuntimeError):
    """上游模型调用失败（超时、HTTP 错误、返回空）。"""


def _isk(value: float) -> str:
    value = float(value or 0.0)
    if abs(value) >= 1e12:
        return f"{value / 1e12:,.2f} 万亿"
    if abs(value) >= 1e8:
        return f"{value / 1e8:,.2f} 亿"
    if abs(value) >= 1e4:
        return f"{value / 1e4:,.2f} 万"
    return f"{value:,.0f}"


def build_context(db: Session, character_ids: list[int], mode: str) -> dict[str, Any]:
    """把「当前范围」的资产提炼成事实清单（全部来自 SQL，不含推测）。"""
    if not character_ids:
        return {"scope": "无可见角色", "facts": []}

    unit = assets_query.unit_price_expr(mode)
    src = assets_query.price_source_scalar(mode)
    assets = Asset

    total = float(db.scalar(
        select(func.coalesce(func.sum(assets.quantity * unit), 0.0))
        .select_from(assets).join(ItemType, ItemType.type_id == assets.type_id, isouter=True)
        .where(assets.character_id.in_(character_ids))
    ) or 0.0)
    items = int(db.scalar(
        select(func.count()).select_from(assets).where(assets.character_id.in_(character_ids))
    ) or 0)

    names = {c.id: c.name for c in db.scalars(select(Character).where(Character.id.in_(character_ids)))}
    scope_label = "、".join(names.values()) or "当前角色"

    facts: list[str] = [
        f"统计范围：{scope_label}（{len(character_ids)} 个角色）",
        f"总估值：{_isk(total)} ISK，共 {items} 行资产",
    ]

    # 品类构成 Top5
    by_cat = db.execute(
        select(ItemType.category_name, func.sum(assets.quantity * unit).label("v"))
        .select_from(assets).join(ItemType, ItemType.type_id == assets.type_id, isouter=True)
        .where(assets.character_id.in_(character_ids))
        .group_by(ItemType.category_name)
        .order_by(func.sum(assets.quantity * unit).desc())
        .limit(5)
    ).all()
    if by_cat:
        parts = [f"{cat or '未分类'} {_isk(float(v or 0))}（{float(v or 0) / total * 100:.1f}%）"
                 for cat, v in by_cat if total]
        facts.append("品类构成 Top5：" + "；".join(parts))

    # 估值最高的 5 件
    top_items = db.execute(
        select(
            func.coalesce(ItemType.name_zh, ItemType.name),
            assets.quantity,
            (assets.quantity * unit).label("v"),
            src.label("source"),
        )
        .select_from(assets).join(ItemType, ItemType.type_id == assets.type_id, isouter=True)
        .where(assets.character_id.in_(character_ids))
        .order_by((assets.quantity * unit).desc())
        .limit(5)
    ).all()
    if top_items:
        facts.append("单件估值 Top5：" + "；".join(
            f"{str(n)[:20]}×{q} 约 {_isk(float(v or 0))}" for n, q, v, _ in top_items
        ))

    # 价格质量：多少估值来自 SDE 兜底 / 无市价
    quality = db.execute(
        select(src.label("source"), func.sum(assets.quantity * unit).label("v"))
        .select_from(assets).join(ItemType, ItemType.type_id == assets.type_id, isouter=True)
        .where(assets.character_id.in_(character_ids))
        .group_by(src)
    ).all()
    if quality:
        weak = sum(float(v or 0) for s, v in quality if (s or "") in ("sde", "base", "no_market"))
        facts.append(
            "估值来源：" + "；".join(
                f"{s or 'none'} {_isk(float(v or 0))}" for s, v in quality
            ) + f"。其中底价/无市价占 {weak / total * 100:.1f}%"
            if total else "估值来源：无"
        )

    # 与上次相比的变动 Top5
    try:
        movement = snapshot_service.movement(db, character_ids, mode=mode, limit=5, with_killmails=False)
        if movement.get("detail_available"):
            facts.append(
                f"较上次（{movement['since']} → {movement['until']}）资产变动 "
                f"{_isk(movement['totals']['delta'])}，"
                f"数量影响 {_isk(movement['totals']['quantity_effect'])}、"
                f"价格影响 {_isk(movement['totals']['price_effect'])}"
            )
            for row in movement["rows"][:5]:
                facts.append(
                    f"  变动项：{row['name'][:20]} {row['quantity_prev']}→{row['quantity_cur']} "
                    f"{_isk(row['delta'])}（{row['kind']}，{row['location'][:16]}）"
                )
        else:
            facts.append(f"较上次：{movement.get('note') or '数据不足'}")
    except Exception as exc:  # noqa: BLE001  变动算不出来不影响其它事实
        log.warning("AI 上下文：变动明细不可用（%s）", exc)

    text = "\n".join(facts)
    limit = max(500, settings.ai_context_limit)
    if len(text) > limit:
        text = text[:limit] + "\n（后略）"
    return {
        "scope": scope_label,
        "mode": mode,
        "facts": facts,
        "text": text,
        "total_value": total,
        "rows": items,
    }


def _chat(messages: list[dict[str, str]]) -> str:
    """调 OpenAI 兼容接口，返回正文。失败统一抛 AiError。"""
    if not settings.ai_configured():
        raise AiError("未配置 AI（AI_BASE_URL / AI_API_KEY / AI_MODEL）")
    url = settings.ai_base_url.rstrip("/") + "/chat/completions"
    payload = {
        "model": settings.ai_model,
        "messages": messages,
        "temperature": 0.2,
        "max_tokens": 900,
    }
    headers = {
        "Authorization": f"Bearer {settings.ai_api_key}",
        "Content-Type": "application/json",
        "User-Agent": "jeve-web/0.2 (+ai)",
    }
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=settings.ai_timeout) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException as exc:
        raise AiError(f"模型响应超时（{settings.ai_timeout:.0f}s）") from exc
    except httpx.HTTPError as exc:
        raise AiError(f"连不上模型服务：{type(exc).__name__}") from exc
    if resp.status_code >= 400:
        detail = resp.text[:160].replace("\n", " ")
        raise AiError(f"模型服务返回 {resp.status_code}：{detail}")
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError) as exc:
        raise AiError("模型返回格式异常") from exc
    if not content or not str(content).strip():
        raise AiError("模型返回空内容")
    log.info("AI 调用完成：%.1fs，%d 字", time.perf_counter() - started, len(str(content)))
    return str(content).strip()


def summarize(db: Session, character_ids: list[int], mode: str) -> dict[str, Any]:
    ctx = build_context(db, character_ids, mode)
    if not ctx["facts"]:
        raise AiError("当前范围没有可分析的数据")
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"下面是 EVE 资产数据（全部由系统算好，请勿改动数字）：\n{ctx['text']}\n\n"
                                    "请写一段洞察：整体状况、钱主要压在哪里、这次变动说明了什么、"
                                    "有哪些数据质量问题需要留意。"},
    ]
    started = time.perf_counter()
    text = _chat(messages)
    return {
        "text": text,
        "model": settings.ai_model,
        "scope": ctx["scope"],
        "mode": mode,
        "took_ms": int((time.perf_counter() - started) * 1000),
        "context_chars": len(ctx["text"]),
    }


def ask(db: Session, question: str, character_ids: list[int], mode: str) -> dict[str, Any]:
    question = (question or "").strip()
    if not question:
        raise AiError("问题不能为空")
    ctx = build_context(db, character_ids, mode)
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"EVE 资产数据（系统算好的事实）：\n{ctx['text']}\n\n"
                                    f"问题：{question[:500]}\n"
                                    "如果数据不足以回答，直接说「数据里没有」，不要猜。"},
    ]
    started = time.perf_counter()
    text = _chat(messages)
    return {
        "text": text,
        "model": settings.ai_model,
        "scope": ctx["scope"],
        "mode": mode,
        "question": question[:500],
        "took_ms": int((time.perf_counter() - started) * 1000),
        "context_chars": len(ctx["text"]),
    }


__all__ = ["AiError", "ask", "build_context", "summarize"]
