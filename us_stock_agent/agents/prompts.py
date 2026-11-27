"""Prompts, data formatters, and structured output schemas for the multi-agent pipeline."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from us_stock_agent.data.sources import CitationRegistry
from us_stock_agent.models import (
    AnalystReport,
    DebateArgument,
    DebateResult,
    DecisionDashboard,
    FundamentalSnapshot,
    MacroSnapshot,
    NewsSentimentSnapshot,
    PreviousDecisionMemory,
    RiskVerdict,
    TechnicalSnapshot,
)


class MacroBriefOutput(BaseModel):
    """Structured output for Macro Strategist agent."""

    market_regime: str
    macro_brief: str
    citations_used: list[str] = Field(default_factory=list)


class DebateSideOutput(BaseModel):
    """Structured output for one side of Bull vs Bear debate."""

    thesis: str
    key_arguments: list[str] = Field(default_factory=list)
    rebuttals: list[str] = Field(default_factory=list)
    citations_used: list[str] = Field(default_factory=list)


class FinalSynthesisOutput(BaseModel):
    """Structured output for Risk & Portfolio Manager + Decision Dashboard."""

    debate_synthesis: str
    debate_winner: Literal["多头占优", "势均力敌", "空头占优"]
    risk_verdict: RiskVerdict
    dashboard: DecisionDashboard


class QuickSynthesisOutput(BaseModel):
    """Structured output for single-pass --mode quick analysis."""

    analyst_reports: list[AnalystReport]
    debate: DebateResult
    risk_verdict: RiskVerdict
    dashboard: DecisionDashboard


def lang_directive(lang: str) -> str:
    if lang == "en":
        return "Write all narrative fields in concise, professional English. Keep JSON enum keys exact."
    return "所有分析结论与描述必须使用专业、简洁的简体中文；枚举字段严格按照 Schema 要求输出。"


def format_macro_context(macro: MacroSnapshot, citations: CitationRegistry) -> str:
    idx_lines = [
        f"- {i.name} ({i.symbol}): {i.close} | 1D: {i.change_pct_1d:+.2f}% | 5D: {i.change_pct_5d if i.change_pct_5d is not None else 'N/A'}%"
        for i in macro.indices
    ]
    sec_lines = [
        f"- {s.symbol} {s.name}: 1D {s.change_pct_1d:+.2f}% | 5D {s.change_pct_5d if s.change_pct_5d is not None else 'N/A'}%"
        for s in macro.sectors
    ]
    refs = citations.format_reference_block(macro.citations_used)
    return (
        f"日期: {macro.as_of_date}\n"
        f"指数表现:\n" + "\n".join(idx_lines) + "\n"
        f"跨资产与波动: VIX={macro.vix}, 10Y美债={macro.us10y_yield}%, 3M美债={macro.us3m_yield}%, "
        f"DXY={macro.dxy}, Gold={macro.gold}, WTI={macro.wti_oil}, BTC={macro.btc_usd}\n"
        f"FRED 宏观数据: FEDFUNDS={macro.fred_fedfunds}%, CPI同比={macro.fred_cpi_yoy}%, "
        f"UNRATE={macro.fred_unrate}%, 10Y-2Y利差={macro.fred_t10y2y}%\n"
        f"SPDR 11大板块表现(按1D降序):\n" + "\n".join(sec_lines) + "\n"
        f"可用引用来源:\n{refs}"
    )


def format_stock_context(
    tech: TechnicalSnapshot,
    fund: FundamentalSnapshot,
    news: NewsSentimentSnapshot,
    macro: MacroSnapshot,
    prev_mem: PreviousDecisionMemory | None,
    citations: CitationRegistry,
) -> str:
    cit_ids = list(
        dict.fromkeys(
            tech.citations_used + fund.citations_used + news.citations_used + macro.citations_used
        )
    )
    refs = citations.format_reference_block(cit_ids)

    filings_str = (
        "\n".join(
            f"  * {f.form} | 披露日: {f.filing_date} | 报告期: {f.report_date or 'N/A'}"
            for f in fund.sec_recent_filings[:5]
        )
        or "  * 无近期 SEC 文件"
    )
    xbrl_str = (
        "\n".join(f"  * {k}: {v}" for k, v in fund.sec_xbrl_highlights.items())
        or "  * 无 XBRL 摘要"
    )
    news_str = (
        "\n".join(
            f"  * [{n.citation_id}] ({n.sentiment_hint}) {n.title} — {n.publisher} ({n.published_at or 'N/A'})"
            for n in news.news_items[:10]
        )
        or "  * 暂无近期新闻"
    )
    mem_str = (
        f"上次分析 ({prev_mem.run_date}): 操作={prev_mem.action}, 评分={prev_mem.score}, "
        f"当时价格=${prev_mem.close_price}, 至今涨跌={prev_mem.price_change_since_pct:+.2f}%, "
        f"原结论={prev_mem.one_line_conclusion}"
        if prev_mem
        else "无历史决策记录（首次分析）"
    )

    return f"""=== 标的: {tech.ticker} ({fund.company_name}) | 交易日: {tech.as_of_date} ===
[市场与宏观背景]
- 市场状态: {macro.market_regime} | VIX={macro.vix} | 10Y美债={macro.us10y_yield}%
- 宏观简评: {macro.macro_brief}

[技术面与量化风险]
- 收盘价: ${tech.close} | 1D: {tech.change_pct_1d:+.2f}% | 5D: {tech.change_pct_5d}% | 20D: {tech.change_pct_20d}% | 60D: {tech.change_pct_60d}%
- 均线: MA5={tech.ma5}, MA10={tech.ma10}, MA20={tech.ma20}, MA50={tech.ma50}, MA200={tech.ma200}
- 均线排列与趋势: {tech.ma_alignment} | {tech.trend_label}
- 乖离率: Bias5={tech.bias_5d}%, Bias20={tech.bias_20d}%
- 指标: RSI14={tech.rsi14}, MACD={tech.macd}, Signal={tech.macd_signal}, Hist={tech.macd_hist}, ATR14={tech.atr14}
- 布林带: 上轨={tech.bb_upper}, 中轨={tech.bb_mid}, 下轨={tech.bb_lower}
- 量比: {tech.volume_ratio} | 20日支撑/压力: ${tech.support_20d} / ${tech.resistance_20d} | 52周高低: ${tech.low_52w} / ${tech.high_52w} (距高点 {tech.dist_from_52w_high_pct}%)
- 量化风险: 20日年化波动={tech.annualized_vol_20d}%, 60日波动={tech.annualized_vol_60d}%, 60日最大回撤={tech.max_drawdown_60d}%, 1年夏普={tech.sharpe_1y}, Beta(vs SPY)={tech.beta_vs_spy}
- 相对强弱(20D): vs SPY={tech.rel_strength_20d_vs_spy}%, vs 板块ETF({tech.sector_etf})={tech.rel_strength_20d_vs_sector}%
- 期权情绪: Put/Call比={tech.options_put_call_ratio}, ATM隐含波动率={tech.options_atm_iv}%

[基本面与SEC EDGAR]
- 类型/行业: {fund.quote_type} | {fund.sector or 'N/A'} / {fund.industry or 'N/A'} | 市值: {fund.market_cap}
- 估值: Trailing PE={fund.trailing_pe}, Forward PE={fund.forward_pe}, PEG={fund.peg_ratio}, PS={fund.price_to_sales}, PB={fund.price_to_book}, EV/EBITDA={fund.ev_to_ebitda}
- 盈利与成长: 毛利率={fund.gross_margin}, 营业利润率={fund.operating_margin}, 净利率={fund.profit_margin}, ROE={fund.roe}, 营收增速={fund.revenue_growth}, 盈利增速={fund.earnings_growth}
- 现金流与负债: FCF={fund.free_cash_flow}, 现金={fund.total_cash}, 总债={fund.total_debt}, 负债权益比={fund.debt_to_equity}
- 分析师一致预期: 目标均价=${fund.target_mean_price} (高=${fund.target_high_price}, 低=${fund.target_low_price}, 空间={fund.target_upside_pct}%), 评级={fund.recommendation_key}, 覆盖人数={fund.analyst_count}
- 财报日历: 下次财报={fund.next_earnings_date} (距今 {fund.days_to_earnings} 天), 上季EPS惊喜={fund.last_eps_surprise_pct}%
- SEC EDGAR (CIK {fund.sec_cik or 'N/A'}) 近期文件:
{filings_str}
- SEC XBRL 核心科目:
{xbrl_str}

[新闻与舆情]
- 情绪得分: {news.sentiment_score} ({news.sentiment_label}) | 社交样本: {news.social_summary}
- 最新新闻与8-K事件:
{news_str}

[历史决策记忆]
- {mem_str}

[可用引用索引 (请在分析中用 [S#] 标注关键数据来源，并在 citations_used 中列出如 "S1")]
{refs}
"""
