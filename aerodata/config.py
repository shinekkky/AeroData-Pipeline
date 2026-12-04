"""配置加载。

配置来源优先级：显式传入的文件 > 环境变量 > ``config/config.json`` 默认值。
数据库口令只从环境变量或配置文件读取，绝不写进日志。
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = PROJECT_ROOT / "config" / "config.json"


@dataclass(frozen=True)
class DbConfig:
    """数据库连接配置。

    ``dialect`` 为 ``sqlite`` 时使用 ``path``；为 ``mysql`` 时使用
    host/port/user/password/database 五个字段。
    """

    dialect: str = "sqlite"
    path: str = "var/aerodata.db"
    host: str = "127.0.0.1"
    port: int = 3306
    user: str = "root"
    password: str = ""
    database: str = "aerodata"
    charset: str = "utf8mb4"

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DbConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def public_summary(self) -> dict[str, Any]:
        """用于日志展示的脱敏摘要。"""
        if self.dialect == "sqlite":
            return {"dialect": "sqlite", "path": self.path}
        return {
            "dialect": "mysql",
            "host": self.host,
            "port": self.port,
            "database": self.database,
            "user": self.user,
        }


@dataclass(frozen=True)
class SourceConfig:
    """采集源配置。

    ``type`` 可取 ``simulator`` / ``csv`` / ``mysql``：

    * ``simulator``  —— 基于真实航线清单的确定性仿真源（离线开发与演示用）
    * ``csv``       —— 读取采集器导出的 CSV / JSON 文件
    * ``mysql``     —— 直连采集器的 ``asean_flights_table``
    """

    type: str = "simulator"
    name: str = ""
    routes_file: str = ""
    path: str = ""
    table: str = "asean_flights_table"
    settings_file: str = ""
    settings_key: str = "db_config"
    days: int = 14
    seed: int = 20260101
    defect_rate: float = 0.06

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "SourceConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})


@dataclass(frozen=True)
class RetryConfig:
    """失败重试策略。

    ``max_attempts`` 含首次尝试，即 ``max_attempts=3`` 表示"最多试 3 次"。
    退避为指数型：``backoff_base_sec * multiplier ** (第几次失败)``，
    并封顶在 ``backoff_max_sec``。
    """

    max_attempts: int = 3
    backoff_base_sec: float = 2.0
    backoff_max_sec: float = 60.0
    multiplier: float = 2.0
    jitter: float = 0.1

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "RetryConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})

    def delay_for(self, attempt: int) -> float:
        """第 ``attempt`` 次失败后应等待的秒数（attempt 从 1 开始）。"""
        raw = self.backoff_base_sec * (self.multiplier ** max(0, attempt - 1))
        return min(raw, self.backoff_max_sec)


@dataclass(frozen=True)
class CollectorConfig:
    """单个采集器的外置配置。

    ``type`` 决定用哪个采集器实现：

    * ``asean_script`` —— 调用上游 ``asean_flights.py`` 跑一轮采集
    * ``mysql``       —— 直接读采集器写入的 MySQL 表
    * ``csv``         —— 读采集器导出的 CSV / JSON 文件
    * ``simulator``    —— 基于真实航线清单的确定性仿真（离线开发用）
    """

    name: str = ""
    type: str = "simulator"
    enabled: bool = True
    timeout_sec: int = 600
    # asean_script
    script_path: str = ""
    python_executable: str = "python"
    args: tuple[str, ...] = ()
    env: dict[str, str] = field(default_factory=dict)
    result_file: str = ""
    run_upstream: bool = True
    # mysql / csv
    settings_file: str = ""
    settings_key: str = "db_config"
    table: str = "asean_flights_table"
    path: str = ""
    read_mode: str = "mysql"
    # simulator
    routes_file: str = ""
    days: int = 14
    seed: int = 20260101
    defect_rate: float = 0.06

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "CollectorConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        kwargs = {k: v for k, v in raw.items() if k in known}
        if "args" in kwargs and isinstance(kwargs["args"], list):
            kwargs["args"] = tuple(str(a) for a in kwargs["args"])
        if "env" in kwargs and isinstance(kwargs["env"], dict):
            kwargs["env"] = {str(k): str(v) for k, v in kwargs["env"].items()}
        return cls(**kwargs)


@dataclass(frozen=True)
class ScheduleJobConfig:
    """一条调度任务。"""

    name: str = ""
    collector: str = ""
    cron: str = "0 2 * * *"
    incremental: bool = True
    enabled: bool = True

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ScheduleJobConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in raw.items() if k in known})


@dataclass(frozen=True)
class ScheduleConfig:
    """调度配置（APScheduler）。"""

    enabled: bool = False
    timezone: str = "Asia/Shanghai"
    misfire_grace_sec: int = 300
    coalesce: bool = True
    max_instances: int = 1
    jobs: tuple[ScheduleJobConfig, ...] = ()

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "ScheduleConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        kwargs = {k: v for k, v in raw.items() if k in known}
        if "jobs" in kwargs:
            kwargs["jobs"] = tuple(
                ScheduleJobConfig.from_dict(j) for j in (kwargs["jobs"] or [])
            )
        return cls(**kwargs)


@dataclass(frozen=True)
class IngestionConfig:
    """采集层整体配置（全部外置到 config 文件，不写死在代码里）。"""

    enabled: bool = True
    log_dir: str = "logs"
    log_level: str = "INFO"
    default_timeout_sec: int = 600
    retry: RetryConfig = field(default_factory=RetryConfig)
    collectors: tuple[CollectorConfig, ...] = ()
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "IngestionConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        kwargs = {k: v for k, v in raw.items() if k in known}
        if "retry" in kwargs:
            kwargs["retry"] = RetryConfig.from_dict(kwargs["retry"])
        if "schedule" in kwargs:
            kwargs["schedule"] = ScheduleConfig.from_dict(kwargs["schedule"])
        if "collectors" in kwargs:
            kwargs["collectors"] = tuple(
                CollectorConfig.from_dict(c) for c in (kwargs["collectors"] or [])
            )
        return cls(**kwargs)

    def collector_by_name(self, name: str) -> CollectorConfig | None:
        for collector in self.collectors:
            if collector.name == name:
                return collector
        return None


@dataclass(frozen=True)
class PipelineConfig:
    """流水线整体配置。"""

    source: SourceConfig = field(default_factory=SourceConfig)
    db: DbConfig = field(default_factory=DbConfig)
    ingestion: IngestionConfig = field(default_factory=IngestionConfig)
    reports_dir: str = "reports"
    data_dir: str = "data"
    delay_threshold_min: int = 15
    early_threshold_min: int = 5
    max_flight_duration_min: int = 20 * 60
    min_flight_duration_min: int = 30
    #: 业务日期下限，早于此日期视为无效（不进运营统计、不推进水位）。
    flight_date_min: str = "2000-01-01"
    #: 允许的未来航班日期窗口（天）。晚于 ``today + future_date_days`` 视为无效。
    future_date_days: int = 30
    #: 增量回溯窗口（天）。每次增量从"上次成功水位 - lookback_days"开始重读，
    #: 用于吸收晚到数据与状态更新；0 表示只读水位之后的新日期。
    #: 注意：回溯窗口只能覆盖有限天数，不能替代基于变更日志的 CDC。
    lookback_days: int = 3

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "PipelineConfig":
        raw = raw or {}
        known = {f for f in cls.__dataclass_fields__}
        kwargs = {k: v for k, v in raw.items() if k in known}
        if "source" in kwargs:
            kwargs["source"] = SourceConfig.from_dict(kwargs["source"])
        if "db" in kwargs:
            kwargs["db"] = DbConfig.from_dict(kwargs["db"])
        if "ingestion" in kwargs:
            kwargs["ingestion"] = IngestionConfig.from_dict(kwargs["ingestion"])
        return cls(**kwargs)


def load_config(path: str | Path | None = None) -> PipelineConfig:
    """读取配置文件并套用环境变量覆盖。"""
    cfg_path = Path(path) if path else DEFAULT_CONFIG_PATH
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = json.loads(cfg_path.read_text(encoding="utf-8-sig"))

    raw.setdefault("db", {})
    raw["db"].setdefault("path", "var/aerodata.db")
    raw.setdefault("source", {})
    raw["source"].setdefault("routes_file", "data/reference/routes_daily.json")

    _apply_env(raw)
    config = PipelineConfig.from_dict(raw)
    return _resolve_paths(config)


def _resolve_paths(config: PipelineConfig) -> PipelineConfig:
    """把配置里的相对路径解析为相对项目根目录的绝对路径。"""
    from dataclasses import replace

    db = config.db
    if db.dialect == "sqlite" and not Path(db.path).is_absolute():
        db = replace(db, path=str(PROJECT_ROOT / db.path))

    source = config.source
    changes: dict[str, Any] = {}
    if source.routes_file and not Path(source.routes_file).is_absolute():
        changes["routes_file"] = str(PROJECT_ROOT / source.routes_file)
    if source.path and not Path(source.path).is_absolute():
        changes["path"] = str(PROJECT_ROOT / source.path)
    if source.settings_file and not Path(source.settings_file).is_absolute():
        changes["settings_file"] = str(PROJECT_ROOT / source.settings_file)
    if changes:
        source = replace(source, **changes)

    reports_dir = config.reports_dir
    if reports_dir and not Path(reports_dir).is_absolute():
        reports_dir = str(PROJECT_ROOT / reports_dir)

    ingestion = _resolve_ingestion_paths(config.ingestion)

    return replace(config, db=db, source=source, reports_dir=reports_dir, ingestion=ingestion)


def _resolve_ingestion_paths(ingestion: IngestionConfig) -> IngestionConfig:
    """采集层里的相对路径同样按项目根目录解析。"""
    from dataclasses import replace

    def _abs(value: str) -> str:
        if value and not Path(value).is_absolute():
            return str(PROJECT_ROOT / value)
        return value

    log_dir = _abs(ingestion.log_dir) if ingestion.log_dir else ingestion.log_dir

    collectors: list[CollectorConfig] = []
    for collector in ingestion.collectors:
        collectors.append(
            replace(
                collector,
                script_path=_abs(collector.script_path),
                settings_file=_abs(collector.settings_file),
                result_file=_abs(collector.result_file),
                path=_abs(collector.path),
                routes_file=_abs(collector.routes_file),
            )
        )

    return replace(ingestion, log_dir=log_dir, collectors=tuple(collectors))


def _apply_env(raw: dict[str, Any]) -> None:
    """环境变量覆盖（便于在服务器上切换到 MySQL 而不改动配置文件）。"""
    db = raw["db"]
    if os.getenv("AERODATA_DB_DIALECT"):
        db["dialect"] = os.environ["AERODATA_DB_DIALECT"]
    for env_key, field_name in (
        ("AERODATA_DB_HOST", "host"),
        ("AERODATA_DB_USER", "user"),
        ("AERODATA_DB_PASSWORD", "password"),
        ("AERODATA_DB_NAME", "database"),
    ):
        if os.getenv(env_key):
            db[field_name] = os.environ[env_key]
    if os.getenv("AERODATA_DB_PORT"):
        db["port"] = int(os.environ["AERODATA_DB_PORT"])
    if os.getenv("AERODATA_DB_PATH"):
        db["path"] = os.environ["AERODATA_DB_PATH"]

    src = raw["source"]
    if os.getenv("AERODATA_SOURCE"):
        src["type"] = os.environ["AERODATA_SOURCE"]
