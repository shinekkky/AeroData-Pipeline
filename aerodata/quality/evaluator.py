"""质量规则评估器。

把"逐条异常"聚合成"规则级结论"：每条规则算出错误数、错误率，
与目录里登记的阈值比对，给出 PASS / WARN / FAIL 判定。

三者的区别值得说清楚：

============  ==========================  ==========================
产物          粒度                        用途
============  ==========================  ==========================
异常明细      一条脏数据一个异常          排查具体哪条数据有问题
规则结果      一条规则一次检查一个结论      判断整体质量是否达标
质量报告      一次运行一份汇总            给人看 / 给看板用
============  ==========================  ==========================

依赖外部真值的规则状态是 **SKIPPED** 而不是 PASS——
"没查"不等于"查过没问题"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Sequence

from ..db.engine import Database
from .catalog import (
    STATUS_FAIL,
    STATUS_PASS,
    STATUS_SKIPPED,
    STATUS_WARN,
    RuleSpec,
    active_specs,
    reference_specs,
)
from .rules import Anomaly


@dataclass
class RuleResult:
    """一条规则在一次检查中的结论。

    三个计数的含义不一样，别混：

    * ``checked_count`` —— 被检查的行数（分母）
    * ``error_count``   —— 命中的**异常条数**（一条脏数据可能命中多个字段，
      所以它可能大于行数）
    * ``affected_rows`` —— 真正**有问题的行数**（同一行只算一次）

    ``error_rate`` 用 ``affected_rows / checked_count``——行级错误率，
    天然落在 0~1 之间，可以直接和阈值比。

    注意 ``threshold`` 的单位随规则类型而变：比率类规则是比率，
    时效性规则是**天**（阈值 1.0 表示允许滞后 1 天）。
    """

    rule_id: str
    rule_code: str
    rule_name: str
    dimension: str
    rule_type: str
    table_name: str
    field_name: str
    severity: str
    threshold: float
    checked_count: int
    error_count: int
    affected_rows: int = 0
    error_rate: float = 0.0
    status: str = STATUS_PASS
    check_time: str = ""
    message: str = ""

    def as_row(self, check_id: str, created_at: str) -> list[Any]:
        return [
            check_id,
            self.rule_id,
            self.rule_name,
            self.dimension,
            self.rule_type,
            self.table_name,
            self.field_name,
            self.severity,
            self.threshold,
            self.checked_count,
            self.error_count,
            self.affected_rows,
            self.error_rate,
            self.status,
            self.check_time,
            created_at,
        ]

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "rule_code": self.rule_code,
            "rule_name": self.rule_name,
            "dimension": self.dimension,
            "rule_type": self.rule_type,
            "table_name": self.table_name,
            "field_name": self.field_name,
            "severity": self.severity,
            "threshold": self.threshold,
            "checked_count": self.checked_count,
            "error_count": self.error_count,
            "affected_rows": self.affected_rows,
            "error_rate": self.error_rate,
            "status": self.status,
            "check_time": self.check_time,
            "message": self.message,
        }


#: 规则结果表写入列
RULE_RESULT_COLUMNS: tuple[str, ...] = (
    "check_id",
    "rule_id",
    "rule_name",
    "dimension",
    "rule_type",
    "table_name",
    "field_name",
    "severity",
    "threshold",
    "checked_count",
    "error_count",
    "affected_rows",
    "error_rate",
    "status",
    "check_time",
    "created_at",
)

#: 规则状态 → 维度汇总里的计数字段名
_STATUS_BUCKET: dict[str, str] = {
    STATUS_PASS: "passed",
    STATUS_WARN: "warned",
    STATUS_FAIL: "failed",
    STATUS_SKIPPED: "skipped",
}


@dataclass
class EvaluationSummary:
    """一次质量评估的整体结论。"""

    check_id: str
    results: list[RuleResult] = field(default_factory=list)
    checked_rows: int = 0

    @property
    def failed(self) -> list[RuleResult]:
        return [r for r in self.results if r.status == STATUS_FAIL]

    @property
    def warned(self) -> list[RuleResult]:
        return [r for r in self.results if r.status == STATUS_WARN]

    @property
    def passed(self) -> list[RuleResult]:
        return [r for r in self.results if r.status == STATUS_PASS]

    @property
    def skipped(self) -> list[RuleResult]:
        return [r for r in self.results if r.status == STATUS_SKIPPED]

    @property
    def overall_status(self) -> str:
        if self.failed:
            return STATUS_FAIL
        if self.warned:
            return STATUS_WARN
        # 没有实际执行任何检查（空批次 / 全部依赖外部真值）时，
        # "没查"不能算"查过没问题"，整体结论同样是 SKIPPED。
        if not self.results or all(r.status == STATUS_SKIPPED for r in self.results):
            return STATUS_SKIPPED
        return STATUS_PASS

    def by_dimension(self) -> dict[str, dict[str, Any]]:
        """按质量维度汇总。"""
        grouped: dict[str, dict[str, Any]] = {}
        for result in self.results:
            bucket = grouped.setdefault(
                result.dimension,
                {"checked": 0, "error": 0, "failed": 0, "warned": 0, "passed": 0, "skipped": 0},
            )
            bucket["checked"] += result.checked_count
            bucket["error"] += result.error_count
            bucket[_STATUS_BUCKET[result.status]] += 1
        for bucket in grouped.values():
            bucket["error_rate"] = (
                round(bucket["error"] / bucket["checked"], 6) if bucket["checked"] else 0.0
            )
        return grouped


def _judge(spec: RuleSpec, error_rate: float) -> str:
    """按阈值与严重度判定规则状态。

    * 错误率不超阈值 → PASS
    * 超阈值但不超过阈值的 2 倍 → WARN
    * 超过 2 倍 → FAIL
    """
    if error_rate <= spec.threshold:
        return STATUS_PASS
    if error_rate <= spec.threshold * 2:
        return STATUS_WARN
    return STATUS_FAIL


def _judge_days(spec: RuleSpec, lag_days: float) -> str:
    """时效性规则的阈值单位是**天**而不是比率，不能走比率那套判定。"""
    if lag_days <= spec.threshold:
        return STATUS_PASS
    if lag_days <= spec.threshold * 2:
        return STATUS_WARN
    return STATUS_FAIL


def evaluate_rules(
    anomalies: Sequence[Anomaly],
    checked_rows: int,
    check_id: str = "",
    now: datetime | None = None,
    freshness_lag_days: float | None = None,
    max_flight_date: date | None = None,
    today: date | None = None,
) -> EvaluationSummary:
    """把异常聚合成规则级结论。

    ``freshness_lag_days`` 为批次数据落后当前日期的天数；
    给了就评估时效性规则，没给则该规则记为 SKIPPED（无从判断）。
    """
    from .catalog import RULE_SPECS

    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    summary = EvaluationSummary(check_id=check_id, checked_rows=checked_rows)

    # 异常按规则编码归类，同时统计受影响的行数
    errors: dict[str, int] = {}
    affected: dict[str, set[str]] = {}
    for anomaly in anomalies:
        errors[anomaly.rule_code] = errors.get(anomaly.rule_code, 0) + 1
        affected.setdefault(anomaly.rule_code, set()).add(
            anomaly.flight_id or anomaly.flight_no or anomaly.field_name
        )

    for spec in active_specs():
        # 时效性规则单独评估（阈值单位是天，且需要批次的日期范围），
        # 不能混进这个通用循环，否则会重复出一条结论。
        if spec.code == "DATA_FRESHNESS_LAG":
            continue
        error_count = errors.get(spec.code, 0)
        rows_hit = len(affected.get(spec.code, ()))
        # 分母统一是"被检查的行数"。scope 只决定检查怎么跑（逐行还是整批），
        # 不改变错误率的口径——否则批级规则会拿"批次数"当分母，
        # 错误率直接变成 2300% 这种没法解读的数。
        denominator = max(1, checked_rows)
        # 行级错误率按"有问题的行"算，而不是按"异常条数"算——
        # MISSING_REQUIRED_FIELD 一行能命中三个字段，用异常数当分子会把
        # 错误率算到 1 以上，也就没法和阈值比了。
        # 封顶到 1：这是比率，超过 100% 的"错误率"没法解读；
        # 真实计数仍然原样写在 message 里。
        error_rate = min(1.0, rows_hit / denominator)
        # 空批次没有可检查的记录：记为 SKIPPED 而不是 PASS，
        # 避免"0 行数据"被当成"全部通过"；分母/被检查数也保持 0。
        if checked_rows <= 0:
            status = STATUS_SKIPPED
            checked_count = 0
            message = "本批次没有可检查的记录，未评估"
        else:
            status = _judge(spec, error_rate)
            checked_count = denominator
            message = (
                f"命中 {error_count} 条，影响 {rows_hit} 行，"
                f"错误率 {error_rate:.4%}（阈值 {spec.threshold:.4%}）"
            )
        summary.results.append(
            RuleResult(
                rule_id=spec.rule_id,
                rule_code=spec.code,
                rule_name=spec.name,
                dimension=spec.dimension,
                rule_type=spec.rule_type,
                table_name=spec.table_name,
                field_name=spec.field_name,
                severity=spec.severity,
                threshold=spec.threshold,
                checked_count=checked_count,
                error_count=error_count,
                affected_rows=rows_hit,
                error_rate=round(error_rate, 6),
                status=status,
                check_time=stamp,
                message=message,
            )
        )

    # 时效性规则：数据最新日期离今天多久
    freshness_spec = RULE_SPECS.get("DATA_FRESHNESS_LAG")
    if freshness_spec is not None:
        if freshness_lag_days is None:
            summary.results.append(
                RuleResult(
                    rule_id=freshness_spec.rule_id,
                    rule_code=freshness_spec.code,
                    rule_name=freshness_spec.name,
                    dimension=freshness_spec.dimension,
                    rule_type=freshness_spec.rule_type,
                    table_name=freshness_spec.table_name,
                    field_name=freshness_spec.field_name,
                    severity=freshness_spec.severity,
                    threshold=freshness_spec.threshold,
                    checked_count=1,
                    error_count=0,
                    error_rate=0.0,
                    status=STATUS_SKIPPED,
                    check_time=stamp,
                    message="未提供批次数据日期范围，无法评估时效性",
                )
            )
        else:
            over = freshness_lag_days > freshness_spec.threshold
            summary.results.append(
                RuleResult(
                    rule_id=freshness_spec.rule_id,
                    rule_code=freshness_spec.code,
                    rule_name=freshness_spec.name,
                    dimension=freshness_spec.dimension,
                    rule_type=freshness_spec.rule_type,
                    table_name=freshness_spec.table_name,
                    field_name=freshness_spec.field_name,
                    severity=freshness_spec.severity,
                    threshold=freshness_spec.threshold,
                    checked_count=1,
                    error_count=1 if over else 0,
                    # 错误率口径与其他规则保持一致（0 或 1）；滞后天数放在 message 里，
                    # 因为这条规则的 threshold 单位是"天"而不是比率。
                    error_rate=1.0 if over else 0.0,
                    status=_judge_days(freshness_spec, freshness_lag_days),
                    check_time=stamp,
                    message=(
                        f"批次最新航班日期 {max_flight_date}，"
                        f"滞后 {freshness_lag_days:.1f} 天（阈值 {freshness_spec.threshold} 天）"
                    ),
                )
            )

    # 依赖外部真值的规则：明确标为 SKIPPED
    for spec in reference_specs():
        summary.results.append(
            RuleResult(
                rule_id=spec.rule_id,
                rule_code=spec.code,
                rule_name=spec.name,
                dimension=spec.dimension,
                rule_type=spec.rule_type,
                table_name=spec.table_name,
                field_name=spec.field_name,
                severity=spec.severity,
                threshold=spec.threshold,
                checked_count=0,
                error_count=0,
                error_rate=0.0,
                status=STATUS_SKIPPED,
                check_time=stamp,
                message=f"缺少外部真值数据，未评估：{spec.reference_note}",
            )
        )

    return summary


def persist_results(db: Database, summary: EvaluationSummary, now: datetime | None = None) -> int:
    """把规则结果写入 ``dq_rule_result``。"""
    if not summary.results:
        return 0
    created_at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    check_id = summary.check_id or f"check_{created_at}"
    values = [r.as_row(check_id, created_at) for r in summary.results]
    db.insert_ignore(
        "dq_rule_result",
        RULE_RESULT_COLUMNS,
        values,
        key_columns=["check_id", "rule_id"],
    )
    return len(values)


def load_results(
    db: Database, check_id: str | None = None, limit: int = 0
) -> list[dict[str, Any]]:
    """读回规则结果（报告与监控用）。"""
    where = ""
    params: list[Any] = []
    if check_id:
        where = " WHERE check_id = ?"
        params.append(check_id)
    sql = (
        "SELECT check_id, rule_id, rule_name, dimension, rule_type, table_name, field_name, "
        "severity, threshold, checked_count, error_count, affected_rows, error_rate, "
        "status, check_time FROM dq_rule_result"
        f"{where} ORDER BY check_time DESC, rule_id"
    )
    if limit:
        sql += f" LIMIT {int(limit)}"
    return db.fetch_all(sql, params)
