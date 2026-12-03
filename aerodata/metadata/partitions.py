"""分区管理。

按日期分区是数仓的基本功：既能让查询只扫一天的数据，
也能让"删旧数据"变成 DROP PARTITION 而不是 DELETE。

本项目的分区设计是**双轨**的，原因是 SQLite 与 MySQL 的能力差异：

* **MySQL** —— 真正的物理分区（``PARTITION BY RANGE``），按 ``flight_date``
  的月份边界切分
* **SQLite** —— 逻辑分区：分区清单登记在 ``meta_partition``，
  查询侧用分区裁剪（partition pruning）把日期条件下推到明细层

SQLite 没有原生分区，但用逻辑分区 + 裁剪一样能拿到大部分收益：
分区清单让"这个月有多少数据""哪些分区可以清理"有据可查，
而查询裁剪由 SQL 层的日期条件天然完成。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

from ..db.engine import Database

#: 默认按月分区
PARTITION_UNIT_MONTH = "month"
PARTITION_UNIT_DAY = "day"

#: 使用 ``stat_date`` 作为分区键的汇总表
STAT_DATE_TABLES = (
    "dws_flight_daily",
    "dws_route_daily",
    "dws_airline_daily",
    "dws_airport_daily",
    "dws_region_daily",
    "ads_network_daily",
    "ads_airline_daily",
    "ads_route_coverage_daily",
    "ads_region_flow_daily",
)

#: 受管的分区表（明细表按 flight_date，汇总表按 stat_date）
PARTITIONED_TABLES = ("dwd_flight", "ods_flight", *STAT_DATE_TABLES)


@dataclass
class Partition:
    """一个分区。"""

    table_name: str
    partition_key: str
    partition_value: str
    partition_name: str
    row_count: int = 0
    status: str = "ACTIVE"

    def as_row(self, stamp: str) -> list[Any]:
        return [
            self.table_name,
            self.partition_key,
            self.partition_value,
            self.partition_name,
            self.row_count,
            self.status,
            stamp,
            stamp,
        ]


def month_partition_value(day: date) -> str:
    """月份分区值：``2026-01``。"""
    return f"{day.year:04d}-{day.month:02d}"


def day_partition_value(day: date) -> str:
    """日期分区值：``2026-01-15``。"""
    return day.isoformat()


def partition_name(table: str, value: str) -> str:
    """分区名：``p_dwd_flight_202601``。"""
    compact = value.replace("-", "").replace("_", "")
    return f"p_{table}_{compact}"


def sync_partitions(
    db: Database,
    tables: Sequence[str] = PARTITIONED_TABLES,
    unit: str = PARTITION_UNIT_MONTH,
    now: datetime | None = None,
) -> list[Partition]:
    """按表内的实际日期分布登记分区。

    只登记**有数据**的分区——空分区没有实际意义，
    需要预建分区时用 MySQL 的 ``ADD PARTITION``。
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    partitions: list[Partition] = []

    for table in tables:
        if not db.table_exists(table):
            continue
        key = "stat_date" if table in STAT_DATE_TABLES else "flight_date"
        try:
            rows = db.fetch_all(
                f"SELECT {key} AS d, COUNT(*) AS c FROM {table} "
                f"WHERE {key} IS NOT NULL AND {key} <> '' GROUP BY {key} ORDER BY {key}"
            )
        except Exception:  # noqa: BLE001 - 列不存在时跳过
            continue

        grouped: dict[str, int] = {}
        for row in rows:
            text = str(row.get("d") or "")[:10]
            try:
                day = date.fromisoformat(text)
            except ValueError:
                continue
            value = (
                month_partition_value(day) if unit == PARTITION_UNIT_MONTH
                else day_partition_value(day)
            )
            grouped[value] = grouped.get(value, 0) + int(row.get("c") or 0)

        for value, count in sorted(grouped.items()):
            partitions.append(
                Partition(
                    table_name=table,
                    partition_key=key,
                    partition_value=value,
                    partition_name=partition_name(table, value),
                    row_count=count,
                )
            )

    if partitions:
        db.upsert(
            "meta_partition",
            (
                "table_name",
                "partition_key",
                "partition_value",
                "partition_name",
                "row_count",
                "status",
                "created_at",
                "updated_at",
            ),
            [p.as_row(stamp) for p in partitions],
            key_columns=["table_name", "partition_value"],
        )
    return partitions


def list_partitions(
    db: Database, table: str | None = None, status: str | None = None
) -> list[dict[str, Any]]:
    """读分区清单。"""
    sql = "SELECT * FROM meta_partition"
    clauses: list[str] = []
    params: list[Any] = []
    if table:
        clauses.append("table_name = ?")
        params.append(table)
    if status:
        clauses.append("status = ?")
        params.append(status)
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    sql += " ORDER BY table_name, partition_value"
    try:
        return db.fetch_all(sql, params)
    except Exception:  # noqa: BLE001
        return []


def partition_stats(db: Database) -> dict[str, Any]:
    """分区统计：每张表有多少分区、多少行。"""
    rows = list_partitions(db)
    grouped: dict[str, dict[str, Any]] = {}
    for row in rows:
        table = str(row["table_name"])
        bucket = grouped.setdefault(table, {"partition_cnt": 0, "row_count": 0, "partitions": []})
        bucket["partition_cnt"] += 1
        bucket["row_count"] += int(row.get("row_count") or 0)
        bucket["partitions"].append(str(row["partition_value"]))
    for bucket in grouped.values():
        bucket["partitions"] = sorted(bucket["partitions"])
        bucket["oldest"] = bucket["partitions"][0] if bucket["partitions"] else ""
        bucket["newest"] = bucket["partitions"][-1] if bucket["partitions"] else ""
    return grouped


def prune_condition(table: str, key: str, start: date, end: date) -> tuple[str, list[Any]]:
    """生成分区裁剪条件。

    SQL 层本来就该带日期条件；这里给出**建议写法**，
    让"该查哪几个分区"变得显式，便于做分区级监控。
    """
    return (
        f"{table}.{key} BETWEEN ? AND ?",
        [start.isoformat(), end.isoformat()],
    )


def mysql_partition_ddl(
    table: str, key: str = "flight_date", months: int = 12, start: date | None = None
) -> str:
    """生成 MySQL 的 RANGE 分区建表语句。

    仅作为参考输出——实际建表仍走 :mod:`aerodata.db.schema` 的统一 DDL，
    避免两套表结构定义漂移。
    """
    start = start or date.today().replace(day=1)
    partitions: list[str] = []
    values: list[str] = []
    current = start
    for _ in range(months):
        if current.month == 12:
            nxt = current.replace(year=current.year + 1, month=1, day=1)
        else:
            nxt = current.replace(month=current.month + 1, day=1)
        partitions.append(
            f"PARTITION p_{table}_{current.year:04d}{current.month:02d} "
            f"VALUES LESS THAN (TO_DAYS('{nxt.isoformat()}'))"
        )
        values.append(current.isoformat())
        current = nxt
    partitions.append("PARTITION p_max VALUES LESS THAN MAXVALUE")
    body = ",\n  ".join(partitions)
    return (
        f"-- MySQL 物理分区参考 DDL（表 {table} 按 {key} 月分区）\n"
        f"ALTER TABLE {table} PARTITION BY RANGE (TO_DAYS({key})) (\n  {body}\n);"
    )
