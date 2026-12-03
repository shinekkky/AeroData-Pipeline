"""看板数据层。

把"看板要显示什么"从"怎么画"里剥出来：这一层只查数、算数、返回结构化数据，
不依赖 Streamlit，因此可以脱离 UI 单测。

看板的四个板块与数仓的对应关系：

============  ==========================================
看板板块      数据来源
============  ==========================================
运营概览      ads_network_daily（航班量/准点率/覆盖率）
数据质量      dq_rule_result（规则结论）+ dq_flight_anomaly
采集健康      ingestion_task_log（任务量/成功率/耗时）
告警          monitor_alert
============  ==========================================
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from ..db.engine import Database
from ..quality.catalog import ALL_DIMENSIONS, DIMENSION_LABELS


@dataclass
class DashboardData:
    """看板需要的全部数据。"""

    generated_at: str = ""
    days: int = 14
    daily: list[dict[str, Any]] = field(default_factory=list)
    airlines: list[dict[str, Any]] = field(default_factory=list)
    routes_uncovered: list[dict[str, Any]] = field(default_factory=list)
    dimensions: list[dict[str, Any]] = field(default_factory=list)
    rules: list[dict[str, Any]] = field(default_factory=list)
    tasks: list[dict[str, Any]] = field(default_factory=list)
    alerts: list[dict[str, Any]] = field(default_factory=list)
    kpi: dict[str, Any] = field(default_factory=dict)


def _fetch(db: Database, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    try:
        return db.fetch_all(sql, params)
    except Exception:  # noqa: BLE001 - 表不存在时看板显示空态而不是崩
        return []


def load_dashboard(
    db: Database, days: int = 14, today: date | None = None
) -> DashboardData:
    """一次性取齐看板所需的数据。"""
    today = today or date.today()
    since = (today - timedelta(days=max(1, days) - 1)).isoformat()
    data = DashboardData(generated_at=datetime.now().strftime("%Y-%m-%d %H:%M:%S"), days=days)

    # -- 运营概览 ---------------------------------------------------------
    data.daily = _fetch(
        db,
        "SELECT stat_date, flight_cnt, on_time_rate, delay_rate, cancel_rate, "
        "route_coverage_rate, route_cnt, route_total_cnt, anomaly_rate, "
        "avg_dep_delay_min, airline_cnt, airport_cnt "
        f"FROM ads_network_daily WHERE stat_date >= ? ORDER BY stat_date",
        [since],
    )

    # -- 航司 TOP ---------------------------------------------------------
    data.airlines = _fetch(
        db,
        "SELECT stat_date, airline_id, airline_name, flight_cnt, on_time_rate, "
        "cancel_rate, avg_dep_delay_min, p90_dep_delay_min "
        "FROM ads_airline_daily WHERE stat_date >= ? "
        "ORDER BY flight_cnt DESC LIMIT 10",
        [since],
    )

    # -- 最近一天没数据的航线 ---------------------------------------------
    latest = data.daily[-1]["stat_date"] if data.daily else ""
    if latest:
        data.routes_uncovered = _fetch(
            db,
            "SELECT route_id, route_name, dep_airport_code, arr_airport_code "
            "FROM ads_route_coverage_daily WHERE stat_date = ? AND coverage_status = 'UNCOVERED' "
            "ORDER BY route_name LIMIT 20",
            [str(latest)[:10]],
        )

    # -- 质量维度 ---------------------------------------------------------
    rule_rows = _fetch(
        db,
        "SELECT rule_id, rule_name, dimension, rule_type, severity, threshold, "
        "checked_count, error_count, error_rate, status, check_time "
        "FROM dq_rule_result ORDER BY check_time DESC",
    )
    latest_by_rule: dict[str, dict[str, Any]] = {}
    for row in rule_rows:
        rule_id = str(row["rule_id"])
        if rule_id not in latest_by_rule:
            latest_by_rule[rule_id] = row
    data.rules = sorted(
        latest_by_rule.values(), key=lambda r: (-float(r.get("error_rate") or 0), str(r["rule_id"]))
    )

    dimension_map: dict[str, dict[str, Any]] = {
        dim: {"dimension": dim, "label": DIMENSION_LABELS.get(dim, dim), "checked": 0, "error": 0}
        for dim in ALL_DIMENSIONS
    }
    for row in data.rules:
        bucket = dimension_map.get(str(row["dimension"]))
        if bucket is None:
            continue
        bucket["checked"] += int(row.get("checked_count") or 0)
        bucket["error"] += int(row.get("error_count") or 0)
    data.dimensions = [
        {
            **bucket,
            "error_rate": round(100.0 * bucket["error"] / bucket["checked"], 4)
            if bucket["checked"]
            else 0.0,
        }
        for bucket in dimension_map.values()
    ]

    # -- 采集健康 ---------------------------------------------------------
    data.tasks = _fetch(
        db,
        "SELECT task_id, job_name, source_name, status, attempt, started_at, "
        "finished_at, duration_ms, row_count, changed, error_msg "
        "FROM ingestion_task_log ORDER BY started_at DESC LIMIT 50",
    )

    # -- 告警 -------------------------------------------------------------
    data.alerts = _fetch(
        db,
        "SELECT alert_key, metric_group, metric_name, severity, metric_value, "
        "threshold, message, status, triggered_at FROM monitor_alert "
        "ORDER BY triggered_at DESC LIMIT 30",
    )

    # -- KPI --------------------------------------------------------------
    total_flights = sum(int(r.get("flight_cnt") or 0) for r in data.daily)
    weighted_on_time = 0.0
    weight = 0
    for row in data.daily:
        cnt = int(row.get("flight_cnt") or 0)
        if cnt and row.get("on_time_rate") is not None:
            weighted_on_time += float(row["on_time_rate"]) * cnt
            weight += cnt
    coverage = [
        float(r["route_coverage_rate"]) for r in data.daily if r.get("route_coverage_rate") is not None
    ]
    task_statuses = [str(r.get("status")) for r in data.tasks]
    success_tasks = sum(1 for s in task_statuses if s in ("SUCCESS", "SKIPPED"))
    durations = [int(r.get("duration_ms") or 0) for r in data.tasks if r.get("duration_ms")]

    data.kpi = {
        "flight_total": total_flights,
        "day_cnt": len(data.daily),
        "on_time_rate": round(weighted_on_time / weight, 2) if weight else None,
        "route_coverage_rate": round(sum(coverage) / len(coverage), 2) if coverage else None,
        "task_total": len(data.tasks),
        "task_success_rate": round(100.0 * success_tasks / len(task_statuses), 2)
        if task_statuses
        else None,
        "avg_duration_ms": round(sum(durations) / len(durations), 1) if durations else None,
        "open_alerts": sum(1 for a in data.alerts if str(a.get("status")) == "OPEN"),
        "fail_rules": sum(1 for r in data.rules if str(r.get("status")) == "FAIL"),
        "skipped_rules": sum(1 for r in data.rules if str(r.get("status")) == "SKIPPED"),
    }
    return data
