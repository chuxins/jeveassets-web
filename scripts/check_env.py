"""部署检查：确认 .env 被正确读到。"""
from pathlib import Path

from app.core.config import settings

print("cwd        =", Path.cwd())
print("env 文件   =", (Path.cwd() / ".env").exists())
print("client_id  =", repr(settings.esi_client_id))
print("secret 长度=", len(settings.esi_client_secret or ""))
print("callback   =", repr(settings.esi_callback_url))
print("base_url   =", repr(getattr(settings, "base_url", None)))
print("mock_mode  =", settings.mock_mode)
print("database   =", settings.database_url)
print("sde_dir    =", settings.sde_dir)
print("scopes     =", len(settings.scope_list), "个")
