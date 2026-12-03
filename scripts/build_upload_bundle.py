"""把面试/评审材料按清单复制成一个普通目录。

用法::

    python scripts/build_upload_bundle.py        # 只复制文件，不压缩
    python scripts/build_upload_bundle.py --zip  # 额外生成 zip

输出::

    AeroData_Pipeline_upload_YYYYMMDD/
        UPLOAD_MANIFEST.md
        batch1_core/...
        batch2_supplementary/...

只复制源代码、SQL、测试、参考数据、配置与日志；不包含 .git、__pycache__、
本地数据库（var/*.db）和旧的质量报告。
"""

from __future__ import annotations

import argparse
import fnmatch
import shutil
import subprocess
import sys
import zipfile
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

BATCH1_ITEMS = (
    "README.md",
    "aerodata",
    "sql",
    "tests",
    "docs/DATA_MODEL.md",
)

BATCH2_ITEMS = (
    "data/reference",
    "data/sample",
    "docs/PROJECT_STATEMENT.md",
    "docs/sample_quality_report.md",
    "scripts",
    "config",
    "logs",
    "requirements.txt",
    "pyproject.toml",
    ".github/workflows/ci.yml",
)

EXCLUDED_DIRS = {
    "__pycache__",
    ".pytest_cache",
    ".git",
    ".idea",
    ".vscode",
    "var",
    "dist",
    "reports",
    ".streamlit",
    "node_modules",
}

EXCLUDED_PATTERNS = (
    "*.pyc",
    "*.pyo",
    "*.db",
    "*.db-wal",
    "*.db-shm",
    "secrets.toml",
    ".DS_Store",
)


def _excluded(path: Path) -> bool:
    if any(part in EXCLUDED_DIRS for part in path.relative_to(ROOT).parts):
        return True
    return any(fnmatch.fnmatch(path.name, pattern) for pattern in EXCLUDED_PATTERNS)


def copy_item(rel: str, batch_dir: Path) -> list[Path]:
    src = ROOT / rel
    copied: list[Path] = []
    if not src.exists():
        return copied
    if src.is_file():
        target = batch_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        return [target]
    for path in src.rglob("*"):
        if not path.is_file() or _excluded(path):
            continue
        target = batch_dir / path.relative_to(ROOT)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target)
        copied.append(target)
    return copied


def _git(*args: str) -> str:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except Exception:  # noqa: BLE001 - 非 git 环境也能打包
        return ""


def build_manifest(batch1: list[Path], batch2: list[Path], stage: Path) -> str:
    commit = _git("rev-parse", "--short", "HEAD") or "unknown"
    dirty = bool(_git("status", "--porcelain"))
    generated = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return f"""# AeroData Pipeline 上传材料清单

- 生成时间：{generated}
- Git commit：`{commit}`（工作区{'有未提交改动' if dirty else '干净'}）
- 包内文件：{len(batch1) + len(batch2)} 个
- 材料根目录：`{stage.name}/`

## 第一批：核心代码（优先）

| 清单项 | 本包路径 | 说明 |
|---|---|---|
| README.md | `batch1_core/README.md` | 架构、数据链路、规则、命令、运行结果 |
| src/ 或 pipeline/ | `batch1_core/aerodata/` | 完整 ETL 实现（`etl/`、`layers/`、`quality/`、`ingestion/`、`monitoring/`、`metadata/`） |
| sql/ | `batch1_core/sql/` | SQLite/MySQL 全量 DDL（29 张表）+ ODS/DWD/DWS/ADS 查询示例 |
| tests/ | `batch1_core/tests/` | 250 个用例：幂等、增量、质量、事务回滚、隔离区重放 |
| Schema / DDL | `batch1_core/aerodata/db/schema.py`、`batch1_core/sql/*/schema.sql` | 同一份定义渲染 SQLite 与 MySQL |
| 数据质量规则 | `batch1_core/aerodata/quality/` | 规则目录、规则实现、规则级评估、报告、隔离重放 |
| 星型模型设计 | `batch1_core/docs/DATA_MODEL.md` | 事实表粒度、维度主键、总线矩阵、指标口径 |

## 第二批：补充材料

| 清单项 | 本包路径 | 说明 |
|---|---|---|
| dim_airport / dim_airline / dim_route 代码 | `batch1_core/aerodata/dimensions.py`、`batch1_core/aerodata/db/schema.py` | 维度装载 + 建表定义 |
| 维度参考数据 | `batch2_supplementary/data/reference/` | 航线清单、机场校对表、别名、航司、国家与大区 |
| fact_flight 代码 | `batch1_core/aerodata/etl/cleaning.py`、`batch1_core/aerodata/etl/pipeline.py` | `dwd_flight` 就是航班粒度事实表（业务键 + 延误计算） |
| row_hash / flight_id 幂等 | `batch1_core/aerodata/etl/standards.py`、`batch1_core/aerodata/layers/ods.py` | 内容哈希与业务主键两套身份 |
| ETL 调度脚本 | `batch1_core/aerodata/ingestion/scheduler/`、`batch1_core/aerodata/cli.py` | APScheduler 封装 + 采集/ETL 命令 |
| 数据处理运行日志 | `batch2_supplementary/logs/` | 采集日志、演示运行控制台、批次日志、分层任务日志 |
| requirements.txt | `batch2_supplementary/requirements.txt` | 运行依赖；`pyproject.toml` 含可选依赖 |
| CI | `batch2_supplementary/.github/workflows/ci.yml` | 每次提交跑 250 个测试 |

## 缺失项（如实说明）

- **Dockerfile / 部署脚本**：仓库当前没有。项目是本地 SQLite + CLI 形态，未容器化；
  如需容器化，下一步可补 `Dockerfile` 与 `docker-compose.yml`（SQLite 卷挂载 + 可选 MySQL）。
- **StarRocks / ClickHouse**：第二阶段规划，当前仓库没有运行时依赖，也没有性能数字；
  模型映射见 `batch1_core/docs/DATA_MODEL.md` 第七节。
- **线上真实航班数据**：本机到采集器数据库/网站不通，包内航班来自基于真实 269 条航线的
  确定性仿真源；接真实数据只需切换 `--source mysql` / `--source csv`。

## 建议的阅读顺序

1. `batch1_core/README.md`
2. `batch1_core/docs/DATA_MODEL.md`
3. `batch1_core/sql/*/schema.sql`
4. `batch1_core/aerodata/etl/pipeline.py`
5. `batch1_core/aerodata/quality/`
6. `batch1_core/tests/test_pipeline.py`、`batch1_core/tests/test_star_schema.py`
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="按清单复制上传材料")
    parser.add_argument("--zip", action="store_true", help="额外生成 zip（默认只复制目录）")
    args = parser.parse_args()

    stamp = datetime.now().strftime("%Y%m%d")
    stage = ROOT / f"AeroData_Pipeline_upload_{stamp}"
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir(parents=True)

    batch1_dir = stage / "batch1_core"
    batch2_dir = stage / "batch2_supplementary"
    batch1: list[Path] = []
    batch2: list[Path] = []

    for item in BATCH1_ITEMS:
        batch1.extend(copy_item(item, batch1_dir))
    for item in BATCH2_ITEMS:
        batch2.extend(copy_item(item, batch2_dir))

    manifest = build_manifest(batch1, batch2, stage)
    (stage / "UPLOAD_MANIFEST.md").write_text(manifest, encoding="utf-8")

    print(f"[bundle] 目录: {stage.relative_to(ROOT)}")
    print(f"[bundle] 第一批 {len(batch1)} 个文件，第二批 {len(batch2)} 个文件")

    if args.zip:
        dist = ROOT / "dist"
        dist.mkdir(exist_ok=True)
        zip_path = dist / f"{stage.name}.zip"
        with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as archive:
            for path in stage.rglob("*"):
                if path.is_file():
                    archive.write(path, path.relative_to(ROOT))
        size_mb = zip_path.stat().st_size / (1024 * 1024)
        print(f"[bundle] 压缩包: {zip_path.relative_to(ROOT)} ({size_mb:.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
