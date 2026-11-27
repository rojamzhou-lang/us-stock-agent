"""SQLite persistence for historical analysis decisions and longitudinal memory."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from us_stock_agent.models import PreviousDecisionMemory, StockAnalysisResult


class HistoryStore:
    """Manages SQLite history at data/history.db."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS analysis_history (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    run_date TEXT NOT NULL,
                    ticker TEXT NOT NULL,
                    close_price REAL NOT NULL,
                    action TEXT NOT NULL,
                    score INTEGER NOT NULL,
                    trend_status TEXT NOT NULL,
                    one_line_conclusion TEXT NOT NULL,
                    entry_low REAL NOT NULL,
                    entry_high REAL NOT NULL,
                    stop_loss REAL NOT NULL,
                    target_price REAL NOT NULL,
                    mode TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(run_date, ticker)
                )
                """
            )
            conn.commit()

    def save_result(self, run_date: str, result: StockAnalysisResult, mode: str) -> None:
        """Upsert a single ticker analysis record for `run_date`."""
        now_iso = datetime.now(timezone.utc).isoformat()
        dash = result.dashboard
        levels = dash.sniper_levels
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO analysis_history (
                    run_date, ticker, close_price, action, score, trend_status,
                    one_line_conclusion, entry_low, entry_high, stop_loss, target_price,
                    mode, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_date, ticker) DO UPDATE SET
                    close_price = excluded.close_price,
                    action = excluded.action,
                    score = excluded.score,
                    trend_status = excluded.trend_status,
                    one_line_conclusion = excluded.one_line_conclusion,
                    entry_low = excluded.entry_low,
                    entry_high = excluded.entry_high,
                    stop_loss = excluded.stop_loss,
                    target_price = excluded.target_price,
                    mode = excluded.mode,
                    created_at = excluded.created_at
                """,
                (
                    run_date,
                    result.ticker,
                    result.technical.close,
                    dash.action,
                    dash.score,
                    dash.trend_status,
                    dash.one_line_conclusion,
                    levels.ideal_entry_low,
                    levels.ideal_entry_high,
                    levels.stop_loss,
                    levels.target_price,
                    mode,
                    now_iso,
                ),
            )
            conn.commit()

    def get_previous_decision(
        self, ticker: str, before_date: str, current_close: float
    ) -> PreviousDecisionMemory | None:
        """Retrieve the most recent decision strictly before `before_date`."""
        with self._connect() as conn:
            row = conn.execute(
                """
                SELECT run_date, close_price, action, score, one_line_conclusion
                FROM analysis_history
                WHERE ticker = ? AND run_date < ?
                ORDER BY run_date DESC
                LIMIT 1
                """,
                (ticker.upper(), before_date),
            ).fetchone()

        if row is None:
            return None

        prev_close = float(row["close_price"])
        pct_diff = ((current_close - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        return PreviousDecisionMemory(
            run_date=str(row["run_date"]),
            close_price=round(prev_close, 2),
            action=str(row["action"]),
            score=int(row["score"]),
            one_line_conclusion=str(row["one_line_conclusion"]),
            price_change_since_pct=round(pct_diff, 2),
        )
