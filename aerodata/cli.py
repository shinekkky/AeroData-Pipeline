"""命令行入口。

    python -m aerodata.cli init-db          # 建表 + 装载维度
    python -m aerodata.cli run               # 跑一次 ETL（含质量检查与报告）
    python -m aerodata.cli run --incremental # 增量跑
    python -m aerodata.cli ingest <name>     # 按配置跑采集器（含重试/超时/状态）
    python -m aerodata.cli schedule          # 启动调度器
    python -m aerodata.cli monitor           # 跑一次监控巡检
    python -m aerodata.cli quarantine        # 查看异常隔离区
    python -m aerodata.cli quarantine --requeue  # 修复维表后重放
    python -m aerodata.cli report            # 只生成质量报告
    python -m aerodata.cli stats             # 看各表行数
    python -m aerodata.cli lineage           # 看数据血缘
    python -m aerodata.cli schema-check      # 检测表结构变化
    python -m aerodata.cli query "SELECT ..."# 查数
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

from .config import PROJECT_ROOT, PipelineConfig, load_config
from .db.engine import Database
from .db.schema import create_all
from .dimensions import load_dimensions
from .etl.pipeline import EtlPipeline
from .quality.report import build_report, write_report
from .sources.base import FlightSource

DEFAULT_ROUTES = PROJECT_ROOT / "data" / "reference" / "routes_daily.json"


# ---------------------------------------------------------------------------
# 采集源构建
# ---------------------------------------------------------------------------
def build_source(config: PipelineConfig) -> FlightSource:
    src = config.source
    kind = (src.type or "simulator").lower()

    if kind == "simulator":
        from .sources.simulator import SimulatorSource

        return SimulatorSource(
            routes_file=src.routes_file or DEFAULT_ROUTES,
            days=src.days,
            seed=src.seed,
            defect_rate=src.defect_rate,
            name=src.name or "simulator",
        )

    if kind == "csv":
        from .sources.csv_files import CsvFileSource

        if not src.path:
            raise SystemExit("使用 --source csv 时必须提供 source.path")
        return CsvFileSource(src.path, name=src.name or "csv")

    if kind == "mysql":
        from .sources.mysql_collector import MySQLCollectorSource

        if not src.settings_file:
            raise SystemExit("使用 --source mysql 时必须提供 source.settings_file")
        return MySQLCollectorSource(
            settings_file=src.settings_file,
            settings_key=src.settings_key,
            table=src.table,
            name=src.name or None,
        )

    raise SystemExit(f"未知的采集源类型: {kind}（可选 simulator / csv / mysql）")


# ---------------------------------------------------------------------------
# 子命令
# ---------------------------------------------------------------------------
def cmd_init_db(args: argparse.Namespace, config: PipelineConfig) -> int:
    with Database(config.db).connect() as db:
        statements = create_all(db)
        print(f"[init-db] 已创建/确认 {len(statements)} 条建表/补列/建索引语句（{config.db.dialect}）")
        # 旧库升级：把超范围的旧 DWD 日期标为无效（可重复执行）
        from .layers.rebuild import backfill_legacy_date_flags

        marked = backfill_legacy_date_flags(db, config)
        if marked:
            print(f"[init-db] 日期治理: {marked} 条超范围旧记录标记为 date_valid=0")
        counts = load_dimensions(db, config.source.routes_file or DEFAULT_ROUTES)
        for name, count in counts.items():
            print(f"[init-db] {name}: 写入 {count} 行")
        # 血缘与分区基线同步一次，后续由 sync 命令维护
        from .metadata.lineage import sync_lineage
        from .metadata.metric_catalog import sync_metric_catalog
        from .metadata.schema_tracker import detect_changes

        edges = sync_lineage(db)
        print(f"[init-db] 数据血缘: 登记 {edges} 条上下游关系")
        metrics = sync_metric_catalog(db)
        print(f"[init-db] 指标目录: 同步 {metrics} 个指标")
        report = detect_changes(db)
        if report.baseline_created:
            print(f"[init-db] Schema 基线: 建立 {len(report.baseline_created)} 张表的结构快照")
    return 0


def cmd_run(args: argparse.Namespace, config: PipelineConfig) -> int:
    since = date.fromisoformat(args.since) if args.since else None
    with Database(config.db).connect() as db:
        had_tables = db.table_exists("dwd_flight")
        # 每次运行都执行一次幂等建表/补列：新库直接初始化，
        # 旧库自动补上本轮新增的统计列（只加列，不改历史列）。
        create_all(db)
        if not had_tables:
            print("[run] 未检测到数仓表，已自动初始化")
            load_dimensions(db, config.source.routes_file or DEFAULT_ROUTES)

        source = build_source(config)
        pipeline = EtlPipeline(db, config, source)
        result = pipeline.run(incremental=args.incremental, since=since)

        print(f"[run] 批次 {result.batch_id} 状态 {result.status} 耗时 {result.duration_sec}s")
        print(
            f"[run] 源端 {result.source_row_cnt} 条（批内完全重复 {result.source_duplicate_cnt} 条）"
            f" -> ODS 新增 {result.ods_new_cnt} / 幂等跳过 {result.ods_skip_cnt}"
        )
        print(
            f"[run] DWD 新增 {result.dwd_insert_cnt} / 更新 {result.dwd_update_cnt} / "
            f"未变化 {result.dwd_unchanged_cnt} / 批内去重 {result.dwd_skip_cnt}"
        )
        print(
            f"[run] 质量异常观测 {result.anomaly_cnt} 条"
            f"（清洗 {result.transform_anomaly_cnt} / 行级 {result.row_anomaly_cnt} / "
            f"批级 {result.batch_anomaly_cnt}），入库 {result.anomaly_persisted_cnt} 条"
        )
        print(
            f"[run] 规则结论 PASS {result.rule_pass_cnt} / WARN {result.rule_warn_cnt} / "
            f"FAIL {result.rule_fail_cnt} / SKIPPED {result.rule_skip_cnt}"
            "（SKIPPED = 未评估：外部真值缺失或本批次无记录）"
        )
        print(
            f"[run] DWS 日汇总 {result.dws_daily_cnt} 行，航线 {result.dws_route_cnt} 行，"
            f"航司 {result.dws_airline_cnt} 行，机场 {result.dws_airport_cnt} 行，"
            f"区域 {result.dws_region_cnt} 行"
        )
        print(f"[run] ADS 应用层写入 {result.ads_row_cnt} 行")
        print(
            f"[run] 隔离区新增问题 {result.quarantine_cnt} 条，实际登记 {result.quarantine_persisted_cnt} 条"
            "（同一 OPEN 问题跨批不重复登记；修复维表映射后可执行 quarantine --requeue 重放）"
        )
        print(
            f"[run] 水位 {result.watermark_date or '未推进'}，"
            f"{'已推进' if result.watermark_advanced else '保持不变'}，"
            f"累计 ODS 行数 {result.watermark_total_rows}"
        )
        for message in result.log_errors:
            print(f"[run][warn] {message}", file=sys.stderr)

        if not args.no_report:
            report = build_report(db, batch_id=result.batch_id, top_n=args.top)
            json_path, md_path = write_report(report, Path(config.reports_dir), prefix=result.batch_id)
            print(f"[run] 质量报告: {md_path} / {json_path}")
    return 0


def cmd_report(args: argparse.Namespace, config: PipelineConfig) -> int:
    with Database(config.db).connect() as db:
        report = build_report(db, batch_id=args.batch_id, top_n=args.top)
        prefix = args.batch_id or f"quality_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
        json_path, md_path = write_report(report, Path(config.reports_dir), prefix=prefix)
    print(f"[report] 已生成 {md_path} / {json_path}")
    return 0


def cmd_reset_db(args: argparse.Namespace, config: PipelineConfig) -> int:
    """清空数仓（本地演示用）。MySQL 模式下只删表不删库。"""
    from .db.schema import drop_all

    with Database(config.db).connect() as db:
        drop_all(db)
    print("[reset-db] 已清空本地数仓表结构")
    return 0


def cmd_stats(args: argparse.Namespace, config: PipelineConfig) -> int:
    with Database(config.db).connect() as db:
        from .db.schema import ALL_TABLES

        payload: dict[str, Any] = {}
        for table in ALL_TABLES:
            try:
                payload[table.name] = db.count(table.name)
            except Exception:  # noqa: BLE001
                payload[table.name] = None
        batch = db.fetch_one("SELECT * FROM etl_batch_log ORDER BY started_at DESC LIMIT 1")
        print(json.dumps({"tables": payload, "last_batch": batch}, ensure_ascii=False, indent=2, default=str))
    return 0


def cmd_query(args: argparse.Namespace, config: PipelineConfig) -> int:
    sql = args.sql.strip()
    if not sql.lower().startswith(("select", "show", "describe", "with")):
        raise SystemExit("query 只允许只读语句（SELECT / SHOW / DESCRIBE / WITH）")
    with Database(config.db).connect() as db:
        rows = db.fetch_all(sql)
    if not rows:
        print("（无结果）")
        return 0
    print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
    return 0


# ---------------------------------------------------------------------------
# 采集层
# ---------------------------------------------------------------------------
def cmd_ingest(args: argparse.Namespace, config: PipelineConfig) -> int:
    """按配置跑采集器（含超时、重试、任务状态记录），可选顺带入仓。"""
    from .ingestion.logging_setup import setup_ingestion_logging
    from .ingestion.runner import run_ingestion

    setup_ingestion_logging(
        config.ingestion.log_dir or "logs", config.ingestion.log_level or "INFO"
    )

    names = [args.collector] if args.collector else [c.name for c in config.ingestion.collectors]
    if not names:
        print("[ingest] 配置里没有采集器（ingestion.collectors 为空）")
        return 1

    exit_code = 0
    with Database(config.db).connect() as db:
        for name in names:
            result = run_ingestion(
                db,
                config,
                name,
                incremental=args.incremental,
                skip_etl=args.no_etl,
            )
            print(f"[ingest] {name}: {result.status}，取数 {result.source_row_cnt} 行，"
                  f"耗时 {result.collection_duration_ms} ms，尝试 {result.attempts} 次")
            if result.etl:
                print(
                    f"[ingest] {name}: ETL {result.etl.status}，"
                    f"ODS 新增 {result.etl.ods_new_cnt}，DWD 新增 {result.etl.dwd_insert_cnt}，"
                    f"质量规则 FAIL {result.etl.rule_fail_cnt} / WARN {result.etl.rule_warn_cnt}"
                )
            if result.error:
                print(f"[ingest] {name}: 失败原因 {result.error}")
                exit_code = 1
    return exit_code


def cmd_schedule(args: argparse.Namespace, config: PipelineConfig) -> int:
    """启动调度器。"""
    from .ingestion.logging_setup import setup_ingestion_logging
    from .ingestion.runner import run_ingestion
    from .ingestion.scheduler import APSCHEDULER_AVAILABLE, JobScheduler

    setup_ingestion_logging(
        config.ingestion.log_dir or "logs", config.ingestion.log_level or "INFO"
    )

    if not APSCHEDULER_AVAILABLE:
        print("[schedule] 未安装 APScheduler，无法启动调度。请执行：pip install apscheduler")
        print("[schedule] 仍可查看已配置的任务：")
        for job in config.ingestion.schedule.jobs:
            print(f"  {job.name}: cron={job.cron}, 采集器={job.collector}")
        return 1

    from .db.engine import Database

    scheduler = JobScheduler(config.ingestion.schedule)
    scheduler.start()
    try:
        with Database(config.db).connect() as db:
            for job in config.ingestion.schedule.jobs:
                if not job.enabled:
                    continue

                def _make_handler(job_name: str, incremental: bool):
                    def _handler() -> None:
                        with Database(config.db).connect() as db:
                            run_ingestion(db, config, job_name, incremental=incremental)

                    return _handler

                scheduler.add_job(job, _make_handler(job.name, job.incremental))
            print(f"[schedule] 已启动，{len(scheduler._jobs)} 个任务在调度中（Ctrl+C 退出）")
            if args.once:
                return 0
            import time

            while True:
                time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\n[schedule] 收到中断信号，正在停止")
    finally:
        scheduler.shutdown()
    return 0


def cmd_collectors(args: argparse.Namespace, config: PipelineConfig) -> int:
    """列出已配置的采集器与调度任务。"""
    payload = {
        "collectors": [
            {
                "name": c.name,
                "type": c.type,
                "enabled": c.enabled,
                "timeout_sec": c.timeout_sec,
                "script_path": c.script_path,
                "settings_file": c.settings_file,
                "table": c.table,
                "path": c.path,
                "read_mode": c.read_mode,
            }
            for c in config.ingestion.collectors
        ],
        "schedule": {
            "enabled": config.ingestion.schedule.enabled,
            "timezone": config.ingestion.schedule.timezone,
            "jobs": [
                {
                    "name": j.name,
                    "collector": j.collector,
                    "cron": j.cron,
                    "incremental": j.incremental,
                    "enabled": j.enabled,
                }
                for j in config.ingestion.schedule.jobs
            ],
        },
        "retry": {
            "max_attempts": config.ingestion.retry.max_attempts,
            "backoff_base_sec": config.ingestion.retry.backoff_base_sec,
            "backoff_max_sec": config.ingestion.retry.backoff_max_sec,
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return 0


# ---------------------------------------------------------------------------
# 监控
# ---------------------------------------------------------------------------
def cmd_monitor(args: argparse.Namespace, config: PipelineConfig) -> int:
    """跑一次监控巡检。"""
    from .monitoring import MonitorConfig, run_inspection

    monitor_cfg = MonitorConfig(
        lookback_days=args.lookback,
        success_rate_threshold=args.min_success_rate,
        lag_threshold_days=args.max_lag_days,
    )
    with Database(config.db).connect() as db:
        result = run_inspection(db, monitor_cfg, persist=not args.no_persist)

        if args.json:
            print(json.dumps(result.as_dict(), ensure_ascii=False, indent=2, default=str))
            return 0

        print(f"[monitor] 巡检时间 {result.monitoring.check_time}\n")
        groups = ("ingestion", "quality", "freshness")
        titles = {"ingestion": "采集监控", "quality": "质量监控", "freshness": "时效监控"}
        for group in groups:
            metrics = result.monitoring.by_group(group)
            if not metrics:
                continue
            print(f"-- {titles[group]} --")
            for metric in metrics:
                marker = {"OK": "[OK]", "WARN": "[!!]", "ALERT": "[XX]"}.get(
                    metric.status, "[  ]"
                )
                value = "-" if metric.value is None else metric.value
                unit = metric.unit
                threshold = ""
                if metric.threshold is not None:
                    threshold = f"（阈值 {metric.threshold}{unit}）"
                print(f"  {marker} {metric.name}: {value}{unit}{threshold}  {metric.message}")
            print()

        triggered = result.alerts.triggered
        resolved = result.alerts.resolved
        print(f"[monitor] 告警：新增 {len(triggered)}，恢复 {len(resolved)}，"
              f"持续 {len(result.alerts.unchanged)}")
        for alert in triggered:
            print(f"  [XX] [{alert.severity}] {alert.metric_group}/{alert.metric_name}: {alert.message}")
    return 1 if result.alerts.triggered else 0


def cmd_alerts(args: argparse.Namespace, config: PipelineConfig) -> int:
    """查看 / 确认 / 关闭告警。"""
    from .monitoring import AlertManager

    with Database(config.db).connect() as db:
        manager = AlertManager(db, notifiers=[])
        if args.ack:
            ok = manager.acknowledge(args.ack)
            print(f"[alerts] 已确认 {args.ack}" if ok else f"[alerts] 未找到待确认告警 {args.ack}")
            return 0 if ok else 1
        alerts = manager.list_alerts(status=args.status, limit=args.limit)
        if not alerts:
            print("（无告警）")
            return 0
        for alert in alerts:
            print(
                f"[{alert['status']}] {alert['severity']} {alert['metric_group']}/"
                f"{alert['metric_name']}: {alert['message']}  ({alert['triggered_at']})"
            )
    return 0


# ---------------------------------------------------------------------------
# 元数据
# ---------------------------------------------------------------------------
def cmd_lineage(args: argparse.Namespace, config: PipelineConfig) -> int:
    """查数据血缘。"""
    from .metadata.lineage import (
        LINEAGE_EDGES,
        format_lineage_table,
        impact_analysis,
        sync_lineage,
        trace_downstream,
        trace_upstream,
    )

    with Database(config.db).connect() as db:
        sync_lineage(db)

    if args.table:
        print(f"── {args.table} 的上游 ──")
        upstream = trace_upstream(args.table)
        print("、".join(upstream) if upstream else "（无）")
        print(f"\n── {args.table} 的下游 ──")
        downstream = trace_downstream(args.table)
        print("、".join(downstream) if downstream else "（无）")
        impact = impact_analysis(args.table)
        print(f"\n影响级别：{impact['impact_level']}")
        return 0

    print(format_lineage_table(LINEAGE_EDGES))
    return 0


def cmd_schema_check(args: argparse.Namespace, config: PipelineConfig) -> int:
    """检测表结构变化。"""
    from .metadata.schema_tracker import detect_changes, list_changes

    with Database(config.db).connect() as db:
        report = detect_changes(db)
        if report.baseline_created:
            print(f"[schema] 建立 {len(report.baseline_created)} 张表的结构基线")
        if report.changes:
            print(f"[schema] 检测到 {len(report.changes)} 处结构变化：")
            for change in report.changes:
                print(f"  [XX] {change.describe()}")
            return 1
        print(f"[schema] 结构无变化（{len(report.unchanged_tables)} 张表已核对）")
        history = list_changes(db, limit=args.limit)
        if history:
            print("\n历史变更：")
            for row in history:
                print(
                    f"  {row['detected_at']} {row['table_name']}.{row['column_name']} "
                    f"{row['change_type']}: {row['old_value']} → {row['new_value']}"
                )
    return 0


def cmd_sync(args: argparse.Namespace, config: PipelineConfig) -> int:
    """同步元数据：血缘、Schema 快照、分区登记。"""
    from .metadata.lineage import sync_lineage
    from .metadata.metric_catalog import sync_metric_catalog
    from .metadata.partitions import partition_stats, sync_partitions
    from .metadata.schema_tracker import detect_changes

    with Database(config.db).connect() as db:
        edges = sync_lineage(db)
        print(f"[sync] 血缘：{edges} 条")
        metrics = sync_metric_catalog(db)
        print(f"[sync] 指标目录：{metrics} 个")
        partitions = sync_partitions(db)
        print(f"[sync] 分区：登记 {len(partitions)} 个")
        stats = partition_stats(db)
        for table, bucket in sorted(stats.items()):
            print(
                f"  {table}: {bucket['partition_cnt']} 个分区 / {bucket['row_count']} 行 "
                f"({bucket['oldest']} ~ {bucket['newest']})"
            )
        report = detect_changes(db)
        if report.changes:
            print(f"[sync] Schema 变化 {len(report.changes)} 处：")
            for change in report.changes:
                print(f"  [XX] {change.describe()}")
        else:
            print(f"[sync] Schema 无变化")
    return 0


def cmd_metrics(args: argparse.Namespace, config: PipelineConfig) -> int:
    """查看统一指标目录。"""
    from .metadata.metric_catalog import load_metric_catalog, sync_metric_catalog

    with Database(config.db).connect() as db:
        create_all(db)
        sync_metric_catalog(db)
        rows = load_metric_catalog(db, owner_layer=args.layer)

    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2, default=str))
        return 0
    if not rows:
        print("（指标目录为空）")
        return 0
    print(f"{'指标ID':<32}{'层':<5}{'指标名':<18}公式")
    print("-" * 100)
    for row in rows:
        print(
            f"{row['metric_id']:<32}{row['owner_layer']:<5}"
            f"{row['metric_name']:<18}{row['calculation_formula']}"
        )
    print(f"\n共 {len(rows)} 个指标；用 --json 查看完整口径。")
    return 0


def cmd_model_check(args: argparse.Namespace, config: PipelineConfig) -> int:
    """执行数仓模型一致性审计。"""
    from .metadata.model_audit import format_audit_report, run_model_audit

    dates = [date.fromisoformat(item) for item in (args.date or [])]
    with Database(config.db).connect() as db:
        create_all(db)
        report = run_model_audit(db, dates=dates or None)
    if args.json:
        print(json.dumps(report.as_dict(), ensure_ascii=False, indent=2, default=str))
    else:
        print(format_audit_report(report))
    return 0 if report.ok else 1


def cmd_rebuild_agg(args: argparse.Namespace, config: PipelineConfig) -> int:
    """按日期重算全部 DWS / ADS（历史回填 / 维度属性刷新）。"""
    from .layers.rebuild import (
        backfill_legacy_date_flags,
        dates_in_dwd,
        filter_valid_rebuild_dates,
        rebuild_aggregates,
    )

    with Database(config.db).connect() as db:
        create_all(db)
        # 旧库升级：先修正超范围旧记录的日期标记，再做全量重算
        backfill_legacy_date_flags(db, config)
        if args.date:
            dates = [date.fromisoformat(args.date)]
        else:
            dates = dates_in_dwd(db)
            if args.since:
                since = date.fromisoformat(args.since)
                dates = [item for item in dates if item >= since]
            if args.until:
                until = date.fromisoformat(args.until)
                dates = [item for item in dates if item <= until]
        requested = list(dates)
        dates = filter_valid_rebuild_dates(requested, config)
        skipped = len(set(requested)) - len(dates)
        if skipped:
            print(f"[rebuild] 已跳过 {skipped} 个超出业务日期范围的日期")
        counts = rebuild_aggregates(db, dates, config)

    if args.json:
        print(json.dumps({"date_cnt": len(dates), "counts": counts}, ensure_ascii=False, indent=2))
        return 0
    print(f"[rebuild] 重算 {len(dates)} 个日期：{dates[0] if dates else '-'} ~ {dates[-1] if dates else '-'}")
    for table, count in counts.items():
        print(f"[rebuild] {table}: {count} 行")
    return 0


def cmd_quarantine(args: argparse.Namespace, config: PipelineConfig) -> int:
    """查看隔离区，或在修复维表映射后重放。"""
    from .quality.quarantine import list_quarantine, requeue_quarantine

    with Database(config.db).connect() as db:
        if args.requeue:
            result = requeue_quarantine(
                db,
                config,
                batch_id=args.batch_id,
                limit=args.limit,
                rebuild=not args.no_rebuild,
            )
            print(
                f"[quarantine] 检查 {result.checked} 条，重放成功 {result.resolved} 条，"
                f"仍待处理 {result.still_open} 条"
            )
            if result.affected_dates:
                print(f"[quarantine] 已重算日期: {', '.join(result.affected_dates)}")
            return 0

        rows = list_quarantine(db, status=args.status, limit=args.limit)
        if not rows:
            print("（隔离区为空）")
            return 0
        by_type: dict[str, int] = {}
        for row in rows:
            by_type[row["error_type"]] = by_type.get(row["error_type"], 0) + 1
            print(
                f"[{row['status']}] #{row['quarantine_id']} {row['error_type']} "
                f"batch={row['batch_id']}  {row['error_reason']}"
            )
        print(f"\n[quarantine] 共 {len(rows)} 条；按类型: {by_type}")
        print("[quarantine] 修复 dim_airport / dim_airline 后执行 init-db 重新装载维表，"
              "再执行 quarantine --requeue 重放")
    return 0


def cmd_dashboard(args: argparse.Namespace, config: PipelineConfig) -> int:
    """启动 Streamlit 监控看板。"""
    try:
        import streamlit  # noqa: F401
    except ImportError:
        print("[dashboard] 未安装 Streamlit，无法启动看板。请执行：pip install streamlit")
        return 1

    import subprocess

    script = Path(PROJECT_ROOT) / "aerodata" / "monitoring" / "dashboard.py"
    command = [
        sys.executable,
        "-m",
        "streamlit",
        "run",
        str(script),
        "--server.port",
        str(args.port),
    ]
    print(f"[dashboard] 启动看板：{' '.join(command)}")
    return int(subprocess.call(command, cwd=str(PROJECT_ROOT)))


# ---------------------------------------------------------------------------
# 参数解析
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="aerodata", description="航空数据治理与数仓分层 ETL 流水线"
    )
    parser.add_argument("--config", default=None, help="配置文件路径（默认 config/config.json）")
    sub = parser.add_subparsers(dest="command", required=True)

    p_init = sub.add_parser("init-db", help="建表并装载维度数据")
    p_init.set_defaults(func=cmd_init_db)

    p_reset = sub.add_parser("reset-db", help="清空本地数仓（演示用）")
    p_reset.set_defaults(func=cmd_reset_db)

    p_run = sub.add_parser("run", help="执行一次 ETL 流水线")
    p_run.add_argument("--source", choices=["simulator", "csv", "mysql"], default=None, help="采集源类型")
    p_run.add_argument("--days", type=int, default=None, help="仿真源生成天数")
    p_run.add_argument("--seed", type=int, default=None, help="仿真源随机种子")
    p_run.add_argument("--defect-rate", type=float, default=None, help="脏数据注入比例")
    p_run.add_argument("--path", default=None, help="CSV 源目录/文件路径")
    p_run.add_argument("--settings-file", default=None, help="MySQL 源配置文件")
    p_run.add_argument("--table", default=None, help="MySQL 源表名")
    p_run.add_argument("--incremental", action="store_true", help="按水位增量处理")
    p_run.add_argument("--since", default=None, help="起始日期 YYYY-MM-DD")
    p_run.add_argument("--top", type=int, default=10, help="报告 TOP N")
    p_run.add_argument("--no-report", action="store_true", help="不生成质量报告")
    p_run.set_defaults(func=cmd_run)

    p_report = sub.add_parser("report", help="生成数据质量报告")
    p_report.add_argument("--batch-id", default=None, help="只统计指定批次")
    p_report.add_argument("--top", type=int, default=10)
    p_report.set_defaults(func=cmd_report)

    p_stats = sub.add_parser("stats", help="查看各表行数与最近批次")
    p_stats.set_defaults(func=cmd_stats)

    p_query = sub.add_parser("query", help="执行只读 SQL")
    p_query.add_argument("sql")
    p_query.set_defaults(func=cmd_query)

    # -- 采集层 ---------------------------------------------------------
    p_ingest = sub.add_parser("ingest", help="按配置跑采集器（含重试/超时/状态记录）")
    p_ingest.add_argument("collector", nargs="?", default=None, help="采集器名（缺省跑全部）")
    p_ingest.add_argument("--incremental", action="store_true", help="按水位增量采集")
    p_ingest.add_argument("--no-etl", action="store_true", help="只采集，不入仓")
    p_ingest.set_defaults(func=cmd_ingest)

    p_collectors = sub.add_parser("collectors", help="列出已配置的采集器与调度任务")
    p_collectors.set_defaults(func=cmd_collectors)

    p_schedule = sub.add_parser("schedule", help="启动调度器（APScheduler）")
    p_schedule.add_argument("--once", action="store_true", help="只注册任务不常驻")
    p_schedule.add_argument("--interval", type=int, default=30, help="轮询间隔（秒）")
    p_schedule.set_defaults(func=cmd_schedule)

    # -- 监控 -----------------------------------------------------------
    p_monitor = sub.add_parser("monitor", help="跑一次监控巡检")
    p_monitor.add_argument("--lookback", type=int, default=7, help="回看天数")
    p_monitor.add_argument("--min-success-rate", type=float, default=95.0, help="采集成功率下限(百分数)")
    p_monitor.add_argument("--max-lag-days", type=float, default=2.0, help="数据滞后上限(天)")
    p_monitor.add_argument("--json", action="store_true", help="输出 JSON")
    p_monitor.add_argument("--no-persist", action="store_true", help="不落库指标快照")
    p_monitor.set_defaults(func=cmd_monitor)

    p_alerts = sub.add_parser("alerts", help="查看 / 确认告警")
    p_alerts.add_argument("--status", default=None, help="按状态过滤（OPEN/RESOLVED/...）")
    p_alerts.add_argument("--limit", type=int, default=50)
    p_alerts.add_argument("--ack", default=None, help="确认指定 alert_key")
    p_alerts.set_defaults(func=cmd_alerts)

    # -- 元数据 ---------------------------------------------------------
    p_lineage = sub.add_parser("lineage", help="查数据血缘")
    p_lineage.add_argument("--table", default=None, help="查某张表的上下游")
    p_lineage.set_defaults(func=cmd_lineage)

    p_schema = sub.add_parser("schema-check", help="检测表结构变化")
    p_schema.add_argument("--limit", type=int, default=20, help="历史变更条数")
    p_schema.set_defaults(func=cmd_schema_check)

    p_sync = sub.add_parser("sync", help="同步血缘/Schema/分区/指标目录元数据")
    p_sync.set_defaults(func=cmd_sync)

    p_metrics = sub.add_parser("metrics", help="查看统一指标目录")
    p_metrics.add_argument("--layer", default=None, help="按所属层过滤（DWD/DWS/ADS/DIM）")
    p_metrics.add_argument("--json", action="store_true", help="输出 JSON")
    p_metrics.set_defaults(func=cmd_metrics)

    p_model = sub.add_parser("model-check", help="数仓模型一致性审计（维度/事实/汇总对账）")
    p_model.add_argument("--date", action="append", default=None, help="只对账指定日期，可重复")
    p_model.add_argument("--json", action="store_true", help="输出 JSON")
    p_model.set_defaults(func=cmd_model_check)

    p_rebuild = sub.add_parser("rebuild-aggregates", help="按日期重算 DWS/ADS（历史回填）")
    p_rebuild.add_argument("--date", default=None, help="只重算指定日期 YYYY-MM-DD")
    p_rebuild.add_argument("--since", default=None, help="起始日期 YYYY-MM-DD")
    p_rebuild.add_argument("--until", default=None, help="结束日期 YYYY-MM-DD")
    p_rebuild.add_argument("--json", action="store_true", help="输出 JSON")
    p_rebuild.set_defaults(func=cmd_rebuild_agg)

    p_quarantine = sub.add_parser("quarantine", help="查看 / 重放异常隔离区")
    p_quarantine.add_argument("--status", default="OPEN", help="按状态过滤（OPEN/RESOLVED/IGNORED）")
    p_quarantine.add_argument("--limit", type=int, default=50)
    p_quarantine.add_argument("--batch-id", default=None, help="只重放指定批次")
    p_quarantine.add_argument("--requeue", action="store_true", help="修复维表后重放隔离记录")
    p_quarantine.add_argument("--no-rebuild", action="store_true", help="重放后不重算 DWS/ADS")
    p_quarantine.set_defaults(func=cmd_quarantine)

    p_dashboard = sub.add_parser("dashboard", help="启动 Streamlit 监控看板")
    p_dashboard.add_argument("--port", type=int, default=8501)
    p_dashboard.set_defaults(func=cmd_dashboard)

    return parser


def apply_overrides(config: PipelineConfig, args: argparse.Namespace) -> PipelineConfig:
    """命令行参数覆盖配置文件的来源相关设置。"""
    from dataclasses import replace

    source = config.source
    changes: dict[str, Any] = {}
    if getattr(args, "source", None):
        changes["type"] = args.source
    if getattr(args, "days", None) is not None:
        changes["days"] = args.days
    if getattr(args, "seed", None) is not None:
        changes["seed"] = args.seed
    if getattr(args, "defect_rate", None) is not None:
        changes["defect_rate"] = args.defect_rate
    if getattr(args, "path", None):
        changes["path"] = args.path
    if getattr(args, "settings_file", None):
        changes["settings_file"] = args.settings_file
    if getattr(args, "table", None):
        changes["table"] = args.table
    if changes:
        source = replace(source, **changes)
    return replace(config, source=source)


def _make_stdout_safe() -> None:
    """让标准输出在 GBK 控制台上也能打印。

    Windows 默认编码是 GBK，遇到个别生僻字或符号会直接抛
    ``UnicodeEncodeError`` 把整个命令打断。改成 errors="replace" 后
    顶多显示成问号，不会让工具挂掉。
    """
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):  # pragma: no cover - 少数环境不支持
            pass


def main(argv: list[str] | None = None) -> int:
    _make_stdout_safe()
    parser = build_parser()
    args = parser.parse_args(argv)
    config = apply_overrides(load_config(args.config), args)
    try:
        return int(args.func(args, config))
    except SystemExit:
        raise
    except Exception as exc:  # noqa: BLE001
        print(f"[error] {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
