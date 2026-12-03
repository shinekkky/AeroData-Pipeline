"""从代码里的表结构定义导出 SQL DDL。

数仓只有一份表结构事实源（``aerodata/db/schema.py``），SQL 文件由它生成，
避免"代码改了、SQL 文件没改"的两套定义漂移。

用法::

    python scripts/export_sql.py

输出::

    sql/sqlite/schema.sql
    sql/mysql/schema.sql
"""

from __future__ import annotations

import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from aerodata.db.schema import (  # noqa: E402
    ALL_TABLES,
    render_create_index,
    render_create_table,
)


def render_schema(dialect: str) -> str:
    lines = [
        f"-- AeroData Pipeline 数仓 DDL（{dialect}）",
        f"-- 生成时间: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        f"-- 表数量: {len(ALL_TABLES)}",
        "-- 本文件由 scripts/export_sql.py 从 aerodata/db/schema.py 生成，请勿手改。",
        "",
    ]
    if dialect == "mysql":
        lines += [
            "-- 先在目标实例创建数据库（按需取消注释）：",
            "-- CREATE DATABASE IF NOT EXISTS aerodata",
            "--   DEFAULT CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;",
            "-- USE aerodata;",
            "SET NAMES utf8mb4;",
            "",
        ]

    for table in ALL_TABLES:
        lines.append(f"-- ---------------------------------------------------------------------------")
        lines.append(f"-- {table.name}: {table.comment}")
        lines.append(f"-- ---------------------------------------------------------------------------")
        lines.append(render_create_table(table, dialect) + ";")
        for index in table.indexes:
            sql = render_create_index(table, index, dialect)
            if dialect == "sqlite":
                sql = sql.replace("CREATE INDEX", "CREATE INDEX IF NOT EXISTS")
                sql = sql.replace("CREATE UNIQUE INDEX", "CREATE UNIQUE INDEX IF NOT EXISTS")
            lines.append(sql + ";")
        lines.append("")

    return "\n".join(lines)


def main() -> int:
    targets = {
        "sqlite": ROOT / "sql" / "sqlite" / "schema.sql",
        "mysql": ROOT / "sql" / "mysql" / "schema.sql",
    }
    for dialect, path in targets.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(render_schema(dialect), encoding="utf-8")
        print(f"[export-sql] {dialect}: {path.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
