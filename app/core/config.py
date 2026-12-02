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
    # 注意：**授权角色**（OAuth 回调）永远会踢其他设备，不受这个开关影响——
    # 那是用户明确的「我换设备了」动作。这个开关只管非授权场景（比如 mock 登录）。
    # 之所以分开：同一浏览器多标签共享 session，脚本一次建好几个会话，
    # 那些不属于「换设备」，踢掉是误伤。
    single_device: bool = False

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
    auto_tasks: str = (
        "item_types,locations,assets,type_names,location_names,prices,"
        "wallet,journal,market_orders,contracts,snapshot"
    )
    # 调度启动作业后，隔多久再允许下一轮（防止小 TTL 任务把线程池填满）
    scheduler_cooldown: int = 30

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

    def esi_configured(self) -> bool:
        return bool(self.esi_client_id and self.esi_client_secret)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
