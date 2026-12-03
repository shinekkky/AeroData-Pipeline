"""星型模型与治理闭环测试。

覆盖：

* ``dim_date`` / ``dim_region`` 的装载与补齐
* 航司 / 机场 / 区域三个 DWS 主题的粒度与指标
* ``etl_job_log`` 的分层任务记录
* 批次中途失败时的事务回滚与重跑
* ``dq_quarantine`` 的登记、修复映射后的重放
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from aerodata.dimensions import ensure_date_dimension
from aerodata.etl.standards import normalize_airport_key
from aerodata.layers.dws import (
    rebuild_airline_daily,
    rebuild_airport_daily,
    rebuild_region_daily,
)
from aerodata.quality.quarantine import requeue_quarantine

from .conftest import make_record
from .test_pipeline import run


# ---------------------------------------------------------------------------
# 维度
# ---------------------------------------------------------------------------
class Test日期维度:
    def test_初始化时种子当年日期(self, db) -> None:
        assert db.count("dim_date") >= 365
        row = db.fetch_one("SELECT * FROM dim_date WHERE full_date = '2026-02-01'")
        if row is None:  # 非 2026 年运行时用 get 兜底
            ensure_date_dimension(db, ["2026-02-01"])
            row = db.fetch_one("SELECT * FROM dim_date WHERE full_date = '2026-02-01'")
        assert row["year"] == 2026
        assert row["quarter"] == 1
        assert row["month"] == 2
        assert row["day_of_week"] == 7  # 2026-02-01 是周日
        assert row["is_weekend"] == 1

    def test_补齐区间且幂等(self, db) -> None:
        ensure_date_dimension(db, ["2030-05-01", "2030-05-03"])
        rows = db.fetch_all("SELECT * FROM dim_date WHERE year = 2030 ORDER BY full_date")
        assert [str(r["full_date"])[:10] for r in rows] == [
            "2030-05-01",
            "2030-05-02",
            "2030-05-03",
        ]
        before = db.count("dim_date")
        ensure_date_dimension(db, ["2030-05-01", "2030-05-03"])
        assert db.count("dim_date") == before


class Test区域维度:
    def test_国家映射到大区(self, db) -> None:
        assert db.count("dim_region") >= 20
        cn = db.fetch_one("SELECT * FROM dim_region WHERE country_code = 'CN'")
        sg = db.fetch_one("SELECT * FROM dim_region WHERE country_code = 'SG'")
        assert cn["region_code"] == "EAS"
        assert sg["region_code"] == "SEA"


# ---------------------------------------------------------------------------
# DWS 主题
# ---------------------------------------------------------------------------
@pytest.fixture()
def themed(db, pipeline_config):
    records = [
        make_record(flight_no="SQ830", flight_date="2026-01-15"),
        make_record(
            flight_no="CA1501",
            flight_date="2026-01-16",
            airline="中国国际航空",
            dep_airport="北京首都",
            dep_city="北京",
            dep_country="中国",
            arr_airport="广州白云",
            arr_city="广州",
            arr_country="中国",
            dep_plan="07:00",
            arr_plan="10:00",
            dep_actual="07:20",
            arr_actual="10:30",
        ),
    ]
    run(db, pipeline_config, records)
    return db


class Test航司主题:
    def test_粒度唯一(self, themed) -> None:
        total = themed.count("dws_airline_daily")
        distinct = themed.scalar(
            "SELECT COUNT(*) FROM (SELECT stat_date, airline_id FROM dws_airline_daily "
            "GROUP BY stat_date, airline_id) t"
        )
        assert total == distinct

    def test_航班量与覆盖数(self, themed) -> None:
        row = themed.fetch_one(
            "SELECT * FROM dws_airline_daily "
            "WHERE stat_date = '2026-01-15' AND airline_id = 'SQ'"
        )
        assert row["flight_cnt"] == 1
        assert row["route_cnt"] == 1
        assert row["dep_airport_cnt"] == 1
        assert row["arr_airport_cnt"] == 1


class Test机场主题:
    def test_进出港分别计数(self, themed) -> None:
        sin = themed.fetch_one(
            "SELECT * FROM dws_airport_daily "
            "WHERE stat_date = '2026-01-15' AND airport_code = 'SIN'"
        )
        pvg = themed.fetch_one(
            "SELECT * FROM dws_airport_daily "
            "WHERE stat_date = '2026-01-15' AND airport_code = 'PVG'"
        )
        assert sin["dep_flight_cnt"] == 1
        assert sin["arr_flight_cnt"] == 0
        assert pvg["dep_flight_cnt"] == 0
        assert pvg["arr_flight_cnt"] == 1

    def test_区域归属正确(self, themed) -> None:
        sin = themed.fetch_one(
            "SELECT * FROM dws_airport_daily "
            "WHERE stat_date = '2026-01-15' AND airport_code = 'SIN'"
        )
        assert sin["region_code"] == "SEA"
        assert sin["region_name"] == "东南亚"


class Test区域主题:
    def test_按大区聚合(self, themed) -> None:
        sea = themed.fetch_one(
            "SELECT * FROM dws_region_daily "
            "WHERE stat_date = '2026-01-15' AND region_code = 'SEA'"
        )
        eas = themed.fetch_one(
            "SELECT * FROM dws_region_daily "
            "WHERE stat_date = '2026-01-15' AND region_code = 'EAS'"
        )
        assert sea["dep_flight_cnt"] == 1
        assert sea["arr_flight_cnt"] == 0
        assert eas["dep_flight_cnt"] == 0
        assert eas["arr_flight_cnt"] == 1

    def test_重算幂等(self, themed) -> None:
        before = themed.fetch_all(
            "SELECT * FROM dws_region_daily ORDER BY stat_date, region_code"
        )
        rebuild_airline_daily(themed, [date(2026, 1, 15)])
        rebuild_airport_daily(themed, [date(2026, 1, 15)])
        rebuild_region_daily(themed, [date(2026, 1, 15)])
        after = themed.fetch_all(
            "SELECT * FROM dws_region_daily ORDER BY stat_date, region_code"
        )
        assert len(before) == len(after)
        assert [r["dep_flight_cnt"] for r in before] == [r["dep_flight_cnt"] for r in after]


# ---------------------------------------------------------------------------
# 分层任务日志与事务
# ---------------------------------------------------------------------------
class Test任务日志:
    def test_每层一条记录(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [make_record()])
        rows = db.fetch_all(
            "SELECT * FROM etl_job_log WHERE batch_id = ? ORDER BY job_log_id",
            (result.batch_id,),
        )
        layers = [row["layer_name"] for row in rows]
        assert layers == ["ODS", "DWD", "DQ", "DWS", "ADS"]
        assert all(row["status"] == "SUCCESS" for row in rows)
        assert all(row["duration_ms"] >= 0 for row in rows)


class Test事务回滚:
    def test_中途失败整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _boom(*args, **kwargs):
            raise RuntimeError("ADS 写失败")

        monkeypatch.setattr(pipeline_module, "rebuild_ads", _boom)
        with pytest.raises(RuntimeError, match="ADS 写失败"):
            run(db, pipeline_config, [make_record()])

        # 数据与水位全部回滚
        assert db.count("ods_flight") == 0
        assert db.count("dwd_flight") == 0
        assert db.count("dws_flight_daily") == 0
        assert db.count("ads_network_daily") == 0
        assert db.count("etl_watermark") == 0

        batch = db.fetch_one("SELECT * FROM etl_batch_log ORDER BY started_at DESC LIMIT 1")
        assert batch["status"] == "FAILED"
        failed = db.fetch_one(
            "SELECT * FROM etl_job_log WHERE status = 'FAILED' ORDER BY job_log_id DESC LIMIT 1"
        )
        assert failed is not None
        assert failed["layer_name"] == "ADS"

    def test_失败后重跑结果完整(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _boom(*args, **kwargs):
            raise RuntimeError("ADS 写失败")

        monkeypatch.setattr(pipeline_module, "rebuild_ads", _boom)
        with pytest.raises(RuntimeError):
            run(db, pipeline_config, [make_record()])

        monkeypatch.undo()
        result = run(db, pipeline_config, [make_record()])
        assert result.status == "SUCCESS"
        assert db.count("ods_flight") == 1
        assert db.count("dwd_flight") == 1
        assert db.count("dws_airline_daily") >= 1
        assert db.count("ads_network_daily") == 1


# ---------------------------------------------------------------------------
# 隔离区闭环
# ---------------------------------------------------------------------------
class Test异常隔离:
    def test_维表映射不上进入隔离区(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [make_record(dep_airport="某某国际机场")])
        rows = db.fetch_all(
            "SELECT * FROM dq_quarantine WHERE batch_id = ? AND status = 'OPEN'",
            (result.batch_id,),
        )
        assert rows
        assert rows[0]["error_type"] == "UNMAPPED_AIRPORT"
        assert "某某国际机场" in rows[0]["raw_data"]

    def test_修好映射后重放并重算(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(dep_airport="某某国际机场")])
        old = db.fetch_one("SELECT * FROM dwd_flight")
        assert old["dep_airport_code"] == ""

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        key = normalize_airport_key("某某国际机场")
        db.upsert(
            "dim_airport",
            [
                "airport_code",
                "airport_name",
                "airport_name_norm",
                "airport_name_en",
                "city",
                "country",
                "country_code",
                "is_hub",
                "source",
                "created_at",
                "updated_at",
            ],
            [["XYZ", "某某国际机场", key, "", "某某", "中国", "CN", 0, "test", stamp, stamp]],
            key_columns=["airport_code"],
        )
        db.upsert(
            "dim_airport_alias",
            ["alias_name", "alias_name_norm", "airport_code", "source", "created_at", "updated_at"],
            [["某某国际机场", key, "XYZ", "test", stamp, stamp]],
            key_columns=["alias_name_norm"],
        )

        result = requeue_quarantine(db, pipeline_config)
        assert result.checked == 1
        assert result.resolved == 1
        assert result.still_open == 0
        assert result.affected_dates == ["2026-01-15"]

        row = db.fetch_one("SELECT * FROM dwd_flight")
        assert row["dep_airport_code"] == "XYZ"
        assert db.count("dwd_flight") == 1  # 旧 flight_id 行已被替换
        assert db.scalar("SELECT COUNT(*) FROM dq_quarantine WHERE status = 'RESOLVED'") == 1
        assert db.count("dws_airport_daily") >= 1
        assert db.count("ads_network_daily") == 1

        # 已解决的记录不会重复重放
        again = requeue_quarantine(db, pipeline_config)
        assert again.checked == 0
