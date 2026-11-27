"""Deterministic trading discipline guardrails (cannot be bypassed by LLM)."""

from __future__ import annotations

from us_stock_agent.models import (
    ChecklistItem,
    DecisionDashboard,
    FundamentalSnapshot,
    MacroSnapshot,
    RiskVerdict,
    SniperLevels,
    TechnicalSnapshot,
)

RISK_ORDER = {"低": 0, "中": 1, "中高": 2, "高": 3}


def compute_baseline_sniper_levels(tech: TechnicalSnapshot) -> SniperLevels:
    """Compute mathematically grounded entry, support, stop-loss, and target prices."""
    close = tech.close
    atr = tech.atr14 if tech.atr14 and tech.atr14 > 0 else max(0.5, close * 0.025)
    ma20 = tech.ma20 or close * 0.97
    sup20 = tech.support_20d or close * 0.93
    res20 = tech.resistance_20d or close * 1.08

    # Ideal entry: pullback near MA20 or current close - 0.5*ATR, bounded below current close if extended
    anchor_high = min(close * 0.995, max(ma20 * 1.01, close - 0.35 * atr))
    if tech.bias_5d is not None and tech.bias_5d > 3.0:
        anchor_high = min(anchor_high, ma20 * 1.005)
    entry_high = round(max(sup20 * 1.005, anchor_high), 2)
    entry_low = round(max(sup20 * 0.995, entry_high - 0.8 * atr), 2)
    if entry_low > entry_high:
        entry_low = round(entry_high * 0.985, 2)

    secondary_support = round(min(entry_low * 0.98, tech.support_60d or sup20 * 0.97), 2)
    stop_loss = round(min(entry_low - 1.5 * atr, sup20 * 0.985), 2)
    if stop_loss >= entry_low:
        stop_loss = round(entry_low * 0.95, 2)

    target_price = round(max(res20, close + 2.5 * atr, entry_high * 1.08), 2)
    entry_mid = (entry_low + entry_high) / 2.0
    risk_per_share = max(0.01, entry_mid - stop_loss)
    reward_per_share = max(0.01, target_price - entry_mid)
    rr = round(reward_per_share / risk_per_share, 2)

    return SniperLevels(
        ideal_entry_low=entry_low,
        ideal_entry_high=entry_high,
        secondary_support=secondary_support,
        stop_loss=stop_loss,
        target_price=target_price,
        risk_reward_ratio=rr,
    )


def apply_guardrails(
    tech: TechnicalSnapshot,
    fundamental: FundamentalSnapshot,
    macro: MacroSnapshot,
    risk_verdict: RiskVerdict,
    dashboard: DecisionDashboard,
) -> tuple[RiskVerdict, DecisionDashboard]:
    """Apply non-negotiable quantitative risk & anti-chasing guardrails."""
    overrides = list(risk_verdict.guardrail_overrides)
    risk_alerts = list(dashboard.risk_alerts)
    checklist = list(dashboard.checklist)
    action = dashboard.action
    score = dashboard.score
    max_pos = risk_verdict.max_position_pct
    risk_level = risk_verdict.risk_level
    earnings_warn = risk_verdict.earnings_warning
    vix_warn = risk_verdict.vix_warning

    # 1. Anti-Chasing Rule: Bias5 > 5% or RSI14 > 75
    bias5 = tech.bias_5d
    rsi14 = tech.rsi14
    overheated_reasons: list[str] = []
    if bias5 is not None and bias5 > 5.0:
        overheated_reasons.append(f"5日乖离率达 {bias5:.2f}% (>5%)")
    if rsi14 is not None and rsi14 > 75.0:
        overheated_reasons.append(f"RSI(14) 达 {rsi14:.1f} (>75)")

    if overheated_reasons:
        reason_str = "、".join(overheated_reasons)
        if action in {"强烈买入", "买入"}:
            action = "观望"
            score = min(score, 68)
            msg = f"风控护栏降级：{reason_str}，严格执行不追高纪律，等待回踩均线支撑位。"
            overrides.append(msg)
            risk_alerts.insert(0, msg)
        else:
            msg = f"短线过热提示：{reason_str}，严禁盲目追涨。"
            if msg not in risk_alerts:
                risk_alerts.insert(0, msg)

        if not any("不追高" in c.name or "乖离率" in c.name for c in checklist):
            checklist.append(
                ChecklistItem(name="短线防追高检查", status="FAIL", detail=reason_str)
            )
    else:
        if not any("不追高" in c.name or "乖离率" in c.name for c in checklist):
            detail = (
                f"5日乖离率 {bias5:.2f}%, RSI14 {rsi14:.1f}"
                if bias5 is not None and rsi14 is not None
                else "短线未显著过热"
            )
            checklist.append(ChecklistItem(name="短线防追高检查", status="PASS", detail=detail))

    # 2. Earnings Proximity Rule: <= 7 days to earnings
    dte = fundamental.days_to_earnings
    if dte is not None and 0 <= dte <= 7:
        earnings_warn = True
        if RISK_ORDER.get(risk_level, 1) < RISK_ORDER["中高"]:
            risk_level = "中高"
        max_pos = min(max_pos, 5)
        e_msg = (
            f"财报窗口警报：距离下次财报仅剩 {dte} 天（{fundamental.next_earnings_date}），"
            f"单票仓位上限强制锁定 <= 5%，防跳空波动。"
        )
        overrides.append(e_msg)
        if e_msg not in risk_alerts:
            risk_alerts.insert(0, e_msg)
        checklist.append(
            ChecklistItem(
                name="财报事件窗口检查",
                status="WARN",
                detail=f"距财报 {dte} 天，仓位上限 5%",
            )
        )

    # 3. VIX Macro Stress Rule
    vix = macro.vix
    if vix is not None and vix >= 25.0:
        vix_warn = True
        cap = 5 if vix >= 30.0 else 10
        max_pos = min(max_pos, cap)
        if RISK_ORDER.get(risk_level, 1) < RISK_ORDER["中高"]:
            risk_level = "中高"
        v_msg = f"VIX 恐慌指数达 {vix:.2f} (>=25)，宏观高波动护栏将单票最大仓位限制为 {cap}%。"
        overrides.append(v_msg)
        if v_msg not in risk_alerts:
            risk_alerts.append(v_msg)
        checklist.append(
            ChecklistItem(name="VIX 宏观波动检查", status="WARN", detail=f"VIX={vix:.2f}")
        )

    # 4. Sniper Price Sanity Rule
    levels = dashboard.sniper_levels
    baseline = compute_baseline_sniper_levels(tech)
    invalid_levels = (
        levels.stop_loss <= 0
        or levels.ideal_entry_low <= 0
        or levels.ideal_entry_high <= 0
        or levels.target_price <= 0
        or not (
            levels.stop_loss
            < levels.ideal_entry_low
            <= levels.ideal_entry_high
            < levels.target_price
        )
    )
    if invalid_levels:
        levels = baseline
        overrides.append("狙击点位校验修正：已按支撑位与 ATR(14) 重算入场/止损/目标区间。")
    else:
        entry_mid = (levels.ideal_entry_low + levels.ideal_entry_high) / 2.0
        rr = round(
            max(0.01, levels.target_price - entry_mid)
            / max(0.01, entry_mid - levels.stop_loss),
            2,
        )
        levels = levels.model_copy(update={"risk_reward_ratio": rr})

    updated_risk = risk_verdict.model_copy(
        update={
            "risk_level": risk_level,
            "max_position_pct": max(0, min(100, max_pos)),
            "earnings_warning": earnings_warn,
            "vix_warning": vix_warn,
            "guardrail_overrides": overrides,
        }
    )
    updated_dash = dashboard.model_copy(
        update={
            "action": action,
            "score": max(0, min(100, score)),
            "sniper_levels": levels,
            "checklist": checklist,
            "risk_alerts": risk_alerts[:6],
        }
    )
    return updated_risk, updated_dash
