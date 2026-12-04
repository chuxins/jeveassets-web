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

from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import select, update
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
# Single consumer: all manual, login and scheduler jobs share the same bound.
EXECUTOR = ThreadPoolExecutor(max_workers=1, thread_name_prefix="esi-job")
QUEUE_LIMIT = 32
QUEUE_LOCK = threading.RLock()
SUBMITTED: set[str] = set()


class JobQueueFull(ValueError):
    pass


def _row_ids(row: UpdateJob) -> list[int]:
    return as_ids(json.loads(row.character_ids_json or "[]")) or as_ids(row.character_id)


def _handle_from_row(row: UpdateJob) -> JobHandle:
    return JobHandle(id=row.id, status=row.status, tasks=json.loads(row.tasks_json or "[]"),
                     character_ids=_row_ids(row), log=json.loads(row.log_json or "[]"),
                     created_at=row.created_at, finished_at=row.finished_at, origin=row.origin or "manual")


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
    *,
    user_id: int | None = None,
    device_id: str | None = None,
    force: bool = False,
) -> JobHandle:
    ids = list(dict.fromkeys(as_ids(character_id)))
    if ids and user_id is None:
        owner = db.get(Character, ids[0])
        if owner:
            user_id, device_id = owner.user_id, owner.device_id
    with QUEUE_LOCK:
        active = list(db.scalars(select(UpdateJob).where(UpdateJob.status.in_(("queued", "running")))))
        for row in active:
            if (row.user_id == user_id and row.device_id == device_id
                    and set(_row_ids(row)) == set(ids)
                    and json.loads(row.tasks_json or "[]") == tasks and row.force == force):
                return REGISTRY.setdefault(row.id, _handle_from_row(row))
        if len(active) >= QUEUE_LIMIT:
            raise JobQueueFull("更新队列已满，请稍后重试")
        job_id = uuid.uuid4().hex[:16]
        handle = JobHandle(id=job_id, tasks=tasks, character_ids=ids, origin=origin)
        handle.append({"level": "info", "message": f"作业已创建：{', '.join(tasks)}"})
        db.add(UpdateJob(id=job_id, character_id=ids[0] if ids else None,
                         character_ids_json=json.dumps(ids), user_id=user_id, device_id=device_id,
                         force=force, tasks_json=json.dumps(tasks), status="queued", origin=origin,
                         log_json=json.dumps(handle.log, ensure_ascii=False)))
        db.commit()
        REGISTRY[job_id] = handle
        return handle


def start_job(
    job_id: str,
    character_id: int | list[int] | None,
    force: bool,
    session_factory: sessionmaker = SessionLocal,
) -> None:
    # Persist execution options at creation time; recovery always reads the DB.
    with QUEUE_LOCK:
        if job_id in SUBMITTED:
            return
        if len(SUBMITTED) >= QUEUE_LIMIT:
            return  # remains durably queued; the scheduler retries submission
        SUBMITTED.add(job_id)
        try:
            EXECUTOR.submit(_execute_queued, job_id, session_factory)
        except Exception:
            SUBMITTED.discard(job_id)
            raise


def _execute_queued(job_id: str, session_factory: sessionmaker) -> None:
    try:
        with session_factory() as db:
            row = db.get(UpdateJob, job_id)
            if row is None or row.status != "queued":
                return
            ids, force = _row_ids(row), row.force
            REGISTRY[job_id] = _handle_from_row(row)
        _run(job_id, ids, force, session_factory)
    finally:
        with QUEUE_LOCK:
            SUBMITTED.discard(job_id)


def _heartbeat(job_id: str, stop: threading.Event, session_factory: sessionmaker) -> None:
    while not stop.wait(30):
        try:
            with session_factory() as db:
                db.execute(update(UpdateJob).where(UpdateJob.id == job_id,
                           UpdateJob.status == "running", UpdateJob.locked_by == WORKER_ID)
                           .values(heartbeat_at=utcnow()))
                db.commit()
        except Exception:
            log.exception("作业心跳写入失败 %s", job_id)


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
    db: Session = session_factory()
    claimed = db.execute(update(UpdateJob).where(UpdateJob.id == job_id, UpdateJob.status == "queued")
                         .values(status="running", locked_by=WORKER_ID, heartbeat_at=utcnow())).rowcount
    db.commit()
    if not claimed:
        db.close()
        return
    handle.status = "running"
    stop_heartbeat = threading.Event()
    heartbeat = threading.Thread(target=_heartbeat, args=(job_id, stop_heartbeat, session_factory), daemon=True)
    heartbeat.start()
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
        stop_heartbeat.set()
        heartbeat.join(timeout=2)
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


def resume_pending(session_factory: sessionmaker = SessionLocal, *, startup: bool = True) -> dict[str, int]:
    """Recover abandoned jobs and submit durably queued work (single-process service)."""
    stats = {"interrupted": 0, "resumed": 0}
    with QUEUE_LOCK, session_factory() as db:
        cutoff = utcnow() - STALE_HEARTBEAT
        running = list(db.scalars(select(UpdateJob).where(UpdateJob.status == "running")))
        for row in running:
            expired = row.heartbeat_at is None or row.heartbeat_at < cutoff
            foreign = startup and row.locked_by != WORKER_ID
            # Our submitted jobs include the currently executing task. Never reclaim it.
            if row.id in SUBMITTED or not (expired or foreign):
                continue
            row.status = "queued"
            row.locked_by = None
            row.finished_at = None
            logs = json.loads(row.log_json or "[]")
            logs.append({"level": "warn", "message": "原执行进程已中断，重新排队执行", "at": utcnow().isoformat()})
            row.log_json = json.dumps(logs, ensure_ascii=False)
            stats["interrupted"] += 1
        db.commit()
        queued = list(db.scalars(select(UpdateJob).where(UpdateJob.status == "queued").order_by(UpdateJob.created_at)))
        for row in queued:
            if row.id in SUBMITTED or len(SUBMITTED) >= QUEUE_LIMIT:
                continue
            REGISTRY[row.id] = _handle_from_row(row)
            start_job(row.id, _row_ids(row), row.force, session_factory=session_factory)
            stats["resumed"] += 1
    return stats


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
        "character_ids": _row_ids(row),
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