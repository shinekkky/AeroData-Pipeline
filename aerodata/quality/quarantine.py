"""异常数据隔离与重放。

清洗阶段对「维表查不到」的记录有两种可选做法：

1. 直接丢弃 —— 数据就永远找不回来了；
2. 原样塞进 DWD —— 下游会带着空编码继续算指标。

本项目取第三种：**照常入 DWD（保留审计线索），同时把原始报文放进隔离区**。
修好维表映射后，可以按隔离区里的原始报文重新清洗、替换旧明细、重算汇总，
形成「发现 → 隔离 → 修复 → 重放」的治理闭环。

隔离区只登记「本可修复」的问题：机场/航司名称在源端有值、但维表没映射上，
以及航班号缺失导致业务主键不可靠。源端本身就是空值的字段不在这里重复登记，
那是质量规则（Completeness）的职责。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Sequence

from ..config import PipelineConfig
from ..db.engine import Database
from ..layers.ads import rebuild_ads
from ..layers.dws import (
    rebuild_airline_daily,
    rebuild_airport_daily,
    rebuild_daily,
    rebuild_region_daily,
    rebuild_route_daily,
)
from ..etl.cleaning import (
    DWD_COLUMNS,
    DWD_UPDATE_COLUMNS,
    DimensionIndex,
    FlightTransformer,
    dwd_values,
)
from ..etl.standards import build_batch_id, build_row_hash, normalize_text
from .rules import check_row

#: 隔离类型
UNMAPPED_AIRPORT = "UNMAPPED_AIRPORT"
UNMAPPED_AIRLINE = "UNMAPPED_AIRLINE"
MISSING_FLIGHT_NO = "MISSING_FLIGHT_NO"

STATUS_OPEN = "OPEN"
STATUS_RESOLVED = "RESOLVED"
STATUS_IGNORED = "IGNORED"

QUARANTINE_COLUMNS: tuple[str, ...] = (
    "batch_id",
    "flight_id",
    "source_row_hash",
    "table_name",
    "error_type",
    "error_reason",
    "raw_data",
    "status",
    "created_at",
    "resolved_at",
)


@dataclass
class QuarantineIssue:
    error_type: str
    reason: str


def detect_issues(record: dict[str, Any], cleaned_row: dict[str, Any]) -> list[QuarantineIssue]:
    """判断一条清洗结果是否需要进入隔离区。

    只登记「源端有值、但没能映射/没形成可靠主键」的情况。
    """
    issues: list[QuarantineIssue] = []

    flight_no_raw = normalize_text(record.get("flight_no"))
    if not cleaned_row.get("flight_no") and flight_no_raw:
        issues.append(
            QuarantineIssue(
                MISSING_FLIGHT_NO,
                f"航班号无法标准化：{flight_no_raw!r}，业务主键不可靠",
            )
        )

    dep_raw = normalize_text(record.get("dep_airport"))
    arr_raw = normalize_text(record.get("arr_airport"))
    unmapped_airports: list[str] = []
    if dep_raw and not cleaned_row.get("dep_airport_code"):
        unmapped_airports.append(f"出发机场 {dep_raw!r}")
    if arr_raw and not cleaned_row.get("arr_airport_code"):
        unmapped_airports.append(f"到达机场 {arr_raw!r}")
    if unmapped_airports:
        issues.append(
            QuarantineIssue(
                UNMAPPED_AIRPORT,
                "、".join(unmapped_airports) + " 未匹配到 dim_airport / dim_airport_alias",
            )
        )

    airline_raw = normalize_text(record.get("airline"))
    if airline_raw and not cleaned_row.get("airline_id"):
        issues.append(
            QuarantineIssue(
                UNMAPPED_AIRLINE,
                f"航空公司 {airline_raw!r} 未匹配到 dim_airline",
            )
        )

    return issues


def build_rows(
    records: Sequence[dict[str, Any]],
    cleaned_rows: Sequence[dict[str, Any]],
    batch_id: str,
    created_at: datetime | None = None,
) -> list[list[Any]]:
    """把需要隔离的记录转成 ``dq_quarantine`` 待写入行。"""
    stamp = (created_at or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    rows: list[list[Any]] = []
    for record, cleaned in zip(records, cleaned_rows):
        issues = detect_issues(record, cleaned)
        if not issues:
            continue
        raw_json = json.dumps(record, ensure_ascii=False, default=str)
        row_hash = build_row_hash(record)
        for issue in issues:
            rows.append(
                [
                    batch_id,
                    str(cleaned.get("flight_id") or ""),
                    row_hash,
                    "dwd_flight",
                    issue.error_type,
                    issue.reason[:512],
                    raw_json,
                    STATUS_OPEN,
                    stamp,
                    None,
                ]
            )
    return rows


def _chunks(items: Sequence[str], size: int = 500):
    for start in range(0, len(items), size):
        yield items[start : start + size]


def persist_quarantine(
    db: Database,
    records: Sequence[dict[str, Any]],
    cleaned_rows: Sequence[dict[str, Any]],
    batch_id: str,
    created_at: datetime | None = None,
) -> tuple[int, int]:
    """写入隔离区，返回 ``(本批新增的唯一问题数, 实际插入数)``。

    跨批次幂等：同一 ``(source_row_hash, error_type)`` 如果已经有一条
    ``OPEN`` 记录，本次不再重复登记。否则同一批全隔离数据在每次增量重读时
    都会新增一条重复的 OPEN 记录，导致隔离区无限膨胀、重放重复处理。

    已 ``RESOLVED`` / ``IGNORED`` 的问题如果再次出现，会重新登记为新的
    ``OPEN`` 记录——隔离区的重试状态与业务水位是两件事。
    """
    rows = build_rows(records, cleaned_rows, batch_id, created_at)
    if not rows:
        return 0, 0

    # 1) 去掉本批内部的重复 (source_row_hash, error_type)
    unique_rows: list[list[Any]] = []
    seen: set[tuple[str, str]] = set()
    for row in rows:
        key = (str(row[2]), str(row[4]))
        if key in seen:
            continue
        seen.add(key)
        unique_rows.append(row)

    # 2) 去掉数据库中已经处于 OPEN 的同一问题
    hashes = sorted({str(row[2]) for row in unique_rows})
    existing_open: set[tuple[str, str]] = set()
    for chunk in _chunks(hashes):
        placeholders = ", ".join("?" for _ in chunk)
        found = db.fetch_all(
            "SELECT source_row_hash, error_type FROM dq_quarantine "
            f"WHERE status = ? AND source_row_hash IN ({placeholders})",
            [STATUS_OPEN, *chunk],
        )
        existing_open.update(
            (str(item["source_row_hash"]), str(item["error_type"])) for item in found
        )

    new_rows = [
        row for row in unique_rows if (str(row[2]), str(row[4])) not in existing_open
    ]
    if not new_rows:
        return 0, 0

    before = db.count("dq_quarantine", "batch_id = ?", (batch_id,))
    db.insert_ignore(
        "dq_quarantine",
        QUARANTINE_COLUMNS,
        new_rows,
        key_columns=["batch_id", "source_row_hash", "error_type"],
    )
    after = db.count("dq_quarantine", "batch_id = ?", (batch_id,))
    return len(new_rows), after - before


def list_quarantine(
    db: Database, status: str | None = STATUS_OPEN, limit: int = 100
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM dq_quarantine"
    params: list[Any] = []
    if status:
        sql += " WHERE status = ?"
        params.append(status)
    sql += " ORDER BY quarantine_id DESC LIMIT ?"
    params.append(limit)
    return db.fetch_all(sql, params)


def _config_date_min(config: PipelineConfig) -> date | None:
    """从配置解析业务日期下限，失败返回 None（由 standards 默认值兜底）。"""
    raw = getattr(config, "flight_date_min", "") or ""
    if not raw:
        return None
    try:
        return date.fromisoformat(str(raw)[:10])
    except ValueError:
        return None


def _issue_resolved(
    issue_type: str, record: dict[str, Any], cleaned_row: dict[str, Any]
) -> bool:
    """按「源端有值就必须映射上」的口径判断问题是否真的修好了。"""
    if issue_type == UNMAPPED_AIRPORT:
        dep_raw = normalize_text(record.get("dep_airport"))
        arr_raw = normalize_text(record.get("arr_airport"))
        dep_ok = not dep_raw or bool(cleaned_row.get("dep_airport_code"))
        arr_ok = not arr_raw or bool(cleaned_row.get("arr_airport_code"))
        return dep_ok and arr_ok
    if issue_type == UNMAPPED_AIRLINE:
        return not normalize_text(record.get("airline")) or bool(cleaned_row.get("airline_id"))
    if issue_type == MISSING_FLIGHT_NO:
        return bool(cleaned_row.get("flight_no"))
    return False


@dataclass
class ReplayResult:
    checked: int = 0
    resolved: int = 0
    still_open: int = 0
    affected_dates: list[str] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked": self.checked,
            "resolved": self.resolved,
            "still_open": self.still_open,
            "affected_dates": self.affected_dates or [],
        }


def requeue_quarantine(
    db: Database,
    config: PipelineConfig,
    batch_id: str | None = None,
    limit: int = 500,
    now: datetime | None = None,
    rebuild: bool = True,
) -> ReplayResult:
    """重放隔离区记录。

    先用**当前维表**重新清洗原始报文；能映射上的记录替换 DWD 旧行并标记
    ``RESOLVED``，随后重算涉及的 DWS / ADS 日期分区。仍然映射不上的保持
    ``OPEN``，不会因为重放而丢数据。
    """
    now = now or datetime.now()
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    # 重放也要有唯一批次号，避免同一秒两次重放共享同一个 batch_id
    requeue_batch = build_batch_id("requeue", now)

    sql = "SELECT * FROM dq_quarantine WHERE status = ?"
    params: list[Any] = [STATUS_OPEN]
    if batch_id:
        sql += " AND batch_id = ?"
        params.append(batch_id)
    sql += " ORDER BY quarantine_id LIMIT ?"
    params.append(limit)
    rows = db.fetch_all(sql, params)

    result = ReplayResult(checked=len(rows), affected_dates=[])
    if not rows:
        return result

    transformer = FlightTransformer(
        dims=DimensionIndex.load(db),
        delay_threshold_min=config.delay_threshold_min,
        early_threshold_min=config.early_threshold_min,
        max_duration_min=config.max_flight_duration_min,
        default_date=now.date(),
        today=now.date(),
        flight_date_min=_config_date_min(config),
        future_date_days=config.future_date_days,
    )

    with db.transaction():
        superseded: list[str] = []
        affected: set[str] = set()
        resolved_ids: list[int] = []
        for row in rows:
            try:
                record = json.loads(row["raw_data"])
            except (TypeError, ValueError):
                continue
            cleaned = transformer.transform(record, requeue_batch)
            issue_type = str(row["error_type"])
            if not _issue_resolved(issue_type, record, cleaned.row):
                result.still_open += 1
                continue

            cleaned.row["created_at"] = stamp
            cleaned.row["updated_at"] = stamp
            cleaned.row["has_anomaly"] = 1 if check_row(cleaned.row) else 0

            old_flight_id = str(row.get("flight_id") or "")
            new_flight_id = str(cleaned.row.get("flight_id") or "")
            if old_flight_id and old_flight_id != new_flight_id:
                superseded.append(old_flight_id)
                # 旧行的 flight_date 也要纳入重算，否则旧日期分区会残留。
                old_row = db.fetch_one(
                    "SELECT flight_date FROM dwd_flight WHERE flight_id = ?", (old_flight_id,)
                )
                if old_row and old_row.get("flight_date"):
                    affected.add(str(old_row["flight_date"])[:10])

            values = dwd_values(cleaned.row)
            # created_at 不在更新列里：重放已有行时保留首次入库时间
            db.upsert(
                "dwd_flight",
                DWD_COLUMNS,
                [values],
                key_columns=["flight_id"],
                update_columns=DWD_UPDATE_COLUMNS,
            )
            resolved_ids.append(int(row["quarantine_id"]))
            affected.add(str(cleaned.row["flight_date"])[:10])

        if superseded:
            for start in range(0, len(superseded), 500):
                chunk = superseded[start : start + 500]
                placeholders = ", ".join("?" for _ in chunk)
                db.execute(
                    f"DELETE FROM dwd_flight WHERE flight_id IN ({placeholders})", chunk
                )

        if resolved_ids:
            for start in range(0, len(resolved_ids), 500):
                chunk = resolved_ids[start : start + 500]
                placeholders = ", ".join("?" for _ in chunk)
                db.execute(
                    f"UPDATE dq_quarantine SET status = ?, resolved_at = ? "
                    f"WHERE quarantine_id IN ({placeholders})",
                    [STATUS_RESOLVED, stamp, *chunk],
                )

        result.resolved = len(resolved_ids)
        dates = [date.fromisoformat(d) for d in sorted(affected)]
        result.affected_dates = [d.isoformat() for d in dates]

        if rebuild and dates:
            rebuild_daily(db, dates, now, delay_threshold_min=config.delay_threshold_min)
            rebuild_route_daily(db, dates, now)
            rebuild_airline_daily(db, dates, now, delay_threshold_min=config.delay_threshold_min)
            rebuild_airport_daily(db, dates, now, delay_threshold_min=config.delay_threshold_min)
            rebuild_region_daily(db, dates, now, delay_threshold_min=config.delay_threshold_min)
            rebuild_ads(db, dates, now)

    return result
