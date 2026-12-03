"""数仓模型一致性审计测试。"""

from __future__ import annotations

import json
from datetime import datetime

from aerodata.metadata.model_audit import (
    SEVERITY_ERROR,
    SEVERITY_WARN,
    format_audit_report,
    run_model_audit,
)

from .conftest import make_record
from .test_pipeline import run


def _clean_run(db, pipeline_config):
    return run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])


def _check(report, check_id):
    return next(check for check in report.checks if check.check_id == check_id)


class TestModelAuditClean:
    def test_干净数据无错误无警告(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        report = run_model_audit(db)
        assert report.ok
        assert report.errors == []
        assert report.warnings == []

    def test_汇总对账全部通过(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        report = run_model_audit(db)
        aggregate = [check for check in report.checks if check.category == "aggregate"]
        assert aggregate
        assert all(check.passed for check in aggregate), [
            (check.check_id, check.detail) for check in aggregate if not check.passed
        ]

    def test_报告可序列化(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        payload = run_model_audit(db).as_dict()
        assert json.loads(json.dumps(payload, default=str))["ok"] is True


class TestAggregateReconciliation:
    def test_DWS被篡改会被发现(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        db.execute("UPDATE dws_flight_daily SET flight_cnt = flight_cnt + 1")
        report = run_model_audit(db)
        assert not report.ok
        check = _check(report, "AGG-001")
        assert not check.passed
        assert check.severity == SEVERITY_ERROR

    def test_ADS被篡改会被发现(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        db.execute("UPDATE ads_network_daily SET flight_cnt = flight_cnt + 1")
        report = run_model_audit(db)
        assert not report.ok
        assert not _check(report, "AGG-008").passed
        assert not _check(report, "AGG-012").passed

    def test_区域OD被篡改会被发现(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        before = db.count("ads_region_flow_daily")
        assert before >= 1
        db.execute("DELETE FROM ads_region_flow_daily")
        report = run_model_audit(db)
        assert not report.ok
        assert not _check(report, "AGG-011").passed


class TestDimensionAndFactChecks:
    def test_脏数据只产生警告不产生硬错误(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(dep_airport="某某国际机场")])
        report = run_model_audit(db)
        assert report.ok, [check.check_id for check in report.errors]
        warning_ids = {check.check_id for check in report.warnings}
        assert "FACT-008" in warning_ids
        assert all(check.severity == SEVERITY_WARN for check in report.warnings)

    def test_别名遮蔽其他机场会被发现(self, db) -> None:
        airports = db.fetch_all(
            "SELECT airport_code, airport_name, airport_name_norm FROM dim_airport "
            "ORDER BY airport_code LIMIT 2"
        )
        first, second = airports[0], airports[1]
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.upsert(
            "dim_airport_alias",
            ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
            [[
                second["airport_name"],
                second["airport_name_norm"],
                first["airport_code"],
                "test-shadow",
                stamp,
                stamp,
            ]],
            key_columns=["alias_name_norm"],
        )
        report = run_model_audit(db)
        assert not report.ok
        assert not _check(report, "DIM-003").passed

    def test_机场缺少区域归属会被发现(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        country_code = db.scalar(
            "SELECT country_code FROM dim_airport WHERE country_code <> '' LIMIT 1"
        )
        db.execute("DELETE FROM dim_region WHERE country_code = ?", [country_code])
        report = run_model_audit(db)
        assert not report.ok
        assert not _check(report, "DIM-007").passed

    def test_日期维度缺失会告警(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        db.execute("DELETE FROM dim_date WHERE full_date = '2026-01-15'")
        report = run_model_audit(db)
        check = _check(report, "DIM-008")
        assert not check.passed
        assert check.severity == SEVERITY_WARN
        assert report.ok  # 日期补齐缺口是警告，不是硬错误

    def test_报告格式化包含失败项(self, db, pipeline_config) -> None:
        _clean_run(db, pipeline_config)
        db.execute("UPDATE dws_flight_daily SET flight_cnt = flight_cnt + 1")
        text = format_audit_report(run_model_audit(db))
        assert "AGG-001" in text
        assert "[XX]" in text
