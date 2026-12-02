"""Lightweight 15-minute US stock extended-hours price alert monitor."""

from __future__ import annotations

import argparse
import copy
import json
import logging
import os
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

from us_stock_agent.calendar_us import US_EASTERN, get_us_market_session
from us_stock_agent.notifications.bark import send_bark_message

logger = logging.getLogger("us_stock_agent.monitor")

BEIJING_TZ = ZoneInfo("Asia/Shanghai")

_CONDITION_LABELS = {
    "above": "高于",
    "at_or_above": "不低于",
    "below": "低于",
    "at_or_below": "不高于",
}

_CONDITION_SYMBOLS = {
    "above": ">",
    "at_or_above": ">=",
    "below": "<",
    "at_or_below": "<=",
}

_SESSION_LABELS = {
    "pre": "盘前",
    "regular": "盘中",
    "post": "盘后",
    "closed": "休市",
}


@dataclass(frozen=True)
class AlertRule:
    """Single user-configured price threshold alert rule."""

    ticker: str
    name: str
    condition: str
    target: float
    enabled: bool = True
    note: str = ""

    def __post_init__(self) -> None:
        cond = self.condition.strip().lower()
        if cond not in _CONDITION_LABELS:
            raise ValueError(f"Unsupported alert condition: {self.condition}")
        object.__setattr__(self, "ticker", self.ticker.strip().upper())
        object.__setattr__(self, "condition", cond)
        object.__setattr__(self, "target", float(self.target))

    @property
    def rule_id(self) -> str:
        return f"{self.ticker}:{self.condition}:{self.target:g}"

    @property
    def condition_label_zh(self) -> str:
        return _CONDITION_LABELS[self.condition]

    @property
    def condition_symbol(self) -> str:
        return _CONDITION_SYMBOLS[self.condition]

    def matches(self, price: float) -> bool:
        if self.condition == "above":
            return price > self.target
        if self.condition == "at_or_above":
            return price >= self.target
        if self.condition == "below":
            return price < self.target
        if self.condition == "at_or_below":
            return price <= self.target
        raise ValueError(f"Unsupported alert condition: {self.condition}")


@dataclass
class AlertConfig:
    """Alert monitor rules and anti-spam timing settings."""

    alerts: list[AlertRule]
    cooldown_minutes: int = 240
    min_repeat_minutes: int = 30
    digest_enabled: bool = False
    digest_start_minutes: int = 720
    digest_end_minutes: int = 1440


def _parse_hhmm(raw: Any, default: int) -> int:
    """Parse 'HH:MM' (accepting '24:00' as 1440) into minutes since midnight."""
    if not isinstance(raw, str):
        return default
    parts = raw.strip().split(":")
    if len(parts) != 2:
        return default
    try:
        hour = int(parts[0])
        minute = int(parts[1])
    except ValueError:
        return default
    if hour == 24 and minute == 0:
        return 1440
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return default
    return max(0, min(1440, hour * 60 + minute))


@dataclass
class LiveQuote:
    """Normalized extended-hours live quote snapshot."""

    ticker: str
    name: str
    price: float
    reference_close: float | None
    change_pct: float | None
    session: str  # "pre" | "regular" | "post" | "closed"
    quote_time_et: str
    source: str = "Yahoo Finance"


@dataclass
class AlertEvaluation:
    """Evaluation outcome for a single alert rule."""

    rule: AlertRule
    quote: LiveQuote | None
    matched: bool
    should_notify: bool
    reason: str


def load_alert_config(rules_path: Path, env_override: str | None = None) -> AlertConfig:
    """Load alert configuration from JSON env override or rules file."""
    raw_text = env_override.strip() if env_override and env_override.strip() else ""
    if raw_text:
        data = json.loads(raw_text)
    else:
        data = json.loads(rules_path.read_text(encoding="utf-8"))

    rules: list[AlertRule] = []
    for item in data.get("alerts", []):
        rules.append(
            AlertRule(
                ticker=str(item["ticker"]),
                name=str(item.get("name") or item["ticker"]),
                condition=str(item.get("condition", "above")),
                target=float(item["target"]),
                enabled=bool(item.get("enabled", True)),
                note=str(item.get("note", "")),
            )
        )

    digest_raw = data.get("digest")
    digest_cfg = digest_raw if isinstance(digest_raw, dict) else {}

    return AlertConfig(
        alerts=rules,
        cooldown_minutes=max(0, int(data.get("cooldown_minutes", 240))),
        min_repeat_minutes=max(0, int(data.get("min_repeat_minutes", 30))),
        digest_enabled=bool(digest_cfg.get("enabled", False)),
        digest_start_minutes=_parse_hhmm(digest_cfg.get("start_beijing", "12:00"), 720),
        digest_end_minutes=_parse_hhmm(digest_cfg.get("end_beijing", "24:00"), 1440),
    )


def _to_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        num = float(val)
    except (TypeError, ValueError):
        return None
    if num != num:  # NaN check
        return None
    return num


def _to_int(val: Any) -> int | None:
    if val is None:
        return None
    try:
        return int(val)
    except (TypeError, ValueError):
        return None


def _classify_quote_session(
    quote_ts: int | None,
    trading_period: dict[str, Any],
    now_utc: datetime,
) -> str:
    if quote_ts is not None and trading_period:
        pre = trading_period.get("pre") or {}
        reg = trading_period.get("regular") or {}
        post = trading_period.get("post") or {}
        pre_s, pre_e = _to_int(pre.get("start")), _to_int(pre.get("end"))
        reg_s, reg_e = _to_int(reg.get("start")), _to_int(reg.get("end"))
        post_s, post_e = _to_int(post.get("start")), _to_int(post.get("end"))
        if pre_s is not None and pre_e is not None and pre_s <= quote_ts < pre_e:
            return "pre"
        if reg_s is not None and reg_e is not None and reg_s <= quote_ts <= reg_e:
            return "regular"
        if post_s is not None and post_e is not None and post_s <= quote_ts <= post_e:
            return "post"
    return get_us_market_session(now_utc)[0]


def _pick_reference_close(
    session: str,
    meta: dict[str, Any],
    trading_period: dict[str, Any],
) -> float | None:
    reg_price = _to_float(meta.get("regularMarketPrice"))
    reg_time = _to_int(meta.get("regularMarketTime"))
    prev_close = _to_float(meta.get("chartPreviousClose"))
    if prev_close is None:
        prev_close = _to_float(meta.get("previousClose"))

    pre_start = _to_int((trading_period.get("pre") or {}).get("start"))
    reg_start = _to_int((trading_period.get("regular") or {}).get("start"))

    if session == "pre":
        # During pre-market, Yahoo's regularMarketPrice holds yesterday's 16:00 close.
        if reg_price is not None and pre_start is not None and reg_time is not None and reg_time < pre_start:
            return reg_price
        return prev_close or reg_price

    if session == "post":
        # During after-hours, measure against today's 16:00 regular close when available.
        if reg_price is not None and reg_start is not None and reg_time is not None and reg_time >= reg_start:
            return reg_price
        return prev_close or reg_price

    return prev_close


def _parse_yahoo_chart_quote(
    ticker: str,
    payload: dict[str, Any],
    fallback_name: str = "",
    now_utc: datetime | None = None,
) -> LiveQuote:
    """Parse Yahoo Finance v8 chart JSON (with includePrePost=true) into LiveQuote."""
    ref_now = now_utc or datetime.now(timezone.utc)
    result = ((payload.get("chart") or {}).get("result") or [None])[0]
    if not result:
        raise ValueError(f"Empty Yahoo chart payload for {ticker}")

    meta = result.get("meta") or {}
    timestamps = result.get("timestamp") or []
    quote_block = ((result.get("indicators") or {}).get("quote") or [{}])[0]
    closes = quote_block.get("close") or []

    last_bar_ts: int | None = None
    last_bar_close: float | None = None
    for ts_val, close_val in zip(timestamps, closes):
        ts_i = _to_int(ts_val)
        c_f = _to_float(close_val)
        if ts_i is not None and c_f is not None:
            last_bar_ts = ts_i
            last_bar_close = c_f

    fullday_price = _to_float(meta.get("fulldayPrice"))
    regular_price = _to_float(meta.get("regularMarketPrice"))
    price = last_bar_close if last_bar_close is not None else (fullday_price if fullday_price is not None else regular_price)
    if price is None:
        raise ValueError(f"No valid price found in Yahoo chart payload for {ticker}")

    quote_ts = last_bar_ts if last_bar_close is not None else _to_int(meta.get("regularMarketTime"))
    trading_period = meta.get("currentTradingPeriod") or {}
    session = _classify_quote_session(quote_ts, trading_period, ref_now)
    ref_close = _pick_reference_close(session, meta, trading_period)

    change_pct: float | None = None
    if ref_close and ref_close > 0:
        change_pct = round((price - ref_close) / ref_close * 100.0, 2)

    if quote_ts is not None:
        quote_time_et = (
            datetime.fromtimestamp(quote_ts, tz=timezone.utc)
            .astimezone(US_EASTERN)
            .strftime("%Y-%m-%d %H:%M %Z")
        )
    else:
        quote_time_et = ref_now.astimezone(US_EASTERN).strftime("%Y-%m-%d %H:%M %Z")

    name = str(meta.get("shortName") or meta.get("longName") or fallback_name or ticker)
    return LiveQuote(
        ticker=ticker.upper(),
        name=name,
        price=round(price, 4),
        reference_close=round(ref_close, 4) if ref_close is not None else None,
        change_pct=change_pct,
        session=session,
        quote_time_et=quote_time_et,
    )


_DEFAULT_HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"}


def _parse_cnbc_number(val: Any) -> float | None:
    """Parse CNBC numeric strings like '1,234.56' or '-1.50%' into float."""
    if val is None:
        return None
    if isinstance(val, (int, float)):
        num = float(val)
        return None if num != num else num
    cleaned = str(val).strip().replace(",", "").replace("%", "").replace("+", "").strip()
    if not cleaned or cleaned in {"--", "N/A", "null"}:
        return None
    try:
        num = float(cleaned)
    except ValueError:
        return None
    return None if num != num else num


def _parse_cnbc_time_et(raw_time: Any, fallback_timedate: Any, ref_now: datetime) -> str:
    """Parse CNBC ISO timestamp into 'YYYY-MM-DD HH:MM TZ' in America/New_York."""
    if isinstance(raw_time, str) and "T" in raw_time:
        try:
            dt = datetime.fromisoformat(raw_time.strip())
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=US_EASTERN)
            return dt.astimezone(US_EASTERN).strftime("%Y-%m-%d %H:%M %Z")
        except ValueError:
            pass
    if isinstance(fallback_timedate, str) and fallback_timedate.strip():
        return fallback_timedate.strip()
    return ref_now.astimezone(US_EASTERN).strftime("%Y-%m-%d %H:%M %Z")


def _parse_cnbc_quote(
    item: dict[str, Any],
    fallback_name: str = "",
    now_utc: datetime | None = None,
) -> LiveQuote:
    """Parse a single CNBC FormattedQuote object (with ExtendedMktQuote) into LiveQuote."""
    ref_now = now_utc or datetime.now(timezone.utc)
    ticker = str(item.get("symbol") or "").strip().upper()
    if not ticker:
        raise ValueError("Missing symbol in CNBC quote item")

    cur_status = str(item.get("curmktstatus") or "").strip().upper()
    reg_last = _parse_cnbc_number(item.get("last"))
    prev_close = _parse_cnbc_number(item.get("previous_day_closing"))
    ext = item.get("ExtendedMktQuote") if isinstance(item.get("ExtendedMktQuote"), dict) else {}
    ext_last = _parse_cnbc_number(ext.get("last")) if ext else None

    if cur_status in {"PRE_MKT", "POST_MKT"} and ext_last is not None:
        ext_type = str(ext.get("type") or cur_status).strip().upper()
        session = "pre" if ext_type == "PRE_MKT" else "post"
        price = ext_last
        ref_close = reg_last if reg_last is not None else prev_close
        change_pct = _parse_cnbc_number(ext.get("change_pct"))
        if change_pct is None and ref_close and ref_close > 0:
            change_pct = round((price - ref_close) / ref_close * 100.0, 2)
        quote_time_et = _parse_cnbc_time_et(ext.get("last_time"), ext.get("last_timedate"), ref_now)
    else:
        if reg_last is None:
            raise ValueError(f"No valid price found in CNBC quote for {ticker}")
        price = reg_last
        session = "regular" if cur_status == "REG_MKT" else get_us_market_session(ref_now)[0]
        ref_close = prev_close
        change_pct = _parse_cnbc_number(item.get("change_pct"))
        if change_pct is None and ref_close and ref_close > 0:
            change_pct = round((price - ref_close) / ref_close * 100.0, 2)
        quote_time_et = _parse_cnbc_time_et(item.get("last_time"), item.get("last_timedate"), ref_now)

    name = str(item.get("name") or item.get("altName") or fallback_name or ticker)
    return LiveQuote(
        ticker=ticker,
        name=name,
        price=round(price, 4),
        reference_close=round(ref_close, 4) if ref_close is not None else None,
        change_pct=round(change_pct, 2) if change_pct is not None else None,
        session=session,
        quote_time_et=quote_time_et,
        source="CNBC",
    )


def fetch_cnbc_batch_quotes(ticker_names: dict[str, str]) -> dict[str, LiveQuote]:
    """Fetch extended-hours live quotes for multiple tickers in a single CNBC batch request."""
    if not ticker_names:
        return {}
    url = "https://quote.cnbc.com/quote-html-webservice/restQuote/symbolType/symbol"
    params = {
        "symbols": "|".join(ticker_names.keys()),
        "requestMethod": "itv",
        "noform": "1",
        "partnerId": "2",
        "fund": "1",
        "exthrs": "1",
        "output": "json",
        "events": "1",
    }
    resp = requests.get(url, params=params, headers=_DEFAULT_HEADERS, timeout=10)
    resp.raise_for_status()
    raw_quotes = (resp.json().get("FormattedQuoteResult") or {}).get("FormattedQuote") or []
    if isinstance(raw_quotes, dict):
        raw_quotes = [raw_quotes]

    quotes: dict[str, LiveQuote] = {}
    for item in raw_quotes:
        if not isinstance(item, dict):
            continue
        sym = str(item.get("symbol") or "").strip().upper()
        if sym not in ticker_names:
            continue
        code = _to_int(item.get("code"))
        if code is not None and code != 0:
            logger.debug("CNBC returned non-zero code %s for %s", code, sym)
            continue
        try:
            quotes[sym] = _parse_cnbc_quote(item, fallback_name=ticker_names[sym])
        except Exception as exc:
            logger.debug("CNBC quote parse failed for %s: %s", sym, exc)
    return quotes


def fetch_live_quote(ticker: str, fallback_name: str = "") -> LiveQuote:
    """Fetch latest extended-hours (pre/regular/post) quote from Yahoo v8 chart API."""
    symbol = ticker.strip().upper()
    params = {"range": "1d", "interval": "1m", "includePrePost": "true"}
    last_exc: Exception | None = None

    for host in ("query1.finance.yahoo.com", "query2.finance.yahoo.com"):
        url = f"https://{host}/v8/finance/chart/{symbol}"
        try:
            resp = requests.get(url, params=params, headers=_DEFAULT_HEADERS, timeout=10)
            resp.raise_for_status()
            return _parse_yahoo_chart_quote(symbol, resp.json(), fallback_name=fallback_name)
        except Exception as exc:
            last_exc = exc
            logger.debug("Quote fetch via %s failed for %s: %s", host, symbol, exc)

    raise RuntimeError(f"Failed to fetch quote for {symbol}: {last_exc}")


def fetch_quotes_for_rules(rules: list[AlertRule]) -> dict[str, LiveQuote]:
    """Fetch live extended-hours quotes via CNBC batch first, then sequential Yahoo fallback."""
    ticker_names: dict[str, str] = {}
    for r in rules:
        if r.enabled and r.ticker not in ticker_names:
            ticker_names[r.ticker] = r.name

    quotes: dict[str, LiveQuote] = {}
    if not ticker_names:
        return quotes

    try:
        quotes = fetch_cnbc_batch_quotes(ticker_names)
    except Exception as exc:
        logger.warning("CNBC batch quote fetch failed (%s), falling back to Yahoo v8.", exc)

    missing = [(sym, name) for sym, name in ticker_names.items() if sym not in quotes]
    for idx, (sym, name) in enumerate(missing):
        if idx > 0:
            time.sleep(0.6)
        try:
            quotes[sym] = fetch_live_quote(sym, name)
        except Exception as exc:
            logger.warning("Skipping %s quote fetch error: %s", sym, exc)

    return quotes


fetch_quotes_concurrent = fetch_quotes_for_rules


def _parse_iso_dt(raw: Any) -> datetime | None:
    if not raw or not isinstance(raw, str):
        return None
    try:
        dt = datetime.fromisoformat(raw)
        if dt.tzinfo is None:
            return dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except ValueError:
        return None


def evaluate_alerts(
    config: AlertConfig,
    quotes: dict[str, LiveQuote],
    state: dict[str, dict[str, Any]],
    now_utc: datetime,
) -> tuple[list[AlertEvaluation], dict[str, dict[str, Any]], bool]:
    """Evaluate enabled alert rules with cooldown and anti-whipsaw deduplication."""
    new_state: dict[str, dict[str, Any]] = copy.deepcopy(state) if state else {}
    evaluations: list[AlertEvaluation] = []
    state_changed = False
    ref_utc = now_utc.astimezone(timezone.utc) if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)

    for rule in config.alerts:
        if not rule.enabled:
            continue

        quote = quotes.get(rule.ticker)
        if quote is None:
            evaluations.append(
                AlertEvaluation(
                    rule=rule,
                    quote=None,
                    matched=False,
                    should_notify=False,
                    reason="行情获取失败",
                )
            )
            continue

        matched = rule.matches(quote.price)
        prev = new_state.get(rule.rule_id, {})
        was_triggered = bool(prev.get("is_triggered", False))
        last_dt = _parse_iso_dt(prev.get("last_triggered_at"))
        elapsed_min = ((ref_utc - last_dt).total_seconds() / 60.0) if last_dt else None

        if matched:
            if not was_triggered:
                if elapsed_min is None or elapsed_min >= config.min_repeat_minutes:
                    should_notify = True
                    reason = "首次突破/触发"
                else:
                    should_notify = False
                    reason = f"防抖抑制 (距上次推送 {elapsed_min:.0f}m < {config.min_repeat_minutes}m)"
            else:
                if config.cooldown_minutes > 0 and (elapsed_min is None or elapsed_min >= config.cooldown_minutes):
                    should_notify = True
                    reason = f"持续满足条件 (已过冷却 {config.cooldown_minutes}m)"
                else:
                    should_notify = False
                    rem = (
                        f"剩余 {max(0.0, config.cooldown_minutes - elapsed_min):.0f}m"
                        if config.cooldown_minutes > 0 and elapsed_min is not None
                        else "仅首次触发提醒"
                    )
                    reason = f"冷却中跳过重复推送 ({rem})"

            entry = dict(prev)
            entry["is_triggered"] = True
            if should_notify:
                entry["last_triggered_at"] = ref_utc.isoformat()
                entry["last_triggered_price"] = quote.price
            new_state[rule.rule_id] = entry

            if should_notify or not was_triggered:
                state_changed = True

            evaluations.append(
                AlertEvaluation(
                    rule=rule,
                    quote=quote,
                    matched=True,
                    should_notify=should_notify,
                    reason=reason,
                )
            )
        else:
            if was_triggered:
                entry = dict(prev)
                entry["is_triggered"] = False
                new_state[rule.rule_id] = entry
                state_changed = True
                reason = "价格已回落，重新布防"
            else:
                reason = "未触发"

            evaluations.append(
                AlertEvaluation(
                    rule=rule,
                    quote=quote,
                    matched=False,
                    should_notify=False,
                    reason=reason,
                )
            )

    return evaluations, new_state, state_changed


def _format_price(price: float) -> str:
    return f"${price:.2f}" if price >= 20 else f"${price:.3f}".rstrip("0").rstrip(".")


def format_alert_bark(
    triggered: list[AlertEvaluation],
    session_label: str,
    now_utc: datetime,
    *,
    test_mode: bool = False,
    all_evals: list[AlertEvaluation] | None = None,
) -> tuple[str, str, str]:
    """Build (title, body, click_url) for Bark iPhone alert notification."""
    ref_utc = now_utc.astimezone(timezone.utc) if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    bj_str = ref_utc.astimezone(BEIJING_TZ).strftime("%m-%d %H:%M")
    et_str = ref_utc.astimezone(US_EASTERN).strftime("%m-%d %H:%M %Z")

    if triggered:
        if len(triggered) == 1:
            ev = triggered[0]
            assert ev.quote is not None
            title = (
                f"🚨 盯盘触发: {ev.rule.ticker} {_format_price(ev.quote.price)} "
                f"({ev.rule.condition_symbol} ${ev.rule.target:g})"
            )
        else:
            tickers_str = "/".join(ev.rule.ticker for ev in triggered)
            title = f"🚨 盯盘触发 ({len(triggered)}只): {tickers_str}"

        lines = [f"时段: {session_label} | 北京 {bj_str} / 美东 {et_str}"]
        for ev in triggered:
            assert ev.quote is not None
            q = ev.quote
            chg = f" ({q.change_pct:+.2f}%)" if q.change_pct is not None else ""
            sess_zh = _SESSION_LABELS.get(q.session, q.session)
            lines.append(
                f"• {ev.rule.ticker} ({ev.rule.name}): {_format_price(q.price)}{chg} | "
                f"条件 {ev.rule.condition_label_zh} ${ev.rule.target:g} [{sess_zh}]"
            )
        click_url = f"https://finance.yahoo.com/quote/{triggered[0].rule.ticker}"
        return title, "\n".join(lines)[:1100], click_url

    if test_mode:
        title = "✅ 盯盘测试推送 (当前无触发)"
        lines = [f"时段: {session_label} | 北京 {bj_str} / 美东 {et_str}"]
        for ev in all_evals or []:
            if ev.quote is None:
                lines.append(f"• {ev.rule.ticker}: 获取失败 (目标 {ev.rule.condition_symbol} ${ev.rule.target:g})")
            else:
                q = ev.quote
                chg = f" {q.change_pct:+.2f}%" if q.change_pct is not None else ""
                gap_pct = (q.price - ev.rule.target) / ev.rule.target * 100.0
                lines.append(
                    f"• {ev.rule.ticker}: {_format_price(q.price)} ({chg.strip() or 'N/A'}) | "
                    f"目标 {ev.rule.condition_symbol}${ev.rule.target:g} ({gap_pct:+.1f}%)"
                )
        return title, "\n".join(lines)[:1100], "https://rojamzhou-lang.github.io/us-stock-agent/"

    return "", "", ""


def is_in_digest_window(config: AlertConfig, now_utc: datetime) -> bool:
    """Return True if 15-minute digest should be sent (trading day active session + Beijing window)."""
    if not config.digest_enabled:
        return False
    if not get_us_market_session(now_utc)[2]:
        return False
    ref_utc = now_utc.astimezone(timezone.utc) if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    bj = ref_utc.astimezone(BEIJING_TZ)
    minutes = bj.hour * 60 + bj.minute
    return config.digest_start_minutes <= minutes < config.digest_end_minutes


def format_price_digest(
    evals: list[AlertEvaluation],
    session_label: str,
    now_utc: datetime,
) -> tuple[str, str, str]:
    """Build (title, body, click_url) for 15-minute all-stock price digest push."""
    ref_utc = now_utc.astimezone(timezone.utc) if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    bj_dt = ref_utc.astimezone(BEIJING_TZ)
    et_dt = ref_utc.astimezone(US_EASTERN)
    short_session = session_label.split(" ")[0]
    title = f"📊 美股15分钟快报 {bj_dt.strftime('%H:%M')} ({short_session})"

    lines = [f"北京 {bj_dt.strftime('%m-%d %H:%M')} / 美东 {et_dt.strftime('%m-%d %H:%M %Z')}"]
    for ev in evals:
        if ev.quote is None:
            lines.append(f"{ev.rule.ticker}: 获取失败")
            continue
        q = ev.quote
        chg = f"{q.change_pct:+.2f}%" if q.change_pct is not None else "N/A"
        gap = (q.price - ev.rule.target) / ev.rule.target * 100.0
        suffix = " ✅已达标" if ev.matched else ""
        lines.append(
            f"{ev.rule.ticker} {_format_price(q.price)} ({chg}) | "
            f"目标{ev.rule.condition_symbol}{ev.rule.target:g} 差{gap:+.1f}%{suffix}"
        )

    return title, "\n".join(lines)[:1100], "https://rojamzhou-lang.github.io/us-stock-agent/"


def render_step_summary(
    evals: list[AlertEvaluation],
    session_label: str,
    now_utc: datetime,
) -> str:
    """Render concise Markdown table of live quote checks for logs and GitHub Step Summary."""
    ref_utc = now_utc.astimezone(timezone.utc) if now_utc.tzinfo else now_utc.replace(tzinfo=timezone.utc)
    bj_str = ref_utc.astimezone(BEIJING_TZ).strftime("%Y-%m-%d %H:%M")
    et_str = ref_utc.astimezone(US_EASTERN).strftime("%Y-%m-%d %H:%M %Z")

    lines = [
        f"### 🔔 美股盯盘巡检 · {session_label}",
        f"> 北京时间: `{bj_str}` | 美东时间: `{et_str}`",
        "",
        "| Ticker | 名称 | 现价 | 涨跌幅 | 监控条件 | 距目标 | 行情时段 | 状态 |",
        "| :--- | :--- | ---: | ---: | :---: | ---: | :---: | :--- |",
    ]
    for ev in evals:
        cond_str = f"{ev.rule.condition_label_zh} ${ev.rule.target:g}"
        if ev.quote is None:
            lines.append(f"| **{ev.rule.ticker}** | {ev.rule.name} | N/A | N/A | {cond_str} | N/A | - | ⚠️ {ev.reason} |")
            continue
        q = ev.quote
        chg_str = f"{q.change_pct:+.2f}%" if q.change_pct is not None else "N/A"
        gap_pct = (q.price - ev.rule.target) / ev.rule.target * 100.0
        sess_zh = _SESSION_LABELS.get(q.session, q.session)
        status = f"🚨 {ev.reason}" if ev.should_notify else (f"🔔 {ev.reason}" if ev.matched else f"👀 {ev.reason}")
        lines.append(
            f"| **{ev.rule.ticker}** | {ev.rule.name} | {_format_price(q.price)} | {chg_str} | "
            f"{cond_str} | {gap_pct:+.2f}% | {sess_zh} ({q.quote_time_et}) | {status} |"
        )
    return "\n".join(lines) + "\n"


def _gh_annotation(level: str, title: str, msg: str) -> None:
    """Emit public GitHub Actions notice/error annotation without leaking secrets."""
    if os.getenv("GITHUB_ACTIONS", "").lower() == "true":
        print(f"::{level} title={title}::{msg}", flush=True)


def write_step_summary(md: str) -> None:
    """Append markdown summary to $GITHUB_STEP_SUMMARY if set."""
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return
    try:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(md + "\n")
    except Exception as exc:
        logger.warning("Failed to write GITHUB_STEP_SUMMARY: %s", exc)


def load_state(state_path: Path) -> dict[str, dict[str, Any]]:
    """Load persisted rule trigger state from disk."""
    if not state_path.exists():
        return {}
    try:
        raw = json.loads(state_path.read_text(encoding="utf-8"))
        return raw if isinstance(raw, dict) else {}
    except Exception as exc:
        logger.warning("Could not parse state file %s: %s", state_path, exc)
        return {}


def save_state(state_path: Path, state: dict[str, dict[str, Any]]) -> None:
    """Persist rule trigger state deterministically to disk."""
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="monitor",
        description="15-minute US stock pre/regular/post-market price alert monitor with Bark push.",
    )
    parser.add_argument("--rules", type=str, default="price_alerts.json", help="Path to alert rules JSON")
    parser.add_argument("--state", type=str, default="data/price_alert_state.json", help="Path to state JSON")
    parser.add_argument("--force", action="store_true", help="Run check even outside US extended hours or on holidays")
    parser.add_argument("--test-notify", action="store_true", help="Send a Bark test summary even if no rule triggers")
    parser.add_argument("--dry-run", action="store_true", help="Do not send Bark notifications or modify state file")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    load_dotenv()

    now_utc = datetime.now(timezone.utc)
    _, session_label, is_active = get_us_market_session(now_utc)

    if not is_active and not args.force:
        msg = f"⏭️ 当前非美股盘前/盘中/盘后时段或休市（{session_label}），跳过本次盯盘检查。"
        logger.info(msg)
        write_step_summary(f"### {msg}\n")
        return 0

    rules_path = Path(args.rules)
    state_path = Path(args.state)
    config = load_alert_config(rules_path, env_override=os.getenv("PRICE_ALERTS_JSON"))
    if not any(r.enabled for r in config.alerts):
        logger.info("未配置启用的盯盘规则，结束运行。")
        return 0

    quotes = fetch_quotes_concurrent(config.alerts)
    prev_state = load_state(state_path)
    evaluations, new_state, state_changed = evaluate_alerts(config, quotes, prev_state, now_utc)

    summary_md = render_step_summary(evaluations, session_label, now_utc)
    print(summary_md)
    write_step_summary(summary_md)

    triggered = [ev for ev in evaluations if ev.should_notify and ev.quote is not None]
    bark_url = os.getenv("BARK_URL", "").strip()

    notify_failed = False
    if triggered:
        if args.dry_run:
            logger.info("[dry-run] 命中 %d 条规则，跳过 Bark 推送与状态写入。", len(triggered))
        else:
            title, body, click_url = format_alert_bark(triggered, session_label, now_utc)
            if not bark_url:
                logger.warning("触发盯盘告警但未配置 BARK_URL，无法发送推送。")
                _gh_annotation("error", "Bark Alert Push", "BARK_URL is empty in workflow env")
                notify_failed = True
            else:
                ok = send_bark_message(
                    bark_url,
                    title=title,
                    body=body,
                    group="USStockAlert",
                    sound="alarm",
                    url=click_url,
                    level="timeSensitive",
                )
                if ok:
                    _gh_annotation(
                        "notice",
                        "Bark Alert Push",
                        f"Delivered threshold alert for {len(triggered)} stock(s) (HTTP 200)",
                    )
                else:
                    logger.warning("Bark 推送失败，保留原状态以便下次 15 分钟巡检自动重试。")
                    _gh_annotation("error", "Bark Alert Push", "Bark HTTP request failed")
                    notify_failed = True

    digest_due = is_in_digest_window(config, now_utc)
    logger.info("15分钟快报窗口状态: %s", "激活（将发送快报）" if digest_due else "未激活（不发送快报）")
    if digest_due:
        if args.dry_run:
            logger.info("[dry-run] 跳过15分钟快报推送。")
        else:
            d_title, d_body, d_url = format_price_digest(evaluations, session_label, now_utc)
            if bark_url:
                ok = send_bark_message(
                    bark_url,
                    title=d_title,
                    body=d_body,
                    group="USStockDigest",
                    sound="bell",
                    url=d_url,
                )
                if ok:
                    _gh_annotation("notice", "Bark Digest Push", "Delivered 15m price digest to Bark (HTTP 200)")
                else:
                    logger.warning("15分钟快报 Bark 推送失败。")
                    _gh_annotation("error", "Bark Digest Push", "Bark HTTP request failed")
                    notify_failed = True
            else:
                logger.warning("处于15分钟快报窗口，但未配置 BARK_URL。")
                _gh_annotation("error", "Bark Digest Push", "BARK_URL is empty in workflow env")
                notify_failed = True
    elif args.test_notify and not triggered:
        if args.dry_run:
            logger.info("[dry-run] 跳过 --test-notify Bark 测试推送。")
        else:
            d_title, d_body, d_url = format_price_digest(evaluations, session_label, now_utc)
            if bark_url:
                ok = send_bark_message(
                    bark_url,
                    title=d_title,
                    body=d_body,
                    group="USStockDigest",
                    sound="bell",
                    url=d_url,
                )
                if ok:
                    _gh_annotation("notice", "Bark Manual Push", "Delivered live price snapshot to Bark (HTTP 200)")
                else:
                    logger.warning("手动快报 Bark 推送失败。")
                    _gh_annotation("error", "Bark Manual Push", "Bark HTTP request failed")
                    notify_failed = True
            else:
                logger.warning("--test-notify 已开启，但未配置 BARK_URL。")
                _gh_annotation("error", "Bark Manual Push", "BARK_URL is empty in workflow env")
                notify_failed = True

    if not args.dry_run and state_changed and not notify_failed:
        save_state(state_path, new_state)
        logger.info("已更新盯盘状态至 %s", state_path)

    if notify_failed and not args.dry_run:
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
