"""Cache-first daily inputs for Radar. Provider workers never write to storage."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from datetime import timedelta
from functools import partial
from threading import BoundedSemaphore

import pandas as pd

from src.data_loader import (FUNDAMENTAL_SNAPSHOT_VERSION, download_fundamental_snapshot,
                             download_prices, fundamental_symbol_matches)
from src.data_sources import benchmark_for_ticker, sector_benchmark
from src.growth_momentum import growth_fundamental_status
from src.hourly_market_refresh import _json_value, fundamental_metadata
from src.hourly_market_schedule import (
    DAILY_CLOSE_PUBLICATION_MARGIN, DailyPriceValidationError, _calendar,
    validated_completed_daily_prices,
)
from src.market_cache import MarketCacheError, MarketCacheStore, decode_prices, encode_prices
from src.price_units import normalize_price_frame_units
from src.radar_review import DIAGNOSTICS

PROVIDER_TIMEOUT = 24.0
FUNDAMENTAL_TTL = pd.Timedelta(hours=24)
PARTIAL_FUNDAMENTAL_TTL = pd.Timedelta(hours=4)
_WORKERS = 8
_POOL = ThreadPoolExecutor(max_workers=_WORKERS, thread_name_prefix="radar-input")
_SLOTS = BoundedSemaphore(_WORKERS)


def published_sessions(tickers, now) -> dict[str, str | None]:
    """Freeze each venue's publication cutoff; no assumption of a US session."""
    clock = pd.Timestamp(now)
    if pd.isna(clock) or clock.tzinfo is None:
        raise ValueError("Radar needs an aware observation clock.")
    venues = {}
    sessions = {}
    for symbol in tickers:
        calendar = _calendar(symbol)
        if calendar is None:
            sessions[symbol] = None
            continue
        if calendar.name not in venues:
            dates = calendar.schedule.index[calendar.schedule["close"] + DAILY_CLOSE_PUBLICATION_MARGIN <= clock]
            venues[calendar.name] = dates[-1].date().isoformat() if len(dates) else None
        sessions[symbol] = venues[calendar.name]
    return sessions


def _bounded(tasks, timeout):
    """Keep both running calls and submissions bounded after provider stalls."""
    futures, errors, values = {}, {}, {}
    for symbol, task in tasks.items():
        if not _SLOTS.acquire(blocking=False):
            errors[symbol] = "provider_busy"
            continue
        try:
            future = _POOL.submit(task)
        except Exception:
            _SLOTS.release()
            raise
        future.add_done_callback(lambda _: _SLOTS.release())
        futures[future] = symbol
    done, pending = wait(futures, timeout=timeout)
    for future in pending:
        future.cancel()
        errors[futures[future]] = "provider_timeout"
    for future in done:
        symbol = futures[future]
        try:
            values[symbol] = future.result()
        except Exception as exc:
            code = getattr(exc, "code", "provider_unavailable")
            errors[symbol] = code if code in DIAGNOSTICS else "provider_unavailable"
    return values, errors


def _checked(symbol, frame, clock, adjusted, prior_currency=None):
    observed_symbol = frame.attrs.get("ticker")
    if observed_symbol is not None and str(observed_symbol).upper() != symbol:
        raise DailyPriceValidationError("Mismatched instrument", code="instrument_mismatch")
    if frame.attrs.get("auto_adjust") is not adjusted:
        raise DailyPriceValidationError("Unverified adjustment basis", code="adjustment_unverified")
    if prior_currency:
        # A conflicting listing must not look like a retryable adjustment gap.
        # Check only the unit metadata here; never scale unvalidated prices.
        unit = normalize_price_frame_units(frame.iloc[:0, :0], None, require_verified=True)
        if unit.attrs["display_currency"] != prior_currency:
            raise DailyPriceValidationError("Mismatched listing currency", code="currency_mismatch")
    frame = validated_completed_daily_prices(symbol, frame, now=clock)
    normalized = normalize_price_frame_units(frame, None, require_verified=True)
    # Keep exact dates. An exchange-specific pandas CustomBusinessDay
    # serializes as "C" without its holidays, which is not round-trippable.
    frame.index = pd.DatetimeIndex(frame.index, freq=None)
    return frame, normalized


@dataclass
class RadarInputs:
    prices: dict = field(default_factory=dict)
    fundamentals: dict = field(default_factory=dict)
    diagnostics: dict = field(default_factory=dict)
    stored_prices: set = field(default_factory=set)


class RadarInputReader:
    """One bounded run, with reference reuse across analysis blocks."""

    def __init__(self, journal, *, now, history_days, auto_adjust, timeout=PROVIDER_TIMEOUT,
                 price_loader=None, fundamental_loader=None, observed_clock=None):
        self.store = MarketCacheStore(journal)
        self.now = pd.Timestamp(now).tz_convert("UTC")
        self.start = self.now.date() - timedelta(days=max(2, history_days))
        self.auto_adjust = auto_adjust
        self.timeout = timeout
        self.price_loader = price_loader or partial(download_prices, require_chart_metadata=True)
        self.fundamental_loader = fundamental_loader or download_fundamental_snapshot
        self.observed_clock = observed_clock or (lambda: pd.Timestamp.now(tz="UTC"))
        self.reference_attempts = set()
        self.references = {}

    def read_prices(self, tickers, progress=None):
        result = RadarInputs()
        targets = published_sessions(tickers, self.now)
        tasks = {}
        saved = {row["symbol"]: row for row in self.store.read_many("prices", tickers)}

        def fetch(symbol, target, currency):
            cutoff = pd.Timestamp(target).date()
            frame = self.price_loader(symbol, self.start, cutoff, auto_adjust=self.auto_adjust,
                validator=lambda ticker, frame: _checked(
                    ticker, frame, self.now, self.auto_adjust, currency)[0], prefer_metadata=True)
            return _checked(symbol, frame, self.now, self.auto_adjust, currency)

        for symbol, target in targets.items():
            if target is None:
                result.diagnostics[symbol] = "unsupported_market"
                continue
            row = saved.get(symbol)
            meta = row["metadata"] if row else {}
            currency = meta.get("quote", {}).get("currency")
            if row and meta.get("completed_price_date") == target and meta.get("auto_adjust") is self.auto_adjust:
                try:
                    stamp = pd.Timestamp(row["observed_at"])
                    frame = decode_prices(row["payload"])
                    identity = frame.attrs.get("ticker")
                    if identity and identity.upper() != symbol:
                        raise ValueError("Wrong instrument")
                    # A previously observed live bar cannot become a final
                    # close just because somebody opens the app the next day.
                    sliced = frame.loc[frame.index.date <= pd.Timestamp(target).date()]
                    covered = (pd.Timestamp(meta.get("requested_history_start") or
                                            meta["history_start"]).date())
                    if (stamp > self.observed_clock() or not len(sliced) or
                            covered > self.start + timedelta(days=7)):
                        raise ValueError("Wrong time range")
                    verified, _ = _checked(symbol, sliced, min(stamp, self.now), self.auto_adjust, currency)
                    if verified.index[-1].date().isoformat() != target:
                        raise ValueError("Wrong session")
                    verified = verified.loc[verified.index.date >= self.start]
                    result.prices[symbol] = verified
                    result.stored_prices.add(symbol)
                    continue
                except (KeyError, ValueError, TypeError, AttributeError):
                    pass
            tasks[symbol] = lambda s=symbol, t=target, c=currency: fetch(s, t, c)
        if progress and tasks:
            progress("", f"Consultando {len(tasks)} cierres que faltan")
        values, failures = _bounded(tasks, self.timeout)
        result.diagnostics.update(failures)
        if progress and values:
            progress("", "Guardando cierres validados")
        for symbol, (frame, normalized) in values.items():
            result.prices[symbol] = frame
            # The shared indicative cache has only one adjustment basis.
            # Never replace its default adjusted history with a custom input.
            if not self.auto_adjust:
                continue
            previous = saved.get(symbol)
            if previous and pd.Timestamp(previous["observed_at"]) > self.now:
                # Another worker observed a newer market state during this
                # run. Keep its cache, unless it contains the same exact close.
                prior = previous["metadata"].get("quote", {}).get("price_date")
                if prior and prior > targets[symbol]:
                    result.diagnostics[symbol] = "storage_failed"
                    continue
            meta = {
                "auto_adjust": self.auto_adjust, "adjustment_status": frame.attrs.get("adjustment_status"),
                "interval": "1d", "history_start": frame.index[0].isoformat(),
                "requested_history_start": self.start.isoformat(),
                "history_end": frame.index[-1].isoformat(), "rows": len(frame),
                "completed_price_date": targets[symbol],
                "source": str(frame.attrs.get("provider") or "Fuente declarada"),
                "quote": {"price": float(normalized.close.iloc[-1]),
                    "currency": normalized.attrs["display_currency"],
                    "price_date": targets[symbol], "time_precision": "session_date_only",
                    "indicative": True, "source": str(frame.attrs.get("provider") or "Fuente declarada")},
            }
            try:
                if self.store.put("prices", symbol, encode_prices(frame), meta,
                                  observed_at=self.observed_clock()):
                    result.stored_prices.add(symbol)
                else:
                    result.diagnostics[symbol] = "storage_failed"
            except MarketCacheError:
                result.diagnostics[symbol] = "storage_failed"
        return result

    def read_analysis_inputs(self, result, progress=None):
        tasks = {}
        for row in self.store.read_many("fundamentals", result.prices):
            stamp = pd.Timestamp(row["observed_at"])
            info = row["payload"]
            if not isinstance(info, dict) or not fundamental_symbol_matches(row["symbol"], info):
                continue
            status = growth_fundamental_status(info)
            ttl = FUNDAMENTAL_TTL if status == "complete" else PARTIAL_FUNDAMENTAL_TTL
            if (pd.Timedelta(0) <= self.observed_clock() - stamp < ttl
                    and row["metadata"].get("source_version") == FUNDAMENTAL_SNAPSHOT_VERSION
                    and info.get("_snapshot_version", FUNDAMENTAL_SNAPSHOT_VERSION) == FUNDAMENTAL_SNAPSHOT_VERSION
                    and not info.get("_fundamental_error")):
                result.fundamentals[row["symbol"]] = info
        for symbol in result.prices.keys() - result.fundamentals.keys():
            tasks[symbol] = lambda s=symbol: self.fundamental_loader(s)
        if progress and tasks:
            progress("", f"Consultando fundamentales que faltan ({len(tasks)})")
        values, failures = _bounded(tasks, self.timeout)
        for symbol, code in failures.items():
            result.diagnostics.setdefault(symbol, code)
        for symbol, info in values.items():
            if not isinstance(info, dict) or info.get("_fundamental_error"):
                result.diagnostics.setdefault(symbol, "fundamentals_incomplete")
                continue
            if not fundamental_symbol_matches(symbol, info):
                result.diagnostics.setdefault(symbol, "instrument_mismatch")
                continue
            result.fundamentals[symbol] = info
            try:
                if not self.store.put("fundamentals", symbol, _json_value(info), fundamental_metadata(info),
                        observed_at=self.observed_clock()):
                    result.diagnostics.setdefault(symbol, "storage_failed")
            except (MarketCacheError, ValueError, TypeError):
                result.diagnostics.setdefault(symbol, "storage_failed")
        references = {benchmark_for_ticker(symbol) for symbol in result.prices}
        references.update(filter(None, (sector_benchmark(info.get("sector"), symbol)
                                       for symbol, info in result.fundamentals.items())))
        for symbol in references.intersection(result.prices):
            self.references[symbol] = result.prices[symbol]
            self.reference_attempts.add(symbol)
        outstanding = sorted(references - self.reference_attempts)
        for offset in range(0, len(outstanding), _WORKERS):
            batch = outstanding[offset:offset + _WORKERS]
            if progress:
                progress("", "Validando referencias de mercado")
            observed = self.read_prices(batch, progress)
            self.references.update(observed.prices)
            self.reference_attempts.update(batch)
        return result
