"""采集日志。

采集层的日志要能回答一个问题：**昨晚那次采集到底发生了什么**。

因此日志分两路：

* **文件**（``logs/ingestion.log``）—— 详细过程，带时间戳，供事后排查
* **控制台** —— 只给 WARNING 以上，避免刷屏

数据库口令等敏感信息一律不进日志：数据库连接的脱敏摘要在
:mod:`aerodata.config` 里已经处理好了。
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

#: 采集层日志格式
FILE_FORMAT = "%(asctime)s %(levelname)-7s [%(name)s] %(message)s"
CONSOLE_FORMAT = "%(levelname)-7s [%(name)s] %(message)s"

#: 已配置过的标记，避免重复挂 handler
_CONFIGURED = False


def setup_ingestion_logging(
    log_dir: str | Path = "logs",
    level: str = "INFO",
    logger_name: str = "aerodata.ingestion",
) -> logging.Logger:
    """配置采集层日志。"""
    global _CONFIGURED

    logger = logging.getLogger(logger_name)
    logger.setLevel(getattr(logging, str(level).upper(), logging.INFO))

    if _CONFIGURED:
        return logger

    directory = Path(log_dir)
    directory.mkdir(parents=True, exist_ok=True)

    file_handler = logging.FileHandler(directory / "ingestion.log", encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(logging.Formatter(FILE_FORMAT))

    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.WARNING)
    console_handler.setFormatter(logging.Formatter(CONSOLE_FORMAT))

    logger.addHandler(file_handler)
    logger.addHandler(console_handler)
    logger.propagate = False
    _CONFIGURED = True
    return logger
