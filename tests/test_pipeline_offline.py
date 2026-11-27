"""Offline end-to-end tests mocking external network calls for deep, quick, and --no-llm modes."""

from __future__ import annotations

from pathlib import Path
from typing import TypeVar

import numpy as np
import pandas as pd
from pydantic import BaseModel

from us_stock_agent.agents.orchestrator import USStockOrchestrator
from us_stock_agent.agents.prompts import (
    DebateSideOutput,
    FinalSynthesisOutput,
    MacroBriefOutput,
    QuickSynthesisOutput,
)
from us_stock_agent.config import AppConfig
from us_stock_agent.data.market_data import compute_technical_snapshot
from us_stock_agent.llm.client import BaseLLMClient
from us_stock_agent.models import (
    AnalystReport,
    DebateArgument,
    DebateResult,
    DecisionDashboard,
    FundamentalSnapshot,
    IndexQuote,
    MacroSnapshot,
    NewsItem,
    NewsSentimentSnapshot,
    RiskVerdict,
    SectorPerformance,
    SniperLevels,
)
from us_stock_agent.reporting.html_renderer import render_html_report
from us_stock_agent.reporting.markdown_renderer import (
    render_full_markdown,
    render_push_summary,
)

T = TypeVar("T", bound=BaseModel)


class MockLLMClient(BaseLLMClient):
    """Deterministic mock LLM returning valid Pydantic objects for every agent stage."""

    model_label = "mock:gemini-4-hydrogen"

    def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        schema_model: type[T],
        fast: bool = False,
    ) -> T:
        if schema_model is MacroBriefOutput:
            return MacroBriefOutput(
                market_regime="风险偏好上升 (Risk-On)",
                macro_brief="标普与纳指稳步上行，VIX处于低位，科技板块领涨。[S1]",
                citations_used=["S1"],
            )  # type: ignore[return-value]

        if schema_model is AnalystReport:
            return AnalystReport(
                role="Mock Analyst",
                stance="看多",
                score=72,
                summary="量价配合良好，盈利能力稳健。[S2]",
                key_points=["站稳20日均线[S2]", "营收维持双位数增长[S3]"],
                risks=["留意估值波动[S3]"],
                citations_used=["S2", "S3"],
            )  # type: ignore[return-value]

        if schema_model is DebateSideOutput:
            return DebateSideOutput(
                thesis="多空核心论点围绕AI资本开支与估值兑现展开。[S2]",
                key_arguments=["核心业务护城河稳固[S3]"],
                rebuttals=["回撤风险可通过分批与止损管控[S2]"],
                citations_used=["S2", "S3"],
            )  # type: ignore[return-value]

        if schema_model is FinalSynthesisOutput:
            return FinalSynthesisOutput(
                debate_synthesis="多头论据更扎实，建议逢回踩分批布局。[S2]",
                debate_winner="多头占优",
                risk_verdict=RiskVerdict(
                    risk_level="中",
                    max_position_pct=12,
                    rationale="波动率可控，严格设止损。[S2]",
                ),
                dashboard=DecisionDashboard(
                    ticker="NVDA",
                    company_name="NVIDIA Corporation",
                    action="买入",
                    score=76,
                    confidence="高",
                    trend_status="强势上升",
                    one_line_conclusion="趋势向上，回踩买点区间具备较好盈亏比。[S2]",
                    sniper_levels=SniperLevels(
                        ideal_entry_low=138.0,
                        ideal_entry_high=142.0,
                        secondary_support=133.0,
                        stop_loss=130.0,
                        target_price=160.0,
                        risk_reward_ratio=2.0,
                    ),
                    catalysts=["AI算力需求强劲[S3]"],
                    risk_alerts=["高位震荡风险[S2]"],
                    advice_no_position="回踩 $138-$142 分批介入。",
                    advice_holding="持有并上移止损至 $130。",
                    citations_used=["S2", "S3"],
                ),
            )  # type: ignore[return-value]

        if schema_model is QuickSynthesisOutput:
            return QuickSynthesisOutput(
                analyst_reports=[
                    AnalystReport(
                        role="技术与量化分析师 (Technical & Quant)",
                        stance="看多",
                        score=74,
                        summary="短中期趋势向上。[S2]",
                        key_points=["站稳MA20[S2]"],
                        risks=["留意成交量变化[S2]"],
                        citations_used=["S2"],
                    )
                ],
                debate=DebateResult(
                    bull=DebateArgument(
                        side="多头(Bull)",
                        thesis="成长驱动强劲[S3]",
                        key_arguments=["基本面扎实[S3]"],
                        rebuttals=[],
                        citations_used=["S3"],
                    ),
                    bear=DebateArgument(
                        side="空头(Bear)",
                        thesis="估值偏高[S3]",
                        key_arguments=["短线波动风险[S2]"],
                        rebuttals=[],
                        citations_used=["S2"],
                    ),
                    synthesis="多头占优，控制仓位。[S2]",
                    winner="多头占优",
                ),
                risk_verdict=RiskVerdict(
                    risk_level="中",
                    max_position_pct=10,
                    rationale="快速模式风险评估。[S2]",
                ),
                dashboard=DecisionDashboard(
                    ticker="NVDA",
                    company_name="NVIDIA Corporation",
                    action="买入",
                    score=75,
                    confidence="中",
                    trend_status="震荡偏多",
                    one_line_conclusion="快速模式：趋势向好。[S2]",
                    sniper_levels=SniperLevels(
                        ideal_entry_low=138.0,
                        ideal_entry_high=142.0,
                        secondary_support=133.0,
                        stop_loss=130.0,
                        target_price=158.0,
                        risk_reward_ratio=1.8,
                    ),
                    advice_no_position="关注回踩买点。",
                    advice_holding="设好止损继续持有。",
                    citations_used=["S2"],
                ),
            )  # type: ignore[return-value]

        raise AssertionError(f"Unexpected schema {schema_model}")

    def generate_text(self, system_instruction: str, user_prompt: str, fast: bool = False) -> str:
        return "mock text"


def _patch_fetchers(monkeypatch):
    dates = pd.bdate_range(end="2026-11-27", periods=100)
    prices = np.linspace(120.0, 145.0, 100)
    df = pd.DataFrame(
        {
            "Open": prices * 0.99,
            "High": prices * 1.01,
            "Low": prices * 0.98,
            "Close": prices,
            "Volume": np.full(100, 2_000_000),
        },
        index=dates,
    )

    def fake_macro(as_of_date, citations):
        cid = citations.register("Yahoo Finance", "Mock US Indices", "https://finance.yahoo.com", as_of_date)
        macro = MacroSnapshot(
            as_of_date=as_of_date,
            indices=[IndexQuote(symbol="^GSPC", name="标普500", close=6000.0, change_pct_1d=0.6, change_pct_5d=1.5)],
            sectors=[
                SectorPerformance(symbol="XLK", name="科技", change_pct_1d=1.2, change_pct_5d=2.8),
                SectorPerformance(symbol="XLU", name="公用事业", change_pct_1d=-0.4, change_pct_5d=-0.9),
            ],
            vix=15.2,
            us10y_yield=4.15,
            fred_fedfunds=4.5,
            fred_cpi_yoy=2.6,
            fred_unrate=4.1,
            market_regime="风险偏好上升 (Risk-On)",
            citations_used=[cid],
        )
        return macro, df, {"XLK": df}

    def fake_tech(ticker, citations, sector=None, spy_df=None, sector_dfs=None):
        cid = citations.register("Yahoo Finance", f"{ticker} OHLCV", f"https://finance.yahoo.com/quote/{ticker}")
        return compute_technical_snapshot(ticker, df, spy_df=spy_df, citations_used=[cid])

    def fake_fund(ticker, current_price, citations, cache_dir, sec_user_agent):
        cid = citations.register("SEC EDGAR", f"{ticker} 10-K/10-Q", "https://www.sec.gov")
        return FundamentalSnapshot(
            ticker=ticker,
            company_name="NVIDIA Corporation" if ticker == "NVDA" else ticker,
            sector="Technology",
            forward_pe=28.5,
            revenue_growth=0.45,
            profit_margin=0.48,
            target_mean_price=165.0,
            target_upside_pct=13.8,
            sec_cik="0001045810",
            citations_used=[cid],
        )

    def fake_news(ticker, company_name, sec_filings, citations):
        cid = citations.register("Google News", f"{ticker} rallies on strong demand", "https://news.google.com")
        return NewsSentimentSnapshot(
            ticker=ticker,
            news_items=[
                NewsItem(
                    title=f"{ticker} rallies on strong AI demand",
                    publisher="Reuters",
                    published_at="2026-11-27",
                    url="https://news.google.com",
                    sentiment_hint="positive",
                    citation_id=cid,
                )
            ],
            sentiment_score=0.5,
            sentiment_label="偏多",
            citations_used=[cid],
        )

    monkeypatch.setattr("us_stock_agent.agents.orchestrator.fetch_macro_snapshot", fake_macro)
    monkeypatch.setattr("us_stock_agent.agents.orchestrator.fetch_technical_snapshot", fake_tech)
    monkeypatch.setattr("us_stock_agent.agents.orchestrator.fetch_fundamental_snapshot", fake_fund)
    monkeypatch.setattr("us_stock_agent.agents.orchestrator.fetch_news_sentiment_snapshot", fake_news)


def test_offline_deep_quick_no_llm_and_memory(tmp_path: Path, monkeypatch):
    _patch_fetchers(monkeypatch)

    # 1. Run Day 1 with --no-llm
    cfg1 = AppConfig(
        stocks=["NVDA"],
        mode="deep",
        no_llm=True,
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "reports",
    )
    orch1 = USStockOrchestrator(cfg1, llm_client=None)
    rep1 = orch1.run_daily("2026-11-26")
    assert len(rep1.stocks) == 1
    assert rep1.stocks[0].previous_memory is None
    assert "quant-fallback" in rep1.stocks[0].engine_used

    # 2. Run Day 2 with MockLLM in deep mode -> should load Day 1 SQLite memory
    cfg2 = AppConfig(
        stocks=["NVDA"],
        mode="deep",
        debate_rounds=1,
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "reports",
    )
    orch2 = USStockOrchestrator(cfg2, llm_client=MockLLMClient())
    rep2 = orch2.run_daily("2026-11-27")
    assert len(rep2.stocks) == 1
    assert rep2.stocks[0].previous_memory is not None
    assert rep2.stocks[0].previous_memory.run_date == "2026-11-26"
    assert len(rep2.citations) >= 3

    md = render_full_markdown(rep2)
    push = render_push_summary(rep2)
    html_out = render_html_report(rep2)

    assert "AI 决策仪表盘总览" in md
    assert "多空研究辩论" in md
    assert "[S1]" in md
    assert "NVDA" in push
    assert "<html" in html_out and "NVIDIA Corporation" in html_out

    # 3. Quick mode with MockLLM
    cfg3 = AppConfig(
        stocks=["NVDA"],
        mode="quick",
        data_dir=tmp_path / "data",
        output_dir=tmp_path / "reports",
    )
    orch3 = USStockOrchestrator(cfg3, llm_client=MockLLMClient())
    rep3 = orch3.run_daily("2026-11-28")
    assert rep3.stocks[0].engine_used == "mock:gemini-4-hydrogen (quick)"
