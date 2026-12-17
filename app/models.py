"""ORM 模型：对应技术设计文档（docs/design.md）§6。"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Double,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base, utcnow


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(64), default="operator")
    # 账号标识。EVE SSO 的 JWT 里没有邮箱（只有 sub/name/owner/scope），
    # 所以邮箱只能是本地账号层：一个邮箱 = 一套角色视图。
    # 为空 = 邮箱体系上线前的老账号，可见性仍按设备过滤（见 deps.user_characters）。
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, index=True)
    # scrypt 哈希，格式 scrypt$n$r$p$salt_b64$hash_b64。为空 = 还没设密码。
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    settings_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    characters: Mapped[list["Character"]] = relationship(back_populates="user", cascade="all, delete-orphan")


class Character(Base):
    __tablename__ = "characters"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    character_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    name: Mapped[str] = mapped_column(String(128), default="Unknown")
    corporation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    corporation_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    is_corp: Mapped[bool] = mapped_column(Boolean, default=False)
    scopes_json: Mapped[str] = mapped_column(Text, default="[]")
    missing_scopes: Mapped[str] = mapped_column(Text, default="[]")
    refresh_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # AES-GCM 密文
    access_token: Mapped[str | None] = mapped_column(Text, nullable=True)  # AES-GCM 密文
    token_expires: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    invalid: Mapped[bool] = mapped_column(Boolean, default=False)
    # 未分配技能点（技能提取器提取出来还没分配的那部分）。
    # 游戏内「总技能点」= 各技能点数之和 + unallocated_sp，只加前者会少一截
    # （实测 chuxins1：30,205,256 + 3,311,373 = 33,523,887）。
    unallocated_sp: Mapped[int] = mapped_column(Integer, default=0)
    # 这个角色是在哪台设备上授权的。为空 = 设备隔离上线之前加的，等下一次登录认领。
    # 抓取不看这个字段（所有角色都要保持数据新鲜），只有「能不能看见」看它。
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    added_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    user: Mapped[User] = relationship(back_populates="characters")
    tasks: Mapped[list["TaskState"]] = relationship(back_populates="character", cascade="all, delete-orphan")


class TaskState(Base):
    __tablename__ = "task_state"
    __table_args__ = (UniqueConstraint("character_id", "task_type", name="uq_task_char_type"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"), index=True)
    task_type: Mapped[str] = mapped_column(String(32))
    next_update: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="idle")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)

    character: Mapped[Character] = relationship(back_populates="tasks")


class GlobalTaskState(Base):
    """不需要角色的任务（SDE 导入、价格刷新）的缓存状态。

    TaskState 挂在 character 上，而 item_types/locations/prices 是全局任务；
    没有这张表时它们永远命不中缓存，每轮都要重跑一遍 SDE（14 秒起步）。
    """

    __tablename__ = "global_task_state"

    task_type: Mapped[str] = mapped_column(String(32), primary_key=True)
    next_update: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_run: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="idle")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class ItemType(Base):
    __tablename__ = "item_types"

    type_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    # 官方中文名（ESI /universe/types/{id}/?language=zh）。为空表示还没抓过。
    # 存储层保留英文 `name`，展示和搜索优先用这一列。
    name_zh: Mapped[str | None] = mapped_column(String(255), nullable=True)
    # ESI /universe/types/{id} 的 published：False 表示未发布/占位条目。
    # 技能目录按 SDE 全量列，但客户端只显示已发布的，所以要用它过滤（飞船操控学
    # SDE 104 个、客户端 91 个）。None = 还没抓过。
    published: Mapped[bool | None] = mapped_column(Boolean, nullable=True)

    # SDE 的 items.xml 只带组名不带组 id，group_id 只能从 ESI 的 type 端点补
    group_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    group_name_zh: Mapped[str | None] = mapped_column(String(255), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(128))
    category_name: Mapped[str | None] = mapped_column(String(128))
    volume: Mapped[float] = mapped_column(Double, default=0.0)
    packaged_volume: Mapped[float] = mapped_column(Double, default=0.0)
    base_price: Mapped[float] = mapped_column(Double, default=0.0)
    meta_level: Mapped[int] = mapped_column(Integer, default=0)
    tech: Mapped[str | None] = mapped_column(String(16))
    market_group: Mapped[str | None] = mapped_column(String(64))
    portion_size: Mapped[int] = mapped_column(Integer, default=1)


Index("ix_item_types_name", ItemType.name)
Index("ix_item_types_cat", ItemType.category_name)


class Location(Base):
    __tablename__ = "locations"

    location_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    # 官方中文名（ESI /universe/stations|systems|regions/{id}/?language=zh）。
    # 英文原名保留在 name / system_name / region_name，展示层 coalesce。
    name_zh: Mapped[str | None] = mapped_column(String(255), nullable=True)
    system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    system_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    system_name_zh: Mapped[str | None] = mapped_column(String(128), nullable=True)
    region_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    region_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    region_name_zh: Mapped[str | None] = mapped_column(String(128), nullable=True)
    security: Mapped[float | None] = mapped_column(Double, nullable=True)
    kind: Mapped[str] = mapped_column(String(24), default="other")


class Asset(Base):
    __tablename__ = "assets"
    __table_args__ = (UniqueConstraint("character_id", "item_id", name="uq_asset_char_item"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(ForeignKey("characters.id", ondelete="CASCADE"))
    item_id: Mapped[int] = mapped_column(BigInteger)
    type_id: Mapped[int] = mapped_column(BigInteger)
    location_id: Mapped[int] = mapped_column(BigInteger)
    # 这条资产最终落在哪个真实地点（空间站/建筑/星系）。
    # location_type == "item" 时 location_id 是父容器的 item_id，不是合法地点 id，
    # 展示与筛选都要用这一列，否则会冒出一堆 "Unknown #1055..."。
    root_location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    location_flag: Mapped[str | None] = mapped_column(String(64), nullable=True)
    location_type: Mapped[str | None] = mapped_column(String(24), nullable=True)
    quantity: Mapped[int] = mapped_column(BigInteger, default=1)
    is_singleton: Mapped[bool] = mapped_column(Boolean, default=False)
    blueprint_copy: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    root_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    depth: Mapped[int] = mapped_column(Integer, default=0)
    name_custom: Mapped[str | None] = mapped_column(String(255), nullable=True)
    tags: Mapped[str | None] = mapped_column(String(255), nullable=True)


Index("ix_assets_char", Asset.character_id)
Index("ix_assets_type", Asset.type_id)
Index("ix_assets_loc", Asset.location_id)
Index("ix_assets_root", Asset.root_id)
Index("ix_assets_root_loc", Asset.root_location_id)


class Price(Base):
    __tablename__ = "prices"
    __table_args__ = (
        UniqueConstraint("type_id", "source", "location_type", "location_id", "mode", name="uq_price_key"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    type_id: Mapped[int] = mapped_column(BigInteger, index=True)
    source: Mapped[str] = mapped_column(String(16))
    location_type: Mapped[str] = mapped_column(String(16), default="region")
    location_id: Mapped[int] = mapped_column(BigInteger, default=0)
    mode: Mapped[str] = mapped_column(String(24), default="sell_avg")
    price: Mapped[float] = mapped_column(Double, default=0.0)
    # P1a：成交量与订单数（Fuzzwork aggregates 直接给），用于判断价格是否可信
    sell_volume: Mapped[int] = mapped_column(BigInteger, default=0)
    buy_volume: Mapped[int] = mapped_column(BigInteger, default=0)
    sell_orders: Mapped[int] = mapped_column(Integer, default=0)
    buy_orders: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UpdateJob(Base):
    __tablename__ = "update_jobs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), nullable=True
    )
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True)
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    character_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    force: Mapped[bool] = mapped_column(Boolean, default=False)
    tasks_json: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String(16), default="queued")
    log_json: Mapped[str] = mapped_column(Text, default="[]")
    # P1a：作业落库当队列用——重启后靠 heartbeat 判断是「在跑」还是「已死」
    locked_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    origin: Mapped[str] = mapped_column(String(16), default="manual")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AssetSnapshot(Base):
    """每日资产快照：回答「我这个月是赚了还是亏了」。

    按角色 × 天存一份汇总（不是存每一行资产，那样 20 万行乘 365 天撑不住）。
    明细按品类拆进 `by_category_json`，够画堆叠图和看「哪个品类涨得多」。

    **归属是账号（邮箱），不是 `characters` 那一行**：角色被删掉再加回同一个
    EVE 号，历史曲线要能接着画，所以快照留着、只把 `character_id` 解绑（NULL）；
    换到别的邮箱账号才整体清空重来。`esi_character_id` 是跨「删除—重加」
    稳定的身份，`user_id` 用来判断这条快照归谁。
    """

    __tablename__ = "asset_snapshots"
    __table_args__ = (
        UniqueConstraint("character_id", "day", "mode", name="uq_snapshot_char_day_mode"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 归属账号。角色删除后这列还在，快照因此不会跟着消失。
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # 当前绑定的角色行；角色被删时置 NULL，同一个号重新授权时再绑回来。
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), nullable=True, index=True
    )
    # EVE 角色 ID：跨越「同一个号删了又加」保持不变
    esi_character_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    # 日期（UTC 00:00），按天去重；同一天同一估值模式只留一条
    day: Mapped[datetime] = mapped_column(DateTime, index=True)
    mode: Mapped[str] = mapped_column(String(24), default="sell_avg")
    total_value: Mapped[float] = mapped_column(Double, default=0.0)
    # 快照当天的钱包余额。为 NULL 表示那天还没授权钱包（或没抓到），
    # 净值计算时按「等于资产」处理，并在前端标明。
    wallet_balance: Mapped[float | None] = mapped_column(Double, nullable=True)
    total_items: Mapped[int] = mapped_column(Integer, default=0)
    total_quantity: Mapped[int] = mapped_column(BigInteger, default=0)
    total_volume: Mapped[float] = mapped_column(Double, default=0.0)
    # 分品类明细：[{"key": "Ship", "label": "舰船", "value": 1.2e9, "items": 99}, ...]
    by_category_json: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class KillmailLoss(Base):
    """缓存到的舰船损失（KM）：把「船 + 装配」这层信息带进资产变动明细。

    资产快照明细是按「物品 × 地点」聚合的，丢掉了 parent/root 关系，
    所以光看快照无法判断某件装备是不是装在丢失的那条船上。KM 正好给出了
    这条船和它的装配清单（victim.items），用它把装备并进舰船损失行。

    `fitted_json` 只留装配槽位里的物品：[{"type_id": 3041, "quantity": 1, "family": "HiSlot"}]，
    Cargo / Hangar（货舱和机库）不算「装配」，不参与合并。
    """

    __tablename__ = "killmail_losses"
    __table_args__ = (
        UniqueConstraint("killmail_id", name="uq_killmail_id"),
        Index("ix_killmail_char_time", "character_id", "killed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # 本地角色主键（characters.id），比对时直接用，不必再查 ESI id
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    esi_character_id: Mapped[int] = mapped_column(BigInteger)
    killmail_id: Mapped[int] = mapped_column(BigInteger)
    killmail_hash: Mapped[str] = mapped_column(String(64), default="")
    ship_type_id: Mapped[int] = mapped_column(BigInteger, index=True)
    killed_at: Mapped[datetime] = mapped_column(DateTime)
    solar_system_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    total_value: Mapped[float] = mapped_column(Double, default=0.0)
    fitted_json: Mapped[str] = mapped_column(Text, default="[]")
    url: Mapped[str] = mapped_column(String(255), default="")
    fetched_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class AssetSnapshotItem(Base):
    """快照明细：按「角色 × 天 × 估值模式 × 物品 × 地点」聚合的数量与估值。

    汇总表只回答「涨了还是亏了」，回答不了「涨的是哪几件东西」。这张表存的是
    **聚合后的行**（同一 type_id 在同一地点合并），不是每个 item_id 一行——
    20 万行资产按 type 折叠后通常只有几百到几千行，按天存才放得下。

    保留期比汇总短（见 `snapshot.DETAIL_KEEP_DAYS`）：明细可以滚掉，曲线不能。
    `root_location_id` 用 0 表示未知地点，不用 NULL，否则 SQLite 里唯一约束失效。

    和汇总表一样，归属看 `user_id` + `esi_character_id`，`character_id` 只是
    当前绑定的角色行（角色被删时置 NULL），这样「删了再加回同一个号」还能
    回答「这几天东西变了哪些」。
    """

    __tablename__ = "asset_snapshot_items"
    __table_args__ = (
        UniqueConstraint(
            "character_id", "day", "mode", "type_id", "root_location_id",
            name="uq_snapshot_item",
        ),
        Index("ix_snapshot_item_day", "day"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=True, index=True
    )
    character_id: Mapped[int | None] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), nullable=True, index=True
    )
    esi_character_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True, index=True)
    day: Mapped[datetime] = mapped_column(DateTime)
    mode: Mapped[str] = mapped_column(String(24), default="sell_avg")
    type_id: Mapped[int] = mapped_column(BigInteger, index=True)
    root_location_id: Mapped[int] = mapped_column(BigInteger, default=0)
    quantity: Mapped[int] = mapped_column(BigInteger, default=0)
    value: Mapped[float] = mapped_column(Double, default=0.0)


class SavedView(Base):
    """保存的筛选方案：把当前筛选/排序/价格模式存下来，下次一键切回。

    对应上游的「Views」（用户自定义表格视图）。`query_json` 存的是前后端约定的
    查询快照，不含分页——切回来总从第一页开始。
    """

    __tablename__ = "saved_views"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_view_user_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(64))
    query_json: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WalletBalance(Base):
    """钱包余额：一个角色一行，ESI 只给当前值，历史靠快照攒。"""

    __tablename__ = "wallet_balances"

    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), primary_key=True
    )
    balance: Mapped[float] = mapped_column(Double, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class WalletJournal(Base):
    """钱包流水。ESI 一次给 2500 条，只留最近 `JOURNAL_KEEP_DAYS` 天。"""

    __tablename__ = "wallet_journal"
    __table_args__ = (
        UniqueConstraint("character_id", "entry_id", name="uq_journal_char_entry"),
        # 按类型聚合（「这个月中介费交了多少」）会全表扫，加个索引
        Index("ix_journal_ref_type", "ref_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    entry_id: Mapped[int] = mapped_column(BigInteger, index=True)
    date: Mapped[datetime] = mapped_column(DateTime, index=True)
    ref_type: Mapped[str] = mapped_column(String(64), default="")
    amount: Mapped[float] = mapped_column(Double, default=0.0)
    balance: Mapped[float] = mapped_column(Double, default=0.0)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    first_party_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    second_party_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    tax: Mapped[float] = mapped_column(Double, default=0.0)
    tax_receiver_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class UserSession(Base):
    """服务端会话：cookie 里只放一个随机 id，真正的状态在库里。

    为什么不用签名 cookie：那玩意是无状态的，签出去就收不回来。
    换设备登录、手机丢了、cookie 泄露，都只能干等它自己过期。
    这里把状态放库里，才能做到「踢出设备」和「绑定设备」。

    `device_id` 是设备指纹：由 UA hash 加一个长期 device cookie 组成。
    会话绑定它，所以**把 cookie 复制到另一台机器也用不了**——
    那边没有同一个 device cookie。
    """

    __tablename__ = "user_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    device_id: Mapped[str] = mapped_column(String(64), index=True)
    # 给人看的一句话，如 "Chrome / Windows / 上海"
    device_label: Mapped[str] = mapped_column(String(160), default="")
    ip: Mapped[str | None] = mapped_column(String(64), nullable=True)
    user_agent: Mapped[str | None] = mapped_column(String(400), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # 非空 = 已失效（登出、被其他设备踢掉、或单设备模式下被顶替）
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class CharacterSkill(Base):
    """已训练的技能。

    `skill_id` 就是技能书的 type_id，所以名字 / 分组能直接从 `item_types` 拿，
    不用单独维护一张技能名表。
    """

    __tablename__ = "character_skills"
    __table_args__ = (UniqueConstraint("character_id", "skill_id", name="uq_skill_char_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    skill_id: Mapped[int] = mapped_column(BigInteger, index=True)
    # 实际生效等级 vs 已训练等级：技能被剥离（clone / 药水）时两者会不同
    active_level: Mapped[int] = mapped_column(Integer, default=0)
    trained_level: Mapped[int] = mapped_column(Integer, default=0)
    skillpoints: Mapped[int] = mapped_column(BigInteger, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class SkillQueueItem(Base):
    """技能训练队列。

    `queue_position` 是 ESI 给的顺序号，从 0 开始；队列中途会变，
    所以每次抓取都要整段替换而不是增量合并。
    """

    __tablename__ = "skill_queue"
    __table_args__ = (
        UniqueConstraint("character_id", "queue_position", name="uq_queue_char_pos"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    queue_position: Mapped[int] = mapped_column(Integer, default=0)
    skill_id: Mapped[int] = mapped_column(BigInteger, index=True)
    finished_level: Mapped[int] = mapped_column(Integer, default=0)
    start_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finish_date: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    level_start_sp: Mapped[int] = mapped_column(BigInteger, default=0)
    level_end_sp: Mapped[int] = mapped_column(BigInteger, default=0)
    training_start_sp: Mapped[int] = mapped_column(BigInteger, default=0)


class EntityName(Base):
    """角色/公司/NPC 的 id → 名字缓存。

    流水里只有 `first_party_id` / `second_party_id` 这样的数字，不知道是谁转的钱。
    `/universe/names` 一次能解 1000 个，把结果缓存在这里，之后就不用反复查。
    """

    __tablename__ = "entity_names"

    entity_id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(String(255))
    category: Mapped[str | None] = mapped_column(String(32), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class Contract(Base):
    """合同。商人的钱主要在这里进出，资产表看不到。

    状态：outstanding（等接）→ in_progress（已接）→ finished / failed / expired / rejected。
    `for_corporation` 区分个人合同和公司合同。
    """

    __tablename__ = "contracts"
    __table_args__ = (
        UniqueConstraint("character_id", "contract_id", name="uq_contract_char_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    contract_id: Mapped[int] = mapped_column(BigInteger, index=True)
    # item_exchange / auction / courier / loan
    type: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(24), index=True, default="")
    availability: Mapped[str | None] = mapped_column(String(16), nullable=True)
    price: Mapped[float] = mapped_column(Double, default=0.0)
    reward: Mapped[float] = mapped_column(Double, default=0.0)
    collateral: Mapped[float] = mapped_column(Double, default=0.0)
    buyout: Mapped[float] = mapped_column(Double, default=0.0)
    volume: Mapped[float] = mapped_column(Double, default=0.0)
    issuer_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    issuer_corporation_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    assignee_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    acceptor_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    for_corporation: Mapped[bool] = mapped_column(Boolean, default=False)
    date_issued: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    date_expired: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    date_accepted: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    date_completed: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    days_to_complete: Mapped[int] = mapped_column(Integer, default=0)
    start_location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    end_location_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # 物品明细是否已抓过（`/contracts/{id}/items/` 要逐个请求，按需抓）
    items_loaded: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class ContractItem(Base):
    """合同里的物品。`is_included=true` 是卖方放进来的，false 是要求买方提供的。"""

    __tablename__ = "contract_items"
    __table_args__ = (
        UniqueConstraint("character_id", "contract_id", "record_id", name="uq_contract_item"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    contract_id: Mapped[int] = mapped_column(BigInteger, index=True)
    record_id: Mapped[int] = mapped_column(BigInteger)
    type_id: Mapped[int] = mapped_column(BigInteger, index=True)
    quantity: Mapped[int] = mapped_column(BigInteger, default=1)
    is_included: Mapped[bool] = mapped_column(Boolean, default=True)


class MarketOrder(Base):
    """市场挂单（个人）。`is_buy_order` 区分买单/卖单，`escrow` 只在买单里有意义。"""

    __tablename__ = "market_orders"
    __table_args__ = (
        UniqueConstraint("character_id", "order_id", name="uq_order_char_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        ForeignKey("characters.id", ondelete="CASCADE"), index=True
    )
    order_id: Mapped[int] = mapped_column(BigInteger, index=True)
    type_id: Mapped[int] = mapped_column(BigInteger, index=True)
    location_id: Mapped[int] = mapped_column(BigInteger, default=0)
    region_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    price: Mapped[float] = mapped_column(Double, default=0.0)
    volume_total: Mapped[int] = mapped_column(Integer, default=0)
    volume_remain: Mapped[int] = mapped_column(Integer, default=0)
    is_buy_order: Mapped[bool] = mapped_column(Boolean, default=False)
    issued: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    duration: Mapped[int] = mapped_column(Integer, default=0)
    min_volume: Mapped[int] = mapped_column(Integer, default=1)
    order_range: Mapped[str | None] = mapped_column(String(16), nullable=True)
    escrow: Mapped[float] = mapped_column(Double, default=0.0)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
