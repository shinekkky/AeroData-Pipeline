"""告警管理。

把监控指标里的越阈项变成**有去重、有状态、有确认流程**的告警。

关键设计是**告警去重**：同一个指标连续多次越阈，只保留一条 OPEN 告警，
重复触发只更新它的时间与数值。否则一次链路故障会刷出几百条告警，
真正需要看的那条反而被淹没。

告警生命周期：

    触发 → OPEN → （人工确认）ACKNOWLEDGED → （指标恢复）RESOLVED

通知通道是可插拔的：默认写控制台与文件，也可以接 webhook。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ..db.engine import Database
from .ingestion_monitor import Metric

LOGGER = logging.getLogger("aerodata.monitoring.alert")

#: 告警状态
STATUS_OPEN = "OPEN"
STATUS_ACKNOWLEDGED = "ACKNOWLEDGED"
STATUS_RESOLVED = "RESOLVED"

#: 严重度
SEVERITY_WARN = "WARN"
SEVERITY_CRITICAL = "CRITICAL"


@dataclass
class Alert:
    """一条告警。"""

    alert_key: str
    metric_group: str
    metric_name: str
    severity: str
    metric_value: float | None
    threshold: float | None
    message: str
    status: str = STATUS_OPEN
    triggered_at: str = ""
    resolved_at: str = ""

    def as_row(self, created_at: str) -> list[Any]:
        return [
            self.alert_key,
            self.metric_group,
            self.metric_name,
            self.severity,
            self.metric_value,
            self.threshold,
            self.message[:512],
            self.status,
            self.triggered_at,
            self.resolved_at,
            created_at,
        ]


@dataclass
class AlertResult:
    """一次告警巡检的结果。"""

    triggered: list[Alert] = field(default_factory=list)
    resolved: list[Alert] = field(default_factory=list)
    unchanged: list[Alert] = field(default_factory=list)

    @property
    def total(self) -> int:
        return len(self.triggered) + len(self.resolved) + len(self.unchanged)


class Notifier:
    """通知通道基类。"""

    name = "base"

    def send(self, alert: Alert) -> None:
        raise NotImplementedError


class ConsoleNotifier(Notifier):
    """打印到标准输出。"""

    name = "console"

    def send(self, alert: Alert) -> None:
        LOGGER.warning(
            "[alert] %s %s %s：%s",
            alert.severity,
            alert.metric_group,
            alert.metric_name,
            alert.message,
        )


class FileNotifier(Notifier):
    """写 JSONL 文件，便于接入日志系统。"""

    name = "file"

    def __init__(self, path: str | Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def send(self, alert: Alert) -> None:
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(
                json.dumps(
                    {
                        "alert_key": alert.alert_key,
                        "severity": alert.severity,
                        "group": alert.metric_group,
                        "metric": alert.metric_name,
                        "value": alert.metric_value,
                        "threshold": alert.threshold,
                        "message": alert.message,
                        "triggered_at": alert.triggered_at,
                    },
                    ensure_ascii=False,
                )
                + "\n"
            )


class WebhookNotifier(Notifier):
    """POST 到 webhook（可选）。失败只记日志，不影响巡检。"""

    name = "webhook"

    def __init__(self, url: str, timeout: float = 10.0):
        self.url = url
        self.timeout = timeout

    def send(self, alert: Alert) -> None:
        try:
            import urllib.request

            payload = json.dumps(
                {
                    "alert_key": alert.alert_key,
                    "severity": alert.severity,
                    "group": alert.metric_group,
                    "metric": alert.metric_name,
                    "message": alert.message,
                },
                ensure_ascii=False,
            ).encode("utf-8")
            request = urllib.request.Request(
                self.url,
                data=payload,
                headers={"Content-Type": "application/json"},
            )
            urllib.request.urlopen(request, timeout=self.timeout)  # noqa: S310 - 配置的 URL
        except Exception as exc:  # noqa: BLE001 - 通知失败不影响主流程
            LOGGER.warning("[alert] webhook 通知失败：%s: %s", type(exc).__name__, exc)


class AlertManager:
    """告警管理器。"""

    def __init__(
        self,
        db: Database | None = None,
        notifiers: list[Notifier] | None = None,
    ):
        self.db = db
        self.notifiers = notifiers if notifiers is not None else [ConsoleNotifier()]

    # -- 巡检 -------------------------------------------------------------
    def evaluate(self, metrics: list[Metric], now: datetime | None = None) -> AlertResult:
        """把指标转成告警，处理去重与恢复。"""
        stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
        result = AlertResult()

        for metric in metrics:
            if metric.status not in ("ALERT", "WARN"):
                continue
            alert = Alert(
                alert_key=self._alert_key(metric),
                metric_group=metric.group,
                metric_name=metric.name,
                severity=SEVERITY_CRITICAL if metric.status == "ALERT" else SEVERITY_WARN,
                metric_value=metric.value,
                threshold=metric.threshold,
                message=metric.message,
                triggered_at=stamp,
            )
            existing = self._find_open(alert.alert_key)
            if existing is None:
                result.triggered.append(alert)
                self._persist(alert, stamp)
                self._notify(alert)
            else:
                # 已存在：只更新数值与时间，不重复通知
                alert.alert_id = existing.get("alert_id")
                alert.status = str(existing.get("status") or STATUS_OPEN)
                alert.triggered_at = str(existing.get("triggered_at") or stamp)
                result.unchanged.append(alert)
                self._update(existing, alert, stamp)

        # 指标恢复正常 → 关闭对应的未决告警
        for alert in self._open_alerts():
            still_bad = any(
                self._alert_key(m) == alert["alert_key"]
                for m in metrics
                if m.status in ("ALERT", "WARN")
            )
            if still_bad:
                continue
            resolved = Alert(
                alert_key=str(alert["alert_key"]),
                metric_group=str(alert["metric_group"]),
                metric_name=str(alert["metric_name"]),
                severity=str(alert["severity"]),
                metric_value=None,
                threshold=None,
                message="指标已恢复正常",
                status=STATUS_RESOLVED,
                triggered_at=str(alert["triggered_at"] or stamp),
                resolved_at=stamp,
            )
            result.resolved.append(resolved)
            self._resolve(alert, stamp)

        return result

    # -- 持久化 -----------------------------------------------------------
    def _persist(self, alert: Alert, stamp: str) -> None:
        if self.db is None:
            return
        self.db.upsert(
            "monitor_alert",
            (
                "alert_key",
                "metric_group",
                "metric_name",
                "severity",
                "metric_value",
                "threshold",
                "message",
                "status",
                "triggered_at",
                "resolved_at",
                "created_at",
            ),
            [alert.as_row(stamp)],
            key_columns=["alert_key"],
        )

    def _update(self, existing: dict[str, Any], alert: Alert, stamp: str) -> None:
        if self.db is None:
            return
        self.db.execute(
            "UPDATE monitor_alert SET metric_value = ?, threshold = ?, message = ? "
            "WHERE alert_key = ?",
            [alert.metric_value, alert.threshold, alert.message[:512], alert.alert_key],
        )

    def _resolve(self, existing: dict[str, Any], stamp: str) -> None:
        if self.db is None:
            return
        self.db.execute(
            "UPDATE monitor_alert SET status = ?, resolved_at = ? WHERE alert_key = ?",
            [STATUS_RESOLVED, stamp, str(existing["alert_key"])],
        )

    def _find_open(self, alert_key: str) -> dict[str, Any] | None:
        if self.db is None:
            return None
        try:
            return self.db.fetch_one(
                "SELECT * FROM monitor_alert WHERE alert_key = ? AND status IN (?, ?)",
                (alert_key, STATUS_OPEN, STATUS_ACKNOWLEDGED),
            )
        except Exception:  # noqa: BLE001
            return None

    def _open_alerts(self) -> list[dict[str, Any]]:
        if self.db is None:
            return []
        try:
            return self.db.fetch_all(
                "SELECT * FROM monitor_alert WHERE status IN (?, ?)",
                (STATUS_OPEN, STATUS_ACKNOWLEDGED),
            )
        except Exception:  # noqa: BLE001
            return []

    # -- 通知 -------------------------------------------------------------
    def _notify(self, alert: Alert) -> None:
        for notifier in self.notifiers:
            try:
                notifier.send(alert)
            except Exception as exc:  # noqa: BLE001 - 通知失败不影响主流程
                LOGGER.warning(
                    "[alert] 通知通道 %s 失败：%s", notifier.name, exc
                )

    # -- 人工操作 ---------------------------------------------------------
    def acknowledge(self, alert_key: str) -> bool:
        """确认告警。"""
        if self.db is None:
            return False
        affected = self.db.execute(
            "UPDATE monitor_alert SET status = ? WHERE alert_key = ? AND status = ?",
            [STATUS_ACKNOWLEDGED, alert_key, STATUS_OPEN],
        )
        return affected > 0

    def list_alerts(self, status: str | None = None, limit: int = 50) -> list[dict[str, Any]]:
        """列出告警。"""
        if self.db is None:
            return []
        sql = "SELECT * FROM monitor_alert"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY triggered_at DESC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        try:
            return self.db.fetch_all(sql, params)
        except Exception:  # noqa: BLE001
            return []

    # -- 工具 -------------------------------------------------------------
    @staticmethod
    def _alert_key(metric: Metric) -> str:
        """告警去重键：同组同名同维度视为同一件事。"""
        parts = [metric.group, metric.name, metric.dimension, metric.dimension_value]
        return "|".join(p for p in parts if p)


def persist_metrics(
    db: Database, metrics: list[Metric], check_time: str | None = None
) -> int:
    """把指标快照写进 ``monitor_metric``。"""
    if not metrics:
        return 0
    now = datetime.now()
    check_time = check_time or now.strftime("%Y-%m-%d %H:%M:%S")
    created_at = now.strftime("%Y-%m-%d %H:%M:%S")
    stat_date = check_time[:10]
    values = [m.as_row(check_time, stat_date, created_at) for m in metrics]
    db.insert_ignore(
        "monitor_metric",
        (
            "check_time",
            "stat_date",
            "metric_group",
            "metric_name",
            "metric_value",
            "metric_unit",
            "dimension",
            "dimension_value",
            "threshold",
            "status",
            "message",
            "created_at",
        ),
        values,
        key_columns=["check_time", "metric_group", "metric_name", "dimension_value"],
    )
    return len(values)
