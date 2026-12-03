"""统一指标目录。

指标口径不散落在 SQL、README 和看板代码里，而是作为一份可版本化的定义：

* ``METRIC_DEFINITIONS`` —— 代码里的唯一事实源（可 review、可测试）
* ``metric_catalog`` 表 —— 同步后的可查询副本（给 SQL / 看板 / 数据字典用）

每个指标都记录业务定义、公式、分子/分母、来源表、时间粒度、过滤条件、
空值处理与所属层。**公式必须能映射到实际 SQL/代码**，否则测试会失败。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Sequence

from ..db.engine import Database

#: ``metric_catalog`` 的写入列顺序
METRIC_CATALOG_COLUMNS: tuple[str, ...] = (
    "metric_id",
    "metric_name",
    "metric_description",
    "business_definition",
    "calculation_formula",
    "numerator",
    "denominator",
    "source_table",
    "time_granularity",
    "filter_conditions",
    "null_handling",
    "owner_layer",
    "metric_version",
    "updated_at",
)

#: 允许的所属层
OWNER_LAYERS = ("DWD", "DWS", "ADS", "DIM")


@dataclass(frozen=True)
class MetricDefinition:
    metric_id: str
    metric_name: str
    metric_description: str
    business_definition: str
    calculation_formula: str
    numerator: str
    denominator: str
    source_table: str
    time_granularity: str
    filter_conditions: str = ""
    null_handling: str = ""
    owner_layer: str = "DWD"
    metric_version: str = "v1"


METRIC_DEFINITIONS: tuple[MetricDefinition, ...] = (
    MetricDefinition(
        "M_FLIGHT_TOTAL_DWD",
        "航班总量（DWD）",
        "DWD 航班明细行数",
        "一个 flight_id 代表一个航班计划实例；同一计划时刻的多次观测只保留一行最新状态。",
        "COUNT(*) FROM dwd_flight",
        "COUNT(*)",
        "",
        "dwd_flight",
        "flight",
        "",
        "flight_id 非空且唯一",
        "DWD",
    ),
    MetricDefinition(
        "M_FLIGHT_TOTAL_DWS",
        "航班总量（DWS）",
        "按日期 × 航司 × 出发机场汇总后的航班量",
        "DWS 航班日汇总的 flight_cnt 之和；应与同日期 DWD 行数一致。",
        "SUM(flight_cnt) FROM dws_flight_daily WHERE stat_date = :date",
        "SUM(flight_cnt)",
        "",
        "dws_flight_daily",
        "day",
        "stat_date = :date",
        "flight_cnt 非负",
        "DWS",
    ),
    MetricDefinition(
        "M_FLIGHT_TOTAL_ADS",
        "航班总量（ADS）",
        "面向看板的全网日航班量",
        "ADS 网络日表的 flight_cnt；应与同日期 DWS 航班量之和一致。",
        "flight_cnt FROM ads_network_daily WHERE stat_date = :date",
        "flight_cnt",
        "",
        "ads_network_daily",
        "day",
        "stat_date = :date",
        "无数据日期不生成行",
        "ADS",
    ),
    MetricDefinition(
        "M_COMPLETED_FLIGHT",
        "完成航班量",
        "状态为已到达的航班班次",
        "以标准化状态 ARRIVED 为完成口径；仅表示已观测到到达，不等同于实际执飞班次。",
        "SUM(completed_cnt) FROM dws_flight_daily WHERE stat_date = :date",
        "COUNT(* WHERE flight_status = 'ARRIVED')",
        "flight_cnt",
        "dws_flight_daily",
        "day",
        "flight_status = 'ARRIVED'",
        "状态未知/计划/取消不计入完成",
        "DWS",
    ),
    MetricDefinition(
        "M_CANCELLED_FLIGHT",
        "取消航班量",
        "delay_status 为 CANCELLED 的航班班次",
        "取消是航班状态，不是延误；取消班次不参与延误均值计算。",
        "SUM(cancel_cnt) FROM dws_flight_daily WHERE stat_date = :date",
        "COUNT(* WHERE delay_status = 'CANCELLED')",
        "flight_cnt",
        "dws_flight_daily",
        "day",
        "delay_status = 'CANCELLED'",
        "取消班次的延误值为空",
        "DWS",
    ),
    MetricDefinition(
        "M_DELAYED_FLIGHT",
        "延误航班量",
        "delay_status 为 DELAYED 的航班班次",
        "以起飞延误是否达到 delay_threshold_min（默认 15 分钟）判定；到达延误单独使用 arr_delay_cnt。",
        "SUM(dep_delay_cnt) FROM dws_flight_daily WHERE stat_date = :date",
        "COUNT(* WHERE delay_status = 'DELAYED')",
        "flight_cnt",
        "dws_flight_daily",
        "day",
        "delay_status = 'DELAYED'",
        "无实际起飞时间的班次不计入延误",
        "DWS",
    ),
    MetricDefinition(
        "M_AVG_DEP_DELAY",
        "平均起飞延误",
        "非空起飞延误分钟的平均值",
        "在 DWD 明细上计算，分母只包含非空 dep_delay_min；取消/未起飞班次不进入分母。",
        "AVG(dep_delay_min) FROM dwd_flight WHERE dep_delay_min IS NOT NULL",
        "SUM(dep_delay_min)",
        "COUNT(dep_delay_min)",
        "dwd_flight",
        "flight",
        "dep_delay_min IS NOT NULL",
        "空值不参与平均",
        "DWD",
    ),
    MetricDefinition(
        "M_ON_TIME_RATE",
        "准点率",
        "准点班次占航班总量的比例",
        "准点 = delay_status ON_TIME；分母为该粒度全部 DWD 班次（含取消/未知）。",
        "SUM(on_time_cnt) / SUM(flight_cnt) * 100",
        "SUM(on_time_cnt)",
        "SUM(flight_cnt)",
        "dws_flight_daily",
        "day",
        "按目标日期/航司/机场粒度汇总",
        "分母为 0 时返回 NULL，不返回 0",
        "DWS",
    ),
    MetricDefinition(
        "M_DELAY_RATE",
        "延误率",
        "延误班次占航班总量的比例",
        "延误口径与 delay_status=DELAYED 一致；分母为全部班次。",
        "SUM(dep_delay_cnt) / SUM(flight_cnt) * 100",
        "SUM(dep_delay_cnt)",
        "SUM(flight_cnt)",
        "dws_flight_daily",
        "day",
        "按目标日期/航司/机场粒度汇总",
        "分母为 0 时返回 NULL",
        "DWS",
    ),
    MetricDefinition(
        "M_CANCEL_RATE",
        "取消率",
        "取消班次占航班总量的比例",
        "取消口径与 delay_status=CANCELLED 一致；分母为全部班次。",
        "SUM(cancel_cnt) / SUM(flight_cnt) * 100",
        "SUM(cancel_cnt)",
        "SUM(flight_cnt)",
        "dws_flight_daily",
        "day",
        "按目标日期/航司/机场粒度汇总",
        "分母为 0 时返回 NULL",
        "DWS",
    ),
    MetricDefinition(
        "M_COMPLETION_RATE",
        "完成率",
        "完成班次占航班总量的比例",
        "完成口径与 completed_cnt 一致（ARRIVED）；不等同于执飞率或客座率。",
        "SUM(completed_cnt) / SUM(flight_cnt) * 100",
        "SUM(completed_cnt)",
        "SUM(flight_cnt)",
        "dws_flight_daily",
        "day",
        "按目标日期/航司/机场粒度汇总",
        "分母为 0 时返回 NULL",
        "DWS",
    ),
    MetricDefinition(
        "M_ROUTE_COVERAGE_CNT",
        "航线覆盖数",
        "当日有航班量的航线条数",
        "按 route_id 去重；A→B 与 B→A 是两条不同航线。",
        "route_cnt FROM ads_network_daily WHERE stat_date = :date",
        "COUNT(DISTINCT route_id)",
        "",
        "ads_network_daily",
        "day",
        "route_id 非空",
        "无航班日期为 0",
        "ADS",
    ),
    MetricDefinition(
        "M_ROUTE_TOTAL_CNT",
        "航线维表总数",
        "航线覆盖率的分母",
        "来自 dim_route 的去重有向航线条数。",
        "COUNT(*) FROM dim_route",
        "COUNT(*)",
        "",
        "dim_route",
        "dimension",
        "",
        "维表无空 route_id",
        "DIM",
    ),
    MetricDefinition(
        "M_ROUTE_COVERAGE_RATE",
        "航线覆盖率",
        "有航班量的航线占维表总航线的比例",
        "分母使用航线维表总数，避免未采集航线从分母消失导致覆盖率恒为 100%。",
        "route_cnt / route_total_cnt * 100",
        "route_cnt",
        "route_total_cnt",
        "ads_network_daily",
        "day",
        "stat_date = :date",
        "分母为 0 时返回 NULL",
        "ADS",
    ),
    MetricDefinition(
        "M_AIRLINE_DEP_AIRPORT_CNT",
        "航司出发机场覆盖数",
        "某航司当日出发机场去重数",
        "按航司 × 日期粒度统计；到达机场覆盖单独看 arr_airport_cnt。",
        "dep_airport_cnt FROM dws_airline_daily WHERE stat_date = :date AND airline_id = :airline_id",
        "COUNT(DISTINCT dep_airport_code)",
        "",
        "dws_airline_daily",
        "day_airline",
        "airline_id 非空，dep_airport_code 非空",
        "空机场编码不计入",
        "DWS",
    ),
    MetricDefinition(
        "M_AIRLINE_ROUTE_CNT",
        "航司航线覆盖数",
        "某航司当日覆盖的去重航线条数",
        "按航司 × 日期粒度统计；A→B 与 B→A 分别计数。",
        "route_cnt FROM dws_airline_daily WHERE stat_date = :date AND airline_id = :airline_id",
        "COUNT(DISTINCT route_id)",
        "",
        "dws_airline_daily",
        "day_airline",
        "airline_id 非空，route_id 非空",
        "空航线条数不计入",
        "DWS",
    ),
    MetricDefinition(
        "M_AIRPORT_CONNECTIVITY",
        "机场连接度",
        "机场当日进出港涉及的去重航线条数",
        "航线按有向 route_id 去重；这是连接规模，不是航班量。",
        "route_cnt FROM dws_airport_daily WHERE stat_date = :date AND airport_code = :airport_code",
        "COUNT(DISTINCT route_id)",
        "",
        "dws_airport_daily",
        "day_airport",
        "airport_code 非空",
        "空航线条数不计入",
        "DWS",
    ),
    MetricDefinition(
        "M_AIRPORT_DEP_DELAY_RATE",
        "机场出港延误率",
        "机场出港延误班次占出港班次的比例",
        "分子/分母只取出港侧，不能与进港延误率混算。",
        "dep_delayed_cnt / dep_flight_cnt * 100",
        "dep_delayed_cnt",
        "dep_flight_cnt",
        "dws_airport_daily",
        "day_airport",
        "side = 'DEP'",
        "分母为 0 时返回 NULL",
        "DWS",
    ),
    MetricDefinition(
        "M_AIRPORT_ARR_DELAY_RATE",
        "机场进港延误率",
        "机场进港延误班次占进港班次的比例",
        "分子/分母只取进港侧；一班航班在出发和到达机场各计一次。",
        "arr_delayed_cnt / arr_flight_cnt * 100",
        "arr_delayed_cnt",
        "arr_flight_cnt",
        "dws_airport_daily",
        "day_airport",
        "side = 'ARR'",
        "分母为 0 时返回 NULL",
        "DWS",
    ),
    MetricDefinition(
        "M_REGION_FLOW_CNT",
        "区域间航班量",
        "出发大区 → 到达大区的有向航班量",
        "A→B 与 B→A 是两行；跨区域航班在出发区域和到达区域各体现一次，但 OD 行只计一次。",
        "SUM(flight_cnt) FROM ads_region_flow_daily WHERE stat_date = :date",
        "COUNT(*)",
        "",
        "ads_region_flow_daily",
        "day_region_od",
        "dep_region_code 与 arr_region_code 非空",
        "机场映射不到区域时落 OTH/其他",
        "ADS",
    ),
    MetricDefinition(
        "M_ANOMALY_FLIGHT_RATE",
        "异常航班占比",
        "命中至少一条质量规则的航班占全网航班量的比例",
        "has_anomaly=1 表示至少命中一条规则，不代表一定不可入仓。",
        "anomaly_flight_cnt / flight_cnt * 100",
        "anomaly_flight_cnt",
        "flight_cnt",
        "ads_network_daily",
        "day",
        "stat_date = :date",
        "分母为 0 时返回 NULL",
        "ADS",
    ),
)


def sync_metric_catalog(db: Database, now: datetime | None = None) -> int:
    """把代码里的指标定义同步到 ``metric_catalog`` 表，返回写入条数。"""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    rows: list[list[Any]] = []
    for metric in METRIC_DEFINITIONS:
        rows.append(
            [
                metric.metric_id,
                metric.metric_name,
                metric.metric_description,
                metric.business_definition,
                metric.calculation_formula,
                metric.numerator,
                metric.denominator,
                metric.source_table,
                metric.time_granularity,
                metric.filter_conditions,
                metric.null_handling,
                metric.owner_layer,
                metric.metric_version,
                stamp,
            ]
        )
    return db.upsert(
        "metric_catalog",
        METRIC_CATALOG_COLUMNS,
        rows,
        key_columns=["metric_id"],
    )


def load_metric_catalog(
    db: Database, owner_layer: str | None = None
) -> list[dict[str, Any]]:
    sql = "SELECT * FROM metric_catalog"
    params: list[Any] = []
    if owner_layer:
        sql += " WHERE owner_layer = ?"
        params.append(owner_layer)
    sql += " ORDER BY metric_id"
    return db.fetch_all(sql, params)


def get_metric(metric_id: str) -> MetricDefinition:
    for metric in METRIC_DEFINITIONS:
        if metric.metric_id == metric_id:
            return metric
    raise KeyError(f"未登记的指标：{metric_id}")


def metrics_by_layer() -> dict[str, list[MetricDefinition]]:
    grouped: dict[str, list[MetricDefinition]] = {}
    for metric in METRIC_DEFINITIONS:
        grouped.setdefault(metric.owner_layer, []).append(metric)
    return grouped


def metric_ids() -> Sequence[str]:
    return [metric.metric_id for metric in METRIC_DEFINITIONS]
