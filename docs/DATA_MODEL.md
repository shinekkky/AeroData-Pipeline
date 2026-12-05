# 数据模型：星型模型与数仓分层

这份文档回答三个问题：

1. 每张事实表的**粒度**是什么，为什么是这个粒度；
2. 维度表之间怎么关联，主键为什么这样选；
3. 哪些指标可以相加、哪些不能，看板口径怎么避免算错。

> 一句话原则：**先定粒度，再定维度，最后定度量。**
> 粒度没定清楚，后面的去重、汇总、增量都会出错。

---

## 一、总线矩阵（Bus Matrix）

行是事实表，列是一致性维度（conformed dimension）。`●` 表示该事实表使用该维度。

| 事实表 | 粒度 | dim_date | dim_airport | dim_airline | dim_route | dim_region |
|---|---|---|---|---|---|---|
| `dwd_flight` | 一个航班计划实例的最新状态 | ● | ●（出发/到达） | ● | ● | ○（经机场推导） |
| `dws_route_daily` | 日期 × 航线 | ● | ●（起降机场） | — | ● | — |
| `dws_airline_daily` | 日期 × 航司 | ● | ●（覆盖机场数） | ● | ●（覆盖航线数） | — |
| `dws_airport_daily` | 日期 × 机场 | ● | ● | ○（连接航司数） | ○（连接航线数） | ● |
| `dws_region_daily` | 日期 × 大区 | ● | ○（覆盖机场数） | ○（覆盖航司数） | ○（覆盖航线数） | ● |
| `ads_network_daily` | 日期 | ● | ○（覆盖机场数） | ○（覆盖航司数） | ○（覆盖航线数） | — |
| `ads_airline_daily` | 日期 × 航司 | ● | ○（出发/到达机场数） | ● | ○（覆盖航线数） | — |
| `ads_route_coverage_daily` | 日期 × 航线 | ● | ●（起降机场） | — | ● | — |
| `ads_region_flow_daily` | 日期 × 出发大区 × 到达大区 | ● | ○（经机场推导） | — | ○（航线数） | ●（双侧） |

`●` = 粒度键或直接外键；`○` = 作为计数/分析属性使用，不作为粒度键。

### 三个业务主题域

| 主题域 | 核心分析问题 | 落地表 |
|---|---|---|
| **航线运营** | 哪些航线/航司/机场的航班供给最多？ | `dws_route_daily`、`dws_airline_daily`、`dws_airport_daily` |
| **航班动态** | 航班时刻、状态、频次怎么变化？ | `dwd_flight`、`dws_flight_daily`、`ads_network_daily` |
| **区域交通** | 不同国家/大区之间的航空连接如何？ | `dws_region_daily`、`dws_airport_daily`、`dim_region` |

**事实表分两类：**

- `dwd_flight` 的业务粒度是**一个航班计划实例的当前状态**，不是一次采集观测；日期异常记录使用临时身份留作审计。
- `dws_*_daily` 是**周期快照/聚合事实表**（periodic snapshot fact）：一条记录对应「一天 × 一个主题实体」的汇总。
- `ads_*` 是**应用集市**（data mart），不再新增口径，只把 DWS/DWD 的数字换成看板直接可用的形状。

---

## 二、维度表

| 维度表 | 主键 | 粒度 | 关键属性 | 数据来源 |
|---|---|---|---|---|
| `dim_date` | `date_key`（YYYYMMDD） | 一个自然日 | 年/季/月/ISO 周/日/星期/是否周末 | 代码生成，`ensure_date_dimension` 按需补齐 |
| `dim_airport` | `airport_code`（IATA） | 一个机场 | 名称、城市、国家、国家码、是否枢纽 | 航线清单 + 人工校对表 |
| `dim_airport_alias` | `alias_name_norm` | 一个机场写法 | 别名 → 标准机场编码 | 自动归并 + 人工别名表 |
| `dim_airline` | `airline_code`（IATA/ICAO） | 一家航司 | 中英文名、注册国家 | `airlines.csv` |
| `dim_route` | `route_id` | 一条有向航线（出发→到达） | 起降机场、城市、国家、是否国际 | 航线清单，重复航线折叠 |
| `dim_region` | `country_code`（ISO-3166） | 一个国家/地区 | 大区编码、大区名、上级区域 | `regions.csv` |

### 机场别名与冲突检测

`dim_airport_alias` 的 `alias_name_norm` 全局唯一，`DimensionIndex.match_airport` 先查别名再查主表。
为避免"同名不同码"被静默吞掉，维度装载会记录三类冲突：

- `name_code_conflict`：同一标准化机场名在航线清单中对应不同 IATA 码；
- `alias_override_conflict`：人工别名覆盖了既有编码；
- `alias_code_conflict`：同一别名归一化后指向多个编码。

冲突不改变"先出现者优先"的装载行为，但会在 `init-db` 输出中显式告警；
`model-check` 的 `DIM-003` 还会检查已落库别名是否遮蔽了另一机场的标准名。
当前参考数据无这些冲突。

### 为什么用自然键而不是代理键

建议方案里用了 `airport_key INTEGER`、`route_key INTEGER` 这类代理键。本项目保留自然键，理由是：

- **稳定**：IATA 三字码、ISO 国家码、`YYYYMMDD` 在这个业务里不会变；代理键反而需要额外维护映射表。
- **可读**：`WHERE airport_code = 'SIN'` 比 `WHERE airport_key = 37` 更容易排查问题。
- **规模小**：机场 86 个、航司 54 家、航线 268 条，自然键的存储与关联成本可以忽略。
- **事实表仍有稳定业务键**：`dwd_flight.flight_id` 是业务字段的 SHA-256，重复跑不会变。

代价是维度属性变更时不能方便地做 Type 2 缓慢变化维。当前数据源没有「机场改名/航司重组」的历史快照，
所以不虚构 SCD 版本列；接入带 `valid_from/valid_to` 的维表源后再升级。

> `dim_region` 通过 `country_code` 与 `dim_airport` 关联，不在机场表里重复存大区名。
> 这正是建议里说的「不必为了表数量而重复存储数据」。

> `dim_date` 也不在事实表里重复存代理键：事实表已有 `flight_date` / `stat_date`，
> 分析时用 `dim_date.full_date = fact.stat_date` 关联即可。`date_key = YYYYMMDD`
> 是给不擅长日期函数的分区/BI 工具用的稳定整数键。

## 航班身份边界（Batch 2.3B 审计）

| 字段 | 表 | 基线语义 |
|---|---|---|
| `row_hash` | `ods_flight` | 15 个归一化内容字段的指纹，用于 ODS 内容判重，**不是**稳定源身份。 |
| `ods_id` / `batch_id` | `ods_flight` | 分别定位已保存的内容与入库批次；重复内容不新增 ODS 观测行。 |
| `flight_id` | `dwd_flight` | 有效日期时标识计划实例；无效日期时用含内容哈希的临时身份。DWD 保存实例当前状态，不保存完整观测历史。 |
| `date_valid` / `date_is_fallback` | `dwd_flight` | 业务日期有效性与占位标记；无效日期不进九主题统计和水位。 |

当前没有已验证的稳定源记录 ID。实验分支上的 `source_identity_key` / `identity_status`
及自动取代流程未通过正确性验收，不作为发布契约。候选匹配、迁移限制与复现证据见
[航班身份治理设计](IDENTITY_GOVERNANCE_DESIGN.md)。

### 是否引入 SCD Type 2

**结论：当前阶段保留 SCD Type 1，不增加 `valid_from/valid_to`。**

理由：

| 维度 | 是否适合 SCD2 | 原因 |
|---|---|---|
| `dim_airport` | 暂不 | 参考数据没有"名称/国家在哪天生效"的可靠来源；伪造生效时间会制造错误历史 |
| `dim_airline` | 暂不 | 同上；航司重组/改名缺少带时间戳的权威源 |
| `dim_route` | 暂不 | 航线由机场组合推导，属性变化可由机场维度推导 |
| `dim_region` | 暂不 | 国家 → 大区是低频参考映射，没有版本源 |
| `dim_date` | 不需要 | 日历属性天然确定，不随时间变化 |

当前采用 Type 1 覆盖最新属性：DWS/ADS 重算时从维表读取**当前**名称；维度改名后执行
`rebuild-aggregates` 即可刷新历史展示属性。DWD 仍保留入库时的标准化名称快照，
因此"DWD 名称"与"DWS/ADS 当前维度名称"可能不同，这是 Type 1 的预期行为。

未来接入带 `valid_from/valid_to` 的权威维表后，再升级 SCD2；届时需要：
新增版本号/有效期列 → 事实表记录维度版本 → 历史事实按生效时间重新关联 → 全量重算
DWS/ADS。迁移成本和回滚方案应在那个阶段单独评估，不在本轮直接改主键。

---

## 三、事实表

### 3.0 ER 关系图（星型模型 + 角色扮演维度）

```mermaid
erDiagram
    dim_date ||--o{ dwd_flight : "flight_date"
    dim_airline ||--o{ dwd_flight : "airline_id"
    dim_airport ||--o{ dwd_flight : "dep_airport_code（出发角色）"
    dim_airport ||--o{ dwd_flight : "arr_airport_code（到达角色）"
    dim_route ||--o{ dwd_flight : "route_id"
    dim_airport }o--|| dim_region : "country_code"
    dim_airport ||--o{ dim_airport_alias : "airport_code"

    dwd_flight ||--o{ dws_flight_daily : "日期 × 航司 × 出发机场"
    dwd_flight ||--o{ dws_route_daily : "日期 × 航线"
    dwd_flight ||--o{ dws_airline_daily : "日期 × 航司"
    dwd_flight ||--o{ dws_airport_daily : "日期 × 机场（进出港）"
    dwd_flight ||--o{ dws_region_daily : "日期 × 大区"
    dws_flight_daily ||--o{ ads_network_daily : "全网汇总"
    dwd_flight ||--o{ ads_airline_daily : "航司应用"
    dwd_flight ||--o{ ads_route_coverage_daily : "航线覆盖/运营"
    dwd_flight ||--o{ ads_region_flow_daily : "区域有向 OD"
```

**角色扮演维度**：一条航班有出发、到达两个机场角色，`dwd_flight` 用
`dep_airport_code` / `arr_airport_code` 两个外键分别关联同一张 `dim_airport`；
统计时必须明确是"出发侧"还是"到达侧"，不能把两侧混成一个机场维度。

**航线维度**：`dim_route` 是由起降机场组合推导的 mini-dimension，`route_id` 有向；
A→B 与 B→A 是两条不同航线。`dim_region` 通过 `dim_airport.country_code` 间接关联，
不在事实表重复存大区字段。

> **指标边界（先说不算什么）**：本项目的数据只有航班号、计划/实际时刻、状态、
> 起降机场与航司，**没有客流量、票价、订单量、上座率**。
> 因此 `flight_cnt` 的准确含义是「计划/采集到的航班班次（含取消与状态未知）」，
> **不是实际执飞班次**；本项目不生产任何客运量或收益指标。

### 3.1 `dwd_flight` —— 航班事务事实

**粒度结论**：一条 DWD 记录 = **一个航班计划实例的最新状态**。

```
flight_id = sha256(flight_no | flight_date | dep_airport_code | arr_airport_code | scheduled_dep_time)[:32]
```

它不是"每次采集一行的事件流水"，也不是"一个航班号每天一行"：

- 同一计划实例被多次观测（状态从「已起飞」推进到「已到达」）仍是一行，业务字段变化走 UPDATE；
- 业务字段完全一致时走 UNCHANGED，不写库；
- 同一航班号可能飞多段（A→B、B→C）→ 必须带起降机场；
- 同一航班一天可能多班（红眼/补班）→ 带计划起飞时间区分；
- 代码共享时，同一物理航班可能以多个航班号出现，当前按**航班号**分别建模，不强行合并。

**计划时间变化的影响**：`scheduled_dep_time` 在主键里，计划时刻变更会生成新的 `flight_id`。
当前语义是"旧计划实例保留、新计划实例新增"，不是覆盖旧行。这是既有决策，本轮不修改主键；
如果未来需要"同一物理航班 + 计划版本"模型，应新增稳定实体键与计划版本号，做迁移而不是
直接替换 `flight_id`。

**历史状态可追溯性**：当前 DWD 只保留最新状态，**不保存状态变更历史**。
状态推进覆盖旧状态，因此无法回答"这班航班何时从延误变为到达"。若需要状态轨迹分析，
应新增 append-only 的状态事件表（`flight_id + observed_at + status + batch_id`），
而不是把 DWD 改成事件表。

**时区**：源端时间是当地时间 `HH:MM`，没有时区字段；跨时区比较的是当地时钟，
不代表同一绝对时刻。本项目不虚构时区列，分析跨时区准点率时需明确这一边界。

**维度外键**：`airline_id → dim_airline`、`dep/arr_airport_code → dim_airport`（角色扮演）、
`route_id → dim_route`。

**退化维度（degenerate dimension）**：`flight_no`、`flight_status`、`batch_id` 留在事实表里，不单独建维表。
`batch_id` 表示"最近一次写入该行的批次"；UNCHANGED 时保留旧值。`has_anomaly=1` 表示
至少命中一条质量规则，不代表一定不可入仓。

**度量**：

| 度量 | 类型 | 说明 |
|---|---|---|
| `dep_delay_min` | 可加 | 起飞延误分钟，负数表示提前 |
| `arr_delay_min` | 可加 | 到达延误分钟 |
| `flight_duration_min` | 可加 | 计划飞行时长 |
| `has_anomaly` | 可加（0/1） | 是否命中质量规则 |

**不可直接相加的派生指标**：准点率、平均延误、延误分位。它们必须从明细或分子/分母重算，
不能把多个航司的「准点率」直接相加。

### 3.2 `dws_route_daily` —— 航线日汇总

- **粒度**：`stat_date × route_id`；`route_id` 有向，A→B 与 B→A 是两行。
- **度量**：`flight_cnt`、`on_time_cnt`、`delay_cnt`、`early_cnt`、`cancel_cnt`、`completed_cnt`，
  以及 `on_time_rate` / `delay_rate` / `early_rate` / `cancel_rate` / `completion_rate`，
  平均/最大起飞延误、平均到达延误、平均计划时长。
- **口径**：从 `dwd_flight` 按日期全量重算，不从上一批次增量累加；分母统一是 `flight_cnt`。

### 3.3 `dws_airline_daily` —— 航司日汇总

- **粒度**：`stat_date × airline_id`。
- **度量**：航班量、覆盖航线条数、出发/到达机场数、准点/延误/提前/取消班次、准点率、延误率、
  取消率、平均延误、P90 延误、最大延误、平均到达延误。
- **用途**：回答「哪家航司覆盖最广、哪家准点最差」；样本量不同，不应只看平均延误排名下结论。

### 3.4 `dws_airport_daily` —— 机场日汇总

- **粒度**：`stat_date × airport_code`。
- **度量**：出港/进港/合计航班量、连接航司数、连接航线条数、合计准点/延误/取消，
  以及**出港侧、进港侧分开的准点/延误/取消计数与比率**。
- **重要口径**：一班航班同时计入出发机场的 `dep_flight_cnt` 和到达机场的 `arr_flight_cnt`，
  所以 `total_flight_cnt` 是「进出港合计」，**不等于**全网航班量，也不能跨机场相加后当航班总量。
- **出港/进港速率口径**：出港延误按起飞延误 / `delay_status` 判定；进港延误按
  `arr_delay_min >= delay_threshold_min` 判定，两者不能混算。合计比率用 `total_flight_cnt` 作分母。

### 3.5 `dws_region_daily` —— 区域日汇总

- **粒度**：`stat_date × region_code`。
- **归属链路**：`机场编码 → dim_airport.country_code → dim_region.region_code`。
- **度量**：区域出港/进港航班量、覆盖航线数、航司数、机场数、准点/延误/取消、准点率、延误率、取消率、平均延误。
- **兜底**：国家不在 `dim_region` 时落到 `OTH / 其他`，不静默丢弃。

### 3.6 ADS 应用层

| 表 | 粒度 | 支持的分析 |
|---|---|---|
| `ads_network_daily` | 日期 | 全网航班量、准点/延误/取消/未知、航线覆盖、异常率 |
| `ads_airline_daily` | 日期 × 航司 | 航司量、航线/出发/到达机场覆盖、准点/延误/取消率、P90 |
| `ads_route_coverage_daily` | 日期 × 航线 | 覆盖状态 + 航线运营指标（准点/延误/提前/取消率） |
| `ads_region_flow_daily` | 日期 × 出发大区 × 到达大区 | 区域间有向 OD 航班量与准点/延误/取消率 |

**区域 OD 的必要性**：`dws_region_daily` 只回答"某区域有多少进出港"，无法回答
"从哪个区域飞到哪个区域"。`ads_region_flow_daily` 用有向 OD 补齐这一场景；
A→B 与 B→A 是两行，跨区域航班在出发区域和到达区域各体现一次，但 OD 行只计一次。

---

## 四、与建议方案的对应关系

| 建议中的表 | 本项目落地 | 说明 |
|---|---|---|
| `dim_airport` | `dim_airport` + `dim_airport_alias` | 别名表解决「同一机场多种写法」 |
| `dim_airline` | `dim_airline` | 中文名 → IATA 编码 |
| `dim_route` | `dim_route` | 起降机场唯一约束 |
| `dim_date` | `dim_date` | 新增；按需补齐日期区间 |
| `dim_region` | `dim_region` | 新增；国家 → 大区 |
| `fact_flight_schedule` | `dwd_flight` | **不另建重复事实表**：`dwd_flight` 已经是航班粒度事实，且同时承载计划与实际时刻 |
| `fact_route_daily` | `dws_route_daily` | 航线 × 日期聚合事实 |
| 建议的 `dws_airline_daily` | `dws_airline_daily` | 新增 |
| 建议的 `dws_airport_daily` | `dws_airport_daily` | 新增 |
| 建议的 `dws_region_daily` | `dws_region_daily` | 新增 |
| 建议的 `ads_*` | `ads_network_daily` / `ads_airline_daily` / `ads_route_coverage_daily` | 已有应用表，按看板问题组织 |

**没有为了「表数量」而复制数据。** 判断标准是粒度是否不同、口径是否不同：
粒度和口径都相同的表，多建一张只会带来同步负担。

---

## 五、为什么采用星型模型

- **减少关联复杂度**：分析查询围绕一张事实表 + 少量维度表，SQL 可读、执行计划稳定。
- **维度一致**：机场、航司、航线、日期在不同事实表里含义一致，跨主题指标可以对上。
- **适合 OLAP**：维度过滤 + 事实聚合是列式/MPP 引擎最擅长的模式；StarRocks 的
  Duplicate Key / Primary Key 模型也按这个形状组织。
- **可扩展**：新增主题（例如区域、机型）时，增加一张聚合事实表即可，不必改已有事实。

---

## 六、失败重跑与治理闭环

| 机制 | 表 / 模块 | 作用 |
|---|---|---|
| 采集解耦 | `EtlPipeline.run()` | `source.fetch()` 在事务外执行；网络/文件 IO 不占用写事务 |
| 批次事务 | `Database.transaction()` | 任一层失败，ODS/DWD/DQ/DWS/ADS/水位整体回滚 |
| 批次日志 | `etl_batch_log` | 批次级输入、输出、异常、耗时；含 INSERT/UPDATE/UNCHANGED 三态 |
| 分层任务日志 | `etl_job_log` | ODS/DWD/DQ/DWS/ADS 每层的输入、输出、耗时、状态 |
| 逐条异常 | `dq_flight_anomaly` | 规则编码、字段、原始值、标准化值 |
| 规则结论 | `dq_rule_result` | 每条规则一次检查的通过率与阈值判定；`check_id = batch_id` |
| 异常隔离 | `dq_quarantine` | 维表映射不上的原始报文，修复后可重放 |
| 血缘 | `meta_lineage` | 表级上下游与影响分析 |

### 6.1 DWD 三态与水位口径

| 概念 | 定义 | 不要混淆 |
|---|---|---|
| DWD `INSERT` | 数据库中不存在该 `flight_id` | — |
| DWD `UPDATE` | `flight_id` 已存在，且业务字段发生变化 | 不把 `created_at` / `updated_at` / `batch_id` 当作业务字段 |
| DWD `UNCHANGED` | `flight_id` 已存在，业务字段完全一致，不执行写操作 | 不等于"跳过整条数据"：DWS/ADS 仍按日期重算 |
| `dwd_skip_cnt` | 同一批次内 `flight_id` 重复、去重丢弃的观测数 | 不是数据库已有记录数 |
| `source_duplicate_cnt` | 源端批次内 `row_hash` 一字不差的重复数 | 不含状态更新（同 `flight_id`、不同内容） |
| `last_flight_date` | 已成功处理到的业务日期上限（只按可解析日期、关键业务字段可用且未隔离的记录推进） | 不是源端 CDC 位点，也不是 `max(dwd.flight_date)` |
| `total_rows` | ODS 中该源的累计实际行数（COUNT，幂等） | 不是最近批次行数；最近批次见 `last_batch_rows` |
| `dq_quarantine.status` | `OPEN` / `RESOLVED` / `IGNORED`：隔离问题自己的重试状态 | 不参与业务水位推进；同一 `(source_row_hash, error_type)` 已有 `OPEN` 时不重复登记 |

增量起始日期：`last_flight_date - lookback_days`（默认 3 天）。回溯窗口只能
覆盖有限天数，不能替代基于变更日志的 CDC；空批次 / 全部隔离批次不推进日期。

#### 本轮新增 / 调整字段字典

| 表 | 字段 | 类型 | 含义 |
|---|---|---|---|
| `etl_batch_log` | `dwd_insert_cnt` | INT | 本批次新增的业务主键数 |
| `etl_batch_log` | `dwd_update_cnt` | INT | 业务字段变化、实际执行写入的行数 |
| `etl_batch_log` | `dwd_unchanged_cnt` | INT | 业务字段一致、未执行写入的行数（本轮新增） |
| `etl_batch_log` | `dwd_skip_cnt` | INT | 同批次内 `flight_id` 重复、去重丢弃的观测数 |
| `etl_batch_log` | `source_duplicate_cnt` | INT | 源端批次内 `row_hash` 完全重复的记录数（本轮新增） |
| `etl_batch_log` | `source_fingerprint` | VARCHAR(64) | 源批次指纹（本轮开始写入） |
| `etl_watermark` | `last_flight_date` | DATE | 已成功处理到的业务日期上限；只前进不后退（语义收紧） |
| `etl_watermark` | `last_run_at` | DATETIME | 最近一次成功运行时间 |
| `etl_watermark` | `total_rows` | INT | 该源累计落地 ODS 行数（COUNT，幂等；语义修正） |
| `etl_watermark` | `last_batch_rows` | INT | 最近一次成功批次的源端记录数（本轮新增） |
| `dq_rule_result` | `check_id` | VARCHAR(64) | 规则检查编号；本轮起等于 `etl_batch_log.batch_id` |
| `dq_rule_result` | `result_id` | INT AUTO_INCREMENT | 物理主键；`check_id` 本身不唯一 |
| `dq_rule_result` | `(check_id, rule_id)` | UNIQUE | 一个批次可保存多条规则结果，同一规则在同一批次只保留一条 |
| `dwd_flight` | `batch_id` | VARCHAR(32) | 最近一次**写入**该行的批次；UNCHANGED 时保留原值 |
| `dwd_flight` | `has_anomaly` | INT | 1 = 该航班至少命中一条质量规则；不代表一定不可入仓 |

### 6.2 事务成功后的日志失败

数据事务（含水位）提交成功即视为数据成功；随后的 `etl_batch_log` / `etl_job_log`
写入失败只记录到 `PipelineResult.log_errors` 与应用日志，**不会把已提交批次改成
FAILED**。事务提交前的失败则整体回滚，并在事务之外持久化 FAILED 批次与失败层信息。

`etl_batch_log` 停留在 `RUNNING` 时的恢复口径：

1. 用 `status = 'RUNNING' AND finished_at IS NULL` 找出可疑批次。
2. 用 `etl_watermark.last_batch_id` 或 `ods_flight` / `dwd_flight` 中是否存在该
   `batch_id`，判断数据事务是否已经提交。
3. 已提交则只需补写批次日志（成功日志是 upsert，可安全重放），或直接重跑同一窗口
   （流水线幂等）；未提交则说明事务已回滚，按普通失败批次处理。

### 6.3 指标目录与口径一致性

`metric_catalog` 与代码里的 `METRIC_DEFINITIONS` 是同一份事实源：

| 字段 | 用途 |
|---|---|
| `metric_id` / `metric_name` | 指标唯一编码与名称 |
| `business_definition` / `calculation_formula` | 业务定义与可复现公式 |
| `numerator` / `denominator` | 分子/分母口径 |
| `source_table` / `owner_layer` | 指标物化表与所属层 |
| `time_granularity` / `filter_conditions` / `null_handling` | 粒度、过滤与空值处理 |

核心口径：

| 指标 | 分子 | 分母 | 说明 |
|---|---|---|---|
| 航班总量 | `COUNT(*)` / `SUM(flight_cnt)` | — | DWD/DWS/ADS 三层分别登记 |
| 完成航班量 | `completed_cnt`（ARRIVED） | — | 不等于实际执飞 |
| 取消航班量 | `cancel_cnt`（CANCELLED） | — | 取消不进入延误均值 |
| 延误航班量 | `dep_delay_cnt`（DELAYED） | — | 起飞延误达到阈值 |
| 平均起飞延误 | `SUM(dep_delay_min)` | `COUNT(dep_delay_min)` | 空值不进入分母 |
| 准点率 | `on_time_cnt` | `flight_cnt` | 分母含取消/未知 |
| 取消率 | `cancel_cnt` | `flight_cnt` | 分母含全部班次 |
| 航线覆盖数 | `COUNT(DISTINCT route_id)` | — | 航线有向 |
| 航司机场覆盖 | `dep_airport_cnt` / `arr_airport_cnt` | — | 出发/到达角色分开 |
| 机场连接度 | `COUNT(DISTINCT route_id)` | — | 连接规模，不是航班量 |

**跨层差异必须可解释**：DWD 行数 → DWS `SUM(flight_cnt)` → ADS `flight_cnt` 应相等；
航线/机场/区域主题因过滤空编码或按角色拆分，分母不同，不能用同一数字强行对齐。

### 6.4 模型一致性审计

`model-check` 分三层：

| 类别 | 检查 | 失败含义 |
|---|---|---|
| 维度 | 主键/名称唯一、别名不遮蔽、航线机场存在、航线不自环、机场可归区、日期覆盖 | 硬错误 |
| 事实 | `flight_id` 唯一、日期有效、起降不同、时间顺序、`has_anomaly` 0/1、维表可关联 | 键/外键硬错误；数据质量问题为告警 |
| 汇总 | DWD ↔ DWS ↔ ADS 按日期对账（航班/航线/航司/机场/区域/区域 OD） | 汇总口径或重算缺口 |

刚性错误让 CLI 退出码非 0；未映射航司/机场等脏数据只告警，因为它们本来就应该进入
DQ/隔离链路，而不是把模型检查变成第二个质检器。

### 6.5 历史重算与索引

`rebuild-aggregates [--date|--since|--until]` 从 DWD 重算全部 DWS/ADS，
**每个目标日期先删除旧汇总行，再插入当前分组**，全部重算放在一个数据库事务里：

- 隔离修复、DWD 删除、维度重映射后，已消失的旧分组不会残留（避免重复计数）；
- 空日期重算会清空 DWS/网络/航司/区域 OD 旧行，航线覆盖表则铺满 `UNCOVERED`；
- 维度改名后刷新 DWS/ADS 的展示属性（DWS/ADS 加载事实时关联当前维表名称）；
- Schema 新增汇总列后回填历史分区；
- 历史状态更新、隔离重放后重算受影响日期；
- 中途失败整体回滚，不会留下"部分表新、部分表旧"或"旧行已删、新行未写"的状态。

索引分析（SQLite，7,520 行 DWD / 14 天）：

| 查询 | 修改前 | 修改后 |
|---|---|---|
| 按日期趋势 | `idx_dwd_date`，0.29 ms | 不变 |
| 按航司筛选 | `idx_dwd_airline`，0.06 ms | 不变 |
| 按出发机场筛选 | `idx_dwd_dep_ap`，0.16 ms | 不变 |
| 按到达机场筛选 | 无索引，走日期索引后过滤，4.51 ms | 新增 `idx_dwd_arr_ap`，走机场索引，0.16 ms |

这是 7,520 行 SQLite 的实测，不代表大规模数仓性能；不宣称 StarRocks 级别的优化。

隔离区闭环：

```
维表映射失败 → dq_quarantine 登记原始报文
            → 修 airport_aliases.csv / airlines.csv
            → init-db 重新装载维表
            → quarantine --requeue
            → 重新清洗、替换 DWD 旧行、重算 DWS/ADS
            → 标记 RESOLVED
```

---

## 七、OLAP 第二阶段（StarRocks）

第一阶段（当前）用 SQLite 把数仓逻辑跑通；第二阶段再换 StarRocks，不建议同时引入
Hadoop/Spark/Flink/Paimon。

StarRocks 落地时按下面的映射做，不改变现有逻辑：

| 当前表 | StarRocks 模型 | 分区 / 分桶建议 |
|---|---|---|
| `dim_*` | Primary Key（或 Unique Key） | 小表，`DISTRIBUTED BY HASH(主键) BUCKETS 1~4` |
| `dwd_flight` | Duplicate Key（明细保留）或 Primary Key（按 flight_id 去重） | `PARTITION BY RANGE(flight_date)` 按月；`HASH(route_id)` |
| `dws_*_daily` | Aggregate Key（`stat_date, 维度键`） | `PARTITION BY RANGE(stat_date)` 按月；`HASH(维度键)` |
| `ads_*` | Primary Key / Aggregate Key | 按月分区 |

可展示的优化点：

1. 明细模型 vs 聚合模型的存储与查询差异；
2. 分区裁剪：按 `stat_date` 过滤只扫目标月份；
3. 分桶：按 `route_id` / `airline_id` 分桶，避免数据倾斜；
4. 物化视图：把 `dws_*_daily` 的常用聚合预计算；
5. 同一 SQL 在 SQLite 与 StarRocks 上的耗时对比（必须实测后写，不预估）。

> 当前仓库**没有** StarRocks 运行时依赖，也没有性能数字。
> 在真正接入并跑出对比结果之前，不声称已完成 OLAP 优化。

---

## 八、面试速答

**Q：为什么用星型模型而不是雪花模型？**
维度不再拆成多级小表，减少 join；机场/航司/航线/日期的属性足够稳定，拆细收益低。

**Q：`dwd_flight` 的粒度是什么？**
一班航班在一个运营日期上的一次观测；业务键由航班号 + 日期 + 起降机场 + 计划起飞时间构成。

**Q：为什么航班量可以相加，准点率不能？**
航班量是可加度量；准点率是比率，必须用「准点班次 / 总班次」重算，直接相加会得到无意义的数。

**Q：机场表的 `total_flight_cnt` 为什么不能跨机场求和？**
一班航班同时计入出发和到达机场，跨机场求和会重复计数。

**Q：航线覆盖率的分母是什么？**
`dim_route` 的航线总数，而不是「当天出现过的航线」。否则没采到的航线会从分母消失，覆盖率永远接近 100%。

**Q：失败重跑怎么保证不重复？**
批次写入在一个事务里；`ods_flight.row_hash` 与 `dwd_flight.flight_id` 双重幂等；
DWS/ADS 按日期从 DWD 全量重算，重复跑结果不变。
