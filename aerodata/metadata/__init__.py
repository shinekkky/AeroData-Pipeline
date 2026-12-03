"""元数据管理。

* :mod:`aerodata.metadata.lineage`        —— 表级数据血缘与影响分析
* :mod:`aerodata.metadata.schema_tracker` —— Schema 演进检测
* :mod:`aerodata.metadata.partitions`     —— 日期分区登记与裁剪
* :mod:`aerodata.metadata.metric_catalog` —— 统一指标目录
* :mod:`aerodata.metadata.model_audit`    —— 数仓模型一致性审计
"""

from .lineage import (
    LINEAGE_EDGES,
    LineageEdge,
    downstream_of,
    format_lineage_table,
    impact_analysis,
    sync_lineage,
    trace_downstream,
    trace_upstream,
    upstream_of,
)
from .metric_catalog import (
    METRIC_CATALOG_COLUMNS,
    METRIC_DEFINITIONS,
    MetricDefinition,
    get_metric,
    load_metric_catalog,
    metric_ids,
    metrics_by_layer,
    sync_metric_catalog,
)
from .model_audit import (
    AuditCheck,
    ModelAuditReport,
    check_aggregate_consistency,
    check_dimension_integrity,
    check_fact_consistency,
    format_audit_report,
    run_model_audit,
)
from .partitions import (
    PARTITIONED_TABLES,
    Partition,
    list_partitions,
    mysql_partition_ddl,
    partition_stats,
    prune_condition,
    sync_partitions,
)
from .schema_tracker import (
    CHANGE_ADDED,
    CHANGE_REMOVED,
    CHANGE_TYPE_CHANGED,
    ColumnInfo,
    SchemaChange,
    SchemaReport,
    detect_changes,
    list_changes,
)

__all__ = [
    "AuditCheck",
    "CHANGE_ADDED",
    "CHANGE_REMOVED",
    "CHANGE_TYPE_CHANGED",
    "ColumnInfo",
    "LINEAGE_EDGES",
    "LineageEdge",
    "METRIC_CATALOG_COLUMNS",
    "METRIC_DEFINITIONS",
    "MetricDefinition",
    "ModelAuditReport",
    "PARTITIONED_TABLES",
    "Partition",
    "SchemaChange",
    "SchemaReport",
    "check_aggregate_consistency",
    "check_dimension_integrity",
    "check_fact_consistency",
    "detect_changes",
    "downstream_of",
    "format_audit_report",
    "format_lineage_table",
    "get_metric",
    "impact_analysis",
    "list_changes",
    "list_partitions",
    "load_metric_catalog",
    "metric_ids",
    "metrics_by_layer",
    "mysql_partition_ddl",
    "partition_stats",
    "prune_condition",
    "run_model_audit",
    "sync_lineage",
    "sync_metric_catalog",
    "sync_partitions",
    "trace_downstream",
    "trace_upstream",
    "upstream_of",
]
