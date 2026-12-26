"""Delivery clocks do not select a trading session or authorize any prices."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import exchange_calendars

MADRID = ZoneInfo("Europe/Madrid")
MIN_COVERAGE = 95


@dataclass(frozen=True)
class Morning:
    start: datetime
    mail: datetime
    cutoff: datetime


def morning(session: str, *, stock: bool) -> Morning:
    """Stock follows each close, including Friday → Saturday.

    Arena follows the *next opening*, even across a weekend or a holiday.
    Construct wall times separately so DST does not shift any target.
    """
    day = date.fromisoformat(session)
    if stock:
        day += timedelta(days=1)
    else:
        day = exchange_calendars.get_calendar("XNYS").next_session(day).date()
    return Morning(datetime.combine(day, time(9, 0 if stock else 15), MADRID),
                   datetime.combine(day, time(9, 0 if stock else 30), MADRID),
                   datetime.combine(day, time(13, 30), MADRID))


def coverage_ready(checked: int, total: int) -> bool:
    # Do not let a rounded 94.99% open the gate.
    return 0 < checked <= total and checked * 100 >= MIN_COVERAGE * total


def stock_gaps(rows, favorites):
    """Count verified analyses of supported favorites, never extra holdings.

    A veto on a particular method is not a missing quote. A snapshot alone,
    a missing calendar session or a price without any verified reading is
    not evidence. Methods keep their own, stricter signal gates.
    """
    from src.hourly_market_schedule import _calendar_name

    supported = {t for t in favorites if _calendar_name(t) is not None}
    verified = {
        row["ticker"] for row in rows
        if row.get("ticker") in supported and row.get("snapshot_id")
        and row.get("price_identity_verified") is True
        and row.get("session") and row["session"] == row.get("price_session")
        and any(method.get("verified") is True for method in (row.get("methods") or {}).values())
    }
    return supported, supported - verified


def stock_coverage(rows, favorites):
    supported, missing = stock_gaps(rows, favorites)
    return {"checked": len(supported) - len(missing), "total": len(supported),
            "unsupported": len(favorites) - len(supported)}


def arena_coverage(report):
    # A verified quality veto has been evaluated but cannot be purchased.
    # Missing inputs excluded by verified_only must stay in the denominator.
    manifest = report["arena_quality"]
    checked = manifest["required_count"]
    pending = (report.get("arena_universe") or {}).get("pending_count", 0)
    return checked, checked + pending
