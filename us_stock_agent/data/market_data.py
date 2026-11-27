"""Free Yahoo Finance market data and pure pandas/numpy technical/quant metrics."""

from __future__ import annotations

import logging
import time
from typing import Any

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from us_stock_agent.data.sources import CitationRegistry, run_with_timeout
from us_stock_agent.models import TechnicalSnapshot

logger = logging.getLogger(__name__)

SECTOR_ETF_MAP: dict[str, str] = {
    "Technology": "XLK",
    "Financial Services": "XLF",
    "Healthcare": "XLV",
    "Energy": "XLE",
    "Consumer Cyclical": "XLY",
    "Consumer Defensive": "XLP",
    "Industrials": "XLI",
    "Basic Materials": "XLB",
    "Utilities": "XLU",
    "Real Estate": "XLRE",
    "Communication Services": "XLC",
}


def _safe_float(val: Any, digits: int = 2) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    if np.isnan(f) or np.isinf(f):
        return None
    return round(f, digits)


def _normalize_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """Normalize yfinance OHLCV dataframe columns cleanly."""
    if df is None or df.empty:
        return pd.DataFrame()
    out = df.copy()
    if isinstance(out.columns, pd.MultiIndex):
        out.columns = [c[0] for c in out.columns]
    for col in ("Open", "High", "Low", "Close", "Volume"):
        if col not in out.columns:
            return pd.DataFrame()
    out = out[["Open", "High", "Low", "Close", "Volume"]].dropna(subset=["Close"])
    return out


def compute_wilder_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    """Compute RSI using Wilder's exponential moving average."""
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = (-delta).clip(lower=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, np.nan)
    rsi = 100.0 - (100.0 / (1.0 + rs))
    # When avg_loss is 0 and avg_gain > 0, RSI = 100
    rsi = rsi.where(avg_loss != 0.0, 100.0)
    return rsi


def compute_max_drawdown(close: pd.Series, window: int | None = None) -> float | None:
    """Compute max drawdown percentage (negative or 0) over trailing `window` bars."""
    series = close.tail(window) if window else close
    if len(series) < 2:
        return None
    running_max = series.cummax()
    drawdown = (series - running_max) / running_max * 100.0
    return _safe_float(drawdown.min(), 2)


def compute_technical_snapshot(
    ticker: str,
    df: pd.DataFrame,
    spy_df: pd.DataFrame | None = None,
    sector_etf: str | None = None,
    sector_df: pd.DataFrame | None = None,
    options_put_call_ratio: float | None = None,
    options_atm_iv: float | None = None,
    citations_used: list[str] | None = None,
) -> TechnicalSnapshot:
    """Compute all technical and quantitative risk indicators from OHLCV DataFrame."""
    norm = _normalize_ohlcv(df)
    if norm.empty or len(norm) < 2:
        raise ValueError(f"Insufficient OHLCV history for {ticker}")

    close = norm["Close"].astype(float)
    high = norm["High"].astype(float)
    low = norm["Low"].astype(float)
    vol = norm["Volume"].astype(float)

    latest_close = float(close.iloc[-1])
    prev_close = float(close.iloc[-2])
    as_of_date = (
        norm.index[-1].strftime("%Y-%m-%d")
        if hasattr(norm.index[-1], "strftime")
        else str(norm.index[-1])[:10]
    )

    change_1d = ((latest_close - prev_close) / prev_close * 100.0) if prev_close else 0.0

    def pct_change_n(n: int) -> float | None:
        if len(close) <= n:
            return None
        base = float(close.iloc[-1 - n])
        return _safe_float((latest_close - base) / base * 100.0, 2) if base else None

    ma5 = _safe_float(close.rolling(5).mean().iloc[-1])
    ma10 = _safe_float(close.rolling(10).mean().iloc[-1])
    ma20 = _safe_float(close.rolling(20).mean().iloc[-1])
    ma50 = _safe_float(close.rolling(50).mean().iloc[-1])
    ma200 = _safe_float(close.rolling(200).mean().iloc[-1])

    ema12_s = close.ewm(span=12, adjust=False).mean()
    ema26_s = close.ewm(span=26, adjust=False).mean()
    macd_s = ema12_s - ema26_s
    macd_sig_s = macd_s.ewm(span=9, adjust=False).mean()
    macd_hist_s = macd_s - macd_sig_s

    rsi14_s = compute_wilder_rsi(close, 14)

    bb_mid_s = close.rolling(20).mean()
    bb_std_s = close.rolling(20).std()
    bb_upper = _safe_float((bb_mid_s + 2.0 * bb_std_s).iloc[-1])
    bb_mid = _safe_float(bb_mid_s.iloc[-1])
    bb_lower = _safe_float((bb_mid_s - 2.0 * bb_std_s).iloc[-1])

    prev_c_series = close.shift(1)
    tr = pd.concat(
        [
            high - low,
            (high - prev_c_series).abs(),
            (low - prev_c_series).abs(),
        ],
        axis=1,
    ).max(axis=1)
    atr14 = _safe_float(tr.rolling(14).mean().iloc[-1])

    bias_5d = _safe_float(((latest_close - ma5) / ma5 * 100.0) if ma5 else None)
    bias_20d = _safe_float(((latest_close - ma20) / ma20 * 100.0) if ma20 else None)

    vol_ma20 = vol.rolling(20).mean().iloc[-1]
    latest_vol = int(vol.iloc[-1])
    vol_ratio = _safe_float((latest_vol / float(vol_ma20)) if vol_ma20 and vol_ma20 > 0 else None)

    support_20d = _safe_float(low.tail(20).min())
    resistance_20d = _safe_float(high.tail(20).max())
    support_60d = _safe_float(low.tail(60).min())
    resistance_60d = _safe_float(high.tail(60).max())
    high_52w = _safe_float(high.tail(252).max())
    low_52w = _safe_float(low.tail(252).min())
    dist_52w = _safe_float(
        ((latest_close - high_52w) / high_52w * 100.0) if high_52w else None
    )

    returns = close.pct_change().dropna()
    vol_20d = _safe_float(returns.tail(20).std() * np.sqrt(252) * 100.0) if len(returns) >= 10 else None
    vol_60d = _safe_float(returns.tail(60).std() * np.sqrt(252) * 100.0) if len(returns) >= 20 else None
    mdd_60d = compute_max_drawdown(close, 60)
    mdd_1y = compute_max_drawdown(close, 252)

    sharpe_1y: float | None = None
    if len(returns) >= 30 and returns.std() > 0:
        sharpe_1y = _safe_float((returns.mean() / returns.std()) * np.sqrt(252), 2)

    beta_vs_spy: float | None = None
    rs_20d_spy: float | None = None
    if spy_df is not None and not spy_df.empty:
        spy_norm = _normalize_ohlcv(spy_df)
        if not spy_norm.empty:
            spy_close = spy_norm["Close"].astype(float)
            aligned = pd.concat(
                [close.pct_change().rename("stk"), spy_close.pct_change().rename("spy")],
                axis=1,
            ).dropna()
            if len(aligned) >= 30 and aligned["spy"].var() > 0:
                cov = aligned["stk"].cov(aligned["spy"])
                beta_vs_spy = _safe_float(cov / aligned["spy"].var(), 2)
            if len(close) > 20 and len(spy_close) > 20:
                stk_20 = (latest_close / float(close.iloc[-21]) - 1.0) * 100.0
                spy_20 = (float(spy_close.iloc[-1]) / float(spy_close.iloc[-21]) - 1.0) * 100.0
                rs_20d_spy = _safe_float(stk_20 - spy_20, 2)

    rs_20d_sector: float | None = None
    if sector_df is not None and not sector_df.empty:
        sec_norm = _normalize_ohlcv(sector_df)
        if not sec_norm.empty and len(close) > 20 and len(sec_norm) > 20:
            sec_close = sec_norm["Close"].astype(float)
            stk_20 = (latest_close / float(close.iloc[-21]) - 1.0) * 100.0
            sec_20 = (float(sec_close.iloc[-1]) / float(sec_close.iloc[-21]) - 1.0) * 100.0
            rs_20d_sector = _safe_float(stk_20 - sec_20, 2)

    # Trend & MA alignment labels
    if ma5 and ma10 and ma20 and ma5 > ma10 > ma20 and latest_close > ma20:
        if ma50 and ma20 > ma50:
            ma_alignment = "多头排列 (MA5>MA10>MA20>MA50)"
            trend_label = "强势上升"
        else:
            ma_alignment = "短线多头 (MA5>MA10>MA20)"
            trend_label = "震荡偏多"
    elif ma5 and ma10 and ma20 and ma5 < ma10 < ma20 and latest_close < ma20:
        if ma50 and ma20 < ma50:
            ma_alignment = "空头排列 (MA5<MA10<MA20<MA50)"
            trend_label = "下行趋势"
        else:
            ma_alignment = "短线空头 (MA5<MA10<MA20)"
            trend_label = "震荡偏弱"
    elif ma20 and latest_close >= ma20:
        ma_alignment = "均线交织（站上MA20）"
        trend_label = "震荡筑底"
    else:
        ma_alignment = "均线交织（位于MA20下方）"
        trend_label = "震荡调整"

    return TechnicalSnapshot(
        ticker=ticker.upper(),
        as_of_date=as_of_date,
        close=round(latest_close, 2),
        prev_close=round(prev_close, 2),
        change_pct_1d=round(change_1d, 2),
        change_pct_5d=pct_change_n(5),
        change_pct_20d=pct_change_n(20),
        change_pct_60d=pct_change_n(60),
        volume=latest_vol,
        ma5=ma5,
        ma10=ma10,
        ma20=ma20,
        ma50=ma50,
        ma200=ma200,
        ema12=_safe_float(ema12_s.iloc[-1]),
        ema26=_safe_float(ema26_s.iloc[-1]),
        macd=_safe_float(macd_s.iloc[-1], 3),
        macd_signal=_safe_float(macd_sig_s.iloc[-1], 3),
        macd_hist=_safe_float(macd_hist_s.iloc[-1], 3),
        rsi14=_safe_float(rsi14_s.iloc[-1], 1),
        bb_upper=bb_upper,
        bb_mid=bb_mid,
        bb_lower=bb_lower,
        atr14=atr14,
        bias_5d=bias_5d,
        bias_20d=bias_20d,
        volume_ratio=vol_ratio,
        support_20d=support_20d,
        resistance_20d=resistance_20d,
        support_60d=support_60d,
        resistance_60d=resistance_60d,
        high_52w=high_52w,
        low_52w=low_52w,
        dist_from_52w_high_pct=dist_52w,
        annualized_vol_20d=vol_20d,
        annualized_vol_60d=vol_60d,
        max_drawdown_60d=mdd_60d,
        max_drawdown_1y=mdd_1y,
        sharpe_1y=sharpe_1y,
        beta_vs_spy=beta_vs_spy,
        rel_strength_20d_vs_spy=rs_20d_spy,
        sector_etf=sector_etf,
        rel_strength_20d_vs_sector=rs_20d_sector,
        options_put_call_ratio=_safe_float(options_put_call_ratio, 2),
        options_atm_iv=_safe_float(options_atm_iv, 1),
        trend_label=trend_label,
        ma_alignment=ma_alignment,
        citations_used=citations_used or [],
    )


def _fetch_options_summary(yf_ticker: yf.Ticker, close_price: float) -> tuple[float | None, float | None]:
    """Best-effort nearest-expiry options Put/Call volume ratio & ATM IV."""
    try:
        expiries = yf_ticker.options
        if not expiries:
            return None, None
        chain = yf_ticker.option_chain(expiries[0])
        calls = chain.calls
        puts = chain.puts
        call_vol = float(calls["volume"].fillna(0).sum()) if not calls.empty else 0.0
        put_vol = float(puts["volume"].fillna(0).sum()) if not puts.empty else 0.0
        pc_ratio = (put_vol / call_vol) if call_vol > 0 else None

        atm_iv: float | None = None
        if not calls.empty and "impliedVolatility" in calls.columns:
            idx = (calls["strike"] - close_price).abs().idxmin()
            iv_val = calls.loc[idx, "impliedVolatility"]
            if pd.notna(iv_val) and float(iv_val) > 0:
                atm_iv = float(iv_val) * 100.0
        return pc_ratio, atm_iv
    except Exception:
        return None, None


def fetch_ohlcv_with_fallback(symbol: str, period: str = "1y") -> pd.DataFrame:
    """Fetch daily OHLCV via Yahoo v8 chart JSON first, then Stooq CSV, then yfinance."""
    # 1. Yahoo Finance public v8 chart endpoint via requests (fast, avoids curl_cffi hangs)
    try:
        resp = requests.get(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}",
            params={"range": period, "interval": "1d", "events": "div,splits"},
            headers={"User-Agent": "Mozilla/5.0 (compatible; USStockDailyAgent/1.0)"},
            timeout=8,
        )
        if resp.status_code == 200:
            result = (resp.json().get("chart", {}).get("result") or [None])[0]
            if result and result.get("timestamp"):
                ts = result["timestamp"]
                quote = (result.get("indicators", {}).get("quote") or [{}])[0]
                adj = (result.get("indicators", {}).get("adjclose") or [{}])[0].get("adjclose")
                closes = adj if adj and len(adj) == len(ts) else quote.get("close")
                df = pd.DataFrame(
                    {
                        "Open": quote.get("open"),
                        "High": quote.get("high"),
                        "Low": quote.get("low"),
                        "Close": closes,
                        "Volume": quote.get("volume"),
                    },
                    index=pd.to_datetime(ts, unit="s", utc=True).tz_convert("America/New_York").normalize(),
                )
                norm = _normalize_ohlcv(df)
                if not norm.empty:
                    return norm
    except Exception as exc:
        logger.debug("Yahoo v8 chart failed for %s: %s", symbol, exc)

    # 2. Stooq public CSV fallback for standard US equity/ETF tickers
    if not symbol.startswith("^") and "=" not in symbol and "-" not in symbol:
        try:
            stooq_sym = f"{symbol.lower()}.us"
            resp = requests.get(
                f"https://stooq.com/q/d/l/?s={stooq_sym}&i=d",
                headers={"User-Agent": "Mozilla/5.0 (compatible; USStockDailyAgent/1.0)"},
                timeout=8,
            )
            if resp.status_code == 200 and "Date,Open,High,Low,Close" in resp.text:
                import io

                df = pd.read_csv(io.StringIO(resp.text))
                if not df.empty:
                    df["Date"] = pd.to_datetime(df["Date"])
                    df = df.set_index("Date").sort_index()
                    if "Volume" not in df.columns:
                        df["Volume"] = 0
                    norm = _normalize_ohlcv(df.tail(260))
                    if not norm.empty:
                        return norm
        except Exception as exc:
            logger.debug("Stooq fallback failed for %s: %s", symbol, exc)

    # 3. yfinance fallback (single short attempt)
    try:
        hist = yf.Ticker(symbol).history(period=period, auto_adjust=True, timeout=8)
        norm = _normalize_ohlcv(hist)
        if not norm.empty:
            return norm
    except Exception as exc:
        logger.debug("yfinance history failed for %s: %s", symbol, exc)

    return pd.DataFrame()


def fetch_technical_snapshot(
    ticker: str,
    citations: CitationRegistry,
    sector: str | None = None,
    spy_df: pd.DataFrame | None = None,
    sector_dfs: dict[str, pd.DataFrame] | None = None,
) -> TechnicalSnapshot:
    """Fetch 1-year US market OHLCV + options summary from free public endpoints."""
    symbol = ticker.upper()
    yf_obj = yf.Ticker(symbol)
    hist = fetch_ohlcv_with_fallback(symbol, period="1y")
    if hist is None or hist.empty:
        raise ValueError(f"No historical market data returned for {symbol}")

    if spy_df is None:
        spy_df = fetch_ohlcv_with_fallback("SPY", period="1y")

    sector_etf = SECTOR_ETF_MAP.get(sector or "")
    sec_df: pd.DataFrame | None = None
    if sector_etf:
        if sector_dfs and sector_etf in sector_dfs:
            sec_df = sector_dfs[sector_etf]
        else:
            sec_df = fetch_ohlcv_with_fallback(sector_etf, period="6mo")

    latest_close = float(_normalize_ohlcv(hist)["Close"].iloc[-1])
    pc_ratio, atm_iv = run_with_timeout(
        lambda: _fetch_options_summary(yf_obj, latest_close),
        timeout_sec=6.0,
        default=(None, None),
    )

    cid = citations.register(
        source="Yahoo Finance",
        title=f"{symbol} Historical OHLCV & Options Chain",
        url=f"https://finance.yahoo.com/quote/{symbol}",
        date=hist.index[-1].strftime("%Y-%m-%d") if hasattr(hist.index[-1], "strftime") else None,
    )

    return compute_technical_snapshot(
        ticker=symbol,
        df=hist,
        spy_df=spy_df,
        sector_etf=sector_etf,
        sector_df=sec_df,
        options_put_call_ratio=pc_ratio,
        options_atm_iv=atm_iv,
        citations_used=[cid],
    )
