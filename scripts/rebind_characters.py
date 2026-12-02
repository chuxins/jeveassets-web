"""把角色绑定清空（回到「未绑定」），下次登录会重新认领到那台设备。

用 `--device <id>` 可以反向操作：把所有角色绑到指定设备。
"""
from __future__ import annotations

import argparse

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character


def main() -> int:
    parser = argparse.ArgumentParser(description="调整角色-设备绑定")
    parser.add_argument("--device", default=None, help="绑到指定 device_id")
    parser.add_argument("--clear", action="store_true", help="全部清空（回到未绑定）")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        rows = list(db.scalars(select(Character)))
        if not rows:
            print("库里没有角色")
            return 0
        for c in rows:
            if args.clear or args.device is None:
                c.device_id = None
            else:
                c.device_id = args.device
        db.commit()
        action = "清空" if (args.clear or args.device is None) else f"绑到 {args.device[:12]}…"
        print(f"{action}：{len(rows)} 个角色")
        for c in rows:
            print(f"  {c.name:12} device={c.device_id or '未绑定'}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
