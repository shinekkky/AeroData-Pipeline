"""MySQL 表采集器：直连采集器写入的航班表。"""

from __future__ import annotations

from datetime import date

from ...sources.base import SourceBatch
from ..base_collector import BaseCollector


class MySQLTableCollector(BaseCollector):
    """从采集器的 MySQL 表读取航班明细。"""

    collector_type = "mysql"

    def do_collect(self, since: date | None = None) -> SourceBatch:
        from ...sources.mysql_collector import MySQLCollectorSource

        source = MySQLCollectorSource(
            settings_file=self.config.settings_file,
            settings_key=self.config.settings_key,
            table=self.config.table,
            name=self.name,
        )
        try:
            return source.fetch(since)
        finally:
            source.close()
