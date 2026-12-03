-- AeroData Pipeline 查询示例
-- 方言：SQLite（MySQL 下把 LIMIT 之前的语句原样使用即可；日期函数按需调整）
-- 这些查询直接对应 README 与 docs/DATA_MODEL.md 里的指标口径。

-- ===========================================================================
-- 1. ODS 原始层：数据从哪来、每个批次进了多少
-- ===========================================================================
SELECT source_name, batch_id, COUNT(*) AS raw_rows, MIN(ingest_time) AS first_seen
FROM ods_flight
GROUP BY source_name, batch_id
ORDER BY first_seen DESC;

-- 原始记录抽样（保留采集原值，不做标准化）
SELECT ods_id, batch_id, source_name, flight_no, airline, dep_airport, arr_airport,
       dep_plan, arr_plan, status, flight_date, row_hash
FROM ods_flight
ORDER BY ods_id DESC
LIMIT 20;

-- ===========================================================================
-- 2. DWD 明细层：一条记录就是一班航班的一次观测
-- ===========================================================================
-- 航班业务主键唯一性检查：结果应为 0 行
SELECT flight_id, COUNT(*) AS cnt
FROM dwd_flight
GROUP BY flight_id
HAVING COUNT(*) > 1;

-- 维表关联完整性：机场/航司编码在维表中不存在的行
SELECT 'dep_airport' AS issue, COUNT(*) AS cnt
FROM dwd_flight f
LEFT JOIN dim_airport a ON f.dep_airport_code = a.airport_code
WHERE f.dep_airport_code <> '' AND a.airport_code IS NULL
UNION ALL
SELECT 'arr_airport', COUNT(*)
FROM dwd_flight f
LEFT JOIN dim_airport a ON f.arr_airport_code = a.airport_code
WHERE f.arr_airport_code <> '' AND a.airport_code IS NULL
UNION ALL
SELECT 'airline', COUNT(*)
FROM dwd_flight f
LEFT JOIN dim_airline al ON f.airline_id = al.airline_code
WHERE f.airline_id <> '' AND al.airline_code IS NULL;

-- 延误分布（按航司）
SELECT airline_id, airline_name,
       COUNT(*) AS flight_cnt,
       ROUND(AVG(dep_delay_min), 2) AS avg_dep_delay_min,
       MAX(dep_delay_min) AS max_dep_delay_min
FROM dwd_flight
WHERE dep_delay_min IS NOT NULL
GROUP BY airline_id, airline_name
ORDER BY flight_cnt DESC;

-- ===========================================================================
-- 3. DWS 主题汇总层
-- ===========================================================================
-- 航线运营：航班供给最多的航线
SELECT stat_date, route_id, route_name, flight_cnt, on_time_rate,
       avg_dep_delay_min, avg_arr_delay_min
FROM dws_route_daily
ORDER BY flight_cnt DESC, stat_date DESC
LIMIT 20;

-- 航司对比：覆盖广、准点率
SELECT stat_date, airline_id, airline_name,
       flight_cnt, route_cnt, dep_airport_cnt, arr_airport_cnt,
       on_time_rate, p90_dep_delay_min
FROM dws_airline_daily
ORDER BY flight_cnt DESC, on_time_rate DESC
LIMIT 20;

-- 机场连接度：连接航线/航司最多的机场
SELECT stat_date, airport_code, airport_name, city, region_name,
       dep_flight_cnt, arr_flight_cnt, total_flight_cnt,
       airline_cnt, route_cnt
FROM dws_airport_daily
ORDER BY route_cnt DESC, total_flight_cnt DESC
LIMIT 20;

-- 区域交通：不同大区的供给规模
SELECT stat_date, region_code, region_name,
       dep_flight_cnt, arr_flight_cnt, route_cnt, airline_cnt, airport_cnt,
       on_time_rate
FROM dws_region_daily
ORDER BY stat_date DESC, dep_flight_cnt DESC;

-- ===========================================================================
-- 4. ADS 应用层：看板直接读的指标
-- ===========================================================================
-- 全网日趋势
SELECT stat_date, flight_cnt, on_time_rate, delay_rate, cancel_rate,
       avg_dep_delay_min, route_cnt, route_total_cnt, route_coverage_rate
FROM ads_network_daily
ORDER BY stat_date;

-- 未覆盖航线（覆盖率分母来自 dim_route，不是"当天出现过的航线"）
SELECT stat_date, route_id, route_name, dep_airport_code, arr_airport_code
FROM ads_route_coverage_daily
WHERE coverage_status = 'UNCOVERED'
ORDER BY stat_date DESC, route_id
LIMIT 50;

-- ===========================================================================
-- 5. 星型模型：日期维度与区域维度
-- ===========================================================================
-- 按星期看航班量与准点率（dim_date 提供日历属性）
SELECT d.day_of_week, d.is_weekend,
       SUM(a.flight_cnt) AS flight_cnt,
       ROUND(100.0 * SUM(a.flight_cnt * a.on_time_rate) / SUM(a.flight_cnt), 2)
           AS weighted_on_time_rate
FROM ads_network_daily a
JOIN dim_date d ON d.full_date = a.stat_date
GROUP BY d.day_of_week, d.is_weekend
ORDER BY d.day_of_week;

-- 大区之间的航线连接（出发大区 → 到达大区）
SELECT r1.region_name AS dep_region,
       r2.region_name AS arr_region,
       COUNT(*) AS flight_cnt
FROM dwd_flight f
JOIN dim_airport a1 ON f.dep_airport_code = a1.airport_code
JOIN dim_region r1 ON a1.country_code = r1.country_code
JOIN dim_airport a2 ON f.arr_airport_code = a2.airport_code
JOIN dim_region r2 ON a2.country_code = r2.country_code
GROUP BY r1.region_name, r2.region_name
ORDER BY flight_cnt DESC;

-- ===========================================================================
-- 6. 数据质量与治理
-- ===========================================================================
-- 异常按规则聚合
SELECT rule_code, rule_name, severity, COUNT(*) AS hit_cnt,
       COUNT(DISTINCT flight_id) AS affected_flights
FROM dq_flight_anomaly
GROUP BY rule_code, rule_name, severity
ORDER BY hit_cnt DESC;

-- 最近一次规则结论：哪条规则没过、错误率多少
SELECT rule_id, rule_name, dimension, status, checked_count, error_count,
       affected_rows, ROUND(error_rate * 100, 4) AS error_rate_pct, check_time
FROM dq_rule_result
WHERE check_time = (SELECT MAX(check_time) FROM dq_rule_result)
ORDER BY status DESC, error_rate DESC;

-- 隔离区：等待修复维表映射的记录
SELECT quarantine_id, batch_id, error_type, error_reason, status, created_at
FROM dq_quarantine
WHERE status = 'OPEN'
ORDER BY quarantine_id DESC;

-- 批次与分层任务日志：哪一层慢、哪一层失败
SELECT j.batch_id, j.layer_name, j.status, j.input_count, j.output_count,
       j.error_count, j.duration_ms
FROM etl_job_log j
ORDER BY j.job_log_id DESC
LIMIT 50;

-- ===========================================================================
-- 7. 血缘影响分析（表级）
-- ===========================================================================
-- 改 dim_airport 会影响哪些下游表
SELECT downstream_table, layer_to, transform_type, description
FROM meta_lineage
WHERE upstream_table = 'dim_airport'
ORDER BY downstream_table;

-- ===========================================================================
-- 8. Phase 2 分析层：完整口径、机场角色拆分、区域 OD、指标目录
-- ===========================================================================
-- 航班主题：计数 + 比率（分母为 flight_cnt，含取消/未知）
SELECT stat_date, airline_id, dep_airport_code,
       flight_cnt, on_time_cnt, dep_delay_cnt, cancel_cnt, completed_cnt,
       on_time_rate, delay_rate, cancel_rate, completion_rate
FROM dws_flight_daily
ORDER BY stat_date, airline_id, dep_airport_code;

-- 机场主题：出港/进港分开的准点与延误率
SELECT stat_date, airport_code,
       dep_flight_cnt, dep_on_time_cnt, dep_delayed_cnt, dep_cancel_cnt,
       dep_on_time_rate, dep_delay_rate,
       arr_flight_cnt, arr_on_time_cnt, arr_delayed_cnt, arr_cancel_cnt,
       arr_on_time_rate, arr_delay_rate
FROM dws_airport_daily
ORDER BY stat_date, airport_code;

-- 区域间有向 OD：A→B 与 B→A 是两行
SELECT stat_date, dep_region_code, dep_region_name,
       arr_region_code, arr_region_name,
       flight_cnt, on_time_rate, delay_rate, cancel_rate
FROM ads_region_flow_daily
ORDER BY stat_date, dep_region_code, arr_region_code;

-- 统一指标目录：公式、分子/分母、来源表、粒度、空值处理
SELECT metric_id, metric_name, owner_layer, source_table,
       calculation_formula, numerator, denominator, null_handling
FROM metric_catalog
ORDER BY owner_layer, metric_id;
