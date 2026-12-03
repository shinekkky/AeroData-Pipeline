"""Schema 演进检测。

数仓表结构会变——加字段、改类型、改可空性。变化如果没人发现，
下游 SQL 会在某天突然报错，而这时候往往已经过了好几天。

做法很简单，也很难做对：

1. 定期把当前表结构**快照**下来（``meta_table_schema``）
2. 与上一次快照**逐字段对比**（``meta_schema_change``）
3. 有差异就记一条变更流水，并给出影响提示

关键在于**基线要显式管理**：第一次运行时只是建立基线，不产生变更记录；
之后每次运行都拿当前结构与基线比。比"与上一轮运行比"更可靠——
上一轮运行本身就可能已经带着变更跑了。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Sequence

from ..db.engine import Database
from ..db.schema import ALL_TABLES

#: 变更类型
CHANGE_ADDED = "ADDED"
CHANGE_REMOVED = "REMOVED"
CHANGE_TYPE_CHANGED = "TYPE_CHANGED"
CHANGE_NULLABLE_CHANGED = "NULLABLE_CHANGED"


@dataclass(frozen=True)
class ColumnInfo:
    """一列的结构信息。"""

    name: str
    type: str
    nullable: bool
    primary_key: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "type": self.type,
            "nullable": self.nullable,
            "primary_key": self.primary_key,
        }


@dataclass
class SchemaChange:
    """一处结构变化。"""

    table_name: str
    column_name: str
    change_type: str
    old_value: str = ""
    new_value: str = ""

    def as_row(self, stamp: str) -> list[Any]:
        return [
            self.table_name,
            self.column_name,
            self.change_type,
            self.old_value[:128],
            self.new_value[:128],
            stamp,
            stamp,
        ]

    def describe(self) -> str:
        if self.change_type == CHANGE_ADDED:
            return f"{self.table_name}.{self.column_name} 新增字段（{self.new_value}）"
        if self.change_type == CHANGE_REMOVED:
            return f"{self.table_name}.{self.column_name} 字段被删除（原 {self.old_value}）"
        if self.change_type == CHANGE_TYPE_CHANGED:
            return (
                f"{self.table_name}.{self.column_name} 类型变化："
                f"{self.old_value} → {self.new_value}"
            )
        return (
            f"{self.table_name}.{self.column_name} 可空性变化："
            f"{self.old_value} → {self.new_value}"
        )


@dataclass
class SchemaReport:
    """一次检测的结果。"""

    checked_at: str = ""
    baseline_created: list[str] = field(default_factory=list)
    changes: list[SchemaChange] = field(default_factory=list)
    unchanged_tables: list[str] = field(default_factory=list)

    @property
    def has_changes(self) -> bool:
        return bool(self.changes)

    def as_dict(self) -> dict[str, Any]:
        return {
            "checked_at": self.checked_at,
            "baseline_created": self.baseline_created,
            "changes": [
                {
                    "table": c.table_name,
                    "column": c.column_name,
                    "type": c.change_type,
                    "old": c.old_value,
                    "new": c.new_value,
                    "description": c.describe(),
                }
                for c in self.changes
            ],
            "unchanged_tables": self.unchanged_tables,
        }


def _introspect(db: Database, table: str) -> list[ColumnInfo]:
    """读出表的当前结构（SQLite / MySQL 各自的系统表）。"""
    if db.dialect == "sqlite":
        rows = db.fetch_all(f"PRAGMA table_info({table})")
        return [
            ColumnInfo(
                name=str(r["name"]),
                type=str(r["type"] or ""),
                nullable=not int(r.get("notnull") or 0),
                primary_key=bool(int(r.get("pk") or 0)),
            )
            for r in rows
        ]
    rows = db.fetch_all(
        "SELECT column_name, data_type, is_nullable, column_key "
        "FROM information_schema.columns WHERE table_schema = DATABASE() AND table_name = ? "
        "ORDER BY ordinal_position",
        (table,),
    )
    return [
        ColumnInfo(
            name=str(r["column_name"]),
            type=str(r["data_type"] or ""),
            nullable=str(r.get("is_nullable") or "YES").upper() == "YES",
            primary_key=str(r.get("column_key") or "") == "PRI",
        )
        for r in rows
    ]


def _schema_hash(columns: Sequence[ColumnInfo]) -> str:
    payload = json.dumps([c.as_dict() for c in columns], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:64]


def detect_changes(
    db: Database, tables: Sequence[str] | None = None, now: datetime | None = None
) -> SchemaReport:
    """检测表结构变化。

    第一次运行（没有基线）只建立基线，不产生变更流水。
    """
    stamp = (now or datetime.now()).strftime("%Y-%m-%d %H:%M:%S")
    report = SchemaReport(checked_at=stamp)

    targets = list(tables) if tables else [t.name for t in ALL_TABLES]

    for table in targets:
        if not db.table_exists(table):
            continue
        current = _introspect(db, table)
        if not current:
            continue

        baseline = db.fetch_one(
            "SELECT * FROM meta_table_schema WHERE table_name = ?", (table,)
        )
        current_hash = _schema_hash(current)

        if baseline is None:
            # 建立基线
            db.upsert(
                "meta_table_schema",
                ("table_name", "schema_hash", "column_cnt", "columns_json", "captured_at"),
                [
                    [
                        table,
                        current_hash,
                        len(current),
                        json.dumps(
                            [c.as_dict() for c in current], ensure_ascii=False, sort_keys=True
                        ),
                        stamp,
                    ]
                ],
                key_columns=["table_name"],
            )
            report.baseline_created.append(table)
            continue

        old_columns = {
            str(c["name"]): c
            for c in json.loads(str(baseline.get("columns_json") or "[]"))
        }
        new_columns = {c.name: c for c in current}

        changes: list[SchemaChange] = []
        for name, column in new_columns.items():
            old = old_columns.get(name)
            if old is None:
                changes.append(
                    SchemaChange(table, name, CHANGE_ADDED, "", column.type)
                )
                continue
            if str(old.get("type")) != column.type:
                changes.append(
                    SchemaChange(
                        table, name, CHANGE_TYPE_CHANGED, str(old.get("type")), column.type
                    )
                )
            if bool(old.get("nullable")) != column.nullable:
                changes.append(
                    SchemaChange(
                        table,
                        name,
                        CHANGE_NULLABLE_CHANGED,
                        "NULLABLE" if old.get("nullable") else "NOT NULL",
                        "NULLABLE" if column.nullable else "NOT NULL",
                    )
                )
        for name, old in old_columns.items():
            if name not in new_columns:
                changes.append(
                    SchemaChange(table, name, CHANGE_REMOVED, str(old.get("type")), "")
                )

        if changes:
            report.changes.extend(changes)
            db.upsert(
                "meta_table_schema",
                ("table_name", "schema_hash", "column_cnt", "columns_json", "captured_at"),
                [
                    [
                        table,
                        current_hash,
                        len(current),
                        json.dumps(
                            [c.as_dict() for c in current], ensure_ascii=False, sort_keys=True
                        ),
                        stamp,
                    ]
                ],
                key_columns=["table_name"],
            )
            db.insert_ignore(
                "meta_schema_change",
                (
                    "table_name",
                    "column_name",
                    "change_type",
                    "old_value",
                    "new_value",
                    "detected_at",
                    "created_at",
                ),
                [c.as_row(stamp) for c in changes],
                key_columns=["table_name", "column_name", "change_type", "detected_at"],
            )
        else:
            report.unchanged_tables.append(table)

    return report


def list_changes(db: Database, limit: int = 50) -> list[dict[str, Any]]:
    """读变更流水。"""
    try:
        return db.fetch_all(
            "SELECT * FROM meta_schema_change ORDER BY detected_at DESC LIMIT ?", (int(limit),)
        )
    except Exception:  # noqa: BLE001
        return []
