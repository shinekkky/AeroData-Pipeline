"""采集层测试：重试策略、超时、任务状态、源端更新检测、采集器构建。"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest

from aerodata.config import CollectorConfig, RetryConfig
from aerodata.ingestion.base_collector import (
    STATUS_FAILED,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    BaseCollector,
    CollectorTimeout,
    TaskStateStore,
)
from aerodata.ingestion.collectors import build_collector
from aerodata.ingestion.collectors.asean_flights import AseanFlightsCollector
from aerodata.ingestion.retry.retry_handler import (
    NON_RETRYABLE,
    RetryExhaustedError,
    RetryHandler,
    is_retryable,
)
from aerodata.sources.base import SourceBatch


# ---------------------------------------------------------------------------
# 重试
# ---------------------------------------------------------------------------
class Test可重试判定:
    def test_网络类异常可重试(self) -> None:
        assert is_retryable(ConnectionError("连不上"))
        assert is_retryable(TimeoutError("超时"))

    def test_配置类异常不重试(self) -> None:
        assert not is_retryable(ValueError("配置错了"))
        assert not is_retryable(FileNotFoundError("文件不存在"))
        assert not is_retryable(KeyError("缺字段"))

    def test_未知异常默认不重试(self) -> None:
        """未知异常不重试——避免把逻辑错误拖成漫长等待。"""
        assert not is_retryable(RuntimeError("未知问题"))

    def test_不可重试异常都在名单里(self) -> None:
        for exc_type in NON_RETRYABLE:
            assert not is_retryable(exc_type("x"))


class Test重试处理器:
    def test_首次成功不重试(self) -> None:
        handler = RetryHandler(RetryConfig(max_attempts=3))
        calls: list[int] = []

        def _ok() -> str:
            calls.append(1)
            return "成功"

        value, outcome = handler.execute(_ok)
        assert value == "成功"
        assert outcome.attempts == 1
        assert len(calls) == 1

    def test_可重试异常会重试到成功(self) -> None:
        handler = RetryHandler(RetryConfig(max_attempts=3, backoff_base_sec=0))
        calls: list[int] = []

        def _flaky() -> str:
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("抖动")
            return "第三次成功"

        value, outcome = handler.execute(_flaky)
        assert value == "第三次成功"
        assert outcome.attempts == 3
        assert len(calls) == 3

    def test_不可重试异常立即失败(self) -> None:
        handler = RetryHandler(RetryConfig(max_attempts=3, backoff_base_sec=0))
        calls: list[int] = []

        def _bad() -> str:
            calls.append(1)
            raise ValueError("配置错了")

        with pytest.raises(RetryExhaustedError):
            handler.execute(_bad)
        assert len(calls) == 1

    def test_重试耗尽抛异常并保留原始异常(self) -> None:
        handler = RetryHandler(RetryConfig(max_attempts=2, backoff_base_sec=0))

        def _always_fail() -> str:
            raise ConnectionError("一直连不上")

        with pytest.raises(RetryExhaustedError) as excinfo:
            handler.execute(_always_fail)
        assert excinfo.value.attempts == 2
        assert isinstance(excinfo.value.last_error, ConnectionError)

    def test_退避时间指数增长并封顶(self) -> None:
        config = RetryConfig(backoff_base_sec=2.0, multiplier=2.0, backoff_max_sec=10.0)
        assert config.delay_for(1) == 2.0
        assert config.delay_for(2) == 4.0
        assert config.delay_for(3) == 8.0
        assert config.delay_for(10) == 10.0  # 封顶


# ---------------------------------------------------------------------------
# 采集器基类
# ---------------------------------------------------------------------------
class _StubCollector(BaseCollector):
    """测试用采集器：按脚本返回数据或抛异常。"""

    collector_type = "stub"

    def __init__(self, config, state_store=None, retry_config=None, script=None):
        super().__init__(config, state_store, retry_config)
        self.script = script or (lambda since: SourceBatch(self.name, [], origin="stub"))
        self.calls: list[date | None] = []

    def do_collect(self, since: date | None = None) -> SourceBatch:
        self.calls.append(since)
        return self.script(since)


def _config(**overrides) -> CollectorConfig:
    base = {"name": "stub", "type": "stub", "timeout_sec": 5}
    base.update(overrides)
    return CollectorConfig(**base)


class Test采集器基类:
    def test_成功采集记录状态(self, db) -> None:
        collector = _StubCollector(
            _config(),
            state_store=TaskStateStore(db),
            script=lambda since: SourceBatch("stub", [{"flight_no": "SQ830"}]),
        )
        result = collector.collect()
        assert result.state.status == STATUS_SUCCESS
        assert result.state.row_count == 1
        assert result.state.duration_ms is not None
        assert db.count("ingestion_task_log") == 1

    def test_任务状态先落库再干活(self, db) -> None:
        """状态先写，进程崩了也能看出跑到一半。"""
        store = TaskStateStore(db)

        def _boom(since):
            raise RuntimeError("采集端炸了")

        collector = _StubCollector(_config(), state_store=store, script=_boom)
        with pytest.raises(RetryExhaustedError):
            collector.collect()
        row = db.fetch_one("SELECT * FROM ingestion_task_log ORDER BY started_at DESC LIMIT 1")
        assert row["status"] == STATUS_FAILED
        assert "采集端炸了" in row["error_msg"]

    def test_超时判定为失败(self, db) -> None:
        import time

        def _slow(since):
            time.sleep(2)
            return SourceBatch("stub", [])

        collector = _StubCollector(
            _config(timeout_sec=1),
            state_store=TaskStateStore(db),
            retry_config=RetryConfig(max_attempts=1),
            script=_slow,
        )
        with pytest.raises(RetryExhaustedError) as excinfo:
            collector.collect()
        assert isinstance(excinfo.value.last_error, CollectorTimeout)

    def test_源指纹未变化则跳过(self, db) -> None:
        store = TaskStateStore(db)
        script = lambda since: SourceBatch("stub", [{"flight_no": "SQ830"}])

        first = _StubCollector(_config(), state_store=store, script=script)
        first.collect()

        second = _StubCollector(_config(), state_store=store, script=script)
        result = second.collect()
        assert result.state.status == STATUS_SKIPPED
        assert result.state.changed is False

    def test_源指纹变化则正常采集(self, db) -> None:
        store = TaskStateStore(db)
        first = _StubCollector(
            _config(),
            state_store=store,
            script=lambda since: SourceBatch("stub", [{"flight_no": "SQ830"}]),
        )
        first.collect()

        second = _StubCollector(
            _config(),
            state_store=store,
            script=lambda since: SourceBatch("stub", [{"flight_no": "SQ831"}]),
        )
        result = second.collect()
        assert result.state.status == STATUS_SUCCESS
        assert result.state.changed is True

    def test_跳过时不写状态为成功(self, db) -> None:
        """SKIPPED 也算正常结束，不能记成失败。"""
        store = TaskStateStore(db)
        script = lambda since: SourceBatch("stub", [{"a": 1}])
        _StubCollector(_config(), state_store=store, script=script).collect()
        _StubCollector(_config(), state_store=store, script=script).collect()
        statuses = [
            r["status"] for r in db.fetch_all("SELECT status FROM ingestion_task_log")
        ]
        assert STATUS_SUCCESS in statuses
        assert STATUS_SKIPPED in statuses
        assert STATUS_FAILED not in statuses


# ---------------------------------------------------------------------------
# 采集器构建
# ---------------------------------------------------------------------------
class Test采集器构建:
    def test_按类型构建(self) -> None:
        collector = build_collector(
            _config(name="sim", type="simulator", routes_file="data/reference/routes_daily.json")
        )
        assert collector.collector_type == "simulator"

    def test_未知类型报错(self) -> None:
        with pytest.raises(ValueError, match="未知的采集器类型"):
            build_collector(_config(type="nope"))

    def test_配置外置_路径可覆盖(self) -> None:
        cfg = CollectorConfig.from_dict(
            {"name": "x", "type": "csv", "path": "data/sample", "args": ["--a", "--b"]}
        )
        assert cfg.path == "data/sample"
        assert cfg.args == ("--a", "--b")


class Test上游采集器适配:
    def _write_result(self, tmp_path: Path, payload: dict) -> Path:
        path = tmp_path / "flights_result_worker_0.json"
        path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        return path

    def test_读取上游结果文件(self, tmp_path: Path) -> None:
        path = self._write_result(
            tmp_path,
            {
                "module": "asean",
                "generated_at": "2026-01-15T08:30:00",
                "count": 1,
                "flights": [
                    {
                        "flight_no": "SQ830",
                        "airline": "新加坡航空",
                        "dep_airport": "新加坡樟宜",
                        "arr_airport": "上海浦东",
                        "status": "已到达",
                    }
                ],
            },
        )
        collector = AseanFlightsCollector(
            CollectorConfig(
                name="asean",
                type="asean_script",
                read_mode="json",
                result_file=str(path),
                run_upstream=False,
            )
        )
        batch = collector.do_collect()
        assert batch.row_count == 1
        record = batch.records[0]
        assert record["flight_no"] == "SQ830"
        # 上游结果文件里没有 flight_date，用生成时间补上
        assert record["flight_date"] == "2026-01-15"

    def test_结果文件缺失时报错(self, tmp_path: Path) -> None:
        collector = AseanFlightsCollector(
            CollectorConfig(
                name="asean",
                type="asean_script",
                read_mode="json",
                result_file=str(tmp_path / "不存在.json"),
                run_upstream=False,
            )
        )
        with pytest.raises(FileNotFoundError):
            collector.do_collect()
