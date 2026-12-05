"""Batch 2.3A.1 补充验收：全量重算日期安全、异常日期身份、九主题准入与重算、迁移。

本文件只验证 Batch 2.3A 日期治理范围，不扩展身份/状态/维度治理。
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import pytest

from aerodata.config import PipelineConfig, SourceConfig
from aerodata.db.engine import Database
from aerodata.db.schema import create_all
from aerodata.etl.cleaning import DWD_COLUMNS, DimensionIndex, FlightTransformer, dwd_values
from aerodata.etl.standards import normalize_airport_key
from aerodata.dimensions import ensure_date_dimension, load_dimensions
from aerodata.layers.rebuild import (
    backfill_legacy_date_flags,
    dates_in_dwd,
    filter_valid_rebuild_dates,
    rebuild_aggregates,
)
from aerodata.quality.quarantine import requeue_quarantine

from .conftest import make_record
from .test_pipeline import run

DAY = date(2026, 1, 15)
DAY2 = date(2026, 1, 16)
DAY3 = date(2026, 1, 17)
INVALID_DATES = ("1900-01-01", "2099-01-01")


def _add_airport(db: Database, code: str, name: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    key = normalize_airport_key(name)
    db.upsert(
        "dim_airport",
        ["airport_code", "airport_name", "airport_name_norm", "airport_name_en",
         "city", "country", "country_code", "is_hub", "source", "created_at", "updated_at"],
        [[code, name, key, "", "测试", "中国", "CN", 0, "test", stamp, stamp]],
        key_columns=["airport_code"],
    )
    db.upsert(
        "dim_airport_alias",
        ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
        [[name, key, code, "test", stamp, stamp]],
        key_columns=["alias_name_norm"],
    )


def _mixed_records() -> list[dict]:
    """一个批次：正常 + 缺日期 + 非法日期 + 超未来日期。"""
    return [
        make_record(flight_no="SQ830", flight_date="2026-01-15"),
        make_record(flight_no="SQ900", flight_date=""),
        make_record(flight_no="SQ901", flight_date="2026-13-45"),
        make_record(flight_no="SQ902", flight_date="2099-01-01"),
    ]


def _count(db: Database, table: str, where: str = "", params=()) -> int:
    sql = f"SELECT COUNT(*) AS c FROM {table}"
    if where:
        sql += f" WHERE {where}"
    return int(db.fetch_one(sql, params)["c"])


def _snapshot(db: Database, table: str, stat_date: str) -> list[dict]:
    """对比业务结果：排除自增 id 与每次运行都会变化的 updated_at。"""
    rows = db.fetch_all(
        f"SELECT * FROM {table} WHERE stat_date = ? ORDER BY 1, 2", (stat_date,)
    )
    return [{k: v for k, v in row.items() if k not in {"id", "updated_at"}} for row in rows]


# ---------------------------------------------------------------------------
# 1. 全量重算日期范围安全
# ---------------------------------------------------------------------------
class TestFullRebuildDateRange:
    def test_dates_in_dwd只返回有效日期(self, db, pipeline_config):
        run(db, pipeline_config, _mixed_records())
        assert dates_in_dwd(db) == [DAY]

    def test_全量重算跳过非法日期(self, db, pipeline_config):
        run(db, pipeline_config, _mixed_records())
        counts = rebuild_aggregates(db, dates_in_dwd(db), pipeline_config)
        assert counts["dws_flight_daily"] == 1
        assert counts["ads_*"] > 0
        # 没有为无效日期生成任何 ADS 覆盖/网络行
        for table in ("ads_network_daily", "ads_airline_daily",
                      "ads_route_coverage_daily", "ads_region_flow_daily"):
            for bad in INVALID_DATES:
                assert _count(db, table, "stat_date = ?", (bad,)) == 0

    def test_显式无效日期被过滤(self, db, pipeline_config):
        run(db, pipeline_config, _mixed_records())
        dates = filter_valid_rebuild_dates(
            [date(1900, 1, 1), date(2099, 1, 1), DAY], pipeline_config
        )
        assert dates == [DAY]
        # 显式传入无效日期也不应产生任何行、不扩展日期维度
        before = db.count("dim_date")
        counts = rebuild_aggregates(
            db, [date(1900, 1, 1), date(2099, 1, 1)], pipeline_config
        )
        assert counts["dws_flight_daily"] == 0
        assert db.count("dim_date") == before

    def test_日期维度不被无效日期扩展(self, db, pipeline_config):
        run(db, pipeline_config, _mixed_records())
        bad_dim = db.fetch_all(
            "SELECT full_date FROM dim_date WHERE full_date IN (?, ?)",
            [date(1900, 1, 1), date(2099, 1, 1)],
        )
        assert bad_dim == []
        rebuild_aggregates(
            db, [date(1900, 1, 1), date(2099, 1, 1)], pipeline_config
        )
        bad_dim = db.fetch_all(
            "SELECT full_date FROM dim_date WHERE full_date IN (?, ?)",
            [date(1900, 1, 1), date(2099, 1, 1)],
        )
        assert bad_dim == []

    def test_只有无效日期时重算为空(self, db, pipeline_config):
        # 直接构造只有无效日期的 DWD（模拟历史脏数据）
        tx = FlightTransformer(DimensionIndex.load(db), default_date=DAY)
        row = tx.transform(make_record(flight_no="SQ910", flight_date="bad-date")).row
        row["created_at"] = row["updated_at"] = "2026-01-01 00:00:00"
        db.upsert("dwd_flight", DWD_COLUMNS, [dwd_values(row)], key_columns=["flight_id"])
        assert dates_in_dwd(db) == []
        counts = rebuild_aggregates(db, dates_in_dwd(db), pipeline_config)
        assert counts["dws_flight_daily"] == 0
        assert _count(db, "ads_route_coverage_daily") == 0

    def test_全量与指定日期结果一致(self, db, pipeline_config):
        run(db, pipeline_config, _mixed_records())
        rebuild_aggregates(db, dates_in_dwd(db), pipeline_config)
        full = _snapshot(db, "dws_flight_daily", DAY.isoformat())
        rebuild_aggregates(db, [DAY], pipeline_config)
        single = _snapshot(db, "dws_flight_daily", DAY.isoformat())
        assert full == single


# ---------------------------------------------------------------------------
# 2. 异常日期身份碰撞
# ---------------------------------------------------------------------------
def _collision_records() -> list[dict]:
    """航班号/机场/计划时间完全相同，日期一条缺失一条非法，其他字段不同。"""
    return [
        make_record(flight_no="SQ888", flight_date="", airline="新加坡航空",
                    dep_actual="08:45", arr_actual="13:40", status="已到达"),
        make_record(flight_no="SQ888", flight_date="bad-date", airline="中国东方航空",
                    dep_actual="09:10", arr_actual="14:05", status="延误"),
    ]


class TestInvalidDateIdentity:
    def test_不同异常记录不合并(self, db, pipeline_config):
        result = run(db, pipeline_config, _collision_records())
        assert result.source_row_cnt == 2
        assert db.count("ods_flight") == 2
        assert db.count("dwd_flight") == 2
        ids = [r["flight_id"] for r in db.fetch_all("SELECT flight_id FROM dwd_flight")]
        assert len(set(ids)) == 2
        hashes = [r["row_hash"] for r in db.fetch_all("SELECT row_hash FROM ods_flight")]
        assert len(set(hashes)) == 2

    def test_两条异常记录都可追溯(self, db, pipeline_config):
        run(db, pipeline_config, _collision_records())
        rows = db.fetch_all(
            "SELECT flight_no, date_valid, date_is_fallback, airline_name "
            "FROM dwd_flight ORDER BY airline_name"
        )
        assert len(rows) == 2
        assert all(r["date_valid"] == 0 and r["date_is_fallback"] == 1 for r in rows)
        codes = {r["rule_code"] for r in db.fetch_all(
            "SELECT DISTINCT rule_code FROM dq_flight_anomaly")}
        assert {"MISSING_FLIGHT_DATE", "INVALID_FLIGHT_DATE"} <= codes
        # 不同 flight_id 不会触发批内重复规则
        assert "DUPLICATE_FLIGHT" not in codes

    def test_同源重复采集幂等(self, db, pipeline_config):
        records = _collision_records()
        run(db, pipeline_config, records)
        before = db.count("dwd_flight")
        result = run(db, pipeline_config, records)
        assert result.dwd_insert_cnt == 0
        assert result.dwd_unchanged_cnt == 2
        assert db.count("dwd_flight") == before

    def test_正常ETL修复日期后旧审计行不进入统计(self, db, pipeline_config):
        """正常 ETL 无稳定源标识，旧临时审计行保留但 date_valid=0，不污染统计。"""
        run(db, pipeline_config, [make_record(flight_no="SQ960", flight_date="")])
        run(db, pipeline_config, [
            make_record(flight_no="SQ960", flight_date="2026-01-20",
                        dep_plan="08:35", arr_plan="13:20")
        ])
        rows = db.fetch_all(
            "SELECT flight_date, date_valid FROM dwd_flight WHERE flight_no='SQ960' "
            "ORDER BY flight_date"
        )
        assert len(rows) == 2
        assert any(r["date_valid"] == 0 for r in rows)
        assert any(r["flight_date"] == "2026-01-20" and r["date_valid"] == 1 for r in rows)
        # 统计只含有效日期，旧占位日期没有分组
        assert _count(db, "ads_network_daily", "stat_date='2026-01-20'") == 1
        assert _count(db, "ads_network_daily", "stat_date='1900-01-01'") == 0

    def test_重放修复日期后旧临时身份被清理(self, db, pipeline_config):
        # 机场未映射 + 日期非法 → 隔离
        record = make_record(flight_no="SQ889", flight_date="bad-date",
                             dep_airport="待修复机场C")
        run(db, pipeline_config, [record])
        old = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no='SQ889'")
        assert old["date_valid"] == 0 and old["date_is_fallback"] == 1
        _add_airport(db, "FXC", "待修复机场C")
        # 模拟源端修复日期：把隔离区原始报文中的日期改为有效值
        q = db.fetch_one("SELECT * FROM dq_quarantine WHERE status='OPEN'")
        raw = json.loads(q["raw_data"])
        raw["flight_date"] = "2026-01-20"
        db.execute("UPDATE dq_quarantine SET raw_data = ? WHERE quarantine_id = ?",
                   [json.dumps(raw, ensure_ascii=False), q["quarantine_id"]])
        replay = requeue_quarantine(db, pipeline_config,
                                   now=datetime(2026, 12, 10, 12, 0, 0))
        assert replay.resolved == 1
        assert "2026-01-20" in replay.affected_dates
        rows = db.fetch_all("SELECT * FROM dwd_flight WHERE flight_no='SQ889'")
        assert len(rows) == 1
        assert rows[0]["flight_date"] == "2026-01-20"
        assert rows[0]["date_valid"] == 1
        assert rows[0]["date_is_fallback"] == 0


# ---------------------------------------------------------------------------
# 3. 九主题混合数据准入
# ---------------------------------------------------------------------------
@pytest.fixture()
def mixed(db, pipeline_config):
    run(db, pipeline_config, _mixed_records())
    return db


class TestNineThemesMixed:
    def test_dws_flight_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM dws_flight_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["flight_cnt"] == 1

    def test_dws_route_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM dws_route_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["flight_cnt"] == 1

    def test_dws_airline_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM dws_airline_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["airline_id"] == "SQ"
        assert rows[0]["flight_cnt"] == 1

    def test_dws_airport_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM dws_airport_daily ORDER BY airport_code")
        assert [r["airport_code"] for r in rows] == ["PVG", "SIN"]
        assert all(r["stat_date"] == "2026-01-15" for r in rows)
        assert sum(r["total_flight_cnt"] for r in rows) == 2  # 出港 + 进港各 1

    def test_dws_region_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM dws_region_daily ORDER BY region_code")
        assert [r["region_code"] for r in rows] == ["EAS", "SEA"]
        assert all(r["stat_date"] == "2026-01-15" for r in rows)

    def test_ads_network_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM ads_network_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["flight_cnt"] == 1

    def test_ads_airline_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM ads_airline_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["flight_cnt"] == 1

    def test_ads_route_coverage_daily(self, mixed):
        rows = mixed.fetch_all(
            "SELECT * FROM ads_route_coverage_daily WHERE stat_date='2026-01-15'"
        )
        assert len(rows) == mixed.count("dim_route")
        assert sum(1 for r in rows if r["coverage_status"] == "COVERED") == 1
        assert sum(int(r["flight_cnt"] or 0) for r in rows) == 1
        for bad in INVALID_DATES:
            assert _count(mixed, "ads_route_coverage_daily", "stat_date = ?", (bad,)) == 0

    def test_ads_region_flow_daily(self, mixed):
        rows = mixed.fetch_all("SELECT * FROM ads_region_flow_daily")
        assert len(rows) == 1
        assert rows[0]["stat_date"] == "2026-01-15"
        assert rows[0]["dep_region_code"] == "SEA"
        assert rows[0]["arr_region_code"] == "EAS"
        assert rows[0]["flight_cnt"] == 1

    def test_九个主题均无无效日期分组(self, mixed):
        tables = (
            "dws_flight_daily", "dws_route_daily", "dws_airline_daily",
            "dws_airport_daily", "dws_region_daily",
            "ads_network_daily", "ads_airline_daily",
            "ads_route_coverage_daily", "ads_region_flow_daily",
        )
        for table in tables:
            for bad in INVALID_DATES:
                assert _count(mixed, table, "stat_date = ?", (bad,)) == 0

    def test_单侧机场缺失不错误影响其他主题(self, db, pipeline_config):
        """到达机场未映射：不应把记录从全网/航司/机场出港主题排除。

        这是"一个维度缺失只影响该主题"的准入验证，不是日期问题。
        """
        run(db, pipeline_config, [
            make_record(flight_no="SQ950", flight_date="2026-01-15",
                        arr_airport="未知到达机场", arr_city="未知"),
        ])
        # 全网 / 航司 / 出港机场 / 区域出港仍计入
        assert _count(db, "ads_network_daily", "stat_date='2026-01-15'") == 1
        assert db.fetch_one("SELECT flight_cnt FROM ads_network_daily")["flight_cnt"] == 1
        assert db.fetch_one("SELECT flight_cnt FROM dws_airline_daily")["flight_cnt"] == 1
        assert db.fetch_one(
            "SELECT dep_flight_cnt, arr_flight_cnt FROM dws_airport_daily WHERE airport_code='SIN'"
        )["dep_flight_cnt"] == 1
        # 航线 / 区域 OD 需要两侧机场，按设计排除
        assert _count(db, "dws_route_daily") == 0
        assert _count(db, "ads_region_flow_daily") == 0


# ---------------------------------------------------------------------------
# 4. 九主题重算
# ---------------------------------------------------------------------------
def _two_day_records() -> list[dict]:
    return [
        make_record(flight_no="SQ830", flight_date="2026-01-15"),
        make_record(flight_no="SQ831", flight_date="2026-01-16",
                    dep_plan="10:00", arr_plan="14:00"),
    ]


class TestNineThemeRebuild:
    @pytest.fixture()
    def rebuilt(self, db, pipeline_config):
        run(db, pipeline_config, _two_day_records())
        yield db, pipeline_config

    def test_有效变无效后五主题清空(self, rebuilt):
        db, cfg = rebuilt
        db.execute("UPDATE dwd_flight SET date_valid=0 WHERE flight_date='2026-01-15'")
        rebuild_aggregates(db, [DAY], cfg)
        for table in ("dws_flight_daily", "dws_route_daily", "dws_airline_daily",
                      "dws_airport_daily", "dws_region_daily",
                      "ads_network_daily", "ads_airline_daily", "ads_region_flow_daily"):
            assert _count(db, table, "stat_date = ?", (DAY.isoformat(),)) == 0, table

    def test_有效变无效后覆盖表变全UNCOVERED(self, rebuilt):
        db, cfg = rebuilt
        db.execute("UPDATE dwd_flight SET date_valid=0 WHERE flight_date='2026-01-15'")
        rebuild_aggregates(db, [DAY], cfg)
        rows = db.fetch_all(
            "SELECT coverage_status, flight_cnt FROM ads_route_coverage_daily "
            "WHERE stat_date = ?", (DAY.isoformat(),)
        )
        assert rows
        assert all(r["coverage_status"] == "UNCOVERED" for r in rows)
        assert sum(int(r["flight_cnt"] or 0) for r in rows) == 0

    def test_重算一个日期不影响另一个日期(self, rebuilt):
        db, cfg = rebuilt
        before = _snapshot(db, "dws_flight_daily", DAY2.isoformat())
        db.execute("UPDATE dwd_flight SET date_valid=0 WHERE flight_date='2026-01-15'")
        rebuild_aggregates(db, [DAY], cfg)
        after = _snapshot(db, "dws_flight_daily", DAY2.isoformat())
        assert before == after

    def test_无效变有效后进入正确日期(self, rebuilt):
        db, cfg = rebuilt
        # 模拟修复：把一条无效日期记录改为 DAY3 有效日期
        db.execute(
            "UPDATE dwd_flight SET flight_date=?, date_valid=1, date_is_fallback=0 "
            "WHERE flight_no='SQ830'", (DAY3.isoformat(),)
        )
        rebuild_aggregates(db, [DAY, DAY3], cfg)
        assert _count(db, "dws_flight_daily", "stat_date = ?", (DAY3.isoformat(),)) == 1
        assert _count(db, "ads_network_daily", "stat_date = ?", (DAY3.isoformat(),)) == 1
        # 旧日期已无有效事实，五主题清空、覆盖表 UNCOVERED
        assert _count(db, "dws_flight_daily", "stat_date = ?", (DAY.isoformat(),)) == 0
        assert _count(db, "ads_route_coverage_daily",
                      "stat_date = ? AND coverage_status = 'COVERED'",
                      (DAY.isoformat(),)) == 0

    def test_九主题无重复粒度(self, rebuilt):
        db, _ = rebuilt
        checks = {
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
        for table, keys in checks.items():
            total = db.count(table)
            distinct = db.scalar(
                f"SELECT COUNT(*) FROM (SELECT DISTINCT {', '.join(keys)} FROM {table}) AS t"
            )
            assert total == distinct, f"{table} 存在重复粒度"


# ---------------------------------------------------------------------------
# 5. 迁移与写入路径
# ---------------------------------------------------------------------------
class TestMigrationAndWrites:
    def test_真实旧库升级补列并回填(self, tmp_path):
        """模拟 Batch 2.3A 之前的 DWD：无 date_valid/date_is_fallback。"""
        from aerodata.db.engine import Database as _DB
        from aerodata.db.schema import DWD_FLIGHT, create_all, existing_columns
        from aerodata.config import DbConfig

        path = tmp_path / "legacy.db"
        db = _DB(DbConfig(dialect="sqlite", path=str(path))).connect()
        db.execute(
            "CREATE TABLE dwd_flight ("
            "flight_id VARCHAR(40) PRIMARY KEY, batch_id VARCHAR(32) NOT NULL, "
            "flight_date DATE NOT NULL, flight_no VARCHAR(32) NOT NULL, "
            "created_at DATETIME NOT NULL, updated_at DATETIME NOT NULL)"
        )
        db.execute(
            "INSERT INTO dwd_flight VALUES ('old1','b1','2099-01-01','SQ999',"
            "'2026-01-01 00:00:00','2026-01-01 00:00:00')"
        )
        assert "date_valid" not in existing_columns(db, "dwd_flight")
        create_all(db)
        assert {"date_valid", "date_is_fallback"} <= existing_columns(db, "dwd_flight")
        # 旧行由 DEFAULT 1 补齐，回填后超范围旧日期被标为无效
        cfg = PipelineConfig(source=SourceConfig())
        marked = backfill_legacy_date_flags(db, cfg)
        assert marked == 1
        row = db.fetch_one("SELECT date_valid, date_is_fallback FROM dwd_flight WHERE flight_id='old1'")
        assert row["date_valid"] == 0
        # 重复执行幂等
        assert backfill_legacy_date_flags(db, cfg) == 0
        db.close()

    def test_回填把超范围旧记录标为无效(self, db, pipeline_config):
        # 模拟旧库：date_valid 由 DEFAULT 1 补齐后，旧行 2099 被标为有效
        tx = FlightTransformer(DimensionIndex.load(db), default_date=DAY)
        row = tx.transform(make_record(flight_no="SQ920", flight_date="2099-01-01")).row
        row["date_valid"] = 1  # 模拟旧库默认值
        row["date_is_fallback"] = 0
        row["created_at"] = row["updated_at"] = "2026-01-01 00:00:00"
        db.upsert("dwd_flight", DWD_COLUMNS, [dwd_values(row)], key_columns=["flight_id"])
        marked = backfill_legacy_date_flags(db, pipeline_config)
        assert marked == 1
        assert db.fetch_one("SELECT date_valid FROM dwd_flight WHERE flight_no='SQ920'")["date_valid"] == 0

    def test_回填可重复执行且不动范围内日期(self, db, pipeline_config):
        tx = FlightTransformer(DimensionIndex.load(db), default_date=DAY)
        for i, raw_date in enumerate(("2099-01-01", "2026-01-15")):
            row = tx.transform(make_record(flight_no=f"SQ92{i}", flight_date=raw_date)).row
            row["created_at"] = row["updated_at"] = "2026-01-01 00:00:00"
            db.upsert("dwd_flight", DWD_COLUMNS, [dwd_values(row)], key_columns=["flight_id"])
        backfill_legacy_date_flags(db, pipeline_config)
        assert db.fetch_one("SELECT date_valid FROM dwd_flight WHERE flight_no='SQ921'")["date_valid"] == 1
        again = backfill_legacy_date_flags(db, pipeline_config)
        assert again == 0

    def test_dwd_values缺失日期标记时按无效写入(self):
        row = {"flight_id": "x", "flight_date": "1900-01-01"}
        values = dwd_values(row)
        mapping = dict(zip(DWD_COLUMNS, values))
        assert mapping["date_valid"] == 0
        assert mapping["date_is_fallback"] == 0

    def test_重放写入路径带日期标记(self, db, pipeline_config):
        record = make_record(flight_no="SQ930", flight_date="bad-date",
                             dep_airport="待修复机场D")
        run(db, pipeline_config, [record])
        _add_airport(db, "FXD", "待修复机场D")
        requeue_quarantine(db, pipeline_config, now=datetime(2026, 12, 10, 12, 0, 0))
        row = db.fetch_one("SELECT date_valid, date_is_fallback FROM dwd_flight WHERE flight_no='SQ930'")
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 1
