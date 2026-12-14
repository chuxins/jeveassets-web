"""运行时配置：全部来自环境变量 / .env。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- 基础 ---
    app_name: str = "jeve-web"
    secret_key: str = "dev-only-insecure-key-change-me"
    database_url: str = "sqlite:///./data/jeve.db"
    base_url: str = "http://127.0.0.1:8000"
    cookie_secure: bool = False
    session_cookie: str = "jeve_session"
    session_max_age: int = 60 * 60 * 24 * 14  # 14 天
    # 设备指纹 cookie：比会话活得久，这样重新登录还是同一台设备
    device_cookie: str = "jeve_device"
    device_max_age: int = 60 * 60 * 24 * 365  # 1 年
    # 单设备模式：新设备登录时把该账号的其他会话全部踢掉。
    #
    # **默认关闭**。角色独占已经由「角色绑到授权它的设备」保证了——
    # A 授权 chuxins1 之后 chuxins1 就只属于 A，B 看不到，但 B 的会话还在、
    # 还能继续用它自己那台设备上授权的角色。开着这个开关会让不同角色互相干扰。
    #
    # 只有确实需要「一台设备在线」时才打开。
    single_device: bool = False

    # 会话是否钉死在设备指纹上。
    #
    # 默认**关闭**：早期实现里会话和 device cookie 强绑定，换浏览器、清一次
    # cookie、或者从手机切到电脑，都会被判「会话与本设备不匹配」踢回登录页。
    # 身份边界现在是邮箱账号，设备只用于「设备」面板展示，不再当认证条件。
    # 想要严格模式（cookie 复制到别处即失效）就设 DEVICE_BINDING=1。
    device_binding: bool = False

    # --- 账号与角色隔离 ---
    # auto（默认）：有邮箱的账号按邮箱隔离；没有邮箱的老账号仍按设备隔离。
    # email：一律按邮箱隔离（无邮箱账号视为单一操作者，能看到全部角色）。
    # device：保留老行为，一律按设备隔离。
    scope_mode: str = "auto"
    # 是否允许自助注册邮箱账号（本地单操作者工具默认开；放到公网请关掉）
    allow_signup: bool = True
    # 首次注册时接管「唯一一个没有邮箱的老账号」，否则升级上来的角色会看不见
    claim_legacy_on_signup: bool = True
    password_min_len: int = 8
    # 同一邮箱/IP 的登录失败阈值与窗口（秒），防暴力猜密码
    login_fail_limit: int = 10
    login_fail_window: int = 300

    # --- ESI ---
    esi_client_id: str = ""
    esi_client_secret: str = ""
    esi_callback_url: str = "http://127.0.0.1:8000/auth/callback"
    esi_compatibility_date: str = ""
    esi_scopes: str = "esi-assets.read_assets.v1"
    esi_token_url: str = "https://login.eveonline.com/v2/oauth/token"
    esi_authorize_url: str = "https://login.eveonline.com/v2/oauth/authorize"
    esi_base_url: str = "https://esi.evetech.net/latest"
    esi_user_agent: str = "jeve-web/0.1 (+https://github.com/GoldenGnu/jeveassets fork)"

    # --- 开发 ---
    mock_mode: bool = True
    sde_dir: str = ""

    # --- 调度 ---
    scheduler_enabled: bool = True
    scheduler_interval: int = 60  # 秒，多久扫一次到期任务
    # 自动跑的任务白名单。注意：CHARACTER_CHAIN / DEFAULT_CHAIN 里写了但这里没列的任务
    # 会被调度器直接跳过（`_due_character` 先查这个白名单），加到链里不等于会跑。
    # 注意 skills / skillqueue：它们每小时都在变（正在训练），漏掉就会出现
    # 「站点显示 2,901 万，游戏里已经 2,944 万」这种陈旧数据。
    auto_tasks: str = (
        "item_types,locations,assets,type_names,location_names,prices,"
        "wallet,journal,market_orders,contracts,skills,skillqueue,snapshot"
    )
    # 调度启动作业后，隔多久再允许下一轮（防止小 TTL 任务把线程池填满）
    scheduler_cooldown: int = 30

    # --- AI 洞察 ---
    # OpenAI 兼容接口；留空 = 关闭（界面不显示 AI 面板，接口回 503）
    ai_base_url: str = ""
    ai_api_key: str = ""
    ai_model: str = ""
    ai_timeout: float = 60.0
    # 单次请求最多带多少字的上下文，防止把整库数据塞进提示词
    ai_context_limit: int = 6000

    # --- 估值口径 ---
    # 这些品类/档次不用 SDE 底价兜底：没有市价就直接记「无市价」（按 0 计）。
    # 理由：它们的 SDE base_price 是理论值或早已失真，而公开市场根本取不到价——
    # 兜底会把估值抬到离谱的程度（实例：蓝图底价合计 9.44 万亿，
    # 某角色 89% 的估值来自 3 张无市价蓝图）。
    no_fallback_categories: str = (
        "Blueprint,SKINs,Apparel,Accessories,Personalization,Special Edition Assets,"
        "Placeables,Lights,Celestial,Entity,Starbase,Structure,Structure Module,"
        "Infrastructure Upgrades,Sovereignty Structures,Reaction,Ancient Relics,"
        "Decryptors,Expert Systems,Colony Resources,Planetary Resources,"
        "Planetary Commodities,Orbitals,Abstract,Owner,Station,WorldSpace"
    )
    # 深渊突变件（tech=Abyssal）：每件属性都不同，没有可比市价
    no_fallback_techs: str = "Abyssal"

    # 卖价缺失时，允许用「同档买价」代替 SDE 底价的品类。
    #
    # 只给原料/消耗品开这个口子：矿石、材料这类东西经常只有买单没有卖单，
    # 而 SDE 底价对它们完全失真（克里石底价 399,926，真实买价 201）。
    # 舰船/建筑不在此列——昂贵的船只有低买价挂单时（冥府级买价 9.2 亿、
    # 底价 200 亿），用买价会把资产严重低估。
    buy_fallback_categories: str = (
        "Asteroid,Material,Commodity,Charge,Drone,Reaction,"
        "Planetary Commodities,Planetary Resources,Planetary Industry"
    )

    # --- 舰船损失（KM）---
    # 明细里把「被击毁的船 + 装配」合并成一行并附 KM 链接；关掉就只剩船本身的清空记录
    killmail_enabled: bool = True

    # --- 价格 ---
    price_source: str = "fuzzwork"
    price_regions: str = "10000002,10000043,10000032,10000030,10000042"
    price_coverage: float = 0.95
    price_ttl: int = 3600

    @property
    def auto_task_list(self) -> list[str]:
        return [t.strip() for t in self.auto_tasks.split(",") if t.strip()]

    @property
    def price_region_list(self) -> list[int]:
        out: list[int] = []
        for raw in self.price_regions.split(","):
            raw = raw.strip()
            if raw.isdigit():
                out.append(int(raw))
        return out

    @property
    def scope_list(self) -> list[str]:
        return [s.strip() for s in self.esi_scopes.split(",") if s.strip()]

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def web_dir(self) -> Path:
        return ROOT / "web"

    @property
    def data_dir(self) -> Path:
        p = ROOT / "data"
        p.mkdir(parents=True, exist_ok=True)
        return p

    def ai_configured(self) -> bool:
        return bool(self.ai_base_url and self.ai_api_key and self.ai_model)

    def esi_configured(self) -> bool:
        return bool(self.esi_client_id and self.esi_client_secret)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
