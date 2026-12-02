"""进程内抓取作业 + SSE 进度流。

对应上游 gui/dialogs/update/TaskDialog（模态进度条）→ 后台线程 + EventSource。

P1a 起作业表兼作队列：
- 每次写状态都刷新 `heartbeat_at`，进程崩了重启能看到「谁死了」；
- 启动时 `resume_pending()` 把心跳过期的 running 标成中断，把排队中的接着跑；
- `origin` 区分手动点按钮和调度器自动触发。
"""
from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.db import SessionLocal, utcnow
from app.models import Character, UpdateJob
from app.services.esi import tasks as task_defs
from app.services.esi.base_getter import BaseGetter
from app.services.esi.getters.assets import AssetsGetter
from app.services.esi.getters.item_types import ItemTypesGetter
from app.services.esi.getters.locations import LocationsGetter
from app.services.esi.getters.names import NamesGetter
from app.services.esi.getters.prices import PricesGetter
from app.services.esi.getters.location_names import LocationNamesGetter
from app.services.esi.getters.type_names import TypeNamesGetter
from app.services.esi.getters.snapshot import SnapshotGetter
from app.services.esi.getters.contracts import ContractsGetter
from app.services.esi.getters.skills import SkillQueueGetter, SkillsGetter
from app.services.esi.getters.wallet import JournalGetter, MarketOrdersGetter, WalletGetter

log = logging.getLogger(__name__)

GETTERS: dict[str, BaseGetter] = {
    "assets": AssetsGetter(),
    "item_types": ItemTypesGetter(),
    "locations": LocationsGetter(),
    "names": NamesGetter(),
    "prices": PricesGetter(),
    "type_names": TypeNamesGetter(),
    "location_names": LocationNamesGetter(),
    "snapshot": SnapshotGetter(),
    "wallet": WalletGetter(),
    "journal": JournalGetter(),
    "market_orders": MarketOrdersGetter(),
    "contracts": ContractsGetter(),
    "skills": SkillsGetter(),
    "skillqueue": SkillQueueGetter(),
}

# 心跳超过这个时长没更新，视为进程已死
STALE_HEARTBEAT = timedelta(minutes=5)
WORKER_ID = f"worker-{uuid.uuid4().hex[:8]}"


@dataclass
class JobHandle:
    id: str
    status: str = "queued"
    tasks: list[str] = field(default_factory=list)
    # 一个作业可以覆盖多个角色（「更新数据」不带 character_id 时就是全部角色）。
    # 空列表表示全局作业（只跑不需要角色的任务）。
    character_ids: list[int] = field(default_factory=list)
    log: list[dict[str, Any]] = field(default_factory=list)
    created_at: datetime = field(default_factory=utcnow)
    finished_at: datetime | None = None
    origin: str = "manual"

    def append(self, entry: dict[str, Any]) -> None:
        entry = {**entry, "at": utcnow().isoformat(timespec="seconds")}
        self.log.append(entry)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "status": self.status,
            "tasks": self.tasks,
            "character_ids": self.character_ids,
            "log": self.log,
            "origin": self.origin,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
        }


REGISTRY: dict[str, JobHandle] = {}


def as_ids(value: int | list[int] | None) -> list[int]:
    """统一成 id 列表：单个 id、列表、None 都接受。"""
    if value is None:
        return []
    if isinstance(value, int):
        return [value]
    return [int(x) for x in value if x]


def create_job(
    db: Session,
    character_id: int | list[int] | None,
    tasks: list[str],
    origin: str = "manual",
) -> JobHandle:
    ids = as_ids(character_id)
    job_id = uuid.uuid4().hex[:16]
    handle = JobHandle(id=job_id, tasks=tasks, character_ids=ids, origin=origin)
    if not ids:
        scope = "全局"
    elif len(ids) == 1:
        scope = f"角色 {ids[0]}"
    else:
        scope = f"{len(ids)} 个角色"
    handle.append({"level": "info", "message": f"作业已创建（{scope}）：{', '.join(tasks)}"})
    REGISTRY[job_id] = handle

    db.add(
        UpdateJob(
            id=job_id,
            # 库里只记第一个，用来回答「这作业是谁的」；完整列表在 REGISTRY/日志里
            character_id=ids[0] if ids else None,
            tasks_json=json.dumps(tasks),
            status="queued",
            origin=origin,
        )
    )
    db.commit()
    return handle


def start_job(
    job_id: str,
    character_id: int | list[int] | None,
    force: bool,
    session_factory: sessionmaker = SessionLocal,
) -> None:
    thread = threading.Thread(
        target=_run,
        args=(job_id, as_ids(character_id), force, session_factory),
        daemon=True,
        name=f"esi-job-{job_id}",
    )
    thread.start()


def _progress_writer(handle: JobHandle) -> Any:
    def report(level: str, message: str) -> None:
        handle.append({"level": level, "message": message})

    return report


def _run(job_id: str, character_ids: list[int] | int | None, force: bool, session_factory: sessionmaker) -> None:
    handle = REGISTRY.get(job_id)
    if handle is None:
        return
    # 容错：调用方可能直接传单个 id（测试里就是这么用的）
    handle.character_ids = as_ids(character_ids) or handle.character_ids
    handle.status = "running"
    db: Session = session_factory()
    try:
        _persist_status(db, handle, "running")
        progress = _progress_writer(handle)
        # 没有任何角色就是全局作业；有角色则逐个跑，一个角色的失败不中断下一个
        targets: list[int | None] = list(handle.character_ids) or [None]
        for index, cid in enumerate(targets):
            character = db.get(Character, cid) if cid else None
            if character is None and cid is not None:
                handle.append({"level": "warn", "message": f"角色 {cid} 不存在，跳过"})
                continue
            if len(targets) > 1:
                handle.append(
                    {
                        "level": "info",
                        "message": f"—— 角色 {character.name if character else '全局'} ——",
                    }
                )
            for task in handle.tasks:
                getter = GETTERS.get(task)
                if getter is None:
                    handle.append({"level": "warn", "message": f"任务 {task} 尚未实现（P2）"})
                    continue
                if getter.requires_character and character is None:
                    handle.append({"level": "warn", "message": f"任务 {task} 需要角色，已跳过"})
                    continue
                # 全局任务（SDE 导入、价格、快照）在第一个角色上跑一次就够，
                # 否则 5 个角色会把同一批 SDE 重导 5 遍
                if not getter.requires_character and index > 0:
                    continue
                label = task_defs.TASKS[task].label if task in task_defs.TASKS else task
                handle.append({"level": "info", "message": f"开始 {label}"})
                # 任务级故障隔离：一个任务炸了不能连累同角色后面的任务
                try:
                    result = getter.run(db, character, force=force, progress=progress)
                    level = {"ok": "ok", "skipped": "info", "error": "error"}.get(result.status, "info")
                    handle.append(
                        {"level": level, "message": f"{label}：{result.message}", "rows": result.rows}
                    )
                except Exception as exc:  # noqa: BLE001
                    log.exception("任务 %s 抛未捕获异常", task)
                    db.rollback()  # 会话可能已脏，回滚再继续
                    handle.append({"level": "error", "message": f"{label}：异常 {exc}"})
                # 每个任务结束写一次状态，顺带刷新心跳——长任务也不会被判死
                _persist_status(db, handle, "running")
        handle.status = "done"
    except Exception as exc:  # noqa: BLE001
        log.exception("作业失败 %s", job_id)
        handle.status = "error"
        handle.append({"level": "error", "message": f"作业异常：{exc}"})
    finally:
        handle.finished_at = utcnow()
        handle.append({"level": "info", "message": "作业结束"})
        try:
            _persist_status(db, handle, handle.status)
        finally:
            db.close()


def _persist_status(db: Session, handle: JobHandle, status: str) -> None:
    row = db.get(UpdateJob, handle.id)
    if row is None:
        row = UpdateJob(id=handle.id, tasks_json=json.dumps(handle.tasks))
        db.add(row)
    row.status = status
    row.log_json = json.dumps(handle.log, ensure_ascii=False)
    row.locked_by = WORKER_ID if status == "running" else None
    row.heartbeat_at = utcnow()
    row.origin = handle.origin
    if status in ("done", "error"):
        row.finished_at = handle.finished_at or utcnow()
    db.commit()


def resume_pending(session_factory: sessionmaker = SessionLocal) -> dict[str, int]:
    """进程启动时收拾上次的残局：心跳过期的 running 判死，排队中的重新起。

    这不是精确的「至少一次」投递——足够让崩溃后不用人工点按钮。
    """
    db: Session = session_factory()
    stats = {"interrupted": 0, "resumed": 0}
    try:
        cutoff = utcnow() - STALE_HEARTBEAT
        stale = db.scalars(
            select(UpdateJob).where(
                UpdateJob.status == "running",
                (UpdateJob.heartbeat_at.is_(None)) | (UpdateJob.heartbeat_at < cutoff),
            )
        ).all()
        for row in stale:
            row.status = "error"
            row.locked_by = None
            row.finished_at = utcnow()
            logs = json.loads(row.log_json or "[]")
            logs.append(
                {
                    "level": "error",
                    "message": "上次进程中断，作业未完成",
                    "at": utcnow().isoformat(timespec="seconds"),
                }
            )
            row.log_json = json.dumps(logs, ensure_ascii=False)
            stats["interrupted"] += 1

        queued = db.scalars(select(UpdateJob).where(UpdateJob.status == "queued")).all()
        for row in queued:
            stats["resumed"] += 1
        db.commit()

        for row in queued:
            tasks = json.loads(row.tasks_json or "[]")
            handle = JobHandle(id=row.id, tasks=tasks, origin=row.origin or "scheduler")
            handle.log = json.loads(row.log_json or "[]")
            handle.append({"level": "info", "message": "重启后续跑排队的作业"})
            REGISTRY[row.id] = handle
            start_job(row.id, row.character_id, force=False, session_factory=session_factory)
        return stats
    finally:
        db.close()


def get_job(job_id: str) -> JobHandle | None:
    return REGISTRY.get(job_id)


def job_from_db(db: Session, job_id: str) -> dict[str, Any] | None:
    row = db.get(UpdateJob, job_id)
    if row is None:
        return None
    return {
        "id": row.id,
        "status": row.status,
        "tasks": json.loads(row.tasks_json or "[]"),
        "log": json.loads(row.log_json or "[]"),
        "origin": row.origin or "manual",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "finished_at": row.finished_at.isoformat() if row.finished_at else None,
    }


def sse_events(job_id: str, timeout: float = 120.0) -> Iterator[str]:
    """SSE：先回放已产生日志，再增量推送，作业结束即关闭。"""
    sent = 0
    deadline = time.time() + timeout
    while time.time() < deadline:
        handle = REGISTRY.get(job_id)
        if handle is None:
            yield _sse({"level": "error", "message": "作业不存在或已过期"})
            return
        while sent < len(handle.log):
            yield _sse(handle.log[sent])
            sent += 1
        yield _sse({"status": handle.status})
        if handle.status in ("done", "error"):
            return
        time.sleep(0.3)


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"