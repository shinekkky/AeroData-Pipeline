"""DWS / ADS 按日期全量重算的统一入口。

用途：

* 首次初始化后补算历史汇总
* 维度属性（机场名/航司名/区域）变化后刷新历史展示属性
* Schema 升级新增汇总列后回填历史分区

它不读取源端，也不推进水位；只从 DWD 重算 DWS/ADS。
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Iterable

from ..config import PipelineConfig
from ..db.engine import Database
from ..dimensions import ensure_date_dimension
from ..etl.standards import DATE_MIN
from .ads import rebuild_ads
from .dws import (
    rebuild_airline_daily,
    rebuild_airport_daily,
    rebuild_daily,
    rebuild_region_daily,
    rebuild_route_daily,
)


def _allowed_date_bounds(config: PipelineConfig, now: datetime | None = None) -> tuple[date, date]:
    """业务日期允许范围：``[flight_date_min, today + future_date_days]``。"""
    raw_min = getattr(config, "flight_date_min", "") or ""
    try:
        min_date = date.fromisoformat(str(raw_min)[:10]) if raw_min else DATE_MIN
    except ValueError:
        min_date = DATE_MIN
    future_days = max(0, int(getattr(config, "future_date_days", 0) or 0))
    max_date = (now or datetime.now()).date() + timedelta(days=future_days)
    return min_date, max_date


def filter_valid_rebuild_dates(
    dates: Iterable[date],
    config: PipelineConfig,
    now: datetime | None = None,
) -> list[date]:
    """过滤掉超出业务允许范围的日期。

    全量重算和显式 ``--date/--since/--until`` 都经过这里，确保占位日期
    （1900-01-01）、超范围未来日期（2099-01-01）不会触发日期维度扩展，
    也不会为不存在的无效日期生成 ADS 覆盖记录。

    注意：范围内的有效日期即使当前没有 DWD 事实，仍保留在重算范围内——
    这是"空日期重算清空旧汇总 / 覆盖表变 UNCOVERED"的既有语义。
    """
    min_date, max_date = _allowed_date_bounds(config, now)
    return sorted({d for d in dates if min_date <= d <= max_date})


def backfill_legacy_date_flags(
    db: Database, config: PipelineConfig, now: datetime | None = None
) -> int:
    """可重复执行的历史回填：把超范围的旧 DWD 日期标为无效。

    旧库升级时 ``date_valid`` 由 ``ensure_columns`` 以 DEFAULT 1 补齐；对
    1900-01-01 / 2099-01-01 这类**明确超范围**的旧记录，可以无歧义地标为
    ``date_valid=0``。范围内的旧记录无法与真实日期区分（尤其是旧版本用
    处理日期回退的记录），不强行改写，保留 ``date_valid=1`` 并在 README
    记录这一历史数据质量边界。

    返回被标记为无效的行数。
    """
    min_date, max_date = _allowed_date_bounds(config, now)
    before = db.scalar(
        "SELECT COUNT(*) AS c FROM dwd_flight "
        "WHERE date_valid = 0 AND date_is_fallback = 0"
    )
    db.execute(
        "UPDATE dwd_flight SET date_valid = 0, date_is_fallback = 0 "
        "WHERE date_valid = 1 AND date_is_fallback = 0 "
        "AND (flight_date < ? OR flight_date > ?)",
        [min_date.isoformat(), max_date.isoformat()],
    )
    after = db.scalar(
        "SELECT COUNT(*) AS c FROM dwd_flight "
        "WHERE date_valid = 0 AND date_is_fallback = 0"
    )
    return max(0, int(after or 0) - int(before or 0))


def rebuild_aggregates(
    db: Database,
    dates: Iterable[date],
    config: PipelineConfig,
    now: datetime | None = None,
) -> dict[str, int]:
    """重算指定日期的全部 DWS / ADS 表，返回各表写入行数。

    只处理业务范围内的日期；占位日期和超范围日期会被过滤。
    """
    date_list = filter_valid_rebuild_dates(dates, config, now)
    if not date_list:
        return {
            "dws_flight_daily": 0,
            "dws_route_daily": 0,
            "dws_airline_daily": 0,
            "dws_airport_daily": 0,
            "dws_region_daily": 0,
            "ads_*": 0,
        }

    # 全部 DWS/ADS 重算放在一个事务里：中途失败不会留下"部分表已更新、
    # 部分表还是旧值"的历史分区。
    with db.transaction():
        ensure_date_dimension(db, date_list, now)
        counts = {
            "dws_flight_daily": rebuild_daily(
                db, date_list, now, delay_threshold_min=config.delay_threshold_min
            ),
            "dws_route_daily": rebuild_route_daily(db, date_list, now),
            "dws_airline_daily": rebuild_airline_daily(
                db, date_list, now, delay_threshold_min=config.delay_threshold_min
            ),
            "dws_airport_daily": rebuild_airport_daily(
                db, date_list, now, delay_threshold_min=config.delay_threshold_min
            ),
            "dws_region_daily": rebuild_region_daily(
                db, date_list, now, delay_threshold_min=config.delay_threshold_min
            ),
        }
        counts["ads_*"] = rebuild_ads(db, date_list, now)
    return counts


def dates_in_dwd(db: Database) -> list[date]:
    """返回 DWD 中已有的**有效**业务日期（升序）。

    只取 ``date_valid=1`` 的日期：占位日期（1900-01-01）、超范围未来日期
    （2099-01-01）等无效日期不进入全量重算范围，避免日期维度膨胀和无效
    日期的 ADS 覆盖记录。
    """
    rows = db.fetch_all(
        "SELECT DISTINCT flight_date FROM dwd_flight "
        "WHERE flight_date IS NOT NULL AND date_valid = 1 ORDER BY flight_date"
    )
    result: list[date] = []
    for row in rows:
        raw = str(row["flight_date"])[:10]
        try:
            result.append(date.fromisoformat(raw))
        except ValueError:
            continue
    return result
