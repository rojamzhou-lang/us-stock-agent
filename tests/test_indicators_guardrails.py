"""Tests for technical indicators, deterministic guardrails, and Gemini JSON schema cleaning."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import numpy as np
import pandas as pd

from us_stock_agent.agents.guardrails import apply_guardrails, compute_baseline_sniper_levels
from us_stock_agent.agents.prompts import FinalSynthesisOutput
from us_stock_agent.data import fundamentals
from us_stock_agent.data.market_data import compute_technical_snapshot
from us_stock_agent.llm.client import GeminiLLMClient, clean_json_schema_for_gemini
from us_stock_agent.models import (
    DailyReport,
    DecisionDashboard,
    FundamentalSnapshot,
    MacroSnapshot,
    RiskVerdict,
    SniperLevels,
)
from us_stock_agent.notifications.notifier import _send_bark, normalize_bark_url


def _make_synthetic_ohlcv(days: int = 260, surge_end: bool = False) -> pd.DataFrame:
    dates = pd.bdate_range(end="2026-11-27", periods=days)
    base = np.linspace(100.0, 150.0, days)
    if surge_end:
        base[-3:] = [165.0, 175.0, 185.0]
    df = pd.DataFrame(
        {
            "Open": base * 0.995,
            "High": base * 1.015,
            "Low": base * 0.985,
            "Close": base,
            "Volume": np.full(days, 1_000_000),
        },
        index=dates,
    )
    return df


def test_compute_technical_snapshot_and_sniper_levels():
    df = _make_synthetic_ohlcv(260, surge_end=False)
    spy = _make_synthetic_ohlcv(260, surge_end=False)
    snap = compute_technical_snapshot("NVDA", df, spy_df=spy, citations_used=["S1"])

    assert snap.ticker == "NVDA"
    assert snap.close == 150.0
    assert snap.ma5 is not None and snap.ma20 is not None and snap.ma200 is not None
    assert snap.rsi14 is not None and 0.0 <= snap.rsi14 <= 100.0
    assert snap.beta_vs_spy is not None
    assert snap.max_drawdown_60d is not None and snap.max_drawdown_60d <= 0.0

    levels = compute_baseline_sniper_levels(snap)
    assert levels.stop_loss < levels.ideal_entry_low <= levels.ideal_entry_high < levels.target_price
    assert levels.risk_reward_ratio > 0


def test_guardrails_anti_chasing_earnings_and_vix():
    df = _make_synthetic_ohlcv(260, surge_end=True)
    tech = compute_technical_snapshot("TSLA", df, citations_used=["S1"])
    assert tech.bias_5d is not None and tech.bias_5d > 5.0

    fund = FundamentalSnapshot(
        ticker="TSLA",
        company_name="Tesla, Inc.",
        next_earnings_date="2026-12-01",
        days_to_earnings=4,
    )
    macro = MacroSnapshot(as_of_date="2026-11-27", vix=28.5, market_regime="高波动防御 (Risk-Off)")
    risk = RiskVerdict(risk_level="中", max_position_pct=15, rationale="initial")
    dash = DecisionDashboard(
        ticker="TSLA",
        company_name="Tesla, Inc.",
        action="强烈买入",
        score=85,
        confidence="高",
        trend_status="强势上升",
        one_line_conclusion="test",
        sniper_levels=SniperLevels(
            ideal_entry_low=170.0,
            ideal_entry_high=175.0,
            secondary_support=160.0,
            stop_loss=190.0,  # Intentionally invalid (> entry_low) to test repair
            target_price=210.0,
            risk_reward_ratio=1.0,
        ),
        advice_no_position="buy",
        advice_holding="hold",
    )

    new_risk, new_dash = apply_guardrails(tech, fund, macro, risk, dash)
    assert new_dash.action == "观望"
    assert new_dash.score <= 68
    assert new_risk.earnings_warning is True
    assert new_risk.vix_warning is True
    assert new_risk.max_position_pct <= 5
    assert new_risk.risk_level in {"中高", "高"}
    assert new_dash.sniper_levels.stop_loss < new_dash.sniper_levels.ideal_entry_low
    assert len(new_risk.guardrail_overrides) >= 3


def test_clean_json_schema_inlines_defs_and_removes_unsupported():
    cleaned = clean_json_schema_for_gemini(FinalSynthesisOutput)
    serialized = str(cleaned)
    assert "$defs" not in cleaned
    assert "$ref" not in serialized
    assert "minLength" not in serialized
    assert "uniqueItems" not in serialized
    assert "properties" in cleaned
    assert "dashboard" in cleaned["properties"]


def test_gemini_circuit_breaker_falls_over_from_503(monkeypatch):
    monkeypatch.setattr("us_stock_agent.llm.client.time.sleep", lambda *_args, **_kwargs: None)
    client = GeminiLLMClient(
        api_key="test-key",
        primary_model="gemini-4-hydrogen",
        fast_model="gemini-3.5-flash-lite",
        backup_model="gemini-3.1-flash-lite",
        min_interval_sec=0.0,
        circuit_breaker_threshold=1,
    )

    calls: list[str] = []

    def fake_create(**kwargs):
        model = kwargs["model"]
        calls.append(model)
        if model == "gemini-4-hydrogen":
            raise RuntimeError("Error code: 503 - service_unavailable")
        resp = MagicMock()
        resp.output_text = "healthy response"
        return resp

    client._client = MagicMock()
    client._client.interactions.create.side_effect = fake_create

    # First call: primary fails twice (attempt 1 + 1 retry), opens circuit, falls back to fast_model
    out1 = client.generate_text("sys", "hi", fast=False)
    assert out1 == "healthy response"
    assert calls == ["gemini-4-hydrogen", "gemini-4-hydrogen", "gemini-3.5-flash-lite"]

    # Second call: primary is circuit-broken, routes directly to fast_model
    out2 = client.generate_text("sys", "hi2", fast=False)
    assert out2 == "healthy response"
    assert calls == [
        "gemini-4-hydrogen",
        "gemini-4-hydrogen",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
    ]


def test_sec_cik_map_negative_caches_403(tmp_path: Path, monkeypatch):
    monkeypatch.setattr(fundamentals, "_SEC_CIK_CACHE", None)
    monkeypatch.setattr(fundamentals, "_SEC_UNAVAILABLE", False)

    http_calls = 0

    def fake_get(*_args, **_kwargs):
        nonlocal http_calls
        http_calls += 1
        raise RuntimeError("403 Client Error: Forbidden")

    monkeypatch.setattr(fundamentals.requests, "get", fake_get)

    assert fundamentals._load_sec_cik_map(tmp_path, "Agent/1.0") == {}
    assert fundamentals._load_sec_cik_map(tmp_path, "Agent/1.0") == {}
    assert http_calls == 1


def test_normalize_bark_url_and_send_bark(monkeypatch):
    assert normalize_bark_url("AbCdEf123456") == "https://api.day.app/AbCdEf123456"
    assert normalize_bark_url("https://api.day.app/AbCdEf123456/") == "https://api.day.app/AbCdEf123456"
    assert (
        normalize_bark_url("https://api.day.app/AbCdEf123456/这里改成你自己的推送内容")
        == "https://api.day.app/AbCdEf123456"
    )
    assert (
        normalize_bark_url("https://bark.example.com/MyKey/test")
        == "https://bark.example.com/MyKey"
    )

    captured: dict = {}

    def fake_post(url, json=None, timeout=15):
        captured["url"] = url
        captured["json"] = json
        resp = MagicMock()
        resp.raise_for_status.return_value = None
        return resp

    monkeypatch.setattr("us_stock_agent.notifications.notifier.requests.post", fake_post)
    report = DailyReport(
        run_date="2026-12-01",
        generated_at_utc="2026-12-01 21:37 UTC",
        mode="quick",
        model_used="gemini:gemini-4-hydrogen",
        macro=MacroSnapshot(as_of_date="2026-12-01", vix=18.5, market_regime="风险偏好上升 (Risk-On)"),
    )
    ok = _send_bark(
        "https://api.day.app/MyKey123/这里改成你自己的推送内容",
        report,
        web_url="https://rojamzhou-lang.github.io/us-stock-agent/",
    )
    assert ok is True
    assert captured["url"] == "https://api.day.app/MyKey123"
    assert captured["json"]["group"] == "USStockAgent"
    assert captured["json"]["url"] == "https://rojamzhou-lang.github.io/us-stock-agent/"
    assert "2026-12-01" in captured["json"]["title"]
