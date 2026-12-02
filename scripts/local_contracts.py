"""看本地库的合同与角色。"""
from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Character, Contract


db = SessionLocal()
print("本地合同数:", db.scalar(select(func.count()).select_from(Contract)))
print("角色:")
for c in db.scalars(select(Character)):
    dev = (c.device_id or "未绑定")[:10]
    n = db.scalar(select(func.count()).select_from(Contract).where(Contract.character_id == c.id))
    print(f"  pk={c.id} {c.name:12} device={dev:12} 合同={n}")
db.close()