"""第一轮工程化修复的回归测试。

覆盖本轮修改的核心行为：

* 增量回溯窗口、空批次 / 全隔离批次的水位语义
* DWD 的 INSERT / UPDATE / UNCHANGED 三态与"不写无意义 UPDATE"
* 逐层故障注入下的事务原子性
* 事务提交后日志写入失败不反向修改已提交批次
* 采集（fetch）与数据库写事务解耦
* 批次号唯一性、total_rows 累计语义、Schema 兼容迁移
"""

from __future__ import annotations

from dataclasses import replace
from datetime import date, datetime

import pytest

from aerodata.config import DbConfig
from aerodata.db.engine import Database
from aerodata.db.schema import create_all, existing_columns
from aerodata.etl.pipeline import EtlPipeline
from aerodata.etl.standards import build_batch_id
from aerodata.ingestion.runner import resolve_since
from aerodata.sources.base import SourceBatch

from .conftest import StubSource, make_record
from .test_pipeline import run

#: 事务失败后必须全部归零的数据表（含水位）
_ROLLBACK_TABLES = (
    "ods_flight",
    "dwd_flight",
    "dq_flight_anomaly",
    "dq_quarantine",
    "dq_rule_result",
    "dws_flight_daily",
    "dws_route_daily",
    "dws_airline_daily",
    "dws_airport_daily",
    "dws_region_daily",
    "ads_network_daily",
    "ads_airline_daily",
    "ads_route_coverage_daily",
    "etl_watermark",
)


def _dirty_record(**overrides):
    """一条会进入隔离区的记录（出发机场维表里没有）。"""
    base = {"dep_airport": "某某国际机场"}
    base.update(overrides)
    return make_record(**base)


def _assert_rolled_back(db: Database) -> None:
    for table in _ROLLBACK_TABLES:
        assert db.count(table) == 0, f"{table} 应随事务回滚"


# ---------------------------------------------------------------------------
# 增量与回溯窗口
# ---------------------------------------------------------------------------
class Test增量回溯:
    def test_首次运行仍走全量(self, db, pipeline_config) -> None:
        records = [
            make_record(flight_no="SQ830", flight_date="2026-01-15"),
            make_record(flight_no="SQ831", flight_date="2026-01-16",
                        dep_plan="10:00", arr_plan="14:00"),
        ]
        result = run(db, pipeline_config, records, incremental=True)
        assert result.source_row_cnt == 2
        assert result.watermark_date == "2026-01-16"

    def test_回溯窗口重读最近三天(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])

        # 同一航班状态推进（UPDATE） + 一条更新日期的新航班（INSERT）
        late = make_record(flight_no="SQ830", flight_date="2026-01-15",
                           status="已起飞", arr_actual="--")
        newer = make_record(flight_no="SQ831", flight_date="2026-01-17",
                            dep_plan="10:00", arr_plan="14:00")
        result = run(db, pipeline_config, [late, newer], incremental=True)

        # 水位 01-15，默认回溯 3 天 -> since=01-12，两条都应被读到
        assert result.source_row_cnt == 2
        assert result.dwd_update_cnt == 1
        assert result.dwd_insert_cnt == 1
        assert result.watermark_date == "2026-01-17"
        assert result.watermark_advanced is True

    def test_回溯窗口可配置为零(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-16")])
        cfg0 = replace(pipeline_config, lookback_days=0)
        old = make_record(flight_no="SQ999", flight_date="2026-01-14",
                          dep_plan="11:00", arr_plan="15:00")
        result = run(db, cfg0, [old], incremental=True)
        # lookback=0 -> since=01-16，01-14 不在读取范围内
        assert result.source_row_cnt == 0

    def test_手动since优先于水位与回溯(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-16")])
        old = make_record(flight_no="SQ999", flight_date="2026-01-10",
                          dep_plan="11:00", arr_plan="15:00")
        result = run(
            db, pipeline_config, [old],
            incremental=True, since=date(2026, 1, 10),
        )
        assert result.source_row_cnt == 1
        # 旧日期不会让水位后退
        assert result.watermark_date == "2026-01-16"
        assert result.watermark_advanced is False

    def test_超大回溯窗口不会日期越界(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        cfg = replace(pipeline_config, lookback_days=10_000_000)
        pipeline = EtlPipeline(db, cfg, StubSource([]))
        assert pipeline._resolve_since(True, None) == date.min

    def test_非增量运行不受回溯窗口影响(self, db, pipeline_config) -> None:
        records = [make_record(flight_no="SQ830", flight_date="2026-01-15")]
        run(db, pipeline_config, records)
        result = run(db, pipeline_config, records, incremental=False)
        assert result.source_row_cnt == 1

    def test_迟到数据会触发DWS重算(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_no="SQ830", flight_date="2026-01-15")])
        before = db.fetch_one(
            "SELECT flight_cnt FROM dws_flight_daily "
            "WHERE stat_date = '2026-01-15' AND airline_id = 'SQ' AND dep_airport_code = 'SIN'"
        )
        late = make_record(flight_no="SQ831", flight_date="2026-01-15",
                           dep_plan="10:00", arr_plan="14:00")
        run(db, pipeline_config, [late], incremental=True)
        after = db.fetch_one(
            "SELECT flight_cnt FROM dws_flight_daily "
            "WHERE stat_date = '2026-01-15' AND airline_id = 'SQ' AND dep_airport_code = 'SIN'"
        )
        assert after["flight_cnt"] == before["flight_cnt"] + 1

    def test_水位不会因为旧数据而后退(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-16")])
        result = run(
            db, pipeline_config,
            [make_record(flight_no="SQ999", flight_date="2026-01-14",
                         dep_plan="11:00", arr_plan="15:00")],
        )
        assert result.watermark_date == "2026-01-16"
        assert result.watermark_advanced is False


# ---------------------------------------------------------------------------
# 空批次与隔离批次
# ---------------------------------------------------------------------------
class Test空批次与隔离:
    def test_空批次不推进水位(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        before = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")

        result = run(db, pipeline_config, [], incremental=True)
        assert result.status == "SUCCESS"
        assert result.source_row_cnt == 0
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False
        assert result.watermark_total_rows == before["total_rows"]

        layers = db.fetch_all(
            "SELECT layer_name, status FROM etl_job_log WHERE batch_id = ? ORDER BY job_log_id",
            (result.batch_id,),
        )
        assert [row["layer_name"] for row in layers] == ["ODS", "DWD", "DQ", "DWS", "ADS"]
        assert all(row["status"] == "SUCCESS" for row in layers)

    def test_空库首次空批次(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [])
        assert result.status == "SUCCESS"
        assert result.watermark_date is None
        assert result.watermark_advanced is False
        watermark = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")
        assert watermark is not None
        assert watermark["last_flight_date"] is None
        assert watermark["total_rows"] == 0
        assert watermark["last_batch_rows"] == 0

    def test_空批次规则记为跳过(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [])
        assert result.rule_pass_cnt == 0
        assert result.rule_skip_cnt > 0
        assert (
            result.rule_pass_cnt
            + result.rule_warn_cnt
            + result.rule_fail_cnt
            + result.rule_skip_cnt
        ) > 0
        statuses = {
            row["status"] for row in db.fetch_all("SELECT status FROM dq_rule_result")
        }
        assert statuses == {"SKIPPED"}
        # 规则结果的 check_id 必须与批次号一致，才能从批次追溯到规则结论
        check_ids = {
            row["check_id"] for row in db.fetch_all("SELECT check_id FROM dq_rule_result")
        }
        assert check_ids == {result.batch_id}
        # 空批次的可评估规则：被检查行数为 0，而不是被凑成 1
        checked = db.fetch_all(
            "SELECT checked_count FROM dq_rule_result WHERE rule_id NOT LIKE 'DQ-T-%'"
        )
        assert checked and all(int(row["checked_count"]) == 0 for row in checked)

    def test_全部隔离不推进水位(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        result = run(
            db, pipeline_config,
            [_dirty_record(flight_no="SQ900", flight_date="2026-01-16",
                           dep_plan="10:00", arr_plan="14:00")],
        )
        assert result.quarantine_cnt >= 1
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False
        # 隔离不等于丢弃：记录仍按审计线索进入 DWD
        assert db.count("dwd_flight") == 2

    def test_日期缺失不能用回退日期推进水位(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        # flight_date 缺失时清洗层会回退到运行当天；水位不能跟着跳
        result = run(
            db, pipeline_config,
            [make_record(flight_no="SQ900", flight_date="",
                         dep_plan="11:00", arr_plan="15:00")],
        )
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False

    def test_关键业务字段缺失不推进水位(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        # 航班号为空：记录仍会入 DWD 并记异常，但业务主键不可靠，
        # 不能拿它证明 2026-01-16 已经有效处理。
        result = run(
            db, pipeline_config,
            [make_record(flight_no="", flight_date="2026-01-16")],
        )
        assert result.watermark_date == "2026-01-15"
        assert result.watermark_advanced is False


# ---------------------------------------------------------------------------
# DWD 三态
# ---------------------------------------------------------------------------
class TestDWD三态:
    def _records(self):
        return [
            make_record(flight_no="SQ830", flight_date="2026-01-15"),
            make_record(flight_no="SQ831", flight_date="2026-01-15",
                        dep_plan="10:00", arr_plan="14:00"),
            make_record(flight_no="CA1501", flight_date="2026-01-16",
                        airline="中国国际航空", dep_airport="北京首都",
                        dep_city="北京", dep_country="中国",
                        arr_airport="广州白云", arr_city="广州", arr_country="中国",
                        dep_plan="07:00", arr_plan="10:00",
                        dep_actual="07:20", arr_actual="10:30"),
        ]

    def test_首次全部新增(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, self._records())
        assert result.dwd_insert_cnt == 3
        assert result.dwd_update_cnt == 0
        assert result.dwd_unchanged_cnt == 0

    def test_相同数据全部未变化且不重写(self, db, pipeline_config) -> None:
        records = self._records()
        run(db, pipeline_config, records)
        before = db.fetch_all(
            "SELECT flight_id, created_at, updated_at, batch_id FROM dwd_flight "
            "ORDER BY flight_id"
        )
        result = run(db, pipeline_config, records)
        after = db.fetch_all(
            "SELECT flight_id, created_at, updated_at, batch_id FROM dwd_flight "
            "ORDER BY flight_id"
        )

        assert result.dwd_insert_cnt == 0
        assert result.dwd_update_cnt == 0
        assert result.dwd_unchanged_cnt == len(records)
        # 未变化时完全不执行写操作：时间戳和写入批次都保持原值
        assert before == after

    def test_业务字段变化才更新(self, db, pipeline_config) -> None:
        records = self._records()
        run(db, pipeline_config, records)
        old = db.fetch_one(
            "SELECT * FROM dwd_flight WHERE flight_no = 'SQ830'"
        )

        changed = dict(records[0], status="已起飞", arr_actual="--")
        result = run(db, pipeline_config, [changed, records[1], records[2]])

        assert result.dwd_insert_cnt == 0
        assert result.dwd_update_cnt == 1
        assert result.dwd_unchanged_cnt == len(records) - 1

        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ830'")
        assert row["flight_status"] == "DEPARTED"
        assert row["created_at"] == old["created_at"]  # 保留首次入库时间
        assert row["batch_id"] == result.batch_id       # 真实更新刷新写入批次

    def test_源端完全重复与同主键观测分开统计(self, db, pipeline_config) -> None:
        record = make_record(flight_no="SQ830", flight_date="2026-01-15")
        re_observation = dict(record, status="已起飞", arr_actual="--")
        result = run(db, pipeline_config, [record, dict(record), re_observation])

        assert result.source_row_cnt == 3
        assert result.source_duplicate_cnt == 1   # 一字不差的重复
        assert result.dwd_skip_cnt == 2           # 同 flight_id 的两次多余观测
        assert result.dwd_insert_cnt == 1
        assert result.dwd_unchanged_cnt == 0
        # 去重保留最后一次观测
        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ830'")
        assert row["flight_status"] == "DEPARTED"

    def test_计划时间变化生成新的业务主键(self, db, pipeline_config) -> None:
        """flight_id 含计划起飞时间：计划变更按新业务键插入，而不是覆盖旧行。

        这是现有主键算法的既定语义，本轮不修改算法，只把行为固定下来。
        """
        record = make_record(flight_no="SQ830", flight_date="2026-01-15",
                             dep_plan="08:35")
        run(db, pipeline_config, [record])
        rescheduled = dict(record, dep_plan="09:00")
        result = run(db, pipeline_config, [rescheduled])
        assert result.dwd_insert_cnt == 1
        assert result.dwd_update_cnt == 0
        assert db.count("dwd_flight") == 2


# ---------------------------------------------------------------------------
# 批次号与元数据
# ---------------------------------------------------------------------------
class Test批次与元数据:
    def test_批次号同一秒不冲突(self) -> None:
        moment = datetime(2026, 1, 15, 8, 30, 0)
        ids = {build_batch_id("simulator", moment) for _ in range(500)}
        assert len(ids) == 500
        assert all(len(batch_id) <= 32 for batch_id in ids)
        assert all(batch_id.startswith("simulato_20260115083000_") for batch_id in ids)

    def test_total_rows是累计ODS行数(self, db, pipeline_config) -> None:
        first = [
            make_record(flight_no="SQ830", flight_date="2026-01-15"),
            make_record(flight_no="SQ831", flight_date="2026-01-15",
                        dep_plan="10:00", arr_plan="14:00"),
            make_record(flight_no="CA1501", flight_date="2026-01-16",
                        airline="中国国际航空", dep_airport="北京首都",
                        dep_city="北京", dep_country="中国",
                        arr_airport="广州白云", arr_city="广州", arr_country="中国",
                        dep_plan="07:00", arr_plan="10:00",
                        dep_actual="07:20", arr_actual="10:30"),
        ]
        run(db, pipeline_config, first)
        watermark = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")
        assert watermark["total_rows"] == 3
        assert watermark["last_batch_rows"] == 3

        # 重复运行不重复累计
        run(db, pipeline_config, first)
        watermark = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")
        assert watermark["total_rows"] == 3
        assert watermark["last_batch_rows"] == 3

        # 新批次只新增 1 行：累计 +1，本批行数为 1
        run(db, pipeline_config, [make_record(flight_no="SQ999",
                                              flight_date="2026-01-17",
                                              dep_plan="11:00", arr_plan="15:00")])
        watermark = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")
        assert watermark["total_rows"] == 4
        assert watermark["last_batch_rows"] == 1

    def test_批次日志统计与结果一致(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [make_record()])
        row = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        for field in (
            "source_row_cnt",
            "source_duplicate_cnt",
            "source_fingerprint",
            "ods_new_cnt",
            "ods_skip_cnt",
            "dwd_insert_cnt",
            "dwd_update_cnt",
            "dwd_unchanged_cnt",
            "dwd_skip_cnt",
            "anomaly_cnt",
        ):
            assert row[field] == getattr(result, field), field

        # 批次报告必须能按 batch_id 找到本批次的规则结论
        from aerodata.quality.report import build_report

        report = build_report(db, batch_id=result.batch_id)
        assert report.rule_results
        assert db.count(
            "dq_rule_result", "check_id = ?", (result.batch_id,)
        ) > 0

    def test_采集发生在事务之外(self, db, pipeline_config) -> None:
        depths: list[int] = []

        class DepthSource(StubSource):
            def fetch(self, since: date | None = None) -> SourceBatch:
                depths.append(db._tx_depth)
                return super().fetch(since)

        pipeline = EtlPipeline(db, pipeline_config, DepthSource([make_record()]))
        pipeline.run()
        assert depths == [0], "source.fetch 不应在数据库写事务内执行"

    def test_采集失败不产生半成品(self, db, pipeline_config) -> None:
        class BrokenSource(StubSource):
            def fetch(self, since: date | None = None) -> SourceBatch:
                raise RuntimeError("采集端炸了")

        pipeline = EtlPipeline(db, pipeline_config, BrokenSource([]))
        with pytest.raises(RuntimeError, match="采集端炸了"):
            pipeline.run()
        _assert_rolled_back(db)
        batch = db.fetch_one("SELECT * FROM etl_batch_log ORDER BY started_at DESC LIMIT 1")
        assert batch["status"] == "FAILED"
        assert db.count("etl_job_log") == 0


# ---------------------------------------------------------------------------
# 事务原子性（逐层故障注入）
# ---------------------------------------------------------------------------
class Test事务原子性:
    def test_ODS写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        original = pipeline_module.load_ods

        def _boom(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError("ODS 之后失败")

        monkeypatch.setattr(pipeline_module, "load_ods", _boom)
        with pytest.raises(RuntimeError, match="ODS 之后失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        assert db.fetch_one("SELECT status FROM etl_batch_log")["status"] == "FAILED"
        failed = db.fetch_one("SELECT * FROM etl_job_log WHERE status = 'FAILED'")
        assert failed["layer_name"] == "ODS"

    def test_DWD写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _boom(*args, **kwargs):
            raise RuntimeError("DWD 之后失败")

        # persist_quarantine 在 DWD 落库之后执行；它失败即可验证 DWD 回滚
        monkeypatch.setattr(pipeline_module, "persist_quarantine", _boom)
        with pytest.raises(RuntimeError, match="DWD 之后失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        layers = {
            row["layer_name"]: row["status"]
            for row in db.fetch_all("SELECT * FROM etl_job_log")
        }
        assert layers["DWD"] == "SUCCESS"
        assert layers["DQ"] == "FAILED"

    def test_DQ写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _boom(*args, **kwargs):
            raise RuntimeError("DWS 之后失败")

        monkeypatch.setattr(pipeline_module, "rebuild_daily", _boom)
        with pytest.raises(RuntimeError, match="DWS 之后失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        layers = {
            row["layer_name"]: row["status"]
            for row in db.fetch_all("SELECT * FROM etl_job_log")
        }
        assert layers["DQ"] == "SUCCESS"
        assert layers["DWS"] == "FAILED"

    def test_DWS写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _boom(*args, **kwargs):
            raise RuntimeError("ADS 之后失败")

        monkeypatch.setattr(pipeline_module, "rebuild_ads", _boom)
        with pytest.raises(RuntimeError, match="ADS 之后失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        layers = {
            row["layer_name"]: row["status"]
            for row in db.fetch_all("SELECT * FROM etl_job_log")
        }
        assert layers["DWS"] == "SUCCESS"
        assert layers["ADS"] == "FAILED"

    def test_ADS写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        def _boom(self, *args, **kwargs):
            raise RuntimeError("水位写入失败")

        monkeypatch.setattr(EtlPipeline, "write_watermark", _boom)
        with pytest.raises(RuntimeError, match="水位写入失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        layers = {
            row["layer_name"]: row["status"]
            for row in db.fetch_all("SELECT * FROM etl_job_log")
        }
        assert layers["ADS"] == "SUCCESS"

    def test_水位写入后失败则整批回滚(self, db, pipeline_config, monkeypatch) -> None:
        original = EtlPipeline.write_watermark

        def _boom(self, *args, **kwargs):
            original(self, *args, **kwargs)
            raise RuntimeError("水位写入后失败")

        monkeypatch.setattr(EtlPipeline, "write_watermark", _boom)
        with pytest.raises(RuntimeError, match="水位写入后失败"):
            run(db, pipeline_config, [_dirty_record()])

        _assert_rolled_back(db)
        assert db.count("etl_watermark") == 0

    def test_提交后分层日志失败不回改批次(
        self, db, pipeline_config, monkeypatch
    ) -> None:
        def _boom(self, *args, **kwargs):
            raise RuntimeError("分层日志写失败")

        monkeypatch.setattr(EtlPipeline, "_flush_jobs", _boom)
        result = run(db, pipeline_config, [make_record()])

        assert result.status == "SUCCESS"
        assert result.log_errors
        assert db.count("dwd_flight") == 1
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "SUCCESS"

    def test_提交后批次日志失败不回改批次(
        self, db, pipeline_config, monkeypatch
    ) -> None:
        original = EtlPipeline._log_batch

        def _boom(self, result, status):
            if status == "SUCCESS":
                raise RuntimeError("批次日志写失败")
            return original(self, result, status)

        monkeypatch.setattr(EtlPipeline, "_log_batch", _boom)
        result = run(db, pipeline_config, [make_record()])

        assert result.status == "SUCCESS"
        assert result.log_errors
        assert db.count("dwd_flight") == 1
        # 成功日志没写进去，批次停在 RUNNING，但绝不是 FAILED
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "RUNNING"

    def test_失败日志写不进去不掩盖原始异常(
        self, db, pipeline_config, monkeypatch
    ) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _ads_boom(*args, **kwargs):
            raise RuntimeError("ADS 写失败")

        original_log = EtlPipeline._log_batch

        def _log_boom(self, result, status):
            if status == "FAILED":
                raise RuntimeError("失败日志也写不进去")
            return original_log(self, result, status)

        monkeypatch.setattr(pipeline_module, "rebuild_ads", _ads_boom)
        monkeypatch.setattr(EtlPipeline, "_log_batch", _log_boom)
        with pytest.raises(RuntimeError, match="ADS 写失败"):
            run(db, pipeline_config, [make_record()])

        _assert_rolled_back(db)
        # 成功日志之外，失败日志也没写成，批次停在 RUNNING
        assert db.fetch_one("SELECT status FROM etl_batch_log")["status"] == "RUNNING"


# ---------------------------------------------------------------------------
# 采集层增量对齐
# ---------------------------------------------------------------------------
class Test采集增量:
    def test_resolve_since使用回溯窗口(self, db) -> None:
        db.execute(
            "INSERT INTO etl_watermark (source_name, last_flight_date, total_rows) "
            "VALUES ('sim', '2026-01-15', 0)"
        )
        assert resolve_since(db, "sim", True, None, lookback_days=3) == date(2026, 1, 12)
        assert resolve_since(db, "sim", True, None, lookback_days=0) == date(2026, 1, 15)
        assert resolve_since(db, "sim", True, date(2026, 1, 1), lookback_days=3) == date(2026, 1, 1)
        assert resolve_since(db, "sim", False, None, lookback_days=3) is None


# ---------------------------------------------------------------------------
# Schema 兼容迁移
# ---------------------------------------------------------------------------
class TestSchema兼容迁移:
    def test_旧库自动补齐新增列(self, tmp_path) -> None:
        database = Database(
            DbConfig(dialect="sqlite", path=str(tmp_path / "legacy.db"))
        ).connect()
        database.execute(
            "CREATE TABLE etl_watermark ("
            "source_name VARCHAR(64) NOT NULL PRIMARY KEY, "
            "last_batch_id VARCHAR(32), last_flight_date DATE, "
            "last_run_at DATETIME, total_rows INT DEFAULT 0)"
        )
        database.execute(
            "CREATE TABLE etl_batch_log ("
            "batch_id VARCHAR(32) NOT NULL PRIMARY KEY, "
            "source_name VARCHAR(32) NOT NULL, status VARCHAR(16) NOT NULL, "
            "started_at DATETIME NOT NULL, finished_at DATETIME, duration_sec INT, "
            "source_row_cnt INT DEFAULT 0, ods_new_cnt INT DEFAULT 0, "
            "ods_skip_cnt INT DEFAULT 0, dwd_insert_cnt INT DEFAULT 0, "
            "dwd_update_cnt INT DEFAULT 0, dwd_skip_cnt INT DEFAULT 0, "
            "anomaly_cnt INT DEFAULT 0, error_msg VARCHAR(1024), "
            "source_fingerprint VARCHAR(64))"
        )
        try:
            create_all(database)
            assert "last_batch_rows" in existing_columns(database, "etl_watermark")
            assert "dwd_unchanged_cnt" in existing_columns(database, "etl_batch_log")
            assert "source_duplicate_cnt" in existing_columns(database, "etl_batch_log")
            # 只加列，不破坏旧数据
            assert "total_rows" in existing_columns(database, "etl_watermark")
        finally:
            database.close()
