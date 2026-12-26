"""Durable closing work shared by Streamlit and the scheduled worker."""
from __future__ import annotations

from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
from uuid import uuid4

import pandas as pd

from config import StrategyConfig
from src.analysis_policy import _snapshot_id
from src.analysis_snapshots import persist_analysis_batch_snapshots
from src.data_loader import FUNDAMENTAL_SNAPSHOT_VERSION
from src.data_sources import benchmark_for_ticker
from src.entry_data_gate import normalized_quote_currency_verified
from src.growth_momentum import growth_fundamental_status
from src.hourly_market_refresh import market_universe
from src.market_cache import MarketCacheError, MarketCacheStore
from src.navigation import merge_analysis_ticker_sources
from src.portfolio_snapshot import read_portfolio_scope
from src.price_units import normalize_price_frame_units, PriceUnitError
from src.radar_analysis import prepare_data, _enrich_current_analysis_policy
from src.radar_inputs import PARTIAL_FUNDAMENTAL_TTL, RadarInputReader, published_sessions
from src.radar_review import BATCH_SIZE, RadarOutcome, RadarReview
from src.signal_engine import evaluate_latest_signal
from src.supabase_journal import JournalStorageError

DEFAULT_HISTORY_DAYS = 365 * 5
# A scheduled turn can recover older failures while finishing the first pass.
# Measure from each committed failure, not the start of the entire universe.
RECOVERY_DELAY = timedelta(minutes=15)
RECOVERY_CODES = frozenset({
    "no_data", "stale_close", "currency_unverified", "provider_timeout", "provider_busy",
    "missing_completed_close", "provider_unavailable", "reference_unavailable", "storage_failed",
    "fundamentals_incomplete", "instrument_mismatch",
    # A rejected provider response is not a permanent property of the listing.
    # The next attempt must validate the entire replacement series as usual.
    "invalid_ohlc", "adjustment_unverified", "invalid_date_labels", "unverified_session_labels",
    "currency_mismatch", "analysis_unavailable",
})


def radar_context(strategy, history_days, auto_adjust, mode):
    # Membership is validated separately by the session map. Adding a favorite
    # must not discard already confirmed symbols with the same settings/close.
    settings = [asdict(strategy), history_days, auto_adjust, mode, "radar-close-circuit-v1"]
    return sha256(json.dumps(settings, sort_keys=True).encode()).hexdigest()


def save_checkpoint(journal, review):
    if not journal.save_radar_review_checkpoint(
        review.checkpoint(), expected_revision=review.revision - 1 or None,
    ):
        raise JournalStorageError("La revisión se ha actualizado desde otra sesión.")


def pause_cycle(journal, run_id, now):
    """Pause only the shown run, preserving every confirmed outcome."""
    for _ in range(3):
        review = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
        if not review or review.run_id != run_id or review.paused or not review.pending:
            return review
        try:
            paused = review.pause(now)
            save_checkpoint(journal, paused)
            return paused
        except JournalStorageError:
            continue
    raise JournalStorageError("No se pudo confirmar la pausa de la revisión.")


def release_interrupted_block(journal, claimed):
    """Release our unfinished lease without overwriting a concurrent pause."""
    try:
        save_checkpoint(journal, claimed.release())
    except (JournalStorageError, ValueError):
        latest = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
        if latest and latest.paused and latest.run_id == claimed.run_id and latest.worker == claimed.worker:
            save_checkpoint(journal, latest.release())


def new_cycle(journal, review, universe, *, now, strategy, history_days, auto_adjust,
              mode="analysis", refresh=False, retry_codes=()):
    tickers = merge_analysis_ticker_sources(universe)
    if not tickers or (review and review.busy(now)):
        return review
    sessions = published_sessions(tickers, now)
    context = radar_context(strategy, history_days, auto_adjust, mode)
    synchronized = review and review.sessions == sessions and review.context == context
    if synchronized and not retry_codes and (review.pending or not refresh):
        return review
    kept, failed_at = {}, {}
    if not refresh and review and review.sessions and review.context == context:
        unchanged = {t for t in tickers if t in review.sessions and review.sessions[t] == sessions[t]}
        kept = {t: result for t, result in review.outcomes.items() if t in unchanged}
        failed_at = {t: stamp for t, stamp in review.failed_at.items() if t in unchanged}
        # Older v1 checkpoints only knew the run's start. Preserve that
        # approximation across venue changes until the symbol is attempted.
        for ticker in review.retryable:
            if ticker in unchanged:
                failed_at.setdefault(ticker, review.started_at)
    retries = {ticker for ticker, result in kept.items()
               if ticker in failed_at and result.diagnostic_code in retry_codes
               and now - failed_at[ticker] >= RECOVERY_DELAY}
    partial = [t for t in retries if kept[t].diagnostic_code == "fundamentals_incomplete"]
    if partial:
        # A retry for an unrelated price resets review.started_at. Only the
        # age of this instrument's own cached statement can defer its retry.
        try:
            cache = MarketCacheStore(journal)
            for offset in range(0, len(partial), 50):
                for head in cache.heads(partial[offset:offset + 50], kind="fundamentals"):
                    age = pd.Timestamp(now) - pd.Timestamp(head["observed_at"])
                    meta = head["metadata"]
                    if (pd.Timedelta(0) <= age < PARTIAL_FUNDAMENTAL_TTL
                            and meta.get("source_version") == FUNDAMENTAL_SNAPSHOT_VERSION
                            and meta.get("growth_status") != "complete"):
                        retries.discard(head["symbol"])
        except MarketCacheError:
            # Missing cache evidence must not prevent price recovery. The
            # input reader validates every response again before analysis.
            pass
    if synchronized and not refresh and not retries:
        return review
    for ticker in retries:
        del kept[ticker]
    # First attempts precede all retries, including ones queued by a previous
    # worker. Oldest failures first prevents an always-failing head starving
    # the tail when the next turn is also limited to a single batch.
    tickers.sort(key=lambda t: (t in failed_at, failed_at.get(t)))
    if synchronized and review.pending:
        # Keep the identity targeted by the browser's pause button.
        candidate = replace(review, revision=review.revision + 1, worker=None, lease_until=None,
                            tickers=tuple(tickers), outcomes=kept, failed_at=failed_at)
    else:
        candidate = RadarReview.start(tickers, context, now, revision=review.revision + 1 if review else 1,
            mode=mode, sessions=sessions, outcomes=kept, failed_at=failed_at)
    save_checkpoint(journal, candidate)
    return candidate


def portfolio_context(journal):
    """Use the existing portfolio reconciliation; do not write portfolio data."""
    current, opened = read_portfolio_scope(journal)
    assets = current.get("analysis_ticker", []) if not current.empty else opened.get("ticker", [])
    return current, merge_analysis_ticker_sources(value for value in assets if isinstance(value, str))


def _batch_history(journal, tickers, sessions):
    """Share the duplicate check for each session in the reserved block."""
    groups = {}
    for ticker in tickers:
        groups.setdefault(sessions[ticker], []).append(ticker)
    history = {}
    for session, names in groups.items():
        if len(names) < 2:
            continue
        try:
            seen = journal.list_analysis_snapshots_for_sessions([session], tickers=names)
        except (JournalStorageError, ValueError):
            continue
        # Missing keys trigger the original individual read. A truncated group
        # is never evidence that a specific snapshot is absent.
        if not seen.attrs.get("possibly_truncated"):
            for ticker in names:
                history[ticker] = seen if seen.empty else seen.loc[seen["ticker"] == ticker]
    return history


def run_close_batch(journal, review, reader, *, strategy, worker=None, now=None,
                    portfolio=None, progress=None):
    """Independent provider errors commit with the good rows. Storage can retry."""
    clock = now or (lambda: datetime.now(timezone.utc))
    owner = worker or uuid4().hex
    claimed = review.claim(owner, clock())
    save_checkpoint(journal, claimed)
    symbols = claimed.pending[:BATCH_SIZE]
    committed = False

    def stage(symbol, label):
        if progress:
            progress(symbol, label)

    try:
        stage("", "Comprobando cierres guardados")
        observed = reader.read_prices(symbols, stage)
        if review.mode == "analysis":
            reader.read_analysis_inputs(observed, stage)
        stage("", "Guardando avance del bloque")
        outcomes = {}
        for ticker in symbols:
            frame = observed.prices.get(ticker)
            code = observed.diagnostics.get(ticker)
            if frame is None:
                outcomes[ticker] = RadarOutcome("stale" if code == "stale_close" else "no_data",
                    diagnostic_code=code or "missing_completed_close")
            elif frame.index[-1].date().isoformat() != review.sessions[ticker]:
                outcomes[ticker] = RadarOutcome("stale", diagnostic_code="stale_close")
            elif review.mode == "prices":
                persisted = ticker in observed.stored_prices
                outcomes[ticker] = RadarOutcome("price_only" if persisted else "not_saved",
                    price_date=review.sessions[ticker], price_verified=True,
                    diagnostic_code=None if persisted else "storage_failed")
        # Renew the CAS before snapshots, fencing a worker that lost its lease.
        renewed = claimed.claim(owner, clock())
        save_checkpoint(journal, renewed)
        claimed = renewed
        if review.mode == "analysis":
            good = {s: f for s, f in observed.prices.items() if s not in outcomes}
            positions, held = portfolio if portfolio is not None else portfolio_context(journal)
            history = _batch_history(journal, good, review.sessions)
            for ticker, frame in good.items():
                session = review.sessions[ticker]
                info = observed.fundamentals.get(ticker, {})
                stage(ticker, "Calculando el análisis del cierre")
                outcomes[ticker] = _analyze_and_save(journal, ticker, frame, info, reader.references,
                    strategy, positions, held, session, observed.diagnostics.get(ticker), history.get(ticker))
        checkpoint = claimed.release({ticker: outcomes[ticker] for ticker in symbols}, now=clock())
        save_checkpoint(journal, checkpoint)
        committed = True
        return checkpoint, observed
    finally:
        if not committed:
            try:
                release_interrupted_block(journal, claimed)
            except (JournalStorageError, ValueError):
                pass


def _analyze_and_save(journal, ticker, frame, info, references, strategy, positions, held, session, issue,
                      seen=None):
    try:
        normalize_price_frame_units(frame, info.get("currency"), require_verified=True)
    except PriceUnitError:
        # A conflicting company payload cannot contaminate the price or be
        # used for Growth. The technical method still has its verified close.
        info, issue = {}, "currency_mismatch"
    try:
        prepared, rows, fundamentals, valuations, relatives, risks, opportunities = prepare_data(
            {ticker: frame}, {ticker: info}, references, strategy, align_reference_dates=True)
        if ticker not in prepared or pd.Timestamp(rows[0].get("Fecha")).date().isoformat() != session:
            raise ValueError("The method did not read the pinned close.")
        priced = normalized_quote_currency_verified(prepared[ticker])
        rows = _enrich_current_analysis_policy(rows, prepared, {ticker: info}, references, relatives, risks,
            strategy=strategy, position_snapshot=positions, held_tickers=held, align_reference_dates=True)
        policy = rows[0]["Política de análisis"]
        if priced:
            policy = seal_close_policy(policy, prepared[ticker], strategy, ticker, session)
    except (ValueError, KeyError, TypeError, IndexError, AttributeError):
        return RadarOutcome("no_data", price_date=session, price_verified=True,
                            diagnostic_code="analysis_unavailable")
    try:
        if seen is None:
            seen = journal.list_analysis_snapshots_for_sessions([session], tickers=(ticker,))
        if seen.attrs.get("possibly_truncated"):
            raise JournalStorageError("El historial no se pudo verificar completo.")
        persisted = persist_analysis_batch_snapshots(journal, [ticker], prepared, fundamentals,
            valuations, relatives, risks, opportunities, strategy, policy_snapshots={ticker: policy},
            existing_snapshots=seen)
        if not (persisted.saved_count or persisted.existing_tickers):
            raise JournalStorageError("El análisis no se pudo guardar.")
    except (JournalStorageError, ValueError):
        return RadarOutcome("not_saved", price_date=session, price_verified=priced, diagnostic_code="storage_failed")
    fundamental_status = growth_fundamental_status(info)
    reference = references.get(benchmark_for_ticker(ticker))
    has_reference = (reference is not None and not reference.empty and
                     reference.index[0].date().isoformat() <= session)
    complete = priced and issue != "storage_failed" and fundamental_status == "complete" and has_reference and all(
        policy.get(method, {}).get("data_status") == "complete" for method in ("primary", "comparative")
    )
    return RadarOutcome("complete" if complete else "partial", fundamental_status, session,
        policy["snapshot_id"], None if complete else
        "currency_unverified" if not priced else issue or
        ("fundamentals_incomplete" if fundamental_status != "complete" else
         "reference_unavailable" if not has_reference else "analysis_partial"), priced)


def seal_close_policy(policy, frame, strategy, ticker, session):
    """Same identity for saving and for the optional, exact combined reading."""
    signal = evaluate_latest_signal(frame, strategy, ticker=ticker)
    if signal.as_of.date().isoformat() != session:
        raise ValueError("The method did not read the pinned close.")
    sealed = {**policy, "closed_price_validation": {"session": session, "contract": "completed-daily-v1"},
        "technical_entry": {"score": signal.score, "reading": signal.label,
            "reason": "; ".join(signal.positive_factors[:2]) or signal.explanation or signal.label}}
    sealed["snapshot_id"] = _snapshot_id(sealed)
    return sealed


def scheduled_cycle(journal, *, now=None, max_batches=32, time_budget=900,
                    reader_factory=RadarInputReader, monotonic=None):
    """Continue without a browser. Reuse earlier venues' confirmed outcomes."""
    from time import monotonic as wall_clock

    clock = now or (lambda: datetime.now(timezone.utc))
    monotonic = monotonic or wall_clock
    deadline = monotonic() + time_budget
    instant = clock()
    review = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    tickers = market_universe(journal, limit=1000)
    if not tickers or (review and review.busy(instant)):
        return review
    if review and review.paused:
        # This stop applies to the current sweep, not to the scheduler forever.
        # Do not mistake a close already passed at the time of pause for a new one.
        if review.paused_at is None:
            return review
        at_pause = published_sessions(tickers, review.paused_at)
        current = published_sessions(tickers, instant)
        if not any(day and day > (at_pause[ticker] or day) for ticker, day in current.items()):
            return review
        # A new closing session may start another cycle. It must not continue
        # the previous paused run even when an older context is still present.
    strategy = StrategyConfig()
    context = radar_context(strategy, DEFAULT_HISTORY_DAYS, True, "analysis")
    if (review and review.pending and review.context != context
            and instant - review.started_at < timedelta(minutes=45)):
        return review
    # Build one bounded queue per invocation, even if a previous worker left
    # it half full. A newly failed symbol cannot re-enter this same turn.
    try:
        retry_codes = RECOVERY_CODES if max_batches > 0 and monotonic() < deadline else ()
        review = new_cycle(journal, review, tickers, now=instant, strategy=strategy,
            history_days=DEFAULT_HISTORY_DAYS, auto_adjust=True, retry_codes=retry_codes)
        if not review or review.paused or not review.pending or max_batches <= 0 or monotonic() >= deadline:
            return review
        reader = reader_factory(journal, now=review.started_at, history_days=DEFAULT_HISTORY_DAYS, auto_adjust=True)
        portfolio = portfolio_context(journal)
        for _ in range(max_batches):
            if not review.pending or monotonic() >= deadline:
                break
            review, _ = run_close_batch(journal, review, reader, strategy=strategy,
                                        now=clock, portfolio=portfolio)
    except JournalStorageError:
        concurrent = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
        if concurrent and (not review or concurrent.revision > review.revision):
            # A pause or another worker may win even the initial requeue CAS.
            # Never repeat a block from our now-stale copy of the queue.
            return concurrent
        raise
    return review
