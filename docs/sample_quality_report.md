# 航空数据质量报告
生成时间：2026-12-03 15:36:10
数据范围：batch（批次 `simulato_20261203153603_10f7bfb4`）

## 一、批次概览
| 指标 | 值 |
|---|---|
| 采集源 | simulator |
| 批次号 | simulato_20261203153603_10f7bfb4 |
| 状态 | SUCCESS |
| 源端记录数 | 7628 |
| ODS 新增 / 幂等跳过 | 7538 / 90 |
| DWD 新增 / 更新 / 未变化 / 批内去重 | 7520 / 0 / 0 / 108 |
| 质量异常观测 / 去重入库 | 454 / 451 |
| 耗时(秒) | 7 |

## 二、数据质量总览
本次共产生 **454** 条异常观测，按唯一键去重后入库 **451** 条（航班总数 7520 条，异常密度 6.0%）。

**按严重度**
| 严重度 | 命中数 |
|---|---|
| ERROR | 209 |
| WARN | 242 |

**按规则**
| 规则编码 | 规则名称 | 严重度 | 命中数 |
|---|---|---|---|
| DUPLICATE_FLIGHT | 同一批次航班重复 | WARN | 108 |
| UNKNOWN_AIRLINE | 航空公司未匹配到维表 | WARN | 68 |
| MISSING_REQUIRED_FIELD | 必填字段缺失 | ERROR | 62 |
| INVALID_FLIGHT_DURATION | 飞行时长异常 | ERROR | 42 |
| ARRIVAL_BEFORE_DEPARTURE | 到达早于起飞 | ERROR | 41 |
| INVALID_TIME_FORMAT | 时间格式不规范 | WARN | 36 |
| UNKNOWN_AIRPORT | 机场未匹配到维表 | ERROR | 36 |
| INVALID_TIME_VALUE | 时间值非法 | ERROR | 28 |
| MISSING_ACTUAL_TIME | 缺少实际时间 | WARN | 23 |
| DELAY_OUT_OF_RANGE | 延误超出合理范围 | WARN | 7 |

## 三、规则结论（每条规则过没过）
> `SKIPPED` 表示该规则依赖外部真值数据（官方时刻表等），**当前未评估**，不等于通过。
| 规则编号 | 规则 | 维度 | 类型 | 严重度 | 阈值 | 检查行数 | 异常数 | 错误率 | 结论 |
|---|---|---|---|---|---|---|---|---|---|
| DQ-A-001 | 航班时刻与官方时刻表一致 | Accuracy | reference | ERROR | 0.05 | 0 | 0 | 0.0000% | SKIPPED |
| DQ-A-002 | 实际起降时刻与官方记录一致 | Accuracy | reference | ERROR | 0.05 | 0 | 0 | 0.0000% | SKIPPED |
| DQ-C-001 | 必填字段缺失 | Completeness | not_null | ERROR | 0.01 | 7520 | 62 | 0.8245% | PASS |
| DQ-C-002 | 时间字段缺失 | Completeness | not_null | WARN | 0.05 | 7520 | 0 | 0.0000% | PASS |
| DQ-C-003 | 缺少实际时间 | Completeness | not_null | WARN | 0.1 | 7520 | 23 | 0.3059% | PASS |
| DQ-S-001 | 状态与时间矛盾 | Consistency | cross_field | WARN | 0.02 | 7520 | 0 | 0.0000% | PASS |
| DQ-S-002 | 到达早于起飞 | Consistency | cross_field | ERROR | 0.01 | 7520 | 41 | 0.5452% | PASS |
| DQ-S-003 | 机场未匹配到维表 | Consistency | referential | ERROR | 0.01 | 7520 | 36 | 0.4787% | PASS |
| DQ-S-004 | 航空公司未匹配到维表 | Consistency | referential | WARN | 0.05 | 7520 | 68 | 0.9043% | PASS |
| DQ-S-005 | 航班号前缀非已知航司 | Consistency | referential | WARN | 0.05 | 7520 | 0 | 0.0000% | PASS |
| DQ-S-006 | 国家与维表不一致 | Consistency | cross_field | WARN | 0.02 | 7520 | 0 | 0.0000% | PASS |
| DQ-T-001 | 数据更新延迟 | Timeliness | freshness | WARN | 1 | 1 | 1 | 100.0000% | WARN |
| DQ-U-001 | 同一批次航班重复 | Uniqueness | unique | WARN | 0.02 | 7520 | 108 | 1.4362% | PASS |
| DQ-V-001 | 航班号格式非法 | Validity | regex | ERROR | 0.01 | 7520 | 0 | 0.0000% | PASS |
| DQ-V-002 | 时间格式不规范 | Validity | regex | WARN | 0.05 | 7520 | 38 | 0.4787% | PASS |
| DQ-V-003 | 时间值非法 | Validity | range | ERROR | 0.01 | 7520 | 29 | 0.3723% | PASS |
| DQ-V-004 | 飞行时长异常 | Validity | range | ERROR | 0.01 | 7520 | 42 | 0.5585% | PASS |
| DQ-V-005 | 延误超出合理范围 | Validity | range | WARN | 0.01 | 7520 | 7 | 0.0931% | PASS |

### 按质量维度汇总
| 维度 | 规则数 | 通过 | 警告 | 失败 | 跳过 | 检查次数 | 异常数 | 错误率 |
|---|---|---|---|---|---|---|---|---|
| 准确性 | 2 | 0 | 0 | 0 | 2 | 0 | 0 | 0.0000% |
| 完整性 | 3 | 3 | 0 | 0 | 0 | 22560 | 85 | 37.6800% |
| 一致性 | 6 | 6 | 0 | 0 | 0 | 45120 | 145 | 32.1400% |
| 时效性 | 1 | 0 | 1 | 0 | 0 | 1 | 1 | 10000.0000% |
| 唯一性 | 1 | 1 | 0 | 0 | 0 | 7520 | 108 | 143.6200% |
| 有效性 | 5 | 5 | 0 | 0 | 0 | 37600 | 116 | 30.8500% |

## 四、异常明细采样（每条规则最多 3 条）
| 严重度 | 规则 | 字段 | 原始值 | 标准化值 | 说明 |
|---|---|---|---|---|---|
| ERROR | ARRIVAL_BEFORE_DEPARTURE | actual_arr_time | 2026-11-18 03:17:00 |  | 实际到达 2026-11-18 03:17:00 早于实际起飞 2026-11-18 23:47:00 |
| ERROR | ARRIVAL_BEFORE_DEPARTURE | actual_arr_time | 2026-11-18 04:21:00 |  | 实际到达 2026-11-18 04:21:00 早于实际起飞 2026-11-18 23:36:00 |
| ERROR | ARRIVAL_BEFORE_DEPARTURE | actual_arr_time | 2026-11-19 05:02:00 |  | 实际到达 2026-11-19 05:02:00 早于实际起飞 2026-11-19 05:32:00 |
| ERROR | INVALID_FLIGHT_DURATION | flight_duration_min | 1431 | 1431 | 飞行时长 1431 分钟超出合理区间 |
| ERROR | INVALID_FLIGHT_DURATION | flight_duration_min | 1350 | 1350 | 飞行时长 1350 分钟超出合理区间 |
| ERROR | INVALID_FLIGHT_DURATION | flight_duration_min | 1350 | 1350 | 飞行时长 1350 分钟超出合理区间 |
| ERROR | INVALID_TIME_VALUE | scheduled_dep_time | 08:60 |  | 计划起飞时间取值非法：'08:60' |
| ERROR | INVALID_TIME_VALUE | actual_dep_time | 24:30 |  | 实际起飞时间取值非法：'24:30' |
| ERROR | INVALID_TIME_VALUE | actual_dep_time | 24:30 |  | 实际起飞时间取值非法：'24:30' |
| ERROR | MISSING_REQUIRED_FIELD | flight_no |  |  | 航班号为空 |
| ERROR | MISSING_REQUIRED_FIELD | flight_no |  |  | 航班号为空 |
| ERROR | MISSING_REQUIRED_FIELD | airline_name |  |  | 航空公司为空 |
| ERROR | UNKNOWN_AIRPORT | dep_airport_code | 某某国际机场 |  | 出发机场 '某某国际机场' 未匹配到 dim_airport |
| ERROR | UNKNOWN_AIRPORT | dep_airport_code | 某某国际机场 |  | 出发机场 '某某国际机场' 未匹配到 dim_airport |
| ERROR | UNKNOWN_AIRPORT | dep_airport_code | 某某国际机场 |  | 出发机场 '某某国际机场' 未匹配到 dim_airport |
| WARN | DELAY_OUT_OF_RANGE | arr_delay_min | 1464 |  | 到达延误 1464 分钟超出 24 小时范围 |
| WARN | DELAY_OUT_OF_RANGE | arr_delay_min | 1443 |  | 到达延误 1443 分钟超出 24 小时范围 |
| WARN | DELAY_OUT_OF_RANGE | arr_delay_min | 1488 |  | 到达延误 1488 分钟超出 24 小时范围 |
| WARN | DUPLICATE_FLIGHT | flight_id | b56551f4a3600f945642ed4dead65b86 | 2 | 航班 MH9201 在本批次出现 2 次 |
| WARN | DUPLICATE_FLIGHT | flight_id | 8f20fb06767339a013f9d27fbe50a6db | 2 | 航班 UB7004 在本批次出现 2 次 |
| WARN | DUPLICATE_FLIGHT | flight_id | bcd3f99b9b76b473cd592949966390c6 | 2 | 航班 NH7504 在本批次出现 2 次 |
| WARN | INVALID_TIME_FORMAT | scheduled_dep_time | 8:05 | 2026-11-18 08:05:00 | 计划起飞时间写法不规范：'8:05' |
| WARN | INVALID_TIME_FORMAT | actual_dep_time | ??:?? |  | 实际起飞时间写法不规范：'??:??' |
| WARN | INVALID_TIME_FORMAT | scheduled_dep_time | 8:05 | 2026-11-19 08:05:00 | 计划起飞时间写法不规范：'8:05' |
| WARN | MISSING_ACTUAL_TIME | actual_dep_time |  |  | 状态为已起飞但缺少实际起飞时间 |
| WARN | MISSING_ACTUAL_TIME | actual_dep_time |  |  | 状态为已到达但缺少实际起飞时间 |
| WARN | MISSING_ACTUAL_TIME | actual_dep_time |  |  | 状态为已到达但缺少实际起飞时间 |
| WARN | UNKNOWN_AIRLINE | airline_id | 无名航空 |  | 航空公司 '无名航空' 未匹配到 dim_airline |
| WARN | UNKNOWN_AIRLINE | airline_id | 无名航空 |  | 航空公司 '无名航空' 未匹配到 dim_airline |
| WARN | UNKNOWN_AIRLINE | airline_id | 无名航空 |  | 航空公司 '无名航空' 未匹配到 dim_airline |

## 五、航班统计指标
| 指标 | 值 |
|---|---|
| 航班总量 | 7520 |
| 统计天数 | 14 |
| 涉及航空公司数 | 33 |
| 涉及航线条数 | 269 |
| 涉及机场数 | 42 |
| 航班延误率(%) | 23.59 |
| 航班准点率(%) | 60.78 |
| 取消班次 | 336 |
| 平均起飞延误(分钟) | 12.76 |
| 最大起飞延误(分钟) | 1437 |
| 平均到达延误(分钟) | 68.99 |
| 最大到达延误(分钟) | 1488 |
| 平均飞行时长(分钟) | 186.6 |

### 各航空公司航班量 TOP
| 航空公司编码 | 航空公司 | 航班量 | 平均起飞延误(分钟) |
|---|---|---|---|
| K6 | 柬埔寨吴哥航空 | 774 | 22.31 |
| VN | 越南航空 | 644 | 2.92 |
| VJ | 越捷航空 | 632 | 15.73 |
| TG | 泰国国际航空 | 443 | 26.87 |
| WE | 泰国微笑航空 | 422 | 6.5 |
| FD | 泰国亚洲航空 | 420 | -1.69 |
| SL | 泰狮航 | 407 | 10.33 |
| PG | 曼谷航空 | 400 | 7.82 |
| ID | 巴迪航空 | 272 | 18.09 |
| MH | 马来西亚航空 | 245 | -4.32 |

### 各机场起降量 TOP
| 角色 | 机场编码 | 机场 | 航班量 |
|---|---|---|---|
| 出发 | BKK | 素万那普 | 892 |
| 出发 | SIN | 新加坡樟宜 | 741 |
| 出发 | CXR | 芽庄卡姆拉恩 | 610 |
| 出发 | DMK | 廊曼 | 609 |
| 出发 | KUL | 吉隆坡 | 561 |
| 出发 | PNH | 金边 | 500 |
| 出发 | HKT | 普吉 | 360 |
| 出发 | SGN | 胡志明市新山 | 322 |
| 出发 | CGK | 雅加达苏加诺-哈达 | 273 |
| 出发 | HAN | 河内内拜 | 263 |
| 到达 | PVG | 上海浦东 | 710 |
| 到达 | CAN | 广州白云 | 586 |
| 到达 | CTU | 成都双流 | 533 |
| 到达 | XMN | 厦门高崎 | 382 |
| 到达 | NNG | 南宁吴圩 | 377 |
| 到达 | SZX | 深圳宝安 | 377 |
| 到达 | PEK | 北京首都 | 340 |
| 到达 | HGH | 杭州萧山 | 254 |
| 到达 | WUH | 武汉天河 | 227 |
| 到达 | PKX | 北京大兴 | 226 |

### 航线平均延误 TOP（最延误）
| 航线 | 出发 | 到达 | 航班量 | 平均起飞延误(分钟) | 最大起飞延误(分钟) |
|---|---|---|---|---|---|
| 廊曼-杭州萧山 | DMK | HGH | 19 | 113.47 | 1437 |
| 文莱-北京大兴 | BWN | PKX | 22 | 85.05 | 557 |
| 吉隆坡-南宁吴圩 | KUL | NNG | 27 | 84.63 | 931 |
| 素万那普-杭州萧山 | BKK | HGH | 27 | 83.59 | 558 |
| 马尼拉-北京首都 | MNL | PEK | 26 | 82.42 | 579 |
| 新加坡樟宜-宁波栎社 | SIN | NGB | 28 | 76.43 | 550 |
| 芭堤雅乌塔堡-贵阳龙洞堡 | UTP | KWE | 28 | 73.61 | 678 |
| 金边-福州长乐 | PNH | FOC | 20 | 71.45 | 929 |
| 芽庄卡姆拉恩-上海浦东 | CXR | PVG | 25 | 70.28 | 522 |
| 仰光-广州白云 | RGN | CAN | 27 | 70.11 | 443 |

## 六、各层数据规模
| 数据表 | 行数 |
|---|---|
| dim_airport | 86 |
| dim_airport_alias | 89 |
| dim_airline | 54 |
| dim_route | 268 |
| dim_date | 365 |
| dim_region | 25 |
| ods_flight | 7538 |
| dwd_flight | 7520 |
| dws_flight_daily | 1291 |
| dws_route_daily | 3747 |
| dws_airline_daily | 462 |
| dws_airport_daily | 1204 |
| dws_region_daily | 70 |
| ads_network_daily | 14 |
| ads_airline_daily | 462 |
| ads_route_coverage_daily | 3752 |
| ads_region_flow_daily | 84 |
| dq_flight_anomaly | 451 |
| dq_quarantine | 74 |
| dq_rule_result | 18 |
| etl_batch_log | 1 |
| etl_watermark | 1 |
| etl_job_log | 5 |
| ingestion_task_log | 0 |
| monitor_metric | 0 |
| monitor_alert | 0 |
| meta_lineage | 0 |
| meta_table_schema | 0 |
| meta_schema_change | 0 |
| meta_partition | 0 |
| metric_catalog | 21 |
