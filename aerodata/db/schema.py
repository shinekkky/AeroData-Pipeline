"""数仓表结构定义（ODS / DWD / DWS / 维表 / 质量表 / 元数据表）。

同一份表结构同时渲染成 SQLite 与 MySQL 两套 DDL：

* 类型统一选用两边都接受的名字（``VARCHAR`` / ``DATETIME`` / ``DECIMAL`` / ``INT``）
* 只有自增主键、时间戳默认值、引擎选项三处按方言分化
* 时间戳一律由 Python 侧写入，避免两种数据库的时区/默认值差异
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

from .engine import Database

MYSQL_TABLE_OPTIONS = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    nullable: bool = True
    primary_key: bool = False
    autoincrement: bool = False
    default: str | None = None
    comment: str = ""


@dataclass(frozen=True)
class Index:
    name: str
    columns: Sequence[str]
    unique: bool = False


@dataclass(frozen=True)
class Table:
    name: str
    columns: Sequence[Column]
    indexes: Sequence[Index] = field(default_factory=tuple)
    comment: str = ""

    @property
    def column_names(self) -> list[str]:
        return [c.name for c in self.columns]


# ---------------------------------------------------------------------------
# 维度表
# ---------------------------------------------------------------------------
DIM_AIRPORT = Table(
    name="dim_airport",
    comment="机场维度表：机场标准编码与多语言名称，ODS/DWD 的名称标准化都依赖它",
    columns=(
        Column("airport_code", "VARCHAR(8)", nullable=False, primary_key=True, comment="IATA 三字码"),
        Column("airport_name", "VARCHAR(128)", nullable=False, comment="机场中文名（采集源原值）"),
        Column("airport_name_norm", "VARCHAR(128)", nullable=False, comment="标准化名称，用于匹配"),
        Column("airport_name_en", "VARCHAR(128)", comment="英文名"),
        Column("city", "VARCHAR(64)", comment="城市"),
        Column("country", "VARCHAR(64)", comment="国家/地区"),
        Column("country_code", "CHAR(2)", comment="ISO-3166 alpha-2"),
        Column("is_hub", "INT", default="0", comment="是否枢纽机场"),
        Column("source", "VARCHAR(32)", comment="维度来源"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_airport_name_norm", ("airport_name_norm",), unique=True),
        Index("idx_airport_country", ("country",)),
    ),
)

DIM_AIRPORT_ALIAS = Table(
    name="dim_airport_alias",
    comment="机场别名表：把采集到的各种写法映射到标准机场编码，解决机场代码不统一",
    columns=(
        Column("alias_name", "VARCHAR(128)", nullable=False, primary_key=True, comment="别名原文"),
        Column("alias_name_norm", "VARCHAR(128)", nullable=False, comment="标准化别名"),
        Column("airport_code", "VARCHAR(8)", nullable=False, comment="标准机场编码"),
        Column("source", "VARCHAR(32)", comment="别名来源"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_alias_norm", ("alias_name_norm",), unique=True),
        Index("idx_alias_code", ("airport_code",)),
    ),
)

DIM_AIRLINE = Table(
    name="dim_airline",
    comment="航空公司维度表：航空公司编码与名称，用于把采集到的中文名映射到标准编码",
    columns=(
        Column("airline_code", "VARCHAR(8)", nullable=False, primary_key=True, comment="IATA/ICAO 航空公司编码"),
        Column("airline_name", "VARCHAR(128)", nullable=False, comment="中文名称"),
        Column("airline_name_norm", "VARCHAR(128)", nullable=False, comment="标准化名称，用于匹配"),
        Column("airline_name_en", "VARCHAR(128)", comment="英文名称"),
        Column("country", "VARCHAR(64)", comment="注册国家"),
        Column("country_code", "CHAR(2)", comment="ISO-3166 alpha-2"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_airline_name_norm", ("airline_name_norm",), unique=True),
    ),
)

DIM_ROUTE = Table(
    name="dim_route",
    comment="航线维度表：出发/到达机场组合，航线级指标的分母",
    columns=(
        Column("route_id", "VARCHAR(32)", nullable=False, primary_key=True, comment="航线主键"),
        Column("dep_airport_code", "VARCHAR(8)", nullable=False, comment="出发机场编码"),
        Column("arr_airport_code", "VARCHAR(8)", nullable=False, comment="到达机场编码"),
        Column("route_name", "VARCHAR(160)", comment="航线展示名"),
        Column("dep_city", "VARCHAR(64)"),
        Column("arr_city", "VARCHAR(64)"),
        Column("dep_country", "VARCHAR(64)"),
        Column("arr_country", "VARCHAR(64)"),
        Column("is_international", "INT", default="0", comment="是否国际航线"),
        Column("source", "VARCHAR(32)"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_route_airports", ("dep_airport_code", "arr_airport_code"), unique=True),
    ),
)

DIM_DATE = Table(
    name="dim_date",
    comment="日期维度表：自然日 -> 年/季/月/ISO 周/星期，供 DWS/ADS 按日历属性分析",
    columns=(
        Column("date_key", "INT", nullable=False, primary_key=True, comment="YYYYMMDD"),
        Column("full_date", "DATE", nullable=False, comment="自然日"),
        Column("year", "INT", nullable=False),
        Column("quarter", "INT", nullable=False),
        Column("month", "INT", nullable=False),
        Column("week", "INT", nullable=False, comment="ISO-8601 周序号"),
        Column("day", "INT", nullable=False, comment="月内第几天"),
        Column("day_of_week", "INT", nullable=False, comment="1=周一 … 7=周日"),
        Column("is_weekend", "INT", default="0", comment="是否周末"),
        Column("month_name", "VARCHAR(16)", comment="月份名称（中文）"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dim_date_full", ("full_date",), unique=True),
        Index("idx_dim_date_year_month", ("year", "month")),
    ),
)

DIM_REGION = Table(
    name="dim_region",
    comment="区域维度表：国家/地区 -> 大区映射，区域主题汇总的关联维度",
    columns=(
        Column("country_code", "CHAR(2)", nullable=False, primary_key=True, comment="ISO-3166 alpha-2"),
        Column("country", "VARCHAR(64)", nullable=False, comment="国家/地区中文名"),
        Column("region_code", "VARCHAR(16)", nullable=False, comment="大区编码，如 SEA/EAS"),
        Column("region_name", "VARCHAR(64)", nullable=False, comment="大区中文名"),
        Column("region_type", "VARCHAR(16)", nullable=False, comment="大区/洲等分类"),
        Column("parent_region", "VARCHAR(64)", comment="上级区域"),
        Column("source", "VARCHAR(32)", comment="维度来源"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(Index("idx_dim_region_code", ("region_code",)),),
)

# ---------------------------------------------------------------------------
# ODS 原始层：字段与采集器 asean_flights_table 保持一致，只做落地不做加工
# ---------------------------------------------------------------------------
ODS_FLIGHT = Table(
    name="ods_flight",
    comment="ODS 原始层：采集源原样落地，附批次号与行哈希用于幂等",
    columns=(
        Column("ods_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("batch_id", "VARCHAR(32)", nullable=False, comment="ETL 批次号"),
        Column("source_name", "VARCHAR(32)", nullable=False, comment="采集源标识"),
        Column("flight_no", "VARCHAR(32)", comment="航班号（原始）"),
        Column("airline", "VARCHAR(128)", comment="航空公司（原始）"),
        Column("dep_country", "VARCHAR(64)"),
        Column("dep_city", "VARCHAR(64)"),
        Column("dep_airport", "VARCHAR(128)"),
        Column("dep_plan", "VARCHAR(32)", comment="计划起飞时间（原始）"),
        Column("dep_actual", "VARCHAR(32)", comment="实际起飞时间（原始）"),
        Column("arr_country", "VARCHAR(64)"),
        Column("arr_city", "VARCHAR(64)"),
        Column("arr_province", "VARCHAR(64)"),
        Column("arr_airport", "VARCHAR(128)"),
        Column("arr_plan", "VARCHAR(32)", comment="计划到达时间（原始）"),
        Column("arr_actual", "VARCHAR(32)", comment="实际到达时间（原始）"),
        Column("status", "VARCHAR(32)", comment="航班状态（原始）"),
        Column("flight_date", "VARCHAR(32)", comment="航班日期（原始）"),
        Column("src_md5", "VARCHAR(64)", comment="采集源自带 md5"),
        Column("row_hash", "VARCHAR(64)", nullable=False, comment="行内容哈希，幂等去重键"),
        Column("source_file", "VARCHAR(255)", comment="来源文件/表"),
        Column("ingest_time", "DATETIME", nullable=False, comment="入库时间"),
    ),
    indexes=(
        Index("uk_ods_row_hash", ("row_hash",), unique=True),
        Index("idx_ods_batch", ("batch_id",)),
        Index("idx_ods_flight_date", ("flight_date",)),
        # 水位里的 total_rows 按 source_name 做 COUNT，给源名建索引
        Index("idx_ods_source", ("source_name",)),
    ),
)

# ---------------------------------------------------------------------------
# DWD 清洗明细层
# ---------------------------------------------------------------------------
DWD_FLIGHT = Table(
    name="dwd_flight",
    comment="DWD 清洗明细层：字段标准化、维表关联、延误计算后的航班明细",
    columns=(
        Column("flight_id", "VARCHAR(40)", nullable=False, primary_key=True, comment="航班业务主键"),
        Column("batch_id", "VARCHAR(32)", nullable=False),
        Column("flight_date", "DATE", nullable=False, comment="航班日期（无效日期用占位日期，配合 date_valid 过滤）"),
        Column("date_valid", "INT", default="1", comment="业务日期是否有效：0=缺失/非法/超范围，不进运营统计与水位"),
        Column("date_is_fallback", "INT", default="0", comment="flight_date 是否为占位日期（无法解析时回退）"),
        Column("flight_no", "VARCHAR(32)", nullable=False, comment="标准化航班号"),
        Column("flight_no_raw", "VARCHAR(32)", comment="原始航班号"),
        Column("airline_id", "VARCHAR(8)", comment="航空公司编码"),
        Column("airline_name", "VARCHAR(128)", comment="航空公司名称"),
        Column("route_id", "VARCHAR(32)", comment="航线主键"),
        Column("dep_airport_code", "VARCHAR(8)", comment="出发机场编码"),
        Column("dep_airport_name", "VARCHAR(128)", comment="出发机场名称"),
        Column("dep_city", "VARCHAR(64)"),
        Column("dep_country", "VARCHAR(64)"),
        Column("dep_country_code", "CHAR(2)"),
        Column("arr_airport_code", "VARCHAR(8)", comment="到达机场编码"),
        Column("arr_airport_name", "VARCHAR(128)"),
        Column("arr_city", "VARCHAR(64)"),
        Column("arr_country", "VARCHAR(64)"),
        Column("arr_country_code", "CHAR(2)"),
        Column("scheduled_dep_time", "DATETIME", comment="计划起飞时间"),
        Column("actual_dep_time", "DATETIME", comment="实际起飞时间"),
        Column("scheduled_arr_time", "DATETIME", comment="计划到达时间"),
        Column("actual_arr_time", "DATETIME", comment="实际到达时间"),
        Column("dep_delay_min", "INT", comment="起飞延误分钟（负数表示提前）"),
        Column("arr_delay_min", "INT", comment="到达延误分钟（负数表示提前）"),
        Column("delay_status", "VARCHAR(16)", comment="ON_TIME/DELAYED/EARLY/CANCELLED/UNKNOWN"),
        Column("flight_status", "VARCHAR(16)", comment="标准化航班状态"),
        Column("flight_status_raw", "VARCHAR(32)", comment="原始状态"),
        Column("flight_duration_min", "INT", comment="飞行时长（计划）"),
        Column("has_anomaly", "INT", default="0", comment="是否命中质量规则"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("idx_dwd_date", ("flight_date",)),
        Index("idx_dwd_airline", ("airline_id",)),
        Index("idx_dwd_dep_ap", ("dep_airport_code",)),
        Index("idx_dwd_arr_ap", ("arr_airport_code",)),
        Index("idx_dwd_route", ("route_id",)),
    ),
)

# ---------------------------------------------------------------------------
# DWS 主题汇总层
# ---------------------------------------------------------------------------
DWS_FLIGHT_DAILY = Table(
    name="dws_flight_daily",
    comment="DWS 日汇总：日期 × 航空公司 × 出发机场 的航班量与延误指标",
    columns=(
        Column("id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("stat_date", "DATE", nullable=False),
        Column("airline_id", "VARCHAR(8)", nullable=False),
        Column("airline_name", "VARCHAR(128)"),
        Column("dep_airport_code", "VARCHAR(8)", nullable=False),
        Column("dep_airport_name", "VARCHAR(128)"),
        Column("flight_cnt", "INT", default="0", comment="航班量"),
        Column("dep_delay_cnt", "INT", default="0", comment="起飞延误班次"),
        Column("arr_delay_cnt", "INT", default="0", comment="到达延误班次"),
        Column("early_cnt", "INT", default="0", comment="提前起飞班次"),
        Column("cancel_cnt", "INT", default="0", comment="取消班次"),
        Column("on_time_cnt", "INT", default="0", comment="准点班次（delay_status=ON_TIME）"),
        Column("completed_cnt", "INT", default="0", comment="已完成班次（flight_status=ARRIVED）"),
        Column("on_time_rate", "DECIMAL(6,2)", comment="准点率(%)"),
        Column("delay_rate", "DECIMAL(6,2)", comment="起飞延误率(%)"),
        Column("completion_rate", "DECIMAL(6,2)", comment="完成率(%)"),
        Column("cancel_rate", "DECIMAL(6,2)", comment="取消率(%)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)", comment="平均起飞延误(分钟)"),
        Column("max_dep_delay_min", "INT", comment="最大起飞延误(分钟)"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)", comment="平均到达延误(分钟)"),
        Column("max_arr_delay_min", "INT", comment="最大到达延误(分钟)"),
        Column("avg_flight_duration_min", "DECIMAL(10,2)", comment="平均飞行时长(分钟)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dws_daily_grain", ("stat_date", "airline_id", "dep_airport_code"), unique=True),
        Index("idx_dws_daily_date", ("stat_date",)),
    ),
)

DWS_ROUTE_DAILY = Table(
    name="dws_route_daily",
    comment="DWS 航线日汇总：日期 × 航线 的航班量与平均延误",
    columns=(
        Column("id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("stat_date", "DATE", nullable=False),
        Column("route_id", "VARCHAR(32)", nullable=False),
        Column("route_name", "VARCHAR(160)"),
        Column("dep_airport_code", "VARCHAR(8)"),
        Column("arr_airport_code", "VARCHAR(8)"),
        Column("flight_cnt", "INT", default="0"),
        Column("delay_cnt", "INT", default="0", comment="存在延误的班次"),
        Column("on_time_cnt", "INT", default="0", comment="准点班次"),
        Column("early_cnt", "INT", default="0", comment="提前班次"),
        Column("cancel_cnt", "INT", default="0", comment="取消班次"),
        Column("completed_cnt", "INT", default="0", comment="已完成班次（ARRIVED）"),
        Column("on_time_rate", "DECIMAL(6,2)", comment="准点率(%)"),
        Column("delay_rate", "DECIMAL(6,2)", comment="延误率(%)"),
        Column("early_rate", "DECIMAL(6,2)", comment="提前率(%)"),
        Column("cancel_rate", "DECIMAL(6,2)", comment="取消率(%)"),
        Column("completion_rate", "DECIMAL(6,2)", comment="完成率(%)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("max_dep_delay_min", "INT"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("avg_flight_duration_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dws_route_grain", ("stat_date", "route_id"), unique=True),
    ),
)

DWS_AIRLINE_DAILY = Table(
    name="dws_airline_daily",
    comment="DWS 航司主题日汇总：日期 × 航司 的供给规模与准点表现",
    columns=(
        Column("id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("stat_date", "DATE", nullable=False),
        Column("airline_id", "VARCHAR(8)", nullable=False),
        Column("airline_name", "VARCHAR(128)"),
        Column("flight_cnt", "INT", default="0", comment="计划航班量（来自明细，非执飞数）"),
        Column("route_cnt", "INT", default="0", comment="当日覆盖的航线条数"),
        Column("dep_airport_cnt", "INT", default="0", comment="当日出发机场数"),
        Column("arr_airport_cnt", "INT", default="0", comment="当日到达机场数"),
        Column("on_time_cnt", "INT", default="0"),
        Column("delayed_cnt", "INT", default="0"),
        Column("early_cnt", "INT", default="0"),
        Column("cancel_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("cancel_rate", "DECIMAL(6,2)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("p90_dep_delay_min", "DECIMAL(10,2)"),
        Column("max_dep_delay_min", "INT"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dws_airline_grain", ("stat_date", "airline_id"), unique=True),
        Index("idx_dws_airline_date", ("stat_date",)),
    ),
)

DWS_AIRPORT_DAILY = Table(
    name="dws_airport_daily",
    comment="DWS 机场主题日汇总：日期 × 机场 的进出港航班量、航司与航线连接数",
    columns=(
        Column("id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("stat_date", "DATE", nullable=False),
        Column("airport_code", "VARCHAR(8)", nullable=False),
        Column("airport_name", "VARCHAR(128)"),
        Column("city", "VARCHAR(64)"),
        Column("country", "VARCHAR(64)"),
        Column("region_code", "VARCHAR(16)"),
        Column("region_name", "VARCHAR(64)"),
        Column("dep_flight_cnt", "INT", default="0", comment="出港航班量"),
        Column("arr_flight_cnt", "INT", default="0", comment="进港航班量"),
        Column("total_flight_cnt", "INT", default="0", comment="进出港合计（一班航班计两次）"),
        Column("airline_cnt", "INT", default="0", comment="进出港涉及的去重航司数"),
        Column("route_cnt", "INT", default="0", comment="进出港涉及的去重航线条数"),
        Column("on_time_cnt", "INT", default="0", comment="进出港合计准点班次"),
        Column("delayed_cnt", "INT", default="0", comment="进出港合计延误班次"),
        Column("cancel_cnt", "INT", default="0", comment="进出港合计取消班次"),
        Column("dep_on_time_cnt", "INT", default="0", comment="出港准点班次"),
        Column("dep_delayed_cnt", "INT", default="0", comment="出港延误班次"),
        Column("dep_cancel_cnt", "INT", default="0", comment="出港取消班次"),
        Column("arr_on_time_cnt", "INT", default="0", comment="进港准点班次"),
        Column("arr_delayed_cnt", "INT", default="0", comment="进港延误班次"),
        Column("arr_cancel_cnt", "INT", default="0", comment="进港取消班次"),
        Column("on_time_rate", "DECIMAL(6,2)", comment="进出港合计准点率(%)"),
        Column("delay_rate", "DECIMAL(6,2)", comment="进出港合计延误率(%)"),
        Column("dep_on_time_rate", "DECIMAL(6,2)", comment="出港准点率(%)"),
        Column("dep_delay_rate", "DECIMAL(6,2)", comment="出港延误率(%)"),
        Column("arr_on_time_rate", "DECIMAL(6,2)", comment="进港准点率(%)"),
        Column("arr_delay_rate", "DECIMAL(6,2)", comment="进港延误率(%)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dws_airport_grain", ("stat_date", "airport_code"), unique=True),
        Index("idx_dws_airport_date", ("stat_date",)),
    ),
)

DWS_REGION_DAILY = Table(
    name="dws_region_daily",
    comment="DWS 区域主题日汇总：日期 × 大区 的航班供给与连接规模",
    columns=(
        Column("id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("stat_date", "DATE", nullable=False),
        Column("region_code", "VARCHAR(16)", nullable=False),
        Column("region_name", "VARCHAR(64)", nullable=False),
        Column("dep_flight_cnt", "INT", default="0", comment="区域内机场出港航班量"),
        Column("arr_flight_cnt", "INT", default="0", comment="区域内机场进港航班量"),
        Column("route_cnt", "INT", default="0", comment="出港涉及的去重航线条数"),
        Column("airline_cnt", "INT", default="0", comment="进出港涉及的去重航司数"),
        Column("airport_cnt", "INT", default="0", comment="进出港涉及的机场数"),
        Column("on_time_cnt", "INT", default="0"),
        Column("delayed_cnt", "INT", default="0"),
        Column("cancel_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("cancel_rate", "DECIMAL(6,2)", comment="取消率(%)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dws_region_grain", ("stat_date", "region_code"), unique=True),
        Index("idx_dws_region_date", ("stat_date",)),
    ),
)

# ---------------------------------------------------------------------------
# 质量与元数据
# ---------------------------------------------------------------------------
DQ_FLIGHT_ANOMALY = Table(
    name="dq_flight_anomaly",
    comment="数据质量异常记录表：每条命中规则的脏数据都留痕",
    columns=(
        Column("anomaly_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("batch_id", "VARCHAR(32)", nullable=False),
        Column("rule_code", "VARCHAR(32)", nullable=False, comment="规则编码"),
        Column("rule_name", "VARCHAR(64)", nullable=False, comment="规则名称"),
        Column("severity", "VARCHAR(8)", nullable=False, comment="WARN/ERROR"),
        Column("stat_date", "DATE"),
        Column("flight_id", "VARCHAR(40)", comment="关联的清洗后航班（可能为空）"),
        Column("flight_no", "VARCHAR(32)", comment="航班号"),
        Column("field_name", "VARCHAR(64)", comment="问题字段"),
        Column("raw_value", "VARCHAR(255)", comment="原始值"),
        Column("normalized_value", "VARCHAR(255)", comment="标准化后的值"),
        Column("message", "VARCHAR(512)", comment="问题描述"),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index(
            "uk_anomaly",
            ("batch_id", "rule_code", "flight_id", "field_name", "raw_value"),
            unique=True,
        ),
        Index("idx_anomaly_rule", ("rule_code",)),
    ),
)

DQ_QUARANTINE = Table(
    name="dq_quarantine",
    comment="异常数据隔离区：维表无法映射的记录连同原始报文一起留存，修好映射后可重放",
    columns=(
        Column("quarantine_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("batch_id", "VARCHAR(32)", nullable=False),
        Column("flight_id", "VARCHAR(40)", comment="入 DWD 时的业务主键（重放时用于替换旧行）"),
        Column("source_row_hash", "VARCHAR(64)", nullable=False, comment="原始行内容哈希，防重复登记"),
        Column("table_name", "VARCHAR(64)", nullable=False, comment="目标表，默认 dwd_flight"),
        Column("error_type", "VARCHAR(32)", nullable=False, comment="UNMAPPED_AIRPORT/UNMAPPED_AIRLINE/MISSING_FLIGHT_NO"),
        Column("error_reason", "VARCHAR(512)", comment="具体原因与原始值"),
        Column("raw_data", "TEXT", nullable=False, comment="原始记录 JSON，重放依据"),
        Column("status", "VARCHAR(16)", nullable=False, comment="OPEN/RESOLVED/IGNORED"),
        Column("created_at", "DATETIME", nullable=False),
        Column("resolved_at", "DATETIME"),
    ),
    indexes=(
        Index("uk_quarantine", ("batch_id", "source_row_hash", "error_type"), unique=True),
        Index("idx_quarantine_status", ("status",)),
        Index("idx_quarantine_type", ("error_type",)),
    ),
)

ETL_BATCH_LOG = Table(
    name="etl_batch_log",
    comment="批次日志：记录每次 ETL 的来源、行数、耗时与异常统计",
    columns=(
        Column("batch_id", "VARCHAR(32)", nullable=False, primary_key=True),
        Column("source_name", "VARCHAR(32)", nullable=False),
        Column("status", "VARCHAR(16)", nullable=False, comment="RUNNING/SUCCESS/FAILED"),
        Column("started_at", "DATETIME", nullable=False),
        Column("finished_at", "DATETIME"),
        Column("duration_sec", "INT"),
        Column("source_row_cnt", "INT", default="0", comment="源端记录数"),
        Column("ods_new_cnt", "INT", default="0", comment="ODS 新增行数"),
        Column("ods_skip_cnt", "INT", default="0", comment="ODS 幂等跳过行数"),
        Column("dwd_insert_cnt", "INT", default="0", comment="DWD 新增行数"),
        Column("dwd_update_cnt", "INT", default="0", comment="DWD 业务字段发生变化、实际执行更新的行数"),
        Column("dwd_unchanged_cnt", "INT", default="0", comment="DWD 业务字段完全一致、未执行写入的行数"),
        Column("dwd_skip_cnt", "INT", default="0", comment="同批次内 flight_id 重复、去重丢弃的观测数"),
        Column("source_duplicate_cnt", "INT", default="0", comment="源端批次内 row_hash 完全重复的记录数（不含状态更新）"),
        Column("anomaly_cnt", "INT", default="0", comment="质量异常条数"),
        Column("error_msg", "VARCHAR(1024)", comment="失败原因"),
        Column("source_fingerprint", "VARCHAR(64)", comment="源指纹"),
    ),
    indexes=(Index("idx_batch_source", ("source_name",)),),
)

ETL_WATERMARK = Table(
    name="etl_watermark",
    comment="增量水位：记录每个采集源已成功处理到的业务日期与累计落地行数",
    columns=(
        Column("source_name", "VARCHAR(64)", nullable=False, primary_key=True),
        Column("last_batch_id", "VARCHAR(32)"),
        Column(
            "last_flight_date",
            "DATE",
            comment="已成功处理到的业务日期上限：只按通过清洗、未进隔离区的记录推进；空批次/全隔离批次不推进",
        ),
        Column("last_run_at", "DATETIME", comment="最近一次成功运行时间"),
        Column(
            "total_rows",
            "INT",
            default="0",
            comment="累计落地 ODS 行数（按 ODS 实际行数计算，重复运行不会累加）",
        ),
        Column("last_batch_rows", "INT", default="0", comment="最近一次成功批次的源端记录数"),
    ),
)

ETL_JOB_LOG = Table(
    name="etl_job_log",
    comment="分层任务日志：每个批次在每层（ODS/DWD/DQ/DWS/ADS）的输入、输出、耗时与状态",
    columns=(
        Column("job_log_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("job_id", "VARCHAR(64)", nullable=False, comment="批次内的任务标识"),
        Column("batch_id", "VARCHAR(32)", nullable=False),
        Column("layer_name", "VARCHAR(16)", nullable=False, comment="ODS/DWD/DQ/DWS/ADS"),
        Column("status", "VARCHAR(16)", nullable=False, comment="SUCCESS/FAILED/SKIPPED"),
        Column("started_at", "DATETIME", nullable=False),
        Column("finished_at", "DATETIME"),
        Column("duration_ms", "INT"),
        Column("input_count", "INT", default="0", comment="本层输入记录数"),
        Column("output_count", "INT", default="0", comment="本层输出记录数"),
        Column("error_count", "INT", default="0", comment="本层错误/异常数"),
        Column("attempt", "INT", default="1", comment="重试次数"),
        Column("error_message", "VARCHAR(1024)"),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("idx_etl_job_batch", ("batch_id",)),
        Index("idx_etl_job_layer", ("layer_name",)),
        Index("idx_etl_job_status", ("status",)),
    ),
)

# ---------------------------------------------------------------------------
# 采集层：任务状态与执行记录
# ---------------------------------------------------------------------------
INGESTION_TASK_LOG = Table(
    name="ingestion_task_log",
    comment="采集任务日志：任务状态、重试次数、耗时与源指纹，用于采集成功率与时延统计",
    columns=(
        Column("task_id", "VARCHAR(48)", nullable=False, primary_key=True, comment="任务唯一标识"),
        Column("job_name", "VARCHAR(64)", nullable=False, comment="调度任务名"),
        Column("source_name", "VARCHAR(64)", nullable=False, comment="采集源标识"),
        Column("source_type", "VARCHAR(32)", nullable=False, comment="采集器类型"),
        Column("status", "VARCHAR(16)", nullable=False, comment="PENDING/RUNNING/SUCCESS/FAILED/TIMEOUT/SKIPPED"),
        Column("attempt", "INT", default="1", comment="当前是第几次尝试"),
        Column("max_attempts", "INT", default="1", comment="允许的最大尝试次数"),
        Column("started_at", "DATETIME", nullable=False),
        Column("finished_at", "DATETIME"),
        Column("duration_ms", "INT", comment="执行耗时（毫秒）"),
        Column("row_count", "INT", default="0", comment="本次取到的原始行数"),
        Column("source_fingerprint", "VARCHAR(64)", comment="源指纹，用于检测源端是否变化"),
        Column("changed", "INT", default="1", comment="源指纹是否与上次不同（0 表示无更新）"),
        Column("error_type", "VARCHAR(64)", comment="异常类型"),
        Column("error_msg", "VARCHAR(1024)", comment="失败原因"),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("idx_ingest_task_job", ("job_name",)),
        Index("idx_ingest_task_status", ("status",)),
        Index("idx_ingest_task_started", ("started_at",)),
    ),
)

# ---------------------------------------------------------------------------
# 数据质量：规则执行结果（规则级聚合，与逐条异常表互补）
# ---------------------------------------------------------------------------
DQ_RULE_RESULT = Table(
    name="dq_rule_result",
    comment="数据质量规则执行结果：每条规则每次检查的命中数、错误率与结论",
    columns=(
        Column("result_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("check_id", "VARCHAR(64)", nullable=False, comment="检查批次号（与 ETL 批次一致）"),
        Column("rule_id", "VARCHAR(16)", nullable=False, comment="规则编号，如 DQ-C-001"),
        Column("rule_name", "VARCHAR(64)", nullable=False),
        Column("dimension", "VARCHAR(16)", nullable=False, comment="Completeness/Uniqueness/Validity/Consistency/Timeliness/Accuracy"),
        Column("rule_type", "VARCHAR(24)", nullable=False, comment="not_null/regex/range/referential/cross_field/unique/freshness/reference"),
        Column("table_name", "VARCHAR(64)", nullable=False, comment="被检查的表"),
        Column("field_name", "VARCHAR(64)", nullable=False, comment="被检查的字段"),
        Column("severity", "VARCHAR(8)", nullable=False),
        Column("threshold", "DECIMAL(6,4)", nullable=False, comment="允许的错误率上限"),
        Column("checked_count", "INT", default="0", comment="被检查的行数（分母）"),
        Column("error_count", "INT", default="0", comment="命中的异常条数"),
        Column("affected_rows", "INT", default="0", comment="受影响的行数"),
        Column("error_rate", "DECIMAL(8,5)", comment="错误率 = error_count / checked_count"),
        Column("status", "VARCHAR(8)", nullable=False, comment="PASS/WARN/FAIL/SKIPPED"),
        Column("check_time", "DATETIME", nullable=False),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_dq_rule_result", ("check_id", "rule_id"), unique=True),
        Index("idx_dq_rule_dim", ("dimension",)),
        Index("idx_dq_rule_check_time", ("check_time",)),
    ),
)

# ---------------------------------------------------------------------------
# ADS 应用数据层：面向看板与报表的宽表
# ---------------------------------------------------------------------------
ADS_NETWORK_DAILY = Table(
    name="ads_network_daily",
    comment="ADS 网络级日指标：全网航班量、准点率、取消率与航线覆盖率",
    columns=(
        Column("stat_date", "DATE", nullable=False, primary_key=True),
        Column("flight_cnt", "INT", default="0"),
        Column("on_time_cnt", "INT", default="0"),
        Column("delayed_cnt", "INT", default="0"),
        Column("early_cnt", "INT", default="0"),
        Column("cancel_cnt", "INT", default="0"),
        Column("unknown_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("cancel_rate", "DECIMAL(6,2)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("p90_dep_delay_min", "DECIMAL(10,2)"),
        Column("airline_cnt", "INT", default="0"),
        Column("airport_cnt", "INT", default="0"),
        Column("route_cnt", "INT", default="0", comment="当日有航班量的航线条数"),
        Column("route_total_cnt", "INT", default="0", comment="航线维表总条数"),
        Column("route_coverage_rate", "DECIMAL(6,2)", comment="航线覆盖率(%)"),
        Column("anomaly_flight_cnt", "INT", default="0", comment="命中质量规则的班次"),
        Column("anomaly_rate", "DECIMAL(6,2)", comment="异常班次占比(%)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(Index("idx_ads_network_date", ("stat_date",)),),
)

ADS_AIRLINE_DAILY = Table(
    name="ads_airline_daily",
    comment="ADS 航司级日指标：承运人航班量、准点率、取消率与延误分位",
    columns=(
        Column("stat_date", "DATE", nullable=False),
        Column("airline_id", "VARCHAR(8)", nullable=False),
        Column("airline_name", "VARCHAR(128)"),
        Column("flight_cnt", "INT", default="0"),
        Column("route_cnt", "INT", default="0", comment="当日覆盖的航线条数"),
        Column("on_time_cnt", "INT", default="0"),
        Column("delayed_cnt", "INT", default="0"),
        Column("early_cnt", "INT", default="0"),
        Column("cancel_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("cancel_rate", "DECIMAL(6,2)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("p90_dep_delay_min", "DECIMAL(10,2)"),
        Column("max_dep_delay_min", "INT"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("dep_airport_cnt", "INT", default="0"),
        Column("arr_airport_cnt", "INT", default="0", comment="当日到达机场数"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_ads_airline_grain", ("stat_date", "airline_id"), unique=True),
        Index("idx_ads_airline_date", ("stat_date",)),
    ),
)

ADS_ROUTE_COVERAGE_DAILY = Table(
    name="ads_route_coverage_daily",
    comment="ADS 航线覆盖日表：每条航线每天有没有航班，覆盖率与准点表现",
    columns=(
        Column("stat_date", "DATE", nullable=False),
        Column("route_id", "VARCHAR(32)", nullable=False),
        Column("route_name", "VARCHAR(160)"),
        Column("dep_airport_code", "VARCHAR(8)"),
        Column("arr_airport_code", "VARCHAR(8)"),
        Column("is_international", "INT", default="0"),
        Column("flight_cnt", "INT", default="0"),
        Column("coverage_status", "VARCHAR(16)", nullable=False, comment="COVERED/UNCOVERED"),
        Column("on_time_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_cnt", "INT", default="0"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("early_cnt", "INT", default="0"),
        Column("early_rate", "DECIMAL(6,2)"),
        Column("cancel_cnt", "INT", default="0"),
        Column("cancel_rate", "DECIMAL(6,2)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_ads_route_grain", ("stat_date", "route_id"), unique=True),
        Index("idx_ads_route_status", ("stat_date", "coverage_status")),
    ),
)

ADS_REGION_FLOW_DAILY = Table(
    name="ads_region_flow_daily",
    comment="ADS 区域间交通流日表：日期 × 出发大区 × 到达大区（有向 OD）",
    columns=(
        Column("stat_date", "DATE", nullable=False),
        Column("dep_region_code", "VARCHAR(16)", nullable=False),
        Column("dep_region_name", "VARCHAR(64)"),
        Column("arr_region_code", "VARCHAR(16)", nullable=False),
        Column("arr_region_name", "VARCHAR(64)"),
        Column("flight_cnt", "INT", default="0"),
        Column("on_time_cnt", "INT", default="0"),
        Column("delayed_cnt", "INT", default="0"),
        Column("early_cnt", "INT", default="0"),
        Column("cancel_cnt", "INT", default="0"),
        Column("on_time_rate", "DECIMAL(6,2)"),
        Column("delay_rate", "DECIMAL(6,2)"),
        Column("cancel_rate", "DECIMAL(6,2)"),
        Column("avg_dep_delay_min", "DECIMAL(10,2)"),
        Column("avg_arr_delay_min", "DECIMAL(10,2)"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index(
            "uk_ads_region_flow_grain",
            ("stat_date", "dep_region_code", "arr_region_code"),
            unique=True,
        ),
        Index("idx_ads_region_flow_date", ("stat_date",)),
    ),
)

# ---------------------------------------------------------------------------
# 监控：指标快照与告警
# ---------------------------------------------------------------------------
MONITOR_METRIC = Table(
    name="monitor_metric",
    comment="监控指标快照：采集量、成功率、更新延迟、缺失率、重复率与规则失败率",
    columns=(
        Column("metric_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("check_time", "DATETIME", nullable=False),
        Column("stat_date", "DATE", comment="指标归属日期"),
        Column("metric_group", "VARCHAR(24)", nullable=False, comment="ingestion/quality/freshness"),
        Column("metric_name", "VARCHAR(64)", nullable=False),
        Column("metric_value", "DECIMAL(18,4)"),
        Column("metric_unit", "VARCHAR(16)"),
        Column("dimension", "VARCHAR(64)", default="", comment="统计维度，如 source_name"),
        Column("dimension_value", "VARCHAR(64)", default=""),
        Column("threshold", "DECIMAL(18,4)", comment="告警阈值"),
        Column("status", "VARCHAR(8)", nullable=False, comment="OK/WARN/ALERT"),
        Column("message", "VARCHAR(512)"),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_monitor_metric", ("check_time", "metric_group", "metric_name", "dimension_value"), unique=True),
        Index("idx_monitor_metric_group", ("metric_group",)),
    ),
)

MONITOR_ALERT = Table(
    name="monitor_alert",
    comment="监控告警记录：指标越阈时落库，支持确认与消解",
    columns=(
        Column("alert_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("alert_key", "VARCHAR(128)", nullable=False, comment="告警去重键"),
        Column("metric_group", "VARCHAR(24)", nullable=False),
        Column("metric_name", "VARCHAR(64)", nullable=False),
        Column("severity", "VARCHAR(8)", nullable=False, comment="WARN/CRITICAL"),
        Column("metric_value", "DECIMAL(18,4)"),
        Column("threshold", "DECIMAL(18,4)"),
        Column("message", "VARCHAR(512)"),
        Column("status", "VARCHAR(16)", nullable=False, comment="OPEN/ACKNOWLEDGED/RESOLVED"),
        Column("triggered_at", "DATETIME", nullable=False),
        Column("resolved_at", "DATETIME"),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_monitor_alert", ("alert_key",), unique=True),
        Index("idx_monitor_alert_status", ("status",)),
    ),
)

# ---------------------------------------------------------------------------
# 元数据：数据血缘 / Schema 演进 / 分区登记
# ---------------------------------------------------------------------------
META_LINEAGE = Table(
    name="meta_lineage",
    comment="表级数据血缘：上下游表、加工方式与说明",
    columns=(
        Column("lineage_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("upstream_table", "VARCHAR(64)", nullable=False),
        Column("downstream_table", "VARCHAR(64)", nullable=False),
        Column("layer_from", "VARCHAR(16)", nullable=False, comment="ODS/DWD/DWS/ADS/DIM/DQ"),
        Column("layer_to", "VARCHAR(16)", nullable=False),
        Column("transform_type", "VARCHAR(32)", nullable=False, comment="ingest/clean/aggregate/expose"),
        Column("description", "VARCHAR(255)"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_meta_lineage", ("upstream_table", "downstream_table"), unique=True),
        Index("idx_meta_lineage_up", ("upstream_table",)),
        Index("idx_meta_lineage_down", ("downstream_table",)),
    ),
)

META_TABLE_SCHEMA = Table(
    name="meta_table_schema",
    comment="表结构快照：用于检测字段新增/删除/类型变化等 Schema 演进",
    columns=(
        Column("table_name", "VARCHAR(64)", nullable=False, primary_key=True),
        Column("schema_hash", "VARCHAR(64)", nullable=False, comment="结构指纹"),
        Column("column_cnt", "INT", default="0"),
        Column("columns_json", "TEXT", comment="列清单 JSON"),
        Column("captured_at", "DATETIME", nullable=False),
    ),
)

META_SCHEMA_CHANGE = Table(
    name="meta_schema_change",
    comment="Schema 变更流水：字段新增、删除、类型与可空性变化",
    columns=(
        Column("change_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("table_name", "VARCHAR(64)", nullable=False),
        Column("column_name", "VARCHAR(64)", nullable=False),
        Column("change_type", "VARCHAR(24)", nullable=False, comment="ADDED/REMOVED/TYPE_CHANGED/NULLABLE_CHANGED"),
        Column("old_value", "VARCHAR(128)"),
        Column("new_value", "VARCHAR(128)"),
        Column("detected_at", "DATETIME", nullable=False),
        Column("created_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_meta_schema_change", ("table_name", "column_name", "change_type", "detected_at"), unique=True),
        Index("idx_meta_schema_change_table", ("table_name",)),
        Index("idx_meta_schema_change_time", ("detected_at",)),
    ),
)

META_PARTITION = Table(
    name="meta_partition",
    comment="分区登记：按日期分区的物理/逻辑分区清单与行数统计",
    columns=(
        Column("partition_id", "INT", nullable=False, primary_key=True, autoincrement=True),
        Column("table_name", "VARCHAR(64)", nullable=False),
        Column("partition_key", "VARCHAR(64)", nullable=False, comment="分区键字段"),
        Column("partition_value", "VARCHAR(32)", nullable=False, comment="分区值，如 2026-01-15"),
        Column("partition_name", "VARCHAR(64)", nullable=False, comment="分区名"),
        Column("row_count", "INT", default="0"),
        Column("status", "VARCHAR(16)", default="ACTIVE", comment="ACTIVE/EMPTY/DROPPED"),
        Column("created_at", "DATETIME", nullable=False),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(
        Index("uk_meta_partition", ("table_name", "partition_value"), unique=True),
        Index("idx_meta_partition_table", ("table_name",)),
    ),
)

METRIC_CATALOG = Table(
    name="metric_catalog",
    comment="统一指标目录：指标口径、公式、分子/分母、来源表与所属层",
    columns=(
        Column("metric_id", "VARCHAR(32)", nullable=False, primary_key=True, comment="指标唯一编码"),
        Column("metric_name", "VARCHAR(64)", nullable=False, comment="指标中文名"),
        Column("metric_description", "VARCHAR(255)", comment="指标说明"),
        Column("business_definition", "VARCHAR(512)", nullable=False, comment="业务定义"),
        Column("calculation_formula", "VARCHAR(512)", nullable=False, comment="计算公式"),
        Column("numerator", "VARCHAR(255)", comment="分子口径"),
        Column("denominator", "VARCHAR(255)", comment="分母口径"),
        Column("source_table", "VARCHAR(64)", nullable=False, comment="指标物化/来源表"),
        Column("time_granularity", "VARCHAR(32)", nullable=False, comment="日/批次/航班"),
        Column("filter_conditions", "VARCHAR(512)", comment="过滤条件"),
        Column("null_handling", "VARCHAR(255)", comment="空值处理"),
        Column("owner_layer", "VARCHAR(16)", nullable=False, comment="DWD/DWS/ADS/DIM"),
        Column("metric_version", "VARCHAR(16)", default="v1", comment="口径版本"),
        Column("updated_at", "DATETIME", nullable=False),
    ),
    indexes=(Index("uk_metric_name", ("metric_name",), unique=True),),
)


ALL_TABLES: tuple[Table, ...] = (
    DIM_AIRPORT,
    DIM_AIRPORT_ALIAS,
    DIM_AIRLINE,
    DIM_ROUTE,
    DIM_DATE,
    DIM_REGION,
    ODS_FLIGHT,
    DWD_FLIGHT,
    DWS_FLIGHT_DAILY,
    DWS_ROUTE_DAILY,
    DWS_AIRLINE_DAILY,
    DWS_AIRPORT_DAILY,
    DWS_REGION_DAILY,
    ADS_NETWORK_DAILY,
    ADS_AIRLINE_DAILY,
    ADS_ROUTE_COVERAGE_DAILY,
    ADS_REGION_FLOW_DAILY,
    DQ_FLIGHT_ANOMALY,
    DQ_QUARANTINE,
    DQ_RULE_RESULT,
    ETL_BATCH_LOG,
    ETL_WATERMARK,
    ETL_JOB_LOG,
    INGESTION_TASK_LOG,
    MONITOR_METRIC,
    MONITOR_ALERT,
    META_LINEAGE,
    META_TABLE_SCHEMA,
    META_SCHEMA_CHANGE,
    META_PARTITION,
    METRIC_CATALOG,
)


# ---------------------------------------------------------------------------
# DDL 渲染
# ---------------------------------------------------------------------------
def render_column(column: Column, dialect: str) -> str:
    if column.autoincrement:
        if dialect == "mysql":
            return f"{column.name} INT NOT NULL AUTO_INCREMENT PRIMARY KEY"
        return f"{column.name} INTEGER PRIMARY KEY AUTOINCREMENT"

    parts = [column.name, column.type]
    # NOT NULL 放在 PRIMARY KEY 之前：MySQL 对列属性顺序比 SQLite 严格，
    # 而 SQLite 两种顺序都接受。
    if not column.nullable:
        parts.append("NOT NULL")
    if column.primary_key:
        parts.append("PRIMARY KEY")
    if column.default is not None:
        parts.append(f"DEFAULT {render_default(column.default)}")
    return " ".join(parts)


def render_default(value: str) -> str:
    """把默认值渲染成两种数据库都认的字面量。

    空字符串必须写成 ``''``——直接拼 ``DEFAULT `` 会得到语法错误。
    纯数字原样输出，其余按字符串字面量加引号。
    """
    text = str(value)
    if text == "":
        return "''"
    if text.replace(".", "", 1).replace("-", "", 1).isdigit():
        return text
    escaped = text.replace("'", "''")
    return f"'{escaped}'"


def render_create_table(table: Table, dialect: str) -> str:
    body = ",\n  ".join(render_column(c, dialect) for c in table.columns)
    sql = f"CREATE TABLE IF NOT EXISTS {table.name} (\n  {body}\n)"
    if dialect == "mysql":
        sql += MYSQL_TABLE_OPTIONS
    return sql


def render_create_index(table: Table, index: Index, dialect: str) -> str:
    unique = "UNIQUE " if index.unique else ""
    cols = ", ".join(index.columns)
    return f"CREATE {unique}INDEX {index.name} ON {table.name} ({cols})"


def existing_indexes(db: Database, table: str) -> set[str]:
    if db.dialect == "sqlite":
        rows = db.fetch_all(
            "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name=?", (table,)
        )
    else:
        rows = db.fetch_all(
            "SELECT DISTINCT index_name AS name FROM information_schema.statistics "
            "WHERE table_schema = DATABASE() AND table_name = ?",
            (table,),
        )
    return {r["name"] for r in rows}


def render_add_column(column: Column) -> str:
    """渲染 ``ALTER TABLE ... ADD COLUMN`` 的列定义。

    只支持新增普通列：主键 / 自增列无法通过 ADD COLUMN 加到已有表上，
    遇到这种需求必须走人工迁移。
    """
    if column.primary_key or column.autoincrement:
        raise ValueError(f"列 {column.name} 是主键/自增列，不能通过 ADD COLUMN 迁移")
    parts = [column.name, column.type]
    if not column.nullable:
        parts.append("NOT NULL")
    if column.default is not None:
        parts.append(f"DEFAULT {render_default(column.default)}")
    return " ".join(parts)


def existing_columns(db: Database, table: str) -> set[str]:
    """返回已有表实际包含的列名（用于向后兼容的增量迁移）。"""
    if db.dialect == "sqlite":
        rows = db.fetch_all(f"PRAGMA table_info({table})")
        return {str(r["name"]) for r in rows}
    rows = db.fetch_all(
        "SELECT column_name AS name FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = ?",
        (table,),
    )
    return {str(r["name"]) for r in rows}


def ensure_columns(db: Database, table: Table) -> list[str]:
    """给已有表补齐缺失列，返回实际执行的 ALTER 语句。

    这是为了让"代码升级了、库还是旧结构"的部署也能启动：
    ``CREATE TABLE IF NOT EXISTS`` 不会给已有表加列，必须显式 ALTER。
    只新增可空列或带默认值的列，绝不修改/删除已有列，避免破坏历史数据。
    """
    if not db.table_exists(table.name):
        return []
    present = existing_columns(db, table.name)
    executed: list[str] = []
    for column in table.columns:
        if column.name in present:
            continue
        if not column.nullable and column.default is None:
            raise ValueError(
                f"表 {table.name} 缺少非空且无默认值的列 {column.name}，无法自动迁移"
            )
        sql = f"ALTER TABLE {table.name} ADD COLUMN {render_add_column(column)}"
        db.execute(sql)
        executed.append(sql)
    return executed


def create_all(db: Database, tables: Sequence[Table] = ALL_TABLES) -> list[str]:
    """建表 + 补齐缺失列 + 建索引，返回实际执行的语句列表。

    ``CREATE TABLE IF NOT EXISTS`` 保证新库可直接初始化；``ensure_columns``
    保证旧库在代码升级后自动补齐新增的统计列（只加列，不改列）。
    """
    executed: list[str] = []
    for table in tables:
        ddl = render_create_table(table, db.dialect)
        db.execute(ddl)
        executed.append(ddl)
        executed.extend(ensure_columns(db, table))
        present = existing_indexes(db, table.name)
        for index in table.indexes:
            if index.name in present:
                continue
            sql = render_create_index(table, index, db.dialect)
            try:
                db.execute(sql)
                executed.append(sql)
            except Exception as exc:  # noqa: BLE001 - 索引已存在等场景可忽略
                if "exist" not in str(exc).lower():
                    raise
    return executed


def drop_all(db: Database, tables: Sequence[Table] = ALL_TABLES) -> None:
    for table in reversed(tables):
        db.execute(f"DROP TABLE IF EXISTS {table.name}")
