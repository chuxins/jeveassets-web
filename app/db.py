"""数据库引擎与会话。P0 用同步 SQLAlchemy，路由以 def 形式跑在线程池里。"""
from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings

log = logging.getLogger(__name__)

# alembic 每次加载都会刷 7 行「setup plugin ...」，纯噪音。
# 放在模块级而不是 app/main.py：web / bootstrap / 迁移脚本三个入口都会 import
# 这个模块，在这里设一次全都安静。
# 注意不能用 setLevel——`fileConfig()` 内部会按 ini 重置级别，只有 `disabled`
# 是 logger 自己的属性、不会被重置。
for _noisy in ("alembic.runtime.plugins", "alembic.autogenerate"):
    logging.getLogger(_noisy).disabled = True
# 但「真的改了库」要让人看见
logging.getLogger("alembic.runtime.migration").setLevel(logging.INFO)


def utcnow() -> datetime:
    """统一的“当前时间”：naive UTC，便于 SQLite/PG 两边一致比较。"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


connect_args = (
    # timeout: sqlite3 驱动层等锁的秒数；调度器线程和请求线程会抢写锁，
    # 默认 0 秒会立刻抛 "database is locked"
    {"check_same_thread": False, "timeout": 15}
    if settings.is_sqlite
    else {}
)

if settings.is_sqlite:
    # sqlite:///./data/jeve.db → 先把 ./data 建出来，否则 sqlite3 直接报 unable to open
    _raw = settings.database_url.split("sqlite:///", 1)[-1]
    if _raw and _raw != ":memory:":
        _p = Path(_raw)
        if not _p.is_absolute():
            _p = Path.cwd() / _p
        _p.parent.mkdir(parents=True, exist_ok=True)

engine = create_engine(
    settings.database_url,
    connect_args=connect_args,
    pool_pre_ping=True,
    future=True,
)

if settings.is_sqlite:

    @event.listens_for(engine, "connect")
    def _sqlite_pragmas(dbapi_conn, _):
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA synchronous=NORMAL")
        cur.execute("PRAGMA foreign_keys=ON")
        # 写锁竞争时排队等待而不是立刻失败（P1a 起有调度器线程并发写）
        cur.execute("PRAGMA busy_timeout=15000")
        cur.close()


SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False, future=True)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


# 历史遗留：Alembic 之前靠手写 ALTER 补列。
#
# 现在 schema 演进由 migrations/ 接管，这段只在一种情况下还会跑：
# **老库首次接入 Alembic**（有表、没有 alembic_version）。跑完 stamp 到基线后
# 就再也不会进这条分支。新库和已接入的库都走 `alembic upgrade`。
#
# 不要往这里加新列——往 models.py 加，然后 `alembic revision --autogenerate`。
_ADDED_COLUMNS: dict[str, dict[str, str]] = {
    "assets": {
        # 容器内的资产（location_type=item）真实落在哪 —— 见 models.Asset.root_location_id
        "root_location_id": "BIGINT",
    },
    "item_types": {
        # 官方中文名，由 type_names 任务按 ESI 补齐
        "name_zh": "VARCHAR(255)",
        # items.xml 只给组名不给组 id；组内文名要按 group_id 查
        "group_id": "INTEGER",
        "group_name_zh": "VARCHAR(255)",
    },
    "locations": {
        # 星域/星系/空间站的中文名，由 location_names 任务按 ESI 补齐
        "name_zh": "VARCHAR(255)",
        "system_name_zh": "VARCHAR(128)",
        "region_name_zh": "VARCHAR(128)",
    },
    "asset_snapshots": {
        # P1b：钱包余额，用来算「现金 + 资产 = 总净值」
        "wallet_balance": "DOUBLE",
    },
    "prices": {
        "sell_volume": "BIGINT DEFAULT 0",
        "buy_volume": "BIGINT DEFAULT 0",
        "sell_orders": "INTEGER DEFAULT 0",
        "buy_orders": "INTEGER DEFAULT 0",
    },
    "update_jobs": {
        "locked_by": "VARCHAR(64)",
        "origin": "VARCHAR(16) DEFAULT 'manual'",
    },
}


def _migrate() -> None:
    from sqlalchemy import inspect, text

    ts_type = "DATETIME" if settings.is_sqlite else "TIMESTAMP"
    extra = {"update_jobs": {"heartbeat_at": ts_type}}
    insp = inspect(engine)
    with engine.begin() as conn:
        for table, columns in _ADDED_COLUMNS.items():
            if not insp.has_table(table):
                continue
            existing = {col["name"] for col in insp.get_columns(table)}
            for name, ddl in {**columns, **extra.get(table, {})}.items():
                if name in existing:
                    continue
                conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def _alembic_config():
    """Alembic 配置：脚本目录固定，URL 由 migrations/env.py 从 settings 注入。"""
    from alembic.config import Config

    from app.core.config import ROOT

    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "migrations"))
    cfg.set_main_option("sqlalchemy.url", settings.database_url)
    return cfg


def _has_alembic_version() -> bool:
    from sqlalchemy import inspect

    return "alembic_version" in inspect(engine).get_table_names()


def _is_empty_database() -> bool:
    from sqlalchemy import inspect

    return not (set(inspect(engine).get_table_names()) - {"alembic_version"})


def _quiet_alembic() -> None:
    """兼容旧调用点：噪音日志现在在模块级已经压掉了，这里留个空壳。"""
    return


def _alembic_upgrade() -> None:
    from alembic import command

    _quiet_alembic()
    command.upgrade(_alembic_config(), "head")


def _alembic_stamp() -> None:
    from alembic import command

    _quiet_alembic()
    command.stamp(_alembic_config(), "head")


def init_db() -> None:
    """建库 / 升级 schema。

    三种情形：

    1. **库里已有 alembic_version** → 正常 `upgrade head`；
    2. **空库**（全新部署或测试）→ 也走 `upgrade head`，基线迁移会把 17 张表建出来；
    3. **老库**（P1c 之前建的，有表但没有版本表）→ 先补齐历史上靠手写 ALTER
       加过的列，再 `stamp head` 标记为基线，之后就能正常走迁移了。

    第 3 种是迁移机制上线时的过渡路径，跑过一次之后这条分支就不会再进。
    """
    from sqlalchemy import inspect

    from app import models  # noqa: F401  确保模型已注册

    if _has_alembic_version():
        _alembic_upgrade()
        return

    if _is_empty_database():
        _alembic_upgrade()
        return

    # 老库：表已存在但没有版本记录
    tables = set(inspect(engine).get_table_names())
    Base.metadata.create_all(bind=engine)  # 补齐缺的表
    _migrate()  # 补齐历史上手写加的列
    _alembic_stamp()  # 标记为基线
    log.info("老库已接入 Alembic，标记为基线版本")
