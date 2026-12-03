"""失败重试。

采集端最常见的失败不是"数据错了"，而是"网络抖了 / 库暂时连不上"。
这类失败重试一次通常就好了，而"配置写错了"这类失败重试多少次都没用。

所以重试策略有两个关键设计：

1. **区分可重试与不可重试异常** —— 只有网络类、临时类异常才重试，
   配置错误、参数错误直接失败，省掉无谓的等待。
2. **指数退避 + 抖动** —— 固定间隔重试会在服务恢复瞬间形成"重试风暴"，
   抖动让各次重试错开。
"""

from __future__ import annotations

import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, TypeVar

from ...config import RetryConfig

LOGGER = logging.getLogger("aerodata.ingestion.retry")

T = TypeVar("T")

#: 默认可重试异常类型（网络瞬时故障）
DEFAULT_RETRYABLE = (
    ConnectionError,
    TimeoutError,
    OSError,
)

#: 明确不可重试的异常类型（配置或参数问题）
NON_RETRYABLE = (
    FileNotFoundError,
    NotADirectoryError,
    PermissionError,
    ValueError,
    TypeError,
    KeyError,
)


class RetryExhaustedError(RuntimeError):
    """重试次数耗尽后抛出。"""

    def __init__(self, attempts: int, last_error: BaseException):
        self.attempts = attempts
        self.last_error = last_error
        super().__init__(
            f"重试 {attempts} 次后仍失败：{type(last_error).__name__}: {last_error}"
        )


@dataclass
class AttemptRecord:
    """一次尝试的记录，用于排查"到底失败在哪一次"。"""

    attempt: int
    ok: bool
    duration_ms: int
    error_type: str = ""
    error_msg: str = ""


@dataclass
class RetryOutcome:
    """重试的整体结果。"""

    attempts: int
    total_duration_ms: int
    records: list[AttemptRecord] = field(default_factory=list)

    @property
    def retried(self) -> bool:
        return self.attempts > 1


def is_retryable(exc: BaseException, extra_types: tuple[type[BaseException], ...] = ()) -> bool:
    """判断异常是否值得重试。

    顺序很重要：先排除明确不可重试的，再看是否命中可重试类型，
    最后兜底为"不可重试"——**未知异常不重试**，避免把真正的逻辑错误
    拖成一轮漫长的等待。
    """
    if isinstance(exc, NON_RETRYABLE):
        return False
    retryable = DEFAULT_RETRYABLE + tuple(extra_types)
    if isinstance(exc, retryable):
        return True
    # pymysql 的 OperationalError / InterfaceError 属于网络与连接层故障
    name = type(exc).__name__
    if name in {"OperationalError", "InterfaceError", "InternalError"}:
        return True
    return False


class RetryHandler:
    """按策略执行一个可能失败的操作。"""

    def __init__(
        self,
        config: RetryConfig | None = None,
        retryable_types: tuple[type[BaseException], ...] = (),
        sleeper: Callable[[float], None] = time.sleep,
    ):
        self.config = config or RetryConfig()
        self.retryable_types = retryable_types
        self._sleep = sleeper

    def execute(
        self,
        func: Callable[..., T],
        *args: Any,
        on_attempt: Callable[[AttemptRecord], None] | None = None,
        **kwargs: Any,
    ) -> tuple[T, RetryOutcome]:
        """执行 ``func``，失败时按策略重试。

        返回 ``(结果, 重试过程)``。全部尝试都失败时抛
        :class:`RetryExhaustedError`，原始异常挂在 ``last_error`` 上。
        """
        started = time.monotonic()
        records: list[AttemptRecord] = []

        for attempt in range(1, self.config.max_attempts + 1):
            attempt_started = time.monotonic()
            try:
                value = func(*args, **kwargs)
            except Exception as exc:  # noqa: BLE001 - 由策略决定是否重试
                duration_ms = int((time.monotonic() - attempt_started) * 1000)
                record = AttemptRecord(
                    attempt=attempt,
                    ok=False,
                    duration_ms=duration_ms,
                    error_type=type(exc).__name__,
                    error_msg=str(exc)[:500],
                )
                records.append(record)
                if on_attempt:
                    on_attempt(record)

                if attempt >= self.config.max_attempts or not is_retryable(
                    exc, self.retryable_types
                ):
                    outcome = RetryOutcome(
                        attempts=attempt,
                        total_duration_ms=int((time.monotonic() - started) * 1000),
                        records=records,
                    )
                    raise RetryExhaustedError(attempt, exc) from exc

                delay = self.config.delay_for(attempt)
                delay = self._jitter(delay)
                LOGGER.warning(
                    "采集尝试失败（第 %d/%d 次，%.1fs 后重试）：%s: %s",
                    attempt,
                    self.config.max_attempts,
                    delay,
                    type(exc).__name__,
                    exc,
                )
                self._sleep(delay)
                continue

            duration_ms = int((time.monotonic() - attempt_started) * 1000)
            record = AttemptRecord(attempt=attempt, ok=True, duration_ms=duration_ms)
            records.append(record)
            if on_attempt:
                on_attempt(record)
            outcome = RetryOutcome(
                attempts=attempt,
                total_duration_ms=int((time.monotonic() - started) * 1000),
                records=records,
            )
            return value, outcome

        # 理论上不可达：max_attempts <= 0 时直接失败
        raise RetryExhaustedError(0, RuntimeError("重试次数配置无效"))

    def _jitter(self, delay: float) -> float:
        """给退避时间加随机抖动，避免多实例同时重试撞在一起。"""
        jitter = self.config.jitter
        if jitter <= 0:
            return delay
        spread = delay * jitter
        return max(0.0, delay + random.uniform(-spread, spread))
