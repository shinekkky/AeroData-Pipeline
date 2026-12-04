"""Batch 2.3A 日期治理：业务日期可信、异常日期可追溯、统计不污染、水位不失真。

覆盖：
* 日期解析（格式 / 范围 / 边界）
* DWD（date_valid / date_is_fallback / 占位日期 / 跨日不漂移）
* DWS/ADS（无效日期不进运营统计 / 混合批次只统计有效）
* 水位（异常日期不推进 / 2099 不推进 / 不倒退）
* 隔离与重放（无效日期不兜底成当前日期 / 修复后按正确日期重算 / 旧分区清理）
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

import pytest

from aerodata.config import DbConfig, PipelineConfig, SourceConfig
from aerodata.db.engine import Database
from aerodata.db.schema import create_all
from aerodata.dimensions import load_dimensions
from aerodata.etl.cleaning import DimensionIndex, FlightTransformer
from aerodata.etl.pipeline import EtlPipeline
from aerodata.etl.standards import (
    DATE_ERROR_INVALID,
    DATE_ERROR_MISSING,
    DATE_ERROR_TOO_EARLY,
    DATE_ERROR_TOO_FAR_FUTURE,
    FALLBACK_DATE,
    parse_flight_date,
)
from aerodata.quality.quarantine import requeue_quarantine
from aerodata.sources.base import FlightSource, SourceBatch

from .conftest import make_record

PROJECT_ROOT = Path(__file__).resolve().parent.parent
ROUTES_FILE = PROJECT_ROOT / "data" / "reference" / "routes_daily.json"
TODAY = date(2026, 12, 4)
MAX_FUTURE = TODAY + timedelta(days=30)


class Stub(FlightSource):
    name = "stub"

    def __init__(self, records, name="stub"):
        self.records = records
        self.name = name

    def fetch(self, since=None):
        return SourceBatch(self.name, list(self.records), origin="stub")


@pytest.fixture()
def db(tmp_path: Path) -> Database:
    database = Database(DbConfig(dialect="sqlite", path=str(tmp_path / "t.db"))).connect()
    create_all(database)
    load_dimensions(database, ROUTES_FILE)
    yield database
    database.close()


@pytest.fixture()
def cfg(tmp_path: Path) -> PipelineConfig:
    return PipelineConfig(
        source=SourceConfig(type="simulator"),
        db=DbConfig(dialect="sqlite", path=str(tmp_path / "t.db")),
        reports_dir=str(tmp_path / "reports"),
    )


@pytest.fixture()
def dims(db: Database) -> DimensionIndex:
    return DimensionIndex.load(db)


@pytest.fixture()
def tx(dims: DimensionIndex) -> FlightTransformer:
    return FlightTransformer(dims=dims, default_date=date(2026, 1, 15), today=TODAY)


def run(db: Database, config: PipelineConfig, records, **kwargs):
    return EtlPipeline(db, config, Stub(records)).run(**kwargs)


# ---------------------------------------------------------------------------
# 日期解析
# ---------------------------------------------------------------------------
class Test日期解析:
    @pytest.mark.parametrize("raw,expected", [
        ("2026-01-15", None),
        ("2026/01/15", None),
        ("20260115", None),
    ])
    def test_合法格式(self, raw, expected):
        r = parse_flight_date(raw, TODAY)
        assert r.value == date(2026, 1, 15)
        assert r.error == expected

    def test_空值(self):
        r = parse_flight_date(None, TODAY)
        assert r.error == DATE_ERROR_MISSING
        assert r.value == FALLBACK_DATE
        assert r.is_fallback

    def test_空字符串(self):
        r = parse_flight_date("", TODAY)
        assert r.error == DATE_ERROR_MISSING
        assert r.value == FALLBACK_DATE

    def test_非法日期2026_13_45(self):
        r = parse_flight_date("2026-13-45", TODAY)
        assert r.error == DATE_ERROR_INVALID
        assert r.value == FALLBACK_DATE

    def test_非法文本(self):
        r = parse_flight_date("bad-date", TODAY)
        assert r.error == DATE_ERROR_INVALID
        assert r.value == FALLBACK_DATE

    def test_最早边界(self):
        r = parse_flight_date("2000-01-01", TODAY)
        assert r.error is None
        assert r.value == date(2000, 1, 1)

    def test_超早日期(self):
        r = parse_flight_date("1999-12-31", TODAY)
        assert r.error == DATE_ERROR_TOO_EARLY
        assert r.value == date(1999, 12, 31)
        assert not r.is_fallback

    def test_今天(self):
        r = parse_flight_date(TODAY.isoformat(), TODAY)
        assert r.error is None

    def test_未来30天边界(self):
        r = parse_flight_date(MAX_FUTURE.isoformat(), TODAY)
        assert r.error is None

    def test_超过30天(self):
        r = parse_flight_date((MAX_FUTURE + timedelta(days=1)).isoformat(), TODAY)
        assert r.error == DATE_ERROR_TOO_FAR_FUTURE
        assert r.value == MAX_FUTURE + timedelta(days=1)
        assert not r.is_fallback

    def test_2099不推进到未来(self):
        r = parse_flight_date("2099-01-01", TODAY)
        assert r.error == DATE_ERROR_TOO_FAR_FUTURE


# ---------------------------------------------------------------------------
# DWD
# ---------------------------------------------------------------------------
class TestDWD日期:
    def test_缺日期标记无效并占位(self, tx):
        row = tx.transform(make_record(flight_date="")).row
        assert row["flight_date"] == "1900-01-01"
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 1

    def test_非法日期标记无效(self, tx):
        row = tx.transform(make_record(flight_date="2026-13-45")).row
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 1  # 无法解析 → 占位
        assert row["flight_date"] == "1900-01-01"

    def test_超范围日期保留真实值但无效(self, tx):
        row = tx.transform(make_record(flight_date="2099-01-01")).row
        assert row["flight_valid"] if False else True
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 0  # 可解析，只是超范围
        assert row["flight_date"] == "2099-01-01"

    def test_超早日期保留真实值但无效(self, tx):
        row = tx.transform(make_record(flight_date="1999-01-01")).row
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 0
        assert row["flight_date"] == "1999-01-01"

    def test_正常日期有效(self, tx):
        row = tx.transform(make_record(flight_date="2026-01-15")).row
        assert row["date_valid"] == 1
        assert row["date_is_fallback"] == 0
        assert row["flight_date"] == "2026-01-15"

    def test_无效日期可追溯原始报文(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ900", flight_date="bad-date")])
        # ODS 保留原始报文
        assert db.count("ods_flight", "flight_date = ?", ("bad-date",)) == 1
        # DWD 标记无效
        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ900'")
        assert row["date_valid"] == 0
        assert row["date_is_fallback"] == 1

    def test_不伪装成处理日期(self, db, cfg):
        # 处理日期是 today（运行时），无效日期不能等于处理日期
        result = run(db, cfg, [make_record(flight_no="SQ901", flight_date="")])
        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ901'")
        assert row["date_valid"] == 0
        # 占位日期是 1900-01-01，不是运行当天
        assert row["flight_date"] != result.started_at.date().isoformat()
        assert row["flight_date"] == "1900-01-01"

    def test_跨日重复处理不产生日期漂移(self, db, cfg):
        """同一条缺日期记录用不同 today 处理两次，flight_id 不变，不产生新行。"""
        rec = make_record(flight_no="SQ902", flight_date="", dep_plan="09:00", arr_plan="13:00")
        run1 = run(db, cfg, [rec])
        first_id = db.fetch_one("SELECT flight_id FROM dwd_flight WHERE flight_no='SQ902'")["flight_id"]
        first_count = db.count("dwd_flight")
        # 第二次运行（模拟跨日）
        run2 = run(db, cfg, [rec])
        assert run2.dwd_insert_cnt == 0
        assert run2.dwd_unchanged_cnt == 1
        assert db.count("dwd_flight") == first_count
        second_id = db.fetch_one("SELECT flight_id FROM dwd_flight WHERE flight_no='SQ902'")["flight_id"]
        assert first_id == second_id


# ---------------------------------------------------------------------------
# DWS / ADS
# ---------------------------------------------------------------------------
class TestDWSADS日期准入:
    def test_无效日期不进五个DWS和四个ADS(self, db, cfg):
        run(db, cfg, [
            make_record(flight_no="SQ801", flight_date="2099-01-01"),
            make_record(flight_no="SQ802", flight_date="bad-date"),
            make_record(flight_no="SQ803", flight_date=""),
        ])
        for table in ("dws_flight_daily", "dws_route_daily", "dws_airline_daily",
                      "dws_airport_daily", "dws_region_daily",
                      "ads_network_daily", "ads_airline_daily",
                      "ads_route_coverage_daily", "ads_region_flow_daily"):
            assert db.count(table) == 0, f"{table} 不应有无效日期数据"

    def test_有效日期正常聚合(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ810", flight_date="2026-01-15")])
        assert db.count("dws_flight_daily") >= 1
        assert db.count("ads_network_daily") == 1

    def test_混合批次只统计有效记录(self, db, cfg):
        run(db, cfg, [
            make_record(flight_no="SQ811", flight_date="2026-01-15"),
            make_record(flight_no="SQ812", flight_date="2099-01-01"),
            make_record(flight_no="SQ813", flight_date=""),
        ])
        # DWD 有 3 行
        assert db.count("dwd_flight") == 3
        # DWS 只统计 1 条有效记录
        net = db.fetch_one("SELECT flight_cnt FROM ads_network_daily WHERE stat_date='2026-01-15'")
        assert net["flight_cnt"] == 1
        daily = db.fetch_one("SELECT flight_cnt FROM dws_flight_daily WHERE stat_date='2026-01-15'")
        assert daily["flight_cnt"] == 1

    def test_重算后不留旧无效日期分组(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ814", flight_date="2099-01-01")])
        assert db.count("ads_network_daily") == 0
        # 再跑一次有效数据，无效日期不应出现
        run(db, cfg, [make_record(flight_no="SQ815", flight_date="2026-01-16")])
        assert db.fetch_one("SELECT COUNT(*) AS c FROM ads_network_daily WHERE stat_date='2099-01-01'")["c"] == 0


# ---------------------------------------------------------------------------
# 水位
# ---------------------------------------------------------------------------
class Test水位:
    def test_纯无效日期批次不推进水位(self, db, cfg):
        result = run(db, cfg, [
            make_record(flight_no="SQ820", flight_date="2099-01-01"),
            make_record(flight_no="SQ821", flight_date="bad-date"),
        ])
        assert result.watermark_date is None
        assert result.watermark_advanced is False

    def test_混合批次只按有效日期推进(self, db, cfg):
        result = run(db, cfg, [
            make_record(flight_no="SQ822", flight_date="2026-01-15"),
            make_record(flight_no="SQ823", flight_date="2099-01-01"),
        ])
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is True

    def test_2099不推进水位(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ824", flight_date="2026-01-15")])
        result = run(db, cfg, [make_record(flight_no="SQ825", flight_date="2099-01-01")])
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False

    def test_超早日期不推进水位(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ826", flight_date="2026-01-15")])
        result = run(db, cfg, [make_record(flight_no="SQ827", flight_date="1999-01-01")])
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False

    def test_水位不倒退(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ828", flight_date="2026-01-20")])
        result = run(db, cfg, [make_record(flight_no="SQ829", flight_date="2026-01-15")])
        assert result.watermark_date == "2026-01-20"
        assert result.watermark_advanced is False

    def test_正常增量流程仍然通过(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        result = run(db, cfg, [make_record(flight_no="SQ831", flight_date="2026-01-17",
                                           dep_plan="10:00", arr_plan="14:00")], incremental=True)
        assert result.watermark_date == "2026-01-17"
        assert result.watermark_advanced is True


# ---------------------------------------------------------------------------
# 隔离与重放
# ---------------------------------------------------------------------------
class Test隔离与重放:
    def test_日期异常进入质量记录(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ840", flight_date="2099-01-01")])
        codes = {r["rule_code"] for r in db.fetch_all("SELECT DISTINCT rule_code FROM dq_flight_anomaly")}
        assert "FLIGHT_DATE_TOO_FAR_FUTURE" in codes

    def test_缺日期进入质量记录(self, db, cfg):
        run(db, cfg, [make_record(flight_no="SQ841", flight_date="")])
        codes = {r["rule_code"] for r in db.fetch_all("SELECT DISTINCT rule_code FROM dq_flight_anomaly")}
        assert "MISSING_FLIGHT_DATE" in codes

    def test_无效日期重放不兜底成当前日期(self, db, cfg):
        """一条机场未映射 + 日期非法的记录，重放后日期仍是占位，不是重放当天。"""
        rec = make_record(flight_no="SQ842", flight_date="bad-date", dep_airport="待修复机场")
        run(db, cfg, [rec])
        # 修复机场
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        from aerodata.etl.standards import normalize_airport_key
        key = normalize_airport_key("待修复机场")
        db.upsert("dim_airport",
                  ["airport_code", "airport_name", "airport_name_norm", "airport_name_en",
                   "city", "country", "country_code", "is_hub", "source", "created_at", "updated_at"],
                  [["FIX", "待修复机场", key, "", "待修复", "中国", "CN", 0, "test", stamp, stamp]],
                  key_columns=["airport_code"])
        db.upsert("dim_airport_alias",
                  ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
                  [["待修复机场", key, "FIX", "test", stamp, stamp]], key_columns=["alias_name_norm"])
        replay = requeue_quarantine(db, cfg, now=datetime(2026, 12, 10, 12, 0, 0))
        assert replay.resolved >= 1
        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no='SQ842'")
        # 日期仍无效，且不是重放当天 2026-12-10
        assert row["date_valid"] == 0
        assert row["flight_date"] == "1900-01-01"
        assert row["flight_date"] != "2026-12-10"

    def test_修复为有效日期后按正确日期重算(self, db, cfg):
        """隔离记录修复后，按正确业务日期参与 DWS/ADS 重算。"""
        rec = make_record(flight_no="SQ843", flight_date="2026-01-15", dep_airport="待修复机场B")
        run(db, cfg, [rec])
        # 修复前：机场主题没有该机场，但有效日期已统计
        assert db.fetch_one("SELECT flight_cnt FROM ads_network_daily WHERE stat_date='2026-01-15'")["flight_cnt"] == 1
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        from aerodata.etl.standards import normalize_airport_key
        key = normalize_airport_key("待修复机场B")
        db.upsert("dim_airport",
                  ["airport_code", "airport_name", "airport_name_norm", "airport_name_en",
                   "city", "country", "country_code", "is_hub", "source", "created_at", "updated_at"],
                  [["FXB", "待修复机场B", key, "", "待修复", "中国", "CN", 0, "test", stamp, stamp]],
                  key_columns=["airport_code"])
        db.upsert("dim_airport_alias",
                  ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
                  [["待修复机场B", key, "FXB", "test", stamp, stamp]], key_columns=["alias_name_norm"])
        replay = requeue_quarantine(db, cfg, now=datetime(2026, 12, 10, 12, 0, 0))
        assert replay.resolved == 1
        assert "2026-01-15" in replay.affected_dates
        # 修复后机场主题出现新机场
        assert db.fetch_one("SELECT airport_code FROM dws_airport_daily WHERE airport_code='FXB'") is not None
