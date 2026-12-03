"""采集监控。

回答运维层面最常问的三个问题：

* **今天采了多少？**   —— 每日采集量
* **采成功了吗？**     —— 采集成功率（按任务、按源）
* **采得慢不慢？**     —— 任务执行耗时与重试次数

数据来源是 ``ingestion_task_log``——采集层每次执行都会留一条记录，
所以这里的指标是"实测的"，不是"估算的"。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from ..db.engine import Database

#: 视为成功的任务状态
SUCCESS_STATUSES = ("SUCCESS", "SKIPPED")


@dataclass
class Metric:
    """一条监控指标。"""

    group: str
    name: str
    value: float | None
    unit: str = ""
    dimension: str = ""
    dimension_value: str = ""
    threshold: float | None = None
    status: str = "OK"
    message: str = ""

    def as_row(self, check_time: str, stat_date: str | None, created_at: str) -> list[Any]:
        return [
            check_time,
            stat_date or "",
            self.group,
            self.name,
            self.value,
            self.unit,
            self.dimension,
            self.dimension_value,
            self.threshold,
            self.status,
            self.message[:512],
            created_at,
        ]


@dataclass
class MonitoringResult:
    """一次监控巡检的结果。"""

    check_time: str
    metrics: list[Metric] = field(default_factory=list)

    def by_group(self, group: str) -> list[Metric]:
        return [m for m in self.metrics if m.group == group]

    @property
    def alerting(self) -> list[Metric]:
        return [m for m in self.metrics if m.status == "ALERT"]

    @property
    def warning(self) -> list[Metric]:
        return [m for m in self.metrics if m.status == "WARN"]

    def as_dict(self) -> dict[str, Any]:
        return {
            "check_time": self.check_time,
            "metrics": [
                {
                    "group": m.group,
                    "name": m.name,
                    "value": m.value,
                    "unit": m.unit,
                    "dimension": m.dimension,
                    "dimension_value": m.dimension_value,
                    "threshold": m.threshold,
                    "status": m.status,
                    "message": m.message,
                }
                for m in self.metrics
            ],
        }


def _task_rows(db: Database, since: date, until: date | None = None) -> list[dict[str, Any]]:
    """取一段时间内的采集任务记录。"""
    params: list[Any] = [since.isoformat()]
    sql = "SELECT * FROM ingestion_task_log WHERE DATE(started_at) >= ?"
    if until is not None:
        sql += " AND DATE(started_at) <= ?"
        params.append(until.isoformat())
    sql += " ORDER BY started_at"
    try:
        return db.fetch_all(sql, params)
    except Exception:  # noqa: BLE001 - 表不存在时视为没有任务
        return []


def collect_ingestion_metrics(
    db: Database,
    today: date | None = None,
    lookback_days: int = 7,
    min_row_count: int = 1,
    success_rate_threshold: float = 95.0,
) -> list[Metric]:
    """采集量、成功率、耗时统计。"""
    today = today or date.today()
    since = today - timedelta(days=max(0, lookback_days - 1))
    rows = _task_rows(db, since, today)

    metrics: list[Metric] = []
    if not rows:
        return [
            Metric(
                group="ingestion",
                name="采集任务数",
                value=0.0,
                unit="次",
                status="WARN",
                message=f"近 {lookback_days} 天没有任何采集任务记录",
            )
        ]

    total = len(rows)
    succeeded = sum(1 for r in rows if str(r.get("status")) in SUCCESS_STATUSES)
    failed = total - succeeded
    success_rate = round(100.0 * succeeded / total, 2)

    metrics.append(
        Metric(
            group="ingestion",
            name="采集任务数",
            value=float(total),
            unit="次",
            message=f"近 {lookback_days} 天共执行 {total} 次",
        )
    )
    metrics.append(
        Metric(
            group="ingestion",
            name="采集成功率",
            value=success_rate,
            unit="%",
            threshold=success_rate_threshold,
            status="OK" if success_rate >= success_rate_threshold else "ALERT",
            message=f"成功 {succeeded} 次 / 失败 {failed} 次",
        )
    )

    # 每日采集量
    per_day: dict[str, int] = {}
    per_day_rows: dict[str, int] = {}
    for row in rows:
        day = str(row.get("started_at") or "")[:10]
        per_day[day] = per_day.get(day, 0) + 1
        per_day_rows[day] = per_day_rows.get(day, 0) + int(row.get("row_count") or 0)

    for day in sorted(per_day):
        metrics.append(
            Metric(
                group="ingestion",
                name="每日采集量",
                value=float(per_day_rows.get(day, 0)),
                unit="行",
                dimension="stat_date",
                dimension_value=day,
                threshold=float(min_row_count),
                status="OK" if per_day_rows.get(day, 0) >= min_row_count else "WARN",
                message=f"{day} 采集 {per_day_rows.get(day, 0)} 行（{per_day[day]} 次任务）",
            )
        )

    # 执行耗时
    durations = [int(r.get("duration_ms") or 0) for r in rows if r.get("duration_ms")]
    if durations:
        metrics.append(
            Metric(
                group="ingestion",
                name="平均执行耗时",
                value=round(sum(durations) / len(durations), 1),
                unit="毫秒",
                message=f"{len(durations)} 次有效计时",
            )
        )
        metrics.append(
            Metric(
                group="ingestion",
                name="最大执行耗时",
                value=float(max(durations)),
                unit="毫秒",
            )
        )

    # 重试与超时
    retried = sum(1 for r in rows if int(r.get("attempt") or 1) > 1)
    timed_out = sum(1 for r in rows if str(r.get("status")) == "TIMEOUT")
    metrics.append(
        Metric(
            group="ingestion",
            name="重试任务数",
            value=float(retried),
            unit="次",
            status="WARN" if retried else "OK",
            message=f"共 {retried} 次任务发生过重试",
        )
    )
    metrics.append(
        Metric(
            group="ingestion",
            name="超时任务数",
            value=float(timed_out),
            unit="次",
            status="ALERT" if timed_out else "OK",
            message=f"共 {timed_out} 次任务超时",
        )
    )

    # 按源统计成功率
    by_source: dict[str, list[str]] = {}
    for row in rows:
        by_source.setdefault(str(row.get("source_name") or "unknown"), []).append(
            str(row.get("status"))
        )
    for source, statuses in sorted(by_source.items()):
        ok = sum(1 for s in statuses if s in SUCCESS_STATUSES)
        rate = round(100.0 * ok / len(statuses), 2)
        metrics.append(
            Metric(
                group="ingestion",
                name="源采集成功率",
                value=rate,
                unit="%",
                dimension="source_name",
                dimension_value=source,
                threshold=success_rate_threshold,
                status="OK" if rate >= success_rate_threshold else "ALERT",
                message=f"{source}：成功 {ok} / 共 {len(statuses)}",
            )
        )

    return metrics
