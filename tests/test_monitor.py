"""Unit tests for the 15-minute US stock price alert monitor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from us_stock_agent.calendar_us import US_EASTERN, get_us_market_session
from us_stock_agent.monitor import (
    AlertConfig,
    AlertRule,
    LiveQuote,
    _parse_cnbc_quote,
    _parse_hhmm,
    _parse_yahoo_chart_quote,
    evaluate_alerts,
    format_alert_bark,
    format_price_digest,
    is_in_digest_window,
    load_alert_config,
)
from us_stock_agent.notifications.bark import normalize_bark_url as normalize_from_bark
from us_stock_agent.notifications.notifier import normalize_bark_url as normalize_from_notifier


def test_get_us_market_session_windows():
    # Regular trading day 2026-12-02 (Wednesday)
    pre = datetime(2026, 12, 2, 4, 30, tzinfo=US_EASTERN)
    reg = datetime(2026, 12, 2, 10, 0, tzinfo=US_EASTERN)
    post = datetime(2026, 12, 2, 17, 30, tzinfo=US_EASTERN)
    overnight = datetime(2026, 12, 2, 21, 0, tzinfo=US_EASTERN)
    early_am = datetime(2026, 12, 2, 3, 59, tzinfo=US_EASTERN)

    assert get_us_market_session(pre)[:3:2] == ("pre", True)
    assert get_us_market_session(reg)[:3:2] == ("regular", True)
    assert get_us_market_session(post)[:3:2] == ("post", True)
    assert get_us_market_session(overnight)[0] == "closed"
    assert get_us_market_session(overnight)[2] is False
    assert get_us_market_session(early_am)[2] is False

    # Weekend & NYSE Holiday (Thanksgiving 2026-11-26)
    sat = datetime(2026, 11, 28, 12, 0, tzinfo=US_EASTERN)
    tg = datetime(2026, 11, 26, 12, 0, tzinfo=US_EASTERN)
    assert get_us_market_session(sat)[2] is False
    code_tg, label_tg, active_tg = get_us_market_session(tg)
    assert code_tg == "closed"
    assert active_tg is False
    assert "Thanksgiving" in label_tg


def test_load_project_price_alerts_json():
    rules_path = Path(__file__).resolve().parent.parent / "price_alerts.json"
    cfg = load_alert_config(rules_path)
    assert cfg.cooldown_minutes == 240
    assert cfg.min_repeat_minutes == 30
    assert cfg.digest_enabled is True
    assert cfg.digest_start_minutes == 720
    assert cfg.digest_end_minutes == 1440
    by_ticker = {r.ticker: r for r in cfg.alerts}
    assert set(by_ticker.keys()) == {"NVDA", "CRM", "META", "AVGO", "CPNG"}
    assert by_ticker["NVDA"].condition == "above" and by_ticker["NVDA"].target == 190.0
    assert by_ticker["CRM"].condition == "above" and by_ticker["CRM"].target == 250.0
    assert by_ticker["META"].condition == "above" and by_ticker["META"].target == 770.0
    assert by_ticker["AVGO"].condition == "above" and by_ticker["AVGO"].target == 500.0
    assert by_ticker["CPNG"].condition == "above" and by_ticker["CPNG"].target == 18.0


def test_parse_yahoo_chart_quote_sessions():
    pre_start = int(datetime(2026, 12, 2, 4, 0, tzinfo=US_EASTERN).timestamp())
    reg_start = int(datetime(2026, 12, 2, 9, 30, tzinfo=US_EASTERN).timestamp())
    post_start = int(datetime(2026, 12, 2, 16, 0, tzinfo=US_EASTERN).timestamp())
    post_end = int(datetime(2026, 12, 2, 20, 0, tzinfo=US_EASTERN).timestamp())
    yday_close_ts = int(datetime(2026, 12, 1, 16, 0, tzinfo=US_EASTERN).timestamp())

    periods = {
        "pre": {"start": pre_start, "end": reg_start},
        "regular": {"start": reg_start, "end": post_start},
        "post": {"start": post_start, "end": post_end},
    }

    # Pre-market: reference close should be yesterday's regularMarketPrice (156.67)
    pre_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "shortName": "NVIDIA Corporation",
                        "regularMarketPrice": 156.67,
                        "regularMarketTime": yday_close_ts,
                        "chartPreviousClose": 152.55,
                        "fulldayPrice": 191.0,
                        "currentTradingPeriod": periods,
                    },
                    "timestamp": [pre_start + 60, pre_start + 120],
                    "indicators": {"quote": [{"close": [189.5, 191.25]}]},
                }
            ]
        }
    }
    q_pre = _parse_yahoo_chart_quote("NVDA", pre_payload)
    assert q_pre.session == "pre"
    assert q_pre.price == 191.25
    assert q_pre.reference_close == 156.67
    assert q_pre.change_pct == round((191.25 - 156.67) / 156.67 * 100.0, 2)

    # Regular session: reference close is chartPreviousClose (156.67)
    reg_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "shortName": "NVIDIA Corporation",
                        "regularMarketPrice": 192.0,
                        "regularMarketTime": reg_start + 3600,
                        "chartPreviousClose": 156.67,
                        "currentTradingPeriod": periods,
                    },
                    "timestamp": [reg_start + 3540, reg_start + 3600],
                    "indicators": {"quote": [{"close": [191.8, 192.0]}]},
                }
            ]
        }
    }
    q_reg = _parse_yahoo_chart_quote("NVDA", reg_payload)
    assert q_reg.session == "regular"
    assert q_reg.price == 192.0
    assert q_reg.reference_close == 156.67

    # Post-market: reference close is today's regular close (regularMarketPrice = 188.0 at 16:00)
    post_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "shortName": "NVIDIA Corporation",
                        "regularMarketPrice": 188.0,
                        "regularMarketTime": post_start,
                        "chartPreviousClose": 156.67,
                        "currentTradingPeriod": periods,
                    },
                    "timestamp": [post_start + 900, post_start + 1200],
                    "indicators": {"quote": [{"close": [190.5, None]}]},
                }
            ]
        }
    }
    q_post = _parse_yahoo_chart_quote("NVDA", post_payload)
    assert q_post.session == "post"
    assert q_post.price == 190.5
    assert q_post.reference_close == 188.0

    # Empty-bar fallback uses fulldayPrice / regularMarketPrice
    empty_bar_payload = {
        "chart": {
            "result": [
                {
                    "meta": {
                        "shortName": "Coupang, Inc.",
                        "regularMarketPrice": 18.2,
                        "regularMarketTime": reg_start + 60,
                        "chartPreviousClose": 17.5,
                        "fulldayPrice": 18.35,
                        "currentTradingPeriod": periods,
                    },
                    "timestamp": [],
                    "indicators": {"quote": [{"close": []}]},
                }
            ]
        }
    }
    q_fallback = _parse_yahoo_chart_quote("CPNG", empty_bar_payload)
    assert q_fallback.price == 18.35
    assert q_fallback.session == "regular"


def _quote(ticker: str, price: float, session: str = "regular") -> LiveQuote:
    return LiveQuote(
        ticker=ticker,
        name=ticker,
        price=price,
        reference_close=100.0,
        change_pct=2.5,
        session=session,
        quote_time_et="2026-12-02 10:00 EST",
    )


def test_evaluate_alerts_dedup_cooldown_and_rearm():
    rule = AlertRule(ticker="NVDA", name="Nvidia", condition="above", target=190.0)
    cfg = AlertConfig(alerts=[rule], cooldown_minutes=240, min_repeat_minutes=30)
    t0 = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)

    # 1. Below threshold initially -> no notification, no state change
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 185.0)}, {}, t0)
    assert not evals[0].should_notify
    assert changed is False
    assert state == {}

    # 2. First break above 190 -> notify and persist state
    t1 = t0 + timedelta(minutes=15)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 191.5)}, state, t1)
    assert evals[0].matched is True
    assert evals[0].should_notify is True
    assert changed is True
    assert state[rule.rule_id]["is_triggered"] is True

    # 3. Still above 190 after 30m (< 240m cooldown) -> suppress AND state_changed == False (zero git noise!)
    t2 = t1 + timedelta(minutes=30)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 192.0)}, state, t2)
    assert evals[0].matched is True
    assert evals[0].should_notify is False
    assert changed is False

    # 4. Still above 190 after 245m (>= 240m cooldown) -> re-notify
    t3 = t1 + timedelta(minutes=245)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 193.0)}, state, t3)
    assert evals[0].should_notify is True
    assert changed is True

    # 5. Drops below 190 -> re-arm (state_changed == True, is_triggered == False)
    t4 = t3 + timedelta(minutes=15)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 189.0)}, state, t4)
    assert evals[0].matched is False
    assert evals[0].should_notify is False
    assert changed is True
    assert state[rule.rule_id]["is_triggered"] is False

    # 6. Whipsaws back above 190 within 10m (< 30m min_repeat) -> suppressed anti-whipsaw
    t5 = t3 + timedelta(minutes=25)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 190.5)}, state, t5)
    assert evals[0].matched is True
    assert evals[0].should_notify is False
    assert changed is True
    assert state[rule.rule_id]["is_triggered"] is True

    # 7. Drops below 190, then breaks above again >= 30m after t3 -> notifies again
    t6 = t3 + timedelta(minutes=35)
    _, state, _ = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 189.5)}, state, t6)
    t7 = t3 + timedelta(minutes=45)
    evals, state, changed = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 190.8)}, state, t7)
    assert evals[0].should_notify is True
    assert changed is True


def test_format_alert_bark_and_normalize_compat():
    now_utc = datetime(2026, 12, 2, 15, 0, tzinfo=timezone.utc)
    cfg = AlertConfig(
        alerts=[
            AlertRule("NVDA", "Nvidia", "above", 190.0),
            AlertRule("CPNG", "Coupang", "above", 18.0),
        ]
    )
    evals, _, _ = evaluate_alerts(
        cfg,
        {"NVDA": _quote("NVDA", 191.2, "pre"), "CPNG": _quote("CPNG", 18.25, "regular")},
        {},
        now_utc,
    )

    # Single trigger formatting
    title_1, body_1, url_1 = format_alert_bark([evals[0]], "盘前 (Pre-Market)", now_utc)
    assert "NVDA" in title_1 and "$191.20" in title_1 and "> $190" in title_1
    assert "Nvidia" in body_1 and "盘前" in body_1
    assert url_1 == "https://finance.yahoo.com/quote/NVDA"

    # Multi-trigger formatting
    title_2, body_2, _ = format_alert_bark(evals, "盘中 (Regular)", now_utc)
    assert "2只" in title_2 and "NVDA/CPNG" in title_2
    assert "CPNG" in body_2 and "$18.25" in body_2

    # Test mode formatting when nothing triggered
    title_t, body_t, url_t = format_alert_bark([], "盘中 (Regular)", now_utc, test_mode=True, all_evals=evals)
    assert "测试推送" in title_t
    assert "NVDA" in body_t and "CPNG" in body_t
    assert url_t.startswith("https://")

    # Backward-compatible normalize_bark_url re-export
    assert normalize_from_bark("abc123") == "https://api.day.app/abc123"
    assert normalize_from_notifier("https://api.day.app/abc123/Hello") == "https://api.day.app/abc123"


def test_parse_cnbc_quote_pre_regular_post():
    now_utc = datetime(2026, 12, 2, 14, 20, tzinfo=timezone.utc)

    # 1. Pre-market with ExtendedMktQuote
    q_pre = _parse_cnbc_quote(
        {
            "symbol": "NVDA",
            "name": "NVIDIA Corporation",
            "curmktstatus": "PRE_MKT",
            "last": "156.42",
            "previous_day_closing": "156.42",
            "change_pct": "+2.54%",
            "last_time": "2026-12-01",
            "ExtendedMktQuote": {
                "type": "PRE_MKT",
                "last": "191.25",
                "change_pct": "+22.27%",
                "last_time": "2026-12-02T09:19:57.763-0500",
                "last_timedate": "9:19 AM EST",
            },
        },
        now_utc=now_utc,
    )
    assert q_pre.price == 191.25
    assert q_pre.session == "pre"
    assert q_pre.change_pct == 22.27
    assert q_pre.reference_close == 156.42
    assert q_pre.quote_time_et == "2026-12-02 09:19 EST"
    assert q_pre.source == "CNBC"

    # 2. Regular market
    q_reg = _parse_cnbc_quote(
        {
            "symbol": "CRM",
            "name": "Salesforce, Inc.",
            "curmktstatus": "REG_MKT",
            "last": "1,251.50",
            "previous_day_closing": "1,200.00",
            "change_pct": "+4.29%",
            "last_time": "2026-12-02T10:15:00-0500",
        },
        now_utc=now_utc,
    )
    assert q_reg.price == 1251.5
    assert q_reg.session == "regular"
    assert q_reg.reference_close == 1200.0
    assert q_reg.change_pct == 4.29

    # 3. Post-market with ExtendedMktQuote
    q_post = _parse_cnbc_quote(
        {
            "symbol": "META",
            "name": "Meta Platforms, Inc.",
            "curmktstatus": "POST_MKT",
            "last": "765.00",
            "previous_day_closing": "760.00",
            "ExtendedMktQuote": {
                "type": "POST_MKT",
                "last": "772.65",
                "last_time": "2026-12-02T16:30:00-0500",
            },
        },
        now_utc=now_utc,
    )
    assert q_post.price == 772.65
    assert q_post.session == "post"
    assert q_post.reference_close == 765.0
    assert q_post.change_pct == round((772.65 - 765.0) / 765.0 * 100.0, 2)

    # 4. Pre-market with empty ExtendedMktQuote falls back cleanly to `last`
    q_empty_ext = _parse_cnbc_quote(
        {
            "symbol": "CPNG",
            "name": "Coupang, Inc.",
            "curmktstatus": "PRE_MKT",
            "last": "18.15",
            "previous_day_closing": "18.00",
            "change_pct": "+0.83%",
            "last_timedate": "12/01/26 EST",
            "ExtendedMktQuote": {},
        },
        now_utc=now_utc,
    )
    assert q_empty_ext.price == 18.15
    assert q_empty_ext.session == "pre"
    assert q_empty_ext.change_pct == 0.83


def test_digest_window_and_format():
    cfg = AlertConfig(
        alerts=[AlertRule("NVDA", "Nvidia", "above", 190.0)],
        digest_enabled=True,
        digest_start_minutes=720,
        digest_end_minutes=1440,
    )

    assert is_in_digest_window(cfg, datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc)) is True
    assert is_in_digest_window(cfg, datetime(2026, 12, 2, 15, 47, tzinfo=timezone.utc)) is True
    assert is_in_digest_window(cfg, datetime(2026, 12, 2, 16, 2, tzinfo=timezone.utc)) is False
    assert is_in_digest_window(cfg, datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)) is False
    assert is_in_digest_window(cfg, datetime(2026, 11, 26, 14, 30, tzinfo=timezone.utc)) is False
    assert is_in_digest_window(cfg, datetime(2026, 11, 28, 14, 30, tzinfo=timezone.utc)) is False

    cfg_off = AlertConfig(
        alerts=[AlertRule("NVDA", "Nvidia", "above", 190.0)],
        digest_enabled=False,
        digest_start_minutes=720,
        digest_end_minutes=1440,
    )
    assert is_in_digest_window(cfg_off, datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc)) is False

    cfg_late = AlertConfig(
        alerts=[AlertRule("NVDA", "Nvidia", "above", 190.0)],
        digest_enabled=True,
        digest_start_minutes=21 * 60 + 30,
        digest_end_minutes=1440,
    )
    assert is_in_digest_window(cfg_late, datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)) is False
    assert is_in_digest_window(cfg_late, datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc)) is True

    assert _parse_hhmm("24:00", 0) == 1440
    assert _parse_hhmm("21:30", 0) == 1290
    assert _parse_hhmm("bad", 7) == 7

    now_utc = datetime(2026, 12, 2, 14, 30, tzinfo=timezone.utc)
    evals, _, _ = evaluate_alerts(cfg, {"NVDA": _quote("NVDA", 154.2, "regular")}, {}, now_utc)
    title, body, url = format_price_digest(evals, "盘中 (Regular)", now_utc)
    assert "美股15分钟快报" in title
    assert "NVDA" in body and "$154.20" in body
    assert url.startswith("https://")
