"""US equity market (NYSE/NASDAQ) trading calendar utilities."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

US_EASTERN = ZoneInfo("America/New_York")


def get_us_market_date(now: datetime | None = None) -> date:
    """Return the current calendar date in America/New_York."""
    if now is None:
        return datetime.now(US_EASTERN).date()
    if now.tzinfo is None:
        return now.replace(tzinfo=US_EASTERN).date()
    return now.astimezone(US_EASTERN).date()


def _easter_sunday(year: int) -> date:
    """Compute Western Easter Sunday using the Anonymous Gregorian algorithm."""
    a = year % 19
    b = year // 100
    c = year % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    month = (h + l - 7 * m + 114) // 31
    day = ((h + l - 7 * m + 114) % 31) + 1
    return date(year, month, day)


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-based) weekday (Mon=0..Sun=6) of a month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + (n - 1) * 7)


def _last_weekday(year: int, month: int, weekday: int) -> date:
    """Return the last weekday (Mon=0..Sun=6) of a month."""
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    last_day = next_first - timedelta(days=1)
    offset = (last_day.weekday() - weekday) % 7
    return last_day - timedelta(days=offset)


def _observed_holiday(d: date) -> date:
    """Apply standard US observed holiday shift (Sat->Fri, Sun->Mon)."""
    if d.weekday() == 5:  # Saturday
        return d - timedelta(days=1)
    if d.weekday() == 6:  # Sunday
        return d + timedelta(days=1)
    return d


def get_nyse_holidays(year: int) -> dict[date, str]:
    """Return mapping of NYSE observed holiday dates to holiday names for `year`."""
    holidays: dict[date, str] = {}

    # 1. New Year's Day (NYSE Rule 7.2: if Jan 1 is Saturday, NOT observed on Dec 31)
    jan1 = date(year, 1, 1)
    if jan1.weekday() == 6:
        holidays[date(year, 1, 2)] = "New Year's Day (Observed)"
    elif jan1.weekday() < 5:
        holidays[jan1] = "New Year's Day"

    # 2. Martin Luther King Jr. Day: 3rd Monday of January
    holidays[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"

    # 3. Presidents' Day (Washington's Birthday): 3rd Monday of February
    holidays[_nth_weekday(year, 2, 0, 3)] = "Presidents' Day"

    # 4. Good Friday: Friday before Easter Sunday
    good_friday = _easter_sunday(year) - timedelta(days=2)
    holidays[good_friday] = "Good Friday"

    # 5. Memorial Day: Last Monday of May
    holidays[_last_weekday(year, 5, 0)] = "Memorial Day"

    # 6. Juneteenth National Independence Day (observed by NYSE since 2022)
    if year >= 2022:
        holidays[_observed_holiday(date(year, 6, 19))] = "Juneteenth"

    # 7. Independence Day: July 4
    holidays[_observed_holiday(date(year, 7, 4))] = "Independence Day"

    # 8. Labor Day: 1st Monday of September
    holidays[_nth_weekday(year, 9, 0, 1)] = "Labor Day"

    # 9. Thanksgiving Day: 4th Thursday of November
    holidays[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"

    # 10. Christmas Day: December 25
    holidays[_observed_holiday(date(year, 12, 25))] = "Christmas Day"

    return holidays


def is_nyse_trading_day(d: date | None = None) -> tuple[bool, str]:
    """Check whether `d` (default: today in US Eastern) is a regular NYSE trading day."""
    target = d or get_us_market_date()
    if target.weekday() >= 5:
        return False, f"Weekend ({target.strftime('%A')})"

    holidays = get_nyse_holidays(target.year)
    if target in holidays:
        return False, f"NYSE Holiday: {holidays[target]}"

    return True, "Regular NYSE trading day"


def get_latest_completed_us_trading_date(now: datetime | None = None) -> date:
    """Return the most recent NYSE trading date whose 16:00 ET regular close has finished."""
    if now is None:
        now_et = datetime.now(US_EASTERN)
    elif now.tzinfo is None:
        now_et = now.replace(tzinfo=US_EASTERN)
    else:
        now_et = now.astimezone(US_EASTERN)

    d = now_et.date()
    is_open, _ = is_nyse_trading_day(d)
    if is_open and now_et.hour >= 16:
        return d

    d -= timedelta(days=1)
    while not is_nyse_trading_day(d)[0]:
        d -= timedelta(days=1)
    return d


def get_us_market_session(now: datetime | None = None) -> tuple[str, str, bool]:
    """Return (session_code, label_zh, is_active_extended_hours) for US equities in ET."""
    if now is None:
        now_et = datetime.now(US_EASTERN)
    elif now.tzinfo is None:
        now_et = now.replace(tzinfo=US_EASTERN)
    else:
        now_et = now.astimezone(US_EASTERN)

    is_trading, reason = is_nyse_trading_day(now_et.date())
    if not is_trading:
        return "closed", f"休市 ({reason})", False

    minutes = now_et.hour * 60 + now_et.minute
    if 240 <= minutes < 570:  # 04:00 - 09:30 ET
        return "pre", "盘前 (Pre-Market)", True
    if 570 <= minutes < 960:  # 09:30 - 16:00 ET
        return "regular", "盘中 (Regular)", True
    if 960 <= minutes < 1200:  # 16:00 - 20:00 ET
        return "post", "盘后 (After-Hours)", True
    return "closed", "非交易时段 (美东04:00-20:00外)", False
