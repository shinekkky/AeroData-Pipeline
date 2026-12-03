"""仿真采集器：基于真实航线清单的确定性仿真，离线可跑可复现。"""

from __future__ import annotations

from datetime import date

from ...sources.base import SourceBatch
from ..base_collector import BaseCollector


class SimulatorCollector(BaseCollector):
    """用仿真源生成航班明细。"""

    collector_type = "simulator"

    def do_collect(self, since: date | None = None) -> SourceBatch:
        from ...sources.simulator import SimulatorSource

        source = SimulatorSource(
            routes_file=self.config.routes_file,
            days=self.config.days,
            seed=self.config.seed,
            defect_rate=self.config.defect_rate,
            name=self.name,
        )
        return source.fetch(since)
