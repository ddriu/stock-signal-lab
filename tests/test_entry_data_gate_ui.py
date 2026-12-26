"""No network: old and failed quotes must never look like today's entries."""
from streamlit.testing.v1 import AppTest


HISTORICAL_SCRIPT = '''
import numpy as np
import pandas as pd
from app import prepare_data, render_entry_opportunities_page
from config import StrategyConfig
index = pd.date_range("2020-01-02", periods=280, freq="B")
close = np.linspace(80, 120, len(index)) + np.sin(np.linspace(0, 12, len(index)))
raw = pd.DataFrame({"open": close * .998, "high": close * 1.01,
    "low": close * .99, "close": close, "volume": 1_000_000}, index=index)
info = {"symbol": "TEST", "longName": "Test Company", "sector": "Technology",
    "country": "United States", "currency": "USD", "returnOnEquity": .18,
    "profitMargins": .15, "operatingMargins": .17, "revenueGrowth": .12,
    "earningsGrowth": .15, "debtToEquity": 45, "currentRatio": 1.6,
    "freeCashflow": 100, "marketCap": 1_000, "forwardPE": 18, "pegRatio": 1.2}
config = StrategyConfig()
(prepared, _, fundamentals, valuations, relatives, risks, _) = prepare_data(
    {"TEST": raw}, {"TEST": info}, {}, config)
class Journal:
    def open_positions(self):
        return pd.DataFrame(columns=["ticker"])
render_entry_opportunities_page(prepared, config, fundamentals, valuations,
    relatives, risks, {"TEST": info}, Journal(), ["TEST"], {})
'''


def test_old_prices_remain_consultable_but_not_current_or_buyable():
    page = AppTest.from_string(HISTORICAL_SCRIPT, default_timeout=25).run()
    assert not page.exception
    assert not any(metric.label in {"Comprables ahora", "Precio actual", "Entrada hoy"}
                   for metric in page.metric)
    assert not any("lectura actual" in caption.value for caption in page.caption)
    assert page.dataframe
    assert any("no disponible" in item.value.lower() for item in page.warning)


def test_progress_distinguishes_valid_prices_from_complete_analysis():
    script = '''
from datetime import datetime, timezone
from app import render_automatic_review_status
from src.radar_review import RadarReview, RadarOutcome
now = datetime(2026, 11, 21, 13, tzinfo=timezone.utc)
review = RadarReview.start(["AAPL", "MSFT", "NVDA"], "a" * 64, now)
worker = "b" * 32
review = review.claim(worker, now).release({
    "AAPL": RadarOutcome("complete", "complete", "2026-11-20", "c" * 64, price_verified=True),
    "MSFT": RadarOutcome("partial", "partial", "2026-11-20", "d" * 64, price_verified=True),
    "NVDA": RadarOutcome("no_data"),
})
render_automatic_review_status(review, compatible=True, now=now)
'''
    page = AppTest.from_string(script, default_timeout=20).run()
    assert not page.exception
    text = " ".join(item.value for item in [*page.markdown, *page.caption])
    assert "Precios validados (fecha/unidades): 2" in text
    assert "Análisis completos: 1" in text
    assert "Análisis parciales: 1" in text
    assert "Sin análisis por incidencia: 1" in text
    assert "Pendientes: 0" in text
    assert "Revisión terminada con incidencias" in text
    assert any("faltan análisis completos" in item.value for item in page.warning)
    assert any(button.label == "Reintentar solo las incidencias" for button in page.button)


def test_radar_progress_separates_favorites_holdings_and_pending_from_grouped_incidents():
    page = AppTest.from_string('''
from datetime import datetime, timezone
from app import render_automatic_review_status
from src.radar_review import RadarReview, RadarOutcome
now = datetime(2026, 11, 21, 13, tzinfo=timezone.utc)
date = "2026-11-20"
outcomes = {
    "GOOD": RadarOutcome("complete", "complete", date, "a" * 64, price_verified=True),
    "PART": RadarOutcome("partial", "partial", date, "b" * 64, "fundamentals_incomplete", True),
    "SAVE": RadarOutcome("not_saved", price_date=date, price_verified=True, diagnostic_code="storage_failed"),
    "MISS1": RadarOutcome("no_data", diagnostic_code="provider_timeout"),
    "MISS2": RadarOutcome("no_data", diagnostic_code="provider_timeout"),
    "ADJ": RadarOutcome("no_data", diagnostic_code="adjustment_unverified"),
    "FX": RadarOutcome("no_data", diagnostic_code="currency_unverified"),
    "MKT": RadarOutcome("no_data", diagnostic_code="unsupported_market"),
}
favorites = [*outcomes, "WAIT"]
outcomes["HELD"] = outcomes["GOOD"]
review = RadarReview.start([*favorites, "HELD"], "a" * 64, now, outcomes=outcomes)
render_automatic_review_status(review, compatible=True, working=True, now=now,
                               favorite_tickers=frozenset(favorites))
''', default_timeout=20).run()
    assert not page.exception
    favorites, extra = [item.value for item in page.markdown[:2]]
    assert "Favoritas: 9" in favorites and "Precios validados (fecha/unidades): 3" in favorites
    assert "Análisis completos: 1" in favorites and "Análisis parciales: 1" in favorites
    assert "Sin análisis por incidencia: 6" in favorites and "Pendientes: 1" in favorites
    assert "Posiciones de cartera fuera de favoritas: 1" in extra
    assert "Análisis completos: 1" in extra and "Pendientes: 0" in extra
    details = " ".join(item.value for item in page.expander[0].markdown)
    assert "Pendientes de procesar (1)" in details and "WAIT" in details
    assert "MISS1, MISS2" in details and details.count("El proveedor agotó") == 1
    assert details.index("El proveedor agotó") < details.index("MISS1, MISS2")
    for reason in ("ajustes del histórico", "moneda", "mercado", "fundamentales", "guardado"):
        assert reason in details
    assert len(page.get("progress")) == 1


def test_prices_only_never_implies_analysis_and_counts_failed_storage_as_incident():
    page = AppTest.from_string('''
from datetime import datetime, timezone
from app import render_automatic_review_status
from src.radar_review import RadarReview, RadarOutcome
now = datetime(2026, 11, 21, 13, tzinfo=timezone.utc)
date = "2026-11-20"
review = RadarReview.start(["GOOD", "FAIL"], "a" * 64, now, mode="prices",
    sessions={"GOOD": date, "FAIL": date}, outcomes={
        "GOOD": RadarOutcome("price_only", price_date=date, price_verified=True),
        "FAIL": RadarOutcome("not_saved", price_date=date, price_verified=True, diagnostic_code="storage_failed"),
    })
render_automatic_review_status(review, compatible=True, now=now, favorite_tickers=frozenset(review.tickers))
''', default_timeout=20).run()
    assert not page.exception
    text = " ".join(item.value for item in [*page.markdown, *page.caption])
    assert "Precios validados (fecha/unidades): 2" in text
    assert "Precios guardados: 1" in text and "Sin guardar por incidencia: 1" in text
    assert "Análisis completos" not in text and "no se han recalculado" in text
    assert "Revisión terminada con incidencias" in text


def test_arena_report_waiting_for_its_morning_is_neither_a_failure_nor_a_delivery():
    page = AppTest.from_string('''
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import patch
import app
from src.radar_review import RadarReview, RadarOutcome
from src.saved_close_report import SavedCloseReportResult
now = datetime(2026, 11, 21, 7, tzinfo=timezone.utc)
journal = SimpleNamespace(owner="test")
review = RadarReview.start(["ONLY"], "a" * 64, now, outcomes={
    "ONLY": RadarOutcome("complete", "complete", "2026-11-20", "a" * 64, price_verified=True),
})
pending = SavedCloseReportResult(status="pending_review", session="2026-11-20")
with patch.object(app, "archive_saved_close_report", return_value=pending) as archive:
    app._archive_completed_radar_report(journal, review)
    app._render_radar_report_status(journal, review, compatible=True)
    archive.assert_called_once()
    assert archive.call_args.kwargs["defer_incomplete"] is True
''', default_timeout=20).run()
    assert not page.exception and not page.warning and not page.success
    assert "hora de preparación" in page.info[0].value
    assert "No se confirma ningún envío" in page.info[0].value
    assert not page.get("link_button")


def test_partial_refresh_counts_only_the_exact_confirmed_reading():
    script = HISTORICAL_SCRIPT[:HISTORICAL_SCRIPT.index("render_entry_opportunities_page(prepared")]
    script = script.replace('index = pd.date_range("2020-01-02", periods=280, freq="B")',
        'import exchange_calendars\nindex = exchange_calendars.get_calendar("XNYS").sessions_in_range("2025-01-02", "2026-11-20")[-280:]')
    script = script.replace('    {"TEST": raw}, {"TEST": info}, {}, config)',
        '    {x: raw for x in ("AAPL", "MSFT", "NVDA", "AMD")}, {x: info for x in ("AAPL", "MSFT", "NVDA", "AMD")}, {}, config)')
    script += '''
from dataclasses import replace
from datetime import datetime, timezone
from src.radar_review import RadarReview, RadarOutcome
now = datetime(2026, 11, 21, 13, tzinfo=timezone.utc)
identity = "a" * 64
for frame in prepared.values():
    frame.attrs.update(quote_units_normalized=True, display_currency="USD")
review = RadarReview.start(["AAPL", "MSFT", "NVDA", "AMD"], "b" * 64, now)
review = replace(review, outcomes={
    "AAPL": RadarOutcome("complete", "complete", "2026-11-20", identity, price_verified=True),
    "MSFT": RadarOutcome("partial", "partial", "2026-11-20", identity, price_verified=True),
    "NVDA": RadarOutcome("no_data"),
})
policy = {"snapshot_id": identity, "ticker": "AAPL", "as_of": "2026-11-20", "currency": "USD",
    "price": float(prepared["AAPL"]["close"].iloc[-1]),
    "primary": {"data_status": "complete"}, "comparative": {"data_status": "complete"},
    "data_quality": {"block_entry": False}}
render_entry_opportunities_page(prepared, config, fundamentals, valuations,
    relatives, risks, {x: info for x in prepared}, Journal(), list(prepared), {},
    radar_review=review, policy_snapshots={"AAPL": policy}, reference_time=now)
'''
    page = AppTest.from_string(script, default_timeout=25).run()
    assert not page.exception
    counts = {metric.label: metric.value for metric in page.metric
              if metric.label in {"Comprables ahora", "Esperar precio", "Demasiado extendidas", "Evento próximo"}}
    assert sorted(counts.values()) == ["N/D", "N/D", "N/D", "≥ 1"]
    assert any("1/4" in warning.value for warning in page.warning)
    assert any("3 lecturas no operativas" in item.label for item in page.expander)
    assert not any("lectura actual" in caption.value for caption in page.caption)


def test_radar_update_renders_one_global_progress_not_an_inner_download_bar():
    script = '''
from datetime import datetime, date, timezone
from dataclasses import replace
from unittest.mock import patch
import pandas as pd
import app
from src.data_sources import FxSnapshot
from src.radar_review import RadarReview, RadarOutcome
now = datetime(2026, 11, 21, 13, tzinfo=timezone.utc)
review = RadarReview.start(["AAPL", "MSFT"], "a" * 64, now)
review = replace(review, outcomes={"MSFT": RadarOutcome("no_data")})
raw = pd.DataFrame({"open": [100.], "high": [101.], "low": [99.],
    "close": [100.], "volume": [1000]}, index=pd.DatetimeIndex(["2026-11-20"]))
app.render_automatic_review_status(review, compatible=True, now=now, working=True)
with patch.object(app, "cached_download", side_effect=lambda *a, **k: raw.copy()), \\
     patch.object(app, "cached_fundamentals", return_value={"sector": "Technology"}), \\
     patch.object(app, "cached_fx_rates", return_value=FxSnapshot(as_of=None, rates_per_eur={"EUR": 1.})):
    app.load_market_data(["AAPL"], date(2025, 1, 1), date(2026, 11, 21), True,
                        review_clock=pd.Timestamp(now), show_progress=False)
'''
    page = AppTest.from_string(script, default_timeout=25).run()
    assert not page.exception
    assert len(page.get("progress")) == 1
