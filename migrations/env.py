"""Alembic 环境：直接读 app 的 settings 和模型，不重复配置一遍数据库地址。

关键点：`sqlalchemy.url` 从 `app.core.config.settings` 取，而不是写在 alembic.ini 里——
否则 .env 一改，迁移就会连到别的库上。
"""
from __future__ import annotations

import logging
import sys
from logging.config import fileConfig
from pathlib import Path

from alembic import context
from sqlalchemy import engine_from_config, pool

# 让 alembic 能 import app.*
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import models  # noqa: F401  注册所有表
from app.core.config import settings
from app.db import Base

config = context.config

# alembic.ini 里的 logger 配置只在命令行下有意义
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 用应用配置覆盖 ini 里的占位 URL
config.set_main_option("sqlalchemy.url", settings.database_url)

target_metadata = Base.metadata

log = logging.getLogger("alembic.env")

# fileConfig() 内部会把每个 logger 的 `disabled` 重置为 0（见 logging/config.py
# 的 _install_loggers），所以在它之前设的静音全部失效。必须放在这之后。
for _noisy in ("alembic.runtime.plugins", "alembic.autogenerate"):
    logging.getLogger(_noisy).disabled = True
# 但「真的改了库」这件事要让人看见
logging.getLogger("alembic.runtime.migration").disabled = False
logging.getLogger("alembic.runtime.migration").setLevel(logging.INFO)


def _include_object(obj, name, type_, reflected, compare_to):
    """忽略 SQLite 内部的表（sqlite_sequence 之类）。"""
    if type_ == "table" and name.startswith("sqlite_"):
        return False
    return True


def _render_item(type_, obj, autogen_context):
    """让 autogenerate 不要给 BigInteger/Double 加方言前缀。

    模型里用的是通用类型（BigInteger 在 SQLite 上其实是 INTEGER），
    不加这个的话每个迁移文件里都会冒出 `sa.BigInteger()` 之类需要额外 import 的写法。
    """
    return False


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL，不连库。"""
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        compare_server_default=True,
        include_object=_include_object,
        render_as_batch=settings.is_sqlite,  # SQLite 改表要靠 batch 模式重建
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            compare_type=True,
            compare_server_default=True,
            include_object=_include_object,
            # SQLite 不支持大部分 ALTER，batch 模式会「建新表 → 拷数据 → 换名」
            render_as_batch=settings.is_sqlite,
        )
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
