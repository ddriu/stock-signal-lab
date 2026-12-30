"""Synthetic, network-free coverage checks for the scheduled supervisor."""
from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pytest

from src.radar_review import RadarOutcome, RadarReview
from src.supabase_journal import SupabaseTradingJournal
from src.supervisor_radar import RadarCoverage, check_radar


NOW = datetime.fromisoformat("2026-12-30T10:45:00+01:00")
DAY = "2026-12-29"


def saved(day=DAY, status="complete"):
    return RadarOutcome(status, status, day, "b" * 64, price_verified=True)


def checkpoint(sessions, outcomes, *, mode="analysis"):
    return RadarReview.start(list(sessions), "a" * 64, NOW, sessions=sessions,
                             outcomes=outcomes, mode=mode).checkpoint()


def journal(favorites, payload):
    return SimpleNamespace(owner="synthetic", list_favorites=lambda: pd.DataFrame({"ticker": favorites}),
                           get_radar_review_checkpoint=lambda: payload)


def test_only_owner_scoped_gets_count_current_canonical_favorites(monkeypatch):
    db = SupabaseTradingJournal("https://db.example.invalid", "synthetic", "synthetic")
    payload = checkpoint({"AMZN": DAY, "EXTRA": DAY, "1234.T": "2026-12-30"},
                         {"AMZN": saved(), "EXTRA": saved(), "1234.T": saved("2026-12-30", "partial")})
    calls = []

    def request(method, url, *, params, **kwargs):
        assert method == "GET" and params["owner"] == "eq.synthetic"
        calls.append(url)
        if url == db.favorites_endpoint:
            data = [{"ticker": t} for t in ("amazon", "AMZN", "1234.T", "UNSUPPORTED.ZZ", "NEW")]
        else:
            assert url == db.url + "/rest/v1/radar_review_checkpoints"
            data = [{"owner": db.owner, "revision": 1, "checkpoint": payload}]
        return SimpleNamespace(raise_for_status=lambda: None, json=lambda: data)

    monkeypatch.setattr("src.supabase_journal.requests.request", request)
    result = check_radar(db, NOW)
    assert len(calls) == 2
    assert result == RadarCoverage(total=3, unsupported=1, complete=1, partial=1,
                                   missing=0, stale=0, pending=1)
    assert result.checked == 2


def test_only_fresh_verified_persisted_analysis_counts():
    rows = {
        "OLD": saved("2026-12-28"), "OLDQUEUE": saved(),
        "STALE": RadarOutcome("stale"), "NODATA": RadarOutcome("no_data"),
        "PRICE": RadarOutcome("price_only", price_date=DAY, price_verified=True),
        "LOST": RadarOutcome("not_saved", price_date=DAY, price_verified=True),
        "NOKEY": RadarOutcome("complete", "complete", DAY, price_verified=True),
        "NOUNIT": RadarOutcome("partial", "partial", DAY, "b" * 64),
    }
    sessions = dict.fromkeys(rows, DAY)
    sessions["OLDQUEUE"] = "2026-12-28"
    result = check_radar(journal(list(rows), checkpoint(sessions, rows)), NOW)
    assert result == RadarCoverage(total=8, unsupported=0, complete=0, partial=0,
                                   missing=5, stale=3, pending=0)


@pytest.mark.parametrize(("clock", "day"), [
    ("2026-12-24T18:19:59+00:00", "2026-12-23"),
    ("2026-12-24T18:20:00+00:00", "2026-12-24"),
    ("2026-12-28T14:30:00+01:00", "2026-12-24"),
])
def test_publication_margin_early_close_and_holiday(clock, day):
    payload = checkpoint({"US": day}, {"US": saved(day)})
    assert check_radar(journal(["US"], payload), datetime.fromisoformat(clock)).checked == 1


def test_absent_checkpoint_or_prices_only_cannot_claim_analysis():
    assert check_radar(journal(["US"], None), NOW).pending == 1
    payload = checkpoint({"US": DAY}, {"US": saved()}, mode="prices")
    assert check_radar(journal(["US"], payload), NOW).missing == 1


def test_malformed_or_wrong_scope_is_not_an_empty_success():
    db = journal(["US"], {"version": 999})
    with pytest.raises(ValueError):
        check_radar(db, NOW)
    db.get_radar_review_checkpoint = lambda: None
    db.list_favorites = lambda: pd.DataFrame({"ticker": ["US"], "owner": ["other"]})
    with pytest.raises(ValueError):
        check_radar(db, NOW)
