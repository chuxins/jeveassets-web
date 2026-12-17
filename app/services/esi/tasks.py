"""抓取任务清单：对应上游 io/shared/AbstractGetter.TaskType（27 项）。

`default_ttl` 只在 ESI 响应没有 expires 头时兜底——正常路径永远用响应头。
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TaskDef:
    key: str
    label: str
    default_ttl: int  # 秒
    implemented: bool = False


TASK_DEFS: tuple[TaskDef, ...] = (
    TaskDef("assets", "资产", 300, True),
    TaskDef("item_types", "物品类型（SDE）", 86400, True),
    TaskDef("locations", "地点（SDE）", 3600, True),
    TaskDef("names", "ID→名称解析", 3600, True),
    TaskDef("type_names", "物品中文名", 86400, True),
    TaskDef("location_names", "地点中文名", 86400, True),
    TaskDef("snapshot", "每日资产快照", 86400, True),
    TaskDef("account_balance", "账户余额", 300),
    TaskDef("blueprints", "蓝图", 3600),
    TaskDef("contracts", "合同", 1800),
    TaskDef("contract_items", "合同明细", 1800),
    TaskDef("contract_prices", "合同估价", 3600),
    TaskDef("clones", "克隆与植入体", 3600),
    TaskDef("divisions", "部门名称", 86400),
    TaskDef("industry_jobs", "工业作业", 900),
    TaskDef("journal", "钱包流水", 3600),
    TaskDef("wallet", "钱包余额", 300),
    TaskDef("market_orders", "市场订单", 900),
    TaskDef("mining", "采矿记录", 3600),
    TaskDef("public_market_orders", "公开市场订单", 1800),
    TaskDef("owner", "账号信息", 3600),
    TaskDef("faction_warfare", "派系战争", 3600),
    TaskDef("planetary", "行星资产", 1800),
    TaskDef("ship", "当前舰船", 300),
    TaskDef("structures", "建筑", 3600),
    TaskDef("transactions", "钱包交易", 3600),
    TaskDef("skills", "技能", 3600),
    TaskDef("skillqueue", "技能队列", 600),
    TaskDef("manufacturing_prices", "制造成本", 3600),
    TaskDef("loyalty", "忠诚点", 3600),
    TaskDef("npc_standing", "NPC 声望", 3600),
    TaskDef("prices", "市场价格", 3600, True),
)

TASKS: dict[str, TaskDef] = {t.key: t for t in TASK_DEFS}
# 默认链路：先补元数据，再抓资产，最后定价（没有资产就不知道该给谁定价）
DEFAULT_CHAIN: tuple[str, ...] = (
    "item_types",
    "locations",
    "assets",
    "type_names",
    "location_names",
    "prices",
    # 钱包与合同：以前漏在链外，导致「授权了却一直没数据」
    "wallet",
    "journal",
    "market_orders",
    "contracts",
    "snapshot",
)
# 每个角色按这个顺序跑；资产必须先于 names（names 要解析资产里出现的 id）。
# 钱包三件套放在 assets 之后：新角色授权后第一次跑就能把余额/流水/挂单补齐。
# 放在这里而不是 scheduler 里，是为了让 auth（授权后立即补抓）也能引用，
# 同时避免 auth → scheduler → jobs 的循环导入。
CHARACTER_CHAIN: tuple[str, ...] = (
    "assets",
    # 资产一入库就按市场价重估：prices 是全局任务（不需要角色），
    # 作业执行器只会在第一个角色上跑它一次；1 小时内的缓存命中会直接跳过，
    # 所以「添加角色」不会每次都真的去打一遍 Fuzzwork。
    # 不放在这里的话，新角色的资产会先用 SDE 底价顶着，直到调度器下一轮才变市场价。
    "prices",
    "wallet",
    "journal",
    "market_orders",
    "contracts",
    "skills",
    "skillqueue",
    "names",
)

# 不需要角色的全局任务，调度器按 global_task_state 判断是否到期
GLOBAL_TASKS: frozenset[str] = frozenset(
    {"item_types", "locations", "prices", "type_names", "location_names", "snapshot"}
)


def resolve(tasks: list[str] | None) -> list[str]:
    """校验并归一化任务列表；未知任务直接报错，避免静默什么都不做。"""
    if not tasks:
        return list(DEFAULT_CHAIN)
    out: list[str] = []
    for task in tasks:
        key = task.strip().lower()
        if key not in TASKS:
            raise KeyError(f"未知任务: {task}")
        if key not in out:
            out.append(key)
    return out