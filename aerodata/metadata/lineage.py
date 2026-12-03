"""数据血缘。

血缘要回答的问题只有一个：**这个数字是哪来的，改了会影响谁**。

本项目实现的是**表级血缘**（上下游表 + 加工方式），不是字段级。
表级血缘的收益最大、成本最低：一张 ADS 表挂了，能立刻定位到
它依赖的 DWD/DWS 表，再往上是 ODS 和维表。

血缘关系声明在代码里（:data:`LINEAGE_EDGES`）——它是"设计事实"，
写死比让人在数据库里手填更可靠，也不会和实际流水线脱节。
但它会**同步到** ``meta_lineage`` 表，因此可以被 SQL 查询、被看板读取。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable

from ..db.engine import Database

#: 层级
LAYER_DIM = "DIM"
LAYER_ODS = "ODS"
LAYER_DWD = "DWD"
LAYER_DWS = "DWS"
LAYER_ADS = "ADS"
LAYER_DQ = "DQ"
LAYER_META = "META"


@dataclass(frozen=True)
class LineageEdge:
    """一条血缘边：上游表 → 下游表。"""

    upstream: str
    downstream: str
    layer_from: str
    layer_to: str
    transform_type: str
    description: str = ""

    def as_row(self, stamp: str) -> list[Any]:
        return [
            self.upstream,
            self.downstream,
            self.layer_from,
            self.layer_to,
            self.transform_type,
            self.description[:255],
            stamp,
            stamp,
        ]


#: 血缘边定义（代码即事实源）
LINEAGE_EDGES: tuple[LineageEdge, ...] = (
    # 采集入口
    LineageEdge(
        "upstream_flight_table", "ods_flight", LAYER_ODS, LAYER_ODS, "ingest",
        "上游写入的原始航班表 → ODS 原样落地",
    ),
    LineageEdge(
        "csv_export", "ods_flight", LAYER_ODS, LAYER_ODS, "ingest",
        "上游导出的 CSV/JSON → ODS 原样落地",
    ),
    LineageEdge(
        "simulator", "ods_flight", LAYER_ODS, LAYER_ODS, "ingest",
        "仿真源 → ODS 原样落地",
    ),
    # 维度 → ODS（ODS 落地时不做维表关联，这里登记为参考关系）
    LineageEdge(
        "dim_airport", "dwd_flight", LAYER_DIM, LAYER_DWD, "clean",
        "机场维表 → DWD 机场编码与国家推导",
    ),
    LineageEdge(
        "dim_airline", "dwd_flight", LAYER_DIM, LAYER_DWD, "clean",
        "航司维表 → DWD 航空公司编码",
    ),
    LineageEdge(
        "dim_route", "dwd_flight", LAYER_DIM, LAYER_DWD, "clean",
        "航线维表 → DWD 航线主键",
    ),
    # ODS → DWD
    LineageEdge(
        "ods_flight", "dwd_flight", LAYER_ODS, LAYER_DWD, "clean",
        "字段标准化、时间解析、维表关联、延误计算",
    ),
    # DWD → DWS
    LineageEdge(
        "dwd_flight", "dws_flight_daily", LAYER_DWD, LAYER_DWS, "aggregate",
        "日期 × 航司 × 出发机场的航班量与延误指标",
    ),
    LineageEdge(
        "dwd_flight", "dws_route_daily", LAYER_DWD, LAYER_DWS, "aggregate",
        "日期 × 航线的航班量与平均延误",
    ),
    LineageEdge(
        "dwd_flight", "dws_airline_daily", LAYER_DWD, LAYER_DWS, "aggregate",
        "日期 × 航司的供给规模、航线/机场覆盖与准点表现",
    ),
    LineageEdge(
        "dwd_flight", "dws_airport_daily", LAYER_DWD, LAYER_DWS, "aggregate",
        "日期 × 机场的进出港航班量与连接数",
    ),
    LineageEdge(
        "dwd_flight", "dws_region_daily", LAYER_DWD, LAYER_DWS, "aggregate",
        "日期 × 大区的航班供给与连接规模",
    ),
    LineageEdge(
        "dim_airport", "dws_airport_daily", LAYER_DIM, LAYER_DWS, "enrich",
        "机场名称、城市、国家与区域归属",
    ),
    LineageEdge(
        "dim_region", "dws_airport_daily", LAYER_DIM, LAYER_DWS, "enrich",
        "国家 → 大区映射",
    ),
    LineageEdge(
        "dim_airport", "dws_region_daily", LAYER_DIM, LAYER_DWS, "enrich",
        "机场国家编码，用于归属大区",
    ),
    LineageEdge(
        "dim_region", "dws_region_daily", LAYER_DIM, LAYER_DWS, "enrich",
        "国家 → 大区映射",
    ),
    # DWD/DWS → ADS
    LineageEdge(
        "dwd_flight", "ads_network_daily", LAYER_DWD, LAYER_ADS, "expose",
        "全网日指标：准点率、取消率、航线覆盖率",
    ),
    LineageEdge(
        "dwd_flight", "ads_airline_daily", LAYER_DWD, LAYER_ADS, "expose",
        "航司日指标：准点率、延误分位",
    ),
    LineageEdge(
        "dwd_flight", "ads_route_coverage_daily", LAYER_DWD, LAYER_ADS, "expose",
        "航线覆盖与运营日表：覆盖状态、准点/延误/取消",
    ),
    LineageEdge(
        "dim_route", "ads_route_coverage_daily", LAYER_DIM, LAYER_ADS, "expose",
        "航线维表作为覆盖率分母",
    ),
    LineageEdge(
        "dwd_flight", "ads_region_flow_daily", LAYER_DWD, LAYER_ADS, "expose",
        "区域间有向 OD 航班量：出发大区 → 到达大区",
    ),
    LineageEdge(
        "dim_airport", "ads_region_flow_daily", LAYER_DIM, LAYER_ADS, "enrich",
        "机场国家编码，用于把起降机场映射到出发/到达大区",
    ),
    LineageEdge(
        "dim_region", "ads_region_flow_daily", LAYER_DIM, LAYER_ADS, "enrich",
        "国家 → 大区映射",
    ),
    # DWD → 质量
    LineageEdge(
        "dwd_flight", "dq_flight_anomaly", LAYER_DWD, LAYER_DQ, "validate",
        "逐条脏数据异常记录",
    ),
    LineageEdge(
        "dwd_flight", "dq_rule_result", LAYER_DWD, LAYER_DQ, "validate",
        "规则级执行结果：错误率与阈值判定",
    ),
    LineageEdge(
        "ods_flight", "dq_quarantine", LAYER_ODS, LAYER_DQ, "isolate",
        "维表映射不上的原始报文进入隔离区，修复后可重放",
    ),
)


def sync_lineage(db: Database, now: datetime | None = None) -> int:
    """把代码里的血缘定义同步进 ``meta_lineage`` 表。"""
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    values = [edge.as_row(stamp) for edge in LINEAGE_EDGES]
    db.upsert(
        "meta_lineage",
        (
            "upstream_table",
            "downstream_table",
            "layer_from",
            "layer_to",
            "transform_type",
            "description",
            "created_at",
            "updated_at",
        ),
        values,
        key_columns=["upstream_table", "downstream_table"],
    )
    return len(values)


def upstream_of(table: str) -> list[dict[str, Any]]:
    """某张表的直接上游。"""
    return [
        edge
        for edge in LINEAGE_EDGES
        if edge.downstream == table
    ]


def downstream_of(table: str) -> list[dict[str, Any]]:
    """某张表的直接下游。"""
    return [edge for edge in LINEAGE_EDGES if edge.upstream == table]


def trace_upstream(table: str, depth: int = 10) -> list[str]:
    """递归追溯上游，返回按"离得近 → 离得远"排序的表名。"""
    seen: set[str] = set()
    order: list[str] = []
    frontier = [table]
    for _ in range(depth):
        next_frontier: list[str] = []
        for current in frontier:
            for edge in upstream_of(current):
                if edge.upstream in seen:
                    continue
                seen.add(edge.upstream)
                order.append(edge.upstream)
                next_frontier.append(edge.upstream)
        if not next_frontier:
            break
        frontier = next_frontier
    return order


def trace_downstream(table: str, depth: int = 10) -> list[str]:
    """递归追溯下游。"""
    seen: set[str] = set()
    order: list[str] = []
    frontier = [table]
    for _ in range(depth):
        next_frontier: list[str] = []
        for current in frontier:
            for edge in downstream_of(current):
                if edge.downstream in seen:
                    continue
                seen.add(edge.downstream)
                order.append(edge.downstream)
                next_frontier.append(edge.downstream)
        if not next_frontier:
            break
        frontier = next_frontier
    return order


def impact_analysis(table: str) -> dict[str, Any]:
    """影响分析：改这张表会动到哪些下游。"""
    downstream = trace_downstream(table)
    return {
        "table": table,
        "direct_upstream": [e.upstream for e in upstream_of(table)],
        "direct_downstream": [e.downstream for e in downstream_of(table)],
        "all_downstream": downstream,
        "impact_level": "high" if len(downstream) >= 3 else ("medium" if downstream else "low"),
    }


def format_lineage_table(edges: Iterable[LineageEdge]) -> str:
    """把血缘渲染成文本表格（CLI 用）。"""
    rows = list(edges)
    if not rows:
        return "（无血缘记录）"
    header = f"{'上游表':<28}{'下游表':<28}{'层次':<14}{'方式':<12}"
    lines = [header, "-" * len(header)]
    for edge in rows:
        lines.append(
            f"{edge.upstream:<28}{edge.downstream:<28}"
            f"{edge.layer_from + '→' + edge.layer_to:<14}{edge.transform_type:<12}"
        )
    return "\n".join(lines)
