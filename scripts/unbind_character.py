"""把误绑的角色解绑（数据保留）。"""
import argparse

from sqlalchemy import select

from app.db import SessionLocal
from app.models import Character


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("name", nargs="?", help="角色名；省略则只列状态")
    args = parser.parse_args()

    db = SessionLocal()
    try:
        if args.name:
            c = db.scalar(select(Character).where(Character.name == args.name))
            if c is None:
                print(f"找不到角色 {args.name}")
                return 1
            c.device_id = None
            db.commit()
            print(f"{c.name} 已解绑（数据和 token 都不动）")

        print("\n当前绑定：")
        for x in db.scalars(select(Character).order_by(Character.id)):
            dev = (x.device_id[:12] + "…") if x.device_id else "未绑定"
            print(f"  {x.name:12} device={dev:16} invalid={x.invalid}")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    raise SystemExit(main())
