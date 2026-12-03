"""维度构建冲突检测测试。

重点验证：机场别名/同名不同码不会被静默吞掉，而是进入冲突清单。
"""

from __future__ import annotations

from pathlib import Path

from aerodata.dimensions import (
    REFERENCE_DIR,
    build_airport_rows,
    load_airport_aliases,
    load_airport_overrides,
    load_country_map,
    load_routes,
)

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class TestAirportConflictDetection:
    def test_同名不同编码会记录冲突(self) -> None:
        routes = [
            {
                "from": "测试机场", "from_iata": "AAA", "from_city": "甲", "from_country": "中国",
                "to": "乙机场", "to_iata": "BBB", "to_city": "乙", "to_country": "中国",
            },
            {
                "from": "测试机场", "from_iata": "CCC", "from_city": "丙", "from_country": "中国",
                "to": "丁机场", "to_iata": "DDD", "to_city": "丁", "to_country": "中国",
            },
        ]
        _, _, conflicts = build_airport_rows(routes, {}, {})
        assert any(item["type"] == "name_code_conflict" for item in conflicts)

    def test_人工别名覆盖既有编码会记录冲突(self) -> None:
        routes = [
            {
                "from": "甲机场", "from_iata": "AAA", "from_city": "甲", "from_country": "中国",
                "to": "乙机场", "to_iata": "BBB", "to_city": "乙", "to_country": "中国",
            },
        ]
        aliases = {
            "甲机场": {
                "alias_name": "甲机场",
                "airport_code": "CCC",
            }
        }
        _, _, conflicts = build_airport_rows(routes, {}, {}, aliases)
        assert any(item["type"] == "alias_override_conflict" for item in conflicts)

    def test_当前参考数据无冲突(self) -> None:
        routes = load_routes(PROJECT_ROOT / "data" / "reference" / "routes_daily.json")
        _, _, conflicts = build_airport_rows(
            routes,
            load_country_map(REFERENCE_DIR),
            load_airport_overrides(REFERENCE_DIR),
            load_airport_aliases(REFERENCE_DIR),
        )
        assert conflicts == []
