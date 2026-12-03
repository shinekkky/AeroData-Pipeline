"""数据监控。

四个模块各管一件事：

* :mod:`aerodata.monitoring.ingestion_monitor` —— 采集量、成功率、耗时
* :mod:`aerodata.monitoring.quality_monitor`   —— 缺失率、重复率、规则失败率
* :mod:`aerodata.monitoring.freshness_monitor` —— 数据更新延迟
* :mod:`aerodata.monitoring.alert_manager`     —— 越阈判定、告警落库与通知
"""

from .alert_manager import (
    STATUS_ACKNOWLEDGED,
    STATUS_OPEN,
    STATUS_RESOLVED,
    Alert,
    AlertManager,
    AlertResult,
    ConsoleNotifier,
    FileNotifier,
    Notifier,
    WebhookNotifier,
    persist_metrics,
)
from .freshness_monitor import collect_freshness_metrics
from .ingestion_monitor import Metric, MonitoringResult, collect_ingestion_metrics
from .monitor import InspectionResult, MonitorConfig, run_inspection
from .quality_monitor import collect_quality_metrics

__all__ = [
    "Alert",
    "AlertManager",
    "AlertResult",
    "ConsoleNotifier",
    "FileNotifier",
    "InspectionResult",
    "Metric",
    "MonitorConfig",
    "MonitoringResult",
    "Notifier",
    "STATUS_ACKNOWLEDGED",
    "STATUS_OPEN",
    "STATUS_RESOLVED",
    "WebhookNotifier",
    "collect_freshness_metrics",
    "collect_ingestion_metrics",
    "collect_quality_metrics",
    "persist_metrics",
    "run_inspection",
]
