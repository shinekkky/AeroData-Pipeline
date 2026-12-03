"""监控测试：采集/质量/时效指标与告警去重、恢复。"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from aerodata.monitoring.alert_manager import (
    STATUS_ACKNOWLEDGED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    AlertManager,
    ConsoleNotifier,
    FileNotifier,
    persist_metrics,
)
from aerodata.monitoring.freshness_monitor import collect_freshness_metrics
from aerodata.monitoring.ingestion_monitor import Metric, collect_ingestion_metrics
from aerodata.monitoring.monitor import MonitorConfig, run_inspection
from aerodata.monitoring.quality_monitor import collect_quality_metrics


def _insert_task(db, status: str, started_at: str, **kwargs) -> None:
    db.execute(
        "INSERT INTO ingestion_task_log (task_id, job_name, source_name, source_type, status, "
        "attempt, max_attempts, started_at, finished_at, duration_ms, row_count, "
        "source_fingerprint, changed, error_type, error_msg, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        [
            kwargs.get("task_id", f"t-{started_at}-{status}"),
            "ingest_test",
            kwargs.get("source_name", "simulator"),
            "simulator",
            status,
            kwargs.get("attempt", 1),
            3,
            started_at,
            started_at,
            kwargs.get("duration_ms", 100),
            kwargs.get("row_count", 100),
            kwargs.get("fingerprint", "fp1"),
            1,
            "",
            kwargs.get("error_msg", ""),
            started_at,
        ],
    )


class Test采集指标:
    def test_无任务时给出告警提示(self, db) -> None:
        metrics = collect_ingestion_metrics(db, today=date(2026, 1, 15), lookback_days=7)
        assert metrics
        assert any(m.status == "WARN" for m in metrics)

    def test_成功率计算正确(self, db) -> None:
        today = date(2026, 1, 15)
        stamp = today.isoformat() + " 02:00:00"
        _insert_task(db, "SUCCESS", stamp, task_id="a")
        _insert_task(db, "SUCCESS", stamp, task_id="b")
        _insert_task(db, "FAILED", stamp, task_id="c", error_msg="炸了")
        metrics = collect_ingestion_metrics(db, today=today, lookback_days=7)
        rate = next(m for m in metrics if m.name == "采集成功率")
        assert rate.value == pytest.approx(66.67, abs=0.01)
        assert rate.status == "ALERT"

    def test_跳过算作成功(self, db) -> None:
        today = date(2026, 1, 15)
        stamp = today.isoformat() + " 02:00:00"
        _insert_task(db, "SKIPPED", stamp, task_id="a")
        metrics = collect_ingestion_metrics(db, today=today, lookback_days=7)
        rate = next(m for m in metrics if m.name == "采集成功率")
        assert rate.value == pytest.approx(100.0)

    def test_超时任务被计数(self, db) -> None:
        today = date(2026, 1, 15)
        _insert_task(db, "TIMEOUT", today.isoformat() + " 02:00:00", task_id="a")
        metrics = collect_ingestion_metrics(db, today=today, lookback_days=7)
        timeout = next(m for m in metrics if m.name == "超时任务数")
        assert timeout.value == 1
        assert timeout.status == "ALERT"

    def test_每日采集量按天统计(self, db) -> None:
        today = date(2026, 1, 15)
        _insert_task(db, "SUCCESS", "2026-01-14 02:00:00", task_id="a", row_count=50)
        _insert_task(db, "SUCCESS", "2026-01-15 02:00:00", task_id="b", row_count=80)
        metrics = collect_ingestion_metrics(db, today=today, lookback_days=7)
        daily = [m for m in metrics if m.name == "每日采集量"]
        assert len(daily) == 2
        by_day = {m.dimension_value: m.value for m in daily}
        assert by_day["2026-01-14"] == 50
        assert by_day["2026-01-15"] == 80


class Test质量指标:
    def test_无数据时不崩(self, db) -> None:
        metrics = collect_quality_metrics(db, today=date(2026, 1, 15))
        assert metrics

    def test_缺失率计算(self, db) -> None:
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, created_at, updated_at) "
            "VALUES ('f1','b1','2026-01-15','',  '2026-01-15 00:00:00','2026-01-15 00:00:00')"
        )
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, created_at, updated_at) "
            "VALUES ('f2','b1','2026-01-15','SQ830','2026-01-15 00:00:00','2026-01-15 00:00:00')"
        )
        metrics = collect_quality_metrics(db, today=date(2026, 1, 15))
        missing = next(m for m in metrics if m.name == "航班号缺失率")
        assert missing.value == pytest.approx(50.0)

    def test_重复率在源端统计(self, db) -> None:
        """重复率要看源端：DWD 的 flight_id 是主键，物理上不会重复。"""
        for i in range(2):
            db.execute(
                "INSERT INTO ods_flight (batch_id, source_name, flight_no, airline, "
                "flight_date, dep_airport, arr_airport, row_hash, ingest_time) "
                "VALUES ('b1','sim','SQ830','新航','2026-01-15','新加坡樟宜','上海浦东',?,?)",
                [f"hash-{i}", "2026-01-15 00:00:00"],
            )
        metrics = collect_quality_metrics(db, today=date(2026, 1, 15))
        duplicate = next(m for m in metrics if m.name == "数据重复率")
        assert duplicate.value == pytest.approx(100.0)
        assert duplicate.status == "ALERT"

    def test_明细主键重复数应为零(self, db) -> None:
        """DWD 主键是物理约束，重复数必须恒为 0。"""
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, created_at, updated_at) "
            "VALUES ('f1','b1','2026-01-15','SQ830','2026-01-15 00:00:00','2026-01-15 00:00:00')"
        )
        metrics = collect_quality_metrics(db, today=date(2026, 1, 15))
        unique = next(m for m in metrics if m.name == "明细主键重复数")
        assert unique.value == 0
        assert unique.status == "OK"


class Test时效指标:
    def test_数据滞后天数(self, db) -> None:
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, created_at, updated_at) "
            "VALUES ('f1','b1','2026-01-10','SQ830','2026-01-10 00:00:00','2026-01-10 00:00:00')"
        )
        metrics = collect_freshness_metrics(db, today=date(2026, 1, 15), lag_threshold_days=2)
        lag = next(m for m in metrics if m.name == "数据滞后天数")
        assert lag.value == 5
        assert lag.status == "ALERT"

    def test_空数仓标记告警(self, db) -> None:
        metrics = collect_freshness_metrics(db, today=date(2026, 1, 15))
        lag = next(m for m in metrics if m.name == "数据滞后天数")
        assert lag.status == "ALERT"
        assert lag.value is None

    def test_水位滞后被统计(self, db) -> None:
        db.execute(
            "INSERT INTO etl_watermark (source_name, last_batch_id, last_flight_date, last_run_at, total_rows) "
            "VALUES ('simulator','b1','2026-01-12','2026-01-12 02:00:00',100)"
        )
        metrics = collect_freshness_metrics(db, today=date(2026, 1, 15), lag_threshold_days=2)
        watermark = next(m for m in metrics if m.name == "水位滞后天数")
        assert watermark.value == 3
        assert watermark.dimension_value == "simulator"


class Test告警管理:
    def _metric(self, status: str = "ALERT", value: float = 10.0) -> Metric:
        return Metric(
            group="ingestion",
            name="采集成功率",
            value=value,
            unit="%",
            threshold=95.0,
            status=status,
            message="成功率过低",
            dimension="source_name",
            dimension_value="simulator",
        )

    def test_首次触发产生告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        result = manager.evaluate([self._metric()])
        assert len(result.triggered) == 1
        assert db.count("monitor_alert") == 1

    def test_重复触发不重复告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        manager.evaluate([self._metric()])
        result = manager.evaluate([self._metric()])
        assert len(result.triggered) == 0
        assert len(result.unchanged) == 1
        assert db.count("monitor_alert") == 1

    def test_指标恢复后关闭告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        manager.evaluate([self._metric()])
        result = manager.evaluate([self._metric(status="OK")])
        assert len(result.resolved) == 1
        row = db.fetch_one("SELECT * FROM monitor_alert LIMIT 1")
        assert row["status"] == STATUS_RESOLVED
        assert row["resolved_at"]

    def test_不同维度算不同告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        manager.evaluate([self._metric()])
        other = self._metric()
        other.dimension_value = "other_source"
        result = manager.evaluate([other])
        assert len(result.triggered) == 1
        assert db.count("monitor_alert") == 2

    def test_确认告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        manager.evaluate([self._metric()])
        key = db.fetch_one("SELECT alert_key FROM monitor_alert LIMIT 1")["alert_key"]
        assert manager.acknowledge(key)
        row = db.fetch_one("SELECT * FROM monitor_alert WHERE alert_key = ?", (key,))
        assert row["status"] == STATUS_ACKNOWLEDGED

    def test_正常指标不产生告警(self, db) -> None:
        manager = AlertManager(db, notifiers=[])
        result = manager.evaluate([self._metric(status="OK")])
        assert not result.triggered
        assert db.count("monitor_alert") == 0

    def test_通知通道被调用(self, db, tmp_path) -> None:
        path = tmp_path / "alerts.jsonl"
        manager = AlertManager(db, notifiers=[FileNotifier(path)])
        manager.evaluate([self._metric()])
        assert path.exists()
        assert "采集成功率" in path.read_text(encoding="utf-8")

    def test_通知通道失败不影响主流程(self, db) -> None:
        class _Broken(ConsoleNotifier):
            def send(self, alert):
                raise RuntimeError("通知挂了")

        manager = AlertManager(db, notifiers=[_Broken()])
        result = manager.evaluate([self._metric()])
        assert len(result.triggered) == 1

    def test_指标可落库(self, db) -> None:
        persist_metrics(db, [self._metric()], check_time="2026-01-15 02:00:00")
        row = db.fetch_one("SELECT * FROM monitor_metric LIMIT 1")
        assert row["metric_name"] == "采集成功率"
        assert row["status"] == "ALERT"
        assert row["check_time"] == "2026-01-15 02:00:00"


class Test巡检编排:
    def test_完整巡检产出三组指标(self, db) -> None:
        result = run_inspection(db, MonitorConfig(), today=date(2026, 1, 15))
        groups = {m.group for m in result.metrics}
        assert {"ingestion", "quality", "freshness"} <= groups

    def test_巡检结果可序列化(self, db) -> None:
        result = run_inspection(db, MonitorConfig(), today=date(2026, 1, 15))
        payload = result.as_dict()
        assert "metrics" in payload
        assert "alerts" in payload
