-- AeroData Pipeline 数仓 DDL（mysql）
-- 生成时间: 2026-12-03 15:42:20
-- 表数量: 31
-- 本文件由 scripts/export_sql.py 从 aerodata/db/schema.py 生成，请勿手改。

-- 先在目标实例创建数据库（按需取消注释）：
-- CREATE DATABASE IF NOT EXISTS aerodata
--   DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
-- USE aerodata;
SET NAMES utf8mb4;

-- ---------------------------------------------------------------------------
-- dim_airport: 机场维度表：机场标准编码与多语言名称，ODS/DWD 的名称标准化都依赖它
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_airport (
  airport_code VARCHAR(8) NOT NULL PRIMARY KEY,
  airport_name VARCHAR(128) NOT NULL,
  airport_name_norm VARCHAR(128) NOT NULL,
  airport_name_en VARCHAR(128),
  city VARCHAR(64),
  country VARCHAR(64),
  country_code CHAR(2),
  is_hub INT DEFAULT 0,
  source VARCHAR(32),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_airport_name_norm ON dim_airport (airport_name_norm);
CREATE INDEX idx_airport_country ON dim_airport (country);

-- ---------------------------------------------------------------------------
-- dim_airport_alias: 机场别名表：把采集到的各种写法映射到标准机场编码，解决机场代码不统一
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_airport_alias (
  alias_name VARCHAR(128) NOT NULL PRIMARY KEY,
  alias_name_norm VARCHAR(128) NOT NULL,
  airport_code VARCHAR(8) NOT NULL,
  source VARCHAR(32),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_alias_norm ON dim_airport_alias (alias_name_norm);
CREATE INDEX idx_alias_code ON dim_airport_alias (airport_code);

-- ---------------------------------------------------------------------------
-- dim_airline: 航空公司维度表：航空公司编码与名称，用于把采集到的中文名映射到标准编码
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_airline (
  airline_code VARCHAR(8) NOT NULL PRIMARY KEY,
  airline_name VARCHAR(128) NOT NULL,
  airline_name_norm VARCHAR(128) NOT NULL,
  airline_name_en VARCHAR(128),
  country VARCHAR(64),
  country_code CHAR(2),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_airline_name_norm ON dim_airline (airline_name_norm);

-- ---------------------------------------------------------------------------
-- dim_route: 航线维度表：出发/到达机场组合，航线级指标的分母
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_route (
  route_id VARCHAR(32) NOT NULL PRIMARY KEY,
  dep_airport_code VARCHAR(8) NOT NULL,
  arr_airport_code VARCHAR(8) NOT NULL,
  route_name VARCHAR(160),
  dep_city VARCHAR(64),
  arr_city VARCHAR(64),
  dep_country VARCHAR(64),
  arr_country VARCHAR(64),
  is_international INT DEFAULT 0,
  source VARCHAR(32),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_route_airports ON dim_route (dep_airport_code, arr_airport_code);

-- ---------------------------------------------------------------------------
-- dim_date: 日期维度表：自然日 -> 年/季/月/ISO 周/星期，供 DWS/ADS 按日历属性分析
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_date (
  date_key INT NOT NULL PRIMARY KEY,
  full_date DATE NOT NULL,
  year INT NOT NULL,
  quarter INT NOT NULL,
  month INT NOT NULL,
  week INT NOT NULL,
  day INT NOT NULL,
  day_of_week INT NOT NULL,
  is_weekend INT DEFAULT 0,
  month_name VARCHAR(16),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dim_date_full ON dim_date (full_date);
CREATE INDEX idx_dim_date_year_month ON dim_date (year, month);

-- ---------------------------------------------------------------------------
-- dim_region: 区域维度表：国家/地区 -> 大区映射，区域主题汇总的关联维度
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dim_region (
  country_code CHAR(2) NOT NULL PRIMARY KEY,
  country VARCHAR(64) NOT NULL,
  region_code VARCHAR(16) NOT NULL,
  region_name VARCHAR(64) NOT NULL,
  region_type VARCHAR(16) NOT NULL,
  parent_region VARCHAR(64),
  source VARCHAR(32),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_dim_region_code ON dim_region (region_code);

-- ---------------------------------------------------------------------------
-- ods_flight: ODS 原始层：采集源原样落地，附批次号与行哈希用于幂等
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ods_flight (
  ods_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  batch_id VARCHAR(32) NOT NULL,
  source_name VARCHAR(32) NOT NULL,
  flight_no VARCHAR(32),
  airline VARCHAR(128),
  dep_country VARCHAR(64),
  dep_city VARCHAR(64),
  dep_airport VARCHAR(128),
  dep_plan VARCHAR(32),
  dep_actual VARCHAR(32),
  arr_country VARCHAR(64),
  arr_city VARCHAR(64),
  arr_province VARCHAR(64),
  arr_airport VARCHAR(128),
  arr_plan VARCHAR(32),
  arr_actual VARCHAR(32),
  status VARCHAR(32),
  flight_date VARCHAR(32),
  src_md5 VARCHAR(64),
  row_hash VARCHAR(64) NOT NULL,
  source_file VARCHAR(255),
  ingest_time DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_ods_row_hash ON ods_flight (row_hash);
CREATE INDEX idx_ods_batch ON ods_flight (batch_id);
CREATE INDEX idx_ods_flight_date ON ods_flight (flight_date);
CREATE INDEX idx_ods_source ON ods_flight (source_name);

-- ---------------------------------------------------------------------------
-- dwd_flight: DWD 清洗明细层：字段标准化、维表关联、延误计算后的航班明细
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dwd_flight (
  flight_id VARCHAR(40) NOT NULL PRIMARY KEY,
  batch_id VARCHAR(32) NOT NULL,
  flight_date DATE NOT NULL,
  flight_no VARCHAR(32) NOT NULL,
  flight_no_raw VARCHAR(32),
  airline_id VARCHAR(8),
  airline_name VARCHAR(128),
  route_id VARCHAR(32),
  dep_airport_code VARCHAR(8),
  dep_airport_name VARCHAR(128),
  dep_city VARCHAR(64),
  dep_country VARCHAR(64),
  dep_country_code CHAR(2),
  arr_airport_code VARCHAR(8),
  arr_airport_name VARCHAR(128),
  arr_city VARCHAR(64),
  arr_country VARCHAR(64),
  arr_country_code CHAR(2),
  scheduled_dep_time DATETIME,
  actual_dep_time DATETIME,
  scheduled_arr_time DATETIME,
  actual_arr_time DATETIME,
  dep_delay_min INT,
  arr_delay_min INT,
  delay_status VARCHAR(16),
  flight_status VARCHAR(16),
  flight_status_raw VARCHAR(32),
  flight_duration_min INT,
  has_anomaly INT DEFAULT 0,
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_dwd_date ON dwd_flight (flight_date);
CREATE INDEX idx_dwd_airline ON dwd_flight (airline_id);
CREATE INDEX idx_dwd_dep_ap ON dwd_flight (dep_airport_code);
CREATE INDEX idx_dwd_arr_ap ON dwd_flight (arr_airport_code);
CREATE INDEX idx_dwd_route ON dwd_flight (route_id);

-- ---------------------------------------------------------------------------
-- dws_flight_daily: DWS 日汇总：日期 × 航空公司 × 出发机场 的航班量与延误指标
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_flight_daily (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stat_date DATE NOT NULL,
  airline_id VARCHAR(8) NOT NULL,
  airline_name VARCHAR(128),
  dep_airport_code VARCHAR(8) NOT NULL,
  dep_airport_name VARCHAR(128),
  flight_cnt INT DEFAULT 0,
  dep_delay_cnt INT DEFAULT 0,
  arr_delay_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  completed_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  completion_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  max_dep_delay_min INT,
  avg_arr_delay_min DECIMAL(10,2),
  max_arr_delay_min INT,
  avg_flight_duration_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dws_daily_grain ON dws_flight_daily (stat_date, airline_id, dep_airport_code);
CREATE INDEX idx_dws_daily_date ON dws_flight_daily (stat_date);

-- ---------------------------------------------------------------------------
-- dws_route_daily: DWS 航线日汇总：日期 × 航线 的航班量与平均延误
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_route_daily (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stat_date DATE NOT NULL,
  route_id VARCHAR(32) NOT NULL,
  route_name VARCHAR(160),
  dep_airport_code VARCHAR(8),
  arr_airport_code VARCHAR(8),
  flight_cnt INT DEFAULT 0,
  delay_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  completed_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  early_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  completion_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  max_dep_delay_min INT,
  avg_arr_delay_min DECIMAL(10,2),
  avg_flight_duration_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dws_route_grain ON dws_route_daily (stat_date, route_id);

-- ---------------------------------------------------------------------------
-- dws_airline_daily: DWS 航司主题日汇总：日期 × 航司 的供给规模与准点表现
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_airline_daily (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stat_date DATE NOT NULL,
  airline_id VARCHAR(8) NOT NULL,
  airline_name VARCHAR(128),
  flight_cnt INT DEFAULT 0,
  route_cnt INT DEFAULT 0,
  dep_airport_cnt INT DEFAULT 0,
  arr_airport_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  p90_dep_delay_min DECIMAL(10,2),
  max_dep_delay_min INT,
  avg_arr_delay_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dws_airline_grain ON dws_airline_daily (stat_date, airline_id);
CREATE INDEX idx_dws_airline_date ON dws_airline_daily (stat_date);

-- ---------------------------------------------------------------------------
-- dws_airport_daily: DWS 机场主题日汇总：日期 × 机场 的进出港航班量、航司与航线连接数
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_airport_daily (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stat_date DATE NOT NULL,
  airport_code VARCHAR(8) NOT NULL,
  airport_name VARCHAR(128),
  city VARCHAR(64),
  country VARCHAR(64),
  region_code VARCHAR(16),
  region_name VARCHAR(64),
  dep_flight_cnt INT DEFAULT 0,
  arr_flight_cnt INT DEFAULT 0,
  total_flight_cnt INT DEFAULT 0,
  airline_cnt INT DEFAULT 0,
  route_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  dep_on_time_cnt INT DEFAULT 0,
  dep_delayed_cnt INT DEFAULT 0,
  dep_cancel_cnt INT DEFAULT 0,
  arr_on_time_cnt INT DEFAULT 0,
  arr_delayed_cnt INT DEFAULT 0,
  arr_cancel_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  dep_on_time_rate DECIMAL(6,2),
  dep_delay_rate DECIMAL(6,2),
  arr_on_time_rate DECIMAL(6,2),
  arr_delay_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  avg_arr_delay_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dws_airport_grain ON dws_airport_daily (stat_date, airport_code);
CREATE INDEX idx_dws_airport_date ON dws_airport_daily (stat_date);

-- ---------------------------------------------------------------------------
-- dws_region_daily: DWS 区域主题日汇总：日期 × 大区 的航班供给与连接规模
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dws_region_daily (
  id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  stat_date DATE NOT NULL,
  region_code VARCHAR(16) NOT NULL,
  region_name VARCHAR(64) NOT NULL,
  dep_flight_cnt INT DEFAULT 0,
  arr_flight_cnt INT DEFAULT 0,
  route_cnt INT DEFAULT 0,
  airline_cnt INT DEFAULT 0,
  airport_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  avg_arr_delay_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dws_region_grain ON dws_region_daily (stat_date, region_code);
CREATE INDEX idx_dws_region_date ON dws_region_daily (stat_date);

-- ---------------------------------------------------------------------------
-- ads_network_daily: ADS 网络级日指标：全网航班量、准点率、取消率与航线覆盖率
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ads_network_daily (
  stat_date DATE NOT NULL PRIMARY KEY,
  flight_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  unknown_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  p90_dep_delay_min DECIMAL(10,2),
  airline_cnt INT DEFAULT 0,
  airport_cnt INT DEFAULT 0,
  route_cnt INT DEFAULT 0,
  route_total_cnt INT DEFAULT 0,
  route_coverage_rate DECIMAL(6,2),
  anomaly_flight_cnt INT DEFAULT 0,
  anomaly_rate DECIMAL(6,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_ads_network_date ON ads_network_daily (stat_date);

-- ---------------------------------------------------------------------------
-- ads_airline_daily: ADS 航司级日指标：承运人航班量、准点率、取消率与延误分位
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ads_airline_daily (
  stat_date DATE NOT NULL,
  airline_id VARCHAR(8) NOT NULL,
  airline_name VARCHAR(128),
  flight_cnt INT DEFAULT 0,
  route_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  p90_dep_delay_min DECIMAL(10,2),
  max_dep_delay_min INT,
  avg_arr_delay_min DECIMAL(10,2),
  dep_airport_cnt INT DEFAULT 0,
  arr_airport_cnt INT DEFAULT 0,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_ads_airline_grain ON ads_airline_daily (stat_date, airline_id);
CREATE INDEX idx_ads_airline_date ON ads_airline_daily (stat_date);

-- ---------------------------------------------------------------------------
-- ads_route_coverage_daily: ADS 航线覆盖日表：每条航线每天有没有航班，覆盖率与准点表现
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ads_route_coverage_daily (
  stat_date DATE NOT NULL,
  route_id VARCHAR(32) NOT NULL,
  route_name VARCHAR(160),
  dep_airport_code VARCHAR(8),
  arr_airport_code VARCHAR(8),
  is_international INT DEFAULT 0,
  flight_cnt INT DEFAULT 0,
  coverage_status VARCHAR(16) NOT NULL,
  on_time_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_cnt INT DEFAULT 0,
  delay_rate DECIMAL(6,2),
  early_cnt INT DEFAULT 0,
  early_rate DECIMAL(6,2),
  cancel_cnt INT DEFAULT 0,
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  avg_arr_delay_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_ads_route_grain ON ads_route_coverage_daily (stat_date, route_id);
CREATE INDEX idx_ads_route_status ON ads_route_coverage_daily (stat_date, coverage_status);

-- ---------------------------------------------------------------------------
-- ads_region_flow_daily: ADS 区域间交通流日表：日期 × 出发大区 × 到达大区（有向 OD）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ads_region_flow_daily (
  stat_date DATE NOT NULL,
  dep_region_code VARCHAR(16) NOT NULL,
  dep_region_name VARCHAR(64),
  arr_region_code VARCHAR(16) NOT NULL,
  arr_region_name VARCHAR(64),
  flight_cnt INT DEFAULT 0,
  on_time_cnt INT DEFAULT 0,
  delayed_cnt INT DEFAULT 0,
  early_cnt INT DEFAULT 0,
  cancel_cnt INT DEFAULT 0,
  on_time_rate DECIMAL(6,2),
  delay_rate DECIMAL(6,2),
  cancel_rate DECIMAL(6,2),
  avg_dep_delay_min DECIMAL(10,2),
  avg_arr_delay_min DECIMAL(10,2),
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_ads_region_flow_grain ON ads_region_flow_daily (stat_date, dep_region_code, arr_region_code);
CREATE INDEX idx_ads_region_flow_date ON ads_region_flow_daily (stat_date);

-- ---------------------------------------------------------------------------
-- dq_flight_anomaly: 数据质量异常记录表：每条命中规则的脏数据都留痕
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dq_flight_anomaly (
  anomaly_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  batch_id VARCHAR(32) NOT NULL,
  rule_code VARCHAR(32) NOT NULL,
  rule_name VARCHAR(64) NOT NULL,
  severity VARCHAR(8) NOT NULL,
  stat_date DATE,
  flight_id VARCHAR(40),
  flight_no VARCHAR(32),
  field_name VARCHAR(64),
  raw_value VARCHAR(255),
  normalized_value VARCHAR(255),
  message VARCHAR(512),
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_anomaly ON dq_flight_anomaly (batch_id, rule_code, flight_id, field_name, raw_value);
CREATE INDEX idx_anomaly_rule ON dq_flight_anomaly (rule_code);

-- ---------------------------------------------------------------------------
-- dq_quarantine: 异常数据隔离区：维表无法映射的记录连同原始报文一起留存，修好映射后可重放
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dq_quarantine (
  quarantine_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  batch_id VARCHAR(32) NOT NULL,
  flight_id VARCHAR(40),
  source_row_hash VARCHAR(64) NOT NULL,
  table_name VARCHAR(64) NOT NULL,
  error_type VARCHAR(32) NOT NULL,
  error_reason VARCHAR(512),
  raw_data TEXT NOT NULL,
  status VARCHAR(16) NOT NULL,
  created_at DATETIME NOT NULL,
  resolved_at DATETIME
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_quarantine ON dq_quarantine (batch_id, source_row_hash, error_type);
CREATE INDEX idx_quarantine_status ON dq_quarantine (status);
CREATE INDEX idx_quarantine_type ON dq_quarantine (error_type);

-- ---------------------------------------------------------------------------
-- dq_rule_result: 数据质量规则执行结果：每条规则每次检查的命中数、错误率与结论
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dq_rule_result (
  result_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  check_id VARCHAR(64) NOT NULL,
  rule_id VARCHAR(16) NOT NULL,
  rule_name VARCHAR(64) NOT NULL,
  dimension VARCHAR(16) NOT NULL,
  rule_type VARCHAR(24) NOT NULL,
  table_name VARCHAR(64) NOT NULL,
  field_name VARCHAR(64) NOT NULL,
  severity VARCHAR(8) NOT NULL,
  threshold DECIMAL(6,4) NOT NULL,
  checked_count INT DEFAULT 0,
  error_count INT DEFAULT 0,
  affected_rows INT DEFAULT 0,
  error_rate DECIMAL(8,5),
  status VARCHAR(8) NOT NULL,
  check_time DATETIME NOT NULL,
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_dq_rule_result ON dq_rule_result (check_id, rule_id);
CREATE INDEX idx_dq_rule_dim ON dq_rule_result (dimension);
CREATE INDEX idx_dq_rule_check_time ON dq_rule_result (check_time);

-- ---------------------------------------------------------------------------
-- etl_batch_log: 批次日志：记录每次 ETL 的来源、行数、耗时与异常统计
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS etl_batch_log (
  batch_id VARCHAR(32) NOT NULL PRIMARY KEY,
  source_name VARCHAR(32) NOT NULL,
  status VARCHAR(16) NOT NULL,
  started_at DATETIME NOT NULL,
  finished_at DATETIME,
  duration_sec INT,
  source_row_cnt INT DEFAULT 0,
  ods_new_cnt INT DEFAULT 0,
  ods_skip_cnt INT DEFAULT 0,
  dwd_insert_cnt INT DEFAULT 0,
  dwd_update_cnt INT DEFAULT 0,
  dwd_unchanged_cnt INT DEFAULT 0,
  dwd_skip_cnt INT DEFAULT 0,
  source_duplicate_cnt INT DEFAULT 0,
  anomaly_cnt INT DEFAULT 0,
  error_msg VARCHAR(1024),
  source_fingerprint VARCHAR(64)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_batch_source ON etl_batch_log (source_name);

-- ---------------------------------------------------------------------------
-- etl_watermark: 增量水位：记录每个采集源已成功处理到的业务日期与累计落地行数
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS etl_watermark (
  source_name VARCHAR(64) NOT NULL PRIMARY KEY,
  last_batch_id VARCHAR(32),
  last_flight_date DATE,
  last_run_at DATETIME,
  total_rows INT DEFAULT 0,
  last_batch_rows INT DEFAULT 0
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------------
-- etl_job_log: 分层任务日志：每个批次在每层（ODS/DWD/DQ/DWS/ADS）的输入、输出、耗时与状态
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS etl_job_log (
  job_log_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  job_id VARCHAR(64) NOT NULL,
  batch_id VARCHAR(32) NOT NULL,
  layer_name VARCHAR(16) NOT NULL,
  status VARCHAR(16) NOT NULL,
  started_at DATETIME NOT NULL,
  finished_at DATETIME,
  duration_ms INT,
  input_count INT DEFAULT 0,
  output_count INT DEFAULT 0,
  error_count INT DEFAULT 0,
  attempt INT DEFAULT 1,
  error_message VARCHAR(1024),
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_etl_job_batch ON etl_job_log (batch_id);
CREATE INDEX idx_etl_job_layer ON etl_job_log (layer_name);
CREATE INDEX idx_etl_job_status ON etl_job_log (status);

-- ---------------------------------------------------------------------------
-- ingestion_task_log: 采集任务日志：任务状态、重试次数、耗时与源指纹，用于采集成功率与时延统计
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS ingestion_task_log (
  task_id VARCHAR(48) NOT NULL PRIMARY KEY,
  job_name VARCHAR(64) NOT NULL,
  source_name VARCHAR(64) NOT NULL,
  source_type VARCHAR(32) NOT NULL,
  status VARCHAR(16) NOT NULL,
  attempt INT DEFAULT 1,
  max_attempts INT DEFAULT 1,
  started_at DATETIME NOT NULL,
  finished_at DATETIME,
  duration_ms INT,
  row_count INT DEFAULT 0,
  source_fingerprint VARCHAR(64),
  changed INT DEFAULT 1,
  error_type VARCHAR(64),
  error_msg VARCHAR(1024),
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE INDEX idx_ingest_task_job ON ingestion_task_log (job_name);
CREATE INDEX idx_ingest_task_status ON ingestion_task_log (status);
CREATE INDEX idx_ingest_task_started ON ingestion_task_log (started_at);

-- ---------------------------------------------------------------------------
-- monitor_metric: 监控指标快照：采集量、成功率、更新延迟、缺失率、重复率与规则失败率
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS monitor_metric (
  metric_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  check_time DATETIME NOT NULL,
  stat_date DATE,
  metric_group VARCHAR(24) NOT NULL,
  metric_name VARCHAR(64) NOT NULL,
  metric_value DECIMAL(18,4),
  metric_unit VARCHAR(16),
  dimension VARCHAR(64) DEFAULT '',
  dimension_value VARCHAR(64) DEFAULT '',
  threshold DECIMAL(18,4),
  status VARCHAR(8) NOT NULL,
  message VARCHAR(512),
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_monitor_metric ON monitor_metric (check_time, metric_group, metric_name, dimension_value);
CREATE INDEX idx_monitor_metric_group ON monitor_metric (metric_group);

-- ---------------------------------------------------------------------------
-- monitor_alert: 监控告警记录：指标越阈时落库，支持确认与消解
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS monitor_alert (
  alert_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  alert_key VARCHAR(128) NOT NULL,
  metric_group VARCHAR(24) NOT NULL,
  metric_name VARCHAR(64) NOT NULL,
  severity VARCHAR(8) NOT NULL,
  metric_value DECIMAL(18,4),
  threshold DECIMAL(18,4),
  message VARCHAR(512),
  status VARCHAR(16) NOT NULL,
  triggered_at DATETIME NOT NULL,
  resolved_at DATETIME,
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_monitor_alert ON monitor_alert (alert_key);
CREATE INDEX idx_monitor_alert_status ON monitor_alert (status);

-- ---------------------------------------------------------------------------
-- meta_lineage: 表级数据血缘：上下游表、加工方式与说明
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta_lineage (
  lineage_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  upstream_table VARCHAR(64) NOT NULL,
  downstream_table VARCHAR(64) NOT NULL,
  layer_from VARCHAR(16) NOT NULL,
  layer_to VARCHAR(16) NOT NULL,
  transform_type VARCHAR(32) NOT NULL,
  description VARCHAR(255),
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_meta_lineage ON meta_lineage (upstream_table, downstream_table);
CREATE INDEX idx_meta_lineage_up ON meta_lineage (upstream_table);
CREATE INDEX idx_meta_lineage_down ON meta_lineage (downstream_table);

-- ---------------------------------------------------------------------------
-- meta_table_schema: 表结构快照：用于检测字段新增/删除/类型变化等 Schema 演进
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta_table_schema (
  table_name VARCHAR(64) NOT NULL PRIMARY KEY,
  schema_hash VARCHAR(64) NOT NULL,
  column_cnt INT DEFAULT 0,
  columns_json TEXT,
  captured_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- ---------------------------------------------------------------------------
-- meta_schema_change: Schema 变更流水：字段新增、删除、类型与可空性变化
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta_schema_change (
  change_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  table_name VARCHAR(64) NOT NULL,
  column_name VARCHAR(64) NOT NULL,
  change_type VARCHAR(24) NOT NULL,
  old_value VARCHAR(128),
  new_value VARCHAR(128),
  detected_at DATETIME NOT NULL,
  created_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_meta_schema_change ON meta_schema_change (table_name, column_name, change_type, detected_at);
CREATE INDEX idx_meta_schema_change_table ON meta_schema_change (table_name);
CREATE INDEX idx_meta_schema_change_time ON meta_schema_change (detected_at);

-- ---------------------------------------------------------------------------
-- meta_partition: 分区登记：按日期分区的物理/逻辑分区清单与行数统计
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS meta_partition (
  partition_id INT NOT NULL AUTO_INCREMENT PRIMARY KEY,
  table_name VARCHAR(64) NOT NULL,
  partition_key VARCHAR(64) NOT NULL,
  partition_value VARCHAR(32) NOT NULL,
  partition_name VARCHAR(64) NOT NULL,
  row_count INT DEFAULT 0,
  status VARCHAR(16) DEFAULT 'ACTIVE',
  created_at DATETIME NOT NULL,
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_meta_partition ON meta_partition (table_name, partition_value);
CREATE INDEX idx_meta_partition_table ON meta_partition (table_name);

-- ---------------------------------------------------------------------------
-- metric_catalog: 统一指标目录：指标口径、公式、分子/分母、来源表与所属层
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS metric_catalog (
  metric_id VARCHAR(32) NOT NULL PRIMARY KEY,
  metric_name VARCHAR(64) NOT NULL,
  metric_description VARCHAR(255),
  business_definition VARCHAR(512) NOT NULL,
  calculation_formula VARCHAR(512) NOT NULL,
  numerator VARCHAR(255),
  denominator VARCHAR(255),
  source_table VARCHAR(64) NOT NULL,
  time_granularity VARCHAR(32) NOT NULL,
  filter_conditions VARCHAR(512),
  null_handling VARCHAR(255),
  owner_layer VARCHAR(16) NOT NULL,
  metric_version VARCHAR(16) DEFAULT 'v1',
  updated_at DATETIME NOT NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
CREATE UNIQUE INDEX uk_metric_name ON metric_catalog (metric_name);
