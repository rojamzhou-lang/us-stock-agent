"""Free US macro, cross-asset, SPDR sector ETF, and FRED CSV data provider."""

from __future__ import annotations

import csv
import io
import logging
from concurrent.futures import ThreadPoolExecutor

import pandas as pd
import requests

from us_stock_agent.data.market_data import fetch_ohlcv_with_fallback
from us_stock_agent.data.sources import CitationRegistry
from us_stock_agent.models import IndexQuote, MacroSnapshot, SectorPerformance

logger = logging.getLogger(__name__)

US_INDICES = [
    ("^GSPC", "标普500 (S&P 500)"),
    ("^IXIC", "纳斯达克 (Nasdaq)"),
    ("^DJI", "道琼斯 (Dow Jones)"),
    ("^RUT", "罗素2000 (Russell 2000)"),
]

SPDR_SECTORS = [
    ("XLK", "科技 (Tech)"),
    ("XLF", "金融 (Financials)"),
    ("XLV", "医疗 (Healthcare)"),
    ("XLE", "能源 (Energy)"),
    ("XLY", "可选消费 (Cons. Disc.)"),
    ("XLP", "必选消费 (Cons. Staples)"),
    ("XLI", "工业 (Industrials)"),
    ("XLB", "原材料 (Materials)"),
    ("XLU", "公用事业 (Utilities)"),
    ("XLRE", "房地产 (Real Estate)"),
    ("XLC", "通信服务 (Comm. Services)"),
]


def _fetch_close_changes(symbol: str, period: str = "1mo") -> tuple[float | None, float | None, float | None]:
    """Return (latest_close, pct_1d, pct_5d) for a market symbol."""
    try:
        hist = fetch_ohlcv_with_fallback(symbol, period=period)
        if hist is None or hist.empty:
            return None, None, None
        close = hist["Close"].dropna().astype(float)
        if close.empty:
            return None, None, None
        latest = float(close.iloc[-1])
        pct_1d = ((latest - float(close.iloc[-2])) / float(close.iloc[-2]) * 100.0) if len(close) >= 2 else 0.0
        pct_5d = ((latest - float(close.iloc[-6])) / float(close.iloc[-6]) * 100.0) if len(close) >= 6 else None
        return round(latest, 2), round(pct_1d, 2), (round(pct_5d, 2) if pct_5d is not None else None)
    except Exception as exc:
        logger.debug("Macro quote failed for %s: %s", symbol, exc)
        return None, None, None


def _fetch_fred_csv_values(series_id: str) -> list[tuple[str, float]]:
    """Fetch public FRED CSV without an API key and return valid (date, value) rows."""
    url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
    try:
        resp = requests.get(
            url,
            headers={"User-Agent": "USStockDailyAgent/1.0"},
            timeout=5,
        )
        resp.raise_for_status()
        reader = csv.reader(io.StringIO(resp.text))
        header = next(reader, None)
        if not header or len(header) < 2:
            return []
        rows: list[tuple[str, float]] = []
        for row in reader:
            if len(row) < 2 or row[1] in {"", "."}:
                continue
            try:
                rows.append((row[0], float(row[1])))
            except ValueError:
                continue
        return rows
    except Exception as exc:
        logger.debug("FRED CSV fetch failed for %s: %s", series_id, exc)
        return []


def fetch_macro_snapshot(
    as_of_date: str,
    citations: CitationRegistry,
) -> tuple[MacroSnapshot, pd.DataFrame | None, dict[str, pd.DataFrame]]:
    """Fetch US indices, 11 SPDR sectors, cross-assets, and FRED series concurrently.

    Also returns SPY & Sector ETF 1-year DataFrames for reuse in stock Beta/RS calculations.
    """

    def _load_index(item: tuple[str, str]) -> IndexQuote | None:
        sym, name = item
        close, c1d, c5d = _fetch_close_changes(sym)
        if close is not None and c1d is not None:
            return IndexQuote(symbol=sym, name=name, close=close, change_pct_1d=c1d, change_pct_5d=c5d)
        return None

    def _load_sector(item: tuple[str, str]) -> tuple[str, pd.DataFrame, SectorPerformance] | None:
        sym, name = item
        try:
            hist = fetch_ohlcv_with_fallback(sym, period="6mo")
            if hist is not None and len(hist) >= 2:
                close = hist["Close"].dropna().astype(float)
                latest = float(close.iloc[-1])
                c1d = (latest - float(close.iloc[-2])) / float(close.iloc[-2]) * 100.0
                c5d = (
                    (latest - float(close.iloc[-6])) / float(close.iloc[-6]) * 100.0
                    if len(close) >= 6
                    else None
                )
                return sym, hist, SectorPerformance(
                    symbol=sym,
                    name=name,
                    change_pct_1d=round(c1d, 2),
                    change_pct_5d=round(c5d, 2) if c5d is not None else None,
                )
        except Exception as exc:
            logger.debug("Sector ETF failed for %s: %s", sym, exc)
        return None

    cross_symbols = ["^VIX", "^TNX", "^IRX", "DX-Y.NYB", "GC=F", "CL=F", "BTC-USD"]
    fred_ids = ["FEDFUNDS", "CPIAUCSL", "UNRATE", "T10Y2Y"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        idx_futs = [pool.submit(_load_index, item) for item in US_INDICES]
        sec_futs = [pool.submit(_load_sector, item) for item in SPDR_SECTORS]
        spy_fut = pool.submit(fetch_ohlcv_with_fallback, "SPY", "1y")
        cross_futs = {sym: pool.submit(_fetch_close_changes, sym) for sym in cross_symbols}
        fred_futs = {fid: pool.submit(_fetch_fred_csv_values, fid) for fid in fred_ids}

        indices = [r for fut in idx_futs if (r := fut.result()) is not None]
        sectors: list[SectorPerformance] = []
        sector_dfs: dict[str, pd.DataFrame] = {}
        for fut in sec_futs:
            res = fut.result()
            if res is not None:
                sym, hist, perf = res
                sector_dfs[sym] = hist
                sectors.append(perf)
        sectors.sort(key=lambda s: s.change_pct_1d, reverse=True)

        spy_df: pd.DataFrame | None = spy_fut.result()
        if spy_df is not None and spy_df.empty:
            spy_df = None

        vix = cross_futs["^VIX"].result()[0]
        us10y = cross_futs["^TNX"].result()[0]
        us3m = cross_futs["^IRX"].result()[0]
        dxy = cross_futs["DX-Y.NYB"].result()[0]
        gold = cross_futs["GC=F"].result()[0]
        oil = cross_futs["CL=F"].result()[0]
        btc = cross_futs["BTC-USD"].result()[0]

        fedfunds_rows = fred_futs["FEDFUNDS"].result()
        cpi_rows = fred_futs["CPIAUCSL"].result()
        unrate_rows = fred_futs["UNRATE"].result()
        t10y2y_rows = fred_futs["T10Y2Y"].result()

    cid_yf_macro = citations.register(
        source="Yahoo Finance",
        title="US Market Indices, VIX, Treasury Yields, Cross-Asset & SPDR Sector ETFs",
        url="https://finance.yahoo.com/markets/",
        date=as_of_date,
    )

    fedfunds = round(fedfunds_rows[-1][1], 2) if fedfunds_rows else None
    unrate = round(unrate_rows[-1][1], 2) if unrate_rows else None
    t10y2y = round(t10y2y_rows[-1][1], 2) if t10y2y_rows else None
    cpi_yoy: float | None = None
    if len(cpi_rows) >= 13:
        curr_cpi = cpi_rows[-1][1]
        prev_yr_cpi = cpi_rows[-13][1]
        if prev_yr_cpi > 0:
            cpi_yoy = round((curr_cpi - prev_yr_cpi) / prev_yr_cpi * 100.0, 2)

    cids = [cid_yf_macro]
    if any(v is not None for v in (fedfunds, cpi_yoy, unrate, t10y2y)):
        cid_fred = citations.register(
            source="FRED (St. Louis Fed)",
            title="Public Macro CSV Series (FEDFUNDS, CPIAUCSL, UNRATE, T10Y2Y)",
            url="https://fred.stlouisfed.org/",
            date=fedfunds_rows[-1][0] if fedfunds_rows else as_of_date,
        )
        cids.append(cid_fred)

    # Baseline market regime heuristic
    spx_chg = next((i.change_pct_1d for i in indices if i.symbol == "^GSPC"), 0.0)
    if vix is not None and vix >= 25:
        regime = "高波动防御 (Risk-Off)"
    elif spx_chg >= 0.5 and (vix is None or vix < 20):
        regime = "风险偏好上升 (Risk-On)"
    elif spx_chg <= -0.8:
        regime = "承压回调 (Risk-Off)"
    else:
        regime = "中性震荡 (Neutral)"

    snapshot = MacroSnapshot(
        as_of_date=as_of_date,
        indices=indices,
        sectors=sectors,
        vix=vix,
        us10y_yield=us10y,
        us3m_yield=us3m,
        dxy=dxy,
        gold=gold,
        wti_oil=oil,
        btc_usd=btc,
        fred_fedfunds=fedfunds,
        fred_cpi_yoy=cpi_yoy,
        fred_unrate=unrate,
        fred_t10y2y=t10y2y,
        market_regime=regime,
        citations_used=cids,
    )
    return snapshot, spy_df, sector_dfs
