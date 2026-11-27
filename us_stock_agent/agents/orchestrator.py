"""Orchestrator coordinating Macro Strategist, Specialists, Debate, Risk/Dashboard & Guardrails."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

import pandas as pd

from us_stock_agent.agents.guardrails import apply_guardrails
from us_stock_agent.agents.prompts import (
    DebateSideOutput,
    FinalSynthesisOutput,
    MacroBriefOutput,
    QuickSynthesisOutput,
    format_macro_context,
    format_stock_context,
    lang_directive,
)
from us_stock_agent.agents.quant_fallback import (
    build_macro_brief_fallback,
    build_stock_fallback,
)
from us_stock_agent.config import AppConfig
from us_stock_agent.data.fundamentals import fetch_fundamental_snapshot
from us_stock_agent.data.macro_data import fetch_macro_snapshot
from us_stock_agent.data.market_data import fetch_technical_snapshot
from us_stock_agent.data.news_sentiment import fetch_news_sentiment_snapshot
from us_stock_agent.data.sources import CitationRegistry
from us_stock_agent.llm.client import BaseLLMClient
from us_stock_agent.models import (
    AnalystReport,
    DailyReport,
    DebateArgument,
    DebateResult,
    FundamentalSnapshot,
    MacroSnapshot,
    NewsSentimentSnapshot,
    PreviousDecisionMemory,
    StockAnalysisResult,
    TechnicalSnapshot,
)
from us_stock_agent.storage import HistoryStore

logger = logging.getLogger(__name__)


class USStockOrchestrator:
    """Runs the end-to-end daily analysis pipeline across watchlist tickers."""

    def __init__(self, config: AppConfig, llm_client: BaseLLMClient | None) -> None:
        self.config = config
        self.llm = llm_client
        self.store = HistoryStore(config.db_path)

    def _run_macro_strategist(
        self,
        macro: MacroSnapshot,
        citations: CitationRegistry,
    ) -> MacroSnapshot:
        if self.llm is None:
            return build_macro_brief_fallback(macro)

        sys_prompt = (
            "你是华尔街买方机构的宏观策略师 (Macro Strategist)。"
            "请基于给定的美股指数、VIX、美债收益率、FRED 宏观数据与 SPDR 11 大板块轮动，"
            "判断当日市场风险偏好并给出简练精准的宏观策略研判，引用来源编号 [S#]。"
            + lang_directive(self.config.report_language)
        )
        user_prompt = format_macro_context(macro, citations)
        try:
            out = self.llm.generate_structured(
                system_instruction=sys_prompt,
                user_prompt=user_prompt,
                schema_model=MacroBriefOutput,
                fast=True,
            )
            return macro.model_copy(
                update={
                    "market_regime": out.market_regime or macro.market_regime,
                    "macro_brief": out.macro_brief,
                    "citations_used": list(
                        dict.fromkeys(macro.citations_used + out.citations_used)
                    ),
                }
            )
        except Exception as exc:
            logger.warning("Macro Strategist LLM failed (%s); using deterministic fallback.", exc)
            return build_macro_brief_fallback(macro)

    def _run_deep_stock_pipeline(
        self,
        ticker: str,
        tech: TechnicalSnapshot,
        fund: FundamentalSnapshot,
        news: NewsSentimentSnapshot,
        macro: MacroSnapshot,
        prev_mem: PreviousDecisionMemory | None,
        citations: CitationRegistry,
    ) -> StockAnalysisResult:
        assert self.llm is not None
        context = format_stock_context(tech, fund, news, macro, prev_mem, citations)
        lang_rule = lang_directive(self.config.report_language)

        # 1. Three Specialist Analysts (using fast model for high throughput)
        specialists = [
            (
                "技术与量化分析师 (Technical & Quant)",
                "你是资深技术面与量化风险分析师。重点评估均线排列、趋势强弱、Bias5/20 乖离率、RSI/MACD、支撑阻力位、波动率、夏普与 Beta。禁止编造任何未给出的数字，必须使用 [S#] 标注来源。"
                + lang_rule,
            ),
            (
                "基本面与SEC文件分析师 (Fundamentals & SEC)",
                "你是资深买方股票基本面分析师。重点评估估值倍数(PE/PEG/EV/EBITDA)、成长与盈利质量、自由现金流与资产负债表、SEC EDGAR 10-K/10-Q/XBRL 核验数据、分析师目标价与财报日历风险。必须使用 [S#] 标注来源。"
                + lang_rule,
            ),
            (
                "新闻与舆情分析师 (News & Sentiment)",
                "你是金融舆情与事件驱动分析师。重点提炼近期核心新闻、SEC 8-K 事件、期权 Put/Call 与 IV 信号以及社交情绪倾向。必须使用 [S#] 标注来源。"
                + lang_rule,
            ),
        ]

        analyst_reports: list[AnalystReport] = []
        for role_name, sys_inst in specialists:
            report = self.llm.generate_structured(
                system_instruction=sys_inst,
                user_prompt=f"请以「{role_name}」身份分析以下标的：\n\n{context}",
                schema_model=AnalystReport,
                fast=True,
            )
            analyst_reports.append(report.model_copy(update={"role": role_name}))

        analyst_digest = "\n\n".join(
            f"### {r.role} | 立场: {r.stance} | 评分: {r.score}/100\n"
            f"摘要: {r.summary}\n要点: {'; '.join(r.key_points)}\n风险: {'; '.join(r.risks)}"
            for r in analyst_reports
        )

        # 2. Structured Bull vs Bear Debate (configurable rounds)
        bull_out: DebateSideOutput | None = None
        bear_out: DebateSideOutput | None = None
        for round_idx in range(self.config.debate_rounds):
            bull_prev = f"\n上一轮空头观点：{bear_out.thesis} ({'; '.join(bear_out.key_arguments)})" if bear_out else ""
            bear_prev = f"\n上一轮多头观点：{bull_out.thesis} ({'; '.join(bull_out.key_arguments)})" if bull_out else ""

            bull_out = self.llm.generate_structured(
                system_instruction=(
                    "你是多头首席研究员 (Bull Researcher)。请基于三位专家报告与真实数据构建最具说服力的做多论点，并针对空头潜在质疑提出反驳。引用 [S#]。"
                    + lang_rule
                ),
                user_prompt=f"第 {round_idx + 1} 轮辩论。\n{analyst_digest}{bull_prev}\n\n原始数据：\n{context}",
                schema_model=DebateSideOutput,
                fast=True,
            )
            bear_out = self.llm.generate_structured(
                system_instruction=(
                    "你是空头首席研究员 (Bear Researcher)。请保持审慎与怀疑精神，挖掘估值泡沫、技术破位、财报/宏观与竞争风险，并反驳多头论点。引用 [S#]。"
                    + lang_rule
                ),
                user_prompt=(
                    f"第 {round_idx + 1} 轮辩论。\n{analyst_digest}\n"
                    f"本轮多头观点：{bull_out.thesis} ({'; '.join(bull_out.key_arguments)}){bear_prev}\n\n原始数据：\n{context}"
                ),
                schema_model=DebateSideOutput,
                fast=True,
            )

        assert bull_out is not None and bear_out is not None

        # 3. Risk & Portfolio Manager + Decision Dashboard Synthesis (Primary model)
        synth_prompt = f"""请担任风控总监与投资组合经理 (Risk & Portfolio Manager)，综合以下全部信息，输出最终风控裁决与「决策仪表盘」：

[三位专家报告]
{analyst_digest}

[多头研究员核心论点]
核心逻辑: {bull_out.thesis}
论据: {'; '.join(bull_out.key_arguments)}
反驳: {'; '.join(bull_out.rebuttals)}

[空头研究员核心论点]
核心逻辑: {bear_out.thesis}
论据: {'; '.join(bear_out.key_arguments)}
反驳: {'; '.join(bear_out.rebuttals)}

[原始市场与基本面数据]
{context}

严格要求：
1. sniper_levels 必须满足: stop_loss < ideal_entry_low <= ideal_entry_high < target_price，且贴近真实价格(${tech.close})与支撑/压力位。
2. 严禁在 5日乖离率 > 5% 或 RSI14 > 75 时给出买入/强烈买入。
3. dashboard.ticker 必须为 "{ticker}"，company_name 必须为 "{fund.company_name}"。
"""
        final_out = self.llm.generate_structured(
            system_instruction=(
                "你是机构风控总监与投资组合经理，同时遵循不追高、严设止损与仓位管理交易纪律。"
                + lang_rule
            ),
            user_prompt=synth_prompt,
            schema_model=FinalSynthesisOutput,
            fast=False,
        )

        debate = DebateResult(
            bull=DebateArgument(
                side="多头(Bull)",
                thesis=bull_out.thesis,
                key_arguments=bull_out.key_arguments,
                rebuttals=bull_out.rebuttals,
                citations_used=bull_out.citations_used,
            ),
            bear=DebateArgument(
                side="空头(Bear)",
                thesis=bear_out.thesis,
                key_arguments=bear_out.key_arguments,
                rebuttals=bear_out.rebuttals,
                citations_used=bear_out.citations_used,
            ),
            synthesis=final_out.debate_synthesis,
            winner=final_out.debate_winner,
        )

        dash = final_out.dashboard.model_copy(
            update={"ticker": ticker, "company_name": fund.company_name}
        )
        risk_v, dash_v = apply_guardrails(tech, fund, macro, final_out.risk_verdict, dash)

        return StockAnalysisResult(
            ticker=ticker,
            company_name=fund.company_name,
            technical=tech,
            fundamental=fund,
            news_sentiment=news,
            previous_memory=prev_mem,
            analyst_reports=analyst_reports,
            debate=debate,
            risk_verdict=risk_v,
            dashboard=dash_v,
            engine_used=f"{self.llm.model_label} (deep)",
        )

    def _run_quick_stock_pipeline(
        self,
        ticker: str,
        tech: TechnicalSnapshot,
        fund: FundamentalSnapshot,
        news: NewsSentimentSnapshot,
        macro: MacroSnapshot,
        prev_mem: PreviousDecisionMemory | None,
        citations: CitationRegistry,
    ) -> StockAnalysisResult:
        assert self.llm is not None
        context = format_stock_context(tech, fund, news, macro, prev_mem, citations)
        lang_rule = lang_directive(self.config.report_language)

        prompt = f"""请以多角色投研委员会主席身份，在单次深度推理中完成对 {ticker} ({fund.company_name}) 的多维度评估：
1. 输出 3 份精炼专家视角（技术与量化、基本面与SEC、新闻与舆情）；
2. 输出多空核心辩论摘要（Bull vs Bear）；
3. 输出风控裁决与完整决策仪表盘（含狙击点位、检查清单、空仓/持仓建议）。
注意：sniper_levels 必须满足 stop_loss < ideal_entry_low <= ideal_entry_high < target_price，并附带 [S#] 引用。

{context}"""

        quick_out = self.llm.generate_structured(
            system_instruction="你是美股投研总监，擅长多视角整合与严密风控。" + lang_rule,
            user_prompt=prompt,
            schema_model=QuickSynthesisOutput,
            fast=False,
        )

        dash = quick_out.dashboard.model_copy(
            update={"ticker": ticker, "company_name": fund.company_name}
        )
        risk_v, dash_v = apply_guardrails(tech, fund, macro, quick_out.risk_verdict, dash)

        return StockAnalysisResult(
            ticker=ticker,
            company_name=fund.company_name,
            technical=tech,
            fundamental=fund,
            news_sentiment=news,
            previous_memory=prev_mem,
            analyst_reports=quick_out.analyst_reports,
            debate=quick_out.debate,
            risk_verdict=risk_v,
            dashboard=dash_v,
            engine_used=f"{self.llm.model_label} (quick)",
        )

    def _fetch_stock_bundle(
        self,
        ticker: str,
        run_date: str,
        citations: CitationRegistry,
        spy_df: pd.DataFrame | None,
        sector_dfs: dict[str, pd.DataFrame],
    ) -> tuple[TechnicalSnapshot, FundamentalSnapshot, NewsSentimentSnapshot, PreviousDecisionMemory | None]:
        """Fetch all free data for a single ticker."""
        tech_prelim = fetch_technical_snapshot(
            ticker=ticker,
            citations=citations,
            sector=None,
            spy_df=spy_df,
            sector_dfs=sector_dfs,
        )
        fund = fetch_fundamental_snapshot(
            ticker=ticker,
            current_price=tech_prelim.close,
            citations=citations,
            cache_dir=self.config.cache_dir,
            sec_user_agent=self.config.sec_user_agent,
        )

        if fund.sector:
            from us_stock_agent.data.market_data import SECTOR_ETF_MAP, _normalize_ohlcv

            sec_etf = SECTOR_ETF_MAP.get(fund.sector)
            if sec_etf and sec_etf in sector_dfs:
                sec_norm = _normalize_ohlcv(sector_dfs[sec_etf])
                if not sec_norm.empty and len(sec_norm) > 20 and tech_prelim.change_pct_20d is not None:
                    sec_close = sec_norm["Close"].astype(float)
                    sec_20 = (float(sec_close.iloc[-1]) / float(sec_close.iloc[-21]) - 1.0) * 100.0
                    rs_sec = round(tech_prelim.change_pct_20d - sec_20, 2)
                    tech_prelim = tech_prelim.model_copy(
                        update={"sector_etf": sec_etf, "rel_strength_20d_vs_sector": rs_sec}
                    )

        news = fetch_news_sentiment_snapshot(
            ticker=ticker,
            company_name=fund.company_name,
            sec_filings=fund.sec_recent_filings,
            citations=citations,
        )
        prev_mem = self.store.get_previous_decision(
            ticker=ticker, before_date=run_date, current_close=tech_prelim.close
        )
        return tech_prelim, fund, news, prev_mem

    def run_daily(self, run_date: str) -> DailyReport:
        """Execute full daily US market + watchlist analysis and persist to SQLite."""
        citations = CitationRegistry()
        top_warnings: list[str] = []

        macro, spy_df, sector_dfs = fetch_macro_snapshot(run_date, citations)
        if not self.config.skip_market_review:
            macro = self._run_macro_strategist(macro, citations)
        else:
            macro = build_macro_brief_fallback(macro)

        bundles: dict[
            str,
            tuple[TechnicalSnapshot, FundamentalSnapshot, NewsSentimentSnapshot, PreviousDecisionMemory | None],
        ] = {}
        max_workers = min(4, max(1, len(self.config.stocks)))
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_map = {
                pool.submit(
                    self._fetch_stock_bundle,
                    ticker,
                    run_date,
                    citations,
                    spy_df,
                    sector_dfs,
                ): ticker
                for ticker in self.config.stocks
            }
            for fut in as_completed(future_map):
                ticker = future_map[fut]
                try:
                    bundles[ticker] = fut.result()
                except Exception as exc:
                    msg = f"{ticker} 数据抓取失败，已跳过: {exc}"
                    logger.error(msg)
                    top_warnings.append(msg)

        results: list[StockAnalysisResult] = []
        for ticker in self.config.stocks:
            if ticker not in bundles:
                continue
            tech, fund, news, prev_mem = bundles[ticker]
            stock_warnings: list[str] = []

            if self.llm is not None:
                try:
                    if self.config.mode == "quick":
                        res = self._run_quick_stock_pipeline(
                            ticker, tech, fund, news, macro, prev_mem, citations
                        )
                    else:
                        res = self._run_deep_stock_pipeline(
                            ticker, tech, fund, news, macro, prev_mem, citations
                        )
                except Exception as exc:
                    warn = f"{ticker} LLM 推理异常 ({exc})，已自动降级至本地量化引擎。"
                    logger.warning(warn)
                    stock_warnings.append(warn)
                    res = build_stock_fallback(
                        ticker,
                        tech,
                        fund,
                        news,
                        macro,
                        prev_mem,
                        engine_label="quant-fallback (LLM error fallback)",
                        warnings=stock_warnings,
                    )
            else:
                res = build_stock_fallback(
                    ticker,
                    tech,
                    fund,
                    news,
                    macro,
                    prev_mem,
                    engine_label="quant-fallback (zero-key)",
                )

            self.store.save_result(run_date=run_date, result=res, mode=self.config.mode)
            results.append(res)

        model_used = self.llm.model_label if self.llm is not None else "quant-fallback"
        return DailyReport(
            run_date=run_date,
            generated_at_utc=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
            mode=self.config.mode,
            model_used=model_used,
            macro=macro,
            stocks=results,
            citations=citations.list_citations(),
            warnings=top_warnings,
        )
