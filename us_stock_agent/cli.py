"""CLI entry point for the US Stock Daily Analysis Agent."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime
from pathlib import Path

from us_stock_agent.agents.orchestrator import USStockOrchestrator
from us_stock_agent.calendar_us import (
    US_EASTERN,
    get_latest_completed_us_trading_date,
    is_nyse_trading_day,
)
from us_stock_agent.config import AppConfig, parse_stock_list
from us_stock_agent.llm.client import create_llm_client
from us_stock_agent.notifications.notifier import (
    dispatch_notifications,
    write_github_step_summary,
)
from us_stock_agent.reporting.html_renderer import render_html_report
from us_stock_agent.reporting.markdown_renderer import render_full_markdown


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="us-stock-agent",
        description="Zero-paid-dependency US Stock Daily Analysis Agent (daily_stock_analysis + TradingAgents).",
    )
    parser.add_argument("--stocks", type=str, default=None, help="Comma-separated US tickers, e.g. NVDA,AAPL,MSFT")
    parser.add_argument("--mode", choices=["deep", "quick"], default=None, help="Analysis depth mode")
    parser.add_argument("--debate-rounds", type=int, default=None, help="Bull vs Bear debate rounds (deep mode)")
    parser.add_argument("--no-llm", action="store_true", help="Run purely with local quant/rule engine (no API keys)")
    parser.add_argument("--force", action="store_true", help="Run even on weekends or NYSE market holidays")
    parser.add_argument("--check-trading-day", action="store_true", help="Print NYSE trading-day status and exit")
    parser.add_argument("--date", type=str, default=None, help="Override US market date (YYYY-MM-DD)")
    parser.add_argument("--output-dir", type=str, default=None, help="Directory to save generated reports")
    parser.add_argument("--notify", action="store_true", help="Send summary to configured free notification channels")
    parser.add_argument("--skip-market-review", action="store_true", help="Skip LLM macro brief synthesis")
    parser.add_argument("--debug", action="store_true", help="Enable verbose debug logging")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    logger = logging.getLogger("us_stock_agent")

    config = AppConfig.from_env()
    if args.stocks:
        config.stocks = parse_stock_list(args.stocks)
    if args.mode:
        config.mode = args.mode
    if args.debate_rounds is not None:
        config.debate_rounds = max(1, args.debate_rounds)
    if args.no_llm:
        config.no_llm = True
    if args.force:
        config.force = True
    if args.notify:
        config.notify = True
    if args.skip_market_review:
        config.skip_market_review = True
    if args.output_dir:
        config.output_dir = Path(args.output_dir)

    now_et = datetime.now(US_EASTERN)
    if args.date:
        target_date = date.fromisoformat(args.date)
        is_trading, reason = is_nyse_trading_day(target_date)
    else:
        is_trading, reason = is_nyse_trading_day(now_et.date())
        target_date = get_latest_completed_us_trading_date(now_et)

    if args.check_trading_day:
        print(
            f"US Market Date (ET): {now_et.date().isoformat()} | "
            f"Latest Completed Close: {target_date.isoformat()} | "
            f"Trading Day: {is_trading} | Reason: {reason}"
        )
        return 0

    if not is_trading and not config.force:
        msg = f"⏭️ {now_et.date().isoformat()} 非美股常规交易日（{reason}），已自动跳过。如需强制运行请添加 --force。"
        logger.info(msg)
        write_github_step_summary(f"### {msg}\n")
        return 0

    if not args.date and target_date != now_et.date():
        logger.info(
            "当前美东时间 %s 尚未收盘 (16:00 ET)，报告将自动归属至最近已收盘交易日: %s",
            now_et.strftime("%Y-%m-%d %H:%M %Z"),
            target_date.isoformat(),
        )

    llm_client = create_llm_client(config)
    if llm_client is None and not config.no_llm:
        logger.info("未检测到 GEMINI_API_KEY 或 OpenAI 兼容配置，自动切换至纯本地零费用量化引擎。")

    orchestrator = USStockOrchestrator(config=config, llm_client=llm_client)
    report = orchestrator.run_daily(run_date=target_date.isoformat())

    day_dir = config.output_dir / report.run_date
    day_dir.mkdir(parents=True, exist_ok=True)

    full_md = render_full_markdown(report)
    full_html = render_html_report(report)
    full_json = report.model_dump_json(indent=2)

    md_path = day_dir / "daily_report.md"
    html_path = day_dir / "daily_report.html"
    json_path = day_dir / "daily_report.json"

    md_path.write_text(full_md, encoding="utf-8")
    html_path.write_text(full_html, encoding="utf-8")
    json_path.write_text(full_json, encoding="utf-8")

    (config.output_dir / "latest.md").write_text(full_md, encoding="utf-8")
    (config.output_dir / "latest.html").write_text(full_html, encoding="utf-8")
    (config.output_dir / "index.html").write_text(full_html, encoding="utf-8")
    (config.output_dir / ".nojekyll").write_text("", encoding="utf-8")

    delivered = dispatch_notifications(config, report, full_md)
    logger.info(
        "✅ 报告生成完成: %s (HTML: %s, JSON: %s) | 已推送渠道: %s",
        md_path,
        html_path,
        json_path,
        delivered or "无",
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
