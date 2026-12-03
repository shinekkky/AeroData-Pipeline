"""采集器实现。

每个采集器把一种"取数方式"包装成统一的 :class:`BaseCollector`：

* :class:`AseanFlightsCollector` —— 驱动上游 ``asean_flights.py`` 并取回结果
* :class:`MySQLTableCollector`  —— 直连采集器写入的 MySQL 表
* :class:`CsvFilesCollector`    —— 读采集器导出的 CSV / JSON
* :class:`SimulatorCollector`   —— 基于真实航线清单的确定性仿真（离线开发）

它们都复用 :mod:`aerodata.sources` 里已经验证过的取数实现，
采集层只负责**编排**：超时、重试、状态、日志、指纹。
"""

from __future__ import annotations

from ...config import CollectorConfig
from ..base_collector import BaseCollector, TaskStateStore
from .asean_flights import AseanFlightsCollector
from .csv_files import CsvFilesCollector
from .mysql_table import MySQLTableCollector
from .simulator import SimulatorCollector

#: 采集器类型注册表
COLLECTOR_TYPES: dict[str, type[BaseCollector]] = {
    AseanFlightsCollector.collector_type: AseanFlightsCollector,
    MySQLTableCollector.collector_type: MySQLTableCollector,
    CsvFilesCollector.collector_type: CsvFilesCollector,
    SimulatorCollector.collector_type: SimulatorCollector,
}


def build_collector(
    config: CollectorConfig,
    state_store: TaskStateStore | None = None,
    retry_config=None,
    job_name: str = "",
) -> BaseCollector:
    """按配置构造采集器。"""
    kind = (config.type or "").lower()
    collector_cls = COLLECTOR_TYPES.get(kind)
    if collector_cls is None:
        raise ValueError(
            f"未知的采集器类型: {kind}（可选：{', '.join(sorted(COLLECTOR_TYPES))}）"
        )
    return collector_cls(config, state_store, retry_config, job_name)


__all__ = [
    "AseanFlightsCollector",
    "COLLECTOR_TYPES",
    "CsvFilesCollector",
    "MySQLTableCollector",
    "SimulatorCollector",
    "build_collector",
]
