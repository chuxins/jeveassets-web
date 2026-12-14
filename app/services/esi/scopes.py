"""ESI scope 定义：对应上游 io/esi/EsiScopes.java（30 项，按 CHARACTER/CORPORATION/PUBLIC 分组）。

`forced=True` 表示公司级数据的硬前置（EVE 要求先拿 roles 才能读公司资产/钱包/工业）。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ScopeGroup(str, Enum):
    CHARACTER = "character"
    CORPORATION = "corporation"
    PUBLIC = "public"


@dataclass(frozen=True)
class Scope:
    scope: str
    label: str
    group: ScopeGroup
    forced: bool = False
    task: str | None = None  # 该 scope 支撑的抓取任务


SCOPES: tuple[Scope, ...] = (
    # --- 角色 ---
    Scope("esi-assets.read_assets.v1", "资产", ScopeGroup.CHARACTER, task="assets"),
    Scope("esi-clones.read_clones.v1", "克隆", ScopeGroup.CHARACTER, task="clones"),
    Scope("esi-clones.read_implants.v1", "植入体", ScopeGroup.CHARACTER, task="clones"),
    Scope("esi-wallet.read_character_wallet.v1", "钱包余额与流水", ScopeGroup.CHARACTER, task="journal"),
    Scope("esi-industry.read_character_jobs.v1", "工业作业", ScopeGroup.CHARACTER, task="industry_jobs"),
    Scope("esi-markets.read_character_orders.v1", "市场订单", ScopeGroup.CHARACTER, task="market_orders"),
    Scope("esi-characters.read_blueprints.v1", "蓝图", ScopeGroup.CHARACTER, task="blueprints"),
    Scope("esi-contracts.read_character_contracts.v1", "合同", ScopeGroup.CHARACTER, task="contracts"),
    Scope("esi-universe.read_structures.v1", "建筑信息", ScopeGroup.CHARACTER, task="structures"),
    Scope("esi-markets.structure_markets.v1", "建筑市场订单", ScopeGroup.CHARACTER, task="structures"),
    Scope("esi-location.read_ship_type.v1", "当前舰船", ScopeGroup.CHARACTER, task="ship"),
    Scope("esi-location.read_location.v1", "当前位置", ScopeGroup.CHARACTER, task="ship"),
    Scope("esi-ui.open_window.v1", "打开游戏窗口", ScopeGroup.CHARACTER),
    Scope("esi-planets.manage_planets.v1", "行星开发", ScopeGroup.CHARACTER, task="planetary"),
    Scope("esi-ui.write_waypoint.v1", "设置自动导航", ScopeGroup.CHARACTER),
    Scope("esi-skills.read_skills.v1", "技能", ScopeGroup.CHARACTER, task="skills"),
    # 技能队列是独立 scope：只授权 read_skills 拿不到 /skillqueue/，
    # 少了它「正在训练什么、几点练完」永远是空的。
    Scope("esi-skills.read_skillqueue.v1", "技能队列", ScopeGroup.CHARACTER, task="skillqueue"),
    Scope("esi-characters.read_loyalty.v1", "忠诚点", ScopeGroup.CHARACTER, task="loyalty"),
    Scope("esi-characters.read_standings.v1", "NPC 声望", ScopeGroup.CHARACTER, task="npc_standing"),
    Scope("esi-industry.read_character_mining.v1", "采矿", ScopeGroup.CHARACTER, task="mining"),
    # --- 公司（roles 为强制前置）---
    Scope("esi-characters.read_corporation_roles.v1", "公司角色", ScopeGroup.CORPORATION, forced=True),
    Scope("esi-assets.read_corporation_assets.v1", "公司资产", ScopeGroup.CORPORATION, task="assets"),
    Scope("esi-wallet.read_corporation_wallets.v1", "公司钱包", ScopeGroup.CORPORATION, task="journal"),
    Scope("esi-industry.read_corporation_jobs.v1", "公司工业", ScopeGroup.CORPORATION, task="industry_jobs"),
    Scope("esi-markets.read_corporation_orders.v1", "公司订单", ScopeGroup.CORPORATION, task="market_orders"),
    Scope("esi-corporations.read_blueprints.v1", "公司蓝图", ScopeGroup.CORPORATION, task="blueprints"),
    Scope("esi-contracts.read_corporation_contracts.v1", "公司合同", ScopeGroup.CORPORATION, task="contracts"),
    Scope("esi-corporations.read_divisions.v1", "公司部门名", ScopeGroup.CORPORATION, task="divisions"),
    Scope("esi-corporations.read_standings.v1", "公司声望", ScopeGroup.CORPORATION, task="npc_standing"),
    Scope("esi-industry.read_corporation_mining.v1", "公司采矿", ScopeGroup.CORPORATION, task="mining"),
    # --- 公开 ---
    Scope("", "公开数据（名称解析）", ScopeGroup.PUBLIC, task="names"),
)

BY_SCOPE: dict[str, Scope] = {s.scope: s for s in SCOPES if s.scope}

# 只读资产链路的最小 scope 集（P0 默认）
MINIMAL_SCOPES: tuple[str, ...] = (
    "esi-assets.read_assets.v1",
    "esi-universe.read_structures.v1",
)

CORP_REQUIRED = "esi-characters.read_corporation_roles.v1"


def label_of(scope: str) -> str:
    scope_def = BY_SCOPE.get(scope)
    return scope_def.label if scope_def else scope


def missing_for_corp(granted: list[str] | set[str]) -> list[str]:
    """公司数据的前置检查：缺 roles 就一个公司接口都调不通。"""
    granted = set(granted)
    missing = []
    if CORP_REQUIRED not in granted:
        missing.append(CORP_REQUIRED)
    return missing


def group_scopes(scopes: list[str]) -> dict[str, list[dict[str, str]]]:
    out: dict[str, list[dict[str, str]]] = {g.value: [] for g in ScopeGroup}
    for scope in scopes:
        scope_def = BY_SCOPE.get(scope)
        group = scope_def.group.value if scope_def else ScopeGroup.PUBLIC.value
        out.setdefault(group, []).append({"scope": scope, "label": label_of(scope)})
    return out