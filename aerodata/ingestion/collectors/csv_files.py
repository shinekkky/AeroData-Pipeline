"""文件采集器：读采集器导出的 CSV / JSON 明细。"""

from __future__ import annotations

from datetime import date

from ...sources.base import SourceBatch
from ..base_collector import BaseCollector


class CsvFilesCollector(BaseCollector):
    """从目录或单个文件读取航班明细。"""

    collector_type = "csv"

    def do_collect(self, since: date | None = None) -> SourceBatch:
        from ...sources.csv_files import CsvFileSource

        source = CsvFileSource(self.config.path, name=self.name)
        return source.fetch(since)
