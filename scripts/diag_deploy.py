"""部署诊断：逐步执行启动流程，找出在哪一步静默退出。"""
import faulthandler
import os
import sys
import traceback

faulthandler.enable()  # 段错误/被杀时会打印栈


def step(msg):
    print(f"[step] {msg}", flush=True)


try:
    step("import app.db")
    from app.db import SessionLocal, init_db

    step("init_db()")
    init_db()
    step("init_db 完成")

    step("import jobs.resume_pending")
    from app.services.jobs import resume_pending

    step("resume_pending()")
    stats = resume_pending()
    step(f"resume_pending 完成：{stats}")

    step("import scheduler")
    import asyncio

    from app.services.scheduler import scheduler

    step("scheduler.start()")
    asyncio.run(scheduler.start())
    step("scheduler 启动完成")

    step("打开 session 查库")
    db = SessionLocal()
    from sqlalchemy import func, select

    from app.models import Asset, Character

    n = db.scalar(select(func.count()).select_from(Character))
    a = db.scalar(select(func.count()).select_from(Asset))
    step(f"角色 {n} 个，资产 {a} 条")
    db.close()

    step("全部通过")
except BaseException:
    traceback.print_exc()
    sys.exit(1)
