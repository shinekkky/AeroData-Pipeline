"""ADS 应用数据层。

DWS 是"主题汇总"，ADS 是"应用就绪"——同样的数字，换成看板能直接用的形状。

三张表分别对应三类看板上最常见的问题：

* ``ads_network_daily``      —— 全网今天怎么样？准点率、取消率、航线覆盖率
* ``ads_airline_daily``      —— 哪家航司在掉链子？延误分位（均值会被长尾航班带偏）
* ``ads_route_coverage_daily`` —— 哪些航线没数据？覆盖率是采集完整性的业务表达

关键口径：**航线覆盖率 = 当日有航班量的航线条数 / 航线维表总条数**。
分母用维表而不是"当日出现过的航线"，否则没被采到的航线会从分母里消失，
覆盖率永远接近 100%——那就不是覆盖率了。

同 DWS 一样，ADS 也**按日期从 DWD 全量重算**，保证重复跑结果不变。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any, Sequence

import pandas as pd

from ..db.engine import Database
from .rebuild_utils import delete_dates

NETWORK_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "flight_cnt",
    "on_time_cnt",
    "delayed_cnt",
    "early_cnt",
    "cancel_cnt",
    "unknown_cnt",
    "on_time_rate",
    "delay_rate",
    "cancel_rate",
    "avg_dep_delay_min",
    "p90_dep_delay_min",
    "airline_cnt",
    "airport_cnt",
    "route_cnt",
    "route_total_cnt",
    "route_coverage_rate",
    "anomaly_flight_cnt",
    "anomaly_rate",
    "updated_at",
)

AIRLINE_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "airline_id",
    "airline_name",
    "flight_cnt",
    "route_cnt",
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
    "dep_airport_cnt",
    "arr_airport_cnt",
    "updated_at",
)

ROUTE_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "route_id",
    "route_name",
    "dep_airport_code",
    "arr_airport_code",
    "is_international",
    "flight_cnt",
    "coverage_status",
    "on_time_cnt",
    "on_time_rate",
    "delay_cnt",
    "delay_rate",
    "early_cnt",
    "early_rate",
    "cancel_cnt",
    "cancel_rate",
    "avg_dep_delay_min",
    "avg_arr_delay_min",
    "updated_at",
)

REGION_FLOW_COLUMNS: tuple[str, ...] = (
    "stat_date",
    "dep_region_code",
    "dep_region_name",
    "arr_region_code",
    "arr_region_name",
    "flight_cnt",
    "on_time_cnt",
    "delayed_cnt",
    "early_cnt",
    "cancel_cnt",
    "on_time_rate",
    "delay_rate",
    "cancel_rate",
    "avg_dep_delay_min",
    "avg_arr_delay_min",
    "updated_at",
)

UNKNOWN_REGION: tuple[str, str] = ("OTH", "其他")

_FACT_COLUMNS = (
    "flight_date",
    "airline_id",
    "airline_name",
    "dep_airport_code",
    "arr_airport_code",
    "route_id",
    "dep_delay_min",
    "arr_delay_min",
    "delay_status",
    "has_anomaly",
)


def _date_clause(dates: Sequence[date]) -> tuple[str, list[Any]]:
    if not dates:
        return "", []
    placeholders = ", ".join("?" for _ in dates)
    return f" WHERE flight_date IN ({placeholders})", [d.isoformat() for d in dates]


def _load_facts(db: Database, dates: Sequence[date]) -> pd.DataFrame:
    """加载 DWD 事实，航司名取当前维度值（维度改名后重算可刷新）。

    只读取 ``date_valid=1`` 的记录——无效日期不进入 ADS 运营统计。
    """
    where, params = _date_clause(dates)
    select_parts: list[str] = []
    for column in _FACT_COLUMNS:
        if column == "airline_name":
            select_parts.append("COALESCE(al.airline_name, f.airline_name) AS airline_name")
        else:
            select_parts.append(f"f.{column}")
    valid_clause = " AND f.date_valid = 1" if where else " WHERE f.date_valid = 1"
    sql = (
        "SELECT " + ", ".join(select_parts) + " "
        "FROM dwd_flight f "
        "LEFT JOIN dim_airline al ON f.airline_id = al.airline_code"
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


def _pct(numerator: int, denominator: int) -> float | None:
    if not denominator:
        return None
    return round(100.0 * numerator / denominator, 2)


def _route_total(db: Database) -> int:
    """航线维表总条数——覆盖率的分母。"""
    return int(db.scalar("SELECT COUNT(*) AS c FROM dim_route") or 0)


def rebuild_ads(
    db: Database, dates: Sequence[date], now: datetime | None = None
) -> int:
    """重算指定日期的 ADS 宽表，返回写入行数。"""
    if not dates:
        return 0
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    df = _load_facts(db, dates)

    # 整个 ADS 重算放在一个事务里：直接调用 rebuild_ads 时，任一子表失败
    # 也不会留下“部分 ADS 已清空/更新”的状态。
    with db.transaction():
        written = 0
        written += _rebuild_network(db, df, dates, stamp)
        written += _rebuild_airline(db, df, dates, stamp)
        written += _rebuild_route_coverage(db, df, dates, stamp)
        written += _rebuild_region_flow(db, df, dates, stamp)
    return written


# ---------------------------------------------------------------------------
# 网络级日指标
# ---------------------------------------------------------------------------
def _rebuild_network(
    db: Database, df: pd.DataFrame, dates: Sequence[date], stamp: str
) -> int:
    if df.empty:
        with db.transaction():
            delete_dates(db, "ads_network_daily", dates)
        return 0
    route_total = _route_total(db)

    grouped = (
        df.groupby("flight_date", sort=True)
        .agg(
            flight_cnt=("flight_date", "size"),
            on_time_cnt=("delay_status", lambda s: int((s == "ON_TIME").sum())),
            delayed_cnt=("delay_status", lambda s: int((s == "DELAYED").sum())),
            early_cnt=("delay_status", lambda s: int((s == "EARLY").sum())),
            cancel_cnt=("delay_status", lambda s: int((s == "CANCELLED").sum())),
            unknown_cnt=("delay_status", lambda s: int((s == "UNKNOWN").sum())),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            p90_dep_delay_min=("dep_delay_min", lambda s: _quantile(s, 0.9)),
            airline_cnt=("airline_id", "nunique"),
            airport_cnt=("dep_airport_code", "nunique"),
            route_cnt=("route_id", lambda s: int(s[s.astype(str) != ""].nunique())),
            anomaly_flight_cnt=("has_anomaly", lambda s: int((s == 1).sum())),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in grouped.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                flight_cnt,
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                int(record["unknown_cnt"]),
                _pct(int(record["on_time_cnt"]), flight_cnt),
                _pct(int(record["delayed_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _round(record["p90_dep_delay_min"]),
                int(record["airline_cnt"]),
                int(record["airport_cnt"]),
                int(record["route_cnt"]),
                route_total,
                _pct(int(record["route_cnt"]), route_total),
                int(record["anomaly_flight_cnt"]),
                _pct(int(record["anomaly_flight_cnt"]), flight_cnt),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "ads_network_daily", dates)
        db.upsert("ads_network_daily", NETWORK_COLUMNS, values, key_columns=["stat_date"])
    return len(values)


# ---------------------------------------------------------------------------
# 航司级日指标
# ---------------------------------------------------------------------------
def _rebuild_airline(
    db: Database, df: pd.DataFrame, dates: Sequence[date], stamp: str
) -> int:
    if df.empty:
        with db.transaction():
            delete_dates(db, "ads_airline_daily", dates)
        return 0
    grouped = (
        df.groupby(["flight_date", "airline_id"], dropna=False, sort=True)
        .agg(
            airline_name=("airline_name", "first"),
            flight_cnt=("flight_date", "size"),
            route_cnt=("route_id", _nonempty_nunique),
            on_time_cnt=("delay_status", lambda s: int((s == "ON_TIME").sum())),
            delayed_cnt=("delay_status", lambda s: int((s == "DELAYED").sum())),
            early_cnt=("delay_status", lambda s: int((s == "EARLY").sum())),
            cancel_cnt=("delay_status", lambda s: int((s == "CANCELLED").sum())),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            p90_dep_delay_min=("dep_delay_min", lambda s: _quantile(s, 0.9)),
            max_dep_delay_min=("dep_delay_min", "max"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
            dep_airport_cnt=("dep_airport_code", _nonempty_nunique),
            arr_airport_cnt=("arr_airport_code", _nonempty_nunique),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in grouped.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                record["airline_id"] or "",
                record.get("airline_name") or "",
                flight_cnt,
                int(record["route_cnt"]),
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                _pct(int(record["on_time_cnt"]), flight_cnt),
                _pct(int(record["delayed_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _round(record["p90_dep_delay_min"]),
                int(record["max_dep_delay_min"]) if not pd.isna(record["max_dep_delay_min"]) else None,
                _round(record["avg_arr_delay_min"]),
                int(record["dep_airport_cnt"]),
                int(record["arr_airport_cnt"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "ads_airline_daily", dates)
        db.upsert(
            "ads_airline_daily",
            AIRLINE_COLUMNS,
            values,
            key_columns=["stat_date", "airline_id"],
        )
    return len(values)


# ---------------------------------------------------------------------------
# 航线覆盖日表
# ---------------------------------------------------------------------------
def _rebuild_route_coverage(
    db: Database, df: pd.DataFrame, dates: Sequence[date], stamp: str
) -> int:
    """按"航线维表 × 日期"铺开——没数据的航线也要有一行，标记为 UNCOVERED。

    这正是覆盖率的由来：如果只统计有数据的航线，没采到的航线根本不会出现，
    覆盖率就永远是 100%。同一张表同时承载航线运营指标（准点/延误/取消）。

    重算前先删除目标日期的旧行：航线维表删除/合并后，旧 ADS 航线行必须消失。
    """
    if not dates:
        return 0
    with db.transaction():
        delete_dates(db, "ads_route_coverage_daily", dates)
        route_rows = db.fetch_all("SELECT * FROM dim_route")
        if not route_rows:
            return 0

        covered: dict[tuple[str, str], dict[str, Any]] = {}
        if not df.empty:
            valid = df[df["route_id"].astype(str) != ""]
            if not valid.empty:
                grouped = (
                    valid.groupby(["flight_date", "route_id"], dropna=False, sort=True)
                    .agg(
                        flight_cnt=("flight_date", "size"),
                        on_time_cnt=("delay_status", lambda s: int((s == "ON_TIME").sum())),
                        delay_cnt=("delay_status", lambda s: int((s == "DELAYED").sum())),
                        early_cnt=("delay_status", lambda s: int((s == "EARLY").sum())),
                        cancel_cnt=("delay_status", lambda s: int((s == "CANCELLED").sum())),
                        avg_dep_delay_min=("dep_delay_min", "mean"),
                        avg_arr_delay_min=("arr_delay_min", "mean"),
                    )
                    .reset_index()
                )
                for record in grouped.to_dict("records"):
                    key = (str(record["flight_date"])[:10], str(record["route_id"]))
                    covered[key] = record

        route_by_id = {str(r["route_id"]): r for r in route_rows}
        date_texts = [d.isoformat() for d in dates]

        values: list[list[Any]] = []
        for stat_date in date_texts:
            for route_id, route in route_by_id.items():
                record = covered.get((stat_date, route_id))
                if record is None:
                    values.append(
                        [
                            stat_date,
                            route_id,
                            str(route.get("route_name") or ""),
                            str(route.get("dep_airport_code") or ""),
                            str(route.get("arr_airport_code") or ""),
                            int(route.get("is_international") or 0),
                            0,
                            "UNCOVERED",
                            0,
                            None,
                            0,
                            None,
                            0,
                            None,
                            0,
                            None,
                            None,
                            None,
                            stamp,
                        ]
                    )
                    continue

                flight_cnt = int(record["flight_cnt"])
                values.append(
                    [
                        stat_date,
                        route_id,
                        str(route.get("route_name") or ""),
                        str(route.get("dep_airport_code") or ""),
                        str(route.get("arr_airport_code") or ""),
                        int(route.get("is_international") or 0),
                        flight_cnt,
                        "COVERED" if flight_cnt > 0 else "UNCOVERED",
                        int(record["on_time_cnt"]),
                        _pct(int(record["on_time_cnt"]), flight_cnt),
                        int(record["delay_cnt"]),
                        _pct(int(record["delay_cnt"]), flight_cnt),
                        int(record["early_cnt"]),
                        _pct(int(record["early_cnt"]), flight_cnt),
                        int(record["cancel_cnt"]),
                        _pct(int(record["cancel_cnt"]), flight_cnt),
                        _round(record["avg_dep_delay_min"]),
                        _round(record["avg_arr_delay_min"]),
                        stamp,
                    ]
                )

        db.upsert(
            "ads_route_coverage_daily",
            ROUTE_COLUMNS,
            values,
            key_columns=["stat_date", "route_id"],
        )
        return len(values)


# ---------------------------------------------------------------------------
# 区域间交通流日表：日期 × 出发大区 × 到达大区（有向 OD）
# ---------------------------------------------------------------------------
def _rebuild_region_flow(
    db: Database, df: pd.DataFrame, dates: Sequence[date], stamp: str
) -> int:
    """按出发大区 → 到达大区铺开，支持区域间交通分析。

    这是 DWS 区域日汇总无法替代的口径：区域日汇总只回答"某区域有多少
    进出港"，不回答"从哪个区域飞到哪个区域"。A→B 与 B→A 是两行。
    """
    if not dates:
        return 0
    if df.empty:
        with db.transaction():
            delete_dates(db, "ads_region_flow_daily", dates)
        return 0
    valid = df[
        (df["dep_airport_code"].astype(str).str.strip() != "")
        & (df["arr_airport_code"].astype(str).str.strip() != "")
    ].copy()
    if valid.empty:
        with db.transaction():
            delete_dates(db, "ads_region_flow_daily", dates)
        return 0

    airports = _airport_meta(db)
    regions = _region_map(db)
    airport_region = {
        code: regions.get(str(meta.get("country_code") or ""), UNKNOWN_REGION)
        for code, meta in airports.items()
    }

    def _region_of(code: Any) -> tuple[str, str]:
        return airport_region.get(str(code), UNKNOWN_REGION)

    valid["dep_region_code"] = valid["dep_airport_code"].map(
        lambda code: _region_of(code)[0]
    )
    valid["dep_region_name"] = valid["dep_airport_code"].map(
        lambda code: _region_of(code)[1]
    )
    valid["arr_region_code"] = valid["arr_airport_code"].map(
        lambda code: _region_of(code)[0]
    )
    valid["arr_region_name"] = valid["arr_airport_code"].map(
        lambda code: _region_of(code)[1]
    )

    grouped = (
        valid.groupby(
            [
                "flight_date",
                "dep_region_code",
                "dep_region_name",
                "arr_region_code",
                "arr_region_name",
            ],
            sort=True,
        )
        .agg(
            flight_cnt=("flight_date", "size"),
            on_time_cnt=("delay_status", lambda s: int((s == "ON_TIME").sum())),
            delayed_cnt=("delay_status", lambda s: int((s == "DELAYED").sum())),
            early_cnt=("delay_status", lambda s: int((s == "EARLY").sum())),
            cancel_cnt=("delay_status", lambda s: int((s == "CANCELLED").sum())),
            avg_dep_delay_min=("dep_delay_min", "mean"),
            avg_arr_delay_min=("arr_delay_min", "mean"),
        )
        .reset_index()
    )

    values: list[list[Any]] = []
    for record in grouped.to_dict("records"):
        flight_cnt = int(record["flight_cnt"])
        values.append(
            [
                str(record["flight_date"])[:10],
                str(record["dep_region_code"]),
                str(record["dep_region_name"]),
                str(record["arr_region_code"]),
                str(record["arr_region_name"]),
                flight_cnt,
                int(record["on_time_cnt"]),
                int(record["delayed_cnt"]),
                int(record["early_cnt"]),
                int(record["cancel_cnt"]),
                _pct(int(record["on_time_cnt"]), flight_cnt),
                _pct(int(record["delayed_cnt"]), flight_cnt),
                _pct(int(record["cancel_cnt"]), flight_cnt),
                _round(record["avg_dep_delay_min"]),
                _round(record["avg_arr_delay_min"]),
                stamp,
            ]
        )

    with db.transaction():
        delete_dates(db, "ads_region_flow_daily", dates)
        db.upsert(
            "ads_region_flow_daily",
            REGION_FLOW_COLUMNS,
            values,
            key_columns=["stat_date", "dep_region_code", "arr_region_code"],
        )
    return len(values)


def _nonempty_nunique(series: pd.Series) -> int:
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


def _quantile(series: pd.Series, q: float) -> float | None:
    """分位数，忽略空值。"""
    clean = series.dropna()
    if clean.empty:
        return None
    return float(clean.quantile(q))
