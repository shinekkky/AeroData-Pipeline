"""数据质量检查与分析。

三层产物：

* **规则目录**（:mod:`aerodata.quality.catalog`）—— 每条规则的维度、阈值、
  依赖的真值数据说明
* **异常明细**（:mod:`aerodata.quality.rules`）—— 逐条脏数据留痕
* **规则结论**（:mod:`aerodata.quality.evaluator`）—— 每条规则过没过、错误率多少
"""

from .catalog import (
    ALL_DIMENSIONS,
    DIM_ACCURACY,
    DIM_COMPLETENESS,
    DIM_CONSISTENCY,
    DIM_TIMELINESS,
    DIM_UNIQUENESS,
    DIM_VALIDITY,
    DIMENSION_LABELS,
    RULE_SPECS,
    RuleSpec,
    active_specs,
    get_spec,
    reference_specs,
    specs_by_dimension,
)
from .evaluator import (
    EvaluationSummary,
    RuleResult,
    evaluate_rules,
    load_results,
    persist_results,
)
from .rules import ALL_RULES, Anomaly, RULES_BY_CODE, Rule, check_batch, check_row

__all__ = [
    "ALL_DIMENSIONS",
    "ALL_RULES",
    "Anomaly",
    "DIM_ACCURACY",
    "DIM_COMPLETENESS",
    "DIM_CONSISTENCY",
    "DIM_TIMELINESS",
    "DIM_UNIQUENESS",
    "DIM_VALIDITY",
    "DIMENSION_LABELS",
    "EvaluationSummary",
    "RULES_BY_CODE",
    "RULE_SPECS",
    "Rule",
    "RuleResult",
    "RuleSpec",
    "active_specs",
    "check_batch",
    "check_row",
    "evaluate_rules",
    "get_spec",
    "load_results",
    "persist_results",
    "reference_specs",
    "specs_by_dimension",
]
