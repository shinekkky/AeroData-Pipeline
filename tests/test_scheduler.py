"""调度器测试。

APScheduler 是可选依赖，所以这里的用例在没装时整体跳过——
核心流水线不依赖它，缺库时调度器只给出安装提示。
"""

from __future__ import annotations

import pytest

from aerodata.config import ScheduleConfig, ScheduleJobConfig
from aerodata.ingestion.scheduler import (
    APSCHEDULER_AVAILABLE,
    JobScheduler,
    SchedulerUnavailable,
    describe_jobs,
)

pytestmark = pytest.mark.skipif(
    not APSCHEDULER_AVAILABLE, reason="未安装 APScheduler，跳过调度相关测试"
)


class Test调度器:
    def test_注册任务(self) -> None:
        scheduler = JobScheduler(ScheduleConfig())
        scheduler.register("job_a", lambda: None)
        scheduler.start()
        try:
            scheduler.add_job(ScheduleJobConfig(name="job_a", cron="0 2 * * *"))
            assert scheduler._jobs["job_a"].name == "job_a"
        finally:
            scheduler.shutdown()

    def test_未注册处理函数时报错(self) -> None:
        scheduler = JobScheduler(ScheduleConfig())
        scheduler.start()
        try:
            with pytest.raises(ValueError, match="没有注册执行函数"):
                scheduler.add_job(ScheduleJobConfig(name="缺失", cron="0 2 * * *"))
        finally:
            scheduler.shutdown()

    def test_禁用的任务被跳过(self) -> None:
        scheduler = JobScheduler(ScheduleConfig())
        scheduler.start()
        try:
            scheduler.add_job(
                ScheduleJobConfig(name="off", cron="0 2 * * *", enabled=False),
                lambda: None,
            )
            assert "off" not in scheduler._jobs
        finally:
            scheduler.shutdown()

    def test_任务异常不影响调度器(self) -> None:
        """任务失败只记录，不能把调度器带崩。"""
        scheduler = JobScheduler(ScheduleConfig())

        def _boom() -> None:
            raise RuntimeError("任务炸了")

        wrapped = scheduler._wrap("job_a", _boom)
        wrapped()
        assert scheduler.runs
        assert scheduler.runs[0].ok is False
        assert "任务炸了" in scheduler.runs[0].message

    def test_任务成功被记录(self) -> None:
        scheduler = JobScheduler(ScheduleConfig())
        scheduler._wrap("job_a", lambda: None)()
        assert scheduler.runs[0].ok is True
        assert scheduler.runs[0].duration_ms >= 0

    def test_配置可转成描述(self) -> None:
        config = ScheduleConfig(
            jobs=(ScheduleJobConfig(name="j1", collector="c1", cron="0 2 * * *"),)
        )
        described = describe_jobs(config)
        assert described[0]["name"] == "j1"
        assert described[0]["collector"] == "c1"

    def test_停掉调度器是幂等的(self) -> None:
        scheduler = JobScheduler(ScheduleConfig())
        scheduler.shutdown()
        scheduler.shutdown()
