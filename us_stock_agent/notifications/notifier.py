"""Free multi-channel notification dispatchers."""

from __future__ import annotations

import logging
import os
import smtplib
from email.mime.text import MIMEText
from pathlib import Path
from urllib.parse import urlparse

import requests

from us_stock_agent.config import AppConfig
from us_stock_agent.models import DailyReport
from us_stock_agent.reporting.markdown_renderer import (
    ACTION_EMOJI,
    _count_signals,
    render_push_summary,
)

logger = logging.getLogger(__name__)


def write_github_step_summary(summary_md: str) -> bool:
    """Append compact markdown dashboard to $GITHUB_STEP_SUMMARY when running in GitHub Actions."""
    summary_path = os.getenv("GITHUB_STEP_SUMMARY", "").strip()
    if not summary_path:
        return False
    try:
        with Path(summary_path).open("a", encoding="utf-8") as fh:
            fh.write(summary_md + "\n")
        return True
    except Exception as exc:
        logger.warning("Failed to write GITHUB_STEP_SUMMARY: %s", exc)
        return False


def _post_json(url: str, payload: dict, name: str) -> bool:
    try:
        resp = requests.post(url, json=payload, timeout=15)
        resp.raise_for_status()
        logger.info("Sent %s notification successfully.", name)
        return True
    except Exception as exc:
        logger.warning("Failed to send %s notification: %s", name, exc)
        return False


def _send_telegram(token: str, chat_id: str, text: str) -> bool:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # Telegram message cap is 4096 chars
    clipped = text[:4000]
    return _post_json(
        url,
        {"chat_id": chat_id, "text": clipped, "disable_web_page_preview": True},
        "Telegram",
    )


def normalize_bark_url(raw: str) -> str:
    """Normalize a Bark key or copy-pasted Bark URL into '<scheme>://<host>/<key>'."""
    cleaned = raw.strip()
    if "://" not in cleaned:
        key = cleaned.strip("/").split("/")[0]
        return f"https://api.day.app/{key}"
    parsed = urlparse(cleaned)
    parts = [seg for seg in parsed.path.split("/") if seg]
    key = parts[0] if parts else ""
    if not key:
        return cleaned.rstrip("/")
    return f"{parsed.scheme}://{parsed.netloc}/{key}"


def _resolve_report_web_url(config: AppConfig) -> str:
    if config.report_web_url:
        return config.report_web_url
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if "/" in repo:
        owner, name = repo.split("/", 1)
        if owner and name:
            return f"https://{owner}.github.io/{name}/"
    return ""


def _render_bark_body(report: DailyReport) -> str:
    buys, holds, sells = _count_signals(report.stocks)
    lines = [
        f"环境: {report.macro.market_regime} | VIX={report.macro.vix or 'N/A'}",
        f"信号: 🟢买入{buys} · 🟡观望{holds} · 🔴减卖{sells}",
    ]
    for s in report.stocks:
        d = s.dashboard
        em = ACTION_EMOJI.get(d.action, "⚪")
        lines.append(
            f"{s.ticker} ${s.technical.close:.2f} ({s.technical.change_pct_1d:+.2f}%) {em}{d.action} {d.score}分"
        )
    return "\n".join(lines)[:900]


def _send_bark(bark_url: str, report: DailyReport, web_url: str = "") -> bool:
    endpoint = normalize_bark_url(bark_url)
    payload: dict[str, object] = {
        "title": f"📈 美股AI决策 ({report.run_date})",
        "body": _render_bark_body(report),
        "group": "USStockAgent",
        "sound": "bell",
    }
    if web_url:
        payload["url"] = web_url
    return _post_json(endpoint, payload, "Bark")


def _send_email(config: AppConfig, subject: str, body: str) -> bool:
    if not (config.smtp_host and config.smtp_user and config.smtp_password and config.email_to):
        return False
    try:
        msg = MIMEText(body, "plain", "utf-8")
        msg["Subject"] = subject
        msg["From"] = config.smtp_user
        msg["To"] = config.email_to

        if config.smtp_port == 465:
            with smtplib.SMTP_SSL(config.smtp_host, config.smtp_port, timeout=20) as server:
                server.login(config.smtp_user, config.smtp_password)
                server.sendmail(config.smtp_user, [config.email_to], msg.as_string())
        else:
            with smtplib.SMTP(config.smtp_host, config.smtp_port, timeout=20) as server:
                server.starttls()
                server.login(config.smtp_user, config.smtp_password)
                server.sendmail(config.smtp_user, [config.email_to], msg.as_string())
        logger.info("Sent Email notification successfully.")
        return True
    except Exception as exc:
        logger.warning("Failed to send Email notification: %s", exc)
        return False


def _create_github_issue(title: str, body: str) -> bool:
    token = os.getenv("GITHUB_TOKEN", "").strip()
    repo = os.getenv("GITHUB_REPOSITORY", "").strip()
    if not token or not repo:
        return False
    url = f"https://api.github.com/repos/{repo}/issues"
    try:
        resp = requests.post(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            json={"title": title, "body": body[:65000]},
            timeout=15,
        )
        resp.raise_for_status()
        logger.info("Created GitHub Issue report successfully.")
        return True
    except Exception as exc:
        logger.warning("Failed to create GitHub Issue: %s", exc)
        return False


def dispatch_notifications(config: AppConfig, report: DailyReport, full_md: str) -> list[str]:
    """Send notifications to all configured free channels. Returns list of delivered channels."""
    delivered: list[str] = []
    summary = render_push_summary(report)

    if write_github_step_summary(summary):
        delivered.append("github_step_summary")

    if not config.notify:
        return delivered

    if config.feishu_webhook_url:
        payload = {
            "msg_type": "interactive",
            "card": {
                "header": {
                    "title": {"tag": "plain_text", "content": f"📈 美股每日决策仪表盘 ({report.run_date})"},
                    "template": "blue",
                },
                "elements": [{"tag": "markdown", "content": summary[:4500]}],
            },
        }
        if _post_json(config.feishu_webhook_url, payload, "Feishu"):
            delivered.append("feishu")

    if config.wechat_webhook_url:
        if _post_json(
            config.wechat_webhook_url,
            {"msgtype": "markdown", "markdown": {"content": summary[:4000]}},
            "WeChat Work",
        ):
            delivered.append("wechat")

    if config.telegram_bot_token and config.telegram_chat_id:
        if _send_telegram(config.telegram_bot_token, config.telegram_chat_id, summary):
            delivered.append("telegram")

    if config.discord_webhook_url:
        if _post_json(config.discord_webhook_url, {"content": summary[:1900]}, "Discord"):
            delivered.append("discord")

    if config.bark_url:
        web_url = _resolve_report_web_url(config)
        if _send_bark(config.bark_url, report, web_url=web_url):
            delivered.append("bark")

    if _send_email(config, f"美股每日AI决策报告 ({report.run_date})", full_md):
        delivered.append("email")

    if config.notify_github_issue:
        if _create_github_issue(f"📈 美股每日决策报告 ({report.run_date})", full_md):
            delivered.append("github_issue")

    return delivered
