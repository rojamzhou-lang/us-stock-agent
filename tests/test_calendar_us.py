"""Tests for NYSE/NASDAQ trading calendar and holiday rules."""

from datetime import date, datetime, timezone

from us_stock_agent.calendar_us import (
    get_latest_completed_us_trading_date,
    get_nyse_holidays,
    is_nyse_trading_day,
)


def test_nyse_holidays_2026():
    holidays = get_nyse_holidays(2026)
    # 2026 key holidays
    assert date(2026, 1, 1) in holidays  # New Year's Day (Thu)
    assert date(2026, 1, 19) in holidays  # MLK Day
    assert date(2026, 2, 16) in holidays  # Presidents' Day
    assert date(2026, 4, 3) in holidays  # Good Friday
    assert date(2026, 5, 25) in holidays  # Memorial Day
    assert date(2026, 6, 19) in holidays  # Juneteenth
    assert date(2026, 7, 3) in holidays  # July 4th (Sat -> Fri Jul 3)
    assert date(2026, 9, 7) in holidays  # Labor Day
    assert date(2026, 11, 26) in holidays  # Thanksgiving
    assert date(2026, 12, 25) in holidays  # Christmas


def test_new_years_saturday_rule():
    # 2022 Jan 1 was Saturday -> NYSE Rule 7.2: Dec 31, 2021 was NOT a holiday
    holidays_2021 = get_nyse_holidays(2021)
    assert date(2021, 12, 31) not in holidays_2021
    is_open, _ = is_nyse_trading_day(date(2021, 12, 31))
    assert is_open is True


def test_weekend_and_normal_weekday():
    is_open_sat, reason_sat = is_nyse_trading_day(date(2026, 11, 28))
    assert is_open_sat is False
    assert "Weekend" in reason_sat

    is_open_fri, _ = is_nyse_trading_day(date(2026, 11, 27))
    assert is_open_fri is True

    is_open_tg, reason_tg = is_nyse_trading_day(date(2026, 11, 26))
    assert is_open_tg is False
    assert "Thanksgiving" in reason_tg


def test_latest_completed_us_trading_date():
    # 2026-12-01 10:24 UTC = 05:24 EST (before market open) -> previous trading day Nov 30
    before_open = datetime(2026, 12, 1, 10, 24, tzinfo=timezone.utc)
    assert get_latest_completed_us_trading_date(before_open) == date(2026, 11, 30)

    # 2026-12-01 21:37 UTC = 16:37 EST (after 16:00 ET close) -> Dec 1
    after_close = datetime(2026, 12, 1, 21, 37, tzinfo=timezone.utc)
    assert get_latest_completed_us_trading_date(after_close) == date(2026, 12, 1)

    # Weekend Saturday 2026-11-28 18:00 UTC -> Friday Nov 27
    weekend = datetime(2026, 11, 28, 18, 0, tzinfo=timezone.utc)
    assert get_latest_completed_us_trading_date(weekend) == date(2026, 11, 27)
