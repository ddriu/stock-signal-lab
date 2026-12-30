"""Synthetic end-to-end close circuit; real SQLite, no provider/SMTP accounts."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from threading import Event
from time import perf_counter, sleep
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from config import StrategyConfig
from scripts import run_stock_close_digest as stock_mail
from scripts.run_stock_close_digest import closing_target, deliver_owner
from src.alerts import normalize_alert_preferences
from src.analysis_policy import encode_policy_note
from src.digest_methods import method_sections
from src.daily_digest import build_daily_score_report, render_daily_score_email
from src.hourly_market_schedule import _calendar
from src.journal import TradingJournal
from src.market_cache import MarketCacheStore
from src.radar_cycle import new_cycle, pause_cycle, run_close_batch, save_checkpoint, scheduled_cycle
from src.radar_inputs import RadarInputReader, published_sessions
from src.radar_review import RadarOutcome, RadarReview
from src.saved_close_report import build_saved_close_report
from src.saved_digest_delivery import send_saved_close_digest
from src.supabase_journal import JournalStorageError


def test_december_2_missing_close_is_pending_without_a_delivery_claim(tmp_path):
    clock = "2026-12-02T21:42:30Z"
    journal = TradingJournal(tmp_path / "dec2.sqlite", owner="qa")
    journal.save_alert_preferences(normalize_alert_preferences(
        owner="qa", enabled=True, email="qa@example.invalid",
    ))
    report = build_saved_close_report(pd.DataFrame(), favorite_tickers=["SYNTH"],
                                      reference_time=clock)
    assert report["saved_close_report"]["status"] == "blocked"
    journal.save_daily_score_report(report)

    def forbidden(*args):
        raise AssertionError("No report delivery or claim without usable data")

    journal.claim_daily_digest = forbidden
    result = send_saved_close_digest(journal, report_id=report["report_id"],
        expected_session="2026-12-02", reference_time=clock, sender=forbidden)
    assert result.status == "pending_data"


def fixture_history(symbol, start, end, *, auto_adjust=True, **_):
    dates = _calendar(symbol).sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    values = np.linspace(80.0, 100.0, len(dates))
    frame = pd.DataFrame({"open": values - 0.1, "high": values + 1, "low": values - 1,
                          "close": values, "volume": 1_000_000}, index=dates)
    frame.attrs.update(provider="QA sintético", auto_adjust=auto_adjust, ticker=symbol,
        quote_currency="GBp" if symbol.endswith(".L") else "EUR" if symbol.endswith(".MC") else "USD",
        adjustment_status="provider_confirmed")
    return frame


def test_180_mixed_market_price_update_resumes_and_does_not_repeat(tmp_path):
    clock = pd.Timestamp("2026-12-02T18:09:00Z").to_pydatetime()
    universe = [f"QA{index:03d}{('', '.L', '.MC')[index % 3]}" for index in range(178)]
    universe += ["BROKEN", "UNKNOWN.MU"]
    calls = Counter()
    def price(symbol, *args, **kwargs):
        calls[symbol] += 1
        sleep(0.013)
        if symbol == "BROKEN":
            raise RuntimeError("Simulated outage")
        return fixture_history(symbol, *args, **kwargs)

    def forbidden(*args, **kwargs):
        pytest.fail("The price-only update must not request fundamentals")

    path = tmp_path / "large.sqlite"
    first = TradingJournal(path, owner="qa")
    cfg = dict(now=clock, history_days=370, auto_adjust=True)
    strategy = StrategyConfig()
    begun = perf_counter()
    review = new_cycle(first, None, universe, strategy=strategy, mode="prices", **cfg)
    reader = RadarInputReader(first, **cfg, price_loader=price, fundamental_loader=forbidden,
                              observed_clock=lambda: clock)
    review, _ = run_close_batch(first, review, reader, strategy=strategy, now=lambda: clock)
    first_progress = perf_counter() - begun
    confirmed = tuple(review.outcomes)
    assert len(confirmed) == 6 and all(calls[key] == 1 for key in confirmed)
    assert set(review.sessions.values()) == {"2026-12-01", "2026-12-02", None}
    assert review.sessions["QA001.L"] == "2026-12-02"
    assert review.sessions["QA000"] == "2026-12-01"
    # No in-memory continuation: use a different worker and journal object.
    second = TradingJournal(path, owner="qa")
    reopened = RadarReview.from_checkpoint(second.get_radar_review_checkpoint())
    assert reopened == review
    reader = RadarInputReader(second, **cfg, price_loader=price, fundamental_loader=forbidden,
                              observed_clock=lambda: clock)
    while reopened.pending:
        reopened, _ = run_close_batch(second, reopened, reader, strategy=strategy, now=lambda: clock)
    elapsed = perf_counter() - begun
    assert len(reopened.outcomes) == 180
    assert all(calls[key] == 1 for key in confirmed)
    assert reopened.outcomes["BROKEN"].diagnostic_code == "provider_unavailable"
    assert reopened.outcomes["UNKNOWN.MU"].diagnostic_code == "unsupported_market"
    assert len(MarketCacheStore(second).heads(kind="prices")) == 178
    assert second.list_analysis_snapshots().empty
    # A new review of the SAME closes reads saved histories, no quote calls.
    checkpoint = new_cycle(second, reopened, universe, strategy=strategy,
                           mode="prices", refresh=True, **cfg)
    prior = dict(calls)
    run_close_batch(second, checkpoint, reader, strategy=strategy, now=lambda: clock)
    assert calls == prior
    assert TradingJournal(tmp_path / "qa2.sqlite", owner="qa2").get_radar_review_checkpoint() is None
    print(f"QA 180 · primer avance durable {first_progress:.3f}s · total {elapsed:.3f}s (simulado)")


def test_pause_preserves_committed_block_and_waits_until_new_close(tmp_path):
    clock = pd.Timestamp("2026-12-02T18:09:00Z").to_pydatetime()
    later = pd.Timestamp("2026-12-02T19:09:00Z").to_pydatetime()
    path = tmp_path / "pause.sqlite"
    journal = TradingJournal(path, owner="qa")
    symbols = [f"QA{index:03d}" for index in range(12)]
    for symbol in symbols:
        journal.add_favorite(symbol, recorded_by=journal.owner)
    examined = []
    def price(ticker, *args, **kwargs):
        examined.append(ticker)
        return fixture_history(ticker, *args, **kwargs)
    cfg = dict(now=clock, history_days=370, auto_adjust=True)
    strategy = StrategyConfig()
    review = new_cycle(journal, None, symbols, strategy=strategy, mode="prices", **cfg)
    reader = RadarInputReader(journal, **cfg, price_loader=price, observed_clock=lambda: clock)
    review, _ = run_close_batch(journal, review, reader, strategy=strategy, now=lambda: clock)
    first = set(examined)
    second = TradingJournal(path, owner=journal.owner)
    paused = pause_cycle(second, review.run_id, later)
    assert paused.paused and paused.outcomes == review.outcomes
    with pytest.raises(ValueError):
        paused.claim("a" * 32, later)
    returned = scheduled_cycle(second, now=lambda: later,
        reader_factory=lambda *a, **k: pytest.fail("No download on the paused close"))
    assert returned == paused
    after_close = pd.Timestamp("2026-12-02T21:40:00Z").to_pydatetime()
    next_cycle = scheduled_cycle(second, now=lambda: after_close, max_batches=0,
        reader_factory=lambda *a, **k: reader)
    assert not next_cycle.paused and next_cycle.run_id != paused.run_id
    # A separate saved database state proves explicit continuation as well.
    restored = RadarReview.from_checkpoint({**paused.checkpoint(), "revision": next_cycle.revision + 1})
    save_checkpoint(second, restored)
    resumed = restored.resume(later)
    save_checkpoint(second, resumed)
    completed, _ = run_close_batch(second, resumed, reader, strategy=strategy, now=lambda: later)
    assert not completed.pending
    assert first.isdisjoint(examined[6:])


def test_pause_from_another_session_fences_an_inflight_block_and_releases_lease(tmp_path):
    path = tmp_path / "pause-inflight.sqlite"
    journal = TradingJournal(path, owner="qa")
    clock = pd.Timestamp("2026-12-02T18:09:00Z").to_pydatetime()
    cfg = dict(now=clock, history_days=370, auto_adjust=True)
    strategy = StrategyConfig()
    review = new_cycle(journal, None, ["QA1"], strategy=strategy, mode="prices", **cfg)

    def prices(ticker, *args, **kwargs):
        other = TradingJournal(path, owner="qa")
        paused = pause_cycle(other, review.run_id, clock)
        assert paused.paused and paused.busy(clock)
        return fixture_history(ticker, *args, **kwargs)

    reader = RadarInputReader(journal, **cfg, price_loader=prices, observed_clock=lambda: clock)
    with pytest.raises(JournalStorageError):
        run_close_batch(journal, review, reader, strategy=strategy, now=lambda: clock)
    paused = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    assert paused.paused and not paused.busy(clock)
    assert not paused.outcomes and paused.pending == ("QA1",)


def test_slow_provider_isolated_and_storage_is_distinguished(tmp_path, monkeypatch):
    clock = pd.Timestamp("2026-12-02T23:06:00Z").to_pydatetime()
    gate = Event()
    def price(symbol, *args, **kwargs):
        if symbol == "SLOW":
            gate.wait(timeout=2)
        return fixture_history(symbol, *args, **kwargs)
    journal = TradingJournal(tmp_path / "slow.sqlite", owner="qa")
    reader = RadarInputReader(journal, now=clock, history_days=370, auto_adjust=True,
        timeout=0.15, observed_clock=lambda: clock, price_loader=price)
    original = reader.store.put

    def save(kind, symbol, *args, **kwargs):
        if symbol == "WRITEFAIL":
            from src.market_cache import MarketCacheError
            raise MarketCacheError("Synthetic")
        return original(kind, symbol, *args, **kwargs)
    monkeypatch.setattr(reader.store, "put", save)
    try:
        result = reader.read_prices(["SLOW", "OK", "WRITEFAIL"])
        assert result.diagnostics == {"SLOW": "provider_timeout", "WRITEFAIL": "storage_failed"}
        assert result.stored_prices == {"OK"}
        assert "WRITEFAIL" in result.prices
    finally:
        gate.set()


def test_scheduled_analysis_uses_latest_market_closes_and_preserves_confirmations(tmp_path):
    utc = timezone.utc
    before_us = datetime(2026, 12, 2, 18, 30, tzinfo=utc)
    after_us = datetime(2026, 12, 2, 22, 30, tzinfo=utc)
    journal = TradingJournal(tmp_path / "no-browser.sqlite", owner="qa")
    for symbol in ("QATEST", "QATEST.L", "QATEST.MC"):
        journal.add_favorite(symbol, recorded_by=journal.owner)
    calls = []
    def reader_factory(journal, *, now, **kwargs):
        def prices(symbol, *args, **kwargs):
            calls.append(symbol)
            return fixture_history(symbol, *args, **kwargs)
        return RadarInputReader(journal, now=now, observed_clock=lambda: now, price_loader=prices,
            fundamental_loader=lambda symbol: {"symbol": symbol, "sector": "Technology"}, **kwargs)

    first = scheduled_cycle(journal, now=lambda: before_us, reader_factory=reader_factory)
    assert not first.pending
    assert all(result.price_verified for result in first.outcomes.values())
    assert all(result.status == "partial" for result in first.outcomes.values())
    written = journal.list_analysis_snapshots()
    assert len(written) == 3 and written["created_at"].str.endswith("+00:00").all()
    second = scheduled_cycle(journal, now=lambda: after_us, reader_factory=reader_factory)
    assert not second.pending and second.run_id != first.run_id
    assert second.outcomes["QATEST"].price_date == "2026-12-02"
    assert second.outcomes["QATEST.L"] == first.outcomes["QATEST.L"]
    assert second.outcomes["QATEST.MC"] == first.outcomes["QATEST.MC"]
    assert calls.count("QATEST.MC") == 1 and calls.count("QATEST.L") == 1
    assert len(journal.list_analysis_snapshots()) == 4


def _observation(symbol, *, day="2026-12-02", technical="Vigilar",
                 growth="Vigilar", held=False, quality=True):
    policy = {
        "policy_version": "dual_strategy_v1", "snapshot_method": "dual",
        "ticker": symbol, "as_of": day, "source": "QA sintético", "price": 100, "currency": "USD",
        "primary": {"strategy_id": "growth_momentum", "score": 82 if growth == "Entrada fuerte" else 54,
                    "status": growth, "data_status": "complete", "positive_factors": ["Ingresos mejoran"]},
        "comparative": {"data_status": "complete", "quality_score": 70, "valuation_score": 55,
                        "risk_score": 61, "reading": "Comparación de calidad, valoración y riesgo."},
        "position": {"held": held}, "data_quality": {"block_entry": not quality, "reasons": []},
        "closed_price_validation": {"session": day, "contract": "completed-daily-v1"},
        "technical_entry": {"score": 81 if technical == "Entrada fuerte" else 55,
                            "reading": technical, "reason": "Fuerza sobre su media"},
    }
    return {"ticker": symbol, "analyzed_at": day, "created_at": day + "T21:40:00Z",
            "price": 100, "note": encode_policy_note("QA", policy),
            "entry_score": policy["technical_entry"]["score"], "entry_label": technical}


def test_method_scores_are_independent_with_pending_and_held_separated():
    rows = [_observation("TECH", technical="Entrada fuerte"),
            _observation("GROWTH", growth="Entrada fuerte"),
            _observation("PENDING", growth="Entrada fuerte", quality=False),
            _observation("HOLD", technical="Entrada fuerte", held=True),
            _observation("FOLLOWT", technical="Vigilancia"),
            _observation("FOLLOWG", growth="Entrada candidata")]
    report = build_daily_score_report(pd.DataFrame(rows),
        tickers=["TECH", "GROWTH", "PENDING", "HOLD", "FOLLOWT", "FOLLOWG", "MISSING"], held_tickers=["HOLD"],
        as_of="2026-12-02", reference_time="2026-12-02T22:42:00Z", include_methods=True)
    technical, growth, thesis = method_sections(report["rows"])
    assert [row["ticker"] for row in technical["featured"]] == ["TECH"]
    assert [row["ticker"] for row in growth["featured"]] == ["GROWTH"]
    assert [row["ticker"] for row in growth["pending"]] == ["PENDING"]
    assert [row["ticker"] for row in technical["held"]] == ["HOLD"]
    assert "faltan 2" in growth["coverage"]
    assert "No es una señal de entrada" in thesis["coverage"]
    title, plain, html = render_daily_score_email(report)
    assert "cobertura parcial" in title
    strong, _, remainder = plain.partition("Seguimiento · no son entradas fuertes")
    followup, _, remainder = remainder.partition("Datos pendientes de verificar")
    missing, _, remainder = remainder.partition("Largo plazo · tesis y valoración")
    thesis, _, portfolio = remainder.partition("Tu cartera · no son entradas nuevas")
    assert "TECH · 81/100 · 2026-12-02" in strong
    assert "GROWTH · 82/100 · 2026-12-02" in strong
    assert all(value not in strong for value in ("FOLLOWT", "FOLLOWG", "PENDING", "HOLD"))
    assert "FOLLOWT" in followup and "FOLLOWG" in followup and "PENDING" not in followup
    assert "Por comprobar: PENDING" in missing and "PENDING · 82/100" not in missing
    assert "No es una señal de entrada" in thesis
    assert "HOLD" in portfolio
    labels = ["Entradas fuertes verificadas", "Seguimiento · no son entradas fuertes",
              "Datos pendientes de verificar", "Largo plazo · tesis y valoración",
              "Tu cartera · no son entradas nuevas"]
    html_order = [html.index(label) for label in labels]
    assert html_order == sorted(html_order)
    assert "Señales fuertes pendientes de verificar" not in html


@pytest.mark.parametrize(("clock", "status"),
    [("2026-12-02T21:12:00Z", "pending_publication"),
     ("2026-12-02T21:42:30Z", "due"), ("2026-12-06T09:00:00Z", "omitted_no_recent_session"),
     ("2026-11-28T07:00:00Z", "due")])
def test_session_uses_actual_exchange_close_and_bounded_recovery(clock, status):
    assert closing_target(clock)[0] == status


@pytest.mark.parametrize("confirm_fails", [False, True])
def test_stock_zero_entries_delivered_even_if_arena_policy_unreadable(tmp_path, monkeypatch, confirm_fails):
    clock = pd.Timestamp("2026-12-03T08:00:00Z").to_pydatetime()
    path = tmp_path / "stock-mail.sqlite"
    journal = TradingJournal(path, owner="qa")
    journal.add_favorite("WAITING", recorded_by=journal.owner)
    journal.save_alert_preferences(normalize_alert_preferences(owner=journal.owner,
        email="qa@example.invalid", enabled=True))
    observation = _observation("WAITING")
    journal.add_analysis_snapshot(**{key: value for key, value in observation.items() if key != "created_at"},
        opportunity_score=None, company_score=None, valuation_score=None,
        relative_score=None, risk_score=None, opportunity_label="", position_label="")
    # Real SQLite observation, seeded to represent the input of the delayed run.
    with journal._connect() as connection:
        connection.execute("UPDATE analysis_snapshots SET created_at=?", (observation["created_at"],))
    monkeypatch.setattr(journal, "get_arena_universe_policy", lambda: pytest.fail("Stock does not need Arena"))
    if confirm_fails:
        def fail(*args, **kwargs):
            raise OSError("Synthetic failure after SMTP DATA acceptance")
        monkeypatch.setattr(journal, "finish_daily_digest", fail)
    captured = []
    def sender(*args):
        captured.append(args)
        return SimpleNamespace(status="smtp_accepted")
    assert deliver_owner(journal, None, now=clock, sender=sender) == (
        "accepted_unconfirmed" if confirm_fails else "smtp_accepted")
    assert "0 entradas fuertes verificadas entre 1 valor evaluado" in captured[0][2]
    assert "2026-12-02" in captured[0][1]
    assert deliver_owner(TradingJournal(path, owner="qa"), None, now=clock, sender=sender) == (
        "unconfirmed_not_retried" if confirm_fails else "accepted_previously")
    assert len(captured) == 1
    assert journal.get_latest_daily_score_report(for_arena=True) is None


@pytest.mark.parametrize("with_observations", [True, False])
def test_friday_pending_review_recovers_within_same_run_without_duplicate(
        tmp_path, monkeypatch, capsys, with_observations):
    session = "2026-12-11"
    clock = datetime.fromisoformat("2026-12-12T12:28:33+00:00")
    owner = "qa"
    journal = TradingJournal(tmp_path / "friday-mail.sqlite", owner=owner)
    preference = normalize_alert_preferences(owner=owner, email="qa@example.invalid", enabled=True)
    journal.save_alert_preferences(preference)
    tickers = [f"QA{i:03}" for i in range(178)]
    for ticker in tickers:
        journal.add_favorite(ticker, recorded_by=owner)
    outcomes = {
        ticker: RadarOutcome("complete", "complete", session, price_verified=True)
        for ticker in tickers[:106]
    }
    outcomes.update({
        ticker: RadarOutcome("partial", "partial", session, price_verified=True)
        for ticker in tickers[106:110]
    })
    outcomes.update({ticker: RadarOutcome("no_data") for ticker in tickers[110:128]})
    for ticker in (tickers[:110] if with_observations else ()):
        observation = _observation(ticker, day=session)
        journal.add_analysis_snapshot(
            **{name: value for name, value in observation.items() if name != "created_at"},
            opportunity_score=None, company_score=None, valuation_score=None,
            relative_score=None, risk_score=None, opportunity_label="", position_label="",
        )
    with journal._connect() as connection:
        connection.execute("UPDATE analysis_snapshots SET created_at=?", (session + "T21:40:00Z",))
    review = RadarReview.start(
        tickers, "a" * 64, datetime.fromisoformat(session + "T22:22:43+00:00"),
        sessions=dict.fromkeys(tickers, session), outcomes=outcomes,
    )
    save_checkpoint(journal, review)
    assert len(review.pending) == 50 and review.lease_until is None

    mail, waits = [], []
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    def sender(*args):
        mail.append(args)
        return SimpleNamespace(status="smtp_accepted")

    def wait(seconds):
        nonlocal clock
        assert not mail
        waits.append(seconds)
        clock += timedelta(seconds=seconds)

    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", owner)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setattr(stock_mail, "datetime", Clock)
    monkeypatch.setattr(stock_mail, "sleep", wait, raising=False)
    monkeypatch.setattr(stock_mail, "load_supabase_config", lambda: True)
    group = SimpleNamespace(list_enabled_alert_preferences=lambda: [preference])
    monkeypatch.setattr(stock_mail, "create_journal", lambda scope: journal if scope == owner else group)
    monkeypatch.setattr(stock_mail, "send_saved_close_digest",
        lambda value, **kwargs: send_saved_close_digest(value, **{**kwargs, "sender": sender}))

    assert stock_mail.main() == (0 if with_observations else 1)
    assert waits == [87]
    if with_observations:
        assert len(mail) == 1
        assert session in mail[0][1] and "cobertura parcial" in mail[0][1]
        assert "faltan 68" in mail[0][2]
        for body in mail[0][2:4]:
            assert "110/178 compatibles" in body and "Sin verificar: QA110" in body
            assert "y más en Radar." in body
        assert stock_mail.main() == 0
        assert len(mail) == 1
    else:
        assert not mail
        key = stock_mail._daily_digest_delivery_key(owner, preference.email, session)
        assert journal.get_daily_digest_status(key) is None
    output = capsys.readouterr().out
    assert "estado=pending_review" in output
    assert "no se ha intentado el envío" in summary.read_text()
    if with_observations:
        assert "estado=smtp_accepted" in output and "estado=accepted_previously" in output
    else:
        assert "estado=pending_data" in output and "estado=smtp_accepted" not in output
        assert "::error::Stock · ámbito principal" in output


@pytest.mark.parametrize(("start", "should_retry"), [
    ("2026-12-11T23:58:33+00:00", False),
    ("2026-12-12T12:10:00+00:00", False),
    ("2026-12-12T12:28:33+00:00", True),
])
def test_only_pending_recipients_are_retried_with_a_short_budget(monkeypatch, start, should_retry, capsys):
    clock = datetime.fromisoformat(start)
    calls = []

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock.astimezone(tz) if tz else clock.replace(tzinfo=None)

    def wait(seconds):
        nonlocal clock
        assert should_retry and 0 < seconds <= stock_mail.MAX_CUTOFF_WAIT_SECONDS
        clock += timedelta(seconds=seconds)

    def deliver(journal, group, *, now):
        calls.append(journal.owner)
        if journal.owner == "first" or calls.count(journal.owner) == 2:
            return "smtp_accepted"
        return "pending_review"

    scoped = {name: SimpleNamespace(owner=name) for name in ("first", "second")}
    group = SimpleNamespace(list_enabled_alert_preferences=lambda: list(scoped.values()))
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "second")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(stock_mail, "datetime", Clock)
    monkeypatch.setattr(stock_mail, "sleep", wait)
    monkeypatch.setattr(stock_mail, "load_supabase_config", lambda: True)
    monkeypatch.setattr(stock_mail, "create_journal", lambda owner: scoped.get(owner, group))
    monkeypatch.setattr(stock_mail, "deliver_owner", deliver)
    assert stock_mail.main() == 0
    assert calls == ["first", "second"] + (["second"] if should_retry else [])
    output = capsys.readouterr().out
    assert "ámbito adicional · estado=smtp_accepted" in output
    assert "ámbito principal · estado=pending_review" in output
    assert ("ámbito principal · estado=smtp_accepted" in output) == should_retry
    assert "first" not in output and "second" not in output


def test_same_synthetic_provider_wait_before_and_after_first_durable_block():
    """Same simulated transport delay, scaled to keep the benchmark reproducible."""
    from src.radar_inputs import _bounded

    symbols = [f"QA{n:03}" for n in range(178)]
    delay = 0.015  # Each of the old serial price + fundamental stages.
    def load():
        sleep(delay)
        return True

    start = perf_counter()
    for _ in symbols[:6]:
        load()
        load()
    old_first = perf_counter() - start
    for _ in symbols[6:]:
        load()
        load()
    old_total = perf_counter() - start
    start = perf_counter()
    _bounded({ticker: load for ticker in symbols[:6]}, timeout=2)
    new_first = perf_counter() - start
    for offset in range(6, len(symbols), 6):
        _bounded({ticker: load for ticker in symbols[offset:offset+6]}, timeout=2)
    new_total = perf_counter() - start
    print(f"QA 178 · transporte simulado · anterior: {old_first:.3f}s / {old_total:.3f}s "
          f"· solo precios concurrentes: {new_first:.3f}s / {new_total:.3f}s")
    assert new_first < old_first
