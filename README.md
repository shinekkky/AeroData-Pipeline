# AeroData Pipeline — 航空数据治理与数据工程流水线

[![CI](https://github.com/shinekkky/AeroData-Pipeline/actions/workflows/ci.yml/badge.svg)](https://github.com/shinekkky/AeroData-Pipeline/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%2B-blue)
![Tests](https://img.shields.io/badge/tests-414%20passed-brightgreen)

> 把多源航班数据接进来，清洗成规范明细，沉淀成能直接分析的数据资产，
> 并且对数据质量问题**可发现、可解释、可追溯**。

本项目**不重复造采集轮子**，而是站在上游数据源下游：把原始航班数据加工成
可清洗、可追溯、可直接分析的数据资产。采集源通过统一接口接入，
可替换为数据库、文件或仿真源，流水线本身不关心数据从哪来。

> **星型模型设计说明**：[`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)
> —— 事实表粒度、维度主键、可加/不可加度量、总线矩阵。

---

## 一、这个项目解决什么问题

上游系统给出的原始数据长这样：

| 问题 | 例子 |
|---|---|
| 机场代码不统一 | 同一个机场叫「沙巴」「斗湖」；「上海浦东」和「上海浦东国际机场」 |
| 航班号格式乱 | `SQ 830` / `sq-830` / `SQ.830` |
| 时间格式错 | `8:5`、`25:00`、`--`、`23:50+1` |
| 字段缺失 | 航班号为空、航空公司为空、实际到达时间为空 |
| 数据重复 | 同一班航班被重复采集；同一班航班状态从「已起飞」推进到「已到达」 |
| 源数据本身有错 | 航线清单把「斗湖」的 IATA 码写成了 `TWU`（那其实是塔瓦乌的码） |

这些数据直接拿去算延误率，指标就是错的。本项目把它们变成：

- 字段标准化、维表关联、延误分钟可直接计算的 **DWD 明细**
- 按日期 × 航司 × 机场 / 日期 × 航线聚合的 **DWS 汇总**
- 面向看板的 **ADS 应用宽表**（含航线覆盖率）
- 每条脏数据都有规则编码、原始值、标准化值和处理建议的 **质量异常记录**
- 每条规则过没过、错误率多少的 **规则级结论**

---

## 二、整体架构

```
                            ┌──────────────── 数据采集层 ────────────────┐
   上游数据源 ─────────────► │ 采集器(超时·重试·状态·指纹) → ODS 落地   │
   MySQL 表 / CSV / 仿真源 ─► │ APScheduler 调度 · 采集日志 · 耗时统计   │
                            └──────────────────┬──────────────────────┘
                                               │
   ┌───────────┐        ┌───────────┐        ▼        ┌───────────┐        ┌───────────┐
   │ 维表 DIM  │───────►│  ODS 原始 │──────►│ DWD 明细  │──────►│ DWS 汇总 │──────►│ ADS 应用  │
   │ 日期/区域 │  关联  │ 只落地    │  清洗  │ 标准化    │  聚合   │ 5 个主题 │ 看板宽表  │
   │ 机场/航司 │        │ +行哈希幂等│        │ +延误计算  │        │ 航线/航司 │ 覆盖率    │
   │ 航线/别名 │        │           │        │ +事务写入  │        │ 机场/区域 │           │
   └───────────┘        └───────────┘        └─────┬─────┘        └───────────┘        └───────────┘
                                                │
                    ┌───────────────────────────┴───────────────────────────┐
                    │ 数据质量层：规则目录 → 异常明细 → 规则结论 → 质量报告   │
                    │ 监控层：采集/质量/时效指标 → 告警 → Streamlit 看板     │
                    │ 元数据层：数据血缘 · Schema 演进 · 分区登记           │
                    └───────────────────────────────────────────────────────┘
```

### 四个层次的职责边界

| 层 | 目录 | 职责 | 不做什么 |
|---|---|---|---|
| **采集层** | `aerodata/ingestion/` | 怎么可靠地取、何时取、失败怎么办 | 不做清洗，不认识业务字段 |
| **数仓层** | `aerodata/layers/` | 数据从原始形态变成可用资产的加工路径 | 不管数据从哪来 |
| **质量层** | `aerodata/quality/` | 查数据对不对、脏在哪、能不能用 | 不负责修数据 |
| **监控层** | `aerodata/monitoring/` | 数据链路健不健康、坏了要不要叫人 | 不改数据 |

**采集层与 `sources/` 的分工**：`sources/` 负责「数据从哪来」（取数实现），
`ingestion/` 负责「怎么可靠地取」（超时、重试、任务状态、源端更新检测、耗时统计）。
两者不重复——`ingestion` 包装 `sources`，不重写它。

**关键设计：流水线不关心数据从哪来。** 采集源实现同一个接口
（`aerodata/sources/base.py`），当前支持：

- 直连上游数据库表
- 读取导出的 CSV / JSON 明细
- 驱动外部采集脚本跑一轮再取结果
- 基于航线清单的确定性仿真（默认，离线可跑可复现）

---

## 三、数据模型

31 张表，同一份定义渲染出 SQLite 与 MySQL 两套 DDL。

> 完整的粒度、主键、可加度量与总线矩阵见 [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)。

### 维度表

| 表 | 作用 | 关键点 |
|---|---|---|
| `dim_airport` | 机场主表，一个机场一个 IATA 编码 | 同名不同码的机场按编码归并 |
| `dim_airport_alias` | 机场别名表，别名 → 标准编码 | 「斗湖」「曼谷素万那普」等写法在这里收口 |
| `dim_airline` | 航空公司维度，54 家承运人 | 上游给的是中文名，这里映射到 IATA 编码 |
| `dim_route` | 航线维度，268 条 | 归并后重复航线自动折叠 |
| `dim_date` | 日期维度，一天一行 | 年/季/月/ISO 周/星期/是否周末；按日期区间自动补齐 |
| `dim_region` | 区域维度，国家 → 大区 | 机场不重复存大区名，通过 `country_code` 关联 |

维度不靠 SQL 常量维护，而是从可版本化的参考文件装载：

- `data/reference/routes_daily.json` —— 航线清单
- `data/reference/airlines.csv` —— 航空公司标准编码表
- `data/reference/airport_overrides.csv` —— **人工校对表**，修正源数据里的错误编码
- `data/reference/airport_aliases.csv` —— 人工维护的别名
- `data/reference/countries.csv` —— 国家/地区 ISO-3166 映射
- `data/reference/regions.csv` —— 国家 → 大区映射（区域主题汇总）

### 数仓分层

| 层 | 表 | 粒度 | 说明 |
|---|---|---|---|
| ODS | `ods_flight` | 一条采集原始记录 | 只落地不加工，`row_hash` 唯一索引保证幂等 |
| DWD | `dwd_flight` | 一班航班 | 标准化 + 维表关联 + 延误计算，`flight_id` 为业务主键 |
| DWS | `dws_flight_daily` | 日期 × 航司 × 出发机场 | 航班量、完成/取消/延误/准点计数与比率、延误均值/极值 |
| DWS | `dws_route_daily` | 日期 × 航线 | 航线量、准点/延误/提前/取消/完成计数与比率 |
| DWS | `dws_airline_daily` | 日期 × 航司 | 航班量、航线/机场覆盖数、准点率、P90 延误 |
| DWS | `dws_airport_daily` | 日期 × 机场 | 进出港航班量、连接航司/航线数、**出港/进港分开的准点与延误率** |
| DWS | `dws_region_daily` | 日期 × 大区 | 区域航班供给、航线/航司/机场覆盖、取消率 |
| ADS | `ads_network_daily` | 日期 | 全网日指标：准点率、取消率、**航线覆盖率**、异常率 |
| ADS | `ads_airline_daily` | 日期 × 航司 | 航司量、路线/机场覆盖、准点/延误/取消率、延误分位 |
| ADS | `ads_route_coverage_daily` | 日期 × 航线 | 覆盖状态 + 航线运营指标（准点/延误/提前/取消率） |
| ADS | `ads_region_flow_daily` | 日期 × 出发大区 × 到达大区 | 区域间有向 OD 航班量、准点/延误/取消率 |

**各层职责**：

- **ODS 原始层** —— 保留原始采集数据、来源、采集时间、原始记录。只落地，不加工。
- **DWD 明细层** —— 字段标准化、数据清洗、去重、统一航班与航线信息。业务主键在这一层确立。
- **DWS 汇总层** —— 航线覆盖率、航班数量、每日变化、采集质量统计的**主题**聚合。
- **ADS 应用层** —— 面向业务看板和分析报表提供**汇总数据**，形状直接对应看板问题。

**星型模型口径**：`dwd_flight` 是**航班粒度的事务事实表**（业务键 =
航班号 + 日期 + 起降机场 + 计划起飞时间）；`dws_*_daily` 是**日期 × 主题实体的周期汇总事实表**。
航班量可加，准点率/平均延误不可直接相加；机场的 `total_flight_cnt` 是进出港合计，
不能跨机场求和当全网航班量。所有 `flight_cnt` 都是**计划/采集到的班次（含取消）**，
不是实际执飞班次；本项目没有客流量、票价、订单量、上座率数据，因此不生产这类指标。
完整说明见 [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)。

**模型一致性工具**：

- `metric_catalog` 把 21 个指标的口径、公式、分子/分母、来源表、粒度与空值处理
  固化成可查询目录；`metrics` 命令可直接查看，指标测试会校验来源表和关键列真实存在。
- `model-check` 执行三类检查：维度主键/别名/外键/区域归属、事实键与时间合理性、
  DWD ↔ DWS ↔ ADS 按日期对账。硬错误退出码非 0，脏数据导致的覆盖缺口只告警。
  维度装载时也会把“同名不同码 / 人工别名覆盖 / 别名指向多码”记为冲突清单并打印警告。
- `rebuild-aggregates` 按日期从 DWD 重算全部 DWS/ADS，用于历史回填、维度改名后刷新
  展示属性，以及 Schema 升级后的新指标回填。重算会**先删除目标日期的旧汇总行再插入**，
  因此隔离修复、DWD 删除、航线删除后不会残留陈旧分组；整个重算在一个事务内，失败回滚。
  全量重算只取 `date_valid=1` 的业务日期，显式 `--date/--since/--until` 也会过滤掉
  占位日期和超出允许范围的日期，不会让 `dim_date` 被 1900/2099 撑大。

> **航线覆盖率的分母用维表，不用「当日出现过的航线」。**
> 否则没被采到的航线会从分母里消失，覆盖率永远接近 100%——那就不是覆盖率了。
> 所以 `ads_route_coverage_daily` 会把**每条航线 × 每天**都铺一行，没数据的标 `UNCOVERED`。

### 质量、元数据与监控表

| 表 | 作用 |
|---|---|
| `dq_flight_anomaly` | 数据质量异常记录，逐条留痕 |
| `dq_rule_result` | 规则级执行结果：错误率、阈值判定、维度 |
| `dq_quarantine` | 异常隔离区：维表映射不上的原始报文，修复后可重放 |
| `etl_batch_log` | 批次日志：来源、行数、耗时、异常统计 |
| `etl_job_log` | 分层任务日志：ODS/DWD/DQ/DWS/ADS 每层的输入、输出、耗时、状态 |
| `etl_watermark` | 增量水位：每个源已成功处理到的业务日期、最近批次行数与累计 ODS 行数 |
| `ingestion_task_log` | 采集任务状态、尝试次数、耗时、源指纹 |
| `monitor_metric` | 监控指标快照（采集量、成功率、延迟、缺失率…） |
| `monitor_alert` | 告警记录，支持确认与消解 |
| `meta_lineage` | 表级数据血缘：上下游表、加工方式 |
| `meta_table_schema` / `meta_schema_change` | 表结构快照与 Schema 演进流水 |
| `meta_partition` | 分区登记（按日期） |
| `metric_catalog` | 统一指标目录：业务定义、公式、分子/分母、来源表、粒度、空值处理 |

---

## 四、数据质量：按维度组织的规则目录

规则分三层产物：

| 产物 | 粒度 | 用途 |
|---|---|---|
| **异常明细** | 一条脏数据一个异常 | 排查具体哪条数据有问题 |
| **规则结论** | 一条规则一次检查一个结论 | 判断整体质量是否达标 |
| **质量报告** | 一次运行一份汇总 | 给人看 / 给看板用 |

18 条规则按六个质量维度组织，每条都登记了
`rule_id / rule_name / table_name / field_name / rule_type / severity / threshold`：

| 维度 | 规则 | 说明 |
|---|---|---|
| **Completeness** 完整性 | `DQ-C-001/002/003` | 必填字段缺失、计划时间缺失、缺实际时间 |
| **Uniqueness** 唯一性 | `DQ-U-001` | 同一批次航班重复 |
| **Validity** 有效性 | `DQ-V-001~005` | 航班号格式、时间格式/取值、飞行时长、延误范围 |
| **Consistency** 一致性 | `DQ-S-001~006` | 状态与时间矛盾、到达早于起飞、机场/航司/国家与维表不一致 |
| **Timeliness** 时效性 | `DQ-T-001` | 数据更新延迟（批次最新日期距今天数） |
| **Accuracy** 准确性 | `DQ-A-001/002` | 计划/实际时刻与官方记录一致 —— **需要外部真值** |

### 关于 Accuracy 的诚实说明

> **没有外部真值数据时，格式校验不能算准确性验证。**

本项目**没有**官方时刻表、机型、载客量这类权威参照库。
现有的规则查的全是「格式对不对」「自洽不自洽」「在不在维表里」，
没有一条能声称「这个值和现实世界对得上」。

因此 Accuracy 维度的规则被显式登记为 `requires_reference=True`，
在评估时状态是 **SKIPPED（跳过）** 而不是 PASSED——
「没查」和「查过了没问题」是两回事，混为一谈就是虚假的质量报告。

接入外部真值后（哪怕只是一个官方时刻表 CSV），实现对应检查函数，
规则会自动从 SKIPPED 变成可评估。

### 规则结论的判定口径

| 字段 | 含义 |
|---|---|
| `checked_count` | 被检查的行数（分母） |
| `error_count` | 命中的**异常条数**（一行命中多个字段时可能大于行数） |
| `affected_rows` | 真正**有问题的行数**（同一行只算一次） |
| `error_rate` | `affected_rows / checked_count`，行级错误率 |

判定：错误率 ≤ 阈值 → `PASS`；≤ 2 倍阈值 → `WARN`；否则 `FAIL`。
阈值逐条可配，写在规则目录里。

> **错误率按「有问题的行」算，不按「异常条数」算。**
> `MISSING_REQUIRED_FIELD` 一行能命中三个字段，用异常数当分子会把错误率算到 1 以上，
> 也就没法和阈值比了。

### 异常隔离与重放

维表映射不上的记录不再只有「丢弃」和「带着空编码进 DWD」两个选项：

1. 记录照常进 DWD，保留审计线索；
2. 原始报文同时写入 `dq_quarantine`，附错误类型（`UNMAPPED_AIRPORT` / `UNMAPPED_AIRLINE` /
   `MISSING_FLIGHT_NO`）、原因与批次号；
3. 修复 `airport_aliases.csv` / `airlines.csv` 后执行 `init-db` 重新装载维表；
4. `quarantine --requeue` 用新维表重新清洗原始报文，替换旧 DWD 行，重算涉及的 DWS/ADS 日期，
   并把隔离记录标记为 `RESOLVED`。

这样「发现 → 隔离 → 修复 → 重放」形成闭环，而不是把问题数据静默丢掉。

---

## 五、快速开始

```bash
pip install -r requirements.txt          # 或 pip install -e ".[dev,schedule,dashboard]"

# 1. 建表 + 装载维度（本地 SQLite，零配置）
python -m aerodata.cli --config config/local.json init-db

# 2. 跑一次完整 ETL（含质量检查、规则结论、ADS、生成报告）
python -m aerodata.cli --config config/local.json run --source simulator

# 3. 跑一次采集（带超时/重试/任务状态/源端更新检测）
python -m aerodata.cli --config config/local.json ingest simulator

# 4. 监控巡检
python -m aerodata.cli --config config/local.json monitor

# 5. 查看异常隔离区（修好维表映射后加 --requeue 重放）
python -m aerodata.cli --config config/local.json quarantine
python -m aerodata.cli --config config/local.json quarantine --requeue

# 6. 元数据同步（血缘 / Schema / 分区）
python -m aerodata.cli --config config/local.json sync

# 7. 启动看板
python -m aerodata.cli --config config/local.json dashboard

# 8. 查数
python -m aerodata.cli --config config/local.json query \
  "SELECT airline_name, COUNT(*) FROM dwd_flight GROUP BY airline_name ORDER BY 2 DESC LIMIT 10"

# 9. 跑测试
python -m pytest -q
```

生成的质量报告在 `reports/`（JSON 给程序用，Markdown 给人看）。
仓库内附一份真实运行输出示例：[`docs/sample_quality_report.md`](docs/sample_quality_report.md)。

### 命令一览

| 命令 | 作用 |
|---|---|
| `init-db` | 建表 + 装载维度 + 建立血缘/Schema 基线 + 同步指标目录 |
| `run` | 跑一次 ETL（ODS → DWD → 质量 → DWS → ADS → 报告） |
| `ingest [名称]` | 按配置跑采集器（`--incremental` / `--no-etl`） |
| `collectors` | 列出已配置的采集器、调度任务与重试策略 |
| `schedule` | 启动 APScheduler 调度器 |
| `monitor` | 跑一次监控巡检（`--json` / `--lookback`） |
| `alerts` | 查看 / 确认告警（`--ack <alert_key>`） |
| `quarantine` | 查看异常隔离区；`--requeue` 修复维表后重放 |
| `report` | 只生成质量报告 |
| `stats` | 看各表行数与最近批次 |
| `lineage [--table X]` | 查数据血缘与影响分析 |
| `schema-check` | 检测表结构变化 |
| `sync` | 同步血缘 / Schema / 分区 / 指标目录元数据 |
| `metrics [--layer]` | 查看统一指标目录（公式、分子/分母、来源表） |
| `model-check` | 数仓模型审计：维度完整性、事实一致性、DWD/DWS/ADS 对账 |
| `rebuild-aggregates` | 按日期重算 DWS/ADS（历史回填、维度改名后刷新） |
| `dashboard` | 启动 Streamlit 监控看板 |
| `query` | 执行只读 SQL |
| `reset-db` | 清空本地数仓（演示用） |

### 换成真实采集源

```bash
# 第 0 步：先确认本机能连上上游数据库（只读探测，不写库、不打印口令）
python scripts/_probe_db.py /path/to/upstream/settings/db_setting.json db_config

# 第 1 步：直连上游数据库表
python -m aerodata.cli run --source mysql \
  --settings-file /path/to/upstream/settings/db_setting.json \
  --table <flights_table>

# 或者：读取上游导出的 CSV / JSON
python scripts/export_sample.py --days 3
python -m aerodata.cli run --source csv --path data/sample
```

MySQL 后端与 SQLite 后端共用同一份表结构定义，切换只改配置：

```bash
export AERODATA_DB_DIALECT=mysql
export AERODATA_DB_HOST=...  AERODATA_DB_PORT=...  AERODATA_DB_USER=...
export AERODATA_DB_PASSWORD=...  AERODATA_DB_NAME=...
python -m aerodata.cli init-db
python -m aerodata.cli run --source mysql --settings-file <db_setting.json>
```

---

## 六、采集层：配置外置 + 失败重试 + 超时 + 状态 + 更新检测

采集层的所有参数都写在 `config/*.json` 的 `ingestion` 段里，代码里不写死任何采集参数：

```jsonc
"ingestion": {
  "log_dir": "logs",
  "log_level": "INFO",
  "retry": { "max_attempts": 3, "backoff_base_sec": 2, "backoff_max_sec": 60,
             "multiplier": 2, "jitter": 0.1 },
  "collectors": [
    { "name": "upstream_mysql", "type": "mysql", "timeout_sec": 300,
      "settings_file": "...", "table": "flights_table" }
  ],
  "schedule": {
    "timezone": "Asia/Shanghai",
    "jobs": [ { "name": "daily_ingest", "collector": "upstream_mysql",
                "cron": "30 2 * * *", "incremental": true } ]
  }
}
```

### 关键机制

| 机制 | 实现 | 为什么这么设计 |
|---|---|---|
| **失败重试** | 指数退避 + 抖动 | 固定间隔会在服务恢复瞬间形成「重试风暴」；抖动让各次重试错开 |
| **可重试判定** | 网络类重试，配置类立即失败 | 配置写错了重试多少次都没用，白等 |
| **超时处理** | 守护线程 + 超时窗口；外部脚本走进程超时 | 线程无法强杀，所以结果用标志位判定，超时后不再写回 |
| **任务状态** | 状态**先落库再干活** | 进程中途被 kill，也能从 `ingestion_task_log` 看出「这次跑到一半」 |
| **源端更新检测** | 采集批次算源指纹，与上次成功采集比对 | 源端无更新就跳过整条链路，不做无意义的重算 |
| **执行耗时统计** | 每次任务记 `duration_ms` 与尝试次数 | 采集成功率、耗时分布来自实测，不是估算 |
| **采集日志** | 文件（详细）+ 控制台（WARNING 以上） | 事后能回答「昨晚那次采集到底发生了什么」 |

### 源端更新检测的实测效果

```
[ingest] simulator: SUCCESS，取数 7628 行，耗时 723 ms，尝试 1 次
[ingest] simulator: SKIPPED，取数 7628 行，耗时 747 ms，尝试 1 次   ← 指纹未变，整条链路跳过
```

---

## 七、监控与告警

```bash
python -m aerodata.cli --config config/local.json monitor
```

三个监控器各管一件事：

| 监控器 | 指标 |
|---|---|
| **采集监控** | 每日采集量、采集成功率、平均/最大耗时、重试次数、超时次数、分源成功率 |
| **质量监控** | 规则失败数与失败率、维度错误率、关键字段缺失率、**数据重复率**、异常班次占比 |
| **时效监控** | 数据滞后天数、平均入库延迟、水位滞后天数、近 14 天日均班次、空数据日期数 |

> **数据重复率在源端（ODS）统计，不在 DWD 上统计。**
> DWD 的 `flight_id` 是主键，物理上不可能重复，在它上面算重复率永远是 0，等于没测。
> 真正会重复的是源端——同一班航班被采集两次（内容不同，比如状态推进）。
> 指标口径是「落在重复业务键上的记录数 / 全部记录数」。

### 告警

- **去重**：同一指标连续越阈只保留一条 `OPEN` 告警，重复触发只更新数值与时间
- **生命周期**：`OPEN` → `ACKNOWLEDGED`（人工确认）→ `RESOLVED`（指标恢复自动关闭）
- **通知通道可插拔**：控制台、JSONL 文件、webhook

### 看板

```bash
python -m aerodata.cli --config config/local.json dashboard   # http://localhost:8501
```

Streamlit 看板分四块：运营概览（KPI 行 + 航班量趋势 + 准点/延误/取消率趋势）、
数据质量与采集健康（维度错误率 + 任务耗时）、规则结论表、告警与未覆盖航线。

配色按数据可视化规范执行：先定形式再定颜色，分类色只用于区分系列（已通过
CVD/对比度校验），状态色只表达状态且必配文字，单一坐标轴，每张图都有对应表格视图。

---

## 八、数据工程高级能力

| 能力 | 实现 | 状态 |
|---|---|---|
| 增量加载 | watermark（业务日期水位 + 可配置回溯窗口 `lookback_days`） | ✅ 已用 |
| 幂等处理 | `row_hash` + `flight_id` 双身份；DWD 区分 INSERT/UPDATE/UNCHANGED | ✅ 已用 |
| 批次事务 | 整批写入一个事务，任一层失败整体回滚 | ✅ 已用 |
| 分层任务日志 | `etl_job_log`：每层输入/输出/耗时/状态 | ✅ 已用 |
| 异常隔离与重放 | `dq_quarantine` + `quarantine --requeue` | ✅ 已用 |
| 数据血缘 | 表级上下游 + 影响分析（`meta_lineage`） | ✅ 已用 |
| 指标目录 | `metric_catalog`：公式、分子/分母、来源表、粒度、空值处理 | ✅ 已用 |
| 模型审计 | `model-check`：维度/事实/汇总三层对账 | ✅ 已用 |
| 历史回填 | `rebuild-aggregates`：按日期重算 DWS/ADS | ✅ 已用 |
| Schema 演进 | 结构快照 + 变更流水（字段新增/删除/类型/可空性） | ✅ 已用 |
| 分区管理 | 按日期分区登记 + 分区裁剪 + MySQL 物理分区 DDL | ✅ 已用 |
| 调度 | APScheduler（可选依赖，缺库优雅降级） | ✅ 已用 |
| OLAP | StarRocks 明细/聚合模型、分区分桶、物化视图 | 🕒 第二阶段（未接入） |
| 分布式处理 | Spark | ❌ 不做（当前量级不需要） |

### 数据血缘与影响分析

```bash
$ python -m aerodata.cli lineage --table ads_network_daily
── ads_network_daily 的上游 ──
dwd_flight、dim_airport、dim_airline、dim_route、ods_flight、upstream_flight_table、csv_export、simulator

── ads_network_daily 的下游 ──
（无）

影响级别：low
```

血缘声明写在代码里（`LINEAGE_EDGES`）——它是「设计事实」，写死比让人在数据库里手填更可靠，
也不会和实际流水线脱节；但它会**同步到** `meta_lineage` 表，因此可以被 SQL 查询、被看板读取。

### Schema 演进检测

```bash
$ python -m aerodata.cli schema-check
[schema] 结构无变化（31 张表已核对）
```

首次运行建立基线，之后每次与基线逐字段对比，差异写入 `meta_schema_change` 流水。

### 分区管理

SQLite 没有原生分区，所以走**双轨**：

- **MySQL** —— 真正的物理分区（`PARTITION BY RANGE`），按 `flight_date` 月边界切分
- **SQLite** —— 逻辑分区：分区清单登记在 `meta_partition`，查询侧用日期条件下推做分区裁剪

---

## 九、幂等、增量与事务

### 9.1 幂等：DWD 区分 INSERT / UPDATE / UNCHANGED

同一批数据跑两遍，ODS / DWD / DWS / ADS 的行数与指标完全一致。

- `ods_flight.row_hash` 唯一索引 → 完全相同的记录重复采集直接跳过
- `dwd_flight.flight_id` 业务主键 → 同一班航班状态推进时，业务字段变化走 UPDATE；
  完全一致则记为 UNCHANGED 且不写库，不产生重复行
- 业务键已存在时，先比较**业务字段**：航班号、日期、航司、机场、计划/实际时间、
  状态、延误、质量标记。**排除** `created_at`、`updated_at`、`batch_id` 等
  每次运行都会变化或纯技术的字段
  - `INSERT`：数据库没有该 `flight_id`
  - `UPDATE`：业务字段发生变化，执行写入；保留原 `created_at`，刷新 `updated_at`
  - `UNCHANGED`：业务字段完全一致，**不执行任何写操作**
- 同批次内同一 `flight_id` 仍按"最后一次观测为准"去重；`dwd_skip_cnt` 只表示
  批内主键重复，不再和"数据库已有记录"混成一个数字
- `source_duplicate_cnt` 单独统计源端批次内 `row_hash` 一字不差的重复；
  同一航班的状态推进（`row_hash` 不同、`flight_id` 相同）只计入批内去重
- 隔离区跨批幂等：同一 `(source_row_hash, error_type)` 已有 `OPEN` 记录时不再重复登记；
  已 `RESOLVED` / `IGNORED` 的问题如果再次出现，会重新登记为新的 `OPEN` 记录。
  这样"水位没推进导致的重复增量读取"不会让隔离区无限膨胀，同时保留"修复后再次劣化"的告警能力
- `dws_*` / `ads_*` 不按批次累加，而是按日期从 DWD 全量重算 → 重复跑结果不变，
  增量批次也不会把历史指标算错

### 9.2 增量水位：业务进度与源端读取进度分开说

`etl_watermark` 的字段语义：

| 字段 | 含义 |
|---|---|
| `last_flight_date` | 已**成功处理**到的业务日期上限。只接受"源端日期可解析、`date_valid=1`、关键业务字段（航班号/起降机场/航司）可用且未进入隔离区"的记录；只前进不后退；空批次 / 全部隔离批次保持原值 |
| `last_run_at` / `last_batch_id` | 最近一次**成功**运行的时间与批次号；即使日期没推进也会刷新 |
| `total_rows` | 该源在 ODS 的**累计实际行数**（用 `COUNT` 计算，重复运行不会重复累计） |
| `last_batch_rows` | 最近一次成功批次的**源端记录数**，与累计值分开 |

`run --incremental` / `ingest --incremental` 的起始日期为：

```text
effective_since = last_flight_date - lookback_days      # 默认 lookback_days = 3
```

- `lookback_days` 可在 `config/config.json` 中配置，设为 `0` 表示只读水位当天及之后
- 显式传入 `--since` 时完全按调用方给的日期，不受回溯窗口影响
- 非增量运行仍走全量，不受回溯窗口影响
- 首次运行没有水位时走全量初始化
- 回溯窗口用于重读最近几天，吸收**晚到数据**与**航班状态更新**；
  它不是 CDC，**不能保证发现超过窗口的迟到数据**

> 需要说清楚的边界：`last_flight_date` 表示"本流水线成功处理到的业务日期"，
> **不是**源端数据库的变更序列号，也**不是** DWD 中 `max(flight_date)`。
> 当前 Source 接口没有 `update_time` / binlog 位点，因此本项目不声称支持 CDC；
> 最后一条真实的增量能力是"日期窗口 + 重读最近 N 天"。

### 9.3 事务、失败日志与批次状态

- 采集 `source.fetch()` 在数据库事务**之外**执行：网络/文件 IO 不占用写事务；
  采集失败不会留下任何 ODS/DWD 半成品
- ODS → DWD → DQ → DWS → ADS → 水位 在**同一个事务**内；任一层失败整批回滚
- 失败批次日志与分层日志在事务之外落库；已完成层与失败层的状态都会保留
- **事务提交成功后**才把批次标记为 `SUCCESS`。之后的批次日志 / 分层日志写入失败
  只记录到 `PipelineResult.log_errors` 并写应用日志，**不会反向把已提交批次改成 FAILED**
- 批次号先用 `INSERT` 占位；如果撞唯一约束，会重新生成批次号并重试，
  不会用 upsert 覆盖另一个运行中的批次行
- 批次号 = `源名前缀 + 秒级时间戳 + 8 位随机后缀`（≤32 字符），同一秒并发运行也不会撞号；
  `dq_rule_result.check_id` 直接使用批次号，规则结论可按批次追溯

**如果数据库里的批次状态停在 RUNNING**（成功日志写入失败的兜底场景）：

1. 识别：`SELECT * FROM etl_batch_log WHERE status = 'RUNNING' AND finished_at IS NULL`。
2. 核对数据是否已提交：看 `etl_watermark.last_batch_id` 是否等于该 `batch_id`，
   或 `ods_flight` / `dwd_flight` 中是否已有该 `batch_id` 的行。
3. 若已存在：说明数据事务已提交，只是日志没写完。因为流水线幂等，直接重跑同一窗口即可；
   也可以补写该批次日志（成功日志是 upsert，可安全重放）。
4. `PipelineResult.log_errors` 和应用日志中的 `批次成功日志写入失败` / `分层成功日志写入失败`
   会记录具体原因，便于定位是锁冲突、连接失败还是权限问题。

### 9.4 实测（本地 SQLite，固定仿真窗口）

仿真源 14 天全量航线，`seed=20260101`，`defect_rate=0.06`，
模拟结束日期固定为 `2026-12-01`，共 7,628 条源端记录。两次运行完全相同的数据：

| 指标 | 第一次 | 第二次 |
|---|---:|---:|
| 源端记录 / 批内完全重复 | 7,628 / 90 | 7,628 / 90 |
| ODS 新增 / 幂等跳过 | 7,538 / 90 | 0 / 7,628 |
| DWD INSERT / UPDATE / UNCHANGED / 批内去重 | 7,520 / 0 / 0 / 108 | 0 / 0 / **7,520** / 108 |
| DWS 日汇总 / 航线汇总 | 1,291 / 3,747 | 1,291 / 3,747 |
| ADS 应用层行数（network / airline / route coverage / region flow） | 4,312（14 / 462 / 3,752 / 84） | 4,312（14 / 462 / 3,752 / 84） |
| 质量异常观测 / 入库 | 454 / 451 | 454 / 451 |
| 规则结论 PASS / WARN / FAIL / SKIPPED | 16 / 0 / 0 / 2 | 16 / 0 / 0 / 2 |
| 水位日期 / 是否推进 | 2026-12-01 / 是 | 2026-12-01 / 否 |
| 累计 ODS 行数 / 本批源端行数 | 7,538 / 7,628 | 7,538 / 7,628 |

失败重跑：测试覆盖 ODS / DWD / DQ / DWS / ADS / 水位每一层写入后人为抛错，
验证数据、质量表与水位全部回滚，失败批次与失败层日志仍然保留；
也覆盖"提交成功但日志写失败"不回改批次状态。

### 9.5 日期治理：业务日期可信、异常日期不污染统计

DWD 用两个标志区分业务日期是否可用：

| 字段 | 含义 |
|---|---|
| `date_valid` | 1=业务日期有效，可参与 DWS/ADS 与水位；0=缺失/非法/超出允许范围 |
| `date_is_fallback` | 1=`flight_date` 是占位日期（源端日期完全无法解析）；0=不是 |

日期规则：

- 有效范围：`flight_date_min`（默认 2000-01-01）到 `today + future_date_days`（默认 30 天）。
- 缺失/非法日期不再用运行当天替代，写入常量占位日期 `1900-01-01`，并标
  `date_valid=0, date_is_fallback=1`。占位日期是常量，跨日重复处理不会产生新的
  `flight_id`，不会日期漂移。
- 超范围日期（源端真实给出 1999 年、2099 年等）保留解析出的真实日期但标
  `date_valid=0`，便于追溯；不进入运营统计。
- 五个 DWS 和四个 ADS 的 `_load_facts` 只读取 `date_valid=1` 的记录。
- 水位只接受 `date_valid=1` 的日期；2099/超早/非法日期都不会推进水位。
- 全量重算 `dates_in_dwd()` 只返回有效日期；显式日期也经过范围过滤，
  `ensure_date_dimension` 不会被无效日期扩展。

异常日期记录的身份：有效日期继续使用原 `flight_id`（航班号+日期+机场+计划起飞时间），
不变；日期无效的记录使用临时身份——在原业务字段后追加源端 `row_hash`。这样：

- 不同源记录即使日期都无效、业务字段相同，也不会生成相同 `flight_id` 互相覆盖；
- 同一源记录重复采集 `row_hash` 相同，仍保持幂等；
- 日期修复为有效后，`flight_id` 从临时身份变为正式身份，隔离重放通过 supersede
  删除旧临时行并重算旧/新日期。

旧库迁移：`ensure_columns` 以 DEFAULT 1 补齐 `date_valid`；`init-db` /
`rebuild-aggregates` 会执行可重复的回填，把明确超出范围的旧日期标为无效。
范围内旧记录无法与真实日期区分（见第十二节边界说明）。
### 9.6 航班身份治理（审计与设计，未上线）

依据当前输入契约与仿真样例，尚未验证可跨采集追踪同一源记录的稳定标识。
`row_hash` 只用于内容判重，`batch_id` 和 `ods_id` 可追溯到批次与已存内容，
但不能恢复所有被判重的观测。有效日期的 `flight_id` 仍表示航班计划实例，
算法不变；无效日期的临时身份额外包含内容哈希，不代表已经确认同源。

业务主键不变时，状态或实际时间更新仍写同一实例。日期、机场、航班号或计划时刻
发生变化时，字段相似或只有一个候选，都不足以证明是同一条记录。没有确认依据时，
保留旧临时审计行及新有效行；旧临时行仍不计入运营统计。历史记录不推断同源关系。

本地自动取代原型未通过身份正确性验收，不可用于生产迁移。已复现的误判、候选匹配
方案及后续迁移门槛见 [`docs/IDENTITY_GOVERNANCE_DESIGN.md`](docs/IDENTITY_GOVERNANCE_DESIGN.md)。

---

## 十、目录结构

```
AeroData Pipeline/
├── aerodata/
│   ├── config.py            配置加载（文件 + 环境变量覆盖，含采集层外置配置）
│   ├── cli.py               命令行入口（19 个子命令）
│   ├── dimensions.py        维度装载（航线清单 + 参考表 → 维表）
│   ├── db/
│   │   ├── engine.py        数据库封装（SQLite / MySQL 一套接口）
│   │   └── schema.py        全部 31 张表结构定义与 DDL 渲染
│   ├── sources/             取数实现：base / simulator / csv_files / mysql_collector
│   ├── ingestion/           采集编排层
│   │   ├── base_collector.py    超时 / 重试 / 任务状态 / 指纹 / 耗时
│   │   ├── collectors/          external_script / mysql / csv / simulator
│   │   ├── retry/               指数退避 + 可重试判定
│   │   ├── scheduler/           APScheduler 封装
│   │   ├── runner.py            采集 → 入仓编排（源端无更新则跳过）
│   │   └── logging_setup.py     采集日志
│   ├── etl/
│   │   ├── standards.py     字段标准化（航班号/机场/航司/时间/状态）
│   │   ├── cleaning.py      ODS → DWD 清洗加工
│   │   └── pipeline.py      流水线编排（批次日志、水位、幂等）
│   ├── layers/
│   │   ├── ods.py           ODS 落地
│   │   ├── dws.py           DWS 汇总（5 个主题，按日期重算）
│   │   ├── ads.py           ADS 应用宽表（网络/航司/航线覆盖/区域 OD）
│   │   └── rebuild.py       按日期重算 DWS/ADS（历史回填入口）
│   ├── quality/
│   │   ├── catalog.py       规则目录（维度/阈值/是否依赖外部真值）
│   │   ├── rules.py         15 条可执行规则（目录共 18 条，含 3 条 Accuracy）
│   │   ├── evaluator.py     规则级评估（错误率、阈值判定、落库）
│   │   ├── quarantine.py    异常隔离与重放（修复维表后替换 DWD 并重算）
│   │   └── report.py        质量报告（JSON + Markdown）
│   ├── monitoring/
│   │   ├── ingestion_monitor.py  采集量/成功率/耗时
│   │   ├── quality_monitor.py    缺失率/重复率/规则失败率
│   │   ├── freshness_monitor.py  数据更新延迟
│   │   ├── alert_manager.py      告警去重/状态/通知
│   │   ├── monitor.py            巡检编排
│   │   ├── dashboard_data.py     看板数据层（不依赖 Streamlit，可单测）
│   │   └── dashboard.py          Streamlit 看板
│   └── metadata/
│       ├── lineage.py       表级血缘与影响分析
│       ├── schema_tracker.py Schema 演进检测
│       ├── partitions.py    分区登记与裁剪
│       ├── metric_catalog.py 统一指标目录（公式/分子分母/来源表）
│       └── model_audit.py   维度/事实/汇总三层模型审计
├── data/reference/          可版本化的参考数据
├── scripts/                 样例导出 / 连通性探测 / 缺陷覆盖率评估
├── tests/                   pytest 用例（414 个）
├── config/                  配置（local.json = 本地 SQLite 离线）
└── reports/                 质量报告输出
```

---

## 十一、测试

```bash
python -m pytest -q      # 414 passed
```

| 文件 | 用例 | 覆盖重点 |
|---|---|---|
| `test_standards.py` | 62 | 标准化、时间解析、状态映射、延误与时长计算 |
| `test_cleaning.py` | 23 | 端到端转换、别名归并、缺失与非法字段、重复数据 |
| `test_pipeline.py` | 20 | ODS 幂等、DWD 去重与更新语义、DWS 幂等、水位、失败留痕 |
| `test_incremental_reliability.py` | 35 | 回溯窗口、空批次/全隔离水位、DWD 三态、逐层事务回滚、提交后日志失败、Schema 迁移 |
| `test_reliability_audit.py` | 16 | DQ 规则结果主键、全隔离重复登记、日志失败可恢复、batch_id 多进程/唯一冲突 |
| `test_metric_catalog.py` | 10 | 指标目录完整性、来源表/关键列真实存在、同步幂等 |
| `test_model_audit.py` | 11 | 维度/事实检查、DWD/DWS/ADS 对账、脏数据只告警 |
| `test_analytics_upgrade.py` | 13 | DWS 完成/取消/延误率、机场出港/进港分开、区域 OD、历史重算/回填/回滚与维度改名 |
| `test_rebuild_correctness.py` | 9 | 按日期重算删除陈旧分组：隔离修复、DWD 删除、航线删除、空日期、多日期批量/隔离重算、事务回滚 |
| `test_date_governance.py` | 35 | 日期解析与范围、date_valid/占位日期、九主题无效日期过滤、水位、重放日期 |
| `test_date_acceptance.py` | 32 | 全量重算日期范围/维度保护、异常日期身份碰撞、九主题混合与重算、迁移回填、写入路径 |
| `test_dimensions.py` | 3 | 机场同名不同码、人工别名覆盖冲突检测 |
| `test_quality.py` | 22 | 每条规则该报就报、不该报不报 |
| `test_quality_catalog.py` | 23 | 目录完整性、**Accuracy 规则必须是 SKIPPED**、错误率口径 |
| `test_ingestion.py` | 20 | 重试判定、退避、任务状态、超时、源端更新检测 |
| `test_monitoring.py` | 23 | 采集/质量/时效指标、告警去重与恢复 |
| `test_metadata.py` | 23 | 血缘追溯、影响分析、Schema 演进、分区登记 |
| `test_ads.py` | 13 | ADS 指标正确性、覆盖率分母、重建幂等 |
| `test_star_schema.py` | 14 | 日期/区域维度、三张 DWS 主题、分层任务日志、事务回滚、隔离区重放 |
| `test_scheduler.py` | 7 | 调度注册、任务异常隔离（无 APScheduler 时自动跳过） |

---

## 十二、边界与后续

**当前边界（诚实说明）**

- 默认使用仿真源。仿真源基于航线清单，但航班明细是按分布规则合成的，
  不是真实航班；接真实数据只需切换 `--source mysql` / `--source csv`，
  清洗、质量、汇总逻辑一行都不用改。
- MySQL 后端代码完整，但尚未在可连接的真实实例上做端到端验证；
  SQLite 后端已全量验证。本轮新增的 `ALTER TABLE ADD COLUMN` 迁移逻辑
  同样只做了 SQLite 实测。
- 上游采集侧在本机网络受限，因此本次没有拿到线上真实航班明细。
- **日期治理的历史边界**：Batch 2.3A 之前的旧库中，由“默认日期回退”产生的
  记录在 DWD 里与真实有效日期不可区分；迁移只能无歧义地把明确超范围
  （如 1900/2099）的旧日期标为无效，范围内的旧回退记录保留 `date_valid=1`
  并记录此边界，不伪造历史准确性。
- **日期修复的清理边界**：正常 ETL 中，若同一条源记录的日期从无效改为有效，
  源端没有稳定标识可用于关联旧临时身份，旧的无日期审计行会保留在 DWD
  （`date_valid=0`，不进入统计）。隔离重放路径会通过 supersede 正确删除旧
  临时行并重算；完整身份治理留待后续批次。
- **增量采用"日期水位 + 有限回溯窗口"**：默认只重读最近 3 天，
  超过窗口的迟到数据仍可能遗漏；没有源端 `update_time` / binlog 位点，
  因此**不声称支持 CDC**。
- `flight_id` 含计划起飞时间：航班计划时刻变更会生成新的业务主键，
  旧计划行会保留而不是被覆盖。这是现有主键算法的既定语义，本轮未改动算法；
  接入真实源时需要明确"计划变更"应如何合并（当前按两次观测分别建模）。
- 批次号在并发运行下唯一（时间戳 + 随机后缀），但 SQLite 本身是单写者；
  多进程并发写入未做压力测试，生产并发场景应使用 MySQL 并配合调度器的
  `max_instances` 限制。
- 旧库升级时 `create_all()` 会自动 `ALTER TABLE ADD COLUMN` 补齐本轮新增的统计列；
  之后的 `schema-check` 会把这些列识别为 `ADDED`，属于预期变更，确认后按提示更新基线。
  新增汇总列的历史分区需要执行一次 `rebuild-aggregates` 回填。
- **维度采用 SCD Type 1（覆盖最新属性）**：参考数据没有 `valid_from/valid_to`，
  没有可靠的历史生效时间就不伪造 SCD2。DWS/ADS 在重算时读取当前维度名称，
  因此维度改名后执行 `rebuild-aggregates` 可以刷新历史展示属性；DWD 仍保留
  入库时的标准化名称快照。
- **DWD 是"计划实例的最新状态"**：同一 `flight_id` 的状态推进覆盖旧状态，
  不保存状态变更历史。需要状态轨迹分析时，应新增 append-only 状态事件表，
  而不是在本阶段强行改主键。
- **没有时区字段**：源端时间都是当地时间 `HH:MM`，跨时区比较的是当地时钟，
  不代表同一绝对时刻；本项目不虚构时区列。
- **没有外部真值数据**，所以 Accuracy 维度的规则处于 SKIPPED 状态，
  本项目**不声称**验证过数据的准确性——只声称验证过完整性、唯一性、
  有效性、一致性与时效性。

**后续可做**

- 接入官方时刻表，把 Accuracy 维度从 SKIPPED 变成可评估
- 增量改造成基于 `update_time` 的 CDC 订阅，替代按日期的水位
- 分区表在 MySQL 上真正生效（当前只有物理分区 DDL 生成器）
- 质量规则接入告警推送（webhook 通道已就绪，缺具体推送目标）
- **第二阶段接入 StarRocks**：明细/聚合模型、按日期分区、按航线/航司分桶、物化视图，
  并用同一批 SQL 做 SQLite vs StarRocks 的实测耗时对比。当前仓库**没有** StarRocks
  运行时依赖，也没有性能数字，接入并实测前不声称已完成 OLAP 优化。
- 分布式处理（Spark/Flink）——当前量级不需要，先不引入
