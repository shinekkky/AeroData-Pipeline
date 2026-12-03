# SQL 材料

| 路径 | 内容 | 来源 |
|---|---|---|
| `sqlite/schema.sql` | SQLite 全量建表 + 索引（31 张表） | `scripts/export_sql.py` 从 `aerodata/db/schema.py` 生成 |
| `mysql/schema.sql` | MySQL 全量建表 + 索引（InnoDB / utf8mb4） | 同上 |
| `queries/analysis_examples.sql` | ODS/DWD/DWS/ADS 查询、质量与治理查询、星型模型关联示例 | 手写 |

## 为什么 DDL 是生成的

数仓的表结构只有一份事实源：`aerodata/db/schema.py` 里的 Python dataclass。
`create_all()` 用它建 SQLite/MySQL 表，`scripts/export_sql.py` 用同一份定义导出 SQL，
避免出现「代码改了、SQL 文件没改」的两套模型。

重新生成：

```bash
python scripts/export_sql.py
```

> 已有库升级：`python -m aerodata.cli init-db`（或直接 `run`）会调用
> `create_all()`，对已存在的表自动执行 `ALTER TABLE ADD COLUMN` 补齐新增统计列，
> 只加列、不修改/删除历史列；新表（`ads_region_flow_daily`、`metric_catalog`）
> 会自动创建。SQL 文件是全量建表脚本，适合新库初始化。
>
> Phase 2 新增汇总列后，历史分区需要执行一次
> `python -m aerodata.cli rebuild-aggregates` 回填；`init-db`/`sync` 会同步指标目录。
> 回滚策略：新增列/表都是 additive，回退代码后可忽略新列；如需彻底回滚，
> MySQL 可 `DROP COLUMN`，SQLite 需重建表或保留新列但不再写入。

## 执行顺序

SQLite：

```bash
sqlite3 var/aerodata.db < sql/sqlite/schema.sql
```

MySQL：

```bash
mysql -u root -p aerodata < sql/mysql/schema.sql
```

维度数据不写进 SQL 文件，而是由 `aerodata/dimensions.py` 从
`data/reference/*.csv` / `routes_daily.json` 装载——这样维表可以版本化、可人工校对。

## 分层与表

- **ODS**：`ods_flight`
- **DWD**：`dwd_flight`
- **DWS**：`dws_flight_daily`、`dws_route_daily`、`dws_airline_daily`、`dws_airport_daily`、`dws_region_daily`
- **ADS**：`ads_network_daily`、`ads_airline_daily`、`ads_route_coverage_daily`、`ads_region_flow_daily`
- **维度**：`dim_airport`、`dim_airport_alias`、`dim_airline`、`dim_route`、`dim_date`、`dim_region`
- **质量/治理**：`dq_flight_anomaly`、`dq_rule_result`、`dq_quarantine`、`etl_batch_log`、`etl_job_log`、`etl_watermark`、`metric_catalog`

完整粒度与总线矩阵见 [`../docs/DATA_MODEL.md`](../docs/DATA_MODEL.md)。
