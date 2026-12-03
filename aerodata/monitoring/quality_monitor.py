"""质量监控。

关注**趋势与比例**，而不是单条脏数据：

* 规则失败率 —— 哪条规则在持续报警
* 数据缺失率 —— 关键字段的空值比例
* 数据重复率 —— flight_id 的重复比例
* 异常密度 —— 每个维度的错误率

判定口径与 :mod:`aerodata.quality.evaluator` 一致：
错误率超阈值 → WARN，超过 2 倍 → ALERT。
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from ..db.engine import Database
from ..quality.catalog import ALL_DIMENSIONS, DIMENSION_LABELS
from .ingestion_monitor import Metric


def _safe_fetch(db: Database, sql: str, params: list[Any] | None = None) -> list[dict[str, Any]]:
    try:
        return db.fetch_all(sql, params)
    except Exception:  # noqa: BLE001 - 表不存在时视为无数据
        return []


def collect_quality_metrics(
    db: Database,
    today: date | None = None,
    lookback_days: int = 7,
    duplicate_rate_threshold: float = 2.0,
    missing_rate_threshold: float = 5.0,
) -> list[Metric]:
    """缺失率、重复率、规则失败率。"""
    today = today or date.today()
    since = today - timedelta(days=max(0, lookback_days - 1))
    metrics: list[Metric] = []

    # -- 规则失败率（来自 dq_rule_result）--------------------------------
    rows = _safe_fetch(
        db,
        "SELECT rule_id, rule_name, dimension, severity, threshold, checked_count, "
        "error_count, error_rate, status, check_time "
        "FROM dq_rule_result WHERE DATE(check_time) >= ? ORDER BY check_time DESC",
        [since.isoformat()],
    )
    if rows:
        latest: dict[str, dict[str, Any]] = {}
        for row in rows:
            rule_id = str(row["rule_id"])
            # 同一条规则只取最近一次检查的结论
            if rule_id not in latest or str(row["check_time"]) > str(latest[rule_id]["check_time"]):
                latest[rule_id] = row

        failed = [r for r in latest.values() if str(r["status"]) == "FAIL"]
        warned = [r for r in latest.values() if str(r["status"]) == "WARN"]
        metrics.append(
            Metric(
                group="quality",
                name="规则失败数",
                value=float(len(failed)),
                unit="条",
                status="ALERT" if failed else ("WARN" if warned else "OK"),
                message=f"FAIL {len(failed)} 条 / WARN {len(warned)} 条，共评估 {len(latest)} 条规则",
            )
        )

        for row in sorted(failed, key=lambda r: -float(r["error_rate"] or 0)):
            rate_pct = round(float(row["error_rate"] or 0) * 100, 4)
            threshold_pct = round(float(row["threshold"] or 0) * 100, 4)
            metrics.append(
                Metric(
                    group="quality",
                    name="规则失败率",
                    value=rate_pct,
                    unit="%",
                    dimension="rule_id",
                    dimension_value=str(row["rule_id"]),
                    threshold=threshold_pct,
                    status="ALERT",
                    message=(
                        f"{row['rule_name']}：错误率 {rate_pct}%，阈值 {threshold_pct}%"
                        f"（{row['error_count']} 条异常 / {row['checked_count']} 行）"
                    ),
                )
            )

        # 按维度汇总
        by_dim: dict[str, list[dict[str, Any]]] = {}
        for row in latest.values():
            by_dim.setdefault(str(row["dimension"]), []).append(row)
        for dimension in ALL_DIMENSIONS:
            bucket = by_dim.get(dimension)
            if not bucket:
                continue
            checked = sum(int(r["checked_count"] or 0) for r in bucket)
            errors = sum(int(r["error_count"] or 0) for r in bucket)
            rate = round(100.0 * errors / checked, 4) if checked else 0.0
            metrics.append(
                Metric(
                    group="quality",
                    name="维度错误率",
                    value=rate,
                    unit="%",
                    dimension="dimension",
                    dimension_value=dimension,
                    message=(
                        f"{DIMENSION_LABELS.get(dimension, dimension)}："
                        f"{errors} 条异常 / {checked} 次检查"
                    ),
                )
            )
    else:
        metrics.append(
            Metric(
                group="quality",
                name="规则执行结果",
                value=0.0,
                unit="条",
                status="WARN",
                message="近窗口内没有规则执行结果，请先运行一次 ETL",
            )
        )

    # -- 数据缺失率（DWD 关键字段）--------------------------------------
    total_row = _safe_fetch(db, "SELECT COUNT(*) AS c FROM dwd_flight")
    total = int(total_row[0]["c"]) if total_row else 0
    if total:
        for label, column in (
            ("航班号缺失率", "flight_no"),
            ("航空公司缺失率", "airline_id"),
            ("出发机场缺失率", "dep_airport_code"),
            ("到达机场缺失率", "arr_airport_code"),
            ("计划起飞时间缺失率", "scheduled_dep_time"),
        ):
            row = _safe_fetch(
                db,
                f"SELECT COUNT(*) AS c FROM dwd_flight WHERE {column} IS NULL OR {column} = ''",
            )
            missing = int(row[0]["c"]) if row else 0
            rate = round(100.0 * missing / total, 4)
            metrics.append(
                Metric(
                    group="quality",
                    name=label,
                    value=rate,
                    unit="%",
                    dimension="field",
                    dimension_value=column,
                    threshold=missing_rate_threshold,
                    status="OK" if rate <= missing_rate_threshold else "ALERT",
                    message=f"{missing} / {total} 行为空",
                )
            )

    # -- 数据重复率（源端 ODS）------------------------------------------
    # 注意分母该取哪一层：DWD 的 flight_id 是主键，物理上不可能重复，
    # 在它上面算重复率永远是 0，等于没测。真正会重复的是**源端**——
    # 同一班航班被采集两次（内容不同，比如状态从"已起飞"推进到"已到达"）。
    # 所以在 ODS 上按业务键分组，重复的才是真问题。
    ods_total_row = _safe_fetch(db, "SELECT COUNT(*) AS c FROM ods_flight")
    ods_total = int(ods_total_row[0]["c"]) if ods_total_row else 0
    if ods_total:
        # 重复率 = 落在重复业务键上的记录数 / 全部记录数
        # （不是"重复组数 / 总记录数"——那是个没法解读的比值）
        row = _safe_fetch(
            db,
            "SELECT COUNT(*) AS c FROM ods_flight o JOIN ("
            "SELECT flight_no, flight_date, dep_airport, arr_airport FROM ods_flight "
            "GROUP BY flight_no, flight_date, dep_airport, arr_airport "
            "HAVING COUNT(*) > 1) d "
            "ON o.flight_no = d.flight_no AND o.flight_date = d.flight_date "
            "AND o.dep_airport = d.dep_airport AND o.arr_airport = d.arr_airport",
        )
        duplicated_rows = int(row[0]["c"]) if row else 0
        group_row = _safe_fetch(
            db,
            "SELECT COUNT(*) AS c FROM (SELECT flight_no, flight_date, dep_airport, "
            "arr_airport FROM ods_flight GROUP BY flight_no, flight_date, dep_airport, "
            "arr_airport HAVING COUNT(*) > 1) t",
        )
        duplicated_groups = int(group_row[0]["c"]) if group_row else 0
        rate = round(100.0 * duplicated_rows / ods_total, 4)
        metrics.append(
            Metric(
                group="quality",
                name="数据重复率",
                value=rate,
                unit="%",
                dimension="table",
                dimension_value="ods_flight",
                threshold=duplicate_rate_threshold,
                status="OK" if rate <= duplicate_rate_threshold else "ALERT",
                message=(
                    f"{duplicated_rows} / {ods_total} 条记录落在重复业务键上"
                    f"（共 {duplicated_groups} 组，同键但内容不同，视为源端重复采集）"
                ),
            )
        )

    # -- 数据缺失率（DWD 关键字段）--------------------------------------
    total_row = _safe_fetch(db, "SELECT COUNT(*) AS c FROM dwd_flight")
    total = int(total_row[0]["c"]) if total_row else 0
    if total:
        for label, column in (
            ("航班号缺失率", "flight_no"),
            ("航空公司缺失率", "airline_id"),
            ("出发机场缺失率", "dep_airport_code"),
            ("到达机场缺失率", "arr_airport_code"),
            ("计划起飞时间缺失率", "scheduled_dep_time"),
        ):
            row = _safe_fetch(
                db,
                f"SELECT COUNT(*) AS c FROM dwd_flight WHERE {column} IS NULL OR {column} = ''",
            )
            missing = int(row[0]["c"]) if row else 0
            rate = round(100.0 * missing / total, 4)
            metrics.append(
                Metric(
                    group="quality",
                    name=label,
                    value=rate,
                    unit="%",
                    dimension="field",
                    dimension_value=column,
                    threshold=missing_rate_threshold,
                    status="OK" if rate <= missing_rate_threshold else "ALERT",
                    message=f"{missing} / {total} 行为空",
                )
            )

        # DWD 主键唯一性——物理约束，作为数据完整性的自检恒等式
        row = _safe_fetch(
            db,
            "SELECT COUNT(*) AS c FROM (SELECT flight_id FROM dwd_flight "
            "GROUP BY flight_id HAVING COUNT(*) > 1) t",
        )
        dwd_duplicated = int(row[0]["c"]) if row else 0
        metrics.append(
            Metric(
                group="quality",
                name="明细主键重复数",
                value=float(dwd_duplicated),
                unit="组",
                dimension="table",
                dimension_value="dwd_flight",
                status="OK" if dwd_duplicated == 0 else "ALERT",
                message=(
                    f"{dwd_duplicated} 个 flight_id 出现多次"
                    "（flight_id 是主键，非 0 说明约束失效）"
                ),
            )
        )

        # -- 异常班次占比 ---------------------------------------------
        row = _safe_fetch(
            db, "SELECT COUNT(*) AS c FROM dwd_flight WHERE has_anomaly = 1"
        )
        flagged = int(row[0]["c"]) if row else 0
        metrics.append(
            Metric(
                group="quality",
                name="异常班次占比",
                value=round(100.0 * flagged / total, 4),
                unit="%",
                message=f"{flagged} / {total} 行命中过质量规则",
            )
        )

    return metrics
