"""时效性监控。

**数据新鲜度**是这个项目最要紧的运维指标——采集链路断掉时，
表里的行数不会掉，只是变旧了。行数正常不代表数据是新的。

三个口径：

* **数据滞后天数** —— 最新航班日期离今天几天（业务口径）
* **入库延迟**     —— ODS 行入库时间与其航班日期的差（管道口径）
* **水位滞后**     —— 增量水位落后今天几天（同步口径）

超过阈值就告警。阈值可按源配置，默认 2 天。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from ..db.engine import Database
from .ingestion_monitor import Metric


def _safe_fetch(db: Database, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    try:
        return db.fetch_all(sql, params)
    except Exception:  # noqa: BLE001
        return []


def collect_freshness_metrics(
    db: Database,
    today: date | None = None,
    lag_threshold_days: float = 2.0,
) -> list[Metric]:
    """数据更新延迟相关指标。"""
    today = today or date.today()
    metrics: list[Metric] = []

    # -- 数据滞后天数（DWD 最新航班日期）--------------------------------
    row = _safe_fetch(db, "SELECT MAX(flight_date) AS d FROM dwd_flight")
    latest = str(row[0]["d"])[:10] if row and row[0].get("d") else ""
    if latest:
        try:
            latest_date = date.fromisoformat(latest)
            lag = (today - latest_date).days
            metrics.append(
                Metric(
                    group="freshness",
                    name="数据滞后天数",
                    value=float(lag),
                    unit="天",
                    threshold=lag_threshold_days,
                    status="OK" if lag <= lag_threshold_days else "ALERT",
                    message=f"最新航班日期 {latest}，距今 {lag} 天",
                )
            )
        except ValueError:
            pass
    else:
        metrics.append(
            Metric(
                group="freshness",
                name="数据滞后天数",
                value=None,
                unit="天",
                status="ALERT",
                message="DWD 中没有任何航班数据",
            )
        )

    # -- 入库延迟（ODS 采集时间 vs 航班日期）----------------------------
    row = _safe_fetch(
        db,
        "SELECT AVG(JULIANDAY(ingest_time) - JULIANDAY(flight_date)) AS lag FROM ods_flight",
    )
    if row and row[0].get("lag") is not None:
        metrics.append(
            Metric(
                group="freshness",
                name="平均入库延迟",
                value=round(float(row[0]["lag"]), 2),
                unit="天",
                message="ODS 行入库时间与航班日期的平均差",
            )
        )

    # -- 增量水位滞后 ---------------------------------------------------
    rows = _safe_fetch(db, "SELECT source_name, last_flight_date, last_run_at FROM etl_watermark")
    for record in rows:
        source = str(record.get("source_name") or "")
        last = str(record.get("last_flight_date") or "")[:10]
        if not last:
            continue
        try:
            lag = (today - date.fromisoformat(last)).days
        except ValueError:
            continue
        metrics.append(
            Metric(
                group="freshness",
                name="水位滞后天数",
                value=float(lag),
                unit="天",
                dimension="source_name",
                dimension_value=source,
                threshold=lag_threshold_days,
                status="OK" if lag <= lag_threshold_days else "ALERT",
                message=(
                    f"{source} 水位停在 {last}，"
                    f"上次运行 {str(record.get('last_run_at') or '')[:16]}"
                ),
            )
        )

    # -- 各分区（日期）的数据量，看有没有"某几天突然没数据" -------------
    rows = _safe_fetch(
        db,
        "SELECT flight_date, COUNT(*) AS c FROM dwd_flight "
        "WHERE flight_date >= ? GROUP BY flight_date ORDER BY flight_date",
        [(today - timedelta(days=14)).isoformat()],
    )
    if rows:
        counts = [int(r["c"]) for r in rows]
        metrics.append(
            Metric(
                group="freshness",
                name="近14天日均班次",
                value=round(sum(counts) / len(counts), 2),
                unit="班",
                message=f"覆盖 {len(rows)} 个有数据的日期",
            )
        )
        zero_days = [
            str(r["flight_date"])[:10]
            for r in rows
            if int(r["c"]) == 0
        ]
        if zero_days:
            metrics.append(
                Metric(
                    group="freshness",
                    name="空数据日期数",
                    value=float(len(zero_days)),
                    unit="天",
                    status="WARN",
                    message=f"{len(zero_days)} 天没有任何航班",
                )
            )

    return metrics
