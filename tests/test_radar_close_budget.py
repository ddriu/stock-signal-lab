"""Reproduce the uneven scheduled queue with no external providers or mail."""
from datetime import datetime, timezone
from io import StringIO
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from scripts import run_radar_close_cycle as worker
from src.hourly_market_schedule import _calendar
from src.journal import TradingJournal
from src.radar_cycle import scheduled_cycle
from src.radar_inputs import RadarInputReader, RadarInputs
from src.radar_review import RadarOutcome, RadarReview


CLOCK = datetime(2026, 12, 18, 23, tzinfo=timezone.utc)


def test_wrong_fundamentals_cannot_be_mixed_or_cached(tmp_path):
    from src.data_loader import FUNDAMENTAL_SNAPSHOT_VERSION
    journal = TradingJournal(tmp_path / "symbols.sqlite", owner="qa")
    reader = RadarInputReader(journal, now=CLOCK, observed_clock=lambda: CLOCK,
        history_days=500, auto_adjust=True, fundamental_loader=lambda symbol:
        {"symbol": "OTHER" if symbol == "BAD" else symbol, "sector": "Technology"})
    reader.reference_attempts.update(["SPY", "XLK"])
    reader.store.put("fundamentals", "GOOD", {"symbol": "OTHER"},
                     {"source_version": FUNDAMENTAL_SNAPSHOT_VERSION}, observed_at=CLOCK)
    reader.read_prices = lambda *args: RadarInputs()
    result = reader.read_analysis_inputs(RadarInputs(prices={"GOOD": None, "BAD": None}))
    assert result.diagnostics["BAD"] == "instrument_mismatch"
    assert result.fundamentals["GOOD"]["symbol"] == "GOOD"
    assert "BAD" not in result.fundamentals and reader.store.read("fundamentals", "BAD") is None


def test_scheduled_worker_reclaims_idle_turns_without_repeating_blocks(tmp_path, monkeypatch, capsys):
    owner = "large"
    path = tmp_path / "large.sqlite"
    journal = TradingJournal(path, owner=owner)
    symbols = [f"QA{i:03d}" for i in range(178)]
    for symbol in symbols:
        journal.add_favorite(symbol, recorded_by=owner)
    group = SimpleNamespace(list_enabled_alert_preferences=lambda: [
        SimpleNamespace(owner=name, include_group=False) for name in (owner, "empty", "paused")
    ])
    elapsed, examined, calls = 0, [], []

    def create(name):
        if name == worker.GROUP_PORTFOLIO_OWNER:
            return group
        return TradingJournal(path, owner=owner) if name == owner else SimpleNamespace(owner=name)

    def read_prices(tickers, progress):
        nonlocal elapsed
        elapsed += 20  # Each block costs 20 simulated seconds, including provider latency.
        examined.extend(tickers)
        return RadarInputs(diagnostics={t: "provider_unavailable" for t in tickers})

    reader = SimpleNamespace(read_prices=read_prices, read_analysis_inputs=lambda *a: None)

    def run(journal, *, time_budget, max_batches, now):
        calls.append((journal.owner, len(examined), time_budget))
        if journal.owner == "empty":
            return None
        if journal.owner == "paused":
            return SimpleNamespace(paused=True, pending=("QA",))
        return scheduled_cycle(journal, now=lambda: CLOCK, max_batches=max_batches,
            time_budget=time_budget, monotonic=lambda: elapsed, reader_factory=lambda *a, **k: reader)

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", owner)
    monkeypatch.setenv("RADAR_OWNER", owner)
    monkeypatch.setattr(worker, "load_supabase_config", lambda: True)
    monkeypatch.setattr(worker, "create_journal", create)
    monkeypatch.setattr(worker, "scheduled_cycle", run)
    monkeypatch.setattr(worker, "monotonic", lambda: elapsed)
    assert worker.main() == 0
    assert calls == [(owner, 0, 300), ("empty", 90, 300), ("paused", 90, 600), (owner, 90, 600)]
    assert sorted(examined) == symbols
    result = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    assert not result.pending and len(result.retryable) == 178
    output = capsys.readouterr().out
    assert "con_incidencias" in output and owner not in output and "QA000" not in output
    assert "con_incidencias. Ámbito principal." in output
    assert "pausado_por_usuario. Ámbito adicional." in output


def test_exhausted_queue_reports_incomplete_primary_even_when_other_scope_finishes(monkeypatch, capsys):
    symbols = [f"QA{i:03d}" for i in range(183)]
    good = RadarOutcome("complete", "complete", "2026-12-29", price_verified=True)
    partial = RadarOutcome("partial", "partial", "2026-12-29", price_verified=True)
    results = [good] * 154 + [partial] * 4 + [RadarOutcome("no_data")] * 25
    reviews = {
        "owner-private": RadarReview.start(symbols, "a" * 64, CLOCK, outcomes=dict(zip(symbols, results))),
        "extra-private": RadarReview.start(["HIDDEN"], "b" * 64, CLOCK, outcomes={"HIDDEN": good}),
    }
    monkeypatch.setattr(worker, "create_journal", lambda name: SimpleNamespace(owner=name))
    monkeypatch.setattr(worker, "scheduled_cycle", lambda journal, **kw: reviews[journal.owner])
    assert not worker._review_owners(list(reviews), worker.monotonic() + 10, StringIO())
    output = capsys.readouterr().out
    primary, extra = output.splitlines()
    assert primary.startswith("::warning::Radar automático: con_incidencias. Ámbito principal.")
    assert "completos=154/183, parciales=4, sin datos=25, pendientes=0" in primary
    assert extra.startswith("Radar automático: completo. Ámbito adicional.")
    assert all(value not in output for value in [*reviews, "HIDDEN", "QA000"])


def test_held_or_unusable_results_are_not_complete_analyses(capsys):
    results = {"FIRST": RadarOutcome("price_only", price_date="2026-12-29", price_verified=True),
               "SECOND": RadarOutcome("stale"), "THIRD": RadarOutcome("not_saved")}
    review = RadarReview.start([*results, "FOURTH"], "a" * 64, CLOCK, outcomes=results)
    worker._report_review(review, "principal")
    output = capsys.readouterr().out
    assert output.startswith("::warning::Radar automático: pendiente.")
    assert "completos=0/4, parciales=0, sin datos=0, pendientes=1" in output
    assert "obsoletos=1, sin guardar=1, solo precio=1" in output
    assert "FIRST" not in output and "FOURTH" not in output


@pytest.mark.parametrize("truncated", [False, True])
def test_history_read_once_per_block_and_truncation_is_never_an_absence(tmp_path, monkeypatch, truncated):
    journal = TradingJournal(tmp_path / "history.sqlite", owner="qa")
    symbols = [f"QA{i:03d}" for i in range(6)]
    for symbol in symbols:
        journal.add_favorite(symbol, recorded_by=journal.owner)
    original = journal.list_analysis_snapshots_for_sessions
    lookups = []

    def history(sessions, *, tickers):
        lookups.append(tuple(tickers))
        rows = original(sessions, tickers=tickers)
        if truncated and symbols[0] in tickers:
            rows.attrs["possibly_truncated"] = True
        return rows

    def price(symbol, start, end, **kwargs):
        dates = _calendar(symbol).sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
        trend = np.linspace(80.0, 100.0, len(dates))
        frame = pd.DataFrame({"open": trend, "high": trend + 1, "low": trend - 1,
                              "close": trend, "volume": 1_000_000}, index=dates)
        frame.attrs.update(provider="QA", auto_adjust=True, ticker=symbol, quote_currency="USD",
                           adjustment_status="provider_confirmed")
        return frame

    def reader(journal, **kwargs):
        return RadarInputReader(journal, observed_clock=lambda: CLOCK, price_loader=price,
            fundamental_loader=lambda symbol: {"symbol": symbol, "sector": "Technology"}, **kwargs)

    monkeypatch.setattr(journal, "list_analysis_snapshots_for_sessions", history)
    result = scheduled_cycle(journal, now=lambda: CLOCK, reader_factory=reader)
    assert not result.pending
    assert set(lookups[0]) == set(symbols)
    assert len(lookups) == (7 if truncated else 1)
    if truncated:
        assert result.outcomes[symbols[0]].diagnostic_code == "storage_failed"
    assert sorted(journal.list_analysis_snapshots().ticker) == symbols[int(truncated):]
