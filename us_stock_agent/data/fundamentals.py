"""Free fundamentals, earnings calendar, and SEC EDGAR public filings/XBRL provider."""

from __future__ import annotations

import json
import logging
import threading
import time
from datetime import date, datetime
from pathlib import Path
from typing import Any

import requests
import yfinance as yf

from us_stock_agent.data.sources import CitationRegistry, run_with_timeout
from us_stock_agent.models import FundamentalSnapshot, SecFilingItem

logger = logging.getLogger(__name__)

SEC_TICKERS_URL = "https://www.sec.gov/files/company_tickers.json"
SEC_SUBMISSIONS_URL = "https://data.sec.gov/submissions/CIK{cik}.json"
SEC_COMPANYFACTS_URL = "https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json"

_SEC_LOCK = threading.Lock()
_SEC_CIK_CACHE: dict[str, str] | None = None
_SEC_UNAVAILABLE = False


def _safe_num(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        return None if f != f else f
    except (TypeError, ValueError):
        return None


def _fmt_money(val: float) -> str:
    abs_v = abs(val)
    if abs_v >= 1e12:
        return f"${val / 1e12:.2f}T"
    if abs_v >= 1e9:
        return f"${val / 1e9:.2f}B"
    if abs_v >= 1e6:
        return f"${val / 1e6:.2f}M"
    return f"${val:,.0f}"


def _load_sec_cik_map(cache_dir: Path, sec_user_agent: str) -> dict[str, str]:
    """Load SEC ticker -> 10-digit zero-padded CIK mapping with lock and negative caching."""
    global _SEC_CIK_CACHE, _SEC_UNAVAILABLE

    with _SEC_LOCK:
        if _SEC_CIK_CACHE is not None:
            return _SEC_CIK_CACHE
        if _SEC_UNAVAILABLE:
            return {}

        cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file = cache_dir / "sec_tickers.json"

        if cache_file.exists():
            age_sec = time.time() - cache_file.stat().st_mtime
            if age_sec < 7 * 86400:
                try:
                    raw = json.loads(cache_file.read_text(encoding="utf-8"))
                    if isinstance(raw, dict) and raw:
                        _SEC_CIK_CACHE = raw
                        return raw
                except Exception:
                    pass

        try:
            resp = requests.get(
                SEC_TICKERS_URL,
                headers={
                    "User-Agent": sec_user_agent,
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip, deflate",
                },
                timeout=12,
            )
            resp.raise_for_status()
            payload = resp.json()
            mapping: dict[str, str] = {}
            for item in payload.values():
                ticker = str(item.get("ticker", "")).upper().strip()
                cik_num = item.get("cik_str")
                if ticker and cik_num is not None:
                    mapping[ticker] = str(cik_num).zfill(10)
            if mapping:
                cache_file.write_text(json.dumps(mapping), encoding="utf-8")
                _SEC_CIK_CACHE = mapping
            return mapping
        except Exception as exc:
            _SEC_UNAVAILABLE = True
            logger.warning(
                "SEC EDGAR CIK 映射不可用 (%s)，本次运行将跳过 SEC 公告并继续使用 Yahoo Finance 基本面数据。",
                exc,
            )
            return {}


def _fetch_sec_filings_and_xbrl(
    ticker: str,
    cache_dir: Path,
    sec_user_agent: str,
) -> tuple[str | None, str | None, list[SecFilingItem], dict[str, str]]:
    """Fetch recent 10-K/10-Q/8-K filings, official entity name, and XBRL metrics from SEC EDGAR."""
    cik_map = _load_sec_cik_map(cache_dir, sec_user_agent)
    # Handle class tickers like BRK-B -> BRK-B or BRK.B
    cik = cik_map.get(ticker.upper()) or cik_map.get(ticker.upper().replace("-", "."))
    if not cik:
        return None, None, [], {}

    headers = {"User-Agent": sec_user_agent, "Accept": "application/json"}
    entity_name: str | None = None
    filings: list[SecFilingItem] = []
    xbrl_highlights: dict[str, str] = {}

    try:
        sub_resp = requests.get(
            SEC_SUBMISSIONS_URL.format(cik=cik), headers=headers, timeout=10
        )
        sub_resp.raise_for_status()
        sub_data = sub_resp.json()
        raw_name = str(sub_data.get("name") or "").strip()
        if raw_name:
            entity_name = raw_name
        recent = sub_data.get("filings", {}).get("recent", {})
        forms = recent.get("form", [])
        filing_dates = recent.get("filingDate", [])
        report_dates = recent.get("reportDate", [])
        acc_nums = recent.get("accessionNumber", [])
        primary_docs = recent.get("primaryDocument", [])
        descs = recent.get("primaryDocDescription", [])

        cik_int = str(int(cik))
        for idx, form in enumerate(forms):
            if form not in {"10-K", "10-Q", "8-K"}:
                continue
            acc_raw = acc_nums[idx] if idx < len(acc_nums) else ""
            acc_nodash = acc_raw.replace("-", "")
            doc = primary_docs[idx] if idx < len(primary_docs) else ""
            doc_url = (
                f"https://www.sec.gov/Archives/edgar/data/{cik_int}/{acc_nodash}/{doc}"
                if acc_nodash and doc
                else None
            )
            filings.append(
                SecFilingItem(
                    form=form,
                    filing_date=filing_dates[idx] if idx < len(filing_dates) else "",
                    report_date=report_dates[idx] if idx < len(report_dates) and report_dates[idx] else None,
                    description=descs[idx] if idx < len(descs) and descs[idx] else None,
                    url=doc_url,
                )
            )
            if len(filings) >= 6:
                break
    except Exception as exc:
        logger.warning("SEC submissions lookup failed for %s (CIK %s): %s", ticker, cik, exc)

    try:
        facts_resp = requests.get(
            SEC_COMPANYFACTS_URL.format(cik=cik), headers=headers, timeout=15
        )
        facts_resp.raise_for_status()
        us_gaap = facts_resp.json().get("facts", {}).get("us-gaap", {})

        concept_candidates = {
            "SEC最新营收(Revenues)": [
                "RevenueFromContractWithCustomerExcludingAssessedTax",
                "Revenues",
                "SalesRevenueNet",
            ],
            "SEC最新净利润(NetIncome)": ["NetIncomeLoss"],
            "SEC现金及等价物(Cash)": ["CashAndCashEquivalentsAtCarryingValue"],
            "SEC长期债务(LongTermDebt)": ["LongTermDebtNoncurrent", "LongTermDebt"],
        }
        for label, tags in concept_candidates.items():
            for tag in tags:
                units = us_gaap.get(tag, {}).get("units", {}).get("USD", [])
                valid = [u for u in units if u.get("form") in {"10-K", "10-Q"} and u.get("val") is not None]
                if valid:
                    latest = max(valid, key=lambda x: (x.get("end", ""), x.get("filed", "")))
                    val = float(latest["val"])
                    period = latest.get("end", "")
                    form = latest.get("form", "")
                    xbrl_highlights[label] = f"{_fmt_money(val)} ({form}, 截止 {period})"
                    break
    except Exception as exc:
        logger.debug("SEC XBRL lookup skipped/failed for %s: %s", ticker, exc)

    return cik, entity_name, filings, xbrl_highlights


def _extract_earnings_info(yf_ticker: yf.Ticker) -> tuple[str | None, int | None, float | None]:
    """Extract next earnings date, days until earnings, and latest EPS surprise %."""
    next_date_str: str | None = None
    days_to_earn: int | None = None
    last_surprise: float | None = None
    today = date.today()

    try:
        cal = yf_ticker.calendar
        if isinstance(cal, dict) and cal.get("Earnings Date"):
            raw_dates = cal["Earnings Date"]
            first = raw_dates[0] if isinstance(raw_dates, list) and raw_dates else raw_dates
            if hasattr(first, "date"):
                d = first.date()
            else:
                d = datetime.strptime(str(first)[:10], "%Y-%m-%d").date()
            next_date_str = d.isoformat()
            days_to_earn = (d - today).days
    except Exception:
        pass

    try:
        ed = yf_ticker.earnings_dates
        if ed is not None and not ed.empty and "Surprise(%)" in ed.columns:
            reported = ed["Surprise(%)"].dropna()
            if not reported.empty:
                last_surprise = round(float(reported.iloc[0]), 2)
    except Exception:
        pass

    return next_date_str, days_to_earn, last_surprise


def fetch_fundamental_snapshot(
    ticker: str,
    current_price: float | None,
    citations: CitationRegistry,
    cache_dir: Path,
    sec_user_agent: str,
) -> FundamentalSnapshot:
    """Fetch Yahoo Finance fundamentals + SEC EDGAR filings & XBRL facts."""
    symbol = ticker.upper()
    yf_obj = yf.Ticker(symbol)

    info: dict[str, Any] = run_with_timeout(lambda: yf_obj.info or {}, timeout_sec=8.0, default={})

    quote_type = str(info.get("quoteType", "EQUITY")).upper()
    company_name = str(info.get("shortName") or info.get("longName") or "").strip()

    next_earn, days_to_earn, last_surprise = run_with_timeout(
        lambda: _extract_earnings_info(yf_obj),
        timeout_sec=6.0,
        default=(None, None, None),
    )

    target_mean = _safe_num(info.get("targetMeanPrice"))
    target_upside: float | None = None
    if target_mean and current_price and current_price > 0:
        target_upside = round((target_mean - current_price) / current_price * 100.0, 2)

    cids: list[str] = []
    cid_yf = citations.register(
        source="Yahoo Finance",
        title=f"{symbol} Valuation, Consensus & Financial Metrics",
        url=f"https://finance.yahoo.com/quote/{symbol}/key-statistics",
    )
    cids.append(cid_yf)

    cik: str | None = None
    sec_entity_name: str | None = None
    sec_filings: list[SecFilingItem] = []
    sec_xbrl: dict[str, str] = {}
    if quote_type != "ETF":
        cik, sec_entity_name, sec_filings, sec_xbrl = _fetch_sec_filings_and_xbrl(
            symbol, cache_dir=cache_dir, sec_user_agent=sec_user_agent
        )
        if cik:
            cid_sec = citations.register(
                source="SEC EDGAR",
                title=f"{symbol} Official Filings & XBRL Facts (CIK {cik})",
                url=f"https://www.sec.gov/edgar/browse/?CIK={cik}",
                date=sec_filings[0].filing_date if sec_filings else None,
            )
            cids.append(cid_sec)

    if not company_name:
        company_name = sec_entity_name or symbol

    return FundamentalSnapshot(
        ticker=symbol,
        company_name=company_name,
        quote_type=quote_type,
        sector=info.get("sector"),
        industry=info.get("industry"),
        market_cap=_safe_num(info.get("marketCap")),
        trailing_pe=_safe_num(info.get("trailingPE")),
        forward_pe=_safe_num(info.get("forwardPE")),
        peg_ratio=_safe_num(info.get("pegRatio")),
        price_to_sales=_safe_num(info.get("priceToSalesTrailing12Months")),
        price_to_book=_safe_num(info.get("priceToBook")),
        ev_to_ebitda=_safe_num(info.get("enterpriseToEbitda")),
        gross_margin=_safe_num(info.get("grossMargins")),
        operating_margin=_safe_num(info.get("operatingMargins")),
        profit_margin=_safe_num(info.get("profitMargins")),
        roe=_safe_num(info.get("returnOnEquity")),
        revenue_growth=_safe_num(info.get("revenueGrowth")),
        earnings_growth=_safe_num(info.get("earningsGrowth")),
        free_cash_flow=_safe_num(info.get("freeCashflow")),
        total_cash=_safe_num(info.get("totalCash")),
        total_debt=_safe_num(info.get("totalDebt")),
        debt_to_equity=_safe_num(info.get("debtToEquity")),
        dividend_yield=_safe_num(info.get("dividendYield")),
        target_mean_price=target_mean,
        target_high_price=_safe_num(info.get("targetHighPrice")),
        target_low_price=_safe_num(info.get("targetLowPrice")),
        target_upside_pct=target_upside,
        recommendation_key=info.get("recommendationKey"),
        analyst_count=int(info["numberOfAnalystOpinions"])
        if info.get("numberOfAnalystOpinions") is not None
        else None,
        short_percent_of_float=_safe_num(info.get("shortPercentOfFloat")),
        held_percent_institutions=_safe_num(info.get("heldPercentInstitutions")),
        next_earnings_date=next_earn,
        days_to_earnings=days_to_earn,
        last_eps_surprise_pct=last_surprise,
        sec_cik=cik,
        sec_recent_filings=sec_filings,
        sec_xbrl_highlights=sec_xbrl,
        citations_used=cids,
    )
