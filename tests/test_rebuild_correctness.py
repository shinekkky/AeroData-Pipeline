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


D1 = date(2026, 1, 15)
D2 = date(2026, 1, 16)


def _multi_date_records() -> list[dict]:
    """D1 两条、D2 两条，覆盖不同航司/机场/航线。"""
    return [
        make_record(
            flight_no="SQ830", flight_date="2026-01-15",
            dep_plan="08:35", dep_actual="08:41",
            arr_plan="13:20", arr_actual="13:35", status="已到达",
        ),
        make_record(
            flight_no="CA1501", flight_date="2026-01-15",
            airline="中国国际航空", dep_airport="北京首都", dep_city="北京",
            dep_country="中国", arr_airport="上海浦东", arr_city="上海",
            arr_country="中国", dep_plan="07:00", arr_plan="10:00",
            dep_actual="07:20", arr_actual="10:30", status="延误",
        ),
        make_record(
            flight_no="MU5101", flight_date="2026-01-16",
            airline="中国东方航空", dep_airport="上海浦东", dep_city="上海",
            dep_country="中国", arr_airport="广州白云", arr_city="广州",
            arr_country="中国", dep_plan="09:00", arr_plan="12:00",
            dep_actual="09:05", arr_actual="12:05", status="已到达",
        ),
        make_record(
            flight_no="SQ831", flight_date="2026-01-16",
            dep_plan="10:00", dep_actual="10:40",
            arr_plan="14:00", arr_actual="14:50", status="延误",
        ),
    ]


def _modify_d1(db: Database) -> None:
    """删除 D1 的 CA 航班，并把 D1 的 SQ 航班改成延误。"""
    db.execute(
        "DELETE FROM dwd_flight WHERE flight_no='CA1501' AND flight_date='2026-01-15'"
    )
    db.execute(
        "UPDATE dwd_flight SET flight_status='DELAYED', delay_status='DELAYED', "
        "dep_delay_min=30, arr_delay_min=35, flight_status_raw='延误' "
        "WHERE flight_no='SQ830' AND flight_date='2026-01-15'"
    )


#: 九个主题表的自然键，用于快照排序和重复检查
_TABLE_KEYS: dict[str, tuple[str, ...]] = {
    "dws_flight_daily": ("stat_date", "airline_id", "dep_airport_code"),
    "dws_route_daily": ("stat_date", "route_id"),
    "dws_airline_daily": ("stat_date", "airline_id"),
    "dws_airport_daily": ("stat_date", "airport_code"),
    "dws_region_daily": ("stat_date", "region_code"),
    "ads_network_daily": ("stat_date",),
    "ads_airline_daily": ("stat_date", "airline_id"),
    "ads_route_coverage_daily": ("stat_date", "route_id"),
    "ads_region_flow_daily": ("stat_date", "dep_region_code", "arr_region_code"),
}


def _snapshot_day(db: Database, day: date) -> dict[str, list[dict]]:
    """读取某日期九个主题表的完整行，按自然键排序。"""
    snapshot: dict[str, list[dict]] = {}
    for table, keys in _TABLE_KEYS.items():
        order = ", ".join(keys)
        snapshot[table] = db.fetch_all(
            f"SELECT * FROM {table} WHERE stat_date = ? ORDER BY {order}",
            [day.isoformat()],
        )
    return snapshot


def _assert_no_duplicate_grains(db: Database, day: date) -> None:
    for table, keys in _TABLE_KEYS.items():
        columns = ", ".join(keys)
        duplicates = db.fetch_all(
            f"SELECT {columns}, COUNT(*) AS c FROM {table} "
            f"WHERE stat_date = ? GROUP BY {columns} HAVING COUNT(*) > 1",
            [day.isoformat()],
        )
        assert duplicates == [], f"{table} 存在重复粒度: {duplicates[:3]}"


def _keyed(rows: list[dict], fields: tuple[str, ...]) -> dict[tuple, dict]:
    return {tuple(row[field] for field in fields): row for row in rows}


def _compare_grouped(
    db: Database,
    table: str,
    day: date,
    expected_sql: str,
    params: list,
    key_fields: tuple[str, ...],
    int_fields: tuple[str, ...],
    float_fields: tuple[str, ...] = (),
) -> None:
    """把 SQL 独立重聚合结果与主题表实际行逐组比较。"""
    expected = _keyed(db.fetch_all(expected_sql, params), key_fields)
    actual = _keyed(
        db.fetch_all(
            f"SELECT * FROM {table} WHERE stat_date = ?", [day.isoformat()]
        ),
        key_fields,
    )
    assert set(expected) == set(actual), (
        f"{table} 分组不一致: expected={sorted(expected)[:5]} "
        f"actual={sorted(actual)[:5]}"
    )
    for key, expected_row in expected.items():
        actual_row = actual[key]
        for field in int_fields:
            assert int(actual_row.get(field) or 0) == int(expected_row.get(field) or 0), (
                f"{table} {key} {field}: actual={actual_row.get(field)} "
                f"expected={expected_row.get(field)}"
            )
        for field in float_fields:
            exp = expected_row.get(field)
            act = actual_row.get(field)
            if exp is None and act is None:
                continue
            assert exp is not None and act is not None, f"{table} {key} {field} 空值不一致"
            assert float(act) == pytest.approx(float(exp), abs=0.02), (
                f"{table} {key} {field}: actual={act} expected={exp}"
            )


def _assert_tables_match_dwd(db: Database, day: date) -> None:
    """用独立 SQL 从 DWD 重聚合，校验五个 DWS + 四个 ADS 主题。"""
    iso = day.isoformat()
    threshold = 15

    _compare_grouped(
        db, "dws_flight_daily", day,
        """
        SELECT airline_id, dep_airport_code,
               COUNT(*) AS flight_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN flight_status='ARRIVED' THEN 1 ELSE 0 END) AS completed_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS dep_delay_cnt,
               SUM(CASE WHEN arr_delay_min IS NOT NULL AND arr_delay_min >= ? THEN 1 ELSE 0 END) AS arr_delay_cnt,
               SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               AVG(dep_delay_min) AS avg_dep_delay_min,
               AVG(arr_delay_min) AS avg_arr_delay_min
        FROM dwd_flight WHERE flight_date = ? GROUP BY airline_id, dep_airport_code
        """,
        [threshold, iso],
        ("airline_id", "dep_airport_code"),
        ("flight_cnt", "on_time_cnt", "completed_cnt", "dep_delay_cnt",
         "arr_delay_cnt", "early_cnt", "cancel_cnt"),
        ("avg_dep_delay_min", "avg_arr_delay_min"),
    )

    _compare_grouped(
        db, "dws_route_daily", day,
        """
        SELECT route_id,
               COUNT(*) AS flight_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delay_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               SUM(CASE WHEN flight_status='ARRIVED' THEN 1 ELSE 0 END) AS completed_cnt,
               AVG(dep_delay_min) AS avg_dep_delay_min,
               AVG(arr_delay_min) AS avg_arr_delay_min
        FROM dwd_flight WHERE flight_date = ? AND route_id <> ''
        GROUP BY route_id
        """,
        [iso],
        ("route_id",),
        ("flight_cnt", "delay_cnt", "on_time_cnt", "early_cnt", "cancel_cnt", "completed_cnt"),
        ("avg_dep_delay_min", "avg_arr_delay_min"),
    )

    _compare_grouped(
        db, "dws_airline_daily", day,
        """
        SELECT airline_id,
               COUNT(*) AS flight_cnt,
               COUNT(DISTINCT CASE WHEN route_id <> '' THEN route_id END) AS route_cnt,
               COUNT(DISTINCT CASE WHEN dep_airport_code <> '' THEN dep_airport_code END) AS dep_airport_cnt,
               COUNT(DISTINCT CASE WHEN arr_airport_code <> '' THEN arr_airport_code END) AS arr_airport_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               AVG(dep_delay_min) AS avg_dep_delay_min,
               AVG(arr_delay_min) AS avg_arr_delay_min
        FROM dwd_flight WHERE flight_date = ? GROUP BY airline_id
        """,
        [iso],
        ("airline_id",),
        ("flight_cnt", "route_cnt", "dep_airport_cnt", "arr_airport_cnt",
         "on_time_cnt", "delayed_cnt", "early_cnt", "cancel_cnt"),
        ("avg_dep_delay_min", "avg_arr_delay_min"),
    )

    _compare_grouped(
        db, "dws_airport_daily", day,
        """
        SELECT airport_code,
               SUM(CASE WHEN side='DEP' THEN 1 ELSE 0 END) AS dep_flight_cnt,
               SUM(CASE WHEN side='ARR' THEN 1 ELSE 0 END) AS arr_flight_cnt,
               COUNT(*) AS total_flight_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               SUM(CASE WHEN side='DEP' AND delay_status='ON_TIME' THEN 1 ELSE 0 END) AS dep_on_time_cnt,
               SUM(CASE WHEN side='DEP' AND delay_status='DELAYED' THEN 1 ELSE 0 END) AS dep_delayed_cnt,
               SUM(CASE WHEN side='DEP' AND delay_status='CANCELLED' THEN 1 ELSE 0 END) AS dep_cancel_cnt,
               SUM(CASE WHEN side='ARR' AND arr_delay_min IS NOT NULL AND arr_delay_min < ? THEN 1 ELSE 0 END) AS arr_on_time_cnt,
               SUM(CASE WHEN side='ARR' AND arr_delay_min IS NOT NULL AND arr_delay_min >= ? THEN 1 ELSE 0 END) AS arr_delayed_cnt,
               SUM(CASE WHEN side='ARR' AND delay_status='CANCELLED' THEN 1 ELSE 0 END) AS arr_cancel_cnt
        FROM (
            SELECT 'DEP' AS side, dep_airport_code AS airport_code,
                   delay_status, dep_delay_min, NULL AS arr_delay_min
            FROM dwd_flight WHERE flight_date = ? AND dep_airport_code <> ''
            UNION ALL
            SELECT 'ARR' AS side, arr_airport_code AS airport_code,
                   delay_status, NULL AS dep_delay_min, arr_delay_min
            FROM dwd_flight WHERE flight_date = ? AND arr_airport_code <> ''
        ) x
        GROUP BY airport_code
        """,
        [threshold, threshold, iso, iso],
        ("airport_code",),
        ("dep_flight_cnt", "arr_flight_cnt", "total_flight_cnt", "on_time_cnt",
         "delayed_cnt", "cancel_cnt", "dep_on_time_cnt", "dep_delayed_cnt",
         "dep_cancel_cnt", "arr_on_time_cnt", "arr_delayed_cnt", "arr_cancel_cnt"),
    )

    _compare_grouped(
        db, "dws_region_daily", day,
        """
        SELECT COALESCE(r.region_code, 'OTH') AS region_code,
               SUM(CASE WHEN x.side='DEP' THEN 1 ELSE 0 END) AS dep_flight_cnt,
               SUM(CASE WHEN x.side='ARR' THEN 1 ELSE 0 END) AS arr_flight_cnt,
               SUM(CASE WHEN x.delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN x.delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN x.delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt
        FROM (
            SELECT 'DEP' AS side, d.delay_status, a.country_code
            FROM dwd_flight d LEFT JOIN dim_airport a ON d.dep_airport_code = a.airport_code
            WHERE d.flight_date = ? AND d.dep_airport_code <> ''
            UNION ALL
            SELECT 'ARR' AS side, d.delay_status, a.country_code
            FROM dwd_flight d LEFT JOIN dim_airport a ON d.arr_airport_code = a.airport_code
            WHERE d.flight_date = ? AND d.arr_airport_code <> ''
        ) x
        LEFT JOIN dim_region r ON x.country_code = r.country_code
        GROUP BY COALESCE(r.region_code, 'OTH')
        """,
        [iso, iso],
        ("region_code",),
        ("dep_flight_cnt", "arr_flight_cnt", "on_time_cnt", "delayed_cnt", "cancel_cnt"),
    )

    _compare_grouped(
        db, "ads_network_daily", day,
        """
        SELECT flight_date AS stat_date,
               COUNT(*) AS flight_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               SUM(CASE WHEN delay_status='UNKNOWN' THEN 1 ELSE 0 END) AS unknown_cnt,
               COUNT(DISTINCT CASE WHEN route_id <> '' THEN route_id END) AS route_cnt
        FROM dwd_flight WHERE flight_date = ? GROUP BY flight_date
        """,
        [iso],
        ("stat_date",),
        ("flight_cnt", "on_time_cnt", "delayed_cnt", "early_cnt", "cancel_cnt",
         "unknown_cnt", "route_cnt"),
    )

    _compare_grouped(
        db, "ads_airline_daily", day,
        """
        SELECT airline_id,
               COUNT(*) AS flight_cnt,
               COUNT(DISTINCT CASE WHEN route_id <> '' THEN route_id END) AS route_cnt,
               COUNT(DISTINCT CASE WHEN dep_airport_code <> '' THEN dep_airport_code END) AS dep_airport_cnt,
               COUNT(DISTINCT CASE WHEN arr_airport_code <> '' THEN arr_airport_code END) AS arr_airport_cnt,
               SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               AVG(dep_delay_min) AS avg_dep_delay_min,
               AVG(arr_delay_min) AS avg_arr_delay_min
        FROM dwd_flight WHERE flight_date = ? GROUP BY airline_id
        """,
        [iso],
        ("airline_id",),
        ("flight_cnt", "route_cnt", "dep_airport_cnt", "arr_airport_cnt",
         "on_time_cnt", "delayed_cnt", "early_cnt", "cancel_cnt"),
        ("avg_dep_delay_min", "avg_arr_delay_min"),
    )

    # ADS 航线覆盖：有航班的航线必须 COVERED，其余维表航线必须 UNCOVERED
    covered = _keyed(
        db.fetch_all(
            """
            SELECT route_id,
                   COUNT(*) AS flight_cnt,
                   SUM(CASE WHEN delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
                   SUM(CASE WHEN delay_status='DELAYED' THEN 1 ELSE 0 END) AS delay_cnt,
                   SUM(CASE WHEN delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
                   SUM(CASE WHEN delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt
            FROM dwd_flight WHERE flight_date = ? AND route_id <> ''
            GROUP BY route_id
            """,
            [iso],
        ),
        ("route_id",),
    )
    coverage_rows = db.fetch_all(
        "SELECT * FROM ads_route_coverage_daily WHERE stat_date = ?", [iso]
    )
    coverage = _keyed(coverage_rows, ("route_id",))
    assert len(coverage_rows) == db.count("dim_route")
    assert set(covered) <= set(coverage)
    for route_id, expected_row in covered.items():
        actual_row = coverage[route_id]
        assert actual_row["coverage_status"] == "COVERED"
        for field in ("flight_cnt", "on_time_cnt", "delay_cnt", "early_cnt", "cancel_cnt"):
            assert int(actual_row[field] or 0) == int(expected_row[field] or 0)
    for route_id, actual_row in coverage.items():
        if route_id not in covered:
            assert actual_row["coverage_status"] == "UNCOVERED"
            assert int(actual_row["flight_cnt"] or 0) == 0

    _compare_grouped(
        db, "ads_region_flow_daily", day,
        """
        SELECT COALESCE(dr.region_code, 'OTH') AS dep_region_code,
               COALESCE(ar.region_code, 'OTH') AS arr_region_code,
               COUNT(*) AS flight_cnt,
               SUM(CASE WHEN d.delay_status='ON_TIME' THEN 1 ELSE 0 END) AS on_time_cnt,
               SUM(CASE WHEN d.delay_status='DELAYED' THEN 1 ELSE 0 END) AS delayed_cnt,
               SUM(CASE WHEN d.delay_status='EARLY' THEN 1 ELSE 0 END) AS early_cnt,
               SUM(CASE WHEN d.delay_status='CANCELLED' THEN 1 ELSE 0 END) AS cancel_cnt,
               AVG(d.dep_delay_min) AS avg_dep_delay_min,
               AVG(d.arr_delay_min) AS avg_arr_delay_min
        FROM dwd_flight d
        LEFT JOIN dim_airport da ON d.dep_airport_code = da.airport_code
        LEFT JOIN dim_airport aa ON d.arr_airport_code = aa.airport_code
        LEFT JOIN dim_region dr ON da.country_code = dr.country_code
        LEFT JOIN dim_region ar ON aa.country_code = ar.country_code
        WHERE d.flight_date = ? AND d.dep_airport_code <> '' AND d.arr_airport_code <> ''
        GROUP BY COALESCE(dr.region_code, 'OTH'), COALESCE(ar.region_code, 'OTH')
        """,
        [iso],
        ("dep_region_code", "arr_region_code"),
        ("flight_cnt", "on_time_cnt", "delayed_cnt", "early_cnt", "cancel_cnt"),
        ("avg_dep_delay_min", "avg_arr_delay_min"),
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


class TestMultiDateRebuild:
    def test_批量重算多日期(self, db, pipeline_config) -> None:
        run(db, pipeline_config, _multi_date_records())
        _modify_d1(db)

        rebuild_aggregates(db, [D1, D2], pipeline_config)

        # D1：旧 CA/PEK 分组消失，SQ 航班变成延误
        assert db.count(
            "dws_flight_daily",
            "stat_date=? AND dep_airport_code='PEK'",
            [D1.isoformat()],
        ) == 0
        assert db.count(
            "dws_airline_daily",
            "stat_date=? AND airline_id='CA'",
            [D1.isoformat()],
        ) == 0
        assert db.count(
            "dws_airport_daily",
            "stat_date=? AND airport_code='PEK'",
            [D1.isoformat()],
        ) == 0
        assert db.count(
            "ads_airline_daily",
            "stat_date=? AND airline_id='CA'",
            [D1.isoformat()],
        ) == 0

        d1_flight = db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date=?", [D1.isoformat()]
        )
        assert len(d1_flight) == 1
        assert d1_flight[0]["flight_cnt"] == 1
        assert d1_flight[0]["dep_delay_cnt"] == 1
        assert d1_flight[0]["on_time_cnt"] == 0
        assert d1_flight[0]["completed_cnt"] == 0

        # D2：两条航班的分组保持不变，结果仍正确
        d2_flight = db.fetch_all(
            "SELECT * FROM dws_flight_daily WHERE stat_date=?", [D2.isoformat()]
        )
        assert len(d2_flight) == 2
        d2_by_airline = {row["airline_id"]: row for row in d2_flight}
        assert d2_by_airline["MU"]["on_time_cnt"] == 1
        assert d2_by_airline["MU"]["completed_cnt"] == 1
        assert d2_by_airline["SQ"]["dep_delay_cnt"] == 1
        assert d2_by_airline["SQ"]["on_time_cnt"] == 0

        # 九个主题均无重复粒度
        _assert_no_duplicate_grains(db, D1)
        _assert_no_duplicate_grains(db, D2)

        # 五个 DWS + 四个 ADS 均与 DWD 独立重聚合一致
        _assert_tables_match_dwd(db, D1)
        _assert_tables_match_dwd(db, D2)

    def test_只重算指定日期不影响其他日期(self, db, pipeline_config) -> None:
        run(db, pipeline_config, _multi_date_records())

        before_d1 = _snapshot_day(db, D1)
        before_d2 = _snapshot_day(db, D2)
        _modify_d1(db)

        rebuild_aggregates(db, [D1], pipeline_config)

        after_d2 = _snapshot_day(db, D2)
        after_d1 = _snapshot_day(db, D1)

        # D2 的数量、主键集合、全部字段（含 updated_at）都不应变化
        for table, keys in _TABLE_KEYS.items():
            assert len(before_d2[table]) == len(after_d2[table]), table
            assert {
                tuple(row[key] for key in keys) for row in before_d2[table]
            } == {
                tuple(row[key] for key in keys) for row in after_d2[table]
            }, table
            assert before_d2[table] == after_d2[table], table

        # D1 必须发生预期变化：CA/PEK 旧分组消失，SQ 变为延误
        assert any(
            row["dep_airport_code"] == "PEK"
            for row in before_d1["dws_flight_daily"]
        )
        assert not any(
            row["dep_airport_code"] == "PEK"
            for row in after_d1["dws_flight_daily"]
        )
        d1_sq = next(
            row for row in after_d1["dws_flight_daily"]
            if row["airline_id"] == "SQ" and row["dep_airport_code"] == "SIN"
        )
        assert d1_sq["dep_delay_cnt"] == 1
        assert d1_sq["on_time_cnt"] == 0
        assert d1_sq["completed_cnt"] == 0

        # D1/D2 不交叉污染，且两日结果仍与 DWD 重聚合一致
        _assert_no_duplicate_grains(db, D1)
        _assert_no_duplicate_grains(db, D2)
        _assert_tables_match_dwd(db, D1)
        _assert_tables_match_dwd(db, D2)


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
