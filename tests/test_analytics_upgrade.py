"""Phase 2 分析层升级测试：DWS/ADS 新指标、区域 OD、历史重算。"""

from __future__ import annotations

from datetime import date

import pytest

from aerodata.layers.rebuild import rebuild_aggregates

from .conftest import make_record
from .test_pipeline import run

DAY = date(2026, 1, 15)


def _records():
    return [
        make_record(
            flight_no="SQ830", flight_date="2026-01-15",
            dep_plan="08:00", arr_plan="10:00",
            dep_actual="08:05", arr_actual="10:05", status="已到达",
        ),
        make_record(
            flight_no="SQ831", flight_date="2026-01-15",
            dep_plan="09:00", arr_plan="11:00",
            dep_actual="09:40", arr_actual="11:50", status="延误",
        ),
        make_record(
            flight_no="SQ832", flight_date="2026-01-15",
            dep_plan="10:00", arr_plan="12:00",
            dep_actual="--", arr_actual="--", status="取消",
        ),
    ]


@pytest.fixture()
def analytics(db, pipeline_config):
    run(db, pipeline_config, _records())
    return db


class TestFlightThemeMetrics:
    def test_航班主题新增计数与比率(self, analytics) -> None:
        row = analytics.fetch_one(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15' "
            "AND airline_id='SQ' AND dep_airport_code='SIN'"
        )
        assert row["flight_cnt"] == 3
        assert row["on_time_cnt"] == 1
        assert row["dep_delay_cnt"] == 1
        assert row["cancel_cnt"] == 1
        assert row["completed_cnt"] == 1
        assert float(row["on_time_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["completion_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["cancel_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["avg_dep_delay_min"]) == pytest.approx(22.5, abs=0.01)


class TestRouteThemeMetrics:
    def test_航线主题新增取消与提前口径(self, analytics) -> None:
        row = analytics.fetch_one(
            "SELECT * FROM dws_route_daily WHERE stat_date='2026-01-15'"
        )
        assert row is not None
        assert row["flight_cnt"] == 3
        assert row["on_time_cnt"] == 1
        assert row["delay_cnt"] == 1
        assert row["early_cnt"] == 0
        assert row["cancel_cnt"] == 1
        assert row["completed_cnt"] == 1
        assert float(row["delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["cancel_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["completion_rate"]) == pytest.approx(33.33, abs=0.01)


class TestAirportThemeMetrics:
    def test_出港与进港延误率分开计算(self, analytics) -> None:
        sin = analytics.fetch_one(
            "SELECT * FROM dws_airport_daily WHERE stat_date='2026-01-15' "
            "AND airport_code='SIN'"
        )
        pvg = analytics.fetch_one(
            "SELECT * FROM dws_airport_daily WHERE stat_date='2026-01-15' "
            "AND airport_code='PVG'"
        )
        assert sin["dep_flight_cnt"] == 3
        assert sin["arr_flight_cnt"] == 0
        assert sin["dep_on_time_cnt"] == 1
        assert sin["dep_delayed_cnt"] == 1
        assert sin["dep_cancel_cnt"] == 1
        assert float(sin["dep_on_time_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(sin["dep_delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert sin["arr_on_time_rate"] is None

        assert pvg["dep_flight_cnt"] == 0
        assert pvg["arr_flight_cnt"] == 3
        assert pvg["arr_on_time_cnt"] == 1
        assert pvg["arr_delayed_cnt"] == 1
        assert pvg["arr_cancel_cnt"] == 1
        assert float(pvg["arr_on_time_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(pvg["arr_delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert pvg["dep_on_time_rate"] is None


class TestRegionThemeMetrics:
    def test_区域主题取消率(self, analytics) -> None:
        row = analytics.fetch_one(
            "SELECT * FROM dws_region_daily WHERE stat_date='2026-01-15' "
            "AND region_code='SEA'"
        )
        assert row is not None
        assert row["dep_flight_cnt"] == 3
        assert row["arr_flight_cnt"] == 0
        assert row["cancel_cnt"] == 1
        assert float(row["cancel_rate"]) == pytest.approx(33.33, abs=0.01)


class TestAdslMetrics:
    def test_航司ADS覆盖与延误率(self, analytics) -> None:
        row = analytics.fetch_one(
            "SELECT * FROM ads_airline_daily WHERE stat_date='2026-01-15' "
            "AND airline_id='SQ'"
        )
        assert row["flight_cnt"] == 3
        assert row["route_cnt"] == 1
        assert row["dep_airport_cnt"] == 1
        assert row["arr_airport_cnt"] == 1
        assert float(row["delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["avg_arr_delay_min"]) == pytest.approx(27.5, abs=0.01)

    def test_航线覆盖ADS新增运营比率(self, analytics) -> None:
        row = analytics.fetch_one(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date='2026-01-15' "
            "AND coverage_status='COVERED'"
        )
        assert row is not None
        assert row["flight_cnt"] == 3
        assert row["on_time_cnt"] == 1
        assert row["delay_cnt"] == 1
        assert row["early_cnt"] == 0
        assert row["cancel_cnt"] == 1
        assert float(row["on_time_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["cancel_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["avg_arr_delay_min"]) == pytest.approx(27.5, abs=0.01)


class TestRegionFlow:
    def test_区域OD按有向航班生成(self, db, pipeline_config) -> None:
        run(
            db, pipeline_config,
            [
                make_record(flight_no="SQ830", flight_date="2026-01-15"),
                make_record(
                    flight_no="MU999", flight_date="2026-01-15",
                    airline="中国东方航空", dep_airport="上海浦东", dep_city="上海",
                    dep_country="中国", arr_airport="新加坡樟宜", arr_city="新加坡",
                    arr_country="新加坡", dep_plan="14:00", arr_plan="18:00",
                    dep_actual="14:05", arr_actual="18:05", status="已到达",
                ),
            ],
        )
        rows = db.fetch_all(
            "SELECT * FROM ads_region_flow_daily WHERE stat_date='2026-01-15' "
            "ORDER BY dep_region_code, arr_region_code"
        )
        pairs = {(row["dep_region_code"], row["arr_region_code"]) for row in rows}
        assert ("SEA", "EAS") in pairs
        assert ("EAS", "SEA") in pairs
        assert len(rows) == 2
        assert all(row["flight_cnt"] == 1 for row in rows)


class TestHistoricalRecompute:
    def test_历史状态更新触发DWS重算(self, db, pipeline_config) -> None:
        first = make_record(
            flight_no="SQ870", flight_date="2026-01-15",
            dep_plan="08:00", arr_plan="10:00",
            dep_actual="08:10", arr_actual="--", status="已起飞",
        )
        run(db, pipeline_config, [first])
        before = db.fetch_one(
            "SELECT completed_cnt, arr_delay_cnt FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15'"
        )
        assert before["completed_cnt"] == 0

        updated = dict(first, status="已到达", arr_actual="10:30")
        result = run(db, pipeline_config, [updated], incremental=True)
        assert result.dwd_update_cnt == 1
        after = db.fetch_one(
            "SELECT completed_cnt, arr_delay_cnt FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15'"
        )
        assert after["completed_cnt"] == 1
        assert after["arr_delay_cnt"] == 1

    def test_维度改名后重算可刷新历史属性(self, analytics, pipeline_config) -> None:
        stamp = "2026-12-03 00:00:00"
        analytics.execute(
            "UPDATE dim_airline SET airline_name = ?, updated_at = ? WHERE airline_code = 'SQ'",
            ["新加坡航空(新)", stamp],
        )
        counts = rebuild_aggregates(analytics, [DAY], pipeline_config)
        assert counts["dws_airline_daily"] >= 1

        dws = analytics.fetch_one(
            "SELECT airline_name FROM dws_airline_daily WHERE stat_date='2026-01-15' "
            "AND airline_id='SQ'"
        )
        ads = analytics.fetch_one(
            "SELECT airline_name FROM ads_airline_daily WHERE stat_date='2026-01-15' "
            "AND airline_id='SQ'"
        )
        flight_daily = analytics.fetch_one(
            "SELECT airline_name FROM dws_flight_daily WHERE stat_date='2026-01-15' "
            "AND airline_id='SQ'"
        )
        assert dws["airline_name"] == "新加坡航空(新)"
        assert ads["airline_name"] == "新加坡航空(新)"
        assert flight_daily["airline_name"] == "新加坡航空(新)"

    def test_新增汇总列可回填(self, analytics, pipeline_config) -> None:
        """模拟旧库升级：新增列先被默认值填充，rebuild 后应恢复真实口径。"""
        analytics.execute(
            "UPDATE dws_flight_daily SET on_time_cnt = 0, completed_cnt = 0, "
            "delay_rate = NULL, completion_rate = NULL, cancel_rate = NULL"
        )
        rebuild_aggregates(analytics, [DAY], pipeline_config)
        row = analytics.fetch_one(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15'"
        )
        assert row["on_time_cnt"] == 1
        assert row["completed_cnt"] == 1
        assert float(row["delay_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["completion_rate"]) == pytest.approx(33.33, abs=0.01)
        assert float(row["cancel_rate"]) == pytest.approx(33.33, abs=0.01)

    def test_重算幂等(self, analytics, pipeline_config) -> None:
        before = analytics.fetch_all(
            "SELECT stat_date, airline_id, flight_cnt, on_time_cnt, cancel_cnt, "
            "completed_cnt FROM dws_flight_daily ORDER BY stat_date, airline_id"
        )
        rebuild_aggregates(analytics, [DAY], pipeline_config)
        after = analytics.fetch_all(
            "SELECT stat_date, airline_id, flight_cnt, on_time_cnt, cancel_cnt, "
            "completed_cnt FROM dws_flight_daily ORDER BY stat_date, airline_id"
        )
        assert before == after

    def test_空日期不报错(self, db, pipeline_config) -> None:
        counts = rebuild_aggregates(db, [], pipeline_config)
        assert all(value == 0 for value in counts.values())

    def test_重算中途失败整体回滚(
        self, analytics, pipeline_config, monkeypatch
    ) -> None:
        import aerodata.layers.rebuild as rebuild_module

        before = analytics.fetch_one(
            "SELECT flight_cnt, updated_at FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15'"
        )

        def _boom(*args, **kwargs):
            raise RuntimeError("ADS 重算失败")

        monkeypatch.setattr(rebuild_module, "rebuild_ads", _boom)
        with pytest.raises(RuntimeError, match="ADS 重算失败"):
            rebuild_aggregates(analytics, [DAY], pipeline_config)

        after = analytics.fetch_one(
            "SELECT flight_cnt, updated_at FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15'"
        )
        assert after == before
