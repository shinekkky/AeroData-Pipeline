"""数据采集层。

职责：**把数据可靠地取回来**，并且对"取了多少、多久取到、失败了几次、
源端有没有更新"这些事有据可查。

分层说明：

* :mod:`aerodata.sources`   —— 取数实现（数据从哪来）
* :mod:`aerodata.ingestion` —— 采集编排（怎么可靠地取、何时取、失败怎么办）

两者不重复：``sources`` 只管把数据取出来，``ingestion`` 在其上补齐
超时、重试、任务状态、采集日志、源端更新检测与执行耗时统计。
"""

from .base_collector import (
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_RUNNING,
    STATUS_SKIPPED,
    STATUS_SUCCESS,
    STATUS_TIMEOUT,
    BaseCollector,
    CollectResult,
    CollectorTimeout,
    TaskState,
    TaskStateStore,
)
from .collectors import COLLECTOR_TYPES, build_collector
from .retry.retry_handler import RetryExhaustedError, RetryHandler, RetryOutcome

__all__ = [
    "BaseCollector",
    "COLLECTOR_TYPES",
    "CollectResult",
    "CollectorTimeout",
    "RetryExhaustedError",
    "RetryHandler",
    "RetryOutcome",
    "STATUS_FAILED",
    "STATUS_PENDING",
    "STATUS_RUNNING",
    "STATUS_SKIPPED",
    "STATUS_SUCCESS",
    "STATUS_TIMEOUT",
    "TaskState",
    "TaskStateStore",
    "build_collector",
]
