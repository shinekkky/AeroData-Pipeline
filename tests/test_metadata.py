"""元数据测试：数据血缘、Schema 演进检测、分区登记。"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from aerodata.metadata.lineage import (
    LINEAGE_EDGES,
    downstream_of,
    format_lineage_table,
    impact_analysis,
    sync_lineage,
    trace_downstream,
    trace_upstream,
    upstream_of,
)
from aerodata.metadata.partitions import (
    PARTITION_UNIT_DAY,
    PARTITION_UNIT_MONTH,
    day_partition_value,
    list_partitions,
    month_partition_value,
    mysql_partition_ddl,
    partition_stats,
    prune_condition,
    sync_partitions,
)
from aerodata.metadata.schema_tracker import (
    CHANGE_ADDED,
    CHANGE_REMOVED,
    CHANGE_TYPE_CHANGED,
    detect_changes,
    list_changes,
)


class Test数据血缘:
    def test_血缘边定义非空(self) -> None:
        assert LINEAGE_EDGES

    def test_血缘可落库(self, db) -> None:
        count = sync_lineage(db)
        assert count == len(LINEAGE_EDGES)
        assert db.count("meta_lineage") == count

    def test_重复同步幂等(self, db) -> None:
        sync_lineage(db)
        sync_lineage(db)
        assert db.count("meta_lineage") == len(LINEAGE_EDGES)

    def test_上游追溯(self) -> None:
        upstream = trace_upstream("ads_network_daily")
        assert "dwd_flight" in upstream
        assert "ods_flight" in upstream

    def test_下游追溯(self) -> None:
        downstream = trace_downstream("ods_flight")
        assert "dwd_flight" in downstream
        assert "ads_network_daily" in downstream
        assert "dq_flight_anomaly" in downstream

    def test_维表也是上游(self) -> None:
        upstream = [edge.upstream for edge in upstream_of("dwd_flight")]
        assert "dim_airport" in upstream
        assert "dim_airline" in upstream
        assert "ods_flight" in upstream

    def test_影响分析(self) -> None:
        impact = impact_analysis("dwd_flight")
        assert impact["impact_level"] in {"high", "medium", "low"}
        assert "ads_network_daily" in impact["all_downstream"]
        assert impact["impact_level"] == "high"

    def test_叶子表影响小(self) -> None:
        impact = impact_analysis("ads_network_daily")
        assert impact["all_downstream"] == []
        assert impact["impact_level"] == "low"

    def test_表格渲染(self) -> None:
        text = format_lineage_table(LINEAGE_EDGES)
        assert "ods_flight" in text
        assert "dwd_flight" in text


class TestSchema演进检测:
    def test_首次运行建立基线不报变化(self, db) -> None:
        report = detect_changes(db)
        assert report.baseline_created
        assert not report.changes

    def test_基线已存在时无变化(self, db) -> None:
        detect_changes(db)
        report = detect_changes(db)
        assert not report.changes
        assert report.unchanged_tables

    def test_新增字段被检出(self, db) -> None:
        detect_changes(db)
        db.execute("ALTER TABLE dwd_flight ADD COLUMN new_col VARCHAR(16)")
        report = detect_changes(db)
        added = [c for c in report.changes if c.change_type == CHANGE_ADDED]
        assert added
        assert added[0].column_name == "new_col"
        assert added[0].table_name == "dwd_flight"

    def test_字段删除被检出(self, db) -> None:
        detect_changes(db)
        db.execute("ALTER TABLE dwd_flight DROP COLUMN flight_no_raw")
        report = detect_changes(db)
        removed = [c for c in report.changes if c.change_type == CHANGE_REMOVED]
        assert removed
        assert removed[0].column_name == "flight_no_raw"

    def test_变更写入流水(self, db) -> None:
        detect_changes(db)
        db.execute("ALTER TABLE dwd_flight ADD COLUMN another_col VARCHAR(16)")
        detect_changes(db)
        history = list_changes(db)
        assert history
        assert any(row["column_name"] == "another_col" for row in history)

    def test_基线会被更新为最新结构(self, db) -> None:
        detect_changes(db)
        db.execute("ALTER TABLE dwd_flight ADD COLUMN third_col VARCHAR(16)")
        detect_changes(db)
        report = detect_changes(db)
        assert not report.changes  # 再跑一次不该重复报


class Test分区管理:
    def test_月份分区值(self) -> None:
        assert month_partition_value(date(2026, 1, 15)) == "2026-01"
        assert month_partition_value(date(2026, 12, 31)) == "2026-12"

    def test_日期分区值(self) -> None:
        assert day_partition_value(date(2026, 1, 15)) == "2026-01-15"

    def test_按实际数据登记分区(self, db) -> None:
        for i, day in enumerate(("2026-01-15", "2026-01-16", "2026-02-01")):
            db.execute(
                "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, "
                "created_at, updated_at) VALUES (?,?,?,?,?,?)",
                [f"f{i}", "b1", day, "SQ830", "2026-01-15 00:00:00", "2026-01-15 00:00:00"],
            )
        partitions = sync_partitions(db, tables=("dwd_flight",), unit=PARTITION_UNIT_MONTH)
        values = sorted(p.partition_value for p in partitions)
        assert values == ["2026-01", "2026-02"]
        assert db.count("meta_partition") == 2

    def test_按天分区(self, db) -> None:
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, "
            "created_at, updated_at) VALUES ('f1','b1','2026-01-15','SQ830',?,?)",
            ["2026-01-15 00:00:00", "2026-01-15 00:00:00"],
        )
        partitions = sync_partitions(db, tables=("dwd_flight",), unit=PARTITION_UNIT_DAY)
        assert partitions[0].partition_value == "2026-01-15"

    def test_分区统计(self, db) -> None:
        db.execute(
            "INSERT INTO dwd_flight (flight_id, batch_id, flight_date, flight_no, "
            "created_at, updated_at) VALUES ('f1','b1','2026-01-15','SQ830',?,?)",
            ["2026-01-15 00:00:00", "2026-01-15 00:00:00"],
        )
        sync_partitions(db, tables=("dwd_flight",))
        stats = partition_stats(db)
        assert "dwd_flight" in stats
        assert stats["dwd_flight"]["partition_cnt"] == 1
        assert stats["dwd_flight"]["row_count"] == 1

    def test_分区清单可读(self, db) -> None:
        sync_partitions(db)
        assert isinstance(list_partitions(db), list)

    def test_裁剪条件(self) -> None:
        clause, params = prune_condition("dwd_flight", "flight_date", date(2026, 1, 1), date(2026, 1, 31))
        assert "dwd_flight.flight_date BETWEEN" in clause
        assert params == ["2026-01-01", "2026-01-31"]

    def test_mysql分区ddl可生成(self) -> None:
        ddl = mysql_partition_ddl("dwd_flight", months=3, start=date(2026, 1, 1))
        assert "PARTITION BY RANGE" in ddl
        assert "p_dwd_flight_202601" in ddl
        assert "p_max VALUES LESS THAN MAXVALUE" in ddl
