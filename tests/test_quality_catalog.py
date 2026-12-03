"""质量目录与规则评估测试。

重点验证两条"诚实性"约束：
1. 依赖外部真值的 Accuracy 规则必须记为 SKIPPED，不能记成 PASS；
2. 错误率必须按"有问题的行"算，不能按"异常条数"算到 1 以上。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from aerodata.quality.catalog import (
    ALL_DIMENSIONS,
    DIM_ACCURACY,
    DIM_COMPLETENESS,
    DIM_UNIQUENESS,
    RULE_SPECS,
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_SKIPPED,
    STATUS_WARN,
    active_specs,
    get_spec,
    reference_specs,
    specs_by_dimension,
)
from aerodata.quality.evaluator import evaluate_rules, persist_results
from aerodata.quality.rules import ALL_RULES, Anomaly, check_batch, check_row

from .conftest import make_record


class Test规则目录:
    def test_每个已实现规则都在目录里登记(self) -> None:
        """目录必须覆盖所有实际执行的规则，否则错误率统计会漏。"""
        for rule in ALL_RULES:
            assert rule.code in RULE_SPECS, f"{rule.code} 未登记到质量目录"

    def test_目录里没有多余规则(self) -> None:
        codes = {r.code for r in ALL_RULES}
        extra = set(RULE_SPECS) - codes - {"DATA_FRESHNESS_LAG", "SCHEDULE_ACCURACY", "ACTUAL_TIME_ACCURACY"}
        assert not extra, f"目录里有未实现的规则：{extra}"

    def test_每条规则元数据完整(self) -> None:
        for spec in RULE_SPECS.values():
            assert spec.rule_id.startswith("DQ-")
            assert spec.dimension in ALL_DIMENSIONS
            assert spec.table_name
            assert spec.field_name
            assert spec.severity in {"ERROR", "WARN", "INFO"}
            assert 0 < spec.threshold <= 1
            assert spec.description

    def test_规则编号唯一(self) -> None:
        ids = [s.rule_id for s in RULE_SPECS.values()]
        assert len(ids) == len(set(ids))

    def test_六个维度都有覆盖(self) -> None:
        grouped = specs_by_dimension()
        for dimension in ALL_DIMENSIONS:
            assert grouped.get(dimension), f"{dimension} 维度下没有规则"


class Test准确性维度的诚实性:
    def test_准确性规则依赖外部真值(self) -> None:
        accuracy = [s for s in RULE_SPECS.values() if s.dimension == DIM_ACCURACY]
        assert accuracy, "准确性维度应当登记规则"
        for spec in accuracy:
            assert spec.requires_reference is True
            assert spec.reference_note, f"{spec.rule_id} 应说明需要什么参照数据"

    def test_没有外部真值时准确性记为跳过(self) -> None:
        """最关键的一条：没查 ≠ 查过了没问题。"""
        summary = evaluate_rules([], checked_rows=100, check_id="c1")
        accuracy_results = [r for r in summary.results if r.dimension == DIM_ACCURACY]
        assert accuracy_results
        for result in accuracy_results:
            assert result.status == STATUS_SKIPPED
            assert result.status != STATUS_PASS
            assert "未评估" in result.message

    def test_可评估规则不包含准确性(self) -> None:
        for spec in active_specs():
            assert spec.dimension != DIM_ACCURACY

    def test_外部真值规则单独列出(self) -> None:
        assert len(reference_specs()) == len(
            [s for s in RULE_SPECS.values() if s.requires_reference]
        )


class Test规则评估:
    def test_干净数据全部通过(self) -> None:
        summary = evaluate_rules([], checked_rows=100, check_id="c1")
        assert not summary.failed
        assert not summary.warned
        assert summary.overall_status == STATUS_PASS

    def test_错误率按行算不是按异常条数算(self) -> None:
        """一行缺三个字段会产生 3 条异常，但错误率必须按 1 行算。"""
        anomalies = [
            Anomaly(rule_code="MISSING_REQUIRED_FIELD", rule_name="必填字段缺失",
                    severity="ERROR", field_name="flight_no", flight_id="f1")
            for _ in range(3)
        ]
        summary = evaluate_rules(anomalies, checked_rows=100, check_id="c1")
        result = next(r for r in summary.results if r.rule_code == "MISSING_REQUIRED_FIELD")
        assert result.error_count == 3
        assert result.affected_rows == 1
        assert result.error_rate == pytest.approx(0.01)

    def test_错误率不超过一(self) -> None:
        """错误率是比率，封顶 100%；真实计数写在 message 里不丢。"""
        anomalies = [
            Anomaly(rule_code="MISSING_REQUIRED_FIELD", rule_name="必填字段缺失",
                    severity="ERROR", field_name="a", flight_id=f"f{i}")
            for i in range(10)
        ]
        summary = evaluate_rules(anomalies, checked_rows=5, check_id="c1")
        for result in summary.results:
            assert 0.0 <= result.error_rate <= 1.0

    def test_超阈值判失败(self) -> None:
        """5% 的必填缺失率 > 1% 阈值 → FAIL。"""
        anomalies = [
            Anomaly(rule_code="MISSING_REQUIRED_FIELD", rule_name="必填字段缺失",
                    severity="ERROR", field_name="flight_no", flight_id=f"f{i}")
            for i in range(10)
        ]
        summary = evaluate_rules(anomalies, checked_rows=100, check_id="c1")
        result = next(r for r in summary.results if r.rule_code == "MISSING_REQUIRED_FIELD")
        assert result.error_rate == pytest.approx(0.10)
        assert result.status == STATUS_FAIL

    def test_略超阈值判警告(self) -> None:
        anomalies = [
            Anomaly(rule_code="MISSING_REQUIRED_FIELD", rule_name="必填字段缺失",
                    severity="ERROR", field_name="flight_no", flight_id="f1"),
            Anomaly(rule_code="MISSING_REQUIRED_FIELD", rule_name="必填字段缺失",
                    severity="ERROR", field_name="flight_no", flight_id="f2"),
        ]
        summary = evaluate_rules(anomalies, checked_rows=100, check_id="c1")
        result = next(r for r in summary.results if r.rule_code == "MISSING_REQUIRED_FIELD")
        # 2% > 1% 阈值，但不超过 2 倍 → WARN
        assert result.status == STATUS_WARN

    def test_时效性规则按滞后天数判定(self) -> None:
        summary = evaluate_rules(
            [], checked_rows=10, check_id="c1",
            freshness_lag_days=0.5, max_flight_date=date(2026, 1, 15),
        )
        result = next(r for r in summary.results if r.rule_code == "DATA_FRESHNESS_LAG")
        assert result.status == STATUS_PASS
        assert "滞后" in result.message

    def test_时效性超阈值判警告(self) -> None:
        """滞后 1.5 天：超过 1 天阈值，但不到 2 倍 → WARN。"""
        summary = evaluate_rules(
            [], checked_rows=10, check_id="c1",
            freshness_lag_days=1.5, max_flight_date=date(2026, 1, 10),
        )
        result = next(r for r in summary.results if r.rule_code == "DATA_FRESHNESS_LAG")
        assert result.status == STATUS_WARN

    def test_时效性严重滞后判失败(self) -> None:
        summary = evaluate_rules(
            [], checked_rows=10, check_id="c1",
            freshness_lag_days=5.0, max_flight_date=date(2026, 1, 10),
        )
        result = next(r for r in summary.results if r.rule_code == "DATA_FRESHNESS_LAG")
        assert result.status == STATUS_FAIL

    def test_时效性无数据时跳过(self) -> None:
        summary = evaluate_rules([], checked_rows=10, check_id="c1", freshness_lag_days=None)
        result = next(r for r in summary.results if r.rule_code == "DATA_FRESHNESS_LAG")
        assert result.status == STATUS_SKIPPED

    def test_按维度汇总(self) -> None:
        summary = evaluate_rules([], checked_rows=100, check_id="c1")
        grouped = summary.by_dimension()
        assert DIM_COMPLETENESS in grouped
        assert DIM_ACCURACY in grouped
        assert grouped[DIM_ACCURACY]["skipped"] >= 1

    def test_结果可落库(self, db) -> None:
        summary = evaluate_rules([], checked_rows=100, check_id="chk-1")
        written = persist_results(db, summary)
        assert written == len(summary.results)
        row = db.fetch_one("SELECT * FROM dq_rule_result WHERE rule_id = 'DQ-C-001'")
        assert row is not None
        assert row["check_id"] == "chk-1"
        assert row["dimension"] == DIM_COMPLETENESS
        assert row["status"] in {STATUS_PASS, STATUS_WARN, STATUS_FAIL, STATUS_SKIPPED}

    def test_重复落库不重复写(self, db) -> None:
        summary = evaluate_rules([], checked_rows=100, check_id="chk-2")
        persist_results(db, summary)
        before = db.count("dq_rule_result", "check_id = ?", ("chk-2",))
        persist_results(db, summary)
        after = db.count("dq_rule_result", "check_id = ?", ("chk-2",))
        assert before == after


class Test目录与实现一致:
    def test_规则名一致(self) -> None:
        for rule in ALL_RULES:
            spec = get_spec(rule.code)
            assert spec.name == rule.name
            assert spec.severity == rule.severity

    def test_阈值与规则类型已登记(self) -> None:
        spec = get_spec("DUPLICATE_FLIGHT")
        assert spec.dimension == DIM_UNIQUENESS
        assert spec.scope == "batch"
