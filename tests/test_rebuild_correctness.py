"""Batch 1：DWS/ADS 按日期重算必须删除陈旧分组。

覆盖：

* 隔离修复后旧空分组消失
* DWD 删除后 DWS/ADS 旧分组消失
* 航线维表删除后 ADS 旧航线行清理
* 空日期重算清空旧汇总
* 重算中途失败不部分删除/部分更新
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from aerodata.db.engine import Database
from aerodata.etl.standards import normalize_airport_key
from aerodata.layers.ads import rebuild_ads
from aerodata.layers.dws import rebuild_daily
from aerodata.layers.rebuild import rebuild_aggregates
from aerodata.quality.quarantine import requeue_quarantine

from .conftest import make_record
from .test_pipeline import run

DAY = date(2026, 1, 15)


def _quarantine_record():
    return make_record(
        flight_no="SQ705",
        flight_date="2026-01-15",
        dep_airport="待修复机场",
        dep_city="某城",
        dep_country="中国",
        dep_plan="13:00",
        dep_actual="13:05",
        arr_airport="上海浦东",
        arr_city="上海",
        arr_country="中国",
        arr_plan="16:00",
        arr_actual="16:05",
        status="已到达",
    )


def _add_airport(db: Database, code: str, name: str, country_code: str = "CN") -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    norm = normalize_airport_key(name)
    db.upsert(
        "dim_airport",
        [
            "airport_code", "airport_name", "airport_name_norm", "airport_name_en",
            "city", "country", "country_code", "is_hub", "source", "created_at", "updated_at",
        ],
        [[code, name, norm, "", "某城", "中国", country_code, 0, "test", stamp, stamp]],
        key_columns=["airport_code"],
    )
    db.upsert(
        "dim_airport_alias",
        ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
        [[name, norm, code, "test", stamp, stamp]],
        key_columns=["alias_name_norm"],
    )


class TestStaleGroupCleanup:
    def test_隔离修复后旧空分组消失(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [_quarantine_record()])

        before = db.fetch_all(
            "SELECT dep_airport_code, flight_cnt FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15' AND dep_airport_code=''"
        )
        assert len(before) == 1
        assert before[0]["flight_cnt"] == 1

        _add_airport(db, "FIX", "待修复机场")
        replay = requeue_quarantine(db, pipeline_config)
        assert replay.resolved == 1

        empty_group = db.count(
            "dws_flight_daily",
            "stat_date='2026-01-15' AND dep_airport_code=''",
        )
        fixed_group = db.fetch_one(
            "SELECT flight_cnt FROM dws_flight_daily "
            "WHERE stat_date='2026-01-15' AND dep_airport_code='FIX'"
        )
        assert empty_group == 0, "修复后旧空分组必须消失"
        assert fixed_group is not None
        assert fixed_group["flight_cnt"] == 1
        assert db.count("dwd_flight", "flight_date='2026-01-15'") == 1
        assert db.count("ads_network_daily", "stat_date='2026-01-15'") == 1
        assert db.fetch_one(
            "SELECT flight_cnt FROM ads_region_flow_daily "
            "WHERE stat_date='2026-01-15' AND dep_region_code='EAS' "
            "AND arr_region_code='EAS'"
        )["flight_cnt"] == 1

    def test_DWD删除后DWS和ADS旧分组消失(self, db, pipeline_config) -> None:
        records = [
            make_record(flight_no="SQ830", flight_date="2026-01-15"),
            make_record(
                flight_no="CA1501",
                flight_date="2026-01-15",
                airline="中国国际航空",
                dep_airport="北京首都",
                dep_city="北京",
                dep_country="中国",
                arr_airport="上海浦东",
                arr_city="上海",
                arr_country="中国",
                dep_plan="07:00",
                arr_plan="10:00",
                dep_actual="07:20",
                arr_actual="10:30",
            ),
        ]
        run(db, pipeline_config, records)
        assert db.count("dws_flight_daily", "stat_date='2026-01-15'") == 2
        assert db.count("dws_airline_daily", "stat_date='2026-01-15'") == 2

        db.execute("DELETE FROM dwd_flight WHERE flight_no = 'CA1501'")
        rebuild_aggregates(db, [DAY], pipeline_config)

        assert db.count("dws_flight_daily", "stat_date='2026-01-15'") == 1
        assert db.count(
            "dws_flight_daily",
            "stat_date='2026-01-15' AND dep_airport_code='PEK'",
        ) == 0
        assert db.count(
            "dws_airline_daily",
            "stat_date='2026-01-15' AND airline_id='CA'",
        ) == 0
        assert db.count(
            "dws_airport_daily",
            "stat_date='2026-01-15' AND airport_code='PEK'",
        ) == 0
        assert db.count(
            "ads_airline_daily",
            "stat_date='2026-01-15' AND airline_id='CA'",
        ) == 0
        network = db.fetch_one(
            "SELECT flight_cnt FROM ads_network_daily WHERE stat_date='2026-01-15'"
        )
        assert network["flight_cnt"] == 1

    def test_航线维表删除后ADS旧航线行清理(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        route = db.fetch_one(
            "SELECT route_id FROM dwd_flight WHERE flight_no='SQ830'"
        )
        route_id = route["route_id"]
        assert db.count(
            "ads_route_coverage_daily",
            "stat_date='2026-01-15' AND route_id=?",
            (route_id,),
        ) == 1

        db.execute("DELETE FROM dim_route WHERE route_id = ?", [route_id])
        rebuild_ads(db, [DAY])

        assert db.count(
            "ads_route_coverage_daily",
            "stat_date='2026-01-15' AND route_id=?",
            (route_id,),
        ) == 0
        assert db.count("ads_route_coverage_daily", "stat_date='2026-01-15'") == db.count(
            "dim_route"
        )

    def test_空日期重算清空旧汇总(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        db.execute("DELETE FROM dwd_flight WHERE flight_date = '2026-01-15'")

        rebuild_aggregates(db, [DAY], pipeline_config)

        for table in (
            "dws_flight_daily",
            "dws_route_daily",
            "dws_airline_daily",
            "dws_airport_daily",
            "dws_region_daily",
            "ads_network_daily",
            "ads_airline_daily",
            "ads_region_flow_daily",
        ):
            assert db.count(table, "stat_date='2026-01-15'") == 0, table

        # 覆盖表按“维表 × 日期”铺开：空日期应全部是 UNCOVERED，而不是旧 COVERED 行
        coverage = db.fetch_all(
            "SELECT flight_cnt, coverage_status FROM ads_route_coverage_daily "
            "WHERE stat_date='2026-01-15'"
        )
        assert len(coverage) == db.count("dim_route")
        assert all(row["coverage_status"] == "UNCOVERED" for row in coverage)
        assert all(row["flight_cnt"] == 0 for row in coverage)


class TestRebuildAtomicity:
    def test_重算中途失败回滚DWS和ADS(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.layers.rebuild as rebuild_module

        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        dws_before = db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15' ORDER BY airline_id"
        )
        ads_before = db.fetch_all(
            "SELECT * FROM ads_network_daily WHERE stat_date='2026-01-15'"
        )
        coverage_before = db.fetch_all(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date='2026-01-15' "
            "ORDER BY route_id"
        )

        def _boom(*args, **kwargs):
            raise RuntimeError("ADS 重算失败")

        monkeypatch.setattr(rebuild_module, "rebuild_ads", _boom)
        with pytest.raises(RuntimeError, match="ADS 重算失败"):
            rebuild_aggregates(db, [DAY], pipeline_config)

        assert db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15' ORDER BY airline_id"
        ) == dws_before
        assert db.fetch_all(
            "SELECT * FROM ads_network_daily WHERE stat_date='2026-01-15'"
        ) == ads_before
        assert db.fetch_all(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date='2026-01-15' "
            "ORDER BY route_id"
        ) == coverage_before

    def test_ADS子表失败不部分删除(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.layers.ads as ads_module

        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        before = {
            table: db.fetch_all(
                f"SELECT * FROM {table} WHERE stat_date='2026-01-15' ORDER BY 1"
            )
            for table in ("ads_network_daily", "ads_airline_daily")
        }

        def _boom(*args, **kwargs):
            raise RuntimeError("航线覆盖失败")

        monkeypatch.setattr(ads_module, "_rebuild_route_coverage", _boom)
        with pytest.raises(RuntimeError, match="航线覆盖失败"):
            rebuild_ads(db, [DAY])

        for table, rows in before.items():
            assert db.fetch_all(
                f"SELECT * FROM {table} WHERE stat_date='2026-01-15' ORDER BY 1"
            ) == rows, table

    def test_单表重算失败不删除旧行(self, db, pipeline_config, monkeypatch) -> None:
        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        before = db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15' ORDER BY airline_id"
        )

        original = db.upsert

        def _boom(table, *args, **kwargs):
            if table == "dws_flight_daily":
                raise RuntimeError("upsert 失败")
            return original(table, *args, **kwargs)

        monkeypatch.setattr(db, "upsert", _boom)
        with pytest.raises(RuntimeError, match="upsert 失败"):
            rebuild_daily(db, [DAY], delay_threshold_min=pipeline_config.delay_threshold_min)

        monkeypatch.undo()
        assert db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date='2026-01-15' ORDER BY airline_id"
        ) == before
