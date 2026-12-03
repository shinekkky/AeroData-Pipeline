"""采集编排。

把"采集"和"入仓"串成一条可调度的流水线：

    采集器(超时/重试/状态) → 原始批次 → ODS → DWD → 质量 → DWS → ADS

关键设计：**源端无更新就跳过整条链路**。
采集器算出源指纹，与上次成功采集的指纹一致时，说明上游没有新数据，
此时不再往下跑——既省资源，也避免 DWS 被无意义地重算一遍。

增量水位（watermark）在这里生效：``--incremental`` 时只取水位之后的日期。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from ..config import PipelineConfig
from ..db.engine import Database
from ..etl.pipeline import EtlPipeline, PipelineResult
from ..sources.base import SourceBatch
from .base_collector import STATUS_SKIPPED, CollectResult, TaskStateStore
from .collectors import build_collector

LOGGER = logging.getLogger("aerodata.ingestion.runner")


@dataclass
class IngestionRunResult:
    """一次"采集 + 入仓"的完整结果。"""

    collector_name: str
    task_id: str
    status: str
    source_row_cnt: int = 0
    changed: bool = True
    collection_duration_ms: int = 0
    attempts: int = 1
    etl: PipelineResult | None = None
    error: str = ""
    started_at: datetime = field(default_factory=datetime.now)

    @property
    def ok(self) -> bool:
        return self.status in {"SUCCESS", "SKIPPED"} and not self.error

    def as_dict(self) -> dict[str, Any]:
        return {
            "collector": self.collector_name,
            "task_id": self.task_id,
            "status": self.status,
            "source_row_cnt": self.source_row_cnt,
            "changed": self.changed,
            "collection_duration_ms": self.collection_duration_ms,
            "attempts": self.attempts,
            "etl_status": self.etl.status if self.etl else None,
            "error": self.error,
            "started_at": self.started_at.isoformat(timespec="seconds"),
        }


def read_watermark_date(db: Database, source_name: str) -> date | None:
    """读取某源的增量水位日期。"""
    row = db.fetch_one(
        "SELECT last_flight_date FROM etl_watermark WHERE source_name = ?", (source_name,)
    )
    if not row or not row.get("last_flight_date"):
        return None
    try:
        return date.fromisoformat(str(row["last_flight_date"])[:10])
    except ValueError:
        return None


def resolve_since(
    db: Database,
    source_name: str,
    incremental: bool,
    since: date | None,
    lookback_days: int = 0,
) -> date | None:
    """决定本次采集的起始日期。

    优先级：显式传入 > 增量水位（前推 ``lookback_days`` 天）> 全量。
    回溯窗口用于吸收晚到数据与状态更新；显式 ``since`` 始终优先，
    不受回溯窗口影响。
    """
    if since is not None:
        return since
    if not incremental:
        return None
    watermark = read_watermark_date(db, source_name)
    if watermark is None:
        return None
    lookback = max(0, int(lookback_days or 0))
    try:
        candidate = watermark - timedelta(days=lookback)
    except OverflowError:  # pragma: no cover - 只有极早日期才会触发
        return date.min
    return max(date.min, candidate)


def run_ingestion(
    db: Database,
    config: PipelineConfig,
    collector_name: str,
    incremental: bool = False,
    since: date | None = None,
    skip_etl: bool = False,
) -> IngestionRunResult:
    """执行一次"采集 → 入仓"。"""
    ingestion_cfg = config.ingestion
    collector_cfg = ingestion_cfg.collector_by_name(collector_name)
    if collector_cfg is None:
        available = ", ".join(c.name for c in ingestion_cfg.collectors) or "（无）"
        raise ValueError(f"未找到采集器配置：{collector_name}（可用：{available}）")

    state_store = TaskStateStore(db)
    collector = build_collector(
        collector_cfg,
        state_store=state_store,
        retry_config=ingestion_cfg.retry,
        job_name=f"ingest_{collector_name}",
    )

    effective_since = resolve_since(
        db,
        collector_name,
        incremental,
        since,
        lookback_days=config.lookback_days,
    )

    try:
        collect_result: CollectResult = collector.collect(effective_since)
    except Exception as exc:  # noqa: BLE001 - 统一转成结果对象
        LOGGER.error("[ingest] 采集失败：%s: %s", type(exc).__name__, exc)
        return IngestionRunResult(
            collector_name=collector_name,
            task_id="",
            status="FAILED",
            error=f"{type(exc).__name__}: {exc}"[:512],
        )

    state = collect_result.state
    result = IngestionRunResult(
        collector_name=collector_name,
        task_id=state.task_id,
        status=state.status,
        source_row_cnt=state.row_count,
        changed=state.changed,
        collection_duration_ms=state.duration_ms or 0,
        attempts=state.attempt,
    )

    # 源端无更新：整条链路跳过
    if state.status == STATUS_SKIPPED:
        LOGGER.info("[ingest] 源端无更新，跳过入仓")
        return result

    if skip_etl:
        return result

    batch = collect_result.batch
    if batch is None:
        result.status = "FAILED"
        result.error = "采集未返回数据批次"
        return result

    pipeline = EtlPipeline(db, config, _BatchSource(collector_name, batch))
    result.etl = pipeline.run(incremental=False, since=None)
    result.status = result.etl.status
    return result


class _BatchSource:
    """把已采集好的批次包装成 :class:`FlightSource`，供 ETL 流水线消费。

    采集与清洗分开的好处：采集可以独立重试、独立调度，
    失败重试不会把已经算好的清洗结果也重做一遍。
    """

    def __init__(self, name: str, batch: SourceBatch):
        self.name = name
        self.batch = batch

    def fetch(self, since: date | None = None) -> SourceBatch:
        if since is None:
            return self.batch
        kept = [
            r
            for r in self.batch.records
            if str(r.get("flight_date", ""))[:10] >= since.isoformat()
        ]
        return SourceBatch(self.batch.source_name, kept, origin=self.batch.origin)

    def close(self) -> None:
        return None
