"""监控巡检编排。

把三个监控器（采集 / 质量 / 时效）串成一次完整巡检：

    采集监控 ┐
    质量监控 ├→ 指标快照 → 告警判定 → 告警落库 → 通知
    时效监控 ┘
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from ..db.engine import Database
from .alert_manager import AlertManager, AlertResult, Notifier, persist_metrics
from .freshness_monitor import collect_freshness_metrics
from .ingestion_monitor import Metric, MonitoringResult, collect_ingestion_metrics
from .quality_monitor import collect_quality_metrics


@dataclass
class MonitorConfig:
    """巡检参数。"""

    lookback_days: int = 7
    success_rate_threshold: float = 95.0
    duplicate_rate_threshold: float = 2.0
    missing_rate_threshold: float = 5.0
    lag_threshold_days: float = 2.0
    min_row_count: int = 1


@dataclass
class InspectionResult:
    """一次完整巡检的结果。"""

    monitoring: MonitoringResult
    alerts: AlertResult
    metrics: list[Metric] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "check_time": self.monitoring.check_time,
            "metrics": self.monitoring.as_dict()["metrics"],
            "alerts": {
                "triggered": len(self.alerts.triggered),
                "resolved": len(self.alerts.resolved),
                "unchanged": len(self.alerts.unchanged),
            },
        }


def run_inspection(
    db: Database,
    config: MonitorConfig | None = None,
    notifiers: list[Notifier] | None = None,
    today: date | None = None,
    persist: bool = True,
) -> InspectionResult:
    """执行一次完整巡检。"""
    cfg = config or MonitorConfig()
    today = today or date.today()
    now = datetime.now()
    check_time = now.strftime("%Y-%m-%d %H:%M:%S")

    metrics: list[Metric] = []
    metrics.extend(
        collect_ingestion_metrics(
            db,
            today=today,
            lookback_days=cfg.lookback_days,
            min_row_count=cfg.min_row_count,
            success_rate_threshold=cfg.success_rate_threshold,
        )
    )
    metrics.extend(
        collect_quality_metrics(
            db,
            today=today,
            lookback_days=cfg.lookback_days,
            duplicate_rate_threshold=cfg.duplicate_rate_threshold,
            missing_rate_threshold=cfg.missing_rate_threshold,
        )
    )
    metrics.extend(
        collect_freshness_metrics(
            db, today=today, lag_threshold_days=cfg.lag_threshold_days
        )
    )

    if persist:
        persist_metrics(db, metrics, check_time)

    manager = AlertManager(db, notifiers)
    alert_result = manager.evaluate(metrics, now)

    return InspectionResult(
        monitoring=MonitoringResult(check_time=check_time, metrics=metrics),
        alerts=alert_result,
        metrics=metrics,
    )
