"""Streamlit 监控看板。

启动方式::

    streamlit run aerodata/monitoring/dashboard.py
    # 或
    python -m aerodata.cli dashboard

设计约束（来自项目的数据可视化规范）：

* **先定形式，再定颜色** —— 单值用 KPI 卡片，趋势用折线，
  排名用横向条形，不用饼图
* **颜色按职责分配** —— 分类色只用于"区分不同系列"，
  状态色（好/警告/严重/危急）只用于表达状态，且永远配文字不单靠颜色
* **单一坐标轴** —— 不做双 Y 轴；量纲不同就分成两张图
* **图例与直接标注并存** —— 两个以上系列必有图例，四个以内同时直接标注
* **表格视图兜底** —— 每张图都有对应的表格，色觉障碍与打印场景可读
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

#: 项目根目录（aerodata/monitoring/dashboard.py → 上溯三级）
PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent

# 这个文件既能被 `streamlit run` 当脚本执行，也能被 `python -m aerodata.cli dashboard`
# 拉起。脚本方式下包相对导入不可用，所以先把项目根目录放进 sys.path，
# 后面一律用绝对导入——两种入口都能跑。
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from aerodata.config import PipelineConfig, load_config  # noqa: E402
from aerodata.db.engine import Database  # noqa: E402

#: 调色板（已通过 CVD / 对比度校验；深色档为同色系针对深色底重新取阶）
PALETTE: dict[str, dict[str, str]] = {
    "light": {
        "surface": "#ffffff",
        "plane": "#f9f9f9",
        "ink": "#191919",
        "ink_secondary": "#666666",
        "grid": "#e7e7e7",
        "axis": "#c2c2c2",
        "series_1": "#257de0",
        "series_2": "#f47230",
        "series_3": "#00b894",
        "good": "#0aac23",
        "warning": "#fbb315",
        "serious": "#f18a59",
        "critical": "#dc3c3d",
    },
    "dark": {
        "surface": "#191919",
        "plane": "#0b0b0b",
        "ink": "#efefef",
        "ink_secondary": "#9c9c9c",
        "grid": "#303030",
        "axis": "#474747",
        "series_1": "#338ced",
        "series_2": "#e76624",
        "series_3": "#00a888",
        "good": "#0aac23",
        "warning": "#fbb315",
        "serious": "#f18a59",
        "critical": "#dc3c3d",
    },
}


def _theme_colors() -> dict[str, str]:
    """按当前 Streamlit 主题取色板。

    深色不是浅色的自动翻转，而是同一批色相针对深色底重新取的阶。
    ``st.context.theme`` 在无头/裸模式下可能不存在或为 None，取不到就按浅色走。
    """
    mode = "light"
    try:
        import streamlit as st

        theme = getattr(st.context, "theme", None)
        mode = str(getattr(theme, "type", None) or "light")
    except Exception:  # noqa: BLE001 - 取不到就按浅色走
        mode = "light"
    return PALETTE.get(mode, PALETTE["light"])


def _style(colors: dict[str, str]) -> str:
    """页面级样式：字体、间距、卡片。"""
    return f"""
    <style>
      html, body, .stApp {{
        font-family: system-ui, -apple-system, "Segoe UI", sans-serif;
        background: {colors['plane']};
        color: {colors['ink']};
      }}
      .block-container {{ padding-top: 2.2rem; padding-bottom: 3rem; max-width: 1400px; }}
      h1, h2, h3 {{ color: {colors['ink']}; letter-spacing: -0.01em; }}
      .kpi-card {{
        background: {colors['surface']};
        border: 1px solid rgba(11,11,11,0.10);
        border-radius: 10px;
        padding: 14px 16px 12px 16px;
        height: 118px;
      }}
      .kpi-label {{ color: {colors['ink_secondary']}; font-size: 13px; margin-bottom: 6px; }}
      .kpi-value {{ color: {colors['ink']}; font-size: 30px; font-weight: 600; line-height: 1.1; }}
      .kpi-sub {{ color: {colors['ink_secondary']}; font-size: 12px; margin-top: 6px; }}
      .section-note {{ color: {colors['ink_secondary']}; font-size: 12.5px; margin: -6px 0 10px 0; }}
      table {{ font-variant-numeric: tabular-nums; }}
    </style>
    """


def _base_config(colors: dict[str, str]) -> Any:
    """Altair 图表的统一样式：去掉图表边框、弱化网格线。"""
    import altair as alt

    return alt.Scale(
        domain=[colors["ink_secondary"]],
        range=[colors["grid"]],
    )


def _chart_theme(colors: dict[str, str]) -> Any:
    import altair as alt

    return alt.theme(
        {
            "config": {
                "background": colors["surface"],
                "view": {"stroke": "transparent"},
                "font": "system-ui, -apple-system, 'Segoe UI', sans-serif",
                "axis": {
                    "labelColor": colors["ink_secondary"],
                    "titleColor": colors["ink_secondary"],
                    "domainColor": colors["axis"],
                    "gridColor": colors["grid"],
                    "gridWidth": 1,
                    "tickColor": colors["axis"],
                },
                "legend": {
                    "labelColor": colors["ink_secondary"],
                    "titleColor": colors["ink_secondary"],
                },
                "title": {"color": colors["ink"], "fontSize": 14, "fontWeight": 600},
            }
        }
    )


def _kpi(label: str, value: str, sub: str = "", status: str = "") -> None:
    import streamlit as st

    colors = _theme_colors()
    icon = {"good": "[OK]", "warning": "[!!]", "critical": "[XX]"}.get(status, "")
    st.markdown(
        f"""
        <div class="kpi-card">
          <div class="kpi-label">{label}</div>
          <div class="kpi-value">{value}</div>
          <div class="kpi-sub">{icon} {sub}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )


def _render_kpis(data: Any) -> None:
    import streamlit as st

    kpi = data.kpi
    cols = st.columns(5)
    with cols[0]:
        _kpi("近窗口航班量", f"{kpi.get('flight_total', 0):,}", f"{kpi.get('day_cnt', 0)} 天")
    with cols[1]:
        rate = kpi.get("on_time_rate")
        _kpi(
            "加权准点率",
            "-" if rate is None else f"{rate}%",
            "按航班量加权",
            "good" if (rate or 0) >= 85 else "warning",
        )
    with cols[2]:
        coverage = kpi.get("route_coverage_rate")
        _kpi(
            "航线覆盖率",
            "-" if coverage is None else f"{coverage}%",
            "有数据航线 / 航线总数",
            "good" if (coverage or 0) >= 80 else "warning",
        )
    with cols[3]:
        success = kpi.get("task_success_rate")
        _kpi(
            "采集成功率",
            "-" if success is None else f"{success}%",
            f"共 {kpi.get('task_total', 0)} 次任务",
            "good" if (success or 0) >= 95 else "critical",
        )
    with cols[4]:
        alerts = kpi.get("open_alerts", 0)
        _kpi(
            "未决告警",
            str(alerts),
            f"规则 FAIL {kpi.get('fail_rules', 0)} 条",
            "critical" if alerts else "good",
        )


def _date_axis(frame: Any, max_ticks: int = 10) -> Any:
    """构造日期轴。

    直接让 Vega 自己定刻度会出问题：跨度只有几天时，它会按"小时"级别切刻度，
    而标签格式是 ``%m-%d``，于是 11-29 会被重复标四遍。
    这里直接指定刻度值——每个数据点一个刻度，标签不重不漏。
    """
    import altair as alt
    import pandas as pd

    dates = pd.to_datetime(frame["stat_date"])
    unique = sorted(set(dates))
    if len(unique) > max_ticks:
        step = len(unique) / max_ticks
        unique = [unique[int(i * step)] for i in range(max_ticks)]
    return alt.Axis(format="%m-%d", values=list(unique))


def _daily_trend(data: Any, colors: dict[str, str]) -> Any:
    """每日航班量 —— 单系列折线，不需要图例（标题已经说明是什么）。"""
    import altair as alt
    import pandas as pd

    frame = pd.DataFrame(data.daily)
    if frame.empty:
        return None
    frame["stat_date"] = pd.to_datetime(frame["stat_date"])

    chart = (
        alt.Chart(frame)
        .mark_line(stroke=colors["series_1"], strokeWidth=2, point={"filled": True, "size": 64})
        .encode(
            x=alt.X("stat_date:T", title="日期", axis=_date_axis(frame)),
            y=alt.Y("flight_cnt:Q", title="航班量"),
            tooltip=[
                alt.Tooltip("stat_date:T", title="日期", format="%Y-%m-%d"),
                alt.Tooltip("flight_cnt:Q", title="航班量"),
            ],
        )
        .properties(height=230)
    )
    # 末点直接标注，避免只靠颜色读数
    last = frame.iloc[[-1]]
    label = (
        alt.Chart(last)
        .mark_text(align="left", dx=8, color=colors["ink"], fontSize=12)
        .encode(
            x=alt.X("stat_date:T"),
            y=alt.Y("flight_cnt:Q"),
            text=alt.Text("flight_cnt:Q", format=","),
        )
    )
    return (chart + label).properties(height=230)


def _rate_trend(data: Any, colors: dict[str, str]) -> Any:
    """准点率 / 延误率 / 取消率 —— 三系列，图例 + 直接标注。"""
    import altair as alt
    import pandas as pd

    frame = pd.DataFrame(data.daily)
    if frame.empty:
        return None
    frame["stat_date"] = pd.to_datetime(frame["stat_date"])
    melted = frame.melt(
        id_vars=["stat_date"],
        value_vars=["on_time_rate", "delay_rate", "cancel_rate"],
        var_name="指标",
        value_name="比率",
    ).dropna(subset=["比率"])
    names = {"on_time_rate": "准点率", "delay_rate": "延误率", "cancel_rate": "取消率"}
    melted["指标"] = melted["指标"].map(names)

    order = ["准点率", "延误率", "取消率"]
    scale = alt.Scale(
        domain=order,
        range=[colors["series_1"], colors["series_2"], colors["series_3"]],
    )
    chart = (
        alt.Chart(melted)
        .mark_line(strokeWidth=2, point={"filled": True, "size": 56})
        .encode(
            x=alt.X("stat_date:T", title="日期", axis=_date_axis(frame)),
            y=alt.Y("比率:Q", title="占比 (%)", scale=alt.Scale(zero=True)),
            color=alt.Color("指标:N", title=None, scale=scale),
            tooltip=[
                alt.Tooltip("stat_date:T", title="日期", format="%Y-%m-%d"),
                alt.Tooltip("指标:N"),
                alt.Tooltip("比率:Q", title="占比", format=".2f"),
            ],
        )
        .properties(height=230)
    )
    # 末端直接标注三个系列的末值
    last = melted[melted["stat_date"] == melted["stat_date"].max()]
    labels = (
        alt.Chart(last)
        .mark_text(align="left", dx=6, fontSize=11)
        .encode(
            x=alt.X("stat_date:T"),
            y=alt.Y("比率:Q"),
            color=alt.Color("指标:N", scale=scale, legend=None),
            text=alt.Text("比率:Q", format=".1f"),
        )
    )
    return (chart + labels).properties(height=230)


def _dimension_bars(data: Any, colors: dict[str, str]) -> Any:
    """质量维度错误率 —— 横向条形，单一色相（量级比较）。"""
    import altair as alt
    import pandas as pd

    frame = pd.DataFrame(data.dimensions)
    if frame.empty:
        return None
    frame = frame[frame["checked"] > 0]

    return (
        alt.Chart(frame)
        .mark_bar(color=colors["series_1"], cornerRadiusEnd=4, height=18)
        .encode(
            x=alt.X("error_rate:Q", title="错误率 (%)", scale=alt.Scale(zero=True), axis=alt.Axis(tickCount=5)),
            y=alt.Y("label:N", title=None, sort="-x"),
            tooltip=[
                alt.Tooltip("label:N", title="维度"),
                alt.Tooltip("error_rate:Q", title="错误率", format=".4f"),
                alt.Tooltip("error:Q", title="异常条数"),
                alt.Tooltip("checked:Q", title="检查次数"),
            ],
        )
        .properties(height=200)
    )


def _task_chart(data: Any, colors: dict[str, str]) -> Any:
    """采集任务耗时 —— 单系列柱状（量级比较）。

    y 轴用**序数**而不是时间轴：连续几次任务的开始时间往往只差几秒，
    时间轴会按秒切刻度，结果标签互相挤掉、只剩几个能显示。
    """
    import altair as alt
    import pandas as pd

    frame = pd.DataFrame(data.tasks)
    if frame.empty or "duration_ms" not in frame:
        return None
    frame = frame.dropna(subset=["duration_ms"])
    if frame.empty:
        return None
    frame = frame.head(20).iloc[::-1].copy()
    # 标签必须唯一：连续几次任务常常在同一分钟内启动，只标到分钟会挤成一行，
    # 序数轴会把同名行合并成一根柱子。精确到秒即可区分。
    frame["任务"] = (
        frame["started_at"].astype(str).str.slice(5, 19).str.replace("T", " ", regex=False)
    )

    return (
        alt.Chart(frame)
        .mark_bar(color=colors["series_1"], cornerRadiusEnd=4, height=14)
        .encode(
            x=alt.X("duration_ms:Q", title="耗时 (毫秒)", scale=alt.Scale(zero=True)),
            y=alt.Y("任务:N", title=None, sort="-x"),
            tooltip=[
                alt.Tooltip("source_name:N", title="采集源"),
                alt.Tooltip("status:N", title="状态"),
                alt.Tooltip("duration_ms:Q", title="耗时(毫秒)"),
                alt.Tooltip("row_count:Q", title="行数"),
                alt.Tooltip("attempt:Q", title="尝试次数"),
            ],
        )
        .properties(height=200)
    )


def main() -> None:
    """看板入口。"""
    import streamlit as st

    st.set_page_config(page_title="AeroData 监控看板", page_icon="✈", layout="wide")
    colors = _theme_colors()
    st.markdown(_style(colors), unsafe_allow_html=True)

    st.title("AeroData 监控看板")
    st.caption("航空数据数仓 · 采集 / 质量 / 时效 三个维度的运行状态")

    # -- 侧边栏：筛选器统一放在图表上方一行 --------------------------
    with st.sidebar:
        st.header("筛选")
        config_path = st.text_input(
            "配置文件", value="config/local.json", help="相对项目根目录的配置文件路径"
        )
        days = st.slider("回看天数", min_value=7, max_value=90, value=14, step=1)
        st.divider()
        st.caption("数据来自本地数仓（SQLite / MySQL）")

    resolved = Path(config_path)
    if not resolved.is_absolute():
        resolved = PROJECT_ROOT / resolved
    try:
        config: PipelineConfig = load_config(resolved)
    except Exception as exc:  # noqa: BLE001
        st.error(f"读取配置失败：{exc}")
        return

    with Database(config.db).connect() as db:
        from aerodata.monitoring.dashboard_data import load_dashboard

        data = load_dashboard(db, days=days)

    if not data.daily and not data.tasks:
        st.warning(
            "数仓里还没有数据。先跑一次流水线："
            "`python -m aerodata.cli --config config/local.json run --source simulator`"
        )
        return

    # -- KPI 行 ---------------------------------------------------------
    _render_kpis(data)

    st.divider()
    st.subheader("运营概览")
    left, right = st.columns(2)
    with left:
        st.markdown(
            "<div class='section-note'>每日航班量（单系列，末端直接标注）</div>",
            unsafe_allow_html=True,
        )
        trend = _daily_trend(data, colors)
        if trend is not None:
            st.altair_chart(trend, width="stretch")
    with right:
        st.markdown(
            "<div class='section-note'>准点率 / 延误率 / 取消率（三系列，图例 + 末端标注）</div>",
            unsafe_allow_html=True,
        )
        rates = _rate_trend(data, colors)
        if rates is not None:
            st.altair_chart(rates, width="stretch")

    with st.expander("查看数据表（航班量与比率）"):
        st.dataframe(data.daily, width="stretch")

    st.divider()
    st.subheader("数据质量与采集健康")
    q_left, q_right = st.columns(2)
    with q_left:
        st.markdown(
            "<div class='section-note'>质量维度错误率（单一色相，横向排名）</div>",
            unsafe_allow_html=True,
        )
        dims = _dimension_bars(data, colors)
        if dims is not None:
            st.altair_chart(dims, width="stretch")
        else:
            st.caption("暂无质量检查结果")
    with q_right:
        st.markdown(
            "<div class='section-note'>最近采集任务耗时（毫秒）</div>",
            unsafe_allow_html=True,
        )
        tasks = _task_chart(data, colors)
        if tasks is not None:
            st.altair_chart(tasks, width="stretch")
        else:
            st.caption("暂无采集任务记录")

    st.divider()
    st.subheader("规则结论")
    st.caption(
        "SKIPPED 表示该规则依赖外部真值数据（官方时刻表等），当前**未评估**，"
        "不等于通过。"
    )
    if data.rules:
        st.dataframe(
            [
                {
                    "规则编号": r["rule_id"],
                    "规则": r["rule_name"],
                    "维度": r["dimension"],
                    "类型": r["rule_type"],
                    "严重度": r["severity"],
                    "阈值": r["threshold"],
                    "检查行数": r["checked_count"],
                    "异常数": r["error_count"],
                    "错误率": r["error_rate"],
                    "结论": r["status"],
                    "检查时间": r["check_time"],
                }
                for r in data.rules
            ],
            width="stretch",
        )
    else:
        st.caption("暂无规则执行结果")

    st.divider()
    st.subheader("告警")
    if data.alerts:
        st.dataframe(
            [
                {
                    "状态": a["status"],
                    "严重度": a["severity"],
                    "分组": a["metric_group"],
                    "指标": a["metric_name"],
                    "说明": a["message"],
                    "触发时间": a["triggered_at"],
                }
                for a in data.alerts
            ],
            width="stretch",
        )
    else:
        st.success("当前没有告警")

    st.divider()
    st.subheader("最近未覆盖航线")
    if data.routes_uncovered:
        st.dataframe(data.routes_uncovered, width="stretch")
    else:
        st.caption("最近一天所有航线都有数据")

    st.caption(f"看板生成时间 {data.generated_at}")


if __name__ == "__main__":
    # 不要在这里 sys.exit()：Streamlit 的测试运行器会把本文件当 __main__ 执行，
    # SystemExit 会打断它，导致 AppTest 拿不到执行结果。
    main()
