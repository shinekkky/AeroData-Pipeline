"""DWS / ADS 重算的共享工具。

按日期重算不是“只 upsert 当前分组”就够了：如果某个分组在新一轮 DWD 中
已经不存在（隔离修复、维度重映射、DWD 删除、航线删除），旧汇总行必须被
删除，否则会永久残留并造成重复计数。

这里的 ``delete_dates`` 只删除指定日期的旧行；调用方负责把它和后续
upsert 放进同一个事务里。
"""

from __future__ import annotations

from datetime import date
from typing import Iterable, Sequence

from ..db.engine import Database


def delete_dates(
    db: Database,
    table: str,
    dates: Iterable[date],
    column: str = "stat_date",
    chunk_size: int = 500,
) -> int:
    """删除 ``table`` 中指定日期的全部行，返回删除行数。

    表名/列名来自内部常量，不接受用户输入；日期统一转成 ISO 字符串，
    兼容 SQLite 的 TEXT 日期与 MySQL 的 DATE 列。
    """
    values = sorted({item.isoformat() for item in dates})
    if not values:
        return 0
    deleted = 0
    for start in range(0, len(values), chunk_size):
        chunk = values[start : start + chunk_size]
        placeholders = ", ".join("?" for _ in chunk)
        deleted += db.execute(
            f"DELETE FROM {table} WHERE {column} IN ({placeholders})",
            chunk,
        )
    return deleted
