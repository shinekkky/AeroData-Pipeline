"""数仓模型一致性审计。

三层检查：

* **维度完整性** —— 维度主键/别名/航线外键/区域归属/日期覆盖
* **事实一致性** —— flight_id 唯一、日期有效、起降机场不同、时间顺序合理
* **汇总对账** —— DWD ↔ DWS ↔ ADS 按各自粒度对账

约定：

* ``severity = ERROR``：模型/键/外键层面的硬错误，CLI 退出码非 0
* ``severity = WARN``：数据质量导致的覆盖缺口（未映射航司/机场/路线），
  应进入隔离/质量链路，而不是让模型检查直接失败
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any, Iterable, Sequence

from ..db.engine import Database

SEVERITY_ERROR = "ERROR"
SEVERITY_WARN = "WARN"


@dataclass
class AuditCheck:
    check_id: str
    category: str
    name: str
    expected: Any
    actual: Any
    passed: bool
    severity: str = SEVERITY_ERROR
    detail: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "check_id": self.check_id,
            "category": self.category,
            "name": self.name,
            "expected": self.expected,
            "actual": self.actual,
            "passed": self.passed,
            "severity": self.severity,
            "detail": self.detail,
        }


@dataclass
class ModelAuditReport:
    checked_at: str
    checks: list[AuditCheck] = field(default_factory=list)

    @property
    def errors(self) -> list[AuditCheck]:
        return [
            check
            for check in self.checks
            if check.severity == SEVERITY_ERROR and not check.passed
        ]

    @property
    def warnings(self) -> list[AuditCheck]:
        return [
            check
            for check in self.checks
            if check.severity == SEVERITY_WARN and not check.passed
        ]

    @property
    def ok(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "ok": self.ok,
            "error_cnt": len(self.errors),
            "warning_cnt": len(self.warnings),
            "checks": [check.as_dict() for check in self.checks],
        }


def _scalar(db: Database, sql: str, params: Sequence[Any] | None = None) -> int:
    return int(db.scalar(sql, params) or 0)


def _row(check_id: str, category: str, name: str, actual: int, severity: str = SEVERITY_ERROR,
         detail: str = "") -> AuditCheck:
    passed = actual == 0
    return AuditCheck(
        check_id=check_id,
        category=category,
        name=name,
        expected=0,
        actual=actual,
        passed=passed,
        severity=severity,
        detail=detail,
    )


# ---------------------------------------------------------------------------
# 维度完整性
# ---------------------------------------------------------------------------
def check_dimension_integrity(db: Database) -> list[AuditCheck]:
    checks: list[AuditCheck] = [
        _row(
            "DIM-001",
            "dimension",
            "机场标准名称唯一",
            _scalar(
                db,
                "SELECT COUNT(*) - COUNT(DISTINCT airport_name_norm) FROM dim_airport",
            ),
        ),
        _row(
            "DIM-002",
            "dimension",
            "机场别名唯一",
            _scalar(
                db,
                "SELECT COUNT(*) - COUNT(DISTINCT alias_name_norm) FROM dim_airport_alias",
            ),
        ),
        _row(
            "DIM-003",
            "dimension",
            "别名不得遮蔽另一机场的标准名",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dim_airport_alias a "
                "JOIN dim_airport p ON a.alias_name_norm = p.airport_name_norm "
                "WHERE a.airport_code <> p.airport_code",
            ),
            detail="别名与另一机场标准名冲突时，match_airport 会优先命中别名，可能错配机场",
        ),
        _row(
            "DIM-004",
            "dimension",
            "航司名称唯一",
            _scalar(
                db,
                "SELECT COUNT(*) - COUNT(DISTINCT airline_name_norm) FROM dim_airline",
            ),
        ),
        _row(
            "DIM-005",
            "dimension",
            "航线起降机场均存在",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dim_route r "
                "LEFT JOIN dim_airport d ON r.dep_airport_code = d.airport_code "
                "LEFT JOIN dim_airport a ON r.arr_airport_code = a.airport_code "
                "WHERE d.airport_code IS NULL OR a.airport_code IS NULL",
            ),
        ),
        _row(
            "DIM-006",
            "dimension",
            "航线不指向自身",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dim_route WHERE dep_airport_code = arr_airport_code",
            ),
        ),
        _row(
            "DIM-007",
            "dimension",
            "机场国家可归入大区",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dim_airport a "
                "LEFT JOIN dim_region r ON a.country_code = r.country_code "
                "WHERE a.country_code IS NULL OR a.country_code = '' "
                "OR r.country_code IS NULL",
            ),
        ),
        _row(
            "DIM-008",
            "dimension",
            "日期维度覆盖 DWD 日期",
            _scalar(
                db,
                "SELECT COUNT(*) FROM ("
                "  SELECT DISTINCT flight_date FROM dwd_flight"
                ") d LEFT JOIN dim_date dd ON dd.full_date = d.flight_date "
                "WHERE dd.full_date IS NULL",
            ),
            severity=SEVERITY_WARN,
            detail="缺失日期应由 ensure_date_dimension 补齐",
        ),
    ]
    return checks


# ---------------------------------------------------------------------------
# 事实一致性
# ---------------------------------------------------------------------------
def check_fact_consistency(db: Database) -> list[AuditCheck]:
    checks: list[AuditCheck] = [
        _row(
            "FACT-001",
            "fact",
            "flight_id 唯一",
            _scalar(
                db,
                "SELECT COUNT(*) - COUNT(DISTINCT flight_id) FROM dwd_flight",
            ),
        ),
        _row(
            "FACT-002",
            "fact",
            "航班日期非空且为合法日期",
            _scalar(
                db,
                # 避免把 DATE 与空串比较（MySQL 严格模式会报错）；
                # date(NULL/非法值/空串) 在 SQLite 与 MySQL 都返回 NULL。
                "SELECT COUNT(*) FROM dwd_flight WHERE date(flight_date) IS NULL",
            ),
        ),
        _row(
            "FACT-003",
            "fact",
            "起降机场不同",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE dep_airport_code <> '' AND dep_airport_code = arr_airport_code",
            ),
            severity=SEVERITY_WARN,
            detail="起降机场相同属于数据质量问题，应进入 DQ 链路",
        ),
        _row(
            "FACT-004",
            "fact",
            "航班号非空",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight WHERE flight_no IS NULL OR flight_no = ''",
            ),
            severity=SEVERITY_WARN,
            detail="缺航班号的记录仍会入 DWD 审计，但业务主键可靠性下降",
        ),
        _row(
            "FACT-005",
            "fact",
            "实际到达不早于实际起飞",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE actual_dep_time IS NOT NULL AND actual_arr_time IS NOT NULL "
                "AND actual_arr_time < actual_dep_time",
            ),
            severity=SEVERITY_WARN,
            detail="时间倒挂属于数据质量问题，DQ 规则会同时留痕",
        ),
        _row(
            "FACT-006",
            "fact",
            "has_anomaly 只取 0/1",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE has_anomaly IS NULL OR has_anomaly NOT IN (0, 1)",
            ),
        ),
        _row(
            "FACT-007",
            "fact",
            "航司可关联 dim_airline",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE airline_id IS NULL OR airline_id = '' "
                "OR airline_id NOT IN (SELECT airline_code FROM dim_airline)",
            ),
            severity=SEVERITY_WARN,
            detail="未映射航司应进入 DQ/隔离链路",
        ),
        _row(
            "FACT-008",
            "fact",
            "出发机场可关联 dim_airport",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE dep_airport_code IS NULL OR dep_airport_code = '' "
                "OR dep_airport_code NOT IN (SELECT airport_code FROM dim_airport)",
            ),
            severity=SEVERITY_WARN,
        ),
        _row(
            "FACT-009",
            "fact",
            "到达机场可关联 dim_airport",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE arr_airport_code IS NULL OR arr_airport_code = '' "
                "OR arr_airport_code NOT IN (SELECT airport_code FROM dim_airport)",
            ),
            severity=SEVERITY_WARN,
        ),
        _row(
            "FACT-010",
            "fact",
            "航线可关联 dim_route",
            _scalar(
                db,
                "SELECT COUNT(*) FROM dwd_flight "
                "WHERE route_id IS NOT NULL AND route_id <> '' "
                "AND route_id NOT IN (SELECT route_id FROM dim_route)",
            ),
            severity=SEVERITY_WARN,
        ),
    ]
    return checks


# ---------------------------------------------------------------------------
# 汇总对账
# ---------------------------------------------------------------------------
def _date_filter(dates: Sequence[date]) -> tuple[str, list[Any]]:
    if not dates:
        return "", []
    placeholders = ", ".join("?" for _ in dates)
    return f" WHERE stat_date IN ({placeholders})", [d.isoformat() for d in dates]


def _date_map(db: Database, sql: str, params: Sequence[Any] | None = None) -> dict[str, int]:
    return {
        str(row["day"])[:10]: int(row["c"] or 0)
        for row in db.fetch_all(sql, params)
    }


def _reconcile(
    check_id: str,
    name: str,
    expected: dict[str, int],
    actual: dict[str, int],
    detail: str = "",
) -> AuditCheck:
    all_dates = sorted(set(expected) | set(actual))
    mismatched = [
        (day, expected.get(day, 0), actual.get(day, 0))
        for day in all_dates
        if expected.get(day, 0) != actual.get(day, 0)
    ]
    expected_total = sum(expected.values())
    actual_total = sum(actual.values())
    if mismatched:
        preview = "；".join(
            f"{day}: 期望 {exp}, 实际 {act}" for day, exp, act in mismatched[:5]
        )
        if len(mismatched) > 5:
            preview += f"；另 {len(mismatched) - 5} 天"
        detail = (detail + " " + preview).strip()
    return AuditCheck(
        check_id=check_id,
        category="aggregate",
        name=name,
        expected=expected_total,
        actual=actual_total,
        passed=not mismatched,
        severity=SEVERITY_ERROR,
        detail=detail,
    )


def check_aggregate_consistency(
    db: Database, dates: Sequence[date] | None = None
) -> list[AuditCheck]:
    dates = list(dates or [])
    date_where, date_params = _date_filter(dates)
    dwd_where = " WHERE flight_date IN (" + ", ".join("?" for _ in dates) + ")" if dates else ""
    dwd_params = [d.isoformat() for d in dates]

    dwd = _date_map(
        db,
        "SELECT flight_date AS day, COUNT(*) AS c FROM dwd_flight"
        f"{dwd_where} GROUP BY flight_date",
        dwd_params,
    )
    dwd_route = _date_map(
        db,
        "SELECT flight_date AS day, COUNT(*) AS c FROM dwd_flight"
        f"{dwd_where + (' AND' if dwd_where else ' WHERE')} route_id <> '' "
        "GROUP BY flight_date",
        dwd_params,
    )
    dwd_dep = _date_map(
        db,
        "SELECT flight_date AS day, COUNT(*) AS c FROM dwd_flight"
        f"{dwd_where + (' AND' if dwd_where else ' WHERE')} dep_airport_code <> '' "
        "GROUP BY flight_date",
        dwd_params,
    )
    dwd_arr = _date_map(
        db,
        "SELECT flight_date AS day, COUNT(*) AS c FROM dwd_flight"
        f"{dwd_where + (' AND' if dwd_where else ' WHERE')} arr_airport_code <> '' "
        "GROUP BY flight_date",
        dwd_params,
    )
    dwd_both = _date_map(
        db,
        "SELECT flight_date AS day, COUNT(*) AS c FROM dwd_flight"
        f"{dwd_where + (' AND' if dwd_where else ' WHERE')} "
        "dep_airport_code <> '' AND arr_airport_code <> '' "
        "GROUP BY flight_date",
        dwd_params,
    )

    dws_flight = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM dws_flight_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_route = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM dws_route_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_airline = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM dws_airline_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_airport_dep = _date_map(
        db,
        "SELECT stat_date AS day, SUM(dep_flight_cnt) AS c FROM dws_airport_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_airport_arr = _date_map(
        db,
        "SELECT stat_date AS day, SUM(arr_flight_cnt) AS c FROM dws_airport_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_region_dep = _date_map(
        db,
        "SELECT stat_date AS day, SUM(dep_flight_cnt) AS c FROM dws_region_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    dws_region_arr = _date_map(
        db,
        "SELECT stat_date AS day, SUM(arr_flight_cnt) AS c FROM dws_region_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    ads_network = _date_map(
        db,
        "SELECT stat_date AS day, flight_cnt AS c FROM ads_network_daily"
        f"{date_where}",
        date_params,
    )
    ads_airline = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM ads_airline_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    ads_route = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM ads_route_coverage_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )
    ads_region_flow = _date_map(
        db,
        "SELECT stat_date AS day, SUM(flight_cnt) AS c FROM ads_region_flow_daily"
        f"{date_where} GROUP BY stat_date",
        date_params,
    )

    return [
        _reconcile("AGG-001", "DWS 航班量 = DWD 行数", dwd, dws_flight),
        _reconcile("AGG-002", "DWS 航司量 = DWD 行数", dwd, dws_airline),
        _reconcile("AGG-003", "DWS 航线量 = DWD 有航线行数", dwd_route, dws_route),
        _reconcile("AGG-004", "DWS 机场出港量 = DWD 有出发机场行数", dwd_dep, dws_airport_dep),
        _reconcile("AGG-005", "DWS 机场进港量 = DWD 有到达机场行数", dwd_arr, dws_airport_arr),
        _reconcile("AGG-006", "DWS 区域出港量 = DWD 有出发机场行数", dwd_dep, dws_region_dep),
        _reconcile("AGG-007", "DWS 区域进港量 = DWD 有到达机场行数", dwd_arr, dws_region_arr),
        _reconcile("AGG-008", "ADS 网络航班量 = DWD 行数", dwd, ads_network),
        _reconcile("AGG-009", "ADS 航司量 = DWD 行数", dwd, ads_airline),
        _reconcile("AGG-010", "ADS 航线量 = DWD 有航线行数", dwd_route, ads_route),
        _reconcile("AGG-011", "ADS 区域 OD 量 = DWD 双机场齐全行数", dwd_both, ads_region_flow),
        _reconcile("AGG-012", "ADS 网络航班量 = DWS 航班量", dws_flight, ads_network),
        _reconcile("AGG-013", "ADS 航司量 = DWS 航司量", dws_airline, ads_airline),
        _reconcile("AGG-014", "ADS 航线量 = DWS 航线量", dws_route, ads_route),
    ]


# ---------------------------------------------------------------------------
# 编排
# ---------------------------------------------------------------------------
def run_model_audit(
    db: Database, dates: Iterable[date] | None = None, now: datetime | None = None
) -> ModelAuditReport:
    checked_at = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    date_list = list(dates or [])
    report = ModelAuditReport(checked_at=checked_at)
    report.checks.extend(check_dimension_integrity(db))
    report.checks.extend(check_fact_consistency(db))
    report.checks.extend(check_aggregate_consistency(db, date_list))
    return report


def format_audit_report(report: ModelAuditReport) -> str:
    lines = [
        f"模型审计 {report.checked_at}："
        f"{len(report.checks)} 项检查，"
        f"{len(report.errors)} 个错误，{len(report.warnings)} 个警告"
    ]
    for check in report.checks:
        if check.passed:
            continue
        marker = "[XX]" if check.severity == SEVERITY_ERROR else "[!!]"
        lines.append(
            f"  {marker} {check.check_id} {check.name}: "
            f"期望 {check.expected}, 实际 {check.actual}"
        )
        if check.detail:
            lines.append(f"       {check.detail}")
    if report.ok and not report.warnings:
        lines.append("  全部通过")
    return "\n".join(lines)
