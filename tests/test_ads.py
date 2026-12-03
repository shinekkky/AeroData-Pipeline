"""ADS 应用层测试：网络级/航司级指标与航线覆盖率。"""

from __future__ import annotations

from datetime import date

import pytest

from aerodata.layers.ads import rebuild_ads

from .conftest import make_record
from .test_pipeline import run


@pytest.fixture()
def populated(db, pipeline_config):
    """造一批跨两天、跨航司的数据。"""
    records = [
        make_record(flight_no="SQ830", flight_date="2026-01-15", dep_plan="08:00", arr_plan="10:00"),
        make_record(flight_no="SQ831", flight_date="2026-01-15", dep_plan="09:00", arr_plan="11:00",
                    dep_actual="09:30", arr_actual="11:40"),
        make_record(flight_no="CA1501", flight_date="2026-01-16", airline="中国国际航空",
                    dep_airport="北京首都", dep_city="北京", dep_country="中国",
                    arr_airport="广州白云", arr_city="广州", arr_country="中国",
                    dep_plan="07:00", arr_plan="10:00", dep_actual="07:20", arr_actual="10:30"),
    ]
    run(db, pipeline_config, records)
    return db


class Test网络级日指标:
    def test_每日一行(self, populated) -> None:
        rows = populated.fetch_all("SELECT * FROM ads_network_daily ORDER BY stat_date")
        assert len(rows) == 2
        assert str(rows[0]["stat_date"])[:10] == "2026-01-15"

    def test_航班量正确(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_network_daily WHERE stat_date = '2026-01-15'"
        )
        assert row["flight_cnt"] == 2

    def test_准点率在合理区间(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_network_daily WHERE stat_date = '2026-01-15'"
        )
        assert 0 <= float(row["on_time_rate"]) <= 100

    def test_航线覆盖率分母是维表总数(self, populated) -> None:
        """覆盖率的分母必须是航线维表总条数，否则永远是 100%。"""
        row = populated.fetch_one(
            "SELECT * FROM ads_network_daily WHERE stat_date = '2026-01-15'"
        )
        total_routes = populated.scalar("SELECT COUNT(*) FROM dim_route")
        assert row["route_total_cnt"] == total_routes
        assert float(row["route_coverage_rate"]) < 100.0

    def test_异常班次占比(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_network_daily WHERE stat_date = '2026-01-15'"
        )
        assert 0 <= float(row["anomaly_rate"]) <= 100


class Test航司级日指标:
    def test_按航司分行(self, populated) -> None:
        rows = populated.fetch_all("SELECT * FROM ads_airline_daily ORDER BY stat_date")
        assert rows
        assert all(row["airline_id"] for row in rows)

    def test_航司粒度唯一(self, populated) -> None:
        total = populated.count("ads_airline_daily")
        distinct = populated.scalar(
            "SELECT COUNT(*) FROM (SELECT stat_date, airline_id FROM ads_airline_daily "
            "GROUP BY stat_date, airline_id) t"
        )
        assert total == distinct


class Test航线覆盖日表:
    def test_没数据的航线也要有一行(self, populated) -> None:
        """没被采到的航线必须显式标 UNCOVERED，否则覆盖率算不出来。"""
        total_routes = populated.scalar("SELECT COUNT(*) FROM dim_route")
        rows = populated.count("ads_route_coverage_daily")
        assert rows == total_routes * 2  # 两天 × 全部航线

    def test_未覆盖标记正确(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date = '2026-01-15' "
            "AND coverage_status = 'UNCOVERED' LIMIT 1"
        )
        assert row is not None
        assert row["flight_cnt"] == 0

    def test_有数据的航线标记覆盖(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date = '2026-01-15' "
            "AND coverage_status = 'COVERED' LIMIT 1"
        )
        assert row is not None
        assert row["flight_cnt"] >= 1

    def test_覆盖率与覆盖表一致(self, populated) -> None:
        row = populated.fetch_one(
            "SELECT * FROM ads_network_daily WHERE stat_date = '2026-01-15'"
        )
        covered = populated.scalar(
            "SELECT COUNT(*) FROM ads_route_coverage_daily WHERE stat_date = '2026-01-15' "
            "AND coverage_status = 'COVERED'"
        )
        assert row["route_cnt"] == covered


class Test幂等:
    def test_重复重建结果一致(self, populated) -> None:
        before = populated.fetch_all(
            "SELECT * FROM ads_network_daily ORDER BY stat_date"
        )
        rebuild_ads(populated, [date(2026, 1, 15), date(2026, 1, 16)])
        after = populated.fetch_all(
            "SELECT * FROM ads_network_daily ORDER BY stat_date"
        )
        assert len(before) == len(after)
        assert [r["flight_cnt"] for r in before] == [r["flight_cnt"] for r in after]

    def test_空日期不报错(self, db) -> None:
        assert rebuild_ads(db, []) == 0
