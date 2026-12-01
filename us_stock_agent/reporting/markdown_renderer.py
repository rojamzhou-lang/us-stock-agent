"""Markdown report and compact push-summary renderers."""

from __future__ import annotations

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from us_stock_agent.calendar_us import US_EASTERN
from us_stock_agent.models import DailyReport, StockAnalysisResult

BEIJING_TZ = ZoneInfo("Asia/Shanghai")


def format_dual_timezone(generated_at_utc: str) -> str:
    """Format '%Y-%m-%d %H:%M UTC' into Beijing Time + US Eastern Time."""
    try:
        dt_utc = datetime.strptime(generated_at_utc.strip(), "%Y-%m-%d %H:%M UTC").replace(
            tzinfo=timezone.utc
        )
        dt_bj = dt_utc.astimezone(BEIJING_TZ)
        dt_et = dt_utc.astimezone(US_EASTERN)
        return (
            f"{dt_bj.strftime('%Y-%m-%d %H:%M')} 北京时间 / "
            f"{dt_et.strftime('%Y-%m-%d %H:%M')} 美东时间 ({dt_et.tzname()})"
        )
    except ValueError:
        return generated_at_utc

ACTION_EMOJI = {
    "强烈买入": "🟢",
    "买入": "🟢",
    "观望": "🟡",
    "减仓": "🟠",
    "卖出": "🔴",
}

CHECK_EMOJI = {
    "PASS": "✅",
    "WARN": "⚠️",
    "FAIL": "❌",
}


def _count_signals(stocks: list[StockAnalysisResult]) -> tuple[int, int, int]:
    buys = sum(1 for s in stocks if s.dashboard.action in {"强烈买入", "买入"})
    holds = sum(1 for s in stocks if s.dashboard.action == "观望")
    sells = sum(1 for s in stocks if s.dashboard.action in {"减仓", "卖出"})
    return buys, holds, sells


def render_push_summary(report: DailyReport) -> str:
    """Render compact dashboard summary for webhooks / Telegram / GitHub Step Summary."""
    buys, holds, sells = _count_signals(report.stocks)
    lines: list[str] = [
        f"# 🎯 美股每日决策仪表盘 ({report.run_date})",
        "",
        f"> 模式: `{report.mode}` | 引擎: `{report.model_used}` | 共 {len(report.stocks)} 只: 🟢买入 {buys} · 🟡观望 {holds} · 🔴减仓/卖出 {sells}",
        "",
        f"**大盘环境**: {report.macro.market_regime} | VIX={report.macro.vix or 'N/A'} | 10Y美债={report.macro.us10y_yield or 'N/A'}%",
        "",
        "| 代码 | 现价 | 日涨跌 | 操作 | 评分 | 理想买点 | 止损 | 目标 | 风险 | 一句话结论 |",
        "|---|---:|---:|:---:|---:|---|---:|---:|:---:|---|",
    ]

    for s in report.stocks:
        d = s.dashboard
        lv = d.sniper_levels
        em = ACTION_EMOJI.get(d.action, "⚪")
        lines.append(
            f"| **{s.ticker}** | ${s.technical.close:.2f} | {s.technical.change_pct_1d:+.2f}% "
            f"| {em} {d.action} | {d.score} | ${lv.ideal_entry_low:.2f}-${lv.ideal_entry_high:.2f} "
            f"| ${lv.stop_loss:.2f} | ${lv.target_price:.2f} | {s.risk_verdict.risk_level}({s.risk_verdict.max_position_pct}%) "
            f"| {d.one_line_conclusion} |"
        )

    if report.macro.macro_brief:
        lines.extend(["", f"**宏观简评**: {report.macro.macro_brief}"])

    lines.extend(["", "---", "*免责声明：本报告基于公开免费数据与 AI/量化分析生成，仅供学习与研究参考，不构成任何投资建议。*"])
    return "\n".join(lines)


def render_full_markdown(report: DailyReport) -> str:
    """Render comprehensive daily Markdown report combining DSA Dashboard + TradingAgents debate."""
    buys, holds, sells = _count_signals(report.stocks)
    lines: list[str] = [
        f"# 📈 美股每日 AI 投研决策报告 ({report.run_date})",
        "",
        f"- **美股收盘交易日**: `{report.run_date}` | **生成时间**: {format_dual_timezone(report.generated_at_utc)}",
        f"- **分析模式**: `{report.mode}` | **推理引擎**: `{report.model_used}`",
        f"- **信号统计**: 共 `{len(report.stocks)}` 只标的 · 🟢 买入/强烈买入: `{buys}` · 🟡 观望: `{holds}` · 🔴 减仓/卖出: `{sells}`",
        "",
    ]

    if report.warnings:
        lines.append("> [!WARNING]")
        for w in report.warnings:
            lines.append(f"> - {w}")
        lines.append("")

    # Overview Dashboard Table
    lines.extend(
        [
            "## 🎯 AI 决策仪表盘总览",
            "",
            "| 代码 | 现价 | 1D涨跌 | 趋势状态 | 操作建议 | 评分 | 理想入场区间 | 止损位 | 目标位 | 盈亏比 | 仓位上限 | 核心结论 |",
            "|---|---:|---:|---|:---:|---:|---|---:|---:|---:|---:|---|",
        ]
    )
    for s in report.stocks:
        d = s.dashboard
        lv = d.sniper_levels
        em = ACTION_EMOJI.get(d.action, "⚪")
        lines.append(
            f"| **{s.ticker}** | ${s.technical.close:.2f} | {s.technical.change_pct_1d:+.2f}% | {d.trend_status} "
            f"| {em} **{d.action}** | **{d.score}** | ${lv.ideal_entry_low:.2f}-${lv.ideal_entry_high:.2f} "
            f"| ${lv.stop_loss:.2f} | ${lv.target_price:.2f} | {lv.risk_reward_ratio:.2f}:1 "
            f"| {s.risk_verdict.max_position_pct}% | {d.one_line_conclusion} |"
        )

    # US Macro & Sector Review
    m = report.macro
    lines.extend(
        [
            "",
            "## 🌍 美股大盘与宏观复盘",
            "",
            f"- **市场风险状态**: **{m.market_regime}**",
            f"- **波动与跨资产**: VIX={m.vix or 'N/A'} | 10Y美债={m.us10y_yield or 'N/A'}% | 3M美债={m.us3m_yield or 'N/A'}% | DXY={m.dxy or 'N/A'} | 黄金={m.gold or 'N/A'} | WTI原油={m.wti_oil or 'N/A'} | BTC={m.btc_usd or 'N/A'}",
            f"- **FRED 宏观指标 (免费公开)**: 联邦基金利率={m.fred_fedfunds or 'N/A'}% | CPI同比={m.fred_cpi_yoy or 'N/A'}% | 失业率={m.fred_unrate or 'N/A'}% | 10Y-2Y利差={m.fred_t10y2y or 'N/A'}%",
            "",
            f"> {m.macro_brief}",
            "",
        ]
    )

    if m.indices:
        lines.extend(
            [
                "| 主要指数 | 最新点位 | 1D涨跌 | 5D涨跌 |",
                "|---|---:|---:|---:|",
            ]
        )
        for idx in m.indices:
            c5 = f"{idx.change_pct_5d:+.2f}%" if idx.change_pct_5d is not None else "N/A"
            lines.append(f"| {idx.name} (`{idx.symbol}`) | {idx.close:.2f} | {idx.change_pct_1d:+.2f}% | {c5} |")
        lines.append("")

    if m.sectors:
        top3 = ", ".join(f"{s.symbol}({s.change_pct_1d:+.2f}%)" for s in m.sectors[:3])
        bot3 = ", ".join(f"{s.symbol}({s.change_pct_1d:+.2f}%)" for s in m.sectors[-3:])
        lines.append(f"**SPDR 板块轮动**: 领涨 `{top3}` · 走弱 `{bot3}`")
        lines.append("")

    # Individual Stock Cards
    lines.extend(["## 📊 个股深度分析卡片", ""])
    for s in report.stocks:
        d = s.dashboard
        t = s.technical
        f = s.fundamental
        rv = s.risk_verdict
        lv = d.sniper_levels
        em = ACTION_EMOJI.get(d.action, "⚪")

        lines.extend(
            [
                f"### {em} {s.ticker} · {s.company_name} — {d.action} (评分 {d.score}/100 · 置信度 {d.confidence})",
                "",
                f"- **引擎**: `{s.engine_used}` | **最新价**: `${t.close:.2f}` (`{t.change_pct_1d:+.2f}%`) | **趋势**: {d.trend_status} ({t.ma_alignment})",
                f"- **核心结论**: {d.one_line_conclusion}",
            ]
        )
        if s.previous_memory:
            pm = s.previous_memory
            lines.append(
                f"- **历史决策回溯** ({pm.run_date}): 上次建议 `{pm.action}` (评分 {pm.score}, 价 ${pm.close_price:.2f})，至今涨跌 **{pm.price_change_since_pct:+.2f}%**"
            )

        if rv.guardrail_overrides:
            for ov in rv.guardrail_overrides:
                lines.append(f"- 🛡️ **风控护栏触发**: {ov}")

        lines.extend(
            [
                "",
                "#### 🎯 狙击点位与风控参数",
                "",
                "| 理想买点区间 | 二次支撑位 | 止损位 | 目标位 | 预期盈亏比 | 风险等级 | 最大仓位上限 |",
                "|---|---:|---:|---:|---:|:---:|---:|",
                f"| ${lv.ideal_entry_low:.2f} - ${lv.ideal_entry_high:.2f} | ${lv.secondary_support:.2f} | ${lv.stop_loss:.2f} | ${lv.target_price:.2f} | {lv.risk_reward_ratio:.2f}:1 | {rv.risk_level} | {rv.max_position_pct}% |",
                "",
                f"- **空仓建议**: {d.advice_no_position}",
                f"- **持仓建议**: {d.advice_holding}",
                "",
            ]
        )

        if d.checklist:
            lines.append("**交易纪律检查清单**:")
            for ck in d.checklist:
                ce = CHECK_EMOJI.get(ck.status, "•")
                lines.append(f"- {ce} **{ck.name}**: {ck.detail}")
            lines.append("")

        if d.catalysts:
            lines.append("**✨ 催化因素**: " + "；".join(d.catalysts))
        if d.risk_alerts:
            lines.append("**🚨 风险警报**: " + "；".join(d.risk_alerts))
        lines.append("")

        # Collapsible TradingAgents multi-role & debate details
        lines.extend(
            [
                "<details>",
                f"<summary>🔍 展开 {s.ticker} 多智能体辩论、专家报告与核心财务数据</summary>",
                "",
                f"#### ⚔️ 多空研究辩论 ({s.debate.winner})",
                f"- **多头 (Bull) 核心论点**: {s.debate.bull.thesis}",
            ]
        )
        for arg in s.debate.bull.key_arguments:
            lines.append(f"  - 👍 {arg}")
        lines.append(f"- **空头 (Bear) 核心论点**: {s.debate.bear.thesis}")
        for arg in s.debate.bear.key_arguments:
            lines.append(f"  - 👎 {arg}")
        lines.append(f"- **辩论综合裁决**: {s.debate.synthesis}")
        lines.append("")

        for rep in s.analyst_reports:
            lines.append(f"#### 👤 {rep.role} — {rep.stance} ({rep.score}/100)")
            lines.append(f"{rep.summary}")
            for pt in rep.key_points:
                lines.append(f"- 要点: {pt}")
            for rk in rep.risks:
                lines.append(f"- 风险: {rk}")
            lines.append("")

        lines.extend(
            [
                "#### 📐 量化与财务快照",
                f"- 5D/20D/60D 涨跌: {t.change_pct_5d}% / {t.change_pct_20d}% / {t.change_pct_60d}% | 5日乖离率: {t.bias_5d}% | RSI(14): {t.rsi14} | ATR(14): {t.atr14}",
                f"- 60日年化波动率: {t.annualized_vol_60d}% | 60日最大回撤: {t.max_drawdown_60d}% | 1年夏普: {t.sharpe_1y} | Beta(vs SPY): {t.beta_vs_spy}",
                f"- Forward PE: {f.forward_pe or 'N/A'} | PEG: {f.peg_ratio or 'N/A'} | 净利率: {f'{f.profit_margin*100:.1f}%' if f.profit_margin is not None else 'N/A'} | 分析师目标均价: ${f.target_mean_price or 'N/A'} | 下次财报: {f.next_earnings_date or 'N/A'}",
                "",
                "</details>",
                "",
            ]
        )

    # Numbered citations
    if report.citations:
        lines.extend(["## 📚 数据来源索引", ""])
        for c in report.citations:
            d_part = f" ({c.date})" if c.date else ""
            if c.url:
                lines.append(f"- `[{c.id}]` **{c.source}**: [{c.title}]({c.url}){d_part}")
            else:
                lines.append(f"- `[{c.id}]` **{c.source}**: {c.title}{d_part}")
        lines.append("")

    lines.extend(
        [
            "---",
            "*免责声明：本报告由开源多智能体程序基于 Yahoo Finance、SEC EDGAR、FRED 及公开新闻自动生成，仅供个人研究与技术学习使用，不构成任何证券买卖建议。*",
        ]
    )
    return "\n".join(lines)
