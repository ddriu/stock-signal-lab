"""Catálogo estable de oportunidades a partir de favoritas y análisis guardados."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
import math

import pandas as pd

from src.analysis_policy import decode_policy_note
from src.data_loader import resolve_analysis_ticker
from src.digest_methods import method_readings


VERIFIED_RADAR_READING = "Revisado y guardado"


def _ticker(value: object) -> str:
    ticker = str(value or "").strip().upper()
    return resolve_analysis_ticker(ticker) if ticker else ""


def _optional_number(value: object) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _date_text(value: object) -> str:
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return "Sin comprobar"
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        return str(value)
    return parsed.date().isoformat()


def _latest_snapshots(snapshots: pd.DataFrame) -> dict[str, dict[str, object]]:
    if snapshots.empty or "ticker" not in snapshots.columns:
        return {}
    ordered = snapshots.copy()
    ordered["_ticker"] = ordered["ticker"].map(_ticker)
    if "analyzed_at" in ordered.columns:
        ordered["_analyzed_at"] = pd.to_datetime(
            ordered["analyzed_at"], errors="coerce"
        )
        ordered = ordered.sort_values("_analyzed_at", ascending=False, na_position="last")
    latest: dict[str, dict[str, object]] = {}
    for row in ordered.to_dict("records"):
        ticker = _ticker(row.get("_ticker"))
        if ticker and ticker not in latest:
            latest[ticker] = row
    return latest


def _verified_entry(policy, snapshot, ticker, price_date, identity):
    """Bind the displayed columns to the exact technical observation."""
    if (not policy or not identity or policy.get("snapshot_id") != identity
            or policy.get("ticker") != ticker or policy.get("as_of") != price_date
            or not isinstance(policy.get("technical_entry"), Mapping)):
        return False
    prices = (policy.get("price"), snapshot.get("price"))
    if not all(isinstance(p, (int, float)) and not isinstance(p, bool)
               and math.isfinite(p) and p > 0 for p in prices):
        return False
    readings = method_readings(policy, snapshot, session=price_date,
        price_bound=math.isclose(*prices, rel_tol=1e-9, abs_tol=1e-9),
        quality=policy.get("data_quality") or {})
    return readings["technical"]["verified"]


def _saved_row(ticker: str, snapshot: dict[str, object]) -> dict[str, object]:
    return {
        "Ticker": ticker,
        "Oportunidad": _optional_number(snapshot.get("opportunity_score")),
        "Confianza datos": None,
        "Lectura conjunta": str(
            snapshot.get("opportunity_label") or "Análisis guardado"
        ),
        "Calidad empresa": _optional_number(snapshot.get("company_score")),
        "Valoración": _optional_number(snapshot.get("valuation_score")),
        "Momento entrada": _optional_number(snapshot.get("entry_score")),
        "Fuerza relativa": _optional_number(snapshot.get("relative_score")),
        "Riesgo controlado": _optional_number(snapshot.get("risk_score")),
        "Lectura entrada": str(snapshot.get("entry_label") or "Sin lectura"),
        "Si ya la tienes": str(snapshot.get("position_label") or "Revisar"),
        "Cierre": _optional_number(snapshot.get("price")),
        "RSI": None,
        "Fuerza 3 meses": None,
        "Desde su máximo": None,
        "Actividad": None,
        "Nuevo máximo reciente": "N/D",
        "Fecha": _date_text(snapshot.get("analyzed_at")),
        "Comprobación": "Pendiente de actualizar",
        "Origen": "Último análisis guardado",
    }


def _pending_row(ticker: str) -> dict[str, object]:
    return {
        "Ticker": ticker,
        "Oportunidad": None,
        "Confianza datos": None,
        "Lectura conjunta": "Pendiente de comprobar",
        "Calidad empresa": None,
        "Valoración": None,
        "Momento entrada": None,
        "Fuerza relativa": None,
        "Riesgo controlado": None,
        "Lectura entrada": "Sin análisis previo",
        "Si ya la tienes": "Revisar",
        "Cierre": None,
        "RSI": None,
        "Fuerza 3 meses": None,
        "Desde su máximo": None,
        "Actividad": None,
        "Nuevo máximo reciente": "N/D",
        "Fecha": "Sin comprobar",
        "Comprobación": "Sin análisis previo",
        "Origen": "Favorita",
    }


def build_opportunity_catalog(
    favorite_tickers: Iterable[object],
    snapshots: pd.DataFrame,
    live_summary: Iterable[dict[str, object]],
    *,
    verified_review: Mapping[str, tuple[str, str]] | None = None,
) -> list[dict[str, object]]:
    """Incluye toda favorita y prioriza los datos recalculados en esta sesión.

    El catálogo no presenta una fotografía antigua como si fuera actual: conserva
    sus notas para orientar al usuario y la marca expresamente como pendiente.
    """

    favorites: list[str] = []
    for value in favorite_tickers:
        ticker = _ticker(value)
        if ticker and ticker not in favorites:
            favorites.append(ticker)

    live_by_ticker: dict[str, dict[str, object]] = {}
    live_order: list[str] = []
    for raw_row in live_summary:
        row = dict(raw_row)
        ticker = _ticker(row.get("Ticker"))
        if not ticker:
            continue
        row["Ticker"] = ticker
        row["Comprobación"] = "Actualizado en esta sesión"
        row["Origen"] = "Datos actuales"
        live_by_ticker[ticker] = row
        if ticker not in live_order:
            live_order.append(ticker)

    latest = _latest_snapshots(snapshots)
    confirmed: dict[str, dict[str, object]] = {}
    if verified_review and {"ticker", "analyzed_at", "note"}.issubset(snapshots.columns):
        candidates = snapshots.loc[snapshots["ticker"].isin(verified_review)]
        for snapshot in candidates.to_dict("records"):
            ticker = str(snapshot["ticker"])
            price_date, identity = verified_review[ticker]
            if ticker in confirmed or _date_text(snapshot["analyzed_at"]) != price_date:
                continue
            policy = decode_policy_note(snapshot["note"])
            if _verified_entry(policy, snapshot, ticker, price_date, identity):
                confirmed[ticker] = {
                    **_saved_row(ticker, snapshot),
                    "Moneda": policy["currency"],
                    "Comprobación": VERIFIED_RADAR_READING,
                    "Origen": "Revisión guardada del Radar",
                }
    ordered_tickers = [*favorites]
    ordered_tickers.extend(
        ticker for ticker in live_order if ticker not in ordered_tickers
    )

    catalog: list[dict[str, object]] = []
    for ticker in ordered_tickers:
        if ticker in confirmed and (
            ticker not in live_by_ticker
            or str(live_by_ticker[ticker].get("Fecha") or "")[:10] <= confirmed[ticker]["Fecha"]
        ):
            catalog.append(confirmed[ticker])
        elif ticker in live_by_ticker:
            catalog.append(live_by_ticker[ticker])
        elif ticker in latest:
            catalog.append(_saved_row(ticker, latest[ticker]))
        else:
            catalog.append(_pending_row(ticker))
    return catalog
