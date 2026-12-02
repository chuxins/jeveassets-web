"""中文化词表。

原则：
- 存储层只存 ESI / SDE 的英文标识（`Ship`、`HiSlot0`、`sell_avg`），保证筛选、API、
  与上游数据互换都不失真；
- 显示层统一走这里拿中文，前端不维护第二套词表；
- 专有名词（地点、星域、市场组）不做硬翻，避免译名歧义。
"""
from __future__ import annotations

import re

# ---------- 品类 ----------
CATEGORY_ZH: dict[str, str] = {
    "Abstract": "抽象道具",
    "Accessories": "饰品",
    "Apparel": "服饰",
    "Asteroid": "小行星",
    "Blueprint": "蓝图",
    "Celestial": "天体",
    "Charge": "弹药",
    "Commodity": "商品",
    "Deployable": "可部署物",
    "Drone": "无人机",
    "Effect": "效果",
    "Entity": "实体",
    "Fighter": "舰载机",
    "Implant": "植入体",
    "Material": "材料",
    "Module": "装备",
    "Orbital": "轨道设施",
    "Personalization": "个性化装饰",
    "Planetary Commodities": "行星材料",
    "Reaction": "反应产物",
    "Ship": "舰船",
    "Skill": "技能书",
    "Sovereignty Structure": "主权设施",
    "Special Edition Assets": "限定收藏品",
    "Structure": "建筑",
    "Subsystem": "子系统",
    "Trade Good": "贸易品",
}

# ---------- 位置标记（location_flag）----------
FLAG_ZH: dict[str, str] = {
    "AssetSafety": "资产保险箱",
    "AutoFit": "自动装配",
    "BoosterBay": "增效剂仓",
    "Cargo": "货舱",
    "CorpseBay": "遗体舱",
    "Deliveries": "待领取",
    "DroneBay": "无人机舱",
    "FighterBay": "舰载机舱",
    "FighterTubes": "舰载机发射管",
    "FleetHangar": "舰队机库",
    "Hangar": "机库",
    "HangarAll": "全部机库",
    "HiddenModifiers": "隐藏改装",
    "HiSlot": "高槽",
    "Implant": "植入体槽",
    "ItemHangar": "物品机库",
    "Locked": "锁定",
    "LoSlot": "低槽",
    "MedSlot": "中槽",
    "OfficeFolder": "办公室文件夹",
    "QuafeBay": "夸菲仓",
    "RigSlot": "改装槽",
    "ServiceSlot": "服务槽",
    "ShipHangar": "舰船机库",
    "Skill": "技能",
    "SubSystemBay": "子系统舱",
    "SubSystemSlot": "子系统槽",
    "Unlocked": "未锁定",
    "Wallet": "钱包",
    "Wardrobe": "衣柜",
    "StructureDeedBay": "建筑产权仓",
    "StructureFuel": "建筑燃料",
    "SpecializedAmmoHold": "专用弹药仓",
    "SpecializedAsteroidHold": "专用矿石仓",
    "SpecializedCommandCenterHold": "专用指挥中心仓",
    "SpecializedFuelBay": "专用燃料舱",
    "SpecializedGasHold": "专用气云仓",
    "SpecializedIceHold": "专用冰矿仓",
    "SpecializedIndustrialShipHold": "专用工业舰仓",
    "SpecializedLargeShipHold": "专用大型舰仓",
    "SpecializedMaterialBay": "专用材料舱",
    "SpecializedMediumShipHold": "专用中型舰仓",
    "SpecializedMineralHold": "专用矿物仓",
    "SpecializedOreHold": "专用矿石舱",
    "SpecializedPlanetaryCommoditiesHold": "专用行星材料仓",
    "SpecializedSalvageHold": "专用打捞仓",
    "SpecializedShipHold": "专用舰船舱",
    "SpecializedSmallShipHold": "专用小型舰仓",
}

# 带序号槽位：HiSlot0..7 / MedSlot0..7 / LoSlot0..7 / RigSlot0..7 / SubSystemSlot0..3 /
#            ServiceSlot0..7 / CorpSAG1..7 / QuantumCoreRoom
_SLOT_RE = re.compile(
    r"^(HiSlot|MedSlot|LoSlot|RigSlot|SubSystemSlot|ServiceSlot)(\d+)$"
)
_CORP_SAG_RE = re.compile(r"^CorpSAG(\d+)$")

# ---------- 价格模式 ----------
PRICE_MODE_ZH: dict[str, str] = {
    "sell_max": "卖价最高",
    "sell_avg": "卖价加权均值",
    "sell_median": "卖价中位",
    "sell_pct": "卖价 5% 分位",
    "buy_max": "买价最高",
    "buy_avg": "买价加权均值",
    "buy_median": "买价中位",
    "buy_pct": "买价 5% 分位",
    "custom": "自定义价",
}

# ---------- 汇总维度 ----------
DIMENSION_ZH: dict[str, str] = {
    "category": "按品类",
    "group": "按组",
    "location": "按地点",
    "owner": "按角色",
}

# ---------- 装备档次（SDE 的 tech 字段，等价于 invMetaGroups）----------
# 玩家口语里的「势力装备」「死亡空间装备」「官员装备」就是这个。
TECH_ZH: dict[str, str] = {
    "Tech I": "T1",
    "Tech II": "T2",
    "Tech III": "T3",
    "Faction": "势力",
    "Deadspace": "死亡空间",
    "Officer": "官员",
    "Storyline": "故事线",
    "Abyssal": "深渊",
    "Premium": "高级",
    "Limited Time": "限时",
    "Aberrant": "变异",
    "Academy": "学院",
}

# 「高价值装备」默认找这几档：势力 / 死亡空间 / 官员
HIGH_VALUE_TECHS: tuple[str, ...] = ("Faction", "Deadspace", "Officer")

# ---------- 授权范围 ----------
SCOPE_ZH: dict[str, str] = {
    "esi-assets.read_assets.v1": "读取个人资产",
    "esi-assets.read_corporation_assets.v1": "读取公司资产",
    "esi-characters.read_blueprints.v1": "读取蓝图",
    "esi-characters.read_contacts.v1": "读取联系人",
    "esi-characters.read_corporation_roles.v1": "读取公司职位",
    "esi-characters.read_fatigue.v1": "读取疲劳值",
    "esi-characters.read_fw_stats.v1": "读取势力战争数据",
    "esi-characters.read_loyalty.v1": "读取忠诚点",
    "esi-characters.read_medals.v1": "读取勋章",
    "esi-characters.read_notifications.v1": "读取通知",
    "esi-characters.read_standings.v1": "读取声望",
    "esi-clones.read_clones.v1": "读取克隆",
    "esi-clones.read_implants.v1": "读取植入体",
    "esi-contracts.read_character_contracts.v1": "读取个人合同",
    "esi-contracts.read_corporation_contracts.v1": "读取公司合同",
    "esi-corporations.read_blueprints.v1": "读取公司蓝图",
    "esi-corporations.read_contacts.v1": "读取公司联系人",
    "esi-corporations.read_container_logs.v1": "读取容器日志",
    "esi-corporations.read_divisions.v1": "读取公司部门",
    "esi-corporations.read_fw_stats.v1": "读取公司势力战争数据",
    "esi-corporations.read_medals.v1": "读取公司勋章",
    "esi-corporations.read_standings.v1": "读取公司声望",
    "esi-corporations.read_starbases.v1": "读取控制塔",
    "esi-corporations.read_structures.v1": "读取公司建筑",
    "esi-industry.read_character_jobs.v1": "读取个人工业任务",
    "esi-industry.read_corporation_jobs.v1": "读取公司工业任务",
    "esi-markets.read_character_orders.v1": "读取个人市场订单",
    "esi-markets.read_corporation_orders.v1": "读取公司市场订单",
    "esi-markets.structure_markets.v1": "读取建筑市场",
    "esi-mining.read_mining.v1": "读取采矿记录",
    "esi-planets.manage_planets.v1": "读取行星殖民地",
    "esi-skills.read_skills.v1": "读取技能",
    "esi-skills.read_skillqueue.v1": "读取技能队列",
    "esi-universe.read_structures.v1": "读取建筑信息",
    "esi-wallet.read_character_wallet.v1": "读取个人钱包",
    "esi-wallet.read_corporation_wallet.v1": "读取公司钱包",
    "publicData": "公开数据",
}


def zh_category(value: str | None) -> str:
    if not value:
        return "未分类"
    return CATEGORY_ZH.get(value, value)


def zh_flag(value: str | None) -> str:
    if not value:
        return ""
    if value in FLAG_ZH:
        return FLAG_ZH[value]
    hit = _SLOT_RE.match(value)
    if hit:
        # 槽位在 UI 上从 1 起数，按玩家习惯 +1
        return f"{FLAG_ZH.get(hit.group(1), hit.group(1))} {int(hit.group(2)) + 1}"
    hit = _CORP_SAG_RE.match(value)
    if hit:
        return f"公司部门 {hit.group(1)}"
    return value


def zh_price_mode(value: str | None) -> str:
    if not value:
        return ""
    return PRICE_MODE_ZH.get(value, value)


def zh_scope(value: str | None) -> str:
    if not value:
        return ""
    return SCOPE_ZH.get(value, value)


def zh_dimension(value: str | None) -> str:
    if not value:
        return ""
    return DIMENSION_ZH.get(value, value)


def zh_tech(value: str | None) -> str:
    """装备档次：Tech II → T2，Faction → 势力。"""
    if not value:
        return ""
    return TECH_ZH.get(value, value)


def zh_security(value: float | None) -> str:
    """安全等级中文分级：高安 ≥0.5，低安 0<sec<0.5，零安 ≤0。"""
    if value is None:
        return "未知"
    if value >= 0.5:
        return "高安"
    if value > 0.0:
        return "低安"
    return "零安"


# ---------- 空间站名拼装 ----------
# EVE 的站名不是固定词条，是「星系 罗马 - Moon 月 - 所有者 站点类型」拼出来的，
# ESI 的 ?language=zh 对这一整串不做翻译。所以只能自己拼：星系有官方中文，
# 所有者和站点类型靠下面两张表。表里没有的保持英文，不至于拼出错名。
CORP_ZH: dict[str, str] = {
    "Amarr Navy": "艾玛海军",
    "Blood Raiders": "血袭者",
    "Caldari Navy": "加达里海军",
    "Chemal Tech": "切玛科技",
    "Emperor Family": "皇室",
    "Gallente Navy": "盖伦特海军",
    "Guristas Pirates": "古斯塔斯海盗",
    "Minmatar Fleet": "米玛塔尔舰队",
    "Perun Clade": "佩伦部族",
    "Poteque Pharmaceuticals": "波特克制药",
    "Royal Khanid Navy": "卡尼迪皇家海军",
    "Sansha's Nation": "萨沙共和国",
    "Serpentis Corporation": "塞壬特斯集团",
    "Sisters of EVE": "伊芙姐妹会",
    "Thukker Mix": "图卡尔联合体",
}

STATION_TYPE_ZH: dict[str, str] = {
    "Academy": "学院",
    "Assembly Plant": "总装厂",
    "Biotech Production": "生物技术生产设施",
    "Factory": "工厂",
    "Logistic Support": "后勤支援站",
    "Logistics Support": "后勤支援站",
    "Marketing": "市场中心",
    "Mining": "采矿站",
    "Refinery": "精炼厂",
    "Research": "研究站",
    "Semiosis Theater": "符号学剧场",
    "Storage": "仓储站",
    "Testing Facilities": "测试设施",
    "Trade Hub": "贸易枢纽",
    "Warehouse": "仓库",
}


def zh_station_name(
    station_name: str | None,
    system_en: str | None,
    system_zh: str | None,
    corp_en: str | None,
) -> str:
    """把英文站名拼成中文站名。

    `Jita IV - Moon 4 - Caldari Navy Assembly Plant`
    → `吉他 IV - Moon 4 - 加达里海军 总装厂`

    做法：切掉开头的星系名（用它的长度，不猜正则），后半段依次替换所有者和站点类型。
    星系没有中文（如 `1DH-SX` 这类代号）就沿用英文，结果仍是可读的。
    """
    if not station_name:
        return ""
    base = (system_zh or system_en or "").strip()
    rest = station_name
    if system_en and station_name.startswith(system_en):
        rest = station_name[len(system_en) :]

    if corp_en:
        corp_zh = CORP_ZH.get(corp_en)
        if corp_zh and corp_en in rest:
            rest = rest.replace(corp_en, corp_zh, 1)

    # 长的先匹配，避免 "Logistics Support" 被 "Support" 之类的短词抢走
    for en, zh in sorted(STATION_TYPE_ZH.items(), key=lambda kv: -len(kv[0])):
        if rest.endswith(en):
            rest = rest[: -len(en)] + zh
            break

    return (base + rest).strip()
