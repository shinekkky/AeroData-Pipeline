"""第二轮专项审计测试。

只覆盖四项审计目标，不重复第一轮已有的回归测试：

* DQ 规则结果的主键与批次关联
* 全部隔离数据的水位 / 重复读取 / 重放行为
* 事务提交后日志失败的状态一致性与可恢复性
* batch_id 的唯一性、多进程并发与唯一约束冲突处理
"""

from __future__ import annotations

import logging
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

from aerodata.etl.pipeline import EtlPipeline
from aerodata.etl.standards import build_batch_id, normalize_airline_key
from aerodata.quality.evaluator import evaluate_rules, persist_results
from aerodata.quality.quarantine import (
    STATUS_OPEN,
    STATUS_RESOLVED,
    requeue_quarantine,
)
from aerodata.quality.report import build_report

from .conftest import StubSource, make_record
from .test_pipeline import run

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _quarantine_record(**overrides):
    """一条源端有值、但维表映射不上的记录。"""
    base = {
        "dep_airport": "某某国际机场",
        "flight_date": "2026-01-16",
        "dep_plan": "09:00",
        "arr_plan": "13:00",
    }
    base.update(overrides)
    return make_record(**base)


# ---------------------------------------------------------------------------
# 一、DQ 规则结果主键与批次关联
# ---------------------------------------------------------------------------
class TestDQRuleResult:
    def test_同一批次完整持久化至少10条规则结果(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [_quarantine_record(flight_no="SQ900")])

        rows = db.fetch_all(
            "SELECT * FROM dq_rule_result WHERE check_id = ?", (result.batch_id,)
        )
        assert len(rows) >= 10, "一个批次应能保存全部规则的检查结果"
        assert len({row["rule_id"] for row in rows}) == len(rows)
        assert all(row["check_id"] == result.batch_id for row in rows)

    def test_主键是result_id而不是check_id(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record()])

        columns = db.fetch_all("PRAGMA table_info(dq_rule_result)")
        pk_columns = [row["name"] for row in columns if row["pk"]]
        assert pk_columns == ["result_id"]

        unique_indexes = [
            row["name"]
            for row in db.fetch_all("PRAGMA index_list(dq_rule_result)")
            if row["unique"]
        ]
        matched = False
        for index_name in unique_indexes:
            index_columns = [
                row["name"] for row in db.fetch_all(f"PRAGMA index_info({index_name})")
            ]
            if index_columns == ["check_id", "rule_id"]:
                matched = True
        assert matched, "必须存在 (check_id, rule_id) 唯一索引"

    def test_重复持久化不新增(self, db) -> None:
        summary = evaluate_rules([], checked_rows=100, check_id="audit-check")
        persist_results(db, summary)
        first = db.count("dq_rule_result", "check_id = ?", ("audit-check",))
        assert first >= 10
        persist_results(db, summary)
        second = db.count("dq_rule_result", "check_id = ?", ("audit-check",))
        assert second == first

    def test_报告按批次返回全部规则结果(self, db, pipeline_config) -> None:
        result = run(db, pipeline_config, [_quarantine_record(flight_no="SQ901")])
        expected = db.count(
            "dq_rule_result", "check_id = ?", (result.batch_id,)
        )
        report = build_report(db, batch_id=result.batch_id)
        assert expected >= 10
        assert len(report.rule_results) == expected
        assert report.scope["batch_id"] == result.batch_id


# ---------------------------------------------------------------------------
# 二、全部隔离数据与水位
# ---------------------------------------------------------------------------
class TestQuarantineAndWatermark:
    def _seed_watermark(self, db, pipeline_config) -> None:
        run(db, pipeline_config, [make_record(flight_date="2026-01-15")])
        watermark = db.fetch_one("SELECT * FROM etl_watermark WHERE source_name = 'stub'")
        assert str(watermark["last_flight_date"])[:10] == "2026-01-15"

    def test_全部隔离重复读取不重复登记(self, db, pipeline_config) -> None:
        self._seed_watermark(db, pipeline_config)
        records = [
            _quarantine_record(flight_no="SQ901"),
            _quarantine_record(flight_no="SQ902", dep_plan="10:00"),
        ]

        first = run(db, pipeline_config, records, incremental=True)
        assert first.source_row_cnt == 2
        assert first.ods_new_cnt == 2
        assert first.dwd_insert_cnt == 2
        assert first.quarantine_cnt == 2
        assert first.quarantine_persisted_cnt == 2
        assert first.watermark_date == "2026-01-15"
        assert first.watermark_advanced is False
        quarantine_count = db.count("dq_quarantine")
        assert quarantine_count == 2
        assert db.count("dq_quarantine", "status = ?", (STATUS_OPEN,)) == 2

        # 水位没推进，下一次增量会再次读到同一批数据
        second = run(db, pipeline_config, records, incremental=True)
        assert second.source_row_cnt == 2
        assert second.ods_new_cnt == 0
        assert second.ods_skip_cnt == 2
        assert second.dwd_insert_cnt == 0
        assert second.dwd_unchanged_cnt == 2
        # 关键：已知 OPEN 的同一问题不再重复登记
        assert second.quarantine_cnt == 0
        assert second.quarantine_persisted_cnt == 0
        assert db.count("dq_quarantine") == quarantine_count
        assert second.watermark_date == "2026-01-15"
        assert second.watermark_advanced is False

    def test_修复后重放保留created_at(self, db, pipeline_config) -> None:
        record = make_record(
            flight_no="SQ950",
            flight_date="2026-01-16",
            airline="无名航空",
            dep_plan="09:00",
            arr_plan="13:00",
        )
        result = run(db, pipeline_config, [record])
        assert result.quarantine_cnt == 1

        db.execute(
            "UPDATE dwd_flight SET created_at = '2020-01-01 00:00:00' "
            "WHERE flight_no = 'SQ950'"
        )
        old = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ950'")
        assert old["airline_id"] == ""
        quarantine = db.fetch_one("SELECT * FROM dq_quarantine WHERE status = ?", (STATUS_OPEN,))
        assert quarantine["error_type"] == "UNMAPPED_AIRLINE"

        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.upsert(
            "dim_airline",
            [
                "airline_code",
                "airline_name",
                "airline_name_norm",
                "airline_name_en",
                "country",
                "country_code",
                "created_at",
                "updated_at",
            ],
            [[
                "WX",
                "无名航空",
                normalize_airline_key("无名航空"),
                "",
                "",
                "",
                stamp,
                stamp,
            ]],
            key_columns=["airline_code"],
        )

        replay = requeue_quarantine(db, pipeline_config)
        assert replay.checked == 1
        assert replay.resolved == 1
        assert replay.still_open == 0

        row = db.fetch_one("SELECT * FROM dwd_flight WHERE flight_no = 'SQ950'")
        assert row["airline_id"] == "WX"
        # 重放已有行时保留首次入库时间
        assert row["created_at"] == old["created_at"]

        resolved = db.fetch_one(
            "SELECT * FROM dq_quarantine WHERE quarantine_id = ?",
            (quarantine["quarantine_id"],),
        )
        assert resolved["status"] == STATUS_RESOLVED

    def test_已解决隔离再次出现可重新登记(self, db, pipeline_config) -> None:
        record = make_record(
            flight_no="SQ951",
            flight_date="2026-01-16",
            airline="无名航空",
            dep_plan="09:00",
            arr_plan="13:00",
        )
        run(db, pipeline_config, [record])
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        db.upsert(
            "dim_airline",
            [
                "airline_code",
                "airline_name",
                "airline_name_norm",
                "airline_name_en",
                "country",
                "country_code",
                "created_at",
                "updated_at",
            ],
            [[
                "WX",
                "无名航空",
                normalize_airline_key("无名航空"),
                "",
                "",
                "",
                stamp,
                stamp,
            ]],
            key_columns=["airline_code"],
        )
        assert requeue_quarantine(db, pipeline_config).resolved == 1

        # 模拟维表回退：同名航司再次无法映射
        db.execute("DELETE FROM dim_airline WHERE airline_code = 'WX'")
        again = run(db, pipeline_config, [record])

        assert again.quarantine_persisted_cnt == 1
        statuses = [
            row["status"]
            for row in db.fetch_all(
                "SELECT status FROM dq_quarantine ORDER BY quarantine_id"
            )
        ]
        assert STATUS_RESOLVED in statuses
        assert STATUS_OPEN in statuses


# ---------------------------------------------------------------------------
# 三、事务提交后的日志状态
# ---------------------------------------------------------------------------
class TestPostCommitLogging:
    def _pipeline(self, db, pipeline_config, records):
        return EtlPipeline(
            db, pipeline_config, StubSource(records)
        )

    def test_批次日志失败后数据已提交且可恢复(
        self, db, pipeline_config, monkeypatch, caplog
    ) -> None:
        original = EtlPipeline._log_batch

        def _boom(self, result, status):
            if status == "SUCCESS":
                raise RuntimeError("模拟批次日志失败")
            return original(self, result, status)

        monkeypatch.setattr(EtlPipeline, "_log_batch", _boom)
        caplog.set_level(logging.ERROR, logger="aerodata.etl.pipeline")

        pipeline = self._pipeline(db, pipeline_config, [make_record()])
        result = pipeline.run()

        assert result.status == "SUCCESS"
        assert db.count("dwd_flight") == 1
        assert result.log_errors
        assert any("批次成功日志写入失败" in message for message in result.log_errors)
        assert "批次成功日志写入失败" in caplog.text

        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "RUNNING"
        # 识别依据：水位/数据已经带上了这个 batch_id，说明数据事务已提交
        watermark = db.fetch_one(
            "SELECT * FROM etl_watermark WHERE source_name = 'stub'"
        )
        assert watermark["last_batch_id"] == result.batch_id
        assert db.count("ods_flight", "batch_id = ?", (result.batch_id,)) == 1

        # 恢复：补齐日志即可，不需要重跑数据
        monkeypatch.undo()
        pipeline._log_batch(result, "SUCCESS")
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "SUCCESS"

    def test_分层日志失败不回改批次且可恢复(
        self, db, pipeline_config, monkeypatch, caplog
    ) -> None:
        captured: dict[str, object] = {}

        def _boom(self, batch_id, jobs, finished_at=None):
            captured["args"] = (batch_id, list(jobs), finished_at)
            raise RuntimeError("模拟分层日志失败")

        monkeypatch.setattr(EtlPipeline, "_flush_jobs", _boom)
        caplog.set_level(logging.ERROR, logger="aerodata.etl.pipeline")

        pipeline = self._pipeline(db, pipeline_config, [make_record()])
        result = pipeline.run()

        assert result.status == "SUCCESS"
        assert db.count("dwd_flight") == 1
        assert any("分层成功日志写入失败" in message for message in result.log_errors)
        assert "分层成功日志写入失败" in caplog.text
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "SUCCESS"
        assert db.count("etl_job_log") == 0

        monkeypatch.undo()
        pipeline._flush_jobs(*captured["args"])
        assert db.count("etl_job_log") == 5

    def test_两种日志同时失败仍可恢复(
        self, db, pipeline_config, monkeypatch, caplog
    ) -> None:
        original = EtlPipeline._log_batch
        captured: dict[str, object] = {}

        def _log_boom(self, result, status):
            if status == "SUCCESS":
                raise RuntimeError("模拟批次日志失败")
            return original(self, result, status)

        def _job_boom(self, batch_id, jobs, finished_at=None):
            captured["args"] = (batch_id, list(jobs), finished_at)
            raise RuntimeError("模拟分层日志失败")

        monkeypatch.setattr(EtlPipeline, "_log_batch", _log_boom)
        monkeypatch.setattr(EtlPipeline, "_flush_jobs", _job_boom)
        caplog.set_level(logging.ERROR, logger="aerodata.etl.pipeline")

        pipeline = self._pipeline(db, pipeline_config, [make_record()])
        result = pipeline.run()

        assert result.status == "SUCCESS"
        assert db.count("dwd_flight") == 1
        assert len(result.log_errors) >= 2
        assert "批次成功日志写入失败" in caplog.text
        assert "分层成功日志写入失败" in caplog.text
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "RUNNING"
        assert db.count("etl_job_log") == 0

        monkeypatch.undo()
        pipeline._log_batch(result, "SUCCESS")
        pipeline._flush_jobs(*captured["args"])
        batch = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", (result.batch_id,)
        )
        assert batch["status"] == "SUCCESS"
        assert db.count("etl_job_log") == 5

    def test_数据事务失败时日志失败不掩盖原始异常(
        self, db, pipeline_config, monkeypatch, caplog
    ) -> None:
        import aerodata.etl.pipeline as pipeline_module

        def _ads_boom(*args, **kwargs):
            raise RuntimeError("ADS 写失败")

        original = EtlPipeline._log_batch

        def _log_boom(self, result, status):
            if status == "FAILED":
                raise RuntimeError("失败日志也写不进去")
            return original(self, result, status)

        monkeypatch.setattr(pipeline_module, "rebuild_ads", _ads_boom)
        monkeypatch.setattr(EtlPipeline, "_log_batch", _log_boom)
        caplog.set_level(logging.ERROR, logger="aerodata.etl.pipeline")

        with pytest.raises(RuntimeError, match="ADS 写失败"):
            self._pipeline(db, pipeline_config, [make_record()]).run()

        assert db.count("dwd_flight") == 0
        assert "批次失败日志写入失败" in caplog.text
        # 失败日志没写进去，批次停在 RUNNING，但原始异常没有被掩盖
        batch = db.fetch_one("SELECT * FROM etl_batch_log ORDER BY started_at DESC LIMIT 1")
        assert batch["status"] == "RUNNING"


# ---------------------------------------------------------------------------
# 四、batch_id 唯一性
# ---------------------------------------------------------------------------
class TestBatchIdUniqueness:
    def test_同一秒一万个id唯一且不超长(self) -> None:
        moment = datetime(2026, 1, 15, 8, 30, 0)
        ids = {build_batch_id("simulator", moment) for _ in range(10_000)}
        assert len(ids) == 10_000
        assert all(len(batch_id) <= 32 for batch_id in ids)

    def test_不同source截断后仍不冲突(self) -> None:
        moment = datetime(2026, 1, 15, 8, 30, 0)
        # 前 8 个字母数字相同，截断后会得到相同前缀；靠随机后缀区分
        sources = ["source_alpha_1", "source_alpha_2", "a" * 50, "b" * 50]
        ids = {
            build_batch_id(source, moment)
            for source in sources
            for _ in range(1_000)
        }
        assert len(ids) == len(sources) * 1_000

    def test_多进程并发生成唯一(self) -> None:
        code = (
            "from datetime import datetime\n"
            "from aerodata.etl.standards import build_batch_id\n"
            "moment = datetime(2026, 1, 15, 8, 30, 0)\n"
            "print('\\n'.join(build_batch_id('simulator', moment) for _ in range(2000)))\n"
        )
        env = dict(os.environ)
        env["PYTHONPATH"] = str(PROJECT_ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        processes = [
            subprocess.Popen(
                [sys.executable, "-c", code],
                cwd=str(PROJECT_ROOT),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for _ in range(4)
        ]
        outputs: list[str] = []
        for process in processes:
            stdout, stderr = process.communicate(timeout=120)
            assert process.returncode == 0, stderr
            outputs.extend(stdout.splitlines())

        assert len(outputs) == 8_000
        assert len(set(outputs)) == 8_000

    def test_唯一约束持续冲突最终报错(
        self, db, pipeline_config, monkeypatch
    ) -> None:
        import aerodata.etl.pipeline as pipeline_module

        monkeypatch.setattr(
            pipeline_module,
            "build_batch_id",
            lambda *args, **kwargs: "collision_id_constant",
        )
        db.execute(
            "INSERT INTO etl_batch_log (batch_id, source_name, status, started_at) "
            "VALUES (?, ?, ?, ?)",
            ["collision_id_constant", "preexisting", "SUCCESS", "2026-01-01 00:00:00"],
        )

        with pytest.raises(RuntimeError, match="无法生成唯一 batch_id"):
            run(db, pipeline_config, [make_record()])

        row = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?",
            ("collision_id_constant",),
        )
        assert row["source_name"] == "preexisting"
        assert row["status"] == "SUCCESS"

    def test_唯一约束冲突会重新生成batch_id(
        self, db, pipeline_config, monkeypatch
    ) -> None:
        import aerodata.etl.pipeline as pipeline_module

        sequence = iter(
            ["collision_id_0001", "collision_id_0001", "resolved_id_0002"]
        )
        monkeypatch.setattr(
            pipeline_module, "build_batch_id", lambda *args, **kwargs: next(sequence)
        )

        first = run(
            db, pipeline_config,
            [make_record(flight_no="SQ830", flight_date="2026-01-15")],
        )
        assert first.batch_id == "collision_id_0001"

        second = run(
            db, pipeline_config,
            [
                make_record(flight_no="SQ831", flight_date="2026-01-16",
                            dep_plan="10:00", arr_plan="14:00"),
                make_record(flight_no="SQ832", flight_date="2026-01-16",
                            dep_plan="11:00", arr_plan="15:00"),
            ],
        )
        assert second.batch_id == "resolved_id_0002"
        assert db.count("etl_batch_log") == 2

        first_row = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", ("collision_id_0001",)
        )
        second_row = db.fetch_one(
            "SELECT * FROM etl_batch_log WHERE batch_id = ?", ("resolved_id_0002",)
        )
        assert first_row["status"] == "SUCCESS"
        assert first_row["source_row_cnt"] == 1  # 没有被第二次运行覆盖
        assert second_row["status"] == "SUCCESS"
        assert second_row["source_row_cnt"] == 2
