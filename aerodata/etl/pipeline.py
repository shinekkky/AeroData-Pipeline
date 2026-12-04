"""ETL 流水线编排。

一次运行的完整链路::

    采集源 -> ODS(落地+幂等去重) -> DWD(清洗+维表关联+延误计算)
                               -> DQ(异常明细 + 规则结论 + 隔离区)
                               -> DWS(5 个主题按日期重算) -> ADS(看板宽表)
                               -> 水位
                               -> etl_job_log(分层任务记录)

四条硬性要求贯穿全流程：

1. **幂等** —— 同一批数据跑两遍，ODS / DWD / DWS / ADS 的行数与指标完全一致
2. **增量** —— 记录已处理到的日期，下次只取更新的数据
3. **可追溯** —— 每条异常、每个批次、每一层都有记录，指标能回溯到明细
4. **原子性** —— 整批写入一个事务，任一层失败全部回滚，不会留下半批数据
"""

from __future__ import annotations

import logging
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Callable, Iterable, Iterator, Sequence

from ..config import PipelineConfig
from ..db.engine import Database
from ..db.schema import ETL_BATCH_LOG, ETL_WATERMARK, ensure_columns
from ..dimensions import ensure_date_dimension
from ..layers.ads import rebuild_ads
from ..layers.dws import (
    rebuild_airline_daily,
    rebuild_airport_daily,
    rebuild_daily,
    rebuild_region_daily,
    rebuild_route_daily,
)
from ..layers.ods import load_ods
from ..quality.evaluator import EvaluationSummary, evaluate_rules, persist_results
from ..quality.quarantine import detect_issues, persist_quarantine
from ..quality.rules import Anomaly, check_batch, check_row
from ..sources.base import FlightSource, SourceBatch
from .cleaning import (
    DWD_COLUMNS,
    DWD_COMPARE_COLUMNS,
    DWD_UPDATE_COLUMNS,
    DimensionIndex,
    FlightTransformer,
    dwd_values,
)
from .standards import build_batch_id, build_row_hash

LOGGER = logging.getLogger("aerodata.etl.pipeline")

#: 质量异常表写入列
ANOMALY_COLUMNS: tuple[str, ...] = (
    "batch_id",
    "rule_code",
    "rule_name",
    "severity",
    "stat_date",
    "flight_id",
    "flight_no",
    "field_name",
    "raw_value",
    "normalized_value",
    "message",
    "created_at",
)


@dataclass
class PipelineResult:
    """一次 ETL 运行的统计。"""

    batch_id: str
    source_name: str
    started_at: datetime
    finished_at: datetime | None = None
    source_row_cnt: int = 0
    source_duplicate_cnt: int = 0
    source_fingerprint: str = ""
    ods_new_cnt: int = 0
    ods_skip_cnt: int = 0
    dwd_insert_cnt: int = 0
    dwd_update_cnt: int = 0
    dwd_unchanged_cnt: int = 0
    dwd_skip_cnt: int = 0
    transform_anomaly_cnt: int = 0
    row_anomaly_cnt: int = 0
    batch_anomaly_cnt: int = 0
    anomaly_cnt: int = 0
    anomaly_persisted_cnt: int = 0
    dws_daily_cnt: int = 0
    dws_route_cnt: int = 0
    dws_airline_cnt: int = 0
    dws_airport_cnt: int = 0
    dws_region_cnt: int = 0
    ads_row_cnt: int = 0
    #: 本批次新增的唯一隔离问题数（同一 (row_hash, error_type) 已 OPEN 时不重复计入）
    quarantine_cnt: int = 0
    quarantine_persisted_cnt: int = 0
    rule_pass_cnt: int = 0
    rule_warn_cnt: int = 0
    rule_fail_cnt: int = 0
    rule_skip_cnt: int = 0
    stat_dates: list[str] = field(default_factory=list)
    watermark_date: str | None = None
    watermark_advanced: bool = False
    watermark_total_rows: int = 0
    status: str = "RUNNING"
    error: str | None = None
    #: 事务提交后写日志失败等"不影响数据状态"的异常，单独记录，不把批次改成 FAILED
    log_errors: list[str] = field(default_factory=list)

    @property
    def dwd_existing_cnt(self) -> int:
        """数据库里已存在、本批次命中的业务键数量（更新 + 未变化）。"""
        return self.dwd_update_cnt + self.dwd_unchanged_cnt

    @property
    def duration_sec(self) -> float:
        end = self.finished_at or datetime.now()
        return round((end - self.started_at).total_seconds(), 2)

    def as_dict(self) -> dict[str, Any]:
        return {
            "batch_id": self.batch_id,
            "source_name": self.source_name,
            "started_at": self.started_at.isoformat(timespec="seconds"),
            "finished_at": self.finished_at.isoformat(timespec="seconds") if self.finished_at else None,
            "duration_sec": self.duration_sec,
            "status": self.status,
            "source_row_cnt": self.source_row_cnt,
            "source_duplicate_cnt": self.source_duplicate_cnt,
            "source_fingerprint": self.source_fingerprint,
            "ods_new_cnt": self.ods_new_cnt,
            "ods_skip_cnt": self.ods_skip_cnt,
            "dwd_insert_cnt": self.dwd_insert_cnt,
            "dwd_update_cnt": self.dwd_update_cnt,
            "dwd_unchanged_cnt": self.dwd_unchanged_cnt,
            "dwd_existing_cnt": self.dwd_existing_cnt,
            "dwd_skip_cnt": self.dwd_skip_cnt,
            "transform_anomaly_cnt": self.transform_anomaly_cnt,
            "row_anomaly_cnt": self.row_anomaly_cnt,
            "batch_anomaly_cnt": self.batch_anomaly_cnt,
            "anomaly_cnt": self.anomaly_cnt,
            "anomaly_persisted_cnt": self.anomaly_persisted_cnt,
            "dws_daily_cnt": self.dws_daily_cnt,
            "dws_route_cnt": self.dws_route_cnt,
            "dws_airline_cnt": self.dws_airline_cnt,
            "dws_airport_cnt": self.dws_airport_cnt,
            "dws_region_cnt": self.dws_region_cnt,
            "ads_row_cnt": self.ads_row_cnt,
            "quarantine_cnt": self.quarantine_cnt,
            "quarantine_persisted_cnt": self.quarantine_persisted_cnt,
            "rule_pass_cnt": self.rule_pass_cnt,
            "rule_warn_cnt": self.rule_warn_cnt,
            "rule_fail_cnt": self.rule_fail_cnt,
            "rule_skip_cnt": self.rule_skip_cnt,
            "stat_dates": self.stat_dates,
            "watermark_date": self.watermark_date,
            "watermark_advanced": self.watermark_advanced,
            "watermark_total_rows": self.watermark_total_rows,
            "error": self.error,
            "log_errors": self.log_errors,
        }


@dataclass
class JobEntry:
    """一个分层任务的执行记录（写入 ``etl_job_log``）。"""

    layer: str
    started_at: datetime
    input_count: int = 0
    output_count: int = 0
    error_count: int = 0
    status: str = "SUCCESS"
    finished_at: datetime | None = None
    error_message: str = ""


def _chunks(items: Sequence[str], size: int = 500) -> Iterable[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


class EtlPipeline:
    """编排 ODS / DWD / 质量 / DWS 各层。"""

    #: batch_id 撞唯一约束时的最大重生成次数
    BATCH_ID_MAX_ATTEMPTS = 5

    def __init__(
        self,
        db: Database,
        config: PipelineConfig,
        source: FlightSource,
        transformer: FlightTransformer | None = None,
    ):
        self.db = db
        self.config = config
        self.source = source
        self._transformer = transformer

    # -- 水位 -------------------------------------------------------------
    def read_watermark(self, source_name: str) -> dict[str, Any]:
        row = self.db.fetch_one(
            "SELECT * FROM etl_watermark WHERE source_name = ?", (source_name,)
        )
        return row or {}

    @staticmethod
    def _watermark_date(watermark: dict[str, Any]) -> date | None:
        raw = watermark.get("last_flight_date") if watermark else None
        if not raw:
            return None
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            return None

    @staticmethod
    def _raw_flight_date(record: dict[str, Any]) -> date | None:
        raw = str(record.get("flight_date") or "")[:10]
        if not raw:
            return None
        try:
            return date.fromisoformat(raw)
        except ValueError:
            return None

    def _config_flight_date_min(self) -> date | None:
        """从配置解析业务日期下限，失败返回 None（由 standards 默认值兜底）。"""
        raw = getattr(self.config, "flight_date_min", "") or ""
        if not raw:
            return None
        try:
            return date.fromisoformat(str(raw)[:10])
        except ValueError:
            return None

    def _resolve_since(self, incremental: bool, since: date | None) -> date | None:
        """计算本次采集的起始日期。

        * 显式 ``since``：完全按调用方给的日期，不受回溯窗口影响；
        * 非增量：返回 ``None``（全量）；
        * 增量且已有水位：``水位 - lookback_days``，用于重读最近几天的
          数据，吸收晚到记录与状态更新。

        水位为空时仍走全量初始化；回溯不会越过 ``date.min``。
        注意：这是有限窗口的补读，不是 CDC，超出窗口的迟到数据仍可能遗漏。
        """
        if since is not None:
            return since
        if not incremental:
            return None
        last = self._watermark_date(self.read_watermark(self.source.name))
        if last is None:
            return None
        lookback = max(0, int(getattr(self.config, "lookback_days", 0) or 0))
        try:
            candidate = last - timedelta(days=lookback)
        except OverflowError:  # pragma: no cover - 只有极早日期才会触发
            return date.min
        return max(date.min, candidate)

    def _is_watermark_valid(
        self, record: dict[str, Any], cleaned_row: dict[str, Any]
    ) -> bool:
        """判断一条记录是否足以证明"这个业务日期已经被有效处理"。

        条件比"进没进 DWD"更严格：日期必须可解析、在业务范围内、不能进隔离区，
        且构成业务主键的关键字段（航班号、起降机场、航司）必须可用。
        这样一批全是脏数据的记录不会把水位错误地推到新日期，
        也不会被超范围日期（如 2099）推到未来。
        """
        if self._raw_flight_date(record) is None:
            return False
        if not int(cleaned_row.get("date_valid") or 0):
            return False
        if detect_issues(record, cleaned_row):
            return False
        for field in ("flight_no", "dep_airport_code", "arr_airport_code", "airline_id"):
            if not str(cleaned_row.get(field) or "").strip():
                return False
        return True

    def _watermark_candidate(
        self, records: Sequence[dict[str, Any]], cleaned_rows: Sequence[dict[str, Any]]
    ) -> date | None:
        """本批次可用于推进水位的业务日期上限。

        只统计"源端给了可解析日期，且关键业务字段可用、没有进入隔离区"的记录：

        * 航班日期缺失会回退到运行当天，不能拿回退值推进水位；
        * 全部记录都进隔离区或关键字段缺失时，说明这批数据没有被真正
          处理好，也不能推进水位。
        """
        candidates: list[date] = []
        for record, cleaned in zip(records, cleaned_rows):
            if not self._is_watermark_valid(record, cleaned):
                continue
            raw_date = self._raw_flight_date(record)
            if raw_date is not None:
                candidates.append(raw_date)
        return max(candidates) if candidates else None

    def write_watermark(
        self,
        source_name: str,
        batch_id: str,
        candidate_date: date | None,
        batch_rows: int,
        now: datetime | None = None,
    ) -> tuple[date | None, bool, int]:
        """写入水位，返回 ``(最终水位日期, 是否推进, 累计 ODS 行数)``。

        字段语义：

        * ``last_flight_date``：只前进不后退，且只接受本批次"已验证处理"的
          业务日期；空批次 / 全隔离批次保持原值。
        * ``last_run_at`` / ``last_batch_id``：每次成功运行都刷新，
          即使没有推进日期也刷新——它表示"最近一次成功执行"。
        * ``total_rows``：该源在 ODS 的累计实际行数（用 COUNT 计算，
          重复运行天然不累加），不是最近批次行数。
        * ``last_batch_rows``：最近一次成功批次的源端记录数。
        """
        existing = self.read_watermark(source_name)
        current_date = self._watermark_date(existing)
        final_date = current_date
        advanced = False
        if candidate_date is not None and (current_date is None or candidate_date > current_date):
            final_date = candidate_date
            advanced = True

        total_rows = self.db.count("ods_flight", "source_name = ?", (source_name,))
        stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
        self.db.upsert(
            "etl_watermark",
            (
                "source_name",
                "last_batch_id",
                "last_flight_date",
                "last_run_at",
                "total_rows",
                "last_batch_rows",
            ),
            [
                [
                    source_name,
                    batch_id,
                    final_date.isoformat() if final_date else None,
                    stamp,
                    total_rows,
                    batch_rows,
                ]
            ],
            key_columns=["source_name"],
        )
        return final_date, advanced, total_rows

    # -- 主流程 -----------------------------------------------------------
    def run(self, incremental: bool = False, since: date | None = None) -> PipelineResult:
        started_at = datetime.now()
        batch_id = build_batch_id(self.source.name, started_at)
        result = PipelineResult(
            batch_id=batch_id,
            source_name=self.source.name,
            started_at=started_at,
        )
        # 兼容旧库：补齐本轮新增的统计列（只加列，不修改/删除历史列）
        ensure_columns(self.db, ETL_BATCH_LOG)
        ensure_columns(self.db, ETL_WATERMARK)
        # 先插入 RUNNING 批次行；若 batch_id 撞唯一约束会自动换号重试
        batch_id = self._start_batch(result)
        jobs: list[JobEntry] = []

        try:
            # 采集放在数据库事务之外：网络 / 文件 IO 不应占用写事务。
            # source.fetch 不写数据库；失败时不会留下任何 ETL 半成品。
            effective_since = self._resolve_since(incremental, since)
            batch = self.source.fetch(effective_since)
            result.source_row_cnt = batch.row_count
            result.source_fingerprint = batch.fingerprint()
            result.source_duplicate_cnt = self._source_duplicate_count(batch)

            # 数据写入（ODS → DWD → DQ → DWS → ADS → 水位）放在一个事务里：
            # 任一层失败，数据与水位全部回滚，不会留下"写了一半"的批次。
            with self.db.transaction():
                # 1) ODS
                with self._stage(jobs, "ODS", len(batch.records)) as job:
                    ods_stats = load_ods(self.db, batch, batch_id, started_at)
                    result.ods_new_cnt = ods_stats["new"]
                    result.ods_skip_cnt = ods_stats["skipped"]
                    job.output_count = ods_stats["new"]
                    job.error_count = 0

                # 2) DWD：清洗 + 行级/批级质量检查 + 去重 + 分类落库
                transformer = self._transformer or FlightTransformer(
                    dims=DimensionIndex.load(self.db),
                    delay_threshold_min=self.config.delay_threshold_min,
                    early_threshold_min=self.config.early_threshold_min,
                    max_duration_min=self.config.max_flight_duration_min,
                    default_date=started_at.date(),
                    today=started_at.date(),
                    flight_date_min=self._config_flight_date_min(),
                    future_date_days=self.config.future_date_days,
                )
                rows: list[dict[str, Any]] = []
                unique_rows: list[dict[str, Any]] = []
                transform_anomalies: list[Anomaly] = []
                row_anomalies: list[Anomaly] = []
                batch_anomalies: list[Anomaly] = []
                stamp = started_at.strftime("%Y-%m-%d %H:%M:%S")
                with self._stage(jobs, "DWD", len(batch.records)) as job:
                    for record in batch.records:
                        cleaned = transformer.transform(record, batch_id)
                        rows.append(cleaned.row)
                        transform_anomalies.extend(cleaned.anomalies)

                    for row in rows:
                        row_anomalies.extend(check_row(row))

                    # 同一 flight_id 以最后一次观测为准
                    deduped: dict[str, dict[str, Any]] = {}
                    for row in rows:
                        deduped[str(row.get("flight_id"))] = row
                    result.dwd_skip_cnt = len(rows) - len(deduped)
                    unique_rows = list(deduped.values())

                    # 批级重复检测要在去重之前做，才能反映源端真实重复情况
                    batch_anomalies = check_batch(rows)
                    anomalies = transform_anomalies + row_anomalies + batch_anomalies
                    result.transform_anomaly_cnt = len(transform_anomalies)
                    result.row_anomaly_cnt = len(row_anomalies)
                    result.batch_anomaly_cnt = len(batch_anomalies)
                    result.anomaly_cnt = len(anomalies)

                    flagged = {a.flight_id for a in anomalies if a.flight_id}
                    for row in unique_rows:
                        row["has_anomaly"] = 1 if str(row.get("flight_id")) in flagged else 0
                        row["created_at"] = stamp
                        row["updated_at"] = stamp

                    # 区分 INSERT / UPDATE / UNCHANGED：只有业务字段真的变了
                    # 才执行写操作；created_at / updated_at / batch_id 不参与比较。
                    existing = self._existing_dwd_rows(
                        [str(r["flight_id"]) for r in unique_rows]
                    )
                    insert_rows, update_rows, unchanged_cnt = self._classify_dwd_rows(
                        unique_rows, existing
                    )
                    result.dwd_insert_cnt = len(insert_rows)
                    result.dwd_update_cnt = len(update_rows)
                    result.dwd_unchanged_cnt = unchanged_cnt

                    to_write = insert_rows + update_rows
                    if to_write:
                        self.db.upsert(
                            "dwd_flight",
                            DWD_COLUMNS,
                            [dwd_values(row) for row in to_write],
                            key_columns=["flight_id"],
                            # created_at 不在更新列里：保留首次入库时间
                            update_columns=DWD_UPDATE_COLUMNS,
                        )
                    job.output_count = len(unique_rows)
                    job.error_count = result.dwd_skip_cnt

                # 水位候选只取"日期可解析且未进隔离区"的记录，
                # 与 DWD 汇总用的 max(flight_date) 是两回事。
                watermark_candidate = self._watermark_candidate(batch.records, rows)

                # 3) DQ：异常明细 + 规则结论 + 隔离区
                with self._stage(jobs, "DQ", len(unique_rows)) as job:
                    if anomalies:
                        values = [a.as_row(batch_id, stamp) for a in anomalies]
                        self.db.insert_ignore(
                            "dq_flight_anomaly",
                            ANOMALY_COLUMNS,
                            values,
                            key_columns=[
                                "batch_id",
                                "rule_code",
                                "flight_id",
                                "field_name",
                                "raw_value",
                            ],
                        )
                        result.anomaly_persisted_cnt = self.db.count(
                            "dq_flight_anomaly", "batch_id = ?", (batch_id,)
                        )

                    # 规则级评估：把异常聚合成"这条规则过没过"的结论。
                    # check_id 直接用批次号，保证 dq_rule_result 与批次可一一追溯，
                    # 也避免同一秒并发运行时的检查编号冲突。
                    summary = self._evaluate(anomalies, unique_rows, started_at, batch_id)
                    persist_results(self.db, summary, started_at)
                    result.rule_pass_cnt = len(summary.passed)
                    result.rule_warn_cnt = len(summary.warned)
                    result.rule_fail_cnt = len(summary.failed)
                    result.rule_skip_cnt = len(summary.skipped)

                    # 维表映射不上的记录连同原始报文进隔离区，支持修复后重放
                    result.quarantine_cnt, result.quarantine_persisted_cnt = persist_quarantine(
                        self.db, batch.records, rows, batch_id, started_at
                    )
                    job.output_count = len(unique_rows)
                    job.error_count = len(anomalies)

                # 4) DWS 主题汇总：按本批次涉及的有效日期，从 DWD 全量重算
                #    date_valid=0 的记录（占位日期 / 超范围日期）不参与重算，
                #    避免为无效日期生成空分区，也避免污染 dim_date。
                stat_dates = sorted(
                    {str(r.get("flight_date"))[:10] for r in unique_rows
                     if r.get("flight_date") and int(r.get("date_valid") or 0) == 1}
                )
                dates = [date.fromisoformat(d) for d in stat_dates]
                result.stat_dates = stat_dates
                with self._stage(jobs, "DWS", len(dates)) as job:
                    ensure_date_dimension(self.db, dates, started_at)
                    result.dws_daily_cnt = rebuild_daily(
                        self.db,
                        dates,
                        started_at,
                        delay_threshold_min=self.config.delay_threshold_min,
                    )
                    result.dws_route_cnt = rebuild_route_daily(self.db, dates, started_at)
                    result.dws_airline_cnt = rebuild_airline_daily(
                        self.db,
                        dates,
                        started_at,
                        delay_threshold_min=self.config.delay_threshold_min,
                    )
                    result.dws_airport_cnt = rebuild_airport_daily(
                        self.db,
                        dates,
                        started_at,
                        delay_threshold_min=self.config.delay_threshold_min,
                    )
                    result.dws_region_cnt = rebuild_region_daily(
                        self.db,
                        dates,
                        started_at,
                        delay_threshold_min=self.config.delay_threshold_min,
                    )
                    job.output_count = (
                        result.dws_daily_cnt
                        + result.dws_route_cnt
                        + result.dws_airline_cnt
                        + result.dws_airport_cnt
                        + result.dws_region_cnt
                    )

                # 5) ADS 应用层：面向看板的宽表，同样按日期全量重算
                with self._stage(jobs, "ADS", len(dates)) as job:
                    result.ads_row_cnt = rebuild_ads(self.db, dates, started_at)
                    job.output_count = result.ads_row_cnt

                # 6) 水位：与数据写入同事务；空批次 / 全隔离批次不推进日期
                (
                    final_date,
                    advanced,
                    total_rows,
                ) = self.write_watermark(
                    self.source.name,
                    batch_id,
                    watermark_candidate,
                    result.source_row_cnt,
                    started_at,
                )
                result.watermark_date = final_date.isoformat() if final_date else None
                result.watermark_advanced = advanced
                result.watermark_total_rows = total_rows
        except Exception as exc:  # noqa: BLE001 - 批次级兜底，错误写进批次日志
            result.status = "FAILED"
            result.error = f"{type(exc).__name__}: {exc}"[:1024]
            result.finished_at = datetime.now()
            # 数据写入已回滚；失败日志必须在事务之外落库。
            # 日志自身失败不能再掩盖原始异常，单独记录到 result.log_errors。
            message = self._log_with_retry(
                "批次失败日志写入失败", self._log_batch, result, "FAILED"
            )
            if message:
                result.log_errors.append(message)
                LOGGER.error("%s（批次 %s）", message, batch_id)
            try:
                self._flush_jobs(batch_id, jobs, result.finished_at)
            except Exception as log_exc:  # noqa: BLE001
                message = f"分层失败日志写入失败: {type(log_exc).__name__}: {log_exc}"
                result.log_errors.append(message)
                LOGGER.error("%s（批次 %s）", message, batch_id)
            raise

        # 事务已提交：数据状态确定为 SUCCESS。以下代码位于 try 之外，
        # 日志写入失败只记录，绝不会反向把已提交的批次改成 FAILED。
        result.status = "SUCCESS"
        result.finished_at = datetime.now()
        self._safe_log(result, batch_id, jobs)
        return result

    def _start_batch(self, result: PipelineResult) -> str:
        """插入 RUNNING 批次行，返回最终使用的 batch_id。

        这里必须用 INSERT 而不是 upsert：如果 batch_id 撞唯一约束，upsert 会
        直接覆盖另一个运行中批次的行，导致两次运行共享同一个 batch_id。
        真撞号时重新生成 batch_id，并让后续所有层使用新号。
        """
        for _ in range(self.BATCH_ID_MAX_ATTEMPTS):
            try:
                self.db.execute(
                    "INSERT INTO etl_batch_log (batch_id, source_name, status, started_at) "
                    "VALUES (?, ?, ?, ?)",
                    [
                        result.batch_id,
                        result.source_name,
                        "RUNNING",
                        result.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                    ],
                )
                return result.batch_id
            except Exception as exc:  # noqa: BLE001
                if not self._is_duplicate_key_error(exc):
                    raise
                result.batch_id = build_batch_id(self.source.name, datetime.now())
                LOGGER.warning("batch_id 撞唯一约束，已重新生成：%s", result.batch_id)
        raise RuntimeError(
            f"无法生成唯一 batch_id：连续 {self.BATCH_ID_MAX_ATTEMPTS} 次撞唯一约束"
        )

    @staticmethod
    def _is_duplicate_key_error(exc: Exception) -> bool:
        """识别 SQLite / MySQL 的唯一键冲突错误。"""
        text = str(exc).lower()
        return "unique constraint" in text or "duplicate entry" in text

    def _safe_log(
        self, result: PipelineResult, batch_id: str, jobs: Sequence[JobEntry]
    ) -> None:
        """事务提交后的日志落库；异常只记录，不改变批次状态。

        ``etl_batch_log`` 的写入是 upsert，重试安全；``etl_job_log`` 的批量
        INSERT 不是天然幂等，因此不做盲目重试，失败只记录并写应用日志。
        """
        message = self._log_with_retry(
            "批次成功日志写入失败", self._log_batch, result, "SUCCESS"
        )
        if message:
            result.log_errors.append(message)
            LOGGER.error("%s（批次 %s）", message, batch_id)
        try:
            self._flush_jobs(batch_id, jobs, result.finished_at)
        except Exception as exc:  # noqa: BLE001
            message = f"分层成功日志写入失败: {type(exc).__name__}: {exc}"
            result.log_errors.append(message)
            LOGGER.error("%s（批次 %s）", message, batch_id)

    @staticmethod
    def _log_with_retry(
        label: str, func: Callable[..., Any], *args: Any
    ) -> str | None:
        """重试一次幂等的日志写入；仍失败则返回可追踪的错误描述。"""
        last: Exception | None = None
        for _ in range(2):
            try:
                func(*args)
                return None
            except Exception as exc:  # noqa: BLE001
                last = exc
        return f"{label}（重试 1 次后仍失败）: {type(last).__name__}: {last}"

    # -- 辅助 -------------------------------------------------------------
    @staticmethod
    def _source_duplicate_count(batch: SourceBatch) -> int:
        """源端批次内 row_hash 完全重复的记录数。

        只统计"一字不差"的重复；同一航班的状态推进（row_hash 不同、
        flight_id 相同）不计入这里，而是体现在 ``dwd_skip_cnt``。
        """
        hashes = [build_row_hash(record) for record in batch.records]
        return len(hashes) - len(set(hashes))

    def _evaluate(
        self,
        anomalies: list[Anomaly],
        rows: list[dict[str, Any]],
        started_at: datetime,
        check_id: str,
    ) -> EvaluationSummary:
        """执行规则级评估。

        时效性规则需要知道"这批数据最新到哪一天"，因此这里从明细里
        取最大航班日期，再与运行当天比较，算出数据滞后天数。
        无效日期（date_valid=0）不参与时效性计算，否则一条 2099 记录
        会让"数据滞后天数"变成负数，时效性永远 PASS。
        """
        dates: list[date] = []
        for row in rows:
            if not int(row.get("date_valid") or 0):
                continue
            raw = str(row.get("flight_date") or "")[:10]
            try:
                dates.append(date.fromisoformat(raw))
            except ValueError:
                continue

        max_date = max(dates) if dates else None
        lag_days = None
        if max_date is not None:
            lag_days = max(0.0, (started_at.date() - max_date).days)

        return evaluate_rules(
            anomalies,
            checked_rows=len(rows),
            check_id=check_id,
            now=started_at,
            freshness_lag_days=lag_days,
            max_flight_date=max_date,
            today=started_at.date(),
        )

    @contextmanager
    def _stage(
        self, jobs: list[JobEntry], layer: str, input_count: int
    ) -> Iterator[JobEntry]:
        """记录一个分层任务的开始/结束与失败信息。"""
        entry = JobEntry(layer=layer, started_at=datetime.now(), input_count=input_count)
        try:
            yield entry
        except Exception as exc:
            entry.status = "FAILED"
            entry.finished_at = datetime.now()
            entry.error_message = f"{type(exc).__name__}: {exc}"[:1024]
            jobs.append(entry)
            raise
        else:
            entry.status = "SUCCESS"
            entry.finished_at = datetime.now()
            jobs.append(entry)

    def _flush_jobs(
        self, batch_id: str, jobs: Sequence[JobEntry], finished_at: datetime | None = None
    ) -> None:
        """把分层任务记录写入 ``etl_job_log``（在事务提交/回滚之后调用）。"""
        if not jobs:
            return
        stamp = (finished_at or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
        values: list[list[Any]] = []
        for job in jobs:
            end = job.finished_at or datetime.now()
            values.append(
                [
                    f"{batch_id}:{job.layer}",
                    batch_id,
                    job.layer,
                    job.status,
                    job.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                    end.strftime("%Y-%m-%d %H:%M:%S"),
                    int((end - job.started_at).total_seconds() * 1000),
                    job.input_count,
                    job.output_count,
                    job.error_count,
                    1,
                    job.error_message[:1024],
                    stamp,
                ]
            )
        self.db.execute_many(
            "INSERT INTO etl_job_log (job_id, batch_id, layer_name, status, started_at, "
            "finished_at, duration_ms, input_count, output_count, error_count, attempt, "
            "error_message, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )

    def _existing_dwd_rows(
        self, flight_ids: Sequence[str]
    ) -> dict[str, dict[str, Any]]:
        """按业务主键批量读取已有 DWD 行（含用于比较的业务字段）。"""
        found: dict[str, dict[str, Any]] = {}
        if not flight_ids:
            return found
        columns = ["flight_id", *DWD_COMPARE_COLUMNS]
        select = ", ".join(columns)
        for chunk in _chunks(list(flight_ids)):
            placeholders = ", ".join("?" for _ in chunk)
            rows = self.db.fetch_all(
                f"SELECT {select} FROM dwd_flight WHERE flight_id IN ({placeholders})",
                list(chunk),
            )
            for row in rows:
                found[str(row["flight_id"])] = row
        return found

    @staticmethod
    def _normalize_compare(value: Any) -> str:
        """把新行与数据库行的值归一后再比较，屏蔽方言/类型差异。

        SQLite 的 DATE/DATETIME 读回来是字符串，MySQL 读回来是
        ``date`` / ``datetime`` 对象；None 与空串在业务上都表示"没有值"。
        """
        if value is None:
            return ""
        if isinstance(value, datetime):
            return value.strftime("%Y-%m-%d %H:%M:%S")
        if isinstance(value, date):
            return value.isoformat()
        if isinstance(value, bool):
            return "1" if value else "0"
        return str(value).strip()

    @classmethod
    def _row_changed(cls, new_row: dict[str, Any], old_row: dict[str, Any]) -> bool:
        """业务字段是否有变化（排除技术字段与运行时间戳）。"""
        for column in DWD_COMPARE_COLUMNS:
            if cls._normalize_compare(new_row.get(column)) != cls._normalize_compare(
                old_row.get(column)
            ):
                return True
        return False

    @classmethod
    def _classify_dwd_rows(
        cls,
        unique_rows: Sequence[dict[str, Any]],
        existing: dict[str, dict[str, Any]],
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]], int]:
        """把本批次业务键分为 INSERT / UPDATE / UNCHANGED。"""
        inserts: list[dict[str, Any]] = []
        updates: list[dict[str, Any]] = []
        unchanged = 0
        for row in unique_rows:
            flight_id = str(row.get("flight_id"))
            old = existing.get(flight_id)
            if old is None:
                inserts.append(row)
            elif cls._row_changed(row, old):
                updates.append(row)
            else:
                unchanged += 1
        return inserts, updates, unchanged

    def _log_batch(self, result: PipelineResult, status: str) -> None:
        self.db.upsert(
            "etl_batch_log",
            (
                "batch_id",
                "source_name",
                "status",
                "started_at",
                "finished_at",
                "duration_sec",
                "source_row_cnt",
                "ods_new_cnt",
                "ods_skip_cnt",
                "dwd_insert_cnt",
                "dwd_update_cnt",
                "dwd_unchanged_cnt",
                "dwd_skip_cnt",
                "source_duplicate_cnt",
                "anomaly_cnt",
                "error_msg",
                "source_fingerprint",
            ),
            [
                [
                    result.batch_id,
                    result.source_name,
                    status,
                    result.started_at.strftime("%Y-%m-%d %H:%M:%S"),
                    result.finished_at.strftime("%Y-%m-%d %H:%M:%S") if result.finished_at else "",
                    int(result.duration_sec),
                    result.source_row_cnt,
                    result.ods_new_cnt,
                    result.ods_skip_cnt,
                    result.dwd_insert_cnt,
                    result.dwd_update_cnt,
                    result.dwd_unchanged_cnt,
                    result.dwd_skip_cnt,
                    result.source_duplicate_cnt,
                    result.anomaly_cnt,
                    result.error or "",
                    result.source_fingerprint,
                ]
            ],
            key_columns=["batch_id"],
        )
