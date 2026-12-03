"""东南亚航班采集器（适配上游 ``asean_flights.py``）。

上游采集器（Playwright 抓 variflight，写 MySQL）**不在本仓库内**，也**不被本项目修改**——
本项目只做两件事：

1. **驱动它跑一轮**（可选）：以子进程方式调用 ``asean_flights.py``，
   带超时与退出码检查，失败时抛异常交给重试策略；
2. **取它产出的数据**：优先读 MySQL 表，也可以读它落地的
   ``flights_result_worker_*.json`` 结果文件（离线场景更实用）。

这样上游采集器保持原样，本项目把它纳入统一的采集编排：
配置外置、失败重试、超时控制、任务状态与耗时统计。
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from ...sources.base import RAW_FIELDS, SourceBatch
from ..base_collector import BaseCollector, CollectorTimeout

LOGGER = logging.getLogger("aerodata.ingestion.collectors.asean")


class AseanFlightsCollector(BaseCollector):
    """运行上游采集脚本并取回航班明细。"""

    collector_type = "asean_script"

    def __init__(self, config, state_store=None, retry_config=None, job_name: str = ""):
        super().__init__(config, state_store, retry_config, job_name)
        self.script_path = Path(config.script_path) if config.script_path else None
        self.result_file = Path(config.result_file) if config.result_file else None

    # -- 主流程 -----------------------------------------------------------
    def do_collect(self, since: date | None = None) -> SourceBatch:
        """跑上游脚本 → 取数据 → 归一成统一原始字段。"""
        if self.config.run_upstream and self.script_path:
            self._run_upstream()

        if self.config.read_mode == "json" and self.result_file:
            records = self._read_result_file()
            origin = f"json:{self.result_file.name}"
        else:
            records = self._read_mysql()
            origin = f"mysql:{self.config.table}"

        if since is not None:
            records = [r for r in records if self._date_of(r) >= since]

        return SourceBatch(
            source_name=self.name,
            records=records,
            origin=origin,
        )

    # -- 驱动上游 ---------------------------------------------------------
    def _run_upstream(self) -> None:
        """以子进程方式跑一轮上游采集。

        超时直接杀掉进程树——这是与线程超时不同的硬中断，
        因为 Playwright 会一直占着浏览器。
        """
        assert self.script_path is not None
        command = [self.config.python_executable or sys.executable, str(self.script_path)]
        command.extend(self.config.args or ())
        env = {**os.environ, **self.config.env}
        LOGGER.info("[asean] 启动上游采集器：%s", " ".join(command))

        started = datetime.now()
        try:
            completed = subprocess.run(  # noqa: S603 - 命令由配置构造，非外部输入
                command,
                env=env,
                cwd=str(self.script_path.parent),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.config.timeout_sec if self.config.timeout_sec > 0 else None,
            )
        except subprocess.TimeoutExpired as exc:
            raise CollectorTimeout(
                f"上游采集器超时（>{self.config.timeout_sec}s）：{self.script_path.name}"
            ) from exc

        elapsed = (datetime.now() - started).total_seconds()
        if completed.returncode != 0:
            tail = (completed.stderr or completed.stdout or "")[-800:]
            raise RuntimeError(
                f"上游采集器退出码 {completed.returncode}（耗时 {elapsed:.1f}s）：{tail}"
            )
        LOGGER.info("[asean] 上游采集器完成，耗时 %.1fs", elapsed)

    # -- 取数据 -----------------------------------------------------------
    def _read_mysql(self) -> list[dict[str, Any]]:
        """读上游采集器写入的 MySQL 表。"""
        from ...sources.mysql_collector import MySQLCollectorSource

        source = MySQLCollectorSource(
            settings_file=self.config.settings_file,
            settings_key=self.config.settings_key,
            table=self.config.table,
            name=self.name,
        )
        try:
            batch = source.fetch(None)
        finally:
            source.close()
        return batch.records

    def _read_result_file(self) -> list[dict[str, Any]]:
        """读上游落地的 JSON 结果文件。

        格式为 ``{"module":..., "generated_at":..., "count":..., "flights":[...]}``。
        采集器只写 ``flight_date`` 到 MySQL，结果文件里没有，
        这里用文件生成时间补上——与上游 ``DbWriter.build_values`` 的行为一致。
        """
        assert self.result_file is not None
        if not self.result_file.exists():
            raise FileNotFoundError(f"上游采集结果文件不存在: {self.result_file}")
        payload = json.loads(self.result_file.read_text(encoding="utf-8-sig"))
        flights = payload.get("flights") if isinstance(payload, dict) else payload
        if not isinstance(flights, list):
            raise ValueError(f"采集结果文件格式异常，缺少 flights 数组: {self.result_file}")

        generated_at = str(payload.get("generated_at") or "") if isinstance(payload, dict) else ""
        default_date = self._date_from_generated_at(generated_at)

        records: list[dict[str, Any]] = []
        for flight in flights:
            if not isinstance(flight, dict):
                continue
            record: dict[str, Any] = {field: "" for field in RAW_FIELDS}
            for key, value in flight.items():
                if key in record:
                    record[key] = "" if value is None else str(value)
            if not record.get("flight_date"):
                record["flight_date"] = default_date
            records.append(record)
        return records

    @staticmethod
    def _date_from_generated_at(generated_at: str) -> str:
        """从结果文件的生成时间推出航班日期。"""
        text = generated_at.replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M"):
            try:
                return datetime.strptime(text[:19], fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
        return date.today().isoformat()

    @staticmethod
    def _date_of(record: dict[str, Any]) -> date:
        """取记录里的航班日期，解析不了就当成最早（会被过滤掉）。"""
        text = str(record.get("flight_date") or "")[:10]
        try:
            return date.fromisoformat(text)
        except ValueError:
            return date.min
