"""抓取基类：复刻上游 AbstractEsiGetter 的 expires 缓存 + 错误冷却 + 落库。

子类只需实现 fetch/convert/persist 三件事。P1a 起多两个能力：

- `requires_character = False` 的全局任务（SDE 导入、价格刷新）走 `GlobalTaskState`，
  同样享受 TTL 缓存，不再每轮重跑；
- `progress` 回调把子任务进度写进作业日志（价格拉取分块时尤其需要）。
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db import utcnow
from app.models import Character, GlobalTaskState, TaskState
from app.services.esi import tasks as task_defs
from app.services.esi.client import (
    EsiAuthError,
    EsiClient,
    EsiError,
    EsiRateLimited,
    parse_expires,
)

log = logging.getLogger(__name__)

Progress = Callable[[str, str], None] | None

# 失败后的重试退避（秒）。不设的话 next_update 会停在过去，任务永远「到期」，
# 调度器每一轮都先跑它，其他角色永远轮不到（实测过：一个 scope 不足的角色能饿死全账号）。
ERROR_BACKOFF = 600


def _backoff_next(state, seconds: int = ERROR_BACKOFF):
    """把一个失败的任务推到未来再试，而不是留在「已过期」。"""
    return utcnow() + timedelta(seconds=seconds)


@dataclass
class GetterResult:
    task: str
    status: str  # ok | skipped | error
    rows: int = 0
    next_update: datetime | None = None
    message: str = ""
    details: dict[str, Any] = field(default_factory=dict)

    def as_log(self) -> dict[str, Any]:
        return {
            "task": self.task,
            "status": self.status,
            "rows": self.rows,
            "next_update": self.next_update.isoformat() if self.next_update else None,
            "message": self.message,
        }


class BaseGetter:
    task: str = ""
    default_ttl: int = 3600
    requires_character: bool = True
    # 是否要建 ESI 客户端；价格任务自己走 HTTP，用不上
    uses_esi: bool = True

    # --- 子类实现 ---
    def fetch(self, client: EsiClient, character: Character | None) -> Any:  # pragma: no cover
        raise NotImplementedError

    def convert(self, payload: Any, character: Character | None) -> list[dict[str, Any]]:  # pragma: no cover
        raise NotImplementedError

    def persist(
        self, db: Session, character: Character | None, rows: list[dict[str, Any]]
    ) -> int:  # pragma: no cover
        raise NotImplementedError

    # --- 公共流程 ---
    def task_state(self, db: Session, character: Character | None) -> TaskState | GlobalTaskState:
        if character is None:
            state = db.get(GlobalTaskState, self.task)
            if state is None:
                state = GlobalTaskState(task_type=self.task, status="idle")
                db.add(state)
                db.flush()
            return state
        state = db.scalar(
            select(TaskState).where(
                TaskState.character_id == character.id,
                TaskState.task_type == self.task,
            )
        )
        if state is None:
            state = TaskState(character_id=character.id, task_type=self.task, status="idle")
            db.add(state)
            db.flush()
        return state

    def _cache_hit(
        self, state: TaskState | GlobalTaskState, force: bool
    ) -> GetterResult | None:
        if force or not state.next_update:
            return None
        if state.next_update <= utcnow():
            return None
        return GetterResult(
            self.task,
            "skipped",
            next_update=state.next_update,
            message=f"缓存未到期（{state.next_update:%H:%M:%S} 后可更新）",
        )

    def _execute(
        self, db: Session, client: EsiClient | None, character: Character | None, progress: Progress
    ) -> tuple[int, datetime | None, str]:
        """默认实现：fetch → convert → persist。需要特殊流程的子类覆写。"""
        payload = self.fetch(client, character)  # type: ignore[arg-type]
        rows = self.convert(payload, character)
        written = self.persist(db, character, rows)
        expires = parse_expires(client.last_headers) if client and client.last_headers is not None else None
        return written, expires, "完成"

    def run(
        self,
        db: Session,
        character: Character | None = None,
        force: bool = False,
        progress: Progress = None,
    ) -> GetterResult:
        if self.requires_character and character is None:
            return GetterResult(self.task, "error", message="该任务需要角色")
        if character is not None and character.invalid:
            return GetterResult(self.task, "error", message="角色 token 失效，需要重新授权")

        state = self.task_state(db, character)
        hit = self._cache_hit(state, force)
        if hit is not None:
            return hit

        state.status = "running"
        state.error = None
        db.commit()

        client = EsiClient(db, character) if self.uses_esi else None
        try:
            written, expires, message = self._execute(db, client, character, progress)
            next_update = expires or (utcnow() + timedelta(seconds=self.default_ttl))
            state.next_update = next_update
            state.last_run = utcnow()
            state.status = "ok"
            db.commit()
            return GetterResult(self.task, "ok", rows=written, next_update=next_update, message=message)
        except EsiRateLimited as exc:
            state.next_update = exc.reset_at
            state.last_run = utcnow()
            state.status = "error"
            state.error = str(exc)
            db.commit()
            return GetterResult(self.task, "error", next_update=exc.reset_at, message=str(exc))
        except EsiAuthError as exc:
            state.status = "error"
            state.last_run = utcnow()
            state.error = str(exc)
            # 关键区分：token 本身坏了（要重新授权）vs 只是这个接口的 scope 不够。
            # 后者不该把整个角色标成 invalid——否则加个新功能就会让资产也抓不动。
            text = str(exc).lower()
            scope_only = ("scope" in text) or ("forbidden" in text)
            if character is not None and not scope_only:
                character.invalid = True
            # 失败也要排下次——否则 next_update 停在过去，调度器每轮都先跑它
            state.next_update = _backoff_next(state)
            db.commit()
            if scope_only:
                return GetterResult(
                    self.task,
                    "error",
                    next_update=state.next_update,
                    message=f"缺少授权（{self.task} 需要额外 scope）：{exc}",
                )
            return GetterResult(
                self.task, "error", next_update=state.next_update, message=f"鉴权失败：{exc}"
            )
        except EsiError as exc:
            state.status = "error"
            state.last_run = utcnow()
            state.error = str(exc)
            state.next_update = _backoff_next(state)
            db.commit()
            return GetterResult(
                self.task, "error", next_update=state.next_update, message=str(exc)
            )
        except Exception as exc:  # noqa: BLE001  价格源等非 ESI 异常
            log.exception("任务 %s 失败", self.task)
            state.status = "error"
            state.last_run = utcnow()
            state.error = str(exc)
            state.next_update = _backoff_next(state)
            db.commit()
            return GetterResult(
                self.task, "error", next_update=state.next_update, message=f"失败：{exc}"
            )
        finally:
            if client is not None:
                client.close()


def task_ttl(task: str) -> int:
    definition = task_defs.TASKS.get(task)
    return definition.default_ttl if definition else 3600