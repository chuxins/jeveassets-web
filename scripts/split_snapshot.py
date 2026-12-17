"""把 snapshot.py 里的「变动明细 / 分品类对比」拆到 movement.py（一次性脚本）。"""
from __future__ import annotations

import ast
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "app" / "services" / "snapshot.py"
TEXT = SRC.read_text(encoding="utf-8")
LINES = TEXT.split("\n")

MOVE = {
    "_snapshot_moment",
    "_kind_label",
    "_merge_ship_losses",
    "_movement_key",
    "movement_window",
    "movement",
    "category_delta",
}

DECL = re.compile(r"^(?:async )?function\s+([A-Za-z0-9_]+)")


def decl_name(line: str) -> str | None:
    m = re.match(r"^def\s+([A-Za-z0-9_]+)", line)
    return m.group(1) if m else None


def block_start(idx: int) -> int:
    j = idx
    while j > 0:
        prev = LINES[j - 1].strip()
        if not prev:
            break
        if prev.startswith("#") or prev.startswith('"""') or prev.startswith("'''"):
            j -= 1
            continue
        break
    return j


blocks: list[tuple[str, int, int]] = []
i = 0
while i < len(LINES):
    name = decl_name(LINES[i])
    if name:
        start = block_start(i)
        j = i + 1
        while j < len(LINES) and not decl_name(LINES[j]):
            j += 1
        end = block_start(j) if j < len(LINES) else len(LINES)
        blocks.append((name, start, end))
        i = end
    else:
        i += 1

moved: list[str] = []
consumed: set[int] = set()
for name, start, end in blocks:
    if name in MOVE:
        body = LINES[start:end]
        while body and not body[0].strip():
            body.pop(0)
        while body and not body[-1].strip():
            body.pop()
        moved.append("\n".join(body))
        consumed.update(range(start, end))

if len(moved) != len(MOVE):
    raise SystemExit(f"只找到 {len(moved)}/{len(MOVE)} 个函数：{sorted(MOVE)}")

header = '''"""资产变动明细与分品类对比（从 snapshot.py 拆出）。

回答「这几天东西到底变在哪」：按物品聚合数量与价格影响、合并舰船损失、
给出每个物品的变动原因。快照本身的生成/清理仍在 snapshot.py。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Sequence

from sqlalchemy import false, func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.models import AssetSnapshot, AssetSnapshotItem, ItemType, Location
from app.services import killmail as km_service
from app.services import valuation
from app.services.i18n import zh_category

log = logging.getLogger(__name__)

'''

(ROOT / "app" / "services" / "movement.py").write_text(
    header + "\n\n".join(moved) + "\n", encoding="utf-8"
)
print("写入 movement.py:", len(moved), "个函数")

remaining = [line for idx, line in enumerate(LINES) if idx not in consumed]
text = "\n".join(remaining)
text = re.sub(r"\n{4,}", "\n\n\n", text)

# snapshot.py 末尾 re-export，保持 routes 里的 snapshot_service.xxx 调用不变
text += (
    "\n\n# 变动明细拆到 movement.py 了，这里 re-export，保持 `snapshot_service.movement(...)`\n"
    "# 这类既有调用不用改\n"
    "from app.services.movement import (  # noqa: E402,F401\n"
    "    category_delta,\n"
    "    movement,\n"
    "    movement_window,\n"
    ")\n"
)
SRC.write_text(text, encoding="utf-8")
print("snapshot.py 剩余行数:", len(text.splitlines()))
