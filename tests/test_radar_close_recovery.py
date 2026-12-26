"""Scheduled recovery, isolated from external providers, mail and Arena."""
from datetime import datetime, timedelta, timezone
from functools import partial
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from config import StrategyConfig
from scripts import recover_radar_before_report as job
from src.alerts import AlertPreferences
from src.data_loader import FUNDAMENTAL_SNAPSHOT_VERSION
from src.hourly_market_schedule import DailyPriceValidationError, _calendar
from src.journal import TradingJournal
from src.market_cache import MarketCacheStore
from src.radar_cycle import DEFAULT_HISTORY_DAYS, pause_cycle, radar_context, save_checkpoint, scheduled_cycle
from src.radar_inputs import RadarInputReader, RadarInputs, _checked, published_sessions
from src.radar_review import BATCH_SIZE, RadarOutcome, RadarReview
from src.saved_close_report import archive_saved_close_report
from src.supabase_journal import SupabaseTradingJournal


NIGHT = datetime(2026, 12, 22, 2, 3, tzinfo=timezone.utc)


def _seed(journal, now, failures, confirmed):
    tickers = [*failures, *confirmed]
    for symbol in tickers:
        journal.add_favorite(symbol, recorded_by=journal.owner)
    sessions = published_sessions(tickers, now)
    outcomes = {s: RadarOutcome("no_data", diagnostic_code=code) for s, code in failures.items()}
    outcomes.update({s: RadarOutcome("complete", "complete", sessions[s], "a" * 64,
                                    price_verified=True) for s in confirmed})
    context = radar_context(StrategyConfig(), DEFAULT_HISTORY_DAYS, True, "analysis")
    review = RadarReview.start(tickers, context, now, sessions=sessions, outcomes=outcomes)
    save_checkpoint(journal, review)
    return review


def _failed_provider(calls):
    def read(tickers, progress):
        calls.extend(tickers)
        return RadarInputs(diagnostics={t: "invalid_ohlc" for t in tickers})

    return lambda *a, **k: SimpleNamespace(read_prices=read, read_analysis_inputs=lambda *a: None)


@pytest.mark.parametrize("channel", ["stock", "arena"])
def test_invalid_history_can_recover_at_the_next_overnight_attempt(tmp_path, monkeypatch, channel):
    path = tmp_path / "night.sqlite"
    first = TradingJournal(path, owner="qa")
    first.add_favorite("BAD", recorded_by=first.owner)
    calls = []

    def factory(journal, *, now, **kwargs):
        def prices(symbol, start, end, **_):
            calls.append(symbol)
            dates = _calendar(symbol).sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
            values = np.linspace(80.0, 100.0, len(dates))
            frame = pd.DataFrame({"open": values, "high": values + 1, "low": values - 1,
                                  "close": values, "volume": 1_000_000}, index=dates)
            frame.attrs.update(provider="QA", auto_adjust=True, ticker=symbol,
                               quote_currency="USD", adjustment_status="provider_confirmed")
            if now == NIGHT:
                frame.loc[dates[-4], "high"] = 1.0  # Invalid historical bar, not today's.
            return frame

        return RadarInputReader(journal, now=now, observed_clock=lambda: now, price_loader=prices,
            fundamental_loader=lambda s: {"symbol": s, "sector": "Technology"}, **kwargs)

    failed = scheduled_cycle(first, now=lambda: NIGHT, reader_factory=factory)
    assert failed.outcomes["BAD"].diagnostic_code == "invalid_ohlc"
    assert not failed.outcomes["BAD"].price_verified and first.list_analysis_snapshots().empty
    journal = TradingJournal(path, owner="qa")
    early = scheduled_cycle(journal, now=lambda: NIGHT + timedelta(minutes=14), reader_factory=factory)
    assert early == failed and calls == ["BAD"]
    retry_at = NIGHT + timedelta(minutes=20)

    class JournalClock(datetime):
        @classmethod
        def now(cls, tz=None):
            return retry_at.astimezone(tz) if tz else retry_at.replace(tzinfo=None)

    monkeypatch.setattr("src.journal.datetime", JournalClock)
    monkeypatch.setattr(job, "create_journal", lambda owner: journal)
    monkeypatch.setattr(job, "scheduled_cycle", partial(scheduled_cycle, reader_factory=factory))
    if channel == "stock":
        journal.save_alert_preferences(AlertPreferences(owner="qa", enabled=True, email="qa@example.invalid"))
    assert job.recover("qa", channel, clock=lambda: retry_at) == "parcial"
    recovered = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    assert calls.count("BAD") == 2
    assert recovered.outcomes["BAD"].price_verified and recovered.outcomes["BAD"].snapshot_id
    assert recovered.outcomes["BAD"].price_date == "2026-12-21"
    assert journal.list_analysis_snapshots().ticker.tolist() == ["BAD"]
    archive = archive_saved_close_report(journal, reference_time=retry_at + timedelta(seconds=1),
                                         include_methods=True, stock_only=channel == "stock")
    row, = journal.get_daily_score_report(archive.report_id)["rows"]
    assert row["session"] == "2026-12-21" and row["score"] is not None


def test_retryable_validation_errors_wait_between_attempts_and_leave_good_symbols_alone(tmp_path):
    journal = TradingJournal(tmp_path / "failure.sqlite", owner="qa")
    codes = ["invalid_ohlc", "adjustment_unverified", "invalid_date_labels",
             "unverified_session_labels", "currency_mismatch", "provider_timeout",
             "missing_completed_close", "analysis_unavailable"]
    retry = {f"Q{i}": code for i, code in enumerate(codes)}
    original = _seed(journal, NIGHT, {**retry, "FOREIGN.MU": "unsupported_market"}, ["GOOD"])
    calls = []
    now = NIGHT + timedelta(minutes=15)
    reader = _failed_provider(calls)
    partial = scheduled_cycle(journal, now=lambda: now, reader_factory=reader, max_batches=1)
    assert len(calls) == BATCH_SIZE and partial.pending
    # A worker resuming the same cycle finishes the tail, not the failed first block.
    finished = scheduled_cycle(journal, now=lambda: now, reader_factory=reader)
    again = scheduled_cycle(journal, now=lambda: now + timedelta(minutes=1), reader_factory=reader)
    assert sorted(calls) == sorted(retry)
    assert not finished.pending and again == finished
    for unchanged in ("GOOD", "FOREIGN.MU"):
        assert finished.outcomes[unchanged] == original.outcomes[unchanged]


def test_new_market_close_gets_first_turn_before_another_markets_retries(tmp_path, monkeypatch):
    initial = datetime(2026, 12, 21, 20, 45, tzinfo=timezone.utc)
    later = initial + timedelta(minutes=40)
    journal = TradingJournal(tmp_path / "venues.sqlite", owner="qa")
    american = [f"US{i}" for i in range(BATCH_SIZE)]
    original = _seed(journal, initial, {"LATE.L": "invalid_ohlc"}, ["OK.MC", *american])
    monkeypatch.setattr("src.radar_cycle.market_universe", lambda *a, **k: list(original.tickers))
    calls = []
    reader = _failed_provider(calls)
    progress = scheduled_cycle(journal, now=lambda: later, reader_factory=reader, max_batches=1)
    assert calls == american
    assert progress.pending == ("LATE.L",)
    assert progress.outcomes["OK.MC"] == original.outcomes["OK.MC"]
    assert progress.sessions["US0"] == "2026-12-21" != original.sessions["US0"]
    finished = scheduled_cycle(journal, now=lambda: later, reader_factory=reader)
    assert not finished.pending and calls == [*american, "LATE.L"]


def test_price_retries_do_not_postpone_expired_fundamentals(tmp_path):
    journal = TradingJournal(tmp_path / "clock.sqlite", owner="qa")
    _seed(journal, NIGHT, {"BAD": "invalid_ohlc", "PART": "fundamentals_incomplete"}, ["GOOD"])
    cache = MarketCacheStore(journal)
    assert cache.put("fundamentals", "PART", {"symbol": "PART"},
                     {"source_version": FUNDAMENTAL_SNAPSHOT_VERSION}, observed_at=NIGHT)
    calls = []
    for hours in (1, 2, 3, 4):
        scheduled_cycle(journal, now=lambda: NIGHT + timedelta(hours=hours),
                        reader_factory=_failed_provider(calls))
        assert calls.count("PART") == int(hours == 4)
    assert calls.count("BAD") == 4 and "GOOD" not in calls


def test_complete_fundamentals_arriving_during_partial_wait_reopen_analysis(tmp_path):
    journal = TradingJournal(tmp_path / "replacement.sqlite", owner="qa")
    _seed(journal, NIGHT, {"PART": "fundamentals_incomplete"}, ["GOOD"])
    now = NIGHT + timedelta(minutes=20)
    reader = RadarInputReader(journal, now=now, history_days=DEFAULT_HISTORY_DAYS, auto_adjust=True,
        observed_clock=lambda: now, fundamental_loader=lambda s: {
            "symbol": s, "earningsGrowth": 0.1, "revenueGrowth": 0.05})
    reader.reference_attempts.add("SPY")
    reader.read_analysis_inputs(RadarInputs(prices={"PART": pd.DataFrame()}))
    assert MarketCacheStore(journal).read("fundamentals", "PART") is not None
    calls = []
    scheduled_cycle(journal, now=lambda: now, reader_factory=_failed_provider(calls))
    assert calls == ["PART"]


def test_each_failed_block_waits_from_its_own_commit_and_runs_only_once(tmp_path, monkeypatch):
    path = tmp_path / "per-symbol.sqlite"
    symbols = [f"Q{i}" for i in range(BATCH_SIZE + 1)]
    monkeypatch.setattr("src.radar_cycle.market_universe", lambda *a, **k: symbols)
    calls = []

    def turn(start, elapsed=0, **kwargs):
        clock = NIGHT + timedelta(minutes=start)
        def read(tickers, progress):
            nonlocal clock
            calls.append(tuple(tickers))
            clock += timedelta(minutes=elapsed)
            return RadarInputs(diagnostics=dict.fromkeys(tickers, "provider_timeout"))

        reader = SimpleNamespace(read_prices=read, read_analysis_inputs=lambda *a: None)
        return scheduled_cycle(TradingJournal(path, owner="qa"), now=lambda: clock,
                               reader_factory=lambda *a, **k: reader, **kwargs)

    head, tail = tuple(symbols[:-1]), (symbols[-1],)
    first = turn(0, elapsed=4, max_batches=1)
    assert first.pending == tail
    done = turn(16)
    assert not done.pending and calls == [head, tail]
    assert turn(18) == done
    # Even if the provider is slow, do not loop through the same failures.
    turn(19, elapsed=16)
    assert calls == [head, tail, head]
    turn(35)
    assert calls == [head, tail, head, tail]


def test_old_failure_clock_survives_another_venues_roll_before_it_is_due(tmp_path):
    journal = TradingJournal(tmp_path / "legacy.sqlite", owner="qa")
    initial = datetime(2026, 12, 21, 21, 15, tzinfo=timezone.utc)
    legacy = _seed(journal, initial, {"LATE.L": "provider_timeout"}, ["GOOD.MC", "US"])
    assert "failed_at" not in journal.get_radar_review_checkpoint()
    calls = []
    for minutes in (6, 14, 15):
        review = scheduled_cycle(journal, now=lambda: initial + timedelta(minutes=minutes),
                                 reader_factory=_failed_provider(calls))
        assert calls == (["US"] if minutes < 15 else ["US", "LATE.L"])
        assert review.outcomes["GOOD.MC"] == legacy.outcomes["GOOD.MC"]
    assert review.failed_at["US"] == initial + timedelta(minutes=6)


def test_oldest_queued_retries_do_not_starve_when_every_turn_is_short(tmp_path, monkeypatch):
    journal = TradingJournal(tmp_path / "fair.sqlite", owner="qa")
    symbols = [f"Q{i}" for i in range(2 * BATCH_SIZE + 1)]
    _seed(journal, NIGHT, dict.fromkeys(symbols, "invalid_ohlc"), ["GOOD"])
    monkeypatch.setattr("src.radar_cycle.market_universe", lambda *a, **k: [*symbols, "GOOD"])
    calls = []
    for minutes in (15, 30, 45):
        scheduled_cycle(journal, now=lambda: NIGHT + timedelta(minutes=minutes),
                        reader_factory=_failed_provider(calls), max_batches=1)
    assert calls == [*symbols, *symbols[:BATCH_SIZE - 1]]


def test_requeue_honors_leases_budget_and_a_concurrent_pause(tmp_path, monkeypatch):
    path = tmp_path / "race.sqlite"
    journal = TradingJournal(path, owner="qa")
    symbols = [f"Q{i}" for i in range(BATCH_SIZE + 1)]
    monkeypatch.setattr("src.radar_cycle.market_universe", lambda *a, **k: symbols)
    calls = []
    now = NIGHT
    def run(**kwargs):
        return scheduled_cycle(journal, now=lambda: now, reader_factory=_failed_provider(calls), **kwargs)

    first = run(max_batches=1)
    now += timedelta(minutes=15)
    assert run(time_budget=0) == first
    busy = first.claim("a" * 32, now)
    save_checkpoint(journal, busy)
    assert run() == busy
    now += timedelta(minutes=6)
    save = journal.save_radar_review_checkpoint
    def pause_before_write(payload, **kwargs):
        assert payload["run_id"] == first.run_id
        pause_cycle(TradingJournal(path, owner="qa"), first.run_id, now)
        return save(payload, **kwargs)

    monkeypatch.setattr(journal, "save_radar_review_checkpoint", pause_before_write)
    paused = run()
    assert paused.paused and paused.outcomes == first.outcomes and paused.pending == first.pending
    assert run() == paused and calls == symbols[:BATCH_SIZE]


def test_failure_clocks_roundtrip_through_bounded_supabase_payload(monkeypatch):
    journal = SupabaseTradingJournal("https://example.test", "sb_secret_synthetic", "qa")
    rows = []
    def request(method, **kwargs):
        if method == "POST":
            payload = kwargs["json"]["p_checkpoint"]
            rows.append({"owner": "qa", "revision": 1, "checkpoint": payload})
            return SimpleNamespace(json=lambda: True)
        return SimpleNamespace(json=lambda: rows)

    monkeypatch.setattr(journal, "_request", request)
    symbols = [f"QA{index:04d}.MC" for index in range(1000)]
    outcome = RadarOutcome("no_data", diagnostic_code="unverified_session_labels")
    review = RadarReview.start(symbols, "a" * 64, NIGHT, sessions=dict.fromkeys(symbols, "2026-12-21"),
        outcomes=dict.fromkeys(symbols, outcome), failed_at=dict.fromkeys(symbols, NIGHT.replace(microsecond=1)))
    save_checkpoint(journal, review)
    payload = journal.get_radar_review_checkpoint()
    assert RadarReview.from_checkpoint(payload) == review
    for malformed in ({"OTHER": NIGHT.isoformat()}, {symbols[0]: "2026-12-22"}):
        with pytest.raises(ValueError):
            RadarReview.from_checkpoint({**payload, "failed_at": malformed})


def test_currency_conflict_precedes_historical_adjustment_gap():
    frame = pd.DataFrame({"open": [1.], "high": [1.], "low": [1.], "close": [1.], "volume": [1.]},
                         index=pd.to_datetime(["2026-12-21"]))
    frame.attrs.update(auto_adjust=True, quote_currency="GBp", invalid_adjusted_sessions=["2026-12-21"])
    for prior, expected in (("USD", "currency_mismatch"), ("GBP", "adjustment_unverified")):
        with pytest.raises(DailyPriceValidationError) as failed:
            _checked("Q.L", frame, NIGHT, True, prior)
        assert failed.value.code == expected
