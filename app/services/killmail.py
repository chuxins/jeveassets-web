"""舰船损失（KM）：查 zKillboard 拿损失列表，再拉 ESI 明细取「这条船装了哪些东西」。

为什么要这层：资产快照明细按「物品 × 地点」聚合，`parent_id`/`root_id` 这类
「装在哪艘船上」的关系没进快照。船被打爆时，船和它的装配会同时从资产里消失，
明细只能看到「船少了 1 条 + 一堆装备少了各 1 件」，看不出这些装备是同一条船的。
KM 正好给出 `victim.ship_type_id` 和 `victim.items`，用它把装备并回船的损失行。

取数要点：
- zKillboard 不需要授权（`/api/losses/characterID/<id>/`）；
- ESI 明细端点公开（`/killmails/{id}/{hash}/`），hash 由 zKillboard 给；
- 结果落 `killmail_losses` 表缓存，窗口内不重复打网络；
- 网络失败只记日志、返回已有缓存——明细少了 KM 链接，但数字不受影响。
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import utcnow
from app.models import Character, KillmailLoss

log = logging.getLogger(__name__)

ZKILL_URL = "https://zkillboard.com/api/losses/characterID/{cid}/"
ESI_KILLMAIL_URL = "https://esi.evetech.net/latest/killmails/{kid}/{hash}/"
ZKILL_MAIL_URL = "https://zkillboard.com/kill/{kid}/"

# 缓存新鲜度：一小时内的角色不重复抓
CACHE_TTL = timedelta(hours=1)
# 单角色单次最多处理这么多条新损失，防止一次拉爆
MAX_NEW_LOSSES = 40
HTTP_TIMEOUT = 15.0

# ESI 的 flag 是数字，资产侧是 "HiSlot0" 这种字符串；这里只归到「槽位族」
_SLOT_RANGES = (
    (11, 18, "LoSlot"),
    (19, 26, "MedSlot"),
    (27, 34, "HiSlot"),
    (87, 87, "DroneBay"),
    (92, 99, "RigSlot"),
    (125, 128, "SubSystemSlot"),
    (155, 164, "FighterBay"),
)


def fitted_family(flag: int | str | None) -> str | None:
    """KM 的数字 flag → 槽位族；货舱(5)/机库(4) 之类返回 None（不算装配）。"""
    if flag is None:
        return None
    if isinstance(flag, str):
        for _, _, family in _SLOT_RANGES:
            if flag.startswith(family):
                return family
        return None
    try:
        value = int(flag)
    except (TypeError, ValueError):
        return None
    for low, high, family in _SLOT_RANGES:
        if low <= value <= high:
            return family
    return None


def http_json(url: str) -> object:
    """单次 GET → JSON。测试里用 patch 换成假数据。"""
    headers = {"User-Agent": settings.esi_user_agent, "Accept": "application/json"}
    with httpx.Client(timeout=HTTP_TIMEOUT, headers=headers) as client:
        resp = client.get(url)
    if resp.status_code >= 400:
        raise httpx.HTTPStatusError(f"HTTP {resp.status_code}", request=resp.request, response=resp)
    return resp.json()


def parse_zkb(payload: object) -> list[dict]:
    """zKillboard 损失列表 → 结构化条目（时间解析失败的直接跳过）。"""
    if not isinstance(payload, list):
        return []
    out: list[dict] = []
    for row in payload:
        if not isinstance(row, dict):
            continue
        try:
            killed_at = datetime.strptime(str(row["killmail_time"])[:19], "%Y-%m-%dT%H:%M:%S")
            ship_type_id = int(row["victim"]["ship_type_id"])
            killmail_id = int(row["killmail_id"])
        except (KeyError, TypeError, ValueError):
            continue
        zkb = row.get("zkb") or {}
        out.append(
            {
                "killmail_id": killmail_id,
                "hash": str(zkb.get("hash") or ""),
                "killed_at": killed_at,
                "ship_type_id": ship_type_id,
                "solar_system_id": int(row.get("solar_system_id") or 0) or None,
                "total_value": float(zkb.get("totalValue") or 0.0),
            }
        )
    return out


def parse_fitted(detail: object) -> list[dict]:
    """ESI 明细 → 装配清单（只留槽位里的东西，货舱/机库不算）。"""
    if not isinstance(detail, dict):
        return []
    victim = detail.get("victim") or {}
    # 新版 ESI 把 items 放在 victim 里；老包里在顶层，两者都认
    items = victim.get("items") or detail.get("items") or []
    fitted: list[dict] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        family = fitted_family(item.get("flag"))
        if family is None:
            continue
        quantity = int(item.get("quantity_destroyed") or 0) + int(item.get("quantity_dropped") or 0)
        if quantity <= 0:
            continue
        try:
            fitted.append({"type_id": int(item["item_type_id"]), "quantity": quantity, "family": family})
        except (KeyError, TypeError, ValueError):
            continue
    return fitted


def _needs_fetch(db: Session, character_id: int) -> bool:
    newest = db.scalar(
        select(KillmailLoss.fetched_at)
        .where(KillmailLoss.character_id == character_id)
        .order_by(KillmailLoss.fetched_at.desc())
        .limit(1)
    )
    return newest is None or utcnow() - newest > CACHE_TTL


def sync_losses(
    db: Session,
    characters: list[Character],
    since: datetime,
    until: datetime,
) -> int:
    """把窗口内的损失抓进缓存，返回写入条数。任何网络错误都只记日志。"""
    if not settings.killmail_enabled or not characters:
        return 0
    written = 0
    for character in characters:
        if not _needs_fetch(db, character.id):
            continue
        try:
            payload = http_json(ZKILL_URL.format(cid=character.character_id))
            losses = [
                loss for loss in parse_zkb(payload)
                if since <= loss["killed_at"] <= until
            ][:MAX_NEW_LOSSES]
        except Exception as exc:  # noqa: BLE001  取数失败不影响主流程
            log.warning("拉取 %s 的损失列表失败：%s", character.name, exc)
            continue

        known = {
            int(kid) for (kid,) in db.execute(
                select(KillmailLoss.killmail_id).where(
                    KillmailLoss.killmail_id.in_([loss["killmail_id"] for loss in losses] or [0])
                )
            )
        }
        for loss in losses:
            if loss["killmail_id"] in known:
                continue
            fitted: list[dict] = []
            if loss["hash"]:
                try:
                    fitted = parse_fitted(
                        http_json(ESI_KILLMAIL_URL.format(kid=loss["killmail_id"], hash=loss["hash"]))
                    )
                except Exception as exc:  # noqa: BLE001
                    log.warning("拉取 KM %s 明细失败：%s", loss["killmail_id"], exc)
            db.add(
                KillmailLoss(
                    character_id=character.id,
                    esi_character_id=character.character_id,
                    killmail_id=loss["killmail_id"],
                    killmail_hash=loss["hash"],
                    ship_type_id=loss["ship_type_id"],
                    killed_at=loss["killed_at"],
                    solar_system_id=loss["solar_system_id"],
                    total_value=loss["total_value"],
                    fitted_json=json.dumps(fitted, ensure_ascii=False),
                    url=ZKILL_MAIL_URL.format(kid=loss["killmail_id"]),
                    fetched_at=utcnow(),
                )
            )
            written += 1
        try:
            db.commit()
        except Exception as exc:  # noqa: BLE001  唯一约束等并发问题不该拖垮明细
            db.rollback()
            log.warning("写入 KM 缓存失败：%s", exc)
    return written


def losses_in_window(
    db: Session, character_ids: list[int], since: datetime, until: datetime
) -> list[KillmailLoss]:
    if not character_ids:
        return []
    return list(
        db.scalars(
            select(KillmailLoss)
            .where(
                KillmailLoss.character_id.in_(character_ids),
                KillmailLoss.killed_at >= since,
                KillmailLoss.killed_at <= until,
            )
            .order_by(KillmailLoss.killed_at)
        )
    )


__all__ = [
    "ZKILL_MAIL_URL",
    "fitted_family",
    "http_json",
    "losses_in_window",
    "parse_fitted",
    "parse_zkb",
    "sync_losses",
]
