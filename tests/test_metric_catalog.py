"""统一指标目录测试。

指标目录既是文档也是可查询数据；这里验证：

* 核心指标齐全、字段完整
* 来源表真实存在
* 目录同步幂等
* 指标引用的关键列在当前 Schema 中存在
"""

from __future__ import annotations

import pytest

from aerodata.db.schema import ALL_TABLES
from aerodata.metadata.metric_catalog import (
    METRIC_DEFINITIONS,
    OWNER_LAYERS,
    get_metric,
    load_metric_catalog,
    metric_ids,
    metrics_by_layer,
    sync_metric_catalog,
)

REQUIRED_METRICS = {
    "M_FLIGHT_TOTAL_DWD",
    "M_COMPLETED_FLIGHT",
    "M_CANCELLED_FLIGHT",
    "M_DELAYED_FLIGHT",
    "M_AVG_DEP_DELAY",
    "M_ON_TIME_RATE",
    "M_CANCEL_RATE",
    "M_ROUTE_COVERAGE_CNT",
    "M_AIRLINE_DEP_AIRPORT_CNT",
    "M_AIRPORT_CONNECTIVITY",
}

TABLE_COLUMNS = {table.name: set(table.column_names) for table in ALL_TABLES}


class TestMetricCatalogDefinition:
    def test_核心指标齐全(self) -> None:
        assert REQUIRED_METRICS <= set(metric_ids())
        assert len(METRIC_DEFINITIONS) >= 10

    def test_指标字段完整(self) -> None:
        for metric in METRIC_DEFINITIONS:
            assert metric.metric_id
            assert metric.metric_name
            assert metric.business_definition
            assert metric.calculation_formula
            assert metric.source_table
            assert metric.time_granularity
            assert metric.owner_layer in OWNER_LAYERS

    def test_指标ID与名称唯一(self) -> None:
        ids = [metric.metric_id for metric in METRIC_DEFINITIONS]
        names = [metric.metric_name for metric in METRIC_DEFINITIONS]
        assert len(ids) == len(set(ids))
        assert len(names) == len(set(names))

    def test_来源表真实存在(self) -> None:
        for metric in METRIC_DEFINITIONS:
            assert metric.source_table in TABLE_COLUMNS, metric.metric_id

    def test_关键指标引用真实列(self) -> None:
        required_columns = {
            "M_ON_TIME_RATE": {"on_time_cnt", "flight_cnt"},
            "M_DELAY_RATE": {"dep_delay_cnt", "flight_cnt"},
            "M_CANCEL_RATE": {"cancel_cnt", "flight_cnt"},
            "M_COMPLETION_RATE": {"completed_cnt", "flight_cnt"},
            "M_AIRLINE_DEP_AIRPORT_CNT": {"dep_airport_cnt"},
            "M_AIRLINE_ROUTE_CNT": {"route_cnt"},
            "M_AIRPORT_CONNECTIVITY": {"route_cnt"},
            "M_AIRPORT_DEP_DELAY_RATE": {"dep_delayed_cnt", "dep_flight_cnt"},
            "M_AIRPORT_ARR_DELAY_RATE": {"arr_delayed_cnt", "arr_flight_cnt"},
            "M_REGION_FLOW_CNT": {"flight_cnt"},
        }
        for metric_id, columns in required_columns.items():
            metric = get_metric(metric_id)
            assert columns <= TABLE_COLUMNS[metric.source_table], metric_id

    def test_按层分组(self) -> None:
        grouped = metrics_by_layer()
        assert "DWD" in grouped
        assert "DWS" in grouped
        assert "ADS" in grouped
        assert "DIM" in grouped


class TestMetricCatalogSync:
    def test_同步落库且可查询(self, db) -> None:
        written = sync_metric_catalog(db)
        assert written == len(METRIC_DEFINITIONS)
        rows = load_metric_catalog(db)
        assert len(rows) == len(METRIC_DEFINITIONS)
        assert {row["metric_id"] for row in rows} == set(metric_ids())

    def test_重复同步不新增(self, db) -> None:
        sync_metric_catalog(db)
        first = db.count("metric_catalog")
        sync_metric_catalog(db)
        assert db.count("metric_catalog") == first

    def test_按层过滤(self, db) -> None:
        sync_metric_catalog(db)
        dws = load_metric_catalog(db, owner_layer="DWS")
        assert dws
        assert all(row["owner_layer"] == "DWS" for row in dws)

    def test_未知指标报错(self) -> None:
        with pytest.raises(KeyError):
            get_metric("M_NOT_EXISTS")
