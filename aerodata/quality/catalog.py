"""质量规则目录。

每条规则除了"怎么查"，还要回答四个问题：

* **查的是哪张表哪个字段**（``table_name`` / ``field_name``）——出问题才能定位到数据
* **属于哪个质量维度**（``dimension``）——Completeness / Uniqueness / Validity /
  Consistency / Timeliness / Accuracy
* **能容忍多少错误率**（``threshold``）——没有阈值就只能说"有脏数据"，
  有了阈值才能说"脏到该告警了"
* **是否依赖外部真值**（``requires_reference``）——这一条最要紧

关于 Accuracy 的诚实说明
------------------------
**没有外部参照数据时，格式校验不能算准确性验证。**

本项目没有官方的航班时刻/机型/载客量真值库，因此目录里**没有任何一条
已激活的 Accuracy 规则**：现有的 15 条规则里没有一条能声称"这个值和现实
世界对得上"，它们查的全是"格式对不对""自洽不自洽""在不在维表里"。

Accuracy 维度下的规则被显式登记为 ``requires_reference=True``，
在评估时状态为 **SKIPPED**（跳过）而不是 PASSED——
"没查"和"查过了没问题"是两回事，混为一谈就是虚假的质量报告。

接入外部真值后（哪怕只是一个官方时刻表 CSV），把 ``reference`` 指向它、
实现对应的检查函数，规则会自动从 SKIPPED 变成可评估。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

# ---------------------------------------------------------------------------
# 质量维度
# ---------------------------------------------------------------------------
DIM_COMPLETENESS = "Completeness"
DIM_UNIQUENESS = "Uniqueness"
DIM_VALIDITY = "Validity"
DIM_CONSISTENCY = "Consistency"
DIM_TIMELINESS = "Timeliness"
DIM_ACCURACY = "Accuracy"

#: 全部六个维度（顺序即报告里的展示顺序）
ALL_DIMENSIONS: tuple[str, ...] = (
    DIM_COMPLETENESS,
    DIM_UNIQUENESS,
    DIM_VALIDITY,
    DIM_CONSISTENCY,
    DIM_TIMELINESS,
    DIM_ACCURACY,
)

DIMENSION_LABELS: dict[str, str] = {
    DIM_COMPLETENESS: "完整性",
    DIM_UNIQUENESS: "唯一性",
    DIM_VALIDITY: "有效性",
    DIM_CONSISTENCY: "一致性",
    DIM_TIMELINESS: "时效性",
    DIM_ACCURACY: "准确性",
}

# ---------------------------------------------------------------------------
# 规则类型
# ---------------------------------------------------------------------------
TYPE_NOT_NULL = "not_null"
TYPE_REGEX = "regex"
TYPE_RANGE = "range"
TYPE_ENUM = "enum"
TYPE_UNIQUE = "unique"
TYPE_REFERENTIAL = "referential"
TYPE_CROSS_FIELD = "cross_field"
TYPE_FRESHNESS = "freshness"
TYPE_REFERENCE = "reference"

#: 规则类型的中文说明
TYPE_LABELS: dict[str, str] = {
    TYPE_NOT_NULL: "非空检查",
    TYPE_REGEX: "格式/正则检查",
    TYPE_RANGE: "取值范围检查",
    TYPE_ENUM: "枚举值检查",
    TYPE_UNIQUE: "唯一性检查",
    TYPE_REFERENTIAL: "参照完整性检查",
    TYPE_CROSS_FIELD: "跨字段一致性检查",
    TYPE_FRESHNESS: "新鲜度检查",
    TYPE_REFERENCE: "外部真值比对",
}

# ---------------------------------------------------------------------------
# 规则状态
# ---------------------------------------------------------------------------
STATUS_PASS = "PASS"
STATUS_WARN = "WARN"
STATUS_FAIL = "FAIL"
STATUS_SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class RuleSpec:
    """一条质量规则的完整元数据。

    这是"规则"的唯一事实来源：规则库（:mod:`aerodata.quality.rules`）
    负责实现检查逻辑，本目录负责描述规则本身，两者靠 ``code`` 关联。
    """

    rule_id: str
    code: str
    name: str
    dimension: str
    rule_type: str
    table_name: str
    field_name: str
    severity: str
    scope: str  # row / batch
    threshold: float
    description: str
    #: 是否依赖外部真值数据。True 表示"没有参照数据就不评估"
    requires_reference: bool = False
    #: 依赖外部真值时的说明，写清楚需要什么样的参照数据
    reference_note: str = ""

    @property
    def dimension_label(self) -> str:
        return DIMENSION_LABELS.get(self.dimension, self.dimension)

    @property
    def type_label(self) -> str:
        return TYPE_LABELS.get(self.rule_type, self.rule_type)

    def as_dict(self) -> dict[str, Any]:
        return {
            "rule_id": self.rule_id,
            "code": self.code,
            "name": self.name,
            "dimension": self.dimension,
            "dimension_label": self.dimension_label,
            "rule_type": self.rule_type,
            "type_label": self.type_label,
            "table_name": self.table_name,
            "field_name": self.field_name,
            "severity": self.severity,
            "scope": self.scope,
            "threshold": self.threshold,
            "description": self.description,
            "requires_reference": self.requires_reference,
            "reference_note": self.reference_note,
        }


#: 规则目录：``code`` → 规格
RULE_SPECS: dict[str, RuleSpec] = {
    spec.code: spec
    for spec in (
        RuleSpec(
            rule_id="DQ-C-001",
            code="MISSING_REQUIRED_FIELD",
            name="必填字段缺失",
            dimension=DIM_COMPLETENESS,
            rule_type=TYPE_NOT_NULL,
            table_name="dwd_flight",
            field_name="flight_no,airline_name",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="航班号 / 航空公司为空",
        ),
        RuleSpec(
            rule_id="DQ-C-004",
            code="MISSING_FLIGHT_DATE",
            name="航班日期缺失",
            dimension=DIM_COMPLETENESS,
            rule_type=TYPE_NOT_NULL,
            table_name="dwd_flight",
            field_name="flight_date",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="源端航班日期为空，无法识别业务日期",
        ),
        RuleSpec(
            rule_id="DQ-V-006",
            code="INVALID_FLIGHT_DATE",
            name="航班日期格式非法",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_REGEX,
            table_name="dwd_flight",
            field_name="flight_date",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="源端航班日期无法解析为合法日期",
        ),
        RuleSpec(
            rule_id="DQ-V-007",
            code="FLIGHT_DATE_TOO_EARLY",
            name="航班日期过早",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_RANGE,
            table_name="dwd_flight",
            field_name="flight_date",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="航班日期早于业务下限（默认 2000-01-01）",
        ),
        RuleSpec(
            rule_id="DQ-V-008",
            code="FLIGHT_DATE_TOO_FAR_FUTURE",
            name="航班日期过远",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_RANGE,
            table_name="dwd_flight",
            field_name="flight_date",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="航班日期晚于 today + 未来窗口（默认 30 天）",
        ),
        RuleSpec(
            rule_id="DQ-C-002",
            code="MISSING_TIME",
            name="时间字段缺失",
            dimension=DIM_COMPLETENESS,
            rule_type=TYPE_NOT_NULL,
            table_name="dwd_flight",
            field_name="scheduled_dep_time,scheduled_arr_time",
            severity="WARN",
            scope="row",
            threshold=0.05,
            description="计划起降时间缺失，影响延误指标计算",
        ),
        RuleSpec(
            rule_id="DQ-C-003",
            code="MISSING_ACTUAL_TIME",
            name="缺少实际时间",
            dimension=DIM_COMPLETENESS,
            rule_type=TYPE_NOT_NULL,
            table_name="dwd_flight",
            field_name="actual_dep_time,actual_arr_time",
            severity="WARN",
            scope="row",
            threshold=0.10,
            description="航班状态为已起飞/已到达，但缺少对应实际时间",
        ),
        RuleSpec(
            rule_id="DQ-U-001",
            code="DUPLICATE_FLIGHT",
            name="同一批次航班重复",
            dimension=DIM_UNIQUENESS,
            rule_type=TYPE_UNIQUE,
            table_name="dwd_flight",
            field_name="flight_id",
            severity="WARN",
            scope="batch",
            threshold=0.02,
            description="同一 flight_id 在批次内出现多次",
        ),
        RuleSpec(
            rule_id="DQ-V-001",
            code="INVALID_FLIGHT_NO",
            name="航班号格式非法",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_REGEX,
            table_name="dwd_flight",
            field_name="flight_no",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="航班号不符合 <2-3位字母><1-4位数字> 的编码规则",
        ),
        RuleSpec(
            rule_id="DQ-V-002",
            code="INVALID_TIME_FORMAT",
            name="时间格式不规范",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_REGEX,
            table_name="dwd_flight",
            field_name="scheduled_dep_time,actual_dep_time,scheduled_arr_time,actual_arr_time",
            severity="WARN",
            scope="row",
            threshold=0.05,
            description="时间可解析但写法不规范，如 8:5（已尽力修正）",
        ),
        RuleSpec(
            rule_id="DQ-V-003",
            code="INVALID_TIME_VALUE",
            name="时间值非法",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_RANGE,
            table_name="dwd_flight",
            field_name="scheduled_dep_time,actual_dep_time,scheduled_arr_time,actual_arr_time",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="时间无法解析为合法时刻，如 25:00",
        ),
        RuleSpec(
            rule_id="DQ-V-004",
            code="INVALID_FLIGHT_DURATION",
            name="飞行时长异常",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_RANGE,
            table_name="dwd_flight",
            field_name="flight_duration_min",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="按计划时间计算的飞行时长超出合理区间",
        ),
        RuleSpec(
            rule_id="DQ-V-005",
            code="DELAY_OUT_OF_RANGE",
            name="延误超出合理范围",
            dimension=DIM_VALIDITY,
            rule_type=TYPE_RANGE,
            table_name="dwd_flight",
            field_name="dep_delay_min,arr_delay_min",
            severity="WARN",
            scope="row",
            threshold=0.01,
            description="延误分钟数绝对值超过 24 小时",
        ),
        RuleSpec(
            rule_id="DQ-S-001",
            code="STATUS_CONTRADICTION",
            name="状态与时间矛盾",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_CROSS_FIELD,
            table_name="dwd_flight",
            field_name="flight_status,actual_dep_time",
            severity="WARN",
            scope="row",
            threshold=0.02,
            description="取消的航班却有实际时间，或已到达却没有实际到达时间",
        ),
        RuleSpec(
            rule_id="DQ-S-002",
            code="ARRIVAL_BEFORE_DEPARTURE",
            name="到达早于起飞",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_CROSS_FIELD,
            table_name="dwd_flight",
            field_name="actual_dep_time,actual_arr_time",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="实际到达时间早于实际起飞时间",
        ),
        RuleSpec(
            rule_id="DQ-S-003",
            code="UNKNOWN_AIRPORT",
            name="机场未匹配到维表",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_REFERENTIAL,
            table_name="dwd_flight",
            field_name="dep_airport_code,arr_airport_code",
            severity="ERROR",
            scope="row",
            threshold=0.01,
            description="机场名称无法在 dim_airport 中找到对应编码",
        ),
        RuleSpec(
            rule_id="DQ-S-004",
            code="UNKNOWN_AIRLINE",
            name="航空公司未匹配到维表",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_REFERENTIAL,
            table_name="dwd_flight",
            field_name="airline_id",
            severity="WARN",
            scope="row",
            threshold=0.05,
            description="航空公司名称无法在 dim_airline 中找到对应编码",
        ),
        RuleSpec(
            rule_id="DQ-S-005",
            code="UNKNOWN_AIRLINE_PREFIX",
            name="航班号前缀非已知航司",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_REFERENTIAL,
            table_name="dwd_flight",
            field_name="flight_no",
            severity="WARN",
            scope="row",
            threshold=0.05,
            description="航班号前缀不在 dim_airline 中，疑似不存在的承运人",
        ),
        RuleSpec(
            rule_id="DQ-S-006",
            code="COUNTRY_MISMATCH",
            name="国家与维表不一致",
            dimension=DIM_CONSISTENCY,
            rule_type=TYPE_CROSS_FIELD,
            table_name="dwd_flight",
            field_name="dep_country_code,arr_country_code",
            severity="WARN",
            scope="row",
            threshold=0.02,
            description="记录中的国家与维表推导的国家不一致",
        ),
        RuleSpec(
            rule_id="DQ-T-001",
            code="DATA_FRESHNESS_LAG",
            name="数据更新延迟",
            dimension=DIM_TIMELINESS,
            rule_type=TYPE_FRESHNESS,
            table_name="dwd_flight",
            field_name="flight_date",
            severity="WARN",
            scope="batch",
            threshold=1.0,
            description="批次内最大航班日期落后当前日期超过阈值（天）",
        ),
        RuleSpec(
            rule_id="DQ-A-001",
            code="SCHEDULE_ACCURACY",
            name="航班时刻与官方时刻表一致",
            dimension=DIM_ACCURACY,
            rule_type=TYPE_REFERENCE,
            table_name="dwd_flight",
            field_name="scheduled_dep_time,scheduled_arr_time",
            severity="ERROR",
            scope="row",
            threshold=0.05,
            description="计划起降时刻与官方公布的航班时刻表一致",
            requires_reference=True,
            reference_note=(
                "需要官方航班时刻表作为参照数据（如民航局公布的班期表 CSV）。"
                "接入后实现对应检查函数，规则自动从 SKIPPED 变为可评估。"
            ),
        ),
        RuleSpec(
            rule_id="DQ-A-002",
            code="ACTUAL_TIME_ACCURACY",
            name="实际起降时刻与官方记录一致",
            dimension=DIM_ACCURACY,
            rule_type=TYPE_REFERENCE,
            table_name="dwd_flight",
            field_name="actual_dep_time,actual_arr_time",
            severity="ERROR",
            scope="row",
            threshold=0.05,
            description="实际起降时刻与官方运行记录一致",
            requires_reference=True,
            reference_note=(
                "需要官方运行/签派记录作为参照数据。采集源来自第三方网站，"
                "其时间戳与官方记录的一致性无法自证。"
            ),
        ),
    )
}


def get_spec(code: str) -> RuleSpec:
    """按规则编码取规格。"""
    spec = RULE_SPECS.get(code)
    if spec is None:
        raise KeyError(f"质量规则 {code} 未在目录中登记")
    return spec


def specs_by_dimension() -> dict[str, list[RuleSpec]]:
    """按维度分组，保持目录内的登记顺序。"""
    grouped: dict[str, list[RuleSpec]] = {dim: [] for dim in ALL_DIMENSIONS}
    for spec in RULE_SPECS.values():
        grouped.setdefault(spec.dimension, []).append(spec)
    return grouped


def active_specs() -> list[RuleSpec]:
    """可在当前数据条件下实际评估的规则（不依赖外部真值）。"""
    return [spec for spec in RULE_SPECS.values() if not spec.requires_reference]


def reference_specs() -> list[RuleSpec]:
    """依赖外部真值、当前处于 SKIPPED 的规则。"""
    return [spec for spec in RULE_SPECS.values() if spec.requires_reference]
