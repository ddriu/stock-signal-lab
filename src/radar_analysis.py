"""Pure Radar analyses shared by the browser and the scheduled close worker."""
from __future__ import annotations

from dataclasses import asdict

import pandas as pd

from config import StrategyConfig
from src.analysis_policy import enrich_analysis_rows, position_contexts_from_snapshot
from src.data_sources import benchmark_for_ticker, sector_benchmark
from src.fundamental_filter import FundamentalFilterResult, evaluate_fundamental_filter
from src.fundamentals import FundamentalResult, evaluate_fundamentals
from src.growth_momentum import GrowthMomentumConfig, GrowthMomentumResult, evaluate_growth_momentum
from src.indicators import add_indicators
from src.opportunity import (
    OpportunityResult, RelativeStrengthResult, RiskResult, ValuationResult,
    combine_opportunity, evaluate_relative_strength, evaluate_risk, evaluate_valuation,
)
from src.price_units import normalize_price_frame_units
from src.signal_engine import add_signal_columns, evaluate_latest_signal


def prepare_data(
    raw_data: dict[str, pd.DataFrame],
    raw_fundamentals: dict[str, dict[str, object]],
    reference_data: dict[str, pd.DataFrame],
    config: StrategyConfig,
    *,
    align_reference_dates: bool = False,
    signal_evaluator=evaluate_latest_signal,
) -> tuple[
    dict[str, pd.DataFrame],
    list[dict[str, object]],
    dict[str, FundamentalResult],
    dict[str, ValuationResult],
    dict[str, RelativeStrengthResult],
    dict[str, RiskResult],
    dict[str, OpportunityResult],
]:
    prepared: dict[str, pd.DataFrame] = {}
    summary: list[dict[str, object]] = []
    fundamental_results: dict[str, FundamentalResult] = {}
    valuation_results: dict[str, ValuationResult] = {}
    relative_results: dict[str, RelativeStrengthResult] = {}
    risk_results: dict[str, RiskResult] = {}
    opportunity_results: dict[str, OpportunityResult] = {}
    for ticker, raw_frame in raw_data.items():
        try:
            raw_info = raw_fundamentals.get(ticker, {})
            quote_currency = raw_info.get("currency") or raw_frame.attrs.get("quote_currency")
            normalized_frame = normalize_price_frame_units(raw_frame, quote_currency)
            frame = add_signal_columns(add_indicators(normalized_frame, config), config)
            signal = signal_evaluator(frame, config, ticker=ticker)
        except ValueError as exc:
            summary.append({"Ticker": ticker, "Estado": f"Sin señal: {exc}"})
            continue
        prepared[ticker] = frame
        fundamentals = evaluate_fundamentals(raw_fundamentals.get(ticker, {}), ticker)
        fundamental_results[ticker] = fundamentals
        valuation = evaluate_valuation(raw_fundamentals.get(ticker, {}), ticker)
        valuation_results[ticker] = valuation
        broad_name = benchmark_for_ticker(ticker)
        sector_name = sector_benchmark(fundamentals.sector, ticker)
        relative = evaluate_relative_strength(
            ticker,
            frame,
            _reference_through(reference_data.get(broad_name), signal.as_of)
            if align_reference_dates else reference_data.get(broad_name),
            broad_name=broad_name,
            sector=(_reference_through(reference_data.get(sector_name), signal.as_of)
                    if align_reference_dates else reference_data.get(sector_name)) if sector_name else None,
            sector_name=sector_name,
        )
        relative_results[ticker] = relative
        risk = evaluate_risk(ticker, frame)
        risk_results[ticker] = risk
        opportunity = combine_opportunity(
            ticker,
            fundamentals,
            valuation,
            signal,
            relative,
            risk,
        )
        opportunity_results[ticker] = opportunity
        latest = frame.dropna(subset=["sma_long", "rsi"]).iloc[-1]
        summary.append(
            {
                "Ticker": ticker,
                "Oportunidad": opportunity.score,
                "Confianza datos": opportunity.confidence_pct,
                "Lectura conjunta": opportunity.label,
                "Calidad empresa": (
                    float(fundamentals.score) if fundamentals.score is not None else float("nan")
                ),
                "Valoración": (
                    float(valuation.score) if valuation.score is not None else float("nan")
                ),
                "Momento entrada": signal.score,
                "Fuerza relativa": (
                    float(relative.score) if relative.score is not None else float("nan")
                ),
                "Riesgo controlado": (
                    float(risk.score) if risk.score is not None else float("nan")
                ),
                "Sector": fundamentals.sector or "Sin clasificar",
                "País": fundamentals.country or "Sin clasificar",
                "Moneda": str(fundamentals.currency or quote_currency or "").upper(),
                "Cobertura fundamental": fundamentals.coverage_pct,
                "Lectura entrada": signal.label,
                "Si ya la tienes": signal.position_label,
                "Motivo posición": (
                    "; ".join(signal.risk_factors[:2])
                    if signal.risk_factors
                    else "Sin deterioro técnico confirmado"
                ),
                "Cierre": float(latest["close"]),
                "RSI": float(latest["rsi"]),
                "Fuerza 3 meses": float(latest["momentum_medium_pct"]),
                "Desde su máximo": float(latest["distance_high_pct"]),
                "Actividad": float(latest["volume_ratio"]),
                "Nuevo máximo reciente": "Sí" if bool(latest["breakout"]) else "No",
                "Fecha": signal.as_of.date(),
            }
        )
    return (
        prepared,
        summary,
        fundamental_results,
        valuation_results,
        relative_results,
        risk_results,
        opportunity_results,
    )


def _reference_through(frame: pd.DataFrame | None, signal_date) -> pd.DataFrame | None:
    if frame is None:
        return None
    return frame.loc[frame.index.date <= pd.Timestamp(signal_date).date()]


def _enrich_current_analysis_policy(
    summary: list[dict[str, object]],
    prepared: dict[str, pd.DataFrame],
    raw_fundamentals: dict[str, dict[str, object]],
    reference_data: dict[str, pd.DataFrame],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    *,
    strategy: StrategyConfig | None = None,
    position_snapshot: pd.DataFrame | None = None,
    held_tickers: list[str] | tuple[str, ...] = (),
    align_reference_dates: bool = False,
    growth_evaluator=evaluate_growth_momentum,
    row_enricher=enrich_analysis_rows,
) -> list[dict[str, object]]:
    """Enriquece copias; los fallos dejan cobertura pendiente, no una compra."""

    growth_results: dict[str, GrowthMomentumResult] = {}
    fundamental_filters: dict[str, FundamentalFilterResult] = {}
    growth_failures: dict[str, str] = {}
    comparative_failures: dict[str, str] = {}
    growth_config = GrowthMomentumConfig()
    signal_dates = {row.get("Ticker"): row.get("Fecha") for row in summary}
    for ticker, frame in prepared.items():
        try:
            benchmark = reference_data.get(benchmark_for_ticker(ticker))
            if align_reference_dates:
                benchmark = _reference_through(benchmark, signal_dates.get(ticker))
            growth_results[ticker] = growth_evaluator(
                ticker=ticker,
                frame=frame,
                info=raw_fundamentals.get(ticker, {}),
                relative=relative_results.get(ticker),
                risk=risk_results.get(ticker),
                broad_market=benchmark,
                config=growth_config,
            )
        except (ValueError, KeyError, TypeError) as exc:
            growth_failures[ticker] = str(exc) or type(exc).__name__
        try:
            fundamental_filters[ticker] = evaluate_fundamental_filter(
                raw_fundamentals.get(ticker, {}),
                ticker,
            )
        except (ValueError, KeyError, TypeError) as exc:
            comparative_failures[ticker] = str(exc) or type(exc).__name__
    contexts = position_contexts_from_snapshot(
        position_snapshot.to_dict("records")
        if position_snapshot is not None and not position_snapshot.empty
        else []
    )
    return row_enricher(
        [
            {
                **row,
                "Fuente": (prepared.get(str(row.get("Ticker") or ""), pd.DataFrame()).attrs.get("provider")
                           or row.get("Fuente") or "Fuente de precio sin verificar"),
                "Moneda": prepared.get(str(row.get("Ticker") or ""), pd.DataFrame()).attrs.get("display_currency"),
                "Incidencia principal": growth_failures.get(str(row.get("Ticker") or "")),
                "Incidencia comparativa": comparative_failures.get(str(row.get("Ticker") or "")),
            }
            for row in summary
        ],
        growth_results=growth_results,
        fundamental_filters=fundamental_filters,
        fundamental_info=raw_fundamentals,
        position_contexts=contexts,
        held_tickers=held_tickers,
        config={
            "growth": asdict(growth_config),
            "technical": asdict(strategy or StrategyConfig()),
        },
    )
