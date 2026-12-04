"""DWS 主题汇总层。

五个汇总主题：

* ``dws_flight_daily``  —— 日期 × 航空公司 × 出发机场：航班量、准点率、延误均值
* ``dws_route_daily``   —— 日期 × 航线：航线级平均延误
* ``dws_airline_daily`` —— 日期 × 航空公司：供给规模、航线/机场覆盖、准点表现
* ``dws_airport_daily`` —— 日期 × 机场：进出港航班量、航司与航线连接数
* ``dws_region_daily``  —— 日期 × 大区：区域航班供给与连接规模

汇总口径的关键设计：**汇总不是从"本批次"算的，而是从 DWD 全量按日期重算**。
这样同一批数据跑第二遍，结果完全一样（幂等），也不会因为增量批次只覆盖部分
数据而把历史指标算错。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

import pandas as pd

from ..db.engine import Database
from .rebuild_utils import delete_dates

DAILY_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "airline_id",
    "airline_name",
    "dep_airport_code",
    "dep_airport_name",
    "flight_cnt",
    "dep_delay_cnt",
    "arr_delay_cnt",
    "early_cnt",
    "cancel_cnt",
    "on_time_cnt",
    "completed_cnt",
    "on_time_rate",
    "delay_rate",
    "completion_rate",
    "cancel_rate",
    "avg_dep_delay_min",
    "max_dep_delay_min",
    "avg_arr_delay_min",
    "max_arr_delay_min",
    "avg_flight_duration_min",
    "updated_at",
)

ROUTE_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "route_id",
    "route_name",
    "dep_airport_code",
    "arr_airport_code",
    "flight_cnt",
    "delay_cnt",
    "on_time_cnt",
    "early_cnt",
    "cancel_cnt",
    "completed_cnt",
    "on_time_rate",
    "delay_rate",
    "early_rate",
    "cancel_rate",
    "completion_rate",
    "avg_dep_delay_min",
    "max_dep_delay_min",
    "avg_arr_delay_min",
    "avg_flight_duration_min",
    "updated_at",
)

AIRLINE_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "airline_id",
    "airline_name",
    "flight_cnt",
    "route_cnt",
    "dep_airport_cnt",
    "arr_airport_cnt",
    "on_time_cnt",
    "delayed_cnt",
    "early_cnt",
    "cancel_cnt",
    "on_time_rate",
    "delay_rate",
    "cancel_rate",
    "avg_dep_delay_min",
    "p90_dep_delay_min",
    "max_dep_delay_min",
    "avg_arr_delay_min",
    "updated_at",
)

AIRPORT_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "airport_code",
    "airport_name",
    "city",
    "country",
    "region_code",
    "region_name",
    "dep_flight_cnt",
    "arr_flight_cnt",
    "total_flight_cnt",
    "airline_cnt",
    "route_cnt",
    "on_time_cnt",
    "delayed_cnt",
    "cancel_cnt",
    "dep_on_time_cnt",
    "dep_delayed_cnt",
    "dep_cancel_cnt",
    "arr_on_time_cnt",
    "arr_delayed_cnt",
    "arr_cancel_cnt",
    "on_time_rate",
    "delay_rate",
    "dep_on_time_rate",
    "dep_delay_rate",
    "arr_on_time_rate",
    "arr_delay_rate",
    "avg_dep_delay_min",
    "avg_arr_delay_min",
    "updated_at",
)

REGION_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "region_code",
    "region_name",
    "dep_flight_cnt",
    "arr_flight_cnt",
    "route_cnt",
    "airline_cnt",
    "airport_cnt",
    "on_time_cnt",
    "delayed_cnt",
    "cancel_cnt",
    "on_time_rate",
    "delay_rate",
    "cancel_rate",
    "avg_dep_delay_min",
    "avg_arr_delay_min",
    "updated_at",
)

#: 国家不在 dim_region 时的兜底大区
UNKNOWN_REGION: tuple[str, str] = ("OTH", "其他")

_FACT_COLUMNS = (
    "flight_date",
    "airline_id",
    "airline_name",
    "dep_airport_code",
    "dep_airport_name",
    "arr_airport_code",
    "route_id",
    "route_name",
    "dep_delay_min",
    "arr_delay_min",
    "delay_status",
    "flight_status",
    "flight_duration_min",
)


def _date_clause(dates: Sequence[date]) -> tuple[str, list[Any]]:
    if not dates:
        return "", []
    placeholders = ", ".join("?" for _ in dates)
    return f" WHERE flight_date IN ({placeholders})", [d.isoformat() for d in dates]


def _load_facts(db: Database, dates: Sequence[date]) -> pd.DataFrame:
    """加载 DWD 事实，并关联当前维度属性。

    只读取 ``date_valid=1`` 的记录——无效日期（占位日期 / 超范围日期）
    不进入运营统计。名称类属性（航司名、出发机场名、航线名）从维度表
    读取当前值，维度改名后重算可刷新历史展示属性；维度表为空/未映射时
    回退到 DWD 里保存的标准化值。
    """
    where, params = _date_clause(dates)
    select_parts: list[str] = []
    for column in _FACT_COLUMNS:
        if column == "route_name":
            continue
        if column == "airline_name":
            select_parts.append("COALESCE(al.airline_name, f.airline_name) AS airline_name")
        elif column == "dep_airport_name":
            select_parts.append(
                "COALESCE(dp.airport_name, f.dep_airport_name) AS dep_airport_name"
            )
        else:
            select_parts.append(f"f.{column}")
    select_parts.append("COALESCE(r.route_name, '') AS route_name")
    valid_clause = " AND f.date_valid = 1" if where else " WHERE f.date_valid = 1"
    sql = (
        "SELECT " + ", ".join(select_parts) + " "
        "FROM dwd_flight f "
        "LEFT JOIN dim_route r ON f.route_id = r.route_id "
        "LEFT JOIN dim_airline al ON f.airline_id = al.airline_code "
        "LEFT JOIN dim_airport dp ON f.dep_airport_code = dp.airport_code"
        f"{where}{valid_clause}"
    )
    rows = db.fetch_all(sql, params)
    if not rows:
        return pd.DataFrame(columns=list(_FACT_COLUMNS))
    return pd.DataFrame(rows)


def _round(value: Any) -> float | None:
    if value is None or pd.isna(value):
        return None
    return round(float(value), 2)


def _as_int(value: Any) -> int | None:
    if value is None or pd.isna(value):
        return None
    return int(value)


def rebuild_daily(
    db: Database,
    dates: Sequence[date],
    now: datetime | None = None,
    delay_threshold_min: int = 15,
) -> int:
    """重算指定日期的日汇总，返回写入行数。"""
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_flight_daily", dates)
        return 0

    df["is_dep_delay"] = (df["delay_status"] == "DELAYED").astype(int)
    df["is_arr_delay"] = (df["arr_delay_min"].notna() & (df["arr_delay_min"] >= delay_threshold_min)).astype(int)
    df["is_early"] = (df["delay_status"] == "EARLY").astype(int)
    df["is_cancel"] = (df["delay_status"] == "CANCELLED").astype(int)
    df["is_on_time"] = (df["delay_status"] == "ON_TIME").astype(int)

    agg = (
        df.groupby(["flight_date", "airline_id", "dep_airport_code"], dropna=False, sort=True)
        .agg(
            airline_name=("airline_name", "first"),
            dep_airport_name=("dep_airport_name", "first"),
            flight_cnt=("flight_date", "size"),
            dep_delay_cnt=("is_dep_delay", "sum"),
            arr_delay_cnt=("is_arr_delay", "sum"),
            early_cnt=("is_early", "sum"),
            cancel_cnt=("is_cancel", "sum"),
            on_time_cnt=("is_on_time", "sum"),
            completed_cnt=("flight_status", lambda s: int((s == "ARRIVED").sum())),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            max_dep_delay_min=("dep_delay_min", "max"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
            max_arr_delay_min=("arr_delay_min", "max"),
            avg_flight_duration_min=("flight_duration_min", "mean"),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in agg.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        on_time_rate = round(100.0 * record["on_time_cnt"] / flight_cnt, 2) if flight_cnt else None
        values.append(
            [
                str(record["flight_date"])[:10],
                record["airline_id"] or "",
                record.get("airline_name") or "",
                record["dep_airport_code"] or "",
                record.get("dep_airport_name") or "",
                flight_cnt,
                int(record["dep_delay_cnt"]),
                int(record["arr_delay_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                int(record["on_time_cnt"]),
                int(record["completed_cnt"]),
                on_time_rate,
                _pct(int(record["dep_delay_cnt"]), flight_cnt),
                _pct(int(record["completed_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _as_int(record["max_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                _as_int(record["max_arr_delay_min"]),
                _round(record["avg_flight_duration_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "dws_flight_daily", dates)
        db.upsert(
            "dws_flight_daily",
            DAILY_COLUMNS,
            values,
            key_columns=["stat_date", "airline_id", "dep_airport_code"],
        )
    return len(values)


def rebuild_route_daily(db: Database, dates: Sequence[date], now: datetime | None = None) -> int:
    """重算指定日期的航线汇总，返回写入行数。"""
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_route_daily", dates)
        return 0

    df = df[df["route_id"].astype(str) != ""]
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_route_daily", dates)
        return 0

    df["is_delay"] = (df["delay_status"] == "DELAYED").astype(int)
    df["is_on_time"] = (df["delay_status"] == "ON_TIME").astype(int)
    df["is_early"] = (df["delay_status"] == "EARLY").astype(int)
    df["is_cancel"] = (df["delay_status"] == "CANCELLED").astype(int)

    agg = (
        df.groupby(["flight_date", "route_id"], dropna=False, sort=True)
        .agg(
            route_name=("route_name", "first"),
            dep_airport_code=("dep_airport_code", "first"),
            arr_airport_code=("arr_airport_code", "first"),
            flight_cnt=("flight_date", "size"),
            delay_cnt=("is_delay", "sum"),
            on_time_cnt=("is_on_time", "sum"),
            early_cnt=("is_early", "sum"),
            cancel_cnt=("is_cancel", "sum"),
            completed_cnt=("flight_status", lambda s: int((s == "ARRIVED").sum())),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            max_dep_delay_min=("dep_delay_min", "max"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
            avg_flight_duration_min=("flight_duration_min", "mean"),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in agg.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        on_time_rate = round(100.0 * record["on_time_cnt"] / flight_cnt, 2) if flight_cnt else None
        values.append(
            [
                str(record["flight_date"])[:10],
                record["route_id"],
                record.get("route_name") or "",
                record.get("dep_airport_code") or "",
                record.get("arr_airport_code") or "",
                flight_cnt,
                int(record["delay_cnt"]),
                int(record["on_time_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                int(record["completed_cnt"]),
                on_time_rate,
                _pct(int(record["delay_cnt"]), flight_cnt),
                _pct(int(record["early_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _pct(int(record["completed_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _as_int(record["max_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                _round(record["avg_flight_duration_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "dws_route_daily", dates)
        db.upsert("dws_route_daily", ROUTE_COLUMNS, values, key_columns=["stat_date", "route_id"])
    return len(values)


# ---------------------------------------------------------------------------
# 航司主题：日期 × 航司
# ---------------------------------------------------------------------------
def rebuild_airline_daily(
    db: Database,
    dates: Sequence[date],
    now: datetime | None = None,
    delay_threshold_min: int = 15,
) -> int:
    """重算日期 × 航司的供给与准点指标。"""
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_airline_daily", dates)
        return 0

    df["is_on_time"] = (df["delay_status"] == "ON_TIME").astype(int)
    df["is_delayed"] = (df["delay_status"] == "DELAYED").astype(int)
    df["is_early"] = (df["delay_status"] == "EARLY").astype(int)
    df["is_cancel"] = (df["delay_status"] == "CANCELLED").astype(int)

    agg = (
        df.groupby(["flight_date", "airline_id"], dropna=False, sort=True)
        .agg(
            airline_name=("airline_name", "first"),
            flight_cnt=("flight_date", "size"),
            route_cnt=("route_id", _nonempty_nunique),
            dep_airport_cnt=("dep_airport_code", _nonempty_nunique),
            arr_airport_cnt=("arr_airport_code", _nonempty_nunique),
            on_time_cnt=("is_on_time", "sum"),
            delayed_cnt=("is_delayed", "sum"),
            early_cnt=("is_early", "sum"),
            cancel_cnt=("is_cancel", "sum"),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            p90_dep_delay_min=("dep_delay_min", lambda s: _quantile(s, 0.9)),
            max_dep_delay_min=("dep_delay_min", "max"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in agg.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                record["airline_id"] or "",
                record.get("airline_name") or "",
                flight_cnt,
                int(record["route_cnt"]),
                int(record["dep_airport_cnt"]),
                int(record["arr_airport_cnt"]),
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                _pct(int(record["on_time_cnt"]), flight_cnt),
                _pct(int(record["delayed_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _round(record["p90_dep_delay_min"]),
                _as_int(record["max_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "dws_airline_daily", dates)
        db.upsert(
            "dws_airline_daily", AIRLINE_COLUMNS, values, key_columns=["stat_date", "airline_id"]
        )
    return len(values)


# ---------------------------------------------------------------------------
# 机场主题：日期 × 机场（进出港两侧合并）
# ---------------------------------------------------------------------------
def rebuild_airport_daily(
    db: Database,
    dates: Sequence[date],
    now: datetime | None = None,
    delay_threshold_min: int = 15,
) -> int:
    """重算日期 × 机场的进出港规模与连接数。

    一班航班同时计入出发机场的 ``dep_flight_cnt`` 和到达机场的
    ``arr_flight_cnt``，因此 ``total_flight_cnt`` 是「进出港合计」，
    不等于全网航班量；航司/航线数按两侧合并去重。
    """
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_airport_daily", dates)
        return 0

    dep = df[
        ["flight_date", "dep_airport_code", "airline_id", "route_id", "delay_status", "dep_delay_min"]
    ].copy()
    dep.columns = ["flight_date", "airport_code", "airline_id", "route_id", "delay_status", "dep_delay_min"]
    dep["arr_delay_min"] = float("nan")
    dep["side"] = "DEP"

    arr = df[
        ["flight_date", "arr_airport_code", "airline_id", "route_id", "delay_status", "arr_delay_min"]
    ].copy()
    arr.columns = ["flight_date", "airport_code", "airline_id", "route_id", "delay_status", "arr_delay_min"]
    arr["dep_delay_min"] = float("nan")
    arr["side"] = "ARR"

    long = pd.concat([dep, arr], ignore_index=True)
    long = long[long["airport_code"].notna() & (long["airport_code"].astype(str).str.strip() != "")]
    if long.empty:
        with db.transaction():
            delete_dates(db, "dws_airport_daily", dates)
        return 0

    long["is_on_time"] = (long["delay_status"] == "ON_TIME").astype(int)
    long["is_delayed"] = (long["delay_status"] == "DELAYED").astype(int)
    long["is_cancel"] = (long["delay_status"] == "CANCELLED").astype(int)
    # 到达侧的准点/延误按 arr_delay_min 判定，而不是复用起飞 delay_status；
    # 起飞侧沿用 delay_status（它本身就是按起飞延误分类的）。
    long["arr_is_delay"] = (
        long["arr_delay_min"].notna() & (long["arr_delay_min"] >= delay_threshold_min)
    ).astype(int)
    long["arr_is_on_time"] = (
        long["arr_delay_min"].notna() & (long["arr_delay_min"] < delay_threshold_min)
    ).astype(int)
    long["dep_on_time"] = ((long["side"] == "DEP") & (long["is_on_time"] == 1)).astype(int)
    long["dep_delayed"] = ((long["side"] == "DEP") & (long["is_delayed"] == 1)).astype(int)
    long["dep_cancel"] = ((long["side"] == "DEP") & (long["is_cancel"] == 1)).astype(int)
    long["arr_on_time"] = ((long["side"] == "ARR") & (long["arr_is_on_time"] == 1)).astype(int)
    long["arr_delayed"] = ((long["side"] == "ARR") & (long["arr_is_delay"] == 1)).astype(int)
    long["arr_cancel"] = ((long["side"] == "ARR") & (long["is_cancel"] == 1)).astype(int)

    agg = (
        long.groupby(["flight_date", "airport_code"], dropna=False, sort=True)
        .agg(
            dep_flight_cnt=("side", lambda s: int((s == "DEP").sum())),
            arr_flight_cnt=("side", lambda s: int((s == "ARR").sum())),
            total_flight_cnt=("side", "size"),
            airline_cnt=("airline_id", _nonempty_nunique),
            route_cnt=("route_id", _nonempty_nunique),
            on_time_cnt=("is_on_time", "sum"),
            delayed_cnt=("is_delayed", "sum"),
            cancel_cnt=("is_cancel", "sum"),
            dep_on_time_cnt=("dep_on_time", "sum"),
            dep_delayed_cnt=("dep_delayed", "sum"),
            dep_cancel_cnt=("dep_cancel", "sum"),
            arr_on_time_cnt=("arr_on_time", "sum"),
            arr_delayed_cnt=("arr_delayed", "sum"),
            arr_cancel_cnt=("arr_cancel", "sum"),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
        )
        .reset_index()
    )

    airports = _airport_meta(db)
    regions = _region_map(db)
    values: list[list[Any]] = []
    for record in agg.to_dict("records"):
        code = str(record["airport_code"])
        meta = airports.get(code, {})
        country_code = str(meta.get("country_code") or "")
        region_code, region_name = regions.get(country_code, UNKNOWN_REGION)
        total = int(record["total_flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                code,
                str(meta.get("airport_name") or ""),
                str(meta.get("city") or ""),
                str(meta.get("country") or ""),
                region_code,
                region_name,
                int(record["dep_flight_cnt"]),
                int(record["arr_flight_cnt"]),
                total,
                int(record["airline_cnt"]),
                int(record["route_cnt"]),
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["cancel_cnt"]),
                int(record["dep_on_time_cnt"]),
                int(record["dep_delayed_cnt"]),
                int(record["dep_cancel_cnt"]),
                int(record["arr_on_time_cnt"]),
                int(record["arr_delayed_cnt"]),
                int(record["arr_cancel_cnt"]),
                _pct(int(record["on_time_cnt"]), total),
                _pct(int(record["delayed_cnt"]), total),
                _pct(int(record["dep_on_time_cnt"]), int(record["dep_flight_cnt"])),
                _pct(int(record["dep_delayed_cnt"]), int(record["dep_flight_cnt"])),
                _pct(int(record["arr_on_time_cnt"]), int(record["arr_flight_cnt"])),
                _pct(int(record["arr_delayed_cnt"]), int(record["arr_flight_cnt"])),
                _round(record["avg_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "dws_airport_daily", dates)
        db.upsert(
            "dws_airport_daily", AIRPORT_COLUMNS, values, key_columns=["stat_date", "airport_code"]
        )
    return len(values)


# ---------------------------------------------------------------------------
# 区域主题：日期 × 大区
# ---------------------------------------------------------------------------
def rebuild_region_daily(
    db: Database,
    dates: Sequence[date],
    now: datetime | None = None,
    delay_threshold_min: int = 15,
) -> int:
    """重算日期 × 大区的航班供给与连接规模。

    区域归属链路：``机场编码 → dim_airport.country_code → dim_region``。
    映射不到的国家统一落到 ``OTH/其他``，不静默丢弃。
    """
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)
    if df.empty:
        with db.transaction():
            delete_dates(db, "dws_region_daily", dates)
        return 0

    airports = _airport_meta(db)
    regions = _region_map(db)
    airport_region = {
        code: regions.get(str(meta.get("country_code") or ""), UNKNOWN_REGION)
        for code, meta in airports.items()
    }

    dep = df[
        ["flight_date", "dep_airport_code", "airline_id", "route_id", "delay_status", "dep_delay_min"]
    ].copy()
    dep.columns = ["flight_date", "airport_code", "airline_id", "route_id", "delay_status", "dep_delay_min"]
    dep["arr_delay_min"] = float("nan")
    dep["side"] = "DEP"

    arr = df[
        ["flight_date", "arr_airport_code", "airline_id", "route_id", "delay_status", "arr_delay_min"]
    ].copy()
    arr.columns = ["flight_date", "airport_code", "airline_id", "route_id", "delay_status", "arr_delay_min"]
    arr["dep_delay_min"] = float("nan")
    arr["side"] = "ARR"

    long = pd.concat([dep, arr], ignore_index=True)
    long = long[long["airport_code"].notna() & (long["airport_code"].astype(str).str.strip() != "")]
    if long.empty:
        with db.transaction():
            delete_dates(db, "dws_region_daily", dates)
        return 0

    long["region_code"] = long["airport_code"].map(
        lambda code: airport_region.get(str(code), UNKNOWN_REGION)[0]
    )
    long["region_name"] = long["airport_code"].map(
        lambda code: airport_region.get(str(code), UNKNOWN_REGION)[1]
    )
    long["is_on_time"] = (long["delay_status"] == "ON_TIME").astype(int)
    long["is_delayed"] = (long["delay_status"] == "DELAYED").astype(int)
    long["is_cancel"] = (long["delay_status"] == "CANCELLED").astype(int)

    agg = (
        long.groupby(["flight_date", "region_code", "region_name"], dropna=False, sort=True)
        .agg(
            dep_flight_cnt=("side", lambda s: int((s == "DEP").sum())),
            arr_flight_cnt=("side", lambda s: int((s == "ARR").sum())),
            route_cnt=("route_id", _nonempty_nunique),
            airline_cnt=("airline_id", _nonempty_nunique),
            airport_cnt=("airport_code", _nonempty_nunique),
            on_time_cnt=("is_on_time", "sum"),
            delayed_cnt=("is_delayed", "sum"),
            cancel_cnt=("is_cancel", "sum"),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in agg.to_dict("records"):
        total = int(record["dep_flight_cnt"]) + int(record["arr_flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                str(record["region_code"]),
                str(record["region_name"]),
                int(record["dep_flight_cnt"]),
                int(record["arr_flight_cnt"]),
                int(record["route_cnt"]),
                int(record["airline_cnt"]),
                int(record["airport_cnt"]),
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["cancel_cnt"]),
                _pct(int(record["on_time_cnt"]), total),
                _pct(int(record["delayed_cnt"]), total),
                _pct(int(record["cancel_cnt"]), total),
                _round(record["avg_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "dws_region_daily", dates)
        db.upsert(
            "dws_region_daily",
            REGION_COLUMNS,
            values,
            key_columns=["stat_date", "region_code"],
        )
    return len(values)


# ---------------------------------------------------------------------------
# 共享辅助
# ---------------------------------------------------------------------------
def _pct(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(100.0 * numerator / denominator, 2)


def _quantile(series: pd.Series, q: float) -> float | None:
    clean = series.dropna()
    if clean.empty:
        return None
    return round(float(clean.quantile(q)), 2)


def _nonempty_nunique(series: pd.Series) -> int:
    """去重计数，忽略空字符串/空值。"""
    valid = series[series.notna() & (series.astype(str).str.strip() != "")]
    return int(valid.nunique())


def _airport_meta(db: Database) -> dict[str, dict[str, Any]]:
    return {
        str(row["airport_code"]): row for row in db.fetch_all("SELECT * FROM dim_airport")
    }


def _region_map(db: Database) -> dict[str, tuple[str, str]]:
    return {
        str(row["country_code"]): (str(row["region_code"]), str(row["region_name"]))
        for row in db.fetch_all("SELECT * FROM dim_region")
    }
