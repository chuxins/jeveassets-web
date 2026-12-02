"""ESI 错误预算协调器。

CCP 给全局 100/60s 的错误配额，且**按 IP 计**——多角色并发抓取时大家共用这一份，
一个角色打爆，其余全部 420。上游的做法是单线程顺序更新，这里做同样的事：

- `slot()` 是一把全局互斥锁，任何作业跑 ESI 前先拿；
- `note()` 记录响应头里的 remain/reset，低于阈值时把整条链路按到 reset 之后再动。

价格源（Fuzzwork）不走这里，它跟 ESI 配额无关。
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime

from app.db import utcnow

log = logging.getLogger(__name__)

# 剩余配额低于该值就暂停（上游 AbstractGetter 同思路，留足余量）
FLOOR = 20
# 单次最长等待，防止 reset 头异常时无限挂住
MAX_WAIT = 300.0


class ErrorBudget:
    def __init__(self, floor: int = FLOOR) -> None:
        self._floor = floor
        self._slot = threading.Semaphore(1)
        self._lock = threading.Lock()
        self.remain: int | None = None
        self.reset_at: datetime | None = None
        self.cooldown_until: float = 0.0  # monotonic 时间戳

    def note(self, remain: int | None, reset_at: datetime | None) -> None:
        with self._lock:
            if remain is not None:
                self.remain = remain
            if reset_at is not None:
                self.reset_at = reset_at
            if remain is not None and remain < self._floor:
                wait = MAX_WAIT
                if reset_at is not None:
                    wait = max(1.0, (reset_at - utcnow()).total_seconds())
                self.cooldown_until = max(self.cooldown_until, time.monotonic() + min(wait, MAX_WAIT))
                log.warning("ESI 错误配额剩余 %s，冷却 %.0fs", remain, wait)

    def wait(self) -> None:
        while True:
            with self._lock:
                delay = self.cooldown_until - time.monotonic()
            if delay <= 0:
                return
            time.sleep(min(delay, MAX_WAIT))

    @contextmanager
    def slot(self):
        with self._slot:
            self.wait()
            yield

    def snapshot(self) -> dict:
        with self._lock:
            delay = max(0.0, self.cooldown_until - time.monotonic())
        return {
            "remain": self.remain,
            "reset_at": self.reset_at.isoformat() if self.reset_at else None,
            "cooldown_seconds": round(delay, 1),
            "floor": self._floor,
        }


budget = ErrorBudget()