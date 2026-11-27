"""Typed Pydantic v2 schemas for market data, agents, guardrails, and reports."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Citation(BaseModel):
    """Numbered external data citation ([S1], [S2], ...)."""

    id: str
    source: str
    title: str
    url: str | None = None
    date: str | None = None


class TechnicalSnapshot(BaseModel):
    """Technical indicators and quantitative risk metrics for a US equity/ETF."""

    ticker: str
    as_of_date: str
    close: float
    prev_close: float
    change_pct_1d: float
    change_pct_5d: float | None = None
    change_pct_20d: float | None = None
    change_pct_60d: float | None = None
    volume: int = 0
    ma5: float | None = None
    ma10: float | None = None
    ma20: float | None = None
    ma50: float | None = None
    ma200: float | None = None
    ema12: float | None = None
    ema26: float | None = None
    macd: float | None = None
    macd_signal: float | None = None
    macd_hist: float | None = None
    rsi14: float | None = None
    bb_upper: float | None = None
    bb_mid: float | None = None
    bb_lower: float | None = None
    atr14: float | None = None
    bias_5d: float | None = None
    bias_20d: float | None = None
    volume_ratio: float | None = None
    support_20d: float | None = None
    resistance_20d: float | None = None
    support_60d: float | None = None
    resistance_60d: float | None = None
    high_52w: float | None = None
    low_52w: float | None = None
    dist_from_52w_high_pct: float | None = None
    annualized_vol_20d: float | None = None
    annualized_vol_60d: float | None = None
    max_drawdown_60d: float | None = None
    max_drawdown_1y: float | None = None
    sharpe_1y: float | None = None
    beta_vs_spy: float | None = None
    rel_strength_20d_vs_spy: float | None = None
    sector_etf: str | None = None
    rel_strength_20d_vs_sector: float | None = None
    options_put_call_ratio: float | None = None
    options_atm_iv: float | None = None
    trend_label: str = "震荡"
    ma_alignment: str = "混合排列"
    citations_used: list[str] = Field(default_factory=list)


class SecFilingItem(BaseModel):
    """Recent SEC EDGAR filing summary."""

    form: str
    filing_date: str
    report_date: str | None = None
    description: str | None = None
    url: str | None = None


class FundamentalSnapshot(BaseModel):
    """Fundamentals, valuation, analyst consensus, and SEC EDGAR filings."""

    ticker: str
    company_name: str
    quote_type: str = "EQUITY"
    sector: str | None = None
    industry: str | None = None
    market_cap: float | None = None
    trailing_pe: float | None = None
    forward_pe: float | None = None
    peg_ratio: float | None = None
    price_to_sales: float | None = None
    price_to_book: float | None = None
    ev_to_ebitda: float | None = None
    gross_margin: float | None = None
    operating_margin: float | None = None
    profit_margin: float | None = None
    roe: float | None = None
    revenue_growth: float | None = None
    earnings_growth: float | None = None
    free_cash_flow: float | None = None
    total_cash: float | None = None
    total_debt: float | None = None
    debt_to_equity: float | None = None
    dividend_yield: float | None = None
    target_mean_price: float | None = None
    target_high_price: float | None = None
    target_low_price: float | None = None
    target_upside_pct: float | None = None
    recommendation_key: str | None = None
    analyst_count: int | None = None
    short_percent_of_float: float | None = None
    held_percent_institutions: float | None = None
    next_earnings_date: str | None = None
    days_to_earnings: int | None = None
    last_eps_surprise_pct: float | None = None
    sec_cik: str | None = None
    sec_recent_filings: list[SecFilingItem] = Field(default_factory=list)
    sec_xbrl_highlights: dict[str, str] = Field(default_factory=dict)
    citations_used: list[str] = Field(default_factory=list)


class NewsItem(BaseModel):
    """Single news or filing event item."""

    title: str
    publisher: str
    published_at: str | None = None
    url: str | None = None
    source_type: str = "news"
    sentiment_hint: Literal["positive", "neutral", "negative"] = "neutral"
    citation_id: str | None = None


class NewsSentimentSnapshot(BaseModel):
    """Aggregated free news, SEC 8-K catalysts, and social sentiment."""

    ticker: str
    news_items: list[NewsItem] = Field(default_factory=list)
    sentiment_score: float = 0.0  # -1.0 to +1.0
    sentiment_label: str = "中性"
    social_mentions_count: int = 0
    social_summary: str = "暂无显著社交舆情样本"
    citations_used: list[str] = Field(default_factory=list)


class IndexQuote(BaseModel):
    """US index or cross-asset daily quote."""

    symbol: str
    name: str
    close: float
    change_pct_1d: float
    change_pct_5d: float | None = None


class SectorPerformance(BaseModel):
    """SPDR sector ETF performance."""

    symbol: str
    name: str
    change_pct_1d: float
    change_pct_5d: float | None = None


class MacroSnapshot(BaseModel):
    """Daily US macro, cross-asset, FRED, and sector rotation snapshot."""

    as_of_date: str
    indices: list[IndexQuote] = Field(default_factory=list)
    sectors: list[SectorPerformance] = Field(default_factory=list)
    vix: float | None = None
    us10y_yield: float | None = None
    us3m_yield: float | None = None
    dxy: float | None = None
    gold: float | None = None
    wti_oil: float | None = None
    btc_usd: float | None = None
    fred_fedfunds: float | None = None
    fred_cpi_yoy: float | None = None
    fred_unrate: float | None = None
    fred_t10y2y: float | None = None
    market_regime: str = "中性震荡"
    macro_brief: str = ""
    citations_used: list[str] = Field(default_factory=list)


class PreviousDecisionMemory(BaseModel):
    """Previous analysis snapshot from SQLite for longitudinal reflection."""

    run_date: str
    close_price: float
    action: str
    score: int
    one_line_conclusion: str
    price_change_since_pct: float


class AnalystReport(BaseModel):
    """Output from a specialist analyst agent."""

    role: str
    stance: Literal["看多", "中性", "看空"]
    score: int = Field(ge=0, le=100)
    summary: str
    key_points: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    citations_used: list[str] = Field(default_factory=list)


class DebateArgument(BaseModel):
    """Single side argument in Bull vs Bear research debate."""

    side: Literal["多头(Bull)", "空头(Bear)"]
    thesis: str
    key_arguments: list[str] = Field(default_factory=list)
    rebuttals: list[str] = Field(default_factory=list)
    citations_used: list[str] = Field(default_factory=list)


class DebateResult(BaseModel):
    """Structured Bull vs Bear debate synthesis."""

    bull: DebateArgument
    bear: DebateArgument
    synthesis: str
    winner: Literal["多头占优", "势均力敌", "空头占优"]


class SniperLevels(BaseModel):
    """Actionable entry, support, stop-loss, and target prices."""

    ideal_entry_low: float
    ideal_entry_high: float
    secondary_support: float
    stop_loss: float
    target_price: float
    risk_reward_ratio: float


class ChecklistItem(BaseModel):
    """Trading discipline checklist item."""

    name: str
    status: Literal["PASS", "WARN", "FAIL"]
    detail: str


class RiskVerdict(BaseModel):
    """Risk management assessment and position sizing verdict."""

    risk_level: Literal["低", "中", "中高", "高"]
    max_position_pct: int = Field(ge=0, le=100)
    earnings_warning: bool = False
    vix_warning: bool = False
    guardrail_overrides: list[str] = Field(default_factory=list)
    rationale: str


class DecisionDashboard(BaseModel):
    """Structured decision dashboard modeled after daily_stock_analysis."""

    ticker: str
    company_name: str
    action: Literal["强烈买入", "买入", "观望", "减仓", "卖出"]
    score: int = Field(ge=0, le=100)
    confidence: Literal["高", "中", "低"]
    trend_status: str
    one_line_conclusion: str
    sniper_levels: SniperLevels
    checklist: list[ChecklistItem] = Field(default_factory=list)
    catalysts: list[str] = Field(default_factory=list)
    risk_alerts: list[str] = Field(default_factory=list)
    advice_no_position: str
    advice_holding: str
    citations_used: list[str] = Field(default_factory=list)


class StockAnalysisResult(BaseModel):
    """Complete integrated analysis output for a single US stock."""

    ticker: str
    company_name: str
    technical: TechnicalSnapshot
    fundamental: FundamentalSnapshot
    news_sentiment: NewsSentimentSnapshot
    previous_memory: PreviousDecisionMemory | None = None
    analyst_reports: list[AnalystReport] = Field(default_factory=list)
    debate: DebateResult
    risk_verdict: RiskVerdict
    dashboard: DecisionDashboard
    engine_used: str = "quant-fallback"
    warnings: list[str] = Field(default_factory=list)


class DailyReport(BaseModel):
    """Top-level daily report covering US macro and all watchlist stocks."""

    run_date: str
    generated_at_utc: str
    mode: str
    model_used: str
    macro: MacroSnapshot
    stocks: list[StockAnalysisResult] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
