"""Mock 数据：没有 EVE 账号也能把 P0 全链路跑通（授权 → 抓取 → 估值 → 表格 → 导出）。

生成的是**真实 SDE 物品**（名称/体积/基础价来自 items.xml），只是数量和地点是造出来的，
所以表格、估值、排序、CSV 都能验证到真实代码路径。
"""
from __future__ import annotations

import logging
import random
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Asset, Character, ItemType, Location, Price, TaskState, User
from app.security import encrypt_str
from app.services.upsert import upsert

log = logging.getLogger(__name__)

DEMO_CHAR_ID = 2112000001
DEMO_CORP_ID = 98765432

JITA_4_4 = 60003760
AMARR_8 = 60008494
PERIMETER_STRUCTURE = 1022167642182
JITA_SYSTEM = 30000142

TARGET_CATEGORIES = ("Ship", "Module", "Material", "Drone", "Charge", "Implant", "Fighter")


def _free_demo_character_id(db: Session, user: User) -> int:
    """给某个账号挑一个没被占用的演示角色 ID。

    主演示号固定用 `DEMO_CHAR_ID`（保持老数据兼容）；它已经被别的账号占掉时，
    按 user.id 派生一个，冲突就往后顺延。
    """
    if db.scalar(select(Character).where(Character.character_id == DEMO_CHAR_ID)) is None:
        return DEMO_CHAR_ID
    cid = DEMO_CHAR_ID + 100_000 + int(user.id or 0)
    while db.scalar(select(Character).where(Character.character_id == cid)) is not None:
        cid += 1
    return cid


def _ensure_locations(db: Session) -> list[Location]:
    presets = [
        (JITA_4_4, "Jita IV - Moon 4 - Caldari Navy Assembly Plant", 30000142, "Jita", 10000002, "The Forge", 0.946, "station"),
        (AMARR_8, "Amarr VIII (Oris) - Emperor Family Academy", 30002187, "Amarr", 10000043, "Domain", 0.859, "station"),
        (PERIMETER_STRUCTURE, "Perimeter - Tranquility Trading Tower", 30000144, "Perimeter", 10000002, "The Forge", 0.545, "structure"),
        (JITA_SYSTEM, "Jita", 30000142, "Jita", 10000002, "The Forge", 0.946, "system"),
    ]
    out: list[Location] = []
    for lid, name, sid, sname, rid, rname, sec, kind in presets:
        loc = db.get(Location, lid)
        if loc is None:
            loc = Location(
                location_id=lid,
                name=name,
                system_id=sid,
                system_name=sname,
                region_id=rid,
                region_name=rname,
                security=sec,
                kind=kind,
            )
            db.add(loc)
        out.append(loc)
    db.flush()
    return out


def _pick_types(db: Session, limit: int) -> list[ItemType]:
    stmt = (
        select(ItemType)
        .where(ItemType.category_name.in_(TARGET_CATEGORIES), ItemType.base_price > 0)
        .order_by(func.random())
        .limit(limit)
    )
    types = list(db.execute(stmt).scalars())
    if types:
        return types
    # SDE 没导入时的兜底：只造几个占位类型，保证接口可跑
    log.warning("SDE 未导入，使用占位物品类型")
    fallback = []
    for type_id, name, price in ((34, "Tritanium", 4.2), (35, "Pyerite", 7.8), (587, "Rifter", 420000.0)):
        item = db.get(ItemType, type_id) or ItemType(type_id=type_id, name=name, base_price=price, volume=2.5)
        db.add(item)
        fallback.append(item)
    db.flush()
    return fallback


def seed(db: Session, force_reset: bool = False, user: User | None = None) -> dict[str, int]:
    """灌演示数据。

    `user` 给定时演示角色挂到这个账号下（邮箱账号登录后点「演示登录」就是这条路）；
    不给则维持老行为：找/建 `display_name="demo"` 的单操作者账号。
    """
    if user is None:
        user = db.scalar(select(User).where(User.display_name == "demo"))
        if user is None:
            user = User(display_name="demo")
            db.add(user)
            db.flush()

    character = db.scalar(select(Character).where(Character.character_id == DEMO_CHAR_ID))
    if character is not None and character.user_id != user.id:
        # 演示角色已经被别的账号占了（多邮箱部署），给这个账号发一个独立角色，
        # character_id 不能重复（有唯一约束）
        character = None
    if character is None:
        character = db.scalar(
            select(Character).where(Character.user_id == user.id).order_by(Character.id).limit(1)
        )
    if character is None:
        new_cid = _free_demo_character_id(db, user)
        character = Character(
            user_id=user.id,
            character_id=new_cid,
            name="Demo Trader",
            corporation_id=DEMO_CORP_ID,
            corporation_name="Demo Logistics",
            is_corp=False,
            scopes_json='["esi-assets.read_assets.v1","esi-universe.read_structures.v1"]',
            refresh_token=encrypt_str("mock-refresh-token"),
            access_token=encrypt_str("mock-access-token"),
            token_expires=utcnow() + timedelta(hours=1),
        )
        db.add(character)
        db.flush()

    if force_reset:
        db.query(Asset).filter(Asset.character_id == character.id).delete()
        db.commit()

    # 演示 token 也要续命：进程跑过一小时后旧 token 会过期，调度器抓取失败
    # 把角色标成 invalid，界面上就会出现「授权失效」——演示数据不该有这种状态。
    character.refresh_token = encrypt_str("mock-refresh-token")
    character.access_token = encrypt_str("mock-access-token")
    character.token_expires = utcnow() + timedelta(hours=1)
    character.invalid = False

    existing = int(db.scalar(select(func.count()).select_from(Asset).where(Asset.character_id == character.id)) or 0)
    if existing:
        _ensure_tasks(db, character)
        db.commit()
        return {
            "assets": existing,
            "character_id": character.id,
            "user_id": user.id,
            "skipped": 1,
        }

    locations = _ensure_locations(db)
    types = _pick_types(db, 90)
    rng = random.Random(20261120)

    rows: list[dict] = []
    item_seq = 190000000000
    station_ids = [JITA_4_4, AMARR_8, PERIMETER_STRUCTURE]

    # 1) 普通堆叠资产
    for item_type in types:
        copies = rng.choice([1, 1, 2, 3])
        for _ in range(copies):
            item_seq += 1
            location_id = rng.choice(station_ids)
            base = float(item_type.base_price or 0.0)
            cat = item_type.category_name or ""
            if cat == "Ship" or cat.startswith("Implant") or cat == "Fighter":
                # 舰船、植入体、舰载机都是唯一件，不会成堆
                quantity = 1
            elif base >= 1e6 or cat == "Module":
                # 装备（尤其死星改装件）现实里就几件，堆 12 万个会把估值放大到失真
                quantity = rng.choice([1, 1, 2, 5])
            elif cat == "Drone":
                quantity = rng.choice([10, 50, 200, 500])
            elif cat == "Charge":
                # 弹药本来就是成万发的
                quantity = rng.choice([100, 1000, 5000, 10000])
            elif cat == "Material":
                quantity = rng.choice([1000, 5000, 50000, 120000])
            else:
                quantity = rng.choice([1, 5, 20, 100])
            rows.append(
                {
                    "character_id": character.id,
                    "item_id": item_seq,
                    "type_id": item_type.type_id,
                    "location_id": location_id,
                    "location_flag": rng.choice(["Hangar", "Hangar", "Cargo", "Deliveries"]),
                    "location_type": "station" if location_id != PERIMETER_STRUCTURE else "item",
                    "quantity": quantity,
                    "is_singleton": item_type.category_name == "Ship",
                    "blueprint_copy": False,
                    "parent_id": None,
                    "root_id": item_seq,
                    "depth": 0,
                }
            )

    # 2) 一个装配好的船（容器 + 子件），验证 flatten/parent/root/depth
    ship_types = [t for t in types if t.category_name == "Ship"]
    module_types = [t for t in types if t.category_name == "Module"]
    if ship_types and module_types:
        item_seq += 1
        ship_item = item_seq
        ship = ship_types[0]
        rows.append(
            {
                "character_id": character.id,
                "item_id": ship_item,
                "type_id": ship.type_id,
                "location_id": JITA_4_4,
                "location_flag": "Hangar",
                "location_type": "station",
                "quantity": 1,
                "is_singleton": True,
                "blueprint_copy": False,
                "parent_id": None,
                "root_id": ship_item,
                "depth": 0,
            }
        )
        for module in module_types[:6]:
            item_seq += 1
            rows.append(
                {
                    "character_id": character.id,
                    "item_id": item_seq,
                    "type_id": module.type_id,
                    "location_id": JITA_4_4,
                    "location_flag": "HiSlot",
                    "location_type": "item",
                    "quantity": 1,
                    "is_singleton": False,
                    "blueprint_copy": False,
                    "parent_id": ship_item,
                    "root_id": ship_item,
                    "depth": 1,
                }
            )

    # 3) 拆成两条链路写库（SQLite 变量上限）
    for start in range(0, len(rows), 400):
        db.execute(Asset.__table__.insert().values(rows[start : start + 400]))

    # 4) 价格：market 价（±12% 抖动）+ 少量 custom 价
    #    先清掉上一轮插入的同源价格，否则重复 seed 会撞 UNIQUE(type_id, source, location_type, location_id, mode)
    db.query(Price).filter(Price.source.in_(("fuzzwork", "custom"))).delete(synchronize_session=False)
    db.flush()
    price_rows = []
    for item_type in types:
        base = item_type.base_price or 1.0
        market = round(base * rng.uniform(0.88, 1.12), 2)
        price_rows.append(
            {
                "type_id": item_type.type_id,
                "source": "fuzzwork",
                "location_type": "region",
                "location_id": 10000002,
                "mode": "sell_avg",
                "price": market,
                "updated_at": utcnow(),
            }
        )
        if rng.random() < 0.08:
            price_rows.append(
                {
                    "type_id": item_type.type_id,
                    "source": "custom",
                    "location_type": "global",
                    "location_id": 0,
                    "mode": "custom",
                    "price": round(market * 1.5, 2),
                    "updated_at": utcnow(),
                }
            )
    upsert(
        db,
        Price,
        price_rows,
        index_elements=["type_id", "source", "location_type", "location_id", "mode"],
        update_fields=["price", "updated_at"],
    )

    _ensure_tasks(db, character)
    db.commit()
    log.info("Mock: 生成 %s 条资产 / %s 条价格", len(rows), len(price_rows))
    return {
        "assets": len(rows),
        "prices": len(price_rows),
        "character_id": character.id,
        "user_id": user.id,
    }


def _ensure_tasks(db: Session, character: Character) -> None:
    for task in ("assets", "item_types", "locations", "names"):
        state = db.scalar(
            select(TaskState).where(TaskState.character_id == character.id, TaskState.task_type == task)
        )
        if state is None:
            db.add(
                TaskState(
                    character_id=character.id,
                    task_type=task,
                    status="ok",
                    last_run=utcnow(),
                    next_update=utcnow() + timedelta(minutes=5),
                )
            )
    db.flush()


def demo_user(db: Session) -> User:
    user = db.scalar(select(User).where(User.display_name == "demo"))
    if user is None:
        user = User(display_name="demo")
        db.add(user)
        db.commit()
    return user