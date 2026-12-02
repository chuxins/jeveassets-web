"""资产查询 / 汇总 / 导出路由。"""
from __future__ import annotations

import csv
import io
import json
from datetime import datetime
from typing import Any, Iterator

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import current_user, resolve_character_scope
from app.db import get_db
from app.models import User
from app.schemas import AssetRow, Envelope, FacetOut, Meta, SummaryRow
from app.services import assets_query, valuation

router = APIRouter(prefix="/api", tags=["assets"])


def _build_query(
    character_ids: list[int],
    q: str | None,
    category: str | None,
    group: str | None,
    location_id: int | None,
    min_value: float | None,
    max_value: float | None,
    mode: str,
    sort: str,
    order: str,
    filter_tree: dict[str, Any] | None = None,
    tech: list[str] | None = None,
    collapse: bool = True,
    root_id: int | None = None,
) -> assets_query.AssetQuery:
    return assets_query.AssetQuery(
        character_ids=character_ids,
        search=q,
        filter_tree=filter_tree,
        category=category,
        group=group,
        location_id=location_id,
        tech=tech,
        collapse=collapse,
        root_id=root_id,
        min_value=min_value,
        max_value=max_value,
        mode=mode if mode in valuation.PRICE_MODES else valuation.DEFAULT_MODE,
        sort=sort,
        order=order,
    )


def _parse_filter(raw: str | None) -> dict[str, Any] | None:
    """URL 里的 filter 是 JSON 树；解析失败直接 400，不吞掉错误。"""
    if not raw:
        return None
    try:
        tree = json.loads(raw)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=f"filter 不是合法 JSON: {exc}") from exc
    if not isinstance(tree, dict):
        raise HTTPException(status_code=400, detail="filter 必须是对象")
    return tree


@router.get("/assets", response_model=Envelope[list[AssetRow]])
def list_assets(
    character_id: int | None = Query(default=None, description="限定某个角色/公司"),
    q: str | None = Query(default=None, description="全列搜索"),
    filter: str | None = Query(default=None, description="筛选树 JSON（字段白名单见 /api/schema/filters/assets）"),
    category: str | None = None,
    group: str | None = None,
    tech: list[str] | None = Query(
        default=None,
        description="装备档次，可重复：tech=Faction&tech=Deadspace&tech=Officer。"
        "势力/死亡空间/官员就是玩家说的高价值装备",
    ),
    location_id: int | None = None,
    min_value: float | None = None,
    max_value: float | None = None,
    mode: str = valuation.DEFAULT_MODE,
    sort: str = "value",
    order: str = "desc",
    collapse: bool = Query(default=True, description="true 只返回顶层（舰船/容器），子项折叠成摘要"),
    root_id: int | None = Query(default=None, description="展开某艘船/某个容器：只返回它的子项"),
    page: int = 1,
    page_size: int = 50,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Envelope[list[AssetRow]]:
    characters = resolve_character_scope(db, user, character_id)
    ids = [c.id for c in characters]
    # 分页参数宽容处理：前端算错了就给一个合法值，而不是甩 422 白屏
    page = max(1, int(page or 1))
    page_size = min(500, max(1, int(page_size or 50)))
    query = _build_query(
        ids, q, category, group, location_id, min_value, max_value, mode, sort, order,
        _parse_filter(filter), tech, collapse, root_id,
    )
    total = assets_query.count_assets(db, query) if ids else 0
    rows = assets_query.fetch_assets(db, query, page, page_size) if ids else []
    return Envelope[list[AssetRow]](
        data=[AssetRow(**row) for row in rows],
        meta=Meta(total=total, page=page, page_size=page_size, generated_at=datetime.utcnow()),
    )


@router.patch("/assets/{asset_id}")
def update_asset(
    asset_id: int,
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """改一条资产的标签 / 自定义名。

    用数据库主键定位——`item_id` 在不同角色之间会重复，光靠它对不上唯一一行。
    只允许改这两列：其余字段要么来自 ESI（改了会被覆盖），要么是计算出来的。
    """
    from app.models import Asset, Character

    asset = db.get(Asset, asset_id)
    if asset is None:
        raise HTTPException(status_code=404, detail="资产不存在")
    owner = db.get(Character, asset.character_id)
    if owner is None or owner.user_id != user.id:
        raise HTTPException(status_code=403, detail="资产不属于当前用户")

    changed: dict[str, Any] = {}
    if "tags" in payload:
        raw = payload["tags"]
        if raw is None:
            asset.tags = None
        else:
            # 统一成「逗号分隔、去空白、去空项、去重、保序」
            parts: list[str] = []
            for item in str(raw).replace("，", ",").split(","):
                tag = item.strip()
                if tag and tag not in parts:
                    parts.append(tag)
            if any(len(t) > 32 for t in parts):
                raise HTTPException(status_code=400, detail="单个标签最长 32 字")
            if len(parts) > 20:
                raise HTTPException(status_code=400, detail="最多 20 个标签")
            asset.tags = ",".join(parts) if parts else None
        changed["tags"] = asset.tags

    if "name_custom" in payload:
        raw = payload["name_custom"]
        name = None if raw is None else str(raw).strip()
        if name and len(name) > 120:
            raise HTTPException(status_code=400, detail="自定义名最长 120 字")
        asset.name_custom = name or None
        changed["name_custom"] = asset.name_custom

    if not changed:
        raise HTTPException(status_code=400, detail="没有可更新的字段（tags / name_custom）")

    db.commit()
    return {
        "data": {
            "asset_id": asset.id,
            "item_id": asset.item_id,
            "tags": asset.tags,
            "name_custom": asset.name_custom,
        }
    }


@router.post("/assets/tags")
def bulk_tag(
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """批量打标签。

    `mode=add` 追加（保留原有标签），`mode=replace` 覆盖。
    批量操作最容易手滑，所以返回实际改了多少行，前端好回显。
    """
    from sqlalchemy import select

    from app.models import Asset, Character

    ids = payload.get("asset_ids") or []
    if not isinstance(ids, list) or not ids:
        raise HTTPException(status_code=400, detail="asset_ids 不能为空")
    ids = [int(x) for x in ids][:500]

    tags_raw = payload.get("tags") or ""
    parts: list[str] = []
    for item in str(tags_raw).replace("，", ",").split(","):
        tag = item.strip()
        if tag and tag not in parts:
            parts.append(tag)
    if not parts:
        raise HTTPException(status_code=400, detail="tags 不能为空")

    mode = str(payload.get("mode") or "add")
    # 只允许操作本设备能看到的角色——看不见的东西也不该能改
    from app.api.deps import user_characters

    owned = {c.id for c in user_characters(db, user)}

    rows = list(db.scalars(select(Asset).where(Asset.id.in_(ids))))
    touched = 0
    for asset in rows:
        if asset.character_id not in owned:
            continue
        existing = [t for t in (asset.tags or "").split(",") if t]
        merged = existing + [t for t in parts if t not in existing] if mode == "add" else parts
        merged = merged[:20]
        asset.tags = ",".join(merged) if merged else None
        touched += 1
    db.commit()
    return {"data": {"updated": touched, "tags": parts, "mode": mode}}


@router.get("/assets/facets", response_model=Envelope[FacetOut])
def asset_facets(
    character_id: int | None = None,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Envelope[FacetOut]:
    characters = resolve_character_scope(db, user, character_id)
    data = assets_query.facets(db, [c.id for c in characters])
    return Envelope[FacetOut](data=FacetOut(**data))


@router.get("/summary", response_model=Envelope[dict[str, Any]])
def summary(
    by: str = "category",
    character_id: int | None = None,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> Envelope[dict[str, Any]]:
    if by not in ("category", "group", "location", "owner", "tech"):
        by = "category"  # 未知维度不报错，退回默认
    characters = resolve_character_scope(db, user, character_id)
    data = assets_query.summary(db, [c.id for c in characters], by=by, mode=mode)
    return Envelope[dict[str, Any]](data=data)


@router.get("/exports/assets.csv")
def export_assets_csv(
    character_id: int | None = None,
    q: str | None = None,
    filter: str | None = None,
    category: str | None = None,
    group: str | None = None,
    tech: list[str] | None = Query(default=None),
    location_id: int | None = None,
    min_value: float | None = None,
    max_value: float | None = None,
    mode: str = valuation.DEFAULT_MODE,
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> StreamingResponse:
    characters = resolve_character_scope(db, user, character_id)
    query = _build_query(
        [c.id for c in characters],
        q,
        category,
        group,
        location_id,
        min_value,
        max_value,
        mode,
        "value",
        "desc",
        _parse_filter(filter),
        tech,
        False,  # 导出要全部明细，不折叠
    )

    def rows() -> Iterator[str]:
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\r\n")
        writer.writerow([label for _, label in assets_query.EXPORT_COLUMNS])
        yield buffer.getvalue()
        buffer.seek(0)
        buffer.truncate(0)
        for row in assets_query.iter_export_rows(db, query):
            writer.writerow([row.get(key, "") for key, _ in assets_query.EXPORT_COLUMNS])
            yield buffer.getvalue()
            buffer.seek(0)
            buffer.truncate(0)

    filename = f"jeve-assets-{datetime.utcnow():%Y%m%d-%H%M}.csv"
    return StreamingResponse(
        rows(),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )