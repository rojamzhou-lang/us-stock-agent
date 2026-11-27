"""Deterministic quantitative and rule-based fallback engine (runs with zero LLM keys)."""

from __future__ import annotations

from us_stock_agent.agents.guardrails import apply_guardrails, compute_baseline_sniper_levels
from us_stock_agent.models import (
    AnalystReport,
    ChecklistItem,
    DebateArgument,
    DebateResult,
    DecisionDashboard,
    FundamentalSnapshot,
    MacroSnapshot,
    NewsSentimentSnapshot,
    PreviousDecisionMemory,
    RiskVerdict,
    StockAnalysisResult,
    TechnicalSnapshot,
)


def build_macro_brief_fallback(macro: MacroSnapshot) -> MacroSnapshot:
    """Populate a deterministic macro brief if LLM is disabled or unavailable."""
    spx = next((i for i in macro.indices if i.symbol == "^GSPC"), None)
    ndx = next((i for i in macro.indices if i.symbol == "^IXIC"), None)
    top_sec = macro.sectors[:2]
    bot_sec = macro.sectors[-2:] if len(macro.sectors) >= 2 else []

    parts: list[str] = []
    if spx and ndx:
        parts.append(
            f"美股大盘：{spx.name}收 {spx.close} ({spx.change_pct_1d:+.2f}%)，"
            f"{ndx.name}收 {ndx.close} ({ndx.change_pct_1d:+.2f}%)。"
        )
    if macro.vix is not None or macro.us10y_yield is not None:
        parts.append(
            f"波动与利率：VIX={macro.vix if macro.vix is not None else 'N/A'}，"
            f"10Y美债收益率={f'{macro.us10y_yield:.2f}%' if macro.us10y_yield is not None else 'N/A'}。"
        )
    if top_sec and bot_sec:
        lead = "、".join(f"{s.symbol}({s.change_pct_1d:+.2f}%)" for s in top_sec)
        lag = "、".join(f"{s.symbol}({s.change_pct_1d:+.2f}%)" for s in bot_sec)
        parts.append(f"板块轮动：领涨 {lead}；走弱 {lag}。")
    if macro.fred_fedfunds is not None or macro.fred_cpi_yoy is not None:
        parts.append(
            f"宏观基本面(FRED)：联邦基金利率={macro.fred_fedfunds or 'N/A'}%，"
            f"CPI同比={macro.fred_cpi_yoy or 'N/A'}%，失业率={macro.fred_unrate or 'N/A'}%。"
        )
    cit_str = "".join(f"[{c}]" for c in macro.citations_used[:3])
    parts.append(f"当前市场环境判定为「{macro.market_regime}」。{cit_str}")
    return macro.model_copy(update={"macro_brief": " ".join(parts)})


def _score_technical(t: TechnicalSnapshot) -> tuple[int, list[str], list[str]]:
    score = 50
    points: list[str] = []
    risks: list[str] = []
    cit = "".join(f"[{c}]" for c in t.citations_used) or ""

    if t.ma20 and t.close > t.ma20:
        score += 10
        points.append(f"收盘价 ${t.close:.2f} 站稳 20 日均线 ${t.ma20:.2f} 上方{cit}")
    elif t.ma20:
        score -= 8
        risks.append(f"股价位于 20 日均线 ${t.ma20:.2f} 下方，短期承压{cit}")

    if t.ma50 and t.ma200:
        if t.close > t.ma50 > t.ma200:
            score += 12
            points.append(f"中期多头格局清晰：股价 > MA50(${t.ma50:.2f}) > MA200(${t.ma200:.2f}){cit}")
        elif t.close < t.ma50 < t.ma200:
            score -= 12
            risks.append(f"中长期处于空头压制（MA50 < MA200）{cit}")

    if t.macd_hist is not None:
        if t.macd_hist > 0:
            score += 6
            points.append(f"MACD 柱状图为正 ({t.macd_hist:.3f})，动能偏强{cit}")
        else:
            score -= 5
            risks.append(f"MACD 柱状图为负 ({t.macd_hist:.3f})，短线动能偏弱{cit}")

    if t.rsi14 is not None:
        if 45 <= t.rsi14 <= 68:
            score += 6
            points.append(f"RSI(14)={t.rsi14:.1f} 处于健康偏强区间{cit}")
        elif t.rsi14 > 75:
            score -= 4
            risks.append(f"RSI(14)={t.rsi14:.1f} 处于超买区间，警惕短线回撤{cit}")
        elif t.rsi14 < 30:
            score += 4
            points.append(f"RSI(14)={t.rsi14:.1f} 进入超卖区，存在技术反抽窗口{cit}")

    if t.rel_strength_20d_vs_spy is not None:
        if t.rel_strength_20d_vs_spy > 2.0:
            score += 6
            points.append(f"近20日跑赢标普500 {t.rel_strength_20d_vs_spy:+.2f}%{cit}")
        elif t.rel_strength_20d_vs_spy < -3.0:
            score -= 6
            risks.append(f"近20日跑输标普500 {t.rel_strength_20d_vs_spy:+.2f}%{cit}")

    if t.bias_5d is not None and t.bias_5d > 5.0:
        risks.append(f"5日乖离率达 {t.bias_5d:.2f}%，短线偏离均线较远，不宜追高{cit}")

    if not points:
        points.append(f"当前趋势状态：{t.trend_label}，均线结构：{t.ma_alignment}{cit}")
    if not risks:
        risks.append(f"60日最大回撤 {t.max_drawdown_60d or 'N/A'}%，关注 20 日支撑位 ${t.support_20d or 'N/A'}{cit}")

    return max(10, min(95, score)), points[:4], risks[:3]


def _score_fundamental(f: FundamentalSnapshot) -> tuple[int, list[str], list[str]]:
    score = 52
    points: list[str] = []
    risks: list[str] = []
    cit = "".join(f"[{c}]" for c in f.citations_used) or ""

    if f.quote_type == "ETF":
        points.append(f"{f.company_name} 为 ETF 工具，重点关注板块轮动与趋势动量{cit}")
        risks.append("ETF 无单一公司财报/SEC 10-K 指标，受底层一篮子成分股波动影响")
        return 58, points, risks

    if f.revenue_growth is not None:
        if f.revenue_growth >= 0.15:
            score += 12
            points.append(f"营收同比增速 {f.revenue_growth * 100:.1f}%，成长动能突出{cit}")
        elif f.revenue_growth < 0:
            score -= 10
            risks.append(f"营收同比负增长 ({f.revenue_growth * 100:.1f}%){cit}")

    if f.profit_margin is not None:
        if f.profit_margin >= 0.15:
            score += 8
            points.append(f"净利润率 {f.profit_margin * 100:.1f}%，盈利能力强{cit}")
        elif f.profit_margin < 0:
            score -= 10
            risks.append(f"当前净利率为负 ({f.profit_margin * 100:.1f}%)，关注盈利拐点{cit}")

    if f.roe is not None and f.roe >= 0.18:
        score += 6
        points.append(f"ROE 达 {f.roe * 100:.1f}%，资本回报优异{cit}")

    if f.forward_pe is not None:
        if f.forward_pe <= 22:
            score += 6
            points.append(f"前瞻市盈率 Forward P/E {f.forward_pe:.1f}x，估值相对克制{cit}")
        elif f.forward_pe >= 45:
            score -= 6
            risks.append(f"Forward P/E 达 {f.forward_pe:.1f}x，高估值对业绩兑现要求苛刻{cit}")

    if f.target_upside_pct is not None:
        if f.target_upside_pct >= 12:
            score += 6
            points.append(
                f"华尔街一致性目标均价 ${f.target_mean_price:.2f}（潜在空间 {f.target_upside_pct:+.1f}%）{cit}"
            )
        elif f.target_upside_pct < -5:
            score -= 5
            risks.append(
                f"当前股价已高于一致性目标均价 ${f.target_mean_price:.2f}（空间 {f.target_upside_pct:+.1f}%）{cit}"
            )

    if f.sec_xbrl_highlights:
        first_k, first_v = next(iter(f.sec_xbrl_highlights.items()))
        points.append(f"SEC EDGAR XBRL核验：{first_k} = {first_v}{cit}")

    if f.days_to_earnings is not None and 0 <= f.days_to_earnings <= 14:
        risks.append(f"距下次财报 {f.days_to_earnings} 天（{f.next_earnings_date}），留意业绩不确定性{cit}")

    if not points:
        points.append(f"市值/行业定位清晰，已抓取最新财务与 SEC 披露数据{cit}")
    if not risks:
        risks.append(f"关注估值倍数变化及行业竞争格局演绎{cit}")

    return max(10, min(95, score)), points[:4], risks[:3]


def _score_sentiment(n: NewsSentimentSnapshot, t: TechnicalSnapshot) -> tuple[int, list[str], list[str]]:
    base = 50 + int(n.sentiment_score * 25)
    points: list[str] = []
    risks: list[str] = []

    pos_news = [item for item in n.news_items if item.sentiment_hint == "positive"]
    neg_news = [item for item in n.news_items if item.sentiment_hint == "negative"]

    for item in pos_news[:2]:
        tag = f"[{item.citation_id}]" if item.citation_id else ""
        points.append(f"利好消息：{item.title} ({item.publisher}){tag}")
    for item in neg_news[:2]:
        tag = f"[{item.citation_id}]" if item.citation_id else ""
        risks.append(f"负面/风险消息：{item.title} ({item.publisher}){tag}")

    if t.options_put_call_ratio is not None:
        if t.options_put_call_ratio < 0.7:
            base += 5
            points.append(f"近月期权 Put/Call 成交量比 {t.options_put_call_ratio:.2f}，期权交易偏向看多")
        elif t.options_put_call_ratio > 1.2:
            base -= 5
            risks.append(f"近月期权 Put/Call 成交量比 {t.options_put_call_ratio:.2f}，对冲/看空情绪偏浓")

    if not points:
        points.append(f"新闻与社交情绪整体呈「{n.sentiment_label}」（情绪分 {n.sentiment_score:+.2f}）")
    if not risks:
        risks.append(f"舆情面暂无极端利空冲击，{n.social_summary}")

    return max(10, min(95, base)), points[:4], risks[:3]


def build_stock_fallback(
    ticker: str,
    tech: TechnicalSnapshot,
    fundamental: FundamentalSnapshot,
    news_sent: NewsSentimentSnapshot,
    macro: MacroSnapshot,
    prev_memory: PreviousDecisionMemory | None,
    engine_label: str = "quant-fallback",
    warnings: list[str] | None = None,
) -> StockAnalysisResult:
    """Generate a complete TradingAgents + daily_stock_analysis result deterministically."""
    tech_score, tech_pts, tech_risks = _score_technical(tech)
    fund_score, fund_pts, fund_risks = _score_fundamental(fundamental)
    sent_score, sent_pts, sent_risks = _score_sentiment(news_sent, tech)

    tech_report = AnalystReport(
        role="技术与量化分析师 (Technical & Quant)",
        stance="看多" if tech_score >= 60 else ("看空" if tech_score <= 42 else "中性"),
        score=tech_score,
        summary=f"{ticker} 当前收报 ${tech.close:.2f} ({tech.change_pct_1d:+.2f}%)，处于「{tech.trend_label}」状态，{tech.ma_alignment}。",
        key_points=tech_pts,
        risks=tech_risks,
        citations_used=tech.citations_used,
    )
    fund_report = AnalystReport(
        role="基本面与SEC文件分析师 (Fundamentals & SEC)",
        stance="看多" if fund_score >= 60 else ("看空" if fund_score <= 42 else "中性"),
        score=fund_score,
        summary=f"{fundamental.company_name} 基本面与估值综合评分 {fund_score}/100，前瞻PE {fundamental.forward_pe or 'N/A'}，目标价空间 {fundamental.target_upside_pct or 'N/A'}%。",
        key_points=fund_pts,
        risks=fund_risks,
        citations_used=fundamental.citations_used,
    )
    sent_report = AnalystReport(
        role="新闻与舆情分析师 (News & Sentiment)",
        stance="看多" if sent_score >= 60 else ("看空" if sent_score <= 42 else "中性"),
        score=sent_score,
        summary=f"聚合 {len(news_sent.news_items)} 条最新新闻/8-K公告，整体舆情「{news_sent.sentiment_label}」({news_sent.sentiment_score:+.2f})。",
        key_points=sent_pts,
        risks=sent_risks,
        citations_used=news_sent.citations_used[:5],
    )

    bull = DebateArgument(
        side="多头(Bull)",
        thesis=f"{ticker} 具备「{tech.trend_label}」结构与基本面/事件支撑，若回踩理想买点区间具备博弈赔率。",
        key_arguments=(tech_pts[:2] + fund_pts[:2] + sent_pts[:1])[:4],
        rebuttals=["短期波动或估值争论可通过分批建仓与严格止损位控制下行风险。"],
        citations_used=(tech.citations_used + fundamental.citations_used)[:4],
    )
    bear = DebateArgument(
        side="空头(Bear)",
        thesis=f"需警惕 {ticker} 的潜在回撤、估值兑现压力及宏观利率/VIX波动带来的估值压缩风险。",
        key_arguments=(tech_risks[:2] + fund_risks[:2] + sent_risks[:1])[:4],
        rebuttals=["若未能放量突破前高压力位或跌破 20 日均线，多头逻辑将被削弱。"],
        citations_used=(tech.citations_used + news_sent.citations_used[:2])[:4],
    )

    composite = int(round(0.42 * tech_score + 0.38 * fund_score + 0.20 * sent_score))
    if "Risk-Off" in macro.market_regime:
        composite = max(10, composite - 4)

    winner = "多头占优" if composite >= 60 else ("空头占优" if composite <= 45 else "势均力敌")
    debate = DebateResult(
        bull=bull,
        bear=bear,
        synthesis=f"综合技术({tech_score})、基本面({fund_score})与舆情({sent_score})，当前多空博弈结论为「{winner}」，总评分 {composite}/100。",
        winner=winner,
    )

    if composite >= 78:
        action = "强烈买入"
        max_pos = 15
        confidence = "高"
    elif composite >= 63:
        action = "买入"
        max_pos = 12
        confidence = "中"
    elif composite >= 45:
        action = "观望"
        max_pos = 8
        confidence = "中"
    elif composite >= 32:
        action = "减仓"
        max_pos = 5
        confidence = "中"
    else:
        action = "卖出"
        max_pos = 0
        confidence = "高"

    vol_60 = tech.annualized_vol_60d or 30.0
    if vol_60 >= 50:
        risk_level = "高"
        max_pos = min(max_pos, 8)
    elif vol_60 >= 35:
        risk_level = "中高"
    elif vol_60 >= 22:
        risk_level = "中"
    else:
        risk_level = "低"

    levels = compute_baseline_sniper_levels(tech)
    checklist = [
        ChecklistItem(
            name="趋势与均线结构",
            status="PASS" if (tech.ma20 and tech.close > tech.ma20) else "WARN",
            detail=f"{tech.trend_label} ({tech.ma_alignment})",
        ),
        ChecklistItem(
            name="量能配合度",
            status="PASS" if (tech.volume_ratio and tech.volume_ratio >= 0.9) else "WARN",
            detail=f"量比 {tech.volume_ratio:.2f}" if tech.volume_ratio else "量能数据平稳",
        ),
        ChecklistItem(
            name="盈亏比评估",
            status="PASS" if levels.risk_reward_ratio >= 1.5 else "WARN",
            detail=f"预期盈亏比 {levels.risk_reward_ratio:.2f}:1",
        ),
    ]

    all_cits = list(
        dict.fromkeys(
            tech.citations_used + fundamental.citations_used + news_sent.citations_used[:4] + macro.citations_used
        )
    )
    risk_verdict = RiskVerdict(
        risk_level=risk_level,  # type: ignore[arg-type]
        max_position_pct=max_pos,
        rationale=f"60日年化波动率 {vol_60:.1f}%，Beta={tech.beta_vs_spy or 'N/A'}，宏观状态「{macro.market_regime}」。",
    )

    one_line = (
        f"{ticker} 综合评分 {composite}/100（{action}），处于{tech.trend_label}，"
        f"理想关注区间 ${levels.ideal_entry_low:.2f}-${levels.ideal_entry_high:.2f}，止损 ${levels.stop_loss:.2f}。"
    )
    dashboard = DecisionDashboard(
        ticker=ticker,
        company_name=fundamental.company_name,
        action=action,  # type: ignore[arg-type]
        score=composite,
        confidence=confidence,  # type: ignore[arg-type]
        trend_status=tech.trend_label,
        one_line_conclusion=one_line,
        sniper_levels=levels,
        checklist=checklist,
        catalysts=(fund_pts[:2] + sent_pts[:2])[:4],
        risk_alerts=(tech_risks[:2] + fund_risks[:2])[:4],
        advice_no_position=(
            f"耐心等待回踩 ${levels.ideal_entry_low:.2f}-${levels.ideal_entry_high:.2f} 区间企稳再分批介入，止损设于 ${levels.stop_loss:.2f}。"
            if action in {"强烈买入", "买入", "观望"}
            else "当前右侧风险大于收益，空仓建议继续观望，等待趋势修复。"
        ),
        advice_holding=(
            f"持仓可沿 MA20(${tech.ma20 or levels.ideal_entry_low:.2f}) 或止损位 ${levels.stop_loss:.2f} 保护利润，目标看 ${levels.target_price:.2f}。"
            if action in {"强烈买入", "买入", "观望"}
            else f"建议逢反弹减仓控制回撤，严格以 ${levels.stop_loss:.2f} 作为防守线。"
        ),
        citations_used=all_cits,
    )

    final_risk, final_dash = apply_guardrails(tech, fundamental, macro, risk_verdict, dashboard)

    return StockAnalysisResult(
        ticker=ticker,
        company_name=fundamental.company_name,
        technical=tech,
        fundamental=fundamental,
        news_sentiment=news_sent,
        previous_memory=prev_memory,
        analyst_reports=[tech_report, fund_report, sent_report],
        debate=debate,
        risk_verdict=final_risk,
        dashboard=final_dash,
        engine_used=engine_label,
        warnings=warnings or [],
    )
