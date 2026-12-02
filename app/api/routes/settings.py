"""用户设置：目前只存界面偏好（自定义列）。

为什么单独建接口而不是塞进 /api/me：
- `/api/me` 是每次启动都要拉的，塞界面偏好会让它变重；
- 设置是用户自己的，和角色无关，混在角色结构里不合适。
"""
from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.api.deps import current_user
from app.db import get_db
from app.models import User

router = APIRouter(prefix="/api", tags=["settings"])

# 只收这些键。前端将来加内部状态不会漏进库。
ALLOWED_KEYS = {
    "hidden_columns",  # 表格里被隐藏的列 key 列表
    "column_order",  # 自定义列顺序（留口子，暂未用）
}


def _load(user: User) -> dict[str, Any]:
    try:
        data = json.loads(user.settings_json or "{}")
    except ValueError:
        data = {}
    return data if isinstance(data, dict) else {}


@router.get("/settings")
def get_settings(user: User = Depends(current_user)) -> dict[str, Any]:
    return {"data": _load(user)}


@router.patch("/settings")
def patch_settings(
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """浅合并——只覆盖传进来的键，其余保持不变。"""
    current = _load(user)
    for key, value in payload.items():
        if key not in ALLOWED_KEYS:
            continue
        current[key] = value
    user.settings_json = json.dumps(current, ensure_ascii=False)
    db.commit()
    return {"data": current}


@router.put("/settings")
def replace_settings(
    payload: dict[str, Any],
    user: User = Depends(current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """整体替换（reset 用）。"""
    data = {k: v for k, v in payload.items() if k in ALLOWED_KEYS}
    user.settings_json = json.dumps(data, ensure_ascii=False)
    db.commit()
    return {"data": data}