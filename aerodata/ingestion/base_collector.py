"""采集器基类。

一个采集器 = **一次取数的动作**。基类把这件事拆成固定的几个环节，
每个环节都有明确的失败语义：

    开始任务(记状态)
      → 超时控制
        → 重试
          → 取数
            → 记录指纹(检测源端是否更新)
              → 结束任务(记状态/耗时/行数)

设计取舍：**状态先落库再干活**。任务一开始写一条 RUNNING 记录，
哪怕进程中途被 kill，也能从 ``ingestion_task_log`` 里看出"这次跑到一半没跑完"。
反过来（先干活后写状态）会丢掉所有中途崩溃的信息。
"""

from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ..config import CollectorConfig, RetryConfig
from ..sources.base import SourceBatch
from .retry.retry_handler import (
    AttemptRecord,
    RetryExhaustedError,
    RetryHandler,
    RetryOutcome,
)

LOGGER = logging.getLogger("aerodata.ingestion")

#: 任务状态
STATUS_PENDING = "PENDING"
STATUS_RUNNING = "RUNNING"
STATUS_SUCCESS = "SUCCESS"
STATUS_FAILED = "FAILED"
STATUS_TIMEOUT = "TIMEOUT"
STATUS_SKIPPED = "SKIPPED"

#: 任务成功与否的判定：SKIPPED 也算"正常结束"（源端无更新，不必重试）
TERMINAL_OK = {STATUS_SUCCESS, STATUS_SKIPPED}


class CollectorTimeout(TimeoutError):
    """采集超时。"""


@dataclass
class TaskState:
    """一次采集任务的状态快照。"""

    task_id: str
    job_name: str
    source_name: str
    source_type: str
    status: str = STATUS_PENDING
    attempt: int = 1
    max_attempts: int = 1
    started_at: datetime | None = None
    finished_at: datetime | None = None
    duration_ms: int | None = None
    row_count: int = 0
    source_fingerprint: str = ""
    changed: bool = True
    error_type: str = ""
    error_msg: str = ""

    def as_row(self, created_at: str) -> list[Any]:
        return [
            self.task_id,
            self.job_name,
            self.source_name,
            self.source_type,
            self.status,
            self.attempt,
            self.max_attempts,
            self.started_at.strftime("%Y-%m-%d %H:%M:%S") if self.started_at else "",
            self.finished_at.strftime("%Y-%m-%d %H:%M:%S") if self.finished_at else "",
            self.duration_ms if self.duration_ms is not None else 0,
            self.row_count,
            self.source_fingerprint,
            1 if self.changed else 0,
            self.error_type,
            self.error_msg[:1024],
            created_at,
        ]


@dataclass
class CollectResult:
    """一次采集的结果。"""

    state: TaskState
    batch: SourceBatch | None = None
    outcome: RetryOutcome | None = None
    attempts: list[AttemptRecord] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.state.status in TERMINAL_OK

    @property
    def row_count(self) -> int:
        return self.state.row_count


class TaskStateStore:
    """任务状态的持久化接口。

    默认实现把状态写进 ``ingestion_task_log`` 表；测试或离线场景可以
    传一个 no-op 实现，避免强依赖数据库。
    """

    def __init__(self, db: Any = None):
        self.db = db

    def start(self, state: TaskState) -> None:
        if self.db is None:
            return
        self.db.upsert(
            "ingestion_task_log",
            (
                "task_id",
                "job_name",
                "source_name",
                "source_type",
                "status",
                "attempt",
                "max_attempts",
                "started_at",
                "finished_at",
                "duration_ms",
                "row_count",
                "source_fingerprint",
                "changed",
                "error_type",
                "error_msg",
                "created_at",
            ),
            [state.as_row(datetime.now().strftime("%Y-%m-%d %H:%M:%S"))],
            key_columns=["task_id"],
        )

    def finish(self, state: TaskState) -> None:
        self.start(state)

    def last_fingerprint(self, source_name: str) -> str:
        """取该源最近一次成功采集的指纹，用于判断源端是否更新。"""
        if self.db is None:
            return ""
        row = self.db.fetch_one(
            "SELECT source_fingerprint FROM ingestion_task_log "
            "WHERE source_name = ? AND status IN (?, ?) AND source_fingerprint <> '' "
            "ORDER BY started_at DESC LIMIT 1",
            (source_name, STATUS_SUCCESS, STATUS_SKIPPED),
        )
        return str((row or {}).get("source_fingerprint") or "")


class BaseCollector(ABC):
    """采集器基类。

    子类只需要实现 :meth:`do_collect`，其余环节（超时、重试、状态、
    日志、指纹、耗时统计）由基类统一处理，保证所有采集器的行为一致。
    """

    #: 采集器类型标识
    collector_type: str = "base"

    def __init__(
        self,
        config: CollectorConfig,
        state_store: TaskStateStore | None = None,
        retry_config: RetryConfig | None = None,
        job_name: str = "",
    ):
        self.config = config
        self.name = config.name or config.type
        self.state_store = state_store or TaskStateStore(None)
        self.retry = RetryHandler(retry_config or RetryConfig())
        self.job_name = job_name or self.name

    # -- 子类实现 ---------------------------------------------------------
    @abstractmethod
    def do_collect(self, since: Any = None) -> SourceBatch:
        """真正取数。抛异常即视为本次尝试失败。"""

    # -- 主流程 -----------------------------------------------------------
    def collect(self, since: Any = None, skip_if_unchanged: bool = True) -> CollectResult:
        """执行一次采集，返回结果与任务状态。"""
        state = TaskState(
            task_id=f"{self.job_name}_{uuid.uuid4().hex[:12]}",
            job_name=self.job_name,
            source_name=self.name,
            source_type=self.config.type,
            max_attempts=self.retry.config.max_attempts,
            started_at=datetime.now(),
        )
        self.state_store.start(state)
        LOGGER.info(
            "[collect] 任务开始 %s（类型=%s，超时=%ds，最多尝试 %d 次）",
            state.task_id,
            state.source_type,
            self.config.timeout_sec,
            state.max_attempts,
        )

        started = time.monotonic()
        try:
            batch, outcome = self.retry.execute(
                self._collect_with_timeout, since, on_attempt=self._on_attempt
            )
        except RetryExhaustedError as exc:
            state.status = STATUS_FAILED
            state.error_type = type(exc.last_error).__name__
            state.error_msg = str(exc.last_error)[:1024]
            state.finished_at = datetime.now()
            state.duration_ms = int((time.monotonic() - started) * 1000)
            self.state_store.finish(state)
            LOGGER.error(
                "[collect] 任务失败 %s：%s", state.task_id, state.error_msg
            )
            raise

        state.attempt = outcome.attempts
        state.finished_at = datetime.now()
        state.duration_ms = outcome.total_duration_ms
        state.row_count = batch.row_count
        state.source_fingerprint = batch.fingerprint()

        previous = self.state_store.last_fingerprint(self.name)
        changed = not previous or previous != state.source_fingerprint
        state.changed = changed

        if skip_if_unchanged and not changed:
            state.status = STATUS_SKIPPED
            LOGGER.info(
                "[collect] 源指纹未变化（%s），跳过本次入库", state.source_fingerprint
            )
        else:
            state.status = STATUS_SUCCESS
            LOGGER.info(
                "[collect] 任务成功 %s：%d 行，耗时 %d ms",
                state.task_id,
                state.row_count,
                state.duration_ms,
            )
        self.state_store.finish(state)

        return CollectResult(state=state, batch=batch, outcome=outcome)

    # -- 内部 -------------------------------------------------------------
    def _collect_with_timeout(self, since: Any = None) -> SourceBatch:
        """在超时约束下执行取数。

        Python 无法安全地强杀线程，因此这里用"守护线程 + 等待超时"的方式：
        超时后线程仍可能在后台跑完，但它**不会**再把结果写回——
        结果通过共享标志位判断，只有主线程在超时窗口内拿到结果才算数。
        采集器若是外部进程（见 ``asean_script``），超时是真中断。
        """
        timeout = self.config.timeout_sec
        if timeout <= 0:
            return self.do_collect(since)

        box: dict[str, Any] = {}
        done = threading.Event()

        def _worker() -> None:
            try:
                box["value"] = self.do_collect(since)
            except BaseException as exc:  # noqa: BLE001 - 交给主线程抛出
                box["error"] = exc
            finally:
                done.set()

        worker = threading.Thread(target=_worker, daemon=True, name=f"collect-{self.name}")
        worker.start()
        if not done.wait(timeout):
            raise CollectorTimeout(
                f"采集超时（>{timeout}s）：{self.name}"
            )
        if "error" in box:
            raise box["error"]
        return box["value"]

    def _on_attempt(self, record: AttemptRecord) -> None:
        if record.ok:
            LOGGER.info(
                "[collect] 第 %d 次尝试成功，耗时 %d ms", record.attempt, record.duration_ms
            )
        else:
            LOGGER.warning(
                "[collect] 第 %d 次尝试失败（%s）：%s",
                record.attempt,
                record.error_type,
                record.error_msg,
            )

    # -- 工具 -------------------------------------------------------------
    @staticmethod
    def fingerprint_of(payload: str) -> str:
        """文本指纹。"""
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]
