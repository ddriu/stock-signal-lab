"""Descarga y normalización de precios históricos."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from io import StringIO
import math
from threading import Lock
from typing import Callable
from urllib.parse import quote
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import numpy as np
import pandas as pd
import requests
import yfinance as yf

from src.data_sources import (
    ExternalDataError,
    download_sec_fundamental_snapshot,
    merge_fundamental_sources,
)
from src.instruments import ANALYSIS_TICKER_ALIASES, resolve_analysis_ticker


REQUIRED_COLUMNS = ("open", "high", "low", "close", "volume")
FUNDAMENTAL_SNAPSHOT_VERSION = "dated_statement_fallback_v2"
PRICE_VALIDATION_VERSION = "completed-session-ohlc-order-v1"
STOOQ_DAILY_URL = "https://stooq.com/q/d/l/"
YAHOO_CHART_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"
YAHOO_CHART_BACKUP = "https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
# yfinance versions within our supported range can share download scratch
# state. Only its fallback uses this lock; independent Chart requests remain
# concurrent and the Radar caller still bounds its own wait.
_YFINANCE_DOWNLOAD_LOCK = Lock()
STOOQ_SUFFIXES = {
    "AS": "NL",
    "L": "UK",
    "MC": "ES",
    "MI": "IT",
    "PA": "FR",
    "SW": "CH",
    "T": "JP",
    "TO": "CA",
}
STOOQ_INDEX_SYMBOLS = {
    "^DJI": "^DJI",
    "^GSPC": "^SPX",
    "^IXIC": "^NDQ",
}

class DataDownloadError(RuntimeError):
    """Error recuperable al obtener o validar precios."""

    def __init__(self, message: str, *, code: str = "download_unavailable", attempts=()):
        self.code = code
        self.attempts = tuple(attempts)
        super().__init__(message)


@dataclass(frozen=True)
class TickerSearchResult:
    """Resultado legible del buscador de instrumentos de Yahoo."""

    ticker: str
    name: str
    exchange: str
    instrument_type: str
    country: str = ""
    currency: str = ""
    listing_type: str = ""

    @property
    def label(self) -> str:
        market = f" · {self.exchange}" if self.exchange else ""
        return f"{self.name} ({self.ticker}){market}"

    @property
    def details(self) -> str:
        """Descripción corta para distinguir cotizaciones del mismo activo."""

        values = [
            self.instrument_type,
            self.country,
            self.currency,
            self.listing_type,
        ]
        return " · ".join(value for value in values if value)

    @property
    def market_group(self) -> str:
        """Grupo sencillo utilizado por el filtro del buscador."""

        return self.country or self.exchange or "Otros mercados"


def search_result_market_group(result: object) -> str:
    """Obtiene el mercado incluso para resultados conservados por una sesión antigua."""

    explicit = str(getattr(result, "market_group", "") or "").strip()
    if explicit:
        return explicit
    country = str(getattr(result, "country", "") or "").strip()
    exchange = str(getattr(result, "exchange", "") or "").strip()
    return country or exchange or "Otros mercados"


_SUFFIX_MARKETS: dict[str, tuple[str, str, str]] = {
    "AS": ("Países Bajos", "EUR", "Acción local"),
    "AX": ("Australia", "AUD", "Acción local"),
    "BA": ("Argentina", "ARS", "Acción local"),
    "BR": ("Bélgica", "EUR", "Acción local"),
    "CO": ("Dinamarca", "DKK", "Acción local"),
    "DE": ("Alemania", "EUR", "Acción local"),
    "F": ("Alemania", "EUR", "Cotización en Fráncfort"),
    "HE": ("Finlandia", "EUR", "Acción local"),
    "HK": ("Hong Kong", "HKD", "Acción local"),
    "IL": ("Londres internacional", "USD", "GDR internacional"),
    "IS": ("Turquía", "TRY", "Acción local"),
    "JO": ("Sudáfrica", "ZAR", "Acción local"),
    "KQ": ("Corea del Sur", "KRW", "Acción local"),
    "KS": ("Corea del Sur", "KRW", "Acción local"),
    "L": ("Reino Unido", "GBP", "Acción local"),
    "LS": ("Portugal", "EUR", "Acción local"),
    "MC": ("España", "EUR", "Acción local"),
    "MI": ("Italia", "EUR", "Acción local"),
    "MX": ("México", "MXN", "Acción local"),
    "NZ": ("Nueva Zelanda", "NZD", "Acción local"),
    "OL": ("Noruega", "NOK", "Acción local"),
    "PA": ("Francia", "EUR", "Acción local"),
    "SA": ("Brasil", "BRL", "Acción local"),
    "SI": ("Singapur", "SGD", "Acción local"),
    "ST": ("Suecia", "SEK", "Acción local"),
    "SW": ("Suiza", "CHF", "Acción local"),
    "T": ("Japón", "JPY", "Acción local"),
    "TA": ("Israel", "ILS", "Acción local"),
    "TO": ("Canadá", "CAD", "Acción local"),
    "V": ("Canadá", "CAD", "Acción local"),
    "VI": ("Austria", "EUR", "Acción local"),
    "WA": ("Polonia", "PLN", "Acción local"),
}


def _market_metadata(
    symbol: str,
    exchange: str,
    currency: str = "",
) -> tuple[str, str, str]:
    """Infiere país, moneda y clase de cotización con información pública de bolsa."""

    suffix = symbol.rsplit(".", 1)[1] if "." in symbol else ""
    if suffix in _SUFFIX_MARKETS:
        country, inferred_currency, listing_type = _SUFFIX_MARKETS[suffix]
        return country, currency or inferred_currency, listing_type

    normalized_exchange = exchange.upper()
    exchange_rules = (
        (("NASDAQ", "NMS", "NGM", "NCM", "NYSE", "NYQ", "AMEX", "ASE", "PCX", "BATS"),
         ("Estados Unidos", "USD", "Cotización estadounidense")),
        (("OTC", "PNK"), ("Estados Unidos", "USD", "Cotización OTC")),
        (("TOKYO", "JPX"), ("Japón", "JPY", "Acción local")),
        (("LONDON", "LSE"), ("Reino Unido", "GBP", "Acción local")),
        (("MADRID", "BME"), ("España", "EUR", "Acción local")),
        (("TORONTO", "TSX"), ("Canadá", "CAD", "Acción local")),
        (("XETRA", "FRANKFURT"), ("Alemania", "EUR", "Acción local")),
    )
    for aliases, metadata in exchange_rules:
        if any(alias in normalized_exchange for alias in aliases):
            country, inferred_currency, listing_type = metadata
            return country, currency or inferred_currency, listing_type
    return "Otros mercados", currency, ""


_CURATED_INTERNATIONAL_LISTINGS: tuple[tuple[tuple[str, ...], TickerSearchResult], ...] = (
    (
        ("diageo", "diageo plc", "dge", "dge.l"),
        TickerSearchResult(
            ticker="DGE.L",
            name="Diageo plc",
            exchange="London Stock Exchange",
            instrument_type="Acción",
            country="Reino Unido",
            currency="GBP",
            listing_type="Acción local",
        ),
    ),
    (
        ("kazatomprom", "national atomic company", "kap.il"),
        TickerSearchResult(
            ticker="KAP.IL",
            name="NAC Kazatomprom",
            exchange="London IOB",
            instrument_type="Acción",
            country="Londres internacional",
            currency="USD",
            listing_type="GDR internacional",
        ),
    ),
    (
        ("nintendo", "7974", "7974.t"),
        TickerSearchResult(
            ticker="7974.T",
            name="Nintendo Co., Ltd.",
            exchange="Tokyo",
            instrument_type="Acción",
            country="Japón",
            currency="JPY",
            listing_type="Acción local",
        ),
    ),
    (
        ("nintendo", "ntdoy"),
        TickerSearchResult(
            ticker="NTDOY",
            name="Nintendo Co., Ltd.",
            exchange="OTC",
            instrument_type="Acción",
            country="Estados Unidos",
            currency="USD",
            listing_type="ADR / OTC",
        ),
    ),
    (
        ("bae systems", "bae systems plc", "british aerospace", "ba.l", "ba.ln"),
        TickerSearchResult(
            ticker="BA.L",
            name="BAE Systems plc",
            exchange="London Stock Exchange",
            instrument_type="Acción",
            country="Reino Unido",
            currency="GBP",
            listing_type="Acción local",
        ),
    ),
    (
        ("bae systems", "bae systems plc", "british aerospace", "baesy"),
        TickerSearchResult(
            ticker="BAESY",
            name="BAE Systems plc",
            exchange="OTC",
            instrument_type="Acción",
            country="Estados Unidos",
            currency="USD",
            listing_type="ADR / OTC",
        ),
    ),
)


def _curated_search_results(query: str) -> list[TickerSearchResult]:
    normalized_query = query.strip().casefold()
    if not normalized_query:
        return []
    return [
        result
        for aliases, result in _CURATED_INTERNATIONAL_LISTINGS
        if any(normalized_query in alias or alias in normalized_query for alias in aliases)
    ]


def normalize_ticker(ticker: str) -> str:
    """Normaliza y resuelve aliases conocidos antes de consultar proveedores."""

    return resolve_analysis_ticker(ticker)


def search_instruments(query: str, max_results: int = 12) -> list[TickerSearchResult]:
    """Busca acciones y ETF por nombre o símbolo, sin exigir conocer el ticker."""

    cleaned = query.strip()
    if len(cleaned) < 2:
        return []
    requested = max(1, min(int(max_results), 25))
    curated_results = _curated_search_results(cleaned)
    try:
        try:
            search = yf.Search(
                cleaned,
                max_results=requested,
                news_count=0,
                lists_count=0,
                include_cb=False,
                include_nav_links=False,
                include_research=False,
                include_cultural_assets=False,
                enable_fuzzy_query=True,
                raise_errors=True,
            )
        except TypeError:
            # Compatibilidad con versiones anteriores admitidas por requirements.
            search = yf.Search(
                cleaned,
                max_results=requested,
                news_count=0,
            )
        quotes = search.quotes
    except Exception as exc:
        if curated_results:
            return curated_results[:requested]
        raise DataDownloadError(
            "El buscador de empresas no respondió. Puedes escribir el ticker manualmente."
        ) from exc

    results: list[TickerSearchResult] = []
    seen: set[str] = set()
    for result in curated_results:
        results.append(result)
        seen.add(result.ticker)
    for quote in quotes if isinstance(quotes, list) else []:
        if not isinstance(quote, dict):
            continue
        quote_type = str(quote.get("quoteType") or "").upper()
        if quote_type and quote_type not in {"EQUITY", "ETF"}:
            continue
        symbol = str(quote.get("symbol") or "").strip().upper()
        if not symbol or symbol in seen:
            continue
        name = str(
            quote.get("longname")
            or quote.get("shortname")
            or quote.get("longName")
            or quote.get("shortName")
            or symbol
        ).strip()
        exchange = str(
            quote.get("exchDisp")
            or quote.get("exchange")
            or quote.get("exchangeDisplay")
            or ""
        ).strip()
        quoted_currency = str(quote.get("currency") or "").strip().upper()
        country, currency, listing_type = _market_metadata(
            symbol,
            exchange,
            quoted_currency,
        )
        instrument_type = "ETF" if quote_type == "ETF" else "Acción"
        results.append(
            TickerSearchResult(
                ticker=symbol,
                name=name,
                exchange=exchange,
                instrument_type=instrument_type,
                country=country,
                currency=currency,
                listing_type=listing_type,
            )
        )
        seen.add(symbol)
    return results[:requested]


def _stooq_symbol(symbol: str) -> str:
    """Convierte tickers habituales de Yahoo al formato utilizado por Stooq."""

    if symbol in STOOQ_INDEX_SYMBOLS:
        return STOOQ_INDEX_SYMBOLS[symbol]
    if symbol.startswith("^"):
        return symbol
    if "." not in symbol:
        return f"{symbol}.US"
    base, suffix = symbol.rsplit(".", 1)
    return f"{base}.{STOOQ_SUFFIXES.get(suffix, suffix)}"


def _download_stooq_prices(
    symbol: str,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
) -> pd.DataFrame:
    """Obtiene CSV diario de Stooq como respaldo cuando Yahoo no responde."""

    try:
        response = requests.get(
            STOOQ_DAILY_URL,
            params={
                "s": _stooq_symbol(symbol).lower(),
                "d1": start_ts.strftime("%Y%m%d"),
                "d2": end_ts.strftime("%Y%m%d"),
                "i": "d",
            },
            headers={"User-Agent": "stock-signal-lab/1.0"},
            timeout=20,
        )
        response.raise_for_status()
    except requests.RequestException as exc:
        raise DataDownloadError(f"Stooq no respondió para {symbol}: {exc}") from exc

    text = response.text.strip()
    if not text or text.lower().startswith("no data"):
        raise DataDownloadError(f"Stooq no encontró precios para {symbol}.")
    try:
        frame = pd.read_csv(StringIO(text))
    except (pd.errors.ParserError, UnicodeDecodeError) as exc:
        raise DataDownloadError(f"Stooq devolvió datos inválidos para {symbol}.") from exc
    if frame.empty or "Date" not in frame.columns:
        raise DataDownloadError(f"Stooq no encontró precios para {symbol}.")

    frame = frame.set_index("Date")
    frame.attrs["provider"] = "Stooq"
    # This CSV does not attest currency or the requested split/dividend policy.
    # It can remain indicative, never certified as an adjusted engine series.
    frame.attrs.update(auto_adjust=None, adjustment_status="unverified",
                       daily_session_contract="provider_date_labels")
    return frame


def _yahoo_daily_session_index(symbol: str, timestamps, metadata: dict) -> pd.DatetimeIndex:
    """Map verified Yahoo daily epochs to local exchange session dates."""
    from src.hourly_market_schedule import _calendar

    if metadata.get("dataGranularity") != "1d":
        raise DataDownloadError("Unverified daily granularity", code="unverified_session_labels")
    if str(metadata.get("symbol") or "").upper() != symbol:
        raise DataDownloadError("Unverified instrument", code="instrument_mismatch")
    try:
        zone = ZoneInfo(str(metadata.get("exchangeTimezoneName") or ""))
    except (ZoneInfoNotFoundError, ValueError):
        raise DataDownloadError("Unverified exchange timezone", code="unverified_session_labels") from None
    calendar = _calendar(symbol)
    if calendar is None:
        raise DataDownloadError("Unverified exchange", code="unsupported_market")
    instants = pd.to_datetime(timestamps, unit="s", utc=True)
    local = instants.tz_convert(zone)
    expected_zone = instants.tz_convert(calendar.tz)
    if any(a.utcoffset() != b.utcoffset() or a.date() != b.date()
           for a, b in zip(local, expected_zone)):
        raise DataDownloadError("Conflicting exchange timezone", code="unverified_session_labels")
    # The API contract is daily, not intraday. Its epoch may be the opening
    # instant (Sydney often lies on the previous UTC date); preserve its LOCAL
    # exchange date as a label, then apply the separate completed-session gate.
    return local.normalize().tz_localize(None)


def _final_yahoo_bar(symbol, frame, timestamps, metadata, closes, adjusted):
    """Recognize a trailing, close-less placeholder followed by its final bar.

    Never combine two bars or choose between two prices. The daily opening
    placeholder must be identical in every field it provides, and the final
    record must be independently identified by the exchange and provider.
    """
    from src.hourly_market_schedule import _calendar

    if (len(frame) < 2 or frame.index[-2] != frame.index[-1]
            or frame.index.duplicated().sum() != 1 or not frame.index.is_monotonic_increasing
            or not isinstance(adjusted, list) or len(adjusted) != len(frame)
            or not isinstance(closes, list) or len(closes) != len(frame)
            or adjusted[-2] is not None or closes[-2] is not None
            or metadata.get("regularMarketTime") != timestamps[-1]):
        return False
    for column in ("Open", "High", "Low", "Volume"):
        first, last = frame[column].iloc[-2:]
        if pd.isna(first) or first != last:
            return False
    calendar = _calendar(symbol)
    day = frame.index[-1]
    if calendar is None or not calendar.is_session(day):
        return False
    opened, final = pd.to_datetime(timestamps[-2:], unit="s", utc=True)
    close, price = closes[-1], metadata.get("regularMarketPrice")
    # Yahoo encodes chart prices as binary32 but the summary as decimals.
    # Only use this comparison as corroboration, never to change an OHLC.
    limits = np.finfo(np.float32)
    return (opened == calendar.session_open(day)
            and calendar.session_close(day) <= final <= pd.Timestamp.now(tz="UTC")
            and all(type(value) in (float, int) and float(limits.tiny) <= value <= float(limits.max)
                    for value in (price, close))
            and np.float32(price) == np.float32(close)
            and type(adjusted[-1]) in (float, int) and math.isfinite(adjusted[-1])
            and adjusted[-1] > 0)


def _radar_chart_adjustments(timestamps, quotes, adjusted):
    """Validate Chart's parallel arrays before pandas can coerce their types."""
    def numeric_vector(values):
        return (isinstance(values, list) and len(values) == len(timestamps)
                and all(v is None or (type(v) in (float, int) and math.isfinite(v)) for v in values))

    if (not isinstance(timestamps, list)
            or any(type(t) not in (float, int) or not math.isfinite(t) for t in timestamps)
            or any(a >= b for a, b in zip(timestamps, timestamps[1:]))):
        raise DataDownloadError("Invalid daily dates", code="invalid_date_labels")
    if (not isinstance(quotes, list) or len(quotes) != 1 or not isinstance(quotes[0], dict)
            or not all(numeric_vector(quotes[0].get(key)) for key in REQUIRED_COLUMNS)):
        raise DataDownloadError("Malformed daily quotes", code="invalid_ohlc")
    if adjusted is not None and (not isinstance(adjusted, list) or len(adjusted) > 1
                                 or (adjusted and not isinstance(adjusted[0], dict))):
        raise DataDownloadError("Ambiguous daily adjustments", code="adjustment_unverified")
    values = adjusted[0].get("adjclose") if adjusted else None
    # An absent vector contains no evidence; a partially populated vector
    # of the wrong length cannot be aligned to dates safely.
    if values is None or values == []:
        return [None] * len(timestamps)
    if not numeric_vector(values):
        raise DataDownloadError("Conflicting daily adjustments", code="adjustment_unverified")
    return values


@dataclass
class _ChartAdjustmentCheck:
    """Evidence from one Chart request; never part of a result or cache."""

    history: pd.DataFrame | None = None
    currency: str = ""
    conflict: bool = False

    def observe(self, frame, adjusted, currency):
        # A null is absence, not permission to override an impossible quote.
        # Inspect raw prices before multiplying by NaN would hide conflicts.
        bars = frame.assign(AdjClose=adjusted).astype(float)
        if self.history is None:
            prices = bars[["Open", "High", "Low", "Close"]]
            if ((prices <= 0).any().any() or (bars.Volume < 0).any() or (bars.AdjClose <= 0).any()
                    or (bars.High < prices.max(axis=1)).any()
                    or (bars.Low > prices.min(axis=1)).any()):
                # Only the completed-session validator knows if this row is
                # still provisional. Block retries, not that validation.
                self.conflict = True
                return
            self.history = bars
            self.currency = currency
            return

        # Never synthesize a candle. The second response must cover every
        # original date and agree on every already supplied value and unit.
        if self.currency != currency:
            raise DataDownloadError("Conflicting quote units", code="currency_mismatch")
        if not self.history.index.isin(bars.index).all():
            raise DataDownloadError("Truncated daily history", code="adjustment_unverified")
        current = bars.loc[self.history.index]
        if (self.history.notna() & self.history.ne(current)).any().any():
            raise DataDownloadError("Conflicting daily history", code="adjustment_unverified")


def _download_yahoo_chart_prices(
    symbol: str,
    start_ts: pd.Timestamp,
    end_ts: pd.Timestamp,
    *,
    auto_adjust: bool,
    defer_invalid_adjustments: bool = False,
    backup: bool = False,
    adjustment_check: _ChartAdjustmentCheck | None = None,
) -> pd.DataFrame:
    """Consulta el endpoint de gráficos de Yahoo sin depender de cookies.

    ``yfinance.download`` es la vía principal. Esta segunda ruta resulta útil
    cuando la negociación de cookies de Yahoo falla, algo más frecuente en
    servidores compartidos, y conserva la cotización solicitada sin sustituirla
    silenciosamente por un ADR en otra moneda.
    """

    start_utc = start_ts.tz_localize("UTC")
    end_utc = (end_ts + timedelta(days=1)).tz_localize("UTC")
    expanded = backup and adjustment_check is not None and adjustment_check.history is not None
    if expanded:
        # Ask for a different full window, retaining the original end cutoff.
        start_utc -= timedelta(days=7)
    try:
        response = requests.get(
            (YAHOO_CHART_BACKUP if backup else YAHOO_CHART_URL).format(symbol=quote(symbol, safe="")),
            params={
                "period1": int(start_utc.timestamp()),
                "period2": int(end_utc.timestamp()),
                "interval": "1d",
                "events": "div,splits,capitalGains",
                "includeAdjustedClose": "true",
            },
            headers={"User-Agent": "Mozilla/5.0 stock-signal-lab/1.0"},
            timeout=8 if defer_invalid_adjustments else 20,
        )
        response.raise_for_status()
        payload = response.json()
        chart = payload.get("chart") if isinstance(payload, dict) else None
        result = (chart or {}).get("result")
        if not isinstance(result, list) or not result:
            description = ((chart or {}).get("error") or {}).get("description")
            raise ValueError(description or "respuesta sin series de precios")
        if adjustment_check is not None and len(result) != 1:
            raise DataDownloadError("Ambiguous daily series", code="instrument_mismatch")
        series = result[0]
        metadata = series.get("meta") if isinstance(series.get("meta"), dict) else {}
        timestamps = series.get("timestamp") or []
        indicators = series.get("indicators") or {}
        quotes = indicators.get("quote") or []
        if not timestamps or not quotes:
            raise ValueError("respuesta sin sesiones de mercado")
        adjusted = indicators.get("adjclose")
        if adjustment_check is not None:
            adjusted_values = _radar_chart_adjustments(timestamps, quotes, adjusted)
        else:
            adjusted_values = adjusted[0].get("adjclose") if adjusted else None
        quote_values = quotes[0]
        frame = pd.DataFrame(
            {
                "Date": _yahoo_daily_session_index(symbol, timestamps, metadata),
                "Open": quote_values.get("open"),
                "High": quote_values.get("high"),
                "Low": quote_values.get("low"),
                "Close": quote_values.get("close"),
                "Volume": quote_values.get("volume"),
            }
        ).set_index("Date")

        if not frame.index.is_unique:
            if not _final_yahoo_bar(symbol, frame, timestamps, metadata, quote_values.get("close"), adjusted_values):
                raise DataDownloadError("Conflicting daily sessions", code="invalid_date_labels")
            frame = frame.iloc[~frame.index.duplicated(keep="last")].copy()
            adjusted_values = adjusted_values[:-2] + adjusted_values[-1:]
            frame.attrs["confirmed_final_bar"] = frame.index[-1].date().isoformat()
        currency = str(metadata.get("currency") or "").strip()
        if adjustment_check is not None:
            # Compare the same requested window, by local exchange dates.
            selected = (frame.index >= start_ts) & (frame.index <= end_ts)
            if not selected.all():
                frame = frame.loc[selected].copy()
                adjusted_values = [value for value, keep in zip(adjusted_values, selected) if keep]
            incomplete = any(v is None or v <= 0 for v in adjusted_values) or frame.Close.isna().any()
            if expanded or (not backup and incomplete):
                adjustment_check.observe(frame, adjusted_values, currency)
        prices = ["Open", "High", "Low", "Close"]
        missing = frame[prices].isna().all(axis=1)
        if missing.any():
            frame.attrs["empty_yahoo_sessions"] = frame.index[missing].strftime("%Y-%m-%d").tolist()
        if auto_adjust:
            if adjusted_values is None or len(adjusted_values) != len(frame):
                raise DataDownloadError("Missing adjusted daily closes", code="adjustment_unverified")
            adjusted_close = pd.Series(adjusted_values, index=frame.index, dtype=float)
            ratio = adjusted_close.div(pd.to_numeric(frame["Close"], errors="coerce"))
            valid = ratio.map(lambda value: math.isfinite(value) and value > 0)
            if not valid.all():
                if not defer_invalid_adjustments:
                    raise DataDownloadError("Invalid adjustment factors", code="adjustment_unverified")
                # Preserve the invalid rows so the completed-session validator
                # can distinguish an unpublished candle from invalid history.
                frame.attrs["invalid_adjusted_sessions"] = frame.index[~valid].strftime("%Y-%m-%d").tolist()
                ratio = ratio.where(valid)
            for column in prices:
                frame[column] = pd.to_numeric(frame[column], errors="coerce") * ratio
        frame.attrs["provider"] = "Yahoo Finance (conexión directa)"
        frame.attrs["quote_currency"] = currency
        frame.attrs.update(auto_adjust=bool(auto_adjust), adjustment_status="provider_confirmed",
                           daily_session_contract="yahoo_daily_exchange_timezone_v1",
                           exchange_timezone=str(metadata["exchangeTimezoneName"]))
        return frame
    except (requests.RequestException, AttributeError, KeyError, TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        # No se expone la URL completa ni la respuesta interna del proveedor en
        # la interfaz móvil. El detalle técnico sigue encadenado en la excepción.
        raise DataDownloadError(
            f"Yahoo directo no tiene una serie diaria utilizable para {symbol}."
        ) from exc


def download_prices(
    ticker: str,
    start: date | str,
    end: date | str,
    *,
    auto_adjust: bool = True,
    validator: Callable[[str, pd.DataFrame], pd.DataFrame] | None = None,
    prefer_metadata: bool = False,
    require_chart_metadata: bool = False,
) -> pd.DataFrame:
    """Descarga OHLCV diario y devuelve un índice temporal ordenado.

    yfinance interpreta ``end`` como exclusivo; se suma un día para que la fecha
    elegida por el usuario quede incluida.
    """

    symbol = normalize_ticker(ticker)
    start_ts = pd.Timestamp(start).normalize()
    end_ts = pd.Timestamp(end).normalize()
    if start_ts >= end_ts:
        raise ValueError("La fecha inicial debe ser anterior a la final.")

    def primary():
        with _YFINANCE_DOWNLOAD_LOCK:
            frame = yf.download(
                symbol,
                start=start_ts.date().isoformat(),
                end=(end_ts + timedelta(days=1)).date().isoformat(),
                auto_adjust=auto_adjust,
                progress=False,
                actions=False,
                threads=False,
            )
        if isinstance(frame, pd.DataFrame):
            frame.attrs.update(provider="Yahoo Finance", auto_adjust=bool(auto_adjust),
                               adjustment_status="provider_confirmed",
                               daily_session_contract="provider_date_labels")
        return frame

    attempts = []
    adjustment_check = (_ChartAdjustmentCheck()
                        if require_chart_metadata and auto_adjust and validator is not None else None)
    sources = (
        ("Yahoo Finance", primary),
        ("Yahoo Finance (conexión directa)", lambda: _download_yahoo_chart_prices(
            symbol, start_ts, end_ts, auto_adjust=auto_adjust,
            defer_invalid_adjustments=validator is not None, adjustment_check=adjustment_check)),
        ("Stooq", lambda: _download_stooq_prices(symbol, start_ts, end_ts)),
    )
    if require_chart_metadata:
        # Radar requires a source-declared currency, exchange date and
        # adjustment basis. yf.download lacks the first and Stooq the last.
        # Never let those fallbacks mask the reason for a failed chart.
        sources = (sources[1], ("Yahoo Finance (serie alternativa)", lambda:
            _download_yahoo_chart_prices(symbol, start_ts, end_ts, auto_adjust=auto_adjust,
                defer_invalid_adjustments=validator is not None, backup=True,
                adjustment_check=adjustment_check)))
    elif prefer_metadata:
        # Strict review consumers need currency and timezone as well as OHLC.
        # The chart response carries all three, avoiding a predictable extra
        # request when yfinance's DataFrame omits the price's unit metadata.
        sources = (sources[1], sources[0], sources[2])
    for provider, fetch in sources:
        try:
            frame = fetch()
            if not isinstance(frame, pd.DataFrame) or frame.empty:
                raise DataDownloadError("No daily observations", code="no_data")
            if isinstance(frame.columns, pd.MultiIndex):
                frame.columns = frame.columns.get_level_values(0)
            frame = frame.rename(columns=lambda column: str(column).strip().lower())
            if not frame.columns.is_unique or not set(REQUIRED_COLUMNS).issubset(frame.columns):
                raise DataDownloadError("Invalid daily columns", code="invalid_ohlc")
            result = frame.loc[:, list(REQUIRED_COLUMNS)].copy()
            result.index = pd.to_datetime(result.index).tz_localize(None)
            if result.index.hasnans or not result.index.is_unique:
                raise DataDownloadError("Invalid daily dates", code="invalid_date_labels")
            result = result.sort_index().apply(pd.to_numeric, errors="coerce")
            result.attrs = dict(frame.attrs)
            result.attrs.update(ticker=symbol, provider=provider,
                requested_auto_adjust=bool(auto_adjust),
                fetched_at_utc=pd.Timestamp.now(tz="UTC").isoformat())
            if validator is not None:
                result = validator(symbol, result)
                if not isinstance(result, pd.DataFrame) or result.empty:
                    raise DataDownloadError("No validated daily observations", code="no_data")
            # A completed-session validator must remove the still-open daily
            # bar before its provisional OHLC can reject an otherwise valid
            # history. Every accepted row retains the same exhaustive checks;
            # without a validator, the entire provider series is still checked.
            opened, high, low, close, volume = result.to_numpy(dtype=float).T
            if (not all(math.isfinite(value) for value in result.to_numpy(dtype=float).flat)
                    or (result.loc[:, ["open", "high", "low", "close"]] <= 0).any().any()
                    or (volume < 0).any() or (high < low).any()
                    or (high < pd.concat([result.open, result.close], axis=1).max(axis=1)).any()
                    or (low > pd.concat([result.open, result.close], axis=1).min(axis=1)).any()):
                raise DataDownloadError("Invalid daily price range", code="invalid_ohlc")
            result.attrs["provider_attempts"] = list(attempts)
            return result
        except Exception as exc:
            # Provider exception strings can contain URLs, tokens or bodies.
            # Persist only our stable stage/code, never the private response.
            code = getattr(exc, "code", None)
            if not isinstance(code, str) or not code.replace("_", "").isalpha():
                code = "provider_unavailable"
            attempts.append({"provider": provider, "code": code})
            if require_chart_metadata:
                # Retry transient failures only. Do not retry rate limits,
                # conflicting identities or known invalid historical bars.
                if any(getattr(getattr(error, "response", None), "status_code", None) in (401, 403, 429)
                       for error in (exc, exc.__cause__)):
                    break
                if adjustment_check is not None and adjustment_check.conflict:
                    break
                gap = (code == "adjustment_unverified" and adjustment_check is not None
                       and adjustment_check.history is not None)
                if not gap and code not in {"download_unavailable", "provider_unavailable",
                                             "no_data", "missing_completed_close", "stale_close"}:
                    break
    codes = {item["code"] for item in attempts}
    code = next((value for value in (
        "currency_mismatch", "instrument_mismatch", "invalid_ohlc", "invalid_date_labels",
        "stale_close", "adjustment_unverified", "unverified_session_labels", "unsupported_market",
        "missing_completed_close", "no_data",
    ) if value in codes), "download_unavailable")
    if require_chart_metadata:
        code = next((item["code"] for item in reversed(attempts)
                     if item["code"] not in {"download_unavailable", "provider_unavailable"}),
                    "provider_unavailable")
    elif prefer_metadata and attempts and attempts[0]["code"] == "missing_completed_close":
        code = "missing_completed_close"
    raise DataDownloadError(
        f"No encontramos precios validados para {symbol} en ese periodo. "
        "Busca la empresa por nombre o comprueba el ticker y su mercado.",
        code=code, attempts=attempts,
    )


def _statement_series(
    frame: pd.DataFrame | None,
    labels: tuple[str, ...],
) -> list[float]:
    """Extrae una serie anual de una tabla contable de yfinance."""

    return [value for _, value in _statement_observations(frame, labels)]


def _statement_observations(
    frame: pd.DataFrame | None,
    labels: tuple[str, ...],
) -> list[tuple[pd.Timestamp, float]]:
    """Keep every value paired with its own valid statement date."""
    if not isinstance(frame, pd.DataFrame) or frame.empty:
        return []
    for label in labels:
        if label not in frame.index:
            continue
        row = frame.loc[label]
        if isinstance(row, pd.DataFrame):
            if not row.nunique(dropna=False).le(1).all():
                return []
            row = row.iloc[0]
        values = pd.to_numeric(row, errors="coerce")
        dated: dict[pd.Timestamp, float] = {}
        for raw_date, value in values.items():
            stamp = pd.to_datetime(raw_date, errors="coerce")
            if pd.isna(stamp) or pd.isna(value) or not math.isfinite(float(value)):
                continue
            # Conflicting duplicate periods are not a reproducible observation.
            if stamp in dated and dated[stamp] != float(value):
                return []
            dated[stamp] = float(value)
        if dated:
            return sorted(dated.items(), reverse=True)
    return []


def _statement_growth(values: list[float]) -> float | None:
    if len(values) < 2 or values[1] == 0:
        return None
    growth = values[0] / abs(values[1]) - 1.0
    return growth if math.isfinite(growth) else None


def _statement_period(
    frame: pd.DataFrame,
    labels: tuple[str, ...],
    *,
    growth_comparison: bool = False,
    currency: str = "",
) -> dict[str, object]:
    """Period of the same yearly row used by the fallback calculations."""
    for label in labels:
        if label not in frame.index:
            continue
        values = _statement_observations(frame, (label,))
        if not values:
            continue
        components = [{"role": label, "end": stamp.date().isoformat(), "value": float(value),
                       "comparison_base": offset > 0, "unit": currency}
                      for offset, (stamp, value) in enumerate(values[:2])]
        comparable = bool(components)
        if growth_comparison:
            comparable = len(values) >= 2 and 330 <= (values[0][0] - values[1][0]).days <= 400
        return {"source": "Yahoo Financial Statements", "periodicity": "annual",
                "period_end": components[0]["end"] if components else None,
                "comparable": comparable, "components": components}
    return {"source": "Yahoo Financial Statements", "periodicity": "annual",
            "period_end": None, "comparable": False, "components": []}


def _combined_statement_period(*periods: dict[str, object]) -> dict[str, object]:
    ends = [str(value["period_end"]) for value in periods if value.get("period_end")]
    units = {str(item.get("unit")) for value in periods for item in value.get("components", [])
             if item.get("unit")}
    return {"source": "Yahoo Financial Statements", "periodicity": "annual",
            "period_end": min(ends) if ends else None,
            "comparable": (len(ends) == len(periods) and len(set(ends)) <= 1
                           and all(value.get("comparable") is True for value in periods)
                           and len(units) <= 1),
            "components": [item for value in periods for item in value.get("components", [])]}


def _yahoo_statement_snapshot(stock: object, *, financial_currency: str = "") -> dict[str, object]:
    """Calcula cifras y periodos juntos, también si faltan fechas en la ficha.

    Yahoo mantiene endpoints separados para ficha e informes financieros. En
    ocasiones la ficha falla en Streamlit Cloud mientras las tablas anuales sí
    responden; aprovecharlas recupera crecimiento, márgenes, balance y caja sin
    inventar datos.
    """

    warnings: list[str] = []

    def fetch(method: str, description: str) -> pd.DataFrame:
        try:
            result = getattr(stock, method)(freq="yearly")
        except Exception as exc:
            warnings.append(f"No se pudo recuperar {description} de Yahoo ({type(exc).__name__}).")
            return pd.DataFrame()
        return result if isinstance(result, pd.DataFrame) else pd.DataFrame()

    income = fetch("get_income_stmt", "la cuenta de resultados")
    balance = fetch("get_balance_sheet", "el balance")
    cashflow = fetch("get_cash_flow", "el estado de flujos de caja")

    def period(frame: pd.DataFrame, labels: tuple[str, ...], *, growth: bool = False) -> dict[str, object]:
        # Currency of quotation must never be substituted for accounting units.
        unit = str(frame.attrs.get("financialCurrency") or frame.attrs.get("currency") or financial_currency or "").upper()
        return _statement_period(frame, labels, growth_comparison=growth, currency=unit)

    revenue = _statement_series(income, ("TotalRevenue", "OperatingRevenue"))
    net_income = _statement_series(
        income,
        ("NetIncome", "NetIncomeCommonStockholders"),
    )
    operating_income = _statement_series(income, ("OperatingIncome",))
    equity = _statement_series(
        balance,
        ("StockholdersEquity", "CommonStockEquity", "TotalEquityGrossMinorityInterest"),
    )
    current_assets = _statement_series(balance, ("CurrentAssets", "TotalCurrentAssets"))
    current_liabilities = _statement_series(
        balance,
        ("CurrentLiabilities", "TotalCurrentLiabilities"),
    )
    debt = _statement_series(balance, ("TotalDebt",))
    cash = _statement_series(
        balance,
        (
            "CashCashEquivalentsAndShortTermInvestments",
            "CashAndCashEquivalents",
            "CashFinancial",
        ),
    )
    free_cashflow = _statement_series(cashflow, ("FreeCashFlow",))
    operating_cash = _statement_series(
        cashflow,
        ("OperatingCashFlow", "TotalCashFromOperatingActivities"),
    )
    capex = _statement_series(cashflow, ("CapitalExpenditure", "CapitalExpenditures"))

    latest_revenue = revenue[0] if revenue else None
    latest_income = net_income[0] if net_income else None
    latest_operating = operating_income[0] if operating_income else None
    average_equity = (
        sum(equity[:2]) / len(equity[:2]) if equity else None
    )
    latest_fcf = free_cashflow[0] if free_cashflow else None
    if latest_fcf is None and operating_cash and capex:
        latest_fcf = operating_cash[0] - abs(capex[0])

    def ratio(numerator: float | None, denominator: float | None) -> float | None:
        if numerator is None or denominator in (None, 0):
            return None
        value = numerator / denominator
        return value if math.isfinite(value) else None

    metrics: dict[str, object | None] = {
        "revenueGrowth": _statement_growth(revenue),
        "earningsGrowth": _statement_growth(net_income),
        "profitMargins": ratio(latest_income, latest_revenue),
        "operatingMargins": ratio(latest_operating, latest_revenue),
        "returnOnEquity": ratio(latest_income, average_equity),
        "currentRatio": ratio(
            current_assets[0] if current_assets else None,
            current_liabilities[0] if current_liabilities else None,
        ),
        "debtToEquity": (
            ratio(debt[0], equity[0]) * 100
            if debt and equity and ratio(debt[0], equity[0]) is not None
            else None
        ),
        "freeCashflow": latest_fcf,
        "totalCash": cash[0] if cash else None,
        "totalDebt": debt[0] if debt else None,
        "operatingCashflow": operating_cash[0] if operating_cash else None,
        "capitalExpenditures": abs(capex[0]) if capex else None,
        "totalRevenue": latest_revenue,
    }
    revenue_period = period(income, ("TotalRevenue", "OperatingRevenue"))
    income_period = period(income, ("NetIncome", "NetIncomeCommonStockholders"))
    # ROE divides by the mean of two equity closings. A missing intervening
    # year must not be labelled a comparable average just because the newest
    # equity date matches the income statement.
    equity_period = period(balance, ("StockholdersEquity", "CommonStockEquity", "TotalEquityGrossMinorityInterest"), growth=True)
    operating_period = period(income, ("OperatingIncome",))
    cash_period = period(cashflow, ("OperatingCashFlow", "TotalCashFromOperatingActivities"))
    capex_period = period(cashflow, ("CapitalExpenditure", "CapitalExpenditures"))
    metrics["_metric_periods"] = {
        "revenueGrowth": period(income, ("TotalRevenue", "OperatingRevenue"), growth=True),
        "earningsGrowth": period(income, ("NetIncome", "NetIncomeCommonStockholders"), growth=True),
        "profitMargins": _combined_statement_period(income_period, revenue_period),
        "operatingMargins": _combined_statement_period(operating_period, revenue_period),
        "returnOnEquity": _combined_statement_period(income_period, equity_period),
        "freeCashflow": (period(cashflow, ("FreeCashFlow",)) if free_cashflow
                         else _combined_statement_period(cash_period, capex_period)),
        "operatingCashflow": cash_period, "capitalExpenditures": capex_period,
        "totalRevenue": revenue_period,
        "currentRatio": _combined_statement_period(
            period(balance, ("CurrentAssets", "TotalCurrentAssets")),
            period(balance, ("CurrentLiabilities", "TotalCurrentLiabilities"))),
        "debtToEquity": _combined_statement_period(period(balance, ("TotalDebt",)), equity_period),
        "totalCash": period(balance, ("CashCashEquivalentsAndShortTermInvestments", "CashAndCashEquivalents", "CashFinancial")),
        "totalDebt": period(balance, ("TotalDebt",)),
    }
    metrics["_metric_periods"] = {key: value for key, value in metrics["_metric_periods"].items()
                                 if metrics.get(key) is not None}
    if warnings:
        metrics["_warnings"] = warnings
    return {key: value for key, value in metrics.items() if value is not None}


def fundamental_symbol_matches(ticker: str, info: dict) -> bool:
    """Reject explicit contradictions before mixing providers or using a cache."""
    if "symbol" not in info:
        return True  # Some partial SEC payloads carry no quote symbol.
    reported = info["symbol"]
    if not isinstance(reported, str) or not reported.strip():
        return False
    try:
        return normalize_ticker(reported) == normalize_ticker(ticker)
    except ValueError:
        return False


def download_fundamental_snapshot(ticker: str) -> dict[str, object]:
    """Combina una fotografía de Yahoo con cuentas oficiales SEC disponibles.

    La respuesta puede ser parcial. Yahoo aporta contexto y valoración; para
    tickers registrados en Estados Unidos, las métricas contables calculadas
    desde EDGAR prevalecen. Si SEC no responde, Yahoo mantiene operativa la app.
    """

    symbol = normalize_ticker(ticker)
    fields = {
        "symbol",
        "shortName",
        "longName",
        "country",
        "sector",
        "industry",
        "quoteType",
        "currency",
        "financialCurrency",
        "exchange",
        "fullExchangeName",
        "returnOnEquity",
        "profitMargins",
        "operatingMargins",
        "grossMargins",
        "returnOnInvestedCapital",
        "revenueGrowth",
        "earningsGrowth",
        "epsGrowthCagr",
        "debtToEquity",
        "currentRatio",
        "freeCashflow",
        "totalCash",
        "totalDebt",
        "operatingCashflow",
        "capitalExpenditures",
        "totalRevenue",
        "mostRecentQuarter",
        "lastFiscalYearEnd",
        "marketCap",
        "forwardPE",
        "trailingPE",
        "priceToBook",
        "enterpriseToEbitda",
        "pegRatio",
        "sharesOutstanding",
        "sharesChangeYoY",
        # Fechas orientativas del próximo evento. Yahoo puede no publicarlas o
        # modificarlas; la capa de oportunidades conserva esa incertidumbre.
        "earningsTimestamp",
        "earningsTimestampStart",
        "earningsTimestampEnd",
        "earningsDate",
        "exDividendDate",
        "dividendDate",
    }
    warnings: list[str] = []
    stock = yf.Ticker(symbol)
    try:
        info = stock.get_info()
    except Exception as exc:
        info = {}
        warnings.append(f"Yahoo no pudo aportar fundamentales de {symbol}: {exc}")
    if not isinstance(info, dict):
        info = {}
    if not fundamental_symbol_matches(symbol, info):
        raise DataDownloadError("Fundamentales de otro instrumento", code="instrument_mismatch")
    yahoo = {key: value for key, value in info.items() if key in fields}
    yahoo.setdefault("symbol", symbol)
    accounting_fields = {
        "returnOnEquity",
        "profitMargins",
        "operatingMargins",
        "revenueGrowth",
        "earningsGrowth",
        "debtToEquity",
        "currentRatio",
        "freeCashflow",
        "totalCash", "totalDebt", "operatingCashflow", "capitalExpenditures", "totalRevenue",
    }
    try:
        official = download_sec_fundamental_snapshot(symbol)
    except (ExternalDataError, ValueError) as exc:
        official = {}
        warnings.append(f"SEC EDGAR no pudo validar {symbol}: {exc}")

    def has_dated_value(snapshot: dict[str, object], key: str) -> bool:
        value = snapshot.get(key)
        try:
            numeric = value is not None and not isinstance(value, bool) and math.isfinite(float(value))
        except (TypeError, ValueError, OverflowError):
            numeric = False
        metadata = snapshot.get("_metric_periods")
        metadata = metadata.get(key) if isinstance(metadata, dict) else None
        return bool(numeric and isinstance(metadata, dict)
                    and pd.notna(pd.to_datetime(metadata.get("period_end"), errors="coerce"))
                    and metadata.get("periodicity") in {"annual", "quarterly", "interim", "ttm", "instant"}
                    and metadata.get("comparable") is not False)

    is_fund = str(yahoo.get("quoteType") or "").upper() in {"ETF", "MUTUALFUND"}
    required_periods = (set() if is_fund else
                        {"revenueGrowth", "earningsGrowth", "operatingMargins", "returnOnEquity", "freeCashflow"})
    pending = sorted(key for key in required_periods
                     if not has_dated_value(official, key) and not has_dated_value(yahoo, key))
    recovered: list[str] = []
    # A numerical provider summary is not evidence of a metric's fiscal period.
    # Fetch the dated statements even if get_info returned all five ratios.
    attempted = bool(pending)
    if attempted:
        try:
            statement_metrics = _yahoo_statement_snapshot(
                stock, financial_currency=str(yahoo.get("financialCurrency") or "")
            )
        except Exception as exc:
            statement_metrics = {}
            warnings.append(
                f"Yahoo no pudo aportar estados financieros de {symbol} ({type(exc).__name__})."
            )
        warnings.extend(str(value) for value in statement_metrics.get("_warnings", []))
        statement_periods = statement_metrics.get("_metric_periods")
        statement_periods = statement_periods if isinstance(statement_periods, dict) else {}
        periods = dict(yahoo.get("_metric_periods") or {})
        sources = dict(yahoo.get("_sources") or {})
        for key in accounting_fields:
            value = statement_metrics.get(key)
            metadata = statement_periods.get(key)
            if (value is None or has_dated_value(yahoo, key) or has_dated_value(official, key)
                    or not isinstance(metadata, dict)):
                continue
            # Replace the ratio AND attach its own components. Never certify an
            # existing Yahoo summary by copying another observation's date.
            yahoo[key] = value
            periods[key] = dict(metadata)
            sources[key] = "Yahoo Financial Statements"
            recovered.append(key)
        yahoo["_metric_periods"] = periods
        yahoo["_sources"] = sources
    result = merge_fundamental_sources(yahoo, official)
    result["_snapshot_version"] = FUNDAMENTAL_SNAPSHOT_VERSION
    unresolved = sorted(key for key in required_periods if not has_dated_value(result, key))
    result["_provenance_recovery"] = {
        "version": FUNDAMENTAL_SNAPSHOT_VERSION, "attempted": attempted,
        "missing_before": pending,
        "recovered_metrics": sorted(key for key in recovered
                                    if result["_sources"].get(key) == "Yahoo Financial Statements"),
        "unresolved_metrics": unresolved,
    }
    if attempted and unresolved:
        warnings.append("Persisten métricas sin periodo verificable tras consultar los estados financieros: "
                        + ", ".join(unresolved) + ".")
    if warnings:
        result["_warnings"] = warnings
    return result


def default_date_range(years: int = 5) -> tuple[date, date]:
    end = date.today()
    return end - timedelta(days=365 * years), end
