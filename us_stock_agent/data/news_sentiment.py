"""Free news and social sentiment aggregator (yfinance, Google News RSS, SEC 8-K, Reddit/StockTwits)."""

from __future__ import annotations

import logging
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus

import requests
import yfinance as yf

from us_stock_agent.data.sources import CitationRegistry, run_with_timeout
from us_stock_agent.models import NewsItem, NewsSentimentSnapshot, SecFilingItem

logger = logging.getLogger(__name__)

POSITIVE_WORDS = {
    "beat", "beats", "surge", "surges", "rally", "rallies", "upgrade", "upgraded",
    "outperform", "record", "growth", "bullish", "strong", "profit", "breakthrough",
    "partnership", "raise", "raised", "boost", "soar", "soars", "buyback", "ai",
}
NEGATIVE_WORDS = {
    "miss", "misses", "drop", "drops", "plunge", "plunges", "downgrade", "downgraded",
    "underperform", "lawsuit", "probe", "investigation", "cut", "cuts", "warning",
    "bearish", "weak", "loss", "delay", "recall", "tariff", "antitrust", "slump",
}


def _score_headline(title: str) -> str:
    tokens = set(title.lower().replace(",", " ").replace(".", " ").split())
    pos = len(tokens & POSITIVE_WORDS)
    neg = len(tokens & NEGATIVE_WORDS)
    if pos > neg:
        return "positive"
    if neg > pos:
        return "negative"
    return "neutral"


def _fetch_yfinance_news(ticker: str, limit: int = 8) -> list[NewsItem]:
    items: list[NewsItem] = []
    try:
        raw_news = yf.Ticker(ticker).news or []
        for entry in raw_news[:limit]:
            # Support both yfinance >=0.2.50 nested 'content' schema and flat schema
            content = entry.get("content") if isinstance(entry.get("content"), dict) else entry
            title = str(content.get("title") or "").strip()
            if not title:
                continue
            provider = content.get("provider")
            publisher = (
                provider.get("displayName")
                if isinstance(provider, dict)
                else content.get("publisher") or "Yahoo Finance"
            )
            canonical = content.get("canonicalUrl")
            url = (
                canonical.get("url")
                if isinstance(canonical, dict)
                else content.get("link") or content.get("url")
            )
            pub_date = content.get("pubDate") or content.get("providerPublishTime")
            pub_str = str(pub_date)[:16] if pub_date else None
            items.append(
                NewsItem(
                    title=title,
                    publisher=str(publisher),
                    published_at=pub_str,
                    url=str(url) if url else None,
                    source_type="yfinance_news",
                    sentiment_hint=_score_headline(title),  # type: ignore[arg-type]
                )
            )
    except Exception as exc:
        logger.debug("yfinance news failed for %s: %s", ticker, exc)
    return items


def _fetch_google_news_rss(ticker: str, company_name: str, limit: int = 8) -> list[NewsItem]:
    items: list[NewsItem] = []
    short_name = company_name.split(",")[0].split(" Inc")[0].split(" Corp")[0].strip()
    query = f"{ticker} stock OR \"{short_name}\"" if short_name and short_name != ticker else f"{ticker} stock"
    rss_url = f"https://news.google.com/rss/search?q={quote_plus(query)}&hl=en-US&gl=US&ceid=US:en"
    try:
        resp = requests.get(
            rss_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; USStockDailyAgent/1.0)"},
            timeout=10,
        )
        resp.raise_for_status()
        root = ET.fromstring(resp.text)
        for item_el in root.findall("./channel/item")[:limit]:
            title = (item_el.findtext("title") or "").strip()
            link = (item_el.findtext("link") or "").strip() or None
            pub_raw = (item_el.findtext("pubDate") or "").strip()
            source_el = item_el.find("source")
            publisher = (source_el.text or "Google News").strip() if source_el is not None else "Google News"
            pub_str: str | None = None
            if pub_raw:
                try:
                    pub_str = parsedate_to_datetime(pub_raw).strftime("%Y-%m-%d %H:%M")
                except Exception:
                    pub_str = pub_raw[:16]
            if title:
                items.append(
                    NewsItem(
                        title=title,
                        publisher=publisher,
                        published_at=pub_str,
                        url=link,
                        source_type="google_news_rss",
                        sentiment_hint=_score_headline(title),  # type: ignore[arg-type]
                    )
                )
    except Exception as exc:
        logger.debug("Google News RSS failed for %s: %s", ticker, exc)
    return items


def _fetch_social_sentiment_best_effort(ticker: str) -> tuple[int, int, int, str]:
    """Best-effort public Reddit & StockTwits sentiment without API keys."""
    mentions = 0
    pos = 0
    neg = 0
    notes: list[str] = []

    # 1. Reddit public JSON search
    try:
        url = (
            f"https://www.reddit.com/r/stocks+investing+wallstreetbets/search.json"
            f"?q={quote_plus(ticker)}&restrict_sr=1&sort=new&t=week&limit=10"
        )
        resp = requests.get(
            url,
            headers={"User-Agent": "USStockDailyAgent/1.0 (personal-research)"},
            timeout=6,
        )
        if resp.status_code == 200:
            children = resp.json().get("data", {}).get("children", [])
            mentions += len(children)
            for child in children:
                title = str(child.get("data", {}).get("title", ""))
                h = _score_headline(title)
                if h == "positive":
                    pos += 1
                elif h == "negative":
                    neg += 1
            if children:
                notes.append(f"Reddit近7天样本{len(children)}条")
    except Exception:
        pass

    # 2. StockTwits public stream
    try:
        st_url = f"https://api.stocktwits.com/api/2/streams/symbol/{ticker.upper()}.json"
        resp = requests.get(
            st_url,
            headers={"User-Agent": "Mozilla/5.0 (compatible; USStockDailyAgent/1.0)"},
            timeout=6,
        )
        if resp.status_code == 200:
            msgs = resp.json().get("messages", [])[:20]
            mentions += len(msgs)
            st_bull = 0
            st_bear = 0
            for m in msgs:
                sent = (m.get("entities") or {}).get("sentiment") or {}
                basic = sent.get("basic")
                if basic == "Bullish":
                    pos += 1
                    st_bull += 1
                elif basic == "Bearish":
                    neg += 1
                    st_bear += 1
            if msgs:
                notes.append(f"StockTwits近期{len(msgs)}条(看多{st_bull}/看空{st_bear})")
    except Exception:
        pass

    summary = "；".join(notes) if notes else "公共社交平台未返回有效样本（可能受限流影响，已自动忽略）"
    return mentions, pos, neg, summary


def fetch_news_sentiment_snapshot(
    ticker: str,
    company_name: str,
    sec_filings: list[SecFilingItem],
    citations: CitationRegistry,
) -> NewsSentimentSnapshot:
    """Aggregate free news, SEC 8-K events, and best-effort social sentiment."""
    symbol = ticker.upper()
    raw_items: list[NewsItem] = []

    raw_items.extend(
        run_with_timeout(lambda: _fetch_yfinance_news(symbol, limit=7), timeout_sec=6.0, default=[])
    )
    raw_items.extend(_fetch_google_news_rss(symbol, company_name, limit=7))

    for filing in sec_filings:
        if filing.form == "8-K":
            raw_items.append(
                NewsItem(
                    title=f"SEC 8-K 重大事件公告 ({filing.filing_date})",
                    publisher="SEC EDGAR",
                    published_at=filing.filing_date,
                    url=filing.url,
                    source_type="sec_8k",
                    sentiment_hint="neutral",
                )
            )

    # Deduplicate by normalized title prefix
    seen_titles: set[str] = set()
    deduped: list[NewsItem] = []
    cids: list[str] = []
    for item in raw_items:
        norm_title = "".join(ch for ch in item.title.lower() if ch.isalnum())[:48]
        if not norm_title or norm_title in seen_titles:
            continue
        seen_titles.add(norm_title)
        cid = citations.register(
            source=item.publisher,
            title=item.title,
            url=item.url,
            date=item.published_at,
        )
        item.citation_id = cid
        cids.append(cid)
        deduped.append(item)
        if len(deduped) >= 12:
            break

    mentions, social_pos, social_neg, social_summary = _fetch_social_sentiment_best_effort(symbol)

    news_pos = sum(1 for n in deduped if n.sentiment_hint == "positive")
    news_neg = sum(1 for n in deduped if n.sentiment_hint == "negative")
    total_pos = news_pos + social_pos
    total_neg = news_neg + social_neg
    denom = max(1, total_pos + total_neg + 2)
    score = round(max(-1.0, min(1.0, (total_pos - total_neg) / denom)), 2)

    if score >= 0.25:
        label = "偏多"
    elif score <= -0.25:
        label = "偏空"
    else:
        label = "中性"

    return NewsSentimentSnapshot(
        ticker=symbol,
        news_items=deduped,
        sentiment_score=score,
        sentiment_label=label,
        social_mentions_count=mentions,
        social_summary=social_summary,
        citations_used=cids,
    )
