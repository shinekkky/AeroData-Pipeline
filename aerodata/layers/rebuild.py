"""DWS / ADS 按日期全量重算的统一入口。

用途：

* 首次初始化后补算历史汇总
* 维度属性（机场名/航司名/区域）变化后刷新历史展示属性
* Schema 升级新增汇总列后回填历史分区

它不读取源端，也不推进水位；只从 DWD 重算 DWS/ADS。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Iterable

from ..config import PipelineConfig
from ..db.engine import Database
from ..dimensions import ensure_date_dimension
from .ads import rebuild_ads
from .dws import (
    rebuild_airline_daily,
    rebuild_airport_daily,
    rebuild_daily,
    rebuild_region_daily,
    rebuild_route_daily,
)


def rebuild_aggregates(
    db: Database,
    dates: Iterable[date],
    config: PipelineConfig,
    now: datetime | None = None,
) -> dict[str, int]:
    """重算指定日期的全部 DWS / ADS 表，返回各表写入行数。"""
    date_list = sorted(set(dates))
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
    """返回 DWD 中已有的全部业务日期（升序）。"""
    rows = db.fetch_all(
        "SELECT DISTINCT flight_date FROM dwd_flight "
        "WHERE flight_date IS NOT NULL ORDER BY flight_date"
    )
    result: list[date] = []
    for row in rows:
        raw = str(row["flight_date"])[:10]
        try:
            result.append(date.fromisoformat(raw))
        except ValueError:
            continue
    return result
