"""Application configuration loaded from environment variables and CLI overrides."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_STOCKS = ["NVDA", "AAPL", "MSFT", "GOOGL", "AMZN", "META", "TSLA"]


def parse_stock_list(raw: str | list[str] | None) -> list[str]:
    """Normalize and deduplicate comma/whitespace-separated US ticker symbols."""
    if raw is None:
        return list(DEFAULT_STOCKS)
    items = raw.replace("\n", ",").replace(" ", ",").split(",") if isinstance(raw, str) else raw
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        ticker = item.strip().upper()
        if ticker and ticker not in seen:
            seen.add(ticker)
            result.append(ticker)
    return result or list(DEFAULT_STOCKS)


@dataclass
class AppConfig:
    """Runtime configuration for the US Stock Daily Analysis Agent."""

    stocks: list[str] = field(default_factory=lambda: list(DEFAULT_STOCKS))
    mode: str = "deep"  # "deep" | "quick"
    debate_rounds: int = 1
    report_language: str = "zh"
    no_llm: bool = False
    force: bool = False
    skip_market_review: bool = False
    notify: bool = False
    debug: bool = False

    # LLM settings
    gemini_api_key: str = ""
    gemini_model: str = "gemini-4-hydrogen"
    gemini_fast_model: str = "gemini-3.5-flash-lite"
    gemini_min_interval_sec: float = 4.0

    openai_api_key: str = ""
    openai_base_url: str = ""
    openai_model: str = ""

    # Free data provider settings
    sec_user_agent: str = "USStockDailyAgent/1.0 (research@example.com)"

    # Paths
    base_dir: Path = field(default_factory=lambda: Path.cwd())
    output_dir: Path = field(default_factory=lambda: Path.cwd() / "reports")
    data_dir: Path = field(default_factory=lambda: Path.cwd() / "data")

    # Notification settings
    feishu_webhook_url: str = ""
    wechat_webhook_url: str = ""
    telegram_bot_token: str = ""
    telegram_chat_id: str = ""
    discord_webhook_url: str = ""
    bark_url: str = ""
    report_web_url: str = ""
    smtp_host: str = ""
    smtp_port: int = 465
    smtp_user: str = ""
    smtp_password: str = ""
    email_to: str = ""
    notify_github_issue: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "history.db"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @classmethod
    def from_env(cls, env_file: Path | None = None) -> AppConfig:
        """Load configuration from .env and OS environment variables."""
        if env_file is not None and env_file.exists():
            load_dotenv(env_file)
        else:
            load_dotenv()

        base_dir = Path.cwd()
        mode = os.getenv("ANALYSIS_MODE", "deep").strip().lower()
        if mode not in {"deep", "quick"}:
            mode = "deep"

        try:
            debate_rounds = max(1, int(os.getenv("DEBATE_ROUNDS", "1")))
        except ValueError:
            debate_rounds = 1

        try:
            min_interval = max(0.0, float(os.getenv("GEMINI_MIN_INTERVAL_SEC", "4.0")))
        except ValueError:
            min_interval = 4.0

        try:
            smtp_port = int(os.getenv("SMTP_PORT", "465"))
        except ValueError:
            smtp_port = 465

        return cls(
            stocks=parse_stock_list(os.getenv("STOCK_LIST")),
            mode=mode,
            debate_rounds=debate_rounds,
            report_language=os.getenv("REPORT_LANGUAGE", "zh").strip().lower() or "zh",
            gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-4-hydrogen").strip() or "gemini-4-hydrogen",
            gemini_fast_model=os.getenv("GEMINI_FAST_MODEL", "gemini-3.5-flash-lite").strip()
            or "gemini-3.5-flash-lite",
            gemini_min_interval_sec=min_interval,
            openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
            openai_base_url=os.getenv("OPENAI_BASE_URL", "").strip(),
            openai_model=os.getenv("OPENAI_MODEL", "").strip(),
            sec_user_agent=os.getenv(
                "SEC_USER_AGENT", "USStockDailyAgent/1.0 (research@example.com)"
            ).strip()
            or "USStockDailyAgent/1.0 (research@example.com)",
            base_dir=base_dir,
            output_dir=Path(os.getenv("OUTPUT_DIR", str(base_dir / "reports"))),
            data_dir=Path(os.getenv("DATA_DIR", str(base_dir / "data"))),
            feishu_webhook_url=os.getenv("FEISHU_WEBHOOK_URL", "").strip(),
            wechat_webhook_url=os.getenv("WECHAT_WEBHOOK_URL", "").strip(),
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", "").strip(),
            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
            discord_webhook_url=os.getenv("DISCORD_WEBHOOK_URL", "").strip(),
            bark_url=os.getenv("BARK_URL", "").strip(),
            report_web_url=os.getenv("REPORT_WEB_URL", "").strip(),
            smtp_host=os.getenv("SMTP_HOST", "").strip(),
            smtp_port=smtp_port,
            smtp_user=os.getenv("SMTP_USER", "").strip(),
            smtp_password=os.getenv("SMTP_PASSWORD", "").strip(),
            email_to=os.getenv("EMAIL_TO", "").strip(),
            notify_github_issue=os.getenv("NOTIFY_GITHUB_ISSUE", "false").strip().lower() == "true",
        )
