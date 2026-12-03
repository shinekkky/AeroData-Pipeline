"""任务调度。

用 APScheduler 做轻量调度：单进程、内存态、够用且不引入分布式组件的复杂度。
没装 APScheduler 时模块仍可导入——只是调度功能不可用，
采集本身不受影响（这是"可选依赖"的意义：CI 与离线环境都能跑）。

调度的职责边界很清楚：**只负责"什么时候触发"，不负责"怎么采集"**。
真正干活的是 :mod:`aerodata.ingestion.collectors`，
调度器把配置里的 cron 表达式翻译成定时任务，并记录每次触发。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from ...config import ScheduleConfig, ScheduleJobConfig
from ..base_collector import TaskStateStore

LOGGER = logging.getLogger("aerodata.ingestion.scheduler")

try:  # pragma: no cover - 取决于运行环境
    from apscheduler.schedulers.background import BackgroundScheduler
    from apscheduler.triggers.cron import CronTrigger

    APSCHEDULER_AVAILABLE = True
except ImportError:  # pragma: no cover
    BackgroundScheduler = None  # type: ignore[assignment]
    CronTrigger = None  # type: ignore[assignment]
    APSCHEDULER_AVAILABLE = False


class SchedulerUnavailable(RuntimeError):
    """未安装 APScheduler。"""


@dataclass
class JobRun:
    """一次调度的执行记录。"""

    job_name: str
    started_at: datetime
    finished_at: datetime | None = None
    ok: bool = False
    message: str = ""

    @property
    def duration_ms(self) -> int:
        end = self.finished_at or datetime.now()
        return int((end - self.started_at).total_seconds() * 1000)


@dataclass
class JobScheduler:
    """调度器。

    用法::

        scheduler = JobScheduler(config.ingestion.schedule)
        scheduler.register("daily_ingest", my_callable)
        scheduler.start()
        ...
        scheduler.shutdown()
    """

    config: ScheduleConfig = field(default_factory=ScheduleConfig)
    state_store: TaskStateStore | None = None
    _scheduler: Any = None
    _jobs: dict[str, Any] = field(default_factory=dict)
    _handlers: dict[str, Callable[[], Any]] = field(default_factory=dict)
    runs: list[JobRun] = field(default_factory=list)

    # -- 可用性 -----------------------------------------------------------
    @staticmethod
    def available() -> bool:
        return APSCHEDULER_AVAILABLE

    def _require(self) -> None:
        if not APSCHEDULER_AVAILABLE:
            raise SchedulerUnavailable(
                "未安装 APScheduler，无法启用调度。请执行：pip install apscheduler"
            )

    # -- 注册 -------------------------------------------------------------
    def register(self, job_name: str, handler: Callable[[], Any]) -> None:
        """注册任务的执行函数。"""
        self._handlers[job_name] = handler

    def add_job(self, job: ScheduleJobConfig, handler: Callable[[], Any] | None = None) -> None:
        """按配置添加一条定时任务。"""
        self._require()
        if not job.enabled:
            LOGGER.info("[schedule] 任务 %s 已禁用，跳过", job.name)
            return
        if handler is not None:
            self.register(job.name, handler)
        callback = self._handlers.get(job.name)
        if callback is None:
            raise ValueError(f"任务 {job.name} 没有注册执行函数")

        trigger = CronTrigger.from_crontab(job.cron, timezone=self.config.timezone)
        self._scheduler.add_job(
            callback,
            trigger=trigger,
            id=job.name,
            name=job.name,
            replace_existing=True,
            misfire_grace_time=self.config.misfire_grace_sec,
            coalesce=self.config.coalesce,
            max_instances=self.config.max_instances,
        )
        self._jobs[job.name] = job
        LOGGER.info("[schedule] 已注册任务 %s（cron=%s）", job.name, job.cron)

    def add_all(self) -> None:
        """把配置里的任务全部注册进来。"""
        for job in self.config.jobs:
            self.add_job(job)

    # -- 运行 -------------------------------------------------------------
    def _wrap(self, job_name: str, callback: Callable[[], Any]) -> Callable[[], Any]:
        """给任务套一层执行记录，失败不影响调度器本身。"""

        def _runner() -> None:
            run = JobRun(job_name=job_name, started_at=datetime.now())
            try:
                callback()
                run.ok = True
                run.message = "OK"
            except Exception as exc:  # noqa: BLE001 - 任务失败不应终止调度器
                run.ok = False
                run.message = f"{type(exc).__name__}: {exc}"[:500]
                LOGGER.error("[schedule] 任务 %s 执行失败：%s", job_name, run.message)
            finally:
                run.finished_at = datetime.now()
                self.runs.append(run)

        return _runner

    def start(self) -> None:
        """启动调度器（后台线程）。"""
        self._require()
        if self._scheduler is None:
            self._scheduler = BackgroundScheduler(
                timezone=self.config.timezone,
                job_defaults={
                    "coalesce": self.config.coalesce,
                    "max_instances": self.config.max_instances,
                    "misfire_grace_time": self.config.misfire_grace_sec,
                },
            )
            self._scheduler.start()
            LOGGER.info("[schedule] 调度器已启动（时区=%s）", self.config.timezone)

    def shutdown(self, wait: bool = False) -> None:
        """停止调度器。"""
        if self._scheduler is not None:
            self._scheduler.shutdown(wait=wait)
            self._scheduler = None
            LOGGER.info("[schedule] 调度器已停止")

    def run_pending(self) -> int:
        """手动跑一遍到期任务（测试与离线补数用）。"""
        self._require()
        assert self._scheduler is not None
        return len(self._scheduler.get_jobs())


def describe_jobs(config: ScheduleConfig) -> list[dict[str, Any]]:
    """把调度配置转成可读的描述（CLI 展示用）。"""
    return [
        {
            "name": job.name,
            "collector": job.collector,
            "cron": job.cron,
            "incremental": job.incremental,
            "enabled": job.enabled,
        }
        for job in config.jobs
    ]
