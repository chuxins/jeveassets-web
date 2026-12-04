"""调度器：把「手动点更新」变成「自己转起来」。

上游是 `UpdateTask` 线程池 + 每角色的 task_state.next_update 排队；这里用
单进程 asyncio 循环 + 一次 tick 只允许一个在跑的作业，理由很实际：

- ESI 错误配额全 IP 共享（见 `esi/budget.py`），并发跑只会互相打爆；
- 单用户场景下串行的总耗时和并发差不多，但行为可预测得多。

tick 的判定顺序：
    全局任务（item_types / locations / prices）→ 每个角色的 assets / names
每个到期组打成一个作业（一次作业内多任务共用连接与预算）。
"""
from __future__ import annotations

import asyncio
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import settings
from app.db import SessionLocal, utcnow
from app.models import Character, GlobalTaskState, TaskState, UpdateJob
from app.services.esi.budget import budget
from app.services.esi.tasks import CHARACTER_CHAIN, GLOBAL_TASKS
from app.services.jobs import create_job, start_job, resume_pending

log = logging.getLogger(__name__)


class Scheduler:
    def __init__(self, session_factory: sessionmaker = SessionLocal) -> None:
        self._factory = session_factory
        self._task: asyncio.Task | None = None
        self._stop = asyncio.Event()
        self.last_tick: datetime | None = None
        self.last_started: list[str] = []
        self.ticks = 0
        self.enabled = settings.scheduler_enabled
        # 轮转游标：记住上一轮跑过哪个角色，下一轮从它的下一个开始。
        # 固定按 id 顺序 + `break` 会让「总是到期的坏角色」永久占住队伍，
        # 其他角色一轮都轮不到。
        self._cursor: int = 0

    # ---- 生命周期 ----
    async def start(self) -> None:
        if not self.enabled or self._task is not None:
            return
        self._stop.clear()
        self._task = asyncio.create_task(self._loop(), name="scheduler")
        log.info("调度器已启动，间隔 %ss", settings.scheduler_interval)

    async def stop(self) -> None:
        self._stop.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):  # noqa: BLE001
                pass
            self._task = None
        log.info("调度器已停止")

    async def _loop(self) -> None:
        # 启动先歇一个间隔，让建库/迁移/续跑先做完
        while not self._stop.is_set():
            try:
                await asyncio.sleep(settings.scheduler_interval)
                if self._stop.is_set():
                    return
                started = await asyncio.to_thread(self.tick)
                if started:
                    log.info("调度器触发了 %d 个作业：%s", len(started), ", ".join(started))
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                log.exception("调度 tick 失败")

    # ---- 一次扫描 ----
    def tick(self) -> list[str]:
        resume_pending(self._factory, startup=False)
        self.ticks += 1
        self.last_tick = utcnow()
        db: Session = self._factory()
        started: list[str] = []
        try:
            if self._has_active(db):
                return started

            global_tasks = self._due_global(db)
            if global_tasks:
                handle = create_job(db, None, global_tasks, origin="scheduler")
                start_job(handle.id, None, force=False, session_factory=self._factory)
                started.append(f"{handle.id}:{'+'.join(global_tasks)}")
                self.last_started = started
                return started

            # 角色按轮转顺序扫，从一个游标开始绕一圈，而不是永远从 id 最小的开始
            characters = list(
                db.scalars(select(Character).where(Character.invalid.is_(False)).order_by(Character.id))
            )
            if characters:
                start = self._cursor % len(characters)
                ordered = characters[start:] + characters[:start]
                for character in ordered:
                    tasks = self._due_character(db, character)
                    if not tasks:
                        continue
                    handle = create_job(db, character.id, tasks, origin="scheduler")
                    start_job(handle.id, character.id, force=False, session_factory=self._factory)
                    started.append(f"{handle.id}:{character.name}:{'+'.join(tasks)}")
                    # 下一轮从这个角色的下一个开始，保证每个角色都能轮到
                    self._cursor = (characters.index(character) + 1) % len(characters)
                    break  # 一次只放一个角色，剩下的下轮再说

            self.last_started = started
            return started
        finally:
            db.close()

    # ---- 判定 ----
    def _has_active(self, db: Session) -> bool:
        return (
            db.scalar(
                select(UpdateJob.id)
                .where(UpdateJob.status.in_(("queued", "running")))
                .limit(1)
            )
            is not None
        )

    def _due_global(self, db: Session) -> list[str]:
        now = utcnow()
        due: list[str] = []
        for task in settings.auto_task_list:
            if task not in GLOBAL_TASKS:
                continue
            state = db.get(GlobalTaskState, task)
            if state and state.next_update and state.next_update > now:
                continue
            due.append(task)
        return due

    def _due_character(self, db: Session, character: Character) -> list[str]:
        now = utcnow()
        due: list[str] = []
        for task in CHARACTER_CHAIN:
            if task not in settings.auto_task_list:
                continue
            state = db.scalar(
                select(TaskState).where(
                    TaskState.character_id == character.id,
                    TaskState.task_type == task,
                )
            )
            if state and state.next_update and state.next_update > now:
                continue
            due.append(task)
        return due

    # ---- 观感 ----
    def status(self) -> dict:
        return {
            "enabled": self.enabled and self._task is not None,
            "interval": settings.scheduler_interval,
            "ticks": self.ticks,
            "last_tick": self.last_tick.isoformat(timespec="seconds") if self.last_tick else None,
            "last_started": self.last_started,
            "auto_tasks": settings.auto_task_list,
            "character_chain": list(CHARACTER_CHAIN),
            "cursor": self._cursor,
            "budget": budget.snapshot(),
        }


scheduler = Scheduler()