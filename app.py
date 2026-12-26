"""Interfaz Streamlit de Stock Signal Lab.

Ejecutar con: ``streamlit run app.py``
Versión de estabilización auditada: 2026-10-03.
"""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, fields, replace
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4
import html
from hashlib import sha256
import importlib
import logging
import inspect
import json
from math import isfinite

import pandas as pd
import streamlit as st

from config import BacktestConfig, StrategyConfig
import src.investment_runtime as _investment_runtime_module

if getattr(_investment_runtime_module, "INVESTMENT_RUNTIME_VERSION", "") != "home-review-v3":
    _investment_runtime_module = importlib.reload(_investment_runtime_module)
prepare_investment_runtime = _investment_runtime_module.prepare_investment_runtime

prepare_investment_runtime()

from src.view_cache import get_or_build_view, invalidate_view_cache
from src.portfolio_view_context import reconcile_home_views
import src.runtime_compat as _analysis_runtime_module

if (getattr(_analysis_runtime_module, "RUNTIME_COMPAT_VERSION", "") != "arena-universe-runtime-v3"
        or getattr(_analysis_runtime_module, "RADAR_CLOSE_RUNTIME_VERSION", "") != "radar-recovery-runtime-v4"):
    _analysis_runtime_module = importlib.reload(_analysis_runtime_module)
prepare_analysis_runtime = _analysis_runtime_module.prepare_analysis_runtime

prepare_analysis_runtime()
_analysis_runtime_module.prepare_radar_runtime()
_JOURNAL_RESOURCE_VERSION = _analysis_runtime_module.JOURNAL_RESOURCE_VERSION

from src.session_journal import session_journal
from src.market_cache_ui import hydrate_saved_market, valuation_frames, poll_saved_market_revision

import src.analysis_policy as _analysis_policy_module

# Un despliegue en caliente puede conservar las funciones anteriores en memoria.
# Recarga la API antes de enlazar sus símbolos; no se omiten los controles nuevos
# ni se cambian las reglas del motor para ocultar una incompatibilidad de versión.
if any(
    "fundamental_info" not in inspect.signature(function).parameters
    for function in (
        _analysis_policy_module.enrich_analysis_rows,
        _analysis_policy_module.build_policy_snapshot,
    )
):
    _analysis_policy_module = importlib.reload(_analysis_policy_module)

from src.analysis_policy import (
    COMPARATIVE_STRATEGY_ID,
    PRIMARY_STRATEGY_ID,
    build_policy_snapshot,
    decode_policy_note,
    encode_policy_note,
    enrich_analysis_rows,
    position_contexts_from_snapshot,
)
from src.alerts import normalize_alert_preferences
# A hot deployment may retain the previous data module, without its new
# provenance-version export. Refresh before binding it or importing consumers.
import src.data_loader as _data_loader_module

if (getattr(_data_loader_module, "FUNDAMENTAL_SNAPSHOT_VERSION", "") != "dated_statement_fallback_v2"
        or getattr(_data_loader_module, "PRICE_VALIDATION_VERSION", "") != "completed-session-ohlc-order-v1"
        or not {"validator", "prefer_metadata"}.issubset(
            inspect.signature(_data_loader_module.download_prices).parameters)):
    _data_loader_module = importlib.reload(_data_loader_module)

import src.hourly_market_schedule as _daily_price_runtime_module
_daily_price_validator = getattr(_daily_price_runtime_module, "validated_completed_daily_prices", None)
if (not callable(_daily_price_validator)
        or "require_currency" not in inspect.signature(_daily_price_validator).parameters):
    _daily_price_runtime_module = importlib.reload(_daily_price_runtime_module)
import src.radar_review as _radar_review_runtime_module
if not {"diagnostic_code", "price_verified"}.issubset(
        getattr(_radar_review_runtime_module.RadarOutcome, "__dataclass_fields__", {})):
    _radar_review_runtime_module = importlib.reload(_radar_review_runtime_module)

import src.indicators as _indicator_runtime_module
if getattr(_indicator_runtime_module, "PRICE_METADATA_VERSION", "") != "preserved-price-metadata-v1":
    _indicator_runtime_module = importlib.reload(_indicator_runtime_module)

from src.alert_runner import run_daily_alerts
from src.saved_close_report import archive_saved_close_report
from src.analysis_snapshots import persist_analysis_batch_snapshots
from src.radar_review import BATCH_SIZE as RADAR_BATCH_SIZE, RadarOutcome, RadarReview
from src.radar_analysis import (
    prepare_data as _prepare_analysis_data,
    _reference_through,
    _enrich_current_analysis_policy as _apply_analysis_policy,
)
from src.radar_cycle import (new_cycle, pause_cycle, radar_context, release_interrupted_block,
                             run_close_batch, seal_close_policy)
from src.radar_inputs import RadarInputReader, published_sessions
from src.entry_data_gate import ENTRY_DATA_REASONS, normalized_quote_currency_verified, verified_entry_prices
from src.approximate_returns import build_approximate_return_report
from src.auth import (
    AuthConfig,
    load_auth_accounts,
    managed_usernames,
    persistent_journal_enabled,
    require_login,
)
from src.backtesting import BacktestResult, run_backtest
from src.benchmark_outperformance import (
    HORIZONS as BENCHMARK_HORIZONS,
    StrategyEvidence,
    evaluate_benchmark_outperformance,
)
from src.brand import (
    BRAND_FAVICON_SVG,
    brand_mark_html,
    contextual_icon,
    icon_html,
)
from src.current_positions import (
    REFERENCE_COST,
    REFERENCE_ENTRY,
    REFERENCE_GAIN,
    REFERENCE_OPTIONS,
    REFERENCE_RETURN,
    estimate_current_position,
    snapshot_with_current_position,
    snapshot_without_positions,
)
from src.conviction import MANUAL_OPTIONS, evaluate_conviction, summarize_conviction
from src.dashboard import build_position_dashboard
from src.data_loader import (
    DataDownloadError,
    FUNDAMENTAL_SNAPSHOT_VERSION,
    TickerSearchResult,
    download_fundamental_snapshot,
    download_prices,
    resolve_analysis_ticker,
    search_result_market_group,
    search_instruments,
)
from src.price_units import format_quote_price, normalize_price_frame_units, resolve_quote_unit
from src.market_analysis import InstrumentReport, build_instrument_report
from src.market_data_quality import quote_freshness, recent_market_prices, us_daily_session_is_closed
from src.data_sources import (
    ExternalDataError,
    FxSnapshot,
    PriceVerification,
    benchmark_for_ticker,
    compare_verified_price,
    convert_currency,
    download_alpha_vantage_latest_close,
    download_ecb_fx_snapshot,
    sector_benchmark,
)
from src.fundamentals import FundamentalResult, evaluate_fundamentals
from src.fundamental_filter import (
    FundamentalFilterResult,
    evaluate_fundamental_filter,
)
from src.growth_momentum import (
    SECTOR_PROFILES,
    GrowthMomentumConfig,
    GrowthMomentumResult,
    calculate_growth_position_plan,
    evaluate_growth_momentum,
    growth_fundamental_status,
    next_growth_analysis_batch,
    quote_price_to_eur,
)
# Streamlit puede conservar módulos de la versión anterior al volver a ejecutar
# app.py. Actualiza primero la dependencia de nombres y después sus consumidores
# antes de importar una API nueva; una instalación en frío ya trae las versiones
# esperadas y no necesita recargarlas en cada interacción.
import src.instruments as _instruments_module

if (
    getattr(_instruments_module, "COMPANY_NAMES_VERSION", "") != "company-names-v1"
    or not hasattr(_instruments_module, "resolve_company_name")
):
    _instruments_module = importlib.reload(_instruments_module)

from src.instruments import resolve_company_name
import src.growth_candidates as _growth_candidates_module

if (
    getattr(_growth_candidates_module, "GROWTH_CANDIDATE_PRESENTATION_VERSION", "")
    != "company-names-v1"
    or "fundamental_info" not in inspect.signature(_growth_candidates_module.build_growth_candidate_rows).parameters
):
    _growth_candidates_module = importlib.reload(_growth_candidates_module)

from src.growth_candidates import GROWTH_CANDIDATE_GROUPS, build_growth_candidate_rows
from src.email_sender import (
    EmailConfigurationError,
    EmailDeliveryError,
    load_email_config,
    send_test_email,
)
from src.entry_opportunity import (
    EntryOpportunityResult,
    STATUS_BUYABLE,
    STATUS_EVENT,
    STATUS_EXTENDED,
    STATUS_WAIT_PRICE,
    actionable_sector_concentrations,
    evaluate_entry_opportunity,
    non_linking_ticker_text,
    opportunity_status_counts,
)
from src.favorite_tags import (
    FAVORITE_TAGS,
    favorite_tags_from_value,
    suggest_favorite_tags,
)
from src.indicators import add_indicators
from src.journal import DEFAULT_DDRIU_ACCOUNTS, MAX_FAVORITES, calculate_open_positions
from src.journal import (
    PRIVATE_INVESTMENT_PLATFORMS,
    PRIVATE_INVESTMENT_STATUSES,
    PORTFOLIO_ACCOUNT_STATUSES,
)
from src.msn_research import build_msn_research_links
from src.app_routes import LOCAL_ROUTES, PRIMARY_ROUTES, ROUTES, TOOLS_GROUPS, Route, route_for_state
from src.navigation import (
    analysis_refresh_tickers,
    daily_refresh_due,
    direct_ticker_from_query,
    growth_radar_ticker_groups,
    market_data_freshness_rows,
    merge_analysis_ticker_sources,
    next_daily_refresh_batch,
    sanitize_favorite_selection,
)
from src.opportunity_catalog import VERIFIED_RADAR_READING, build_opportunity_catalog
from src.opportunity_status import measured_count_label, opportunity_coverage
import src.paper_simulation as _paper_simulation_module

# Streamlit puede volver a ejecutar ``app.py`` sin invalidar módulos ya cargados.
# Si el despliegue anterior aún conserva la dataclass de cinco campos, se recarga
# el motor antes de importar sus símbolos. Así no se mezcla una interfaz nueva con
# posiciones antiguas durante un hot deploy.
if (
    "valuation_mode"
    not in getattr(
        _paper_simulation_module.PaperPosition,
        "__dataclass_fields__",
        {},
    )
    or getattr(_paper_simulation_module, "PAPER_ENGINE_VERSION", "") != "paper-v2"
    or not hasattr(_paper_simulation_module, "_position_valuation_mode")
    or "buy_hold_coverage_pct" not in getattr(
        _paper_simulation_module.PaperSnapshot, "__dataclass_fields__", {}
    )
    or "benchmark_coverage_pct" not in getattr(
        _paper_simulation_module.PaperSnapshot, "__dataclass_fields__", {}
    )
):
    _paper_simulation_module = importlib.reload(_paper_simulation_module)

from src.paper_simulation import (
    PAPER_ENGINE_VERSION,
    PaperAssumptions,
    PaperOrder,
    PaperPosition,
    PaperSnapshot,
    PaperState,
    PaperTrade,
    build_paper_rotation_dashboard,
    compute_paper_scorecard,
    fill_pending_orders,
    mark_to_market,
    propose_paper_orders,
    seed_paper_portfolio,
)
from src.supabase_journal import JournalStorageError
from src.storage import GROUP_PORTFOLIO_OWNER, create_journal
from src.opportunity import (
    OpportunityResult,
    RelativeStrengthResult,
    RiskResult,
    ValuationResult,
    combine_opportunity,
    evaluate_relative_strength,
    evaluate_risk,
    evaluate_valuation,
)
from src.portfolio import compare_switch, value_holding
from src.portfolio_export import build_portfolio_excel
from src.portfolio_history import build_portfolio_history
from src.speculative import (
    SpeculativeCandidate,
    assess_speculative_candidate,
    discover_speculative_candidates,
    is_speculative_rate_limit_error,
    rank_speculative_assessments,
    speculative_discovery_error_message,
)
from src.portfolio_snapshot_import import (
    account_summaries_from_positions,
    import_portfolio_workbook_snapshot,
    parse_portfolio_snapshot_excel,
)
from src.portfolio_snapshot import (
    compare_portfolio_valuations,
    latest_portfolio_snapshot,
    portfolio_platform_reconciliation,
    preferred_portfolio_summary,
    reconcile_current_portfolio,
    refresh_portfolio_snapshot_prices,
)
from src.portfolio_decisions import (
    build_portfolio_decision_rows,
)
from src.portfolio_overview_ui import render_portfolio_overview
from src.reconciled_portfolio_loader import load_reconciled_portfolio
from src.reconciled_portfolio_ui import (
    render_reconciled_workbook_import,
    render_reconciled_accounting_details,
    render_position_review_table,
)
from src.position_review import build_position_review_rows
import src.portfolio_rotation as _portfolio_rotation_module

if (
    getattr(_portfolio_rotation_module, "ROTATION_PRESENTATION_VERSION", "")
    != "company-names-v1"
):
    _portfolio_rotation_module = importlib.reload(_portfolio_rotation_module)

from src.portfolio_rotation import (
    CANDIDATE_REJECTION_LABELS,
    HORIZON_POLICIES,
    ROTATION_COLORS,
    RotationDashboard,
    build_pair_correlations,
    build_recovery_hurdles,
    build_rotation_priorities,
    build_rotation_dashboard,
    summarize_candidate_eligibility,
)
from src.portfolio_thesis import (
    apply_thesis_invalidations,
    build_position_plan_update_rows,
    build_thesis_update_rows,
    thesis_invalidations,
)
from src.recommendations import (
    build_entry_guide,
    build_profit_taking_plan,
    historical_forward_return_study,
)
from src.return_calibration import (
    MINIMUM_RELIABLE_SAMPLES,
    calibrate_score_returns,
    calibration_for_score,
)
from src.risk import calculate_manual_order_plan, calculate_position_plan
from src.sector_comparison import HORIZON_SESSIONS, compare_sector
from src.segofactoring_import import (
    import_segofactoring_rows,
    parse_segofactoring_excel,
)
from src.signal_engine import add_signal_columns, evaluate_latest_signal
from src.staircase_projection import (
    DEFAULT_SCENARIOS,
    StaircaseProjectionConfig,
    default_horizons,
    project_scenarios,
    simulate_projection_ranges,
    summarize_projection,
)
from src.ui import (
    APP_CSS,
    PROFILE_NAMES,
    signal_tone,
    strategy_profile_defaults,
)
from src.visualization import (
    annual_portfolio_chart,
    backtest_chart,
    chart_period_frame,
    correlation_heatmap,
    momentum_chart,
    normalized_comparison_chart,
    portfolio_evolution_chart,
    portfolio_snapshot_allocation_chart,
    portfolio_snapshot_history_chart,
    price_chart,
    private_investments_chart,
    rotation_allocation_chart,
    return_calibration_chart,
    risk_return_chart,
    staircase_projection_chart,
    staircase_range_chart,
)

# Bind the simplified views only after compatibility repairs have refreshed
# the legacy analysis/company-name dependencies they also consume.
from src.investment_workspace_ui import render_investment_home, render_investment_workspace
from src.investment_results_ui import render_investment_results


st.set_page_config(
    page_title="Stock Signal Lab",
    page_icon=BRAND_FAVICON_SVG,
    layout="wide",
)

MAIN_OPTIONS = ["Inicio", "Invertir", "Carteras", "Favoritos", "Resultados", "Analizar", "Más"]
ANALYSIS_OPTIONS = [
    "Radar",
    "Resumen diario",
    "Oportunidades",
    "Empresa",
    "Estrategias",
    "Validar",
    "Panel anterior",
]
ANALYSIS_LABELS = {
    "Radar": "◎ Mi radar",
    "Resumen diario": "◷ Cinco sesiones",
    "Oportunidades": "🎯 Entradas hoy",
    "Empresa": "↗ Empresa",
    "Estrategias": "◱ Estrategias",
    "Validar": "✓ Validar método",
    "Panel anterior": "▦ Panel anterior",
}
COMPANY_OPTIONS = ["Análisis individual", "Comparar empresas"]
STRATEGY_OPTIONS = [
    "Crecimiento y momentum",
    "Calidad fundamental",
    "Ventaja relativa",
    "Especulativas",
]
VALIDATION_OPTIONS = [
    "Resultados del modelo",
    "Evolución del análisis",
    "Resultado posterior",
    "Backtest técnico",
    "Auditoría de estrategias",
]
ANALYSIS_VIEW_DESCRIPTIONS = {
    "Resumen diario": (
        "Tu cartera y favoritas con las notas de cinco sesiones, cambios explicados "
        "y el mismo informe versionado que el correo. Sin descargas al abrir."
    ),
    "Resultados del modelo": (
        "Compara las cuatro estrategias congeladas, sus operaciones y su riesgo con índices. "
        "El seguimiento virtual está separado de tu cartera real."
    ),
    "Auditoría de estrategias": (
        "Comprueba las recomendaciones guardadas con lotes virtuales y precios posteriores. "
        "No modifica tu cartera, las señales actuales ni los correos."
    ),
    "Radar": (
        "Lectura comparativa: ordena tus favoritas por calidad, valoración, entrada "
        "y riesgo; conserva las empresas en espera o pendientes de datos."
    ),
    "Oportunidades": (
        "Filtra el radar por precio actual: distingue una entrada posible hoy de una "
        "buena empresa que llega tarde, está cara o tiene un evento próximo."
    ),
    "Análisis individual": (
        "Lectura complementaria de negocio, valoración, entrada, gestión y riesgo. "
        "Sus notas no se mezclan con las de crecimiento y momentum."
    ),
    "Comparar empresas": (
        "Compara de dos a diez empresas semejantes sin confundir precio nominal con valor."
    ),
    "Crecimiento y momentum": (
        "Enfoque principal: crecimiento del negocio y fortaleza del precio, con contexto "
        "de mercado y riesgo. El contexto cíclico/estacional requiere evidencia validable."
    ),
    "Calidad fundamental": (
        "Comprueba valoración, rentabilidad, crecimiento, deuda y márgenes. Sirve para "
        "estudiar el negocio; el momento de compra se mantiene separado."
    ),
    "Ventaja relativa": (
        "Compara cartera y favoritas con una referencia de mercado a corto, medio y largo "
        "plazo. Muestra evidencia observada y cobertura; no promete rentabilidad futura."
    ),
    "Especulativas": (
        "Busca small caps líquidas fuera de tus favoritas y les aplica controles de "
        "liquidez, riesgo, timing y beneficio/riesgo."
    ),
    "Evolución del análisis": (
        "Muestra cómo cambiaron el precio y las notas guardadas de una empresa entre revisiones."
    ),
    "Resultado posterior": (
        "Comprueba qué ocurrió después de señales pasadas. Sirve para validar el método; "
        "no es una cuarta recomendación actual."
    ),
    "Backtest técnico": (
        "Simula las reglas sobre datos pasados, con costes y stops, para detectar fragilidad; "
        "no predice la próxima subida."
    ),
}
LEGACY_ANALYSIS_ROUTES = {
    "Crecimiento": (
        "Estrategias",
        "analysis_strategy_navigation",
        "Crecimiento y momentum",
    ),
    "Crecimiento y momentum": (
        "Estrategias",
        "analysis_strategy_navigation",
        "Crecimiento y momentum",
    ),
    "Superar índice": (
        "Estrategias",
        "analysis_strategy_navigation",
        "Ventaja relativa",
    ),
    "Objetivo 30+ días": (
        "Validar",
        "analysis_validation_navigation",
        "Resultado posterior",
    ),
    "Comparador sectorial": (
        "Empresa",
        "analysis_company_navigation",
        "Comparar empresas",
    ),
    "Historial guardado": (
        "Validar",
        "analysis_validation_navigation",
        "Evolución del análisis",
    ),
    "Prueba histórica": (
        "Validar",
        "analysis_validation_navigation",
        "Backtest técnico",
    ),
}
def apply_visual_theme() -> None:
    """Aplica una capa visual responsive sin alterar los componentes financieros."""

    st.markdown(f"<style>/* ssl-ui: native-navigation-v1 */{APP_CSS}</style>", unsafe_allow_html=True)


@st.cache_data(ttl=3_600, max_entries=350, show_spinner=False)
def cached_download(
    ticker: str,
    start: date,
    end: date,
    auto_adjust: bool,
    refresh_token: str = "",
    *, review_clock: str = "",
) -> pd.DataFrame:
    """Caché de red con una clave que permite forzar una consulta nueva."""

    if review_clock:
        from src.hourly_market_schedule import validated_completed_daily_prices
        return download_prices(
            ticker, start, end, auto_adjust=auto_adjust, prefer_metadata=True,
            validator=lambda symbol, frame: validated_completed_daily_prices(
                symbol, frame, now=review_clock, require_currency=True),
        )
    return download_prices(ticker, start, end, auto_adjust=auto_adjust)


@st.cache_data(ttl=21_600, max_entries=300, show_spinner=False)
def cached_fundamentals(
    ticker: str,
    refresh_token: str = "",
    source_version: str = FUNDAMENTAL_SNAPSHOT_VERSION,
) -> dict[str, object]:
    """Versioned data cache; a provenance-method change cannot reuse old ratios.

    source_version is deliberately part of Streamlit's argument hash even
    though the downloader reads the current implementation directly.
    """

    return download_fundamental_snapshot(ticker)


@st.cache_data(ttl=86_400, max_entries=2, show_spinner=False)
def cached_fx_rates() -> FxSnapshot:
    """Tipos de referencia diarios; una consulta basta para todas las empresas."""

    return download_ecb_fx_snapshot()


@st.cache_data(ttl=86_400, max_entries=100, show_spinner=False)
def cached_price_verification(ticker: str, api_key: str) -> PriceVerification:
    """Comprobación opcional del cierre mediante un segundo proveedor."""

    return download_alpha_vantage_latest_close(ticker, api_key)


@st.cache_data(ttl=86_400, max_entries=200, show_spinner=False)
def cached_company_search(query: str) -> list[TickerSearchResult]:
    """Evita repetir búsquedas iguales durante el día."""

    return search_instruments(query, max_results=25)


SPECULATIVE_RETRY_COOLDOWN_MINUTES = 15


@st.cache_data(ttl=21_600, max_entries=1, show_spinner=False)
def cached_speculative_candidates() -> list[SpeculativeCandidate]:
    """Universo externo estable durante seis horas para no saturar al proveedor."""

    return discover_speculative_candidates(limit=12)


@st.cache_resource(show_spinner=False)
def speculative_candidate_memory() -> dict[str, object]:
    """Último universo público válido, compartido mientras el proceso siga activo."""

    return {"candidates": [], "as_of": ""}


@st.cache_resource(show_spinner=False)
def _cached_journal_for_runtime(owner: str, contract_version: str):
    """Key journal resources by owner and backend contract, not process age."""
    return create_journal(owner)


def cached_journal(owner: str):
    return _cached_journal_for_runtime(owner, _JOURNAL_RESOURCE_VERSION)


def apply_section_layout(section: str, analysis_section: str = "") -> None:
    """No se monta una barra lateral de trabajo en ninguna ruta."""
    st.markdown(
        """
        <style>
        [data-testid="stSidebar"],
        [data-testid="stSidebarCollapsedControl"] {
            display: none !important;
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def parse_tickers(raw_value: str) -> list[str]:
    values = raw_value.replace(";", ",").replace("\n", ",").split(",")
    return list(
        dict.fromkeys(
            resolve_analysis_ticker(value)
            for value in values
            if value.strip()
        )
    )


def format_pct(value: float) -> str:
    return f"{value:+.2f}%"


def friendly_factor(text: str) -> str:
    """Convierte un fragmento técnico en una frase legible."""

    return text[:1].upper() + text[1:] if text else text


def build_favorite_catalog(
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
) -> tuple[list[str], dict[str, str]]:
    """Une favoritos privados y compartidos sin duplicar empresas."""

    sources: dict[str, set[str]] = {}
    names: dict[str, str] = {}
    tags_by_ticker: dict[str, list[str]] = {}
    for frame, source in (
        (private_favorites, "privada"),
        (group_favorites, "grupo"),
    ):
        if frame.empty:
            continue
        for favorite in frame.itertuples(index=False):
            ticker = str(favorite.ticker).strip().upper()
            if not ticker:
                continue
            sources.setdefault(ticker, set()).add(source)
            name = str(getattr(favorite, "name", "") or ticker).strip()
            names.setdefault(ticker, name)
            tags = favorite_tags_from_value(getattr(favorite, "tags", ""))
            merged_tags = tags_by_ticker.setdefault(ticker, [])
            for tag in tags:
                if tag not in merged_tags:
                    merged_tags.append(tag)
    tickers = sorted(names, key=lambda item: (names[item].casefold(), item))
    labels = {
        ticker: (
            f"{names[ticker]} ({ticker}) · "
            + " y ".join(sorted(sources[ticker]))
            + (
                f" · {', '.join(tags_by_ticker.get(ticker, []))}"
                if tags_by_ticker.get(ticker)
                else ""
            )
        )
        for ticker in tickers
    }
    return tickers, labels


def _apply_selected_profile() -> None:
    profile_name = str(st.session_state.get("strategy_profile", "Equilibrado"))
    if profile_name == "Personalizado":
        return
    values = strategy_profile_defaults(profile_name)
    st.session_state["cfg_rsi_range"] = (
        int(values.pop("rsi_buy_min")),
        int(values.pop("rsi_buy_max")),
    )
    for setting, value in values.items():
        st.session_state[f"cfg_{setting}"] = value


def build_sidebar(
    favorite_tickers: list[str] | None = None,
    favorite_labels: dict[str, str] | None = None,
    *,
    allow_batch: bool = True,
) -> tuple[
    list[str],
    date,
    date,
    bool,
    str,
    StrategyConfig,
    BacktestConfig,
    bool,
]:
    favorite_tickers = favorite_tickers or []
    favorite_labels = favorite_labels or {}
    previous_selection = st.session_state.get("selected_favorite_tickers", [])
    safe_selection = sanitize_favorite_selection(
        previous_selection,
        favorite_tickers,
    )
    if previous_selection != safe_selection:
        # Versiones anteriores introducían aquí tickers temporales abiertos desde
        # el buscador. Streamlit rechaza valores que no existen en ``options``.
        st.session_state["selected_favorite_tickers"] = safe_selection
    if allow_batch:
        st.markdown("### Selección para el análisis avanzado")
        st.caption(
            "Selecciona valores solo si quieres preparar una comparación o una prueba."
        )
        st.markdown("### 1 · Empresas")
        selected_favorites = st.multiselect(
            "Empresas que quieres actualizar",
            options=favorite_tickers,
            format_func=lambda ticker: favorite_labels.get(ticker, ticker),
            max_selections=25,
            help=(
                "Puedes guardar hasta 300 favoritas y analizar hasta 25 en profundidad "
                "cada vez. Sólo se consultan al pulsar la actualización."
            ),
            key="selected_favorite_tickers",
        )
        with st.expander("Modo avanzado: ticker exacto"):
            manual_value = st.text_area(
                "Símbolos bursátiles",
                "",
                height=78,
                placeholder="AAPL, SAN.MC, 7974.T…",
                help=(
                    "Sólo es necesario si el buscador no encuentra la empresa. Ejemplos: "
                    "SAN.MC (Madrid), 7974.T (Tokio) o KAP.IL (Londres internacional)."
                ),
                key="manual_tickers",
            )
            manual_tickers = parse_tickers(manual_value)
            alias_changes = []
            for value in manual_value.replace(";", ",").replace("\n", ",").split(","):
                requested = value.strip().upper()
                if requested:
                    resolved = resolve_analysis_ticker(requested)
                    if requested != resolved:
                        alias_changes.append(f"{requested} → {resolved}")
            if alias_changes:
                st.info("Usaremos la cotización de análisis: " + ", ".join(alias_changes))
    else:
        selected_favorites, manual_tickers = [], []
    selected_analysis_tickers = [
        resolve_analysis_ticker(ticker) for ticker in selected_favorites
    ]
    tickers = list(dict.fromkeys([*selected_analysis_tickers, *manual_tickers]))

    st.divider()
    st.markdown("### 2 · Lectura")
    years = st.select_slider(
        "Historial utilizado",
        options=[1, 2, 3, 5, 10],
        value=5,
        format_func=lambda value: f"{value} años",
        help="Cinco años es el punto de partida recomendado.",
        key="analysis_years",
    )
    profile_name = st.selectbox(
        "Estilo de análisis",
        PROFILE_NAMES,
        index=0,
        key="strategy_profile",
        on_change=_apply_selected_profile,
        help=(
            "Equilibrado mantiene los parámetros recomendados. Crecimiento tolera "
            "más impulso; Prudente exige señales más selectivas."
        ),
    )
    defaults = strategy_profile_defaults(profile_name)
    st.caption(
        {
            "Equilibrado": "Señales equilibradas para empezar.",
            "Crecimiento": "Más tolerancia a empresas aceleradas y horizonte más largo.",
            "Prudente": "Menor riesgo y confirmaciones más exigentes.",
            "Personalizado": "Utiliza tus propios ajustes.",
        }[profile_name]
    )

    st.markdown("#### Riesgo básico")
    quick_a, quick_b = st.columns(2)
    stop_loss = quick_a.slider(
        "Stop",
        1.0,
        30.0,
        float(defaults["stop_loss"]),
        0.5,
        format="%.1f%%",
        help="Pérdida máxima orientativa desde la entrada.",
        key="cfg_stop_loss",
    )
    max_risk = quick_b.slider(
        "Riesgo",
        0.1,
        10.0,
        float(defaults["max_risk"]),
        0.1,
        format="%.1f%%",
        help="Capital total que aceptarías perder si se alcanza el stop.",
        key="cfg_max_risk",
    )
    with st.expander("Objetivo y prueba histórica"):
        forward_horizon = st.selectbox(
            "Horizonte de la estimación",
            options=[10, 20, 40, 60],
            index=[10, 20, 40, 60].index(int(defaults["forward_horizon"])),
            format_func=lambda value: f"{value} sesiones",
            key="cfg_forward_horizon",
            help="Sólo afecta a la estimación futura y a su comparación histórica.",
        )
        initial_capital = st.number_input(
            "Capital para el backtest (€)",
            min_value=100.0,
            value=1_000.0,
            step=100.0,
            key="cfg_initial_capital",
            help=(
                "Capital líquido de referencia para backtest y tamaño de las nuevas "
                "operaciones. No modifica tu cartera real."
            ),
        )

    st.divider()
    st.markdown("### 3 · Ajustes opcionales")
    with st.expander("Periodo y fuentes"):
        end = st.date_input(
            "Analizar hasta",
            value=date.today(),
            max_value=date.today(),
            key="analysis_end",
        )
        auto_adjust = st.checkbox(
            "Precios ajustados",
            value=True,
            help="Ajusta splits y dividendos según Yahoo.",
            key="auto_adjust_prices",
        )
        st.caption(
            "Yahoo aporta precios y contexto; SEC valida cuentas de EE. UU.; "
            "el BCE convierte divisas y MSN sirve como contraste externo."
        )
        alpha_vantage_key = st.text_input(
            "Alpha Vantage opcional",
            type="password",
            help="Contrasta el último cierre con un segundo proveedor gratuito.",
            key="alpha_vantage_key",
        )

    with st.expander("Configuración técnica avanzada"):
        col_a, col_b, col_c = st.columns(3)
        sma_short = col_a.number_input(
            "Corta",
            min_value=2,
            max_value=100,
            value=int(defaults["sma_short"]),
            key="cfg_sma_short",
        )
        sma_medium = col_b.number_input(
            "Media",
            min_value=5,
            max_value=250,
            value=int(defaults["sma_medium"]),
            key="cfg_sma_medium",
        )
        sma_long = col_c.number_input(
            "Larga",
            min_value=20,
            max_value=500,
            value=int(defaults["sma_long"]),
            key="cfg_sma_long",
        )
        rsi_period = st.number_input(
            "Días para medir impulso",
            min_value=2,
            max_value=50,
            value=int(defaults["rsi_period"]),
            key="cfg_rsi_period",
        )
        rsi_range = st.slider(
            "Zona de impulso saludable",
            20,
            80,
            (int(defaults["rsi_buy_min"]), int(defaults["rsi_buy_max"])),
            key="cfg_rsi_range",
        )
        rsi_overbought = st.slider(
            "Precio demasiado acelerado",
            60,
            95,
            int(defaults["rsi_overbought"]),
            key="cfg_rsi_overbought",
        )
        max_distance = st.slider(
            "Distancia máxima de la media corta",
            2.0,
            30.0,
            float(defaults["max_distance"]),
            0.5,
            format="%.1f%%",
            key="cfg_max_distance",
        )
        watch_score = st.slider(
            "Vigilar desde",
            45,
            70,
            int(defaults["watch_score"]),
            key="cfg_watch_score",
        )
        buy_score = st.slider(
            "Entrada interesante desde",
            55,
            80,
            int(defaults["buy_score"]),
            key="cfg_buy_score",
        )
        strong_score = st.slider(
            "Entrada fuerte desde",
            65,
            95,
            int(defaults["strong_score"]),
            key="cfg_strong_score",
        )
        reduce_score = st.slider(
            "Debilidad desde",
            20,
            60,
            int(defaults["reduce_score"]),
            key="cfg_reduce_score",
        )
        sell_score = st.slider(
            "Deterioro severo",
            0,
            40,
            int(defaults["sell_score"]),
            key="cfg_sell_score",
        )
        confirmation_days = st.slider(
            "Confirmar señal negativa",
            1,
            5,
            int(defaults["confirmation_days"]),
            format="%d sesiones",
            key="cfg_confirmation_days",
        )
        breakout_period = st.slider(
            "Periodo para nuevo máximo",
            10,
            60,
            int(defaults["breakout_period"]),
            format="%d sesiones",
            key="cfg_breakout_period",
        )
        near_high = st.slider(
            "Distancia admitida del máximo anual",
            5.0,
            30.0,
            float(defaults["near_high"]),
            1.0,
            format="%.0f%%",
            key="cfg_near_high",
        )
        volume_normal = st.slider(
            "Actividad mínima normal",
            0.5,
            1.0,
            float(defaults["volume_normal"]),
            0.1,
            format="%.1fx",
            key="cfg_volume_normal",
        )
        volume_surge = st.slider(
            "Actividad destacada",
            1.1,
            3.0,
            float(defaults["volume_surge"]),
            0.1,
            format="%.1fx",
            key="cfg_volume_surge",
        )

    with st.expander("Riesgo y costes avanzados"):
        trailing_stop = st.slider(
            "Protección dinámica de beneficios",
            0.0,
            30.0,
            float(defaults["trailing_stop"]),
            0.5,
            format="%.1f%%",
            key="cfg_trailing_stop",
        )
        exit_on_reduce = st.checkbox(
            "Cerrar en backtest si aparece Reducir",
            value=bool(defaults["exit_on_reduce"]),
            key="cfg_exit_on_reduce",
        )
        commission = st.number_input(
            "Coste de compra o venta (%)",
            min_value=0.0,
            value=0.10,
            step=0.05,
            format="%.2f",
            key="cfg_commission",
        )
        slippage = st.number_input(
            "Ejecución imperfecta (%)",
            min_value=0.0,
            value=0.05,
            step=0.05,
            format="%.2f",
            key="cfg_slippage",
        )

    load_clicked = False
    if allow_batch:
        selected_count = len(tickers)
        st.divider()
        st.caption(
            f"Selección manual: {selected_count} empresas. También se añadirán las "
            "posiciones abiertas de la cartera."
        )
        load_clicked = st.button(
            (
                f"Actualizar ahora {selected_count} empresas"
                if selected_count
                else "Actualizar ahora las posiciones"
            ),
            type="primary",
            width="stretch",
            icon=":material/refresh:",
            help="Fuerza una consulta nueva de precios; no reutiliza la caché anterior.",
        )
    start = end - timedelta(days=365 * int(years))
    strategy = StrategyConfig(
        sma_short=int(sma_short),
        sma_medium=int(sma_medium),
        sma_long=int(sma_long),
        rsi_period=int(rsi_period),
        rsi_buy_min=float(rsi_range[0]),
        rsi_buy_max=float(rsi_range[1]),
        rsi_overbought=float(rsi_overbought),
        distance_from_sma20_pct=float(max_distance),
        breakout_period=int(breakout_period),
        near_high_pct=float(near_high),
        volume_normal_ratio=float(volume_normal),
        volume_surge_ratio=float(volume_surge),
        watch_score_threshold=int(watch_score),
        buy_score_threshold=int(buy_score),
        strong_score_threshold=int(strong_score),
        forward_horizon_days=int(forward_horizon),
        reduce_score_threshold=int(reduce_score),
        sell_score_threshold=int(sell_score),
        trend_confirmation_days=int(confirmation_days),
        stop_loss_pct=float(stop_loss),
        trailing_stop_pct=float(trailing_stop),
        max_risk_per_trade_pct=float(max_risk),
        exit_on_reduce=bool(exit_on_reduce),
    )
    backtest = BacktestConfig(
        initial_capital=float(initial_capital),
        commission_pct=float(commission),
        slippage_pct=float(slippage),
    )
    return (
        tickers,
        start,
        end,
        auto_adjust,
        alpha_vantage_key,
        strategy,
        backtest,
        load_clicked,
    )


def load_market_data(
    tickers: list[str],
    start: date,
    end: date,
    auto_adjust: bool,
    alpha_vantage_key: str = "",
    *,
    fundamental_tickers: set[str] | None = None,
    merge_existing: bool = False,
    refresh_fundamentals: bool = False,
    price_refresh_token: str = "",
    review_reference_attempts: set[str] | None = None,
    review_reference_data: dict[str, pd.DataFrame] | None = None,
    review_clock: pd.Timestamp | None = None,
    show_progress: bool = True,
    progress_callback=None,
) -> set[str]:
    if not tickers:
        st.error("Elige al menos una favorita o registra una posición.")
        return set()
    if len(tickers) > 200:
        st.error(
            "La actualización admite hasta 200 empresas simultáneas. "
            "Reduce temporalmente la selección de favoritos."
        )
        return set()
    # Radar uses a single aware clock throughout the job. Other screens keep
    # their existing behaviour, except that empty results aren't successes.
    if review_reference_data is not None and review_clock is None:
        raise ValueError("Las referencias de la revisión necesitan una hora con zona horaria.")
    if review_clock is not None:
        import numpy as np

        from src.data_loader import REQUIRED_COLUMNS
        from src.hourly_market_schedule import completed_daily_prices

        review_clock = pd.Timestamp(review_clock)
        if pd.isna(review_clock) or review_clock.tzinfo is None:
            raise ValueError("La revisión necesita una hora con zona horaria.")
        review_clock = review_clock.tz_convert("UTC")

    def checked_frame(symbol: str, frame: pd.DataFrame) -> pd.DataFrame:
        if not isinstance(frame, pd.DataFrame) or frame.empty:
            raise DataDownloadError(f"{symbol}: la fuente no devolvió precios utilizables.")
        if review_clock is None:
            return frame
        frame = completed_daily_prices(symbol, frame, now=review_clock)
        if frame.empty:
            raise DataDownloadError(f"{symbol}: no hay cierres de sesión verificables.")
        if (not isinstance(frame.index, pd.DatetimeIndex) or frame.index.hasnans
                or not frame.index.is_unique or not frame.index.is_monotonic_increasing
                or not frame.columns.is_unique or not set(REQUIRED_COLUMNS).issubset(frame.columns)):
            raise DataDownloadError(f"{symbol}: el histórico diario tiene un formato no válido.")
        try:
            opened, high, low, close, volume = frame.loc[:, list(REQUIRED_COLUMNS)].to_numpy(dtype=float).T
        except (TypeError, ValueError, OverflowError) as exc:
            raise DataDownloadError(f"{symbol}: el histórico contiene precios no numéricos.") from exc
        if (not np.isfinite([opened, high, low, close, volume]).all()
                or (np.minimum(low, close) <= 0).any() or (volume < 0).any()
                or (high < np.maximum(opened, close)).any()
                or (low > np.minimum(opened, close)).any()):
            raise DataDownloadError(f"{symbol}: el histórico contiene precios no válidos.")
        return frame

    def has_latest_review_close(frame: pd.DataFrame) -> bool:
        expected = frame.attrs["hourly_market_schedule"]["latest_completed_session"]
        return frame.index[-1].date().isoformat() == expected

    deep_tickers = set(tickers if fundamental_tickers is None else fundamental_tickers)
    if len(deep_tickers) > 25:
        deep_tickers = set(
            [ticker for ticker in tickers if ticker in deep_tickers][:25]
        )
        st.warning(
            "Se hará análisis empresarial profundo de las primeras 25 empresas. "
            "Las demás conservarán valoración rápida de precio y tendencia."
        )
    downloaded: dict[str, pd.DataFrame] = (
        dict(st.session_state.get("market_data", {})) if merge_existing else {}
    )
    fundamentals: dict[str, dict[str, object]] = (
        dict(st.session_state.get("fundamental_data", {})) if merge_existing else {}
    )
    verifications: dict[str, PriceVerification] = (
        dict(st.session_state.get("price_verifications", {}))
        if merge_existing
        else {}
    )
    errors: list[str] = []
    diagnostics: dict[str, str] = {}
    refreshed_tickers: set[str] = set()
    stale_tickers: set[str] = set()
    refresh_token = (
        str(pd.Timestamp.utcnow().value) if refresh_fundamentals else ""
    )
    progress = st.progress(0, text="Consultando cierres…") if show_progress else None
    for position, ticker in enumerate(tickers, start=1):
        ticker_start = (
            start
            if ticker in deep_tickers
            else max(start, end - timedelta(days=420))
        )
        try:
            if progress_callback is not None:
                progress_callback(ticker, "Consultando precio")
            frame = checked_frame(ticker, cached_download(
                ticker,
                ticker_start,
                end,
                auto_adjust,
                price_refresh_token,
                **({"review_clock": review_clock.isoformat()} if review_clock is not None else {}),
            ))
            if review_clock is not None and not has_latest_review_close(frame):
                latest = frame.index[-1].date()
                stale_tickers.add(ticker)
                raise DataDownloadError(
                    f"{ticker}: la fuente solo devolvió un cierre anterior ({latest:%d/%m/%Y})."
                )
            downloaded[ticker] = frame
            refreshed_tickers.add(ticker)
        except (DataDownloadError, ValueError) as exc:
            errors.append(str(exc))
            code = getattr(exc, "code", "")
            diagnostics[ticker] = code if code in {
                "stale_close", "invalid_ohlc", "currency_mismatch", "unverified_session_labels",
                "unsupported_market", "missing_completed_close", "provider_unavailable",
                "adjustment_unverified", "currency_unverified", "invalid_date_labels", "instrument_mismatch", "no_data",
            } else "provider_unavailable"
            if code == "stale_close":
                stale_tickers.add(ticker)
        if ticker in deep_tickers:
            try:
                if progress_callback is not None:
                    progress_callback(ticker, "Consultando fundamentales")
                info = cached_fundamentals(
                    ticker, refresh_token, source_version=FUNDAMENTAL_SNAPSHOT_VERSION,
                )
                if review_clock is not None and refresh_fundamentals and not info.get("_fundamental_error"):
                    info = {**info, "_ui_observed_at_utc": pd.Timestamp.now(tz="UTC").isoformat()}
                fundamentals[ticker] = info
            except (DataDownloadError, ValueError) as exc:
                fundamentals[ticker] = {
                    "symbol": ticker,
                    "_fundamental_error": str(exc),
                }
                errors.append(str(exc))
            if alpha_vantage_key and ticker in (
                refreshed_tickers if review_clock is not None else downloaded
            ):
                try:
                    verification = cached_price_verification(ticker, alpha_vantage_key)
                    verifications[ticker] = compare_verified_price(
                        downloaded[ticker],
                        verification,
                    )
                except (ExternalDataError, ValueError) as exc:
                    errors.append(str(exc))
        else:
            # Una actualización rápida de cartera no debe borrar un análisis
            # empresarial completo que ya existe en esta sesión.
            if ticker not in fundamentals:
                fundamentals[ticker] = {"symbol": ticker, "_quick_mode": True}
        if progress is not None:
            mode = "cierre recibido" if ticker in refreshed_tickers else "cierre no confirmado"
            progress.progress(position / len(tickers), text=f"{ticker}: {mode}")
    reference_symbols: set[str] = set()
    # La vista de ventaja relativa compara todas las cotizaciones con la misma
    # referencia. Se descarga una sola vez y se comparte con todo el universo.
    reference_scope = (
        refreshed_tickers if review_clock is not None or review_reference_attempts is not None
        else downloaded
    )
    if reference_scope:
        reference_symbols.add("SPY")
    for ticker in reference_scope:
        reference_symbols.add(benchmark_for_ticker(ticker))
        sector_reference = sector_benchmark(
            str(fundamentals.get(ticker, {}).get("sector") or ""),
            ticker,
        )
        if sector_reference:
            reference_symbols.add(sector_reference)
    references: dict[str, pd.DataFrame] = (
        dict(st.session_state.get("reference_data", {})) if merge_existing else {}
    )
    attempts = review_reference_attempts
    if attempts is None and review_reference_data is not None:
        attempts = set(review_reference_data)
    if attempts is not None:
        # A successful asset download can itself supply the shared reference.
        # A failed reference request is not repeated in every subsequent batch.
        for symbol in reference_symbols.intersection(refreshed_tickers):
            references[symbol] = downloaded[symbol]
            if review_reference_data is not None:
                review_reference_data[symbol] = downloaded[symbol]
            attempts.add(symbol)
        references_to_download = reference_symbols.difference(attempts)
    else:
        reference_candidates = reference_symbols.difference(downloaded)
        references_to_download = (
            reference_candidates
            if price_refresh_token
            else reference_candidates.difference(references)
        )
    for symbol in sorted(references_to_download):
        if attempts is not None:
            attempts.add(symbol)
        try:
            if progress_callback is not None:
                progress_callback(symbol, "Consultando referencia")
            frame = checked_frame(symbol, cached_download(
                symbol, start, end, auto_adjust, price_refresh_token,
                **({"review_clock": review_clock.isoformat()} if review_clock is not None else {}),
            ))
            if review_clock is not None and not has_latest_review_close(frame):
                raise DataDownloadError(f"{symbol}: falta el último cierre de la referencia.")
            references[symbol] = frame
            if review_reference_data is not None:
                review_reference_data[symbol] = frame
        except (DataDownloadError, ValueError) as exc:
            errors.append(f"No se pudo calcular la comparación con {symbol}: {exc}")
    try:
        if progress_callback is not None:
            progress_callback("", "Comprobando divisas")
        fx_snapshot = cached_fx_rates()
    except (ExternalDataError, ValueError) as exc:
        fx_snapshot = FxSnapshot(as_of=None, rates_per_eur={"EUR": 1.0})
        errors.append(str(exc))
    if progress is not None:
        progress.empty()
    st.session_state["market_data"] = downloaded
    st.session_state["fundamental_data"] = fundamentals
    st.session_state["reference_data"] = references
    st.session_state["price_verifications"] = verifications
    st.session_state["fx_snapshot"] = fx_snapshot
    quick_mode_tickers = (
        set(st.session_state.get("quick_mode_tickers", []))
        if merge_existing
        else set()
    )
    quick_mode_tickers.update(
        ticker
        for ticker in set(tickers).difference(deep_tickers)
        if fundamentals.get(ticker, {}).get("_quick_mode")
    )
    quick_mode_tickers.difference_update(deep_tickers)
    st.session_state["quick_mode_tickers"] = sorted(quick_mode_tickers)
    st.session_state["download_errors"] = errors
    st.session_state["_last_price_refresh"] = {
        "requested": list(tickers),
        "succeeded": sorted(refreshed_tickers),
        "failed": sorted(set(tickers).difference(refreshed_tickers)),
        "requested_at_utc": pd.Timestamp.now(tz="UTC").isoformat(),
        "forced": bool(price_refresh_token),
        "diagnostics": diagnostics,
        **({"stale": sorted(stale_tickers)} if review_clock is not None else {}),
    }
    refreshed_statuses = {
        ticker: growth_fundamental_status(fundamentals.get(ticker))
        for ticker in deep_tickers
    }
    st.session_state["_last_fundamental_refresh"] = {
        "requested": len(deep_tickers),
        "complete": sum(status == "complete" for status in refreshed_statuses.values()),
        "partial": sum(status == "partial" for status in refreshed_statuses.values()),
        "error": sum(status == "error" for status in refreshed_statuses.values()),
        "tickers": sorted(deep_tickers),
    }
    # Los resultados dependen del histórico y de toda la configuración. Se
    # descartan sólo cuando se actualizan precios; cambiar de pestaña no obliga
    # a repetir la simulación.
    st.session_state.pop("backtest_results", None)
    st.session_state["_market_view_revision"] = int(
        st.session_state.get("_market_view_revision", 0)
    ) + 1
    invalidate_view_cache(st.session_state)
    return refreshed_tickers


def prepare_data(*args, **kwargs):
    return _prepare_analysis_data(*args, **kwargs, signal_evaluator=evaluate_latest_signal)


def _report_price(report: InstrumentReport, value: float | None) -> str:
    if value is None:
        return "N/D"
    return format_quote_price(value, report.currency)


def render_extended_market_report(
    report: InstrumentReport,
    *,
    peer_opportunities: dict[str, OpportunityResult] | None = None,
    peer_fundamentals: dict[str, FundamentalResult] | None = None,
) -> None:
    """Muestra la ficha ampliada sin repetir el radar completo."""

    with st.expander(
        "Mapa técnico, niveles, entradas y eventos",
        expanded=False,
        icon=":material/route:",
    ):
        st.caption(
            f"Datos hasta {report.as_of.date():%d/%m/%Y} · precios en "
            f"{report.currency or 'moneda de cotización'}. Los niveles se recalculan "
            "con el histórico disponible; no son órdenes ni garantías."
        )
        if report.classification == "QUALITY_TURNAROUND":
            st.success(
                f"**{report.classification}:** {report.classification_reason}"
            )
        elif "TURNAROUND" in report.classification:
            st.info(f"**{report.classification}:** {report.classification_reason}")
        else:
            st.caption(f"**{report.classification}:** {report.classification_reason}")

        score_specs = (
            ("Entrada", report.entry_score),
            ("Posición", report.position_score),
            ("Momentum", report.momentum_score),
            ("Tendencia", report.trend_score),
            ("Riesgo", report.risk_score),
            ("Calidad", report.quality_score),
        )
        score_columns = st.columns(3)
        for index, (label, detail) in enumerate(score_specs):
            score_columns[index % 3].metric(
                label,
                f"{detail.score}/100" if detail.score is not None else "N/D",
                help=(
                    f"Cobertura {detail.coverage_pct}%. "
                    "Es una nota explicable, no una probabilidad de ganar."
                ),
            )
        st.info(f"**Si ya la tienes:** {report.position_action}.")

        overview_tab, plan_tab, event_tab = st.tabs(
            ["Precio e indicadores", "Niveles y plan", "Eventos y comparación"]
        )
        with overview_tab:
            return_rows = [
                {
                    "Periodo": period,
                    "Rentabilidad": value,
                }
                for period, value in report.returns_pct.items()
            ]
            st.dataframe(
                pd.DataFrame(return_rows),
                hide_index=True,
                width="stretch",
                column_config={
                    "Rentabilidad": st.column_config.NumberColumn(format="%+.1f%%")
                },
            )
            range_a, range_b, range_c = st.columns(3)
            range_a.metric("Precio", _report_price(report, report.price))
            range_b.metric(
                "Máximo 52 semanas",
                _report_price(report, report.high_52w),
                (
                    f"{report.distance_high_52w_pct:+.1f}%"
                    if report.distance_high_52w_pct is not None
                    else None
                ),
            )
            range_c.metric(
                "Mínimo 52 semanas",
                _report_price(report, report.low_52w),
                (
                    f"{report.distance_low_52w_pct:+.1f}%"
                    if report.distance_low_52w_pct is not None
                    else None
                ),
            )
            indicator_labels = {
                "sma_20": "SMA20",
                "sma_50": "SMA50",
                "sma_100": "SMA100",
                "sma_200": "SMA200",
                "ema_20": "EMA20",
                "ema_50": "EMA50",
                "rsi": "RSI(14)",
                "macd": "MACD",
                "macd_signal": "Señal MACD",
                "macd_hist": "Histograma MACD",
                "atr_14": "ATR(14)",
                "adx_14": "ADX(14)",
                "plus_di_14": "+DI",
                "minus_di_14": "-DI",
                "volume_ratio": "Volumen / media 20d",
            }
            price_indicators = {
                "sma_20",
                "sma_50",
                "sma_100",
                "sma_200",
                "ema_20",
                "ema_50",
                "macd",
                "macd_signal",
                "macd_hist",
                "atr_14",
            }
            indicator_rows = []
            for key, value in report.indicators.items():
                if value is None:
                    visible_value = "N/D"
                elif key in price_indicators:
                    visible_value = _report_price(report, value)
                elif key == "volume_ratio":
                    visible_value = f"{value:.2f}x"
                else:
                    visible_value = f"{value:.2f}"
                indicator_rows.append(
                    {"Indicador": indicator_labels.get(key, key), "Valor": visible_value}
                )
            st.dataframe(pd.DataFrame(indicator_rows), hide_index=True, width="stretch")

        with plan_tab:
            level_rows = [
                {
                    "Nivel": level.label,
                    "Precio": level.price,
                    "Por qué": level.reason,
                    "Detectado": level.as_of.date() if level.as_of is not None else None,
                }
                for level in (*report.supports, *report.resistances)
            ]
            if level_rows:
                st.markdown("**Soportes y resistencias automáticos**")
                st.dataframe(
                    pd.DataFrame(level_rows),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Precio": st.column_config.NumberColumn(format="%.2f"),
                        "Detectado": st.column_config.DateColumn(format="DD/MM/YYYY"),
                    },
                )
            entry_rows = [
                {
                    "Entrada": option.label,
                    "Zona": f"{_report_price(report, option.lower)} – {_report_price(report, option.upper)}",
                    "Base": option.basis,
                    "Confirmación": option.condition,
                }
                for option in report.entries
            ]
            st.markdown("**Tres formas de esperar el precio**")
            st.dataframe(pd.DataFrame(entry_rows), hide_index=True, width="stretch")
            st.markdown("**Stop inicial: comparación, no cambio automático**")
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Método": "FIXED · producción",
                            "Stop": report.fixed_stop.recommended_stop,
                            "Distancia": report.fixed_stop.stop_distance_pct,
                            "Motivo": report.fixed_stop.reason,
                        },
                        {
                            "Método": "STRUCTURAL · experimental",
                            "Stop": report.structural_stop.recommended_stop,
                            "Distancia": report.structural_stop.stop_distance_pct,
                            "Motivo": report.structural_stop.reason,
                        },
                    ]
                ),
                hide_index=True,
                width="stretch",
                column_config={
                    "Stop": st.column_config.NumberColumn(format="%.2f"),
                    "Distancia": st.column_config.NumberColumn(format="%.1f%%"),
                },
            )
            if report.targets:
                st.markdown("**Objetivos por resistencias observadas**")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Horizonte": target.horizon,
                                "Objetivo": target.price,
                                "Base": target.basis,
                            }
                            for target in report.targets
                        ]
                    ),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Objetivo": st.column_config.NumberColumn(format="%.2f")
                    },
                )
            else:
                st.caption(
                    "No hay resistencias superiores suficientes para publicar objetivos sin inventarlos."
                )

        with event_tab:
            if report.recent_events:
                st.markdown("**Cambios técnicos recientes**")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Fecha": event.event_date.date(),
                                "Evento": event.label,
                                "Lectura": "Favorable" if event.direction == "positive" else "Riesgo",
                            }
                            for event in report.recent_events
                        ]
                    ),
                    hide_index=True,
                    width="stretch",
                    column_config={"Fecha": st.column_config.DateColumn(format="DD/MM/YYYY")},
                )
            if report.events:
                st.markdown("**Calendario recibido de la fuente**")
                st.dataframe(
                    pd.DataFrame(
                        [
                            {
                                "Fecha": event.event_date,
                                "Evento": event.label,
                                "Estado": event.status,
                            }
                            for event in report.events
                        ]
                    ),
                    hide_index=True,
                    width="stretch",
                    column_config={"Fecha": st.column_config.DateColumn(format="DD/MM/YYYY")},
                )
            else:
                st.caption("La fuente gratuita no entregó fechas empresariales verificables.")

            comparison_universe = {
                report.ticker,
                "NKE",
                "NFLX",
                "HALO",
                "YPF",
                "DHR",
                "7974.T",
                "NTDOY",
                "ORCL",
                "XE",
            }
            opportunities = peer_opportunities or {}
            fundamentals = peer_fundamentals or {}
            comparison_rows = [
                {
                    "Ticker": ticker,
                    "Atractivo global": opportunities[ticker].score,
                    "Lectura": opportunities[ticker].label,
                    "Calidad": (
                        fundamentals[ticker].score
                        if ticker in fundamentals
                        else None
                    ),
                }
                for ticker in comparison_universe
                if ticker in opportunities
            ]
            if comparison_rows:
                comparison_rows.sort(
                    key=lambda row: row["Atractivo global"], reverse=True
                )
                for rank, row in enumerate(comparison_rows, start=1):
                    row["Puesto"] = rank
                st.markdown("**Ranking entre comparables cargadas en esta sesión**")
                st.dataframe(
                    pd.DataFrame(comparison_rows),
                    hide_index=True,
                    width="stretch",
                    column_config={
                        "Atractivo global": st.column_config.ProgressColumn(
                            min_value=0, max_value=100, format="%d"
                        ),
                        "Calidad": st.column_config.ProgressColumn(min_value=0, max_value=100, format="%d"),
                    },
                )
                missing = sorted(comparison_universe.difference(opportunities))
                if missing:
                    st.caption(
                        "Sin datos actuales en esta sesión: " + ", ".join(missing) + "."
                    )


def render_conviction_analysis(
    ticker: str,
    raw_fundamentals: dict[str, object],
    *,
    entry_score: int,
) -> None:
    """Presenta la hoja de convicción sin mezclar empresa, precio y entrada."""

    result = evaluate_conviction(
        raw_fundamentals,
        ticker=ticker,
        entry_score=entry_score,
    )
    answers_key = f"conviction_answers_{ticker}"
    saved_answers = st.session_state.get(answers_key, {})
    if not isinstance(saved_answers, dict):
        saved_answers = {}
    summary = summarize_conviction(result, saved_answers)

    st.markdown("**Convicción empresarial a 3–5 años**")
    st.caption(
        "Las 22 preguntas de la hoja están aquí, pero no pesan todas igual. "
        "La calidad del negocio, la valoración, el momento de entrada y tu "
        "tolerancia personal permanecen separados."
    )

    score_cols = st.columns(4)
    score_cols[0].metric(
        result.label,
        (
            f"{summary.automatic_score}/100"
            if summary.automatic_score is not None
            else "N/D"
        ),
        help="Nota normalizada sólo con criterios empresariales que tienen datos.",
    )
    score_cols[1].metric(
        "Cobertura automática",
        f"{summary.automatic_coverage_pct}%",
        help="Los datos ausentes reducen cobertura; nunca se convierten en un cero.",
    )
    score_cols[2].metric(
        f"Tesis revisada · {summary.manual_answered}/{summary.manual_total}",
        (
            f"{summary.manual_score}/100"
            if summary.manual_score is not None
            else "Pendiente"
        ),
        help="La nota aparece al revisar al menos la mitad de los criterios cualitativos que puntúan.",
    )
    score_cols[3].metric(
        summary.label,
        (
            f"{summary.combined_score}/100"
            if summary.combined_score is not None
            else "N/D"
        ),
        help="60% datos automáticos y 40% tesis cualitativa cuando ambas coberturas son suficientes.",
    )

    if summary.combined_score is None:
        st.info(
            "Completa la revisión cualitativa antes de interpretar una nota conjunta. "
            "Mientras tanto, los datos automáticos son sólo un primer filtro."
        )
    elif summary.combined_score >= 65 and entry_score >= 65:
        st.success(
            "La empresa y el momento superan sus filtros por separado: candidata "
            "para estudiar entrada, tamaño y riesgo."
        )
    elif summary.combined_score >= 65:
        st.info(
            "La tesis empresarial es suficiente, pero el momento no acompaña: "
            "mantener en vigilancia y esperar precio o confirmación."
        )
    elif summary.combined_score < 50 and entry_score >= 65:
        st.warning(
            "Hay impulso sin convicción empresarial suficiente. Si se opera, debe "
            "tratarse como posición táctica o especulativa, no como inversión estable."
        )
    else:
        st.warning(
            "La evidencia actual no sostiene una entrada de convicción. Conviene "
            "resolver los puntos débiles antes de aportar capital."
        )

    automatic_checks = [check for check in result.checks if check.automatic]
    manual_checks = [check for check in result.checks if not check.automatic]
    st.markdown("**1 · Evidencia calculada**")
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "Lectura": check.status,
                    "Dato": check.value,
                    "Pregunta": check.question,
                    "Uso": "Convicción" if check.counts_for_score else "Contexto",
                    "Bloque": check.block,
                    "Regla aplicada": check.rule,
                }
                for check in automatic_checks
            ]
        ),
        width="stretch",
        hide_index=True,
        column_config={
            "Lectura": st.column_config.TextColumn(width="small"),
            "Dato": st.column_config.TextColumn(width="small"),
            "Pregunta": st.column_config.TextColumn(width="large"),
            "Uso": st.column_config.TextColumn(width="small"),
            "Bloque": st.column_config.TextColumn(width="small"),
            "Regla aplicada": st.column_config.TextColumn(width="large"),
        },
    )
    with st.expander("Cómo se interpreta la evidencia automática"):
        for check in automatic_checks:
            st.markdown(f"**{check.question}** · {check.evidence}")

    st.markdown("**2 · Tu revisión cualitativa**")
    st.caption(
        "Responde «Sí» sólo cuando puedas justificarlo con cuentas, informes o "
        "hechos verificables. Guardar el formulario evita recalcular al cambiar cada celda."
    )
    manual_rows = pd.DataFrame(
        [
            {
                "Respuesta": saved_answers.get(check.key, MANUAL_OPTIONS[0]),
                "Pregunta": check.question,
                "Uso": "Convicción" if check.counts_for_score else "Contexto",
                "Qué comprobar": check.evidence,
                "Bloque": check.block,
            }
            for check in manual_checks
        ]
    )
    with st.form(f"conviction_form_{ticker}"):
        edited = st.data_editor(
            manual_rows,
            width="stretch",
            hide_index=True,
            num_rows="fixed",
            disabled=["Bloque", "Pregunta", "Qué comprobar", "Uso"],
            column_config={
                "Respuesta": st.column_config.SelectboxColumn(
                    options=list(MANUAL_OPTIONS),
                    required=True,
                    width="medium",
                ),
                "Pregunta": st.column_config.TextColumn(width="large"),
                "Uso": st.column_config.TextColumn(width="small"),
                "Qué comprobar": st.column_config.TextColumn(width="large"),
                "Bloque": st.column_config.TextColumn(width="small"),
            },
            key=f"conviction_editor_{ticker}",
        )
        submitted = st.form_submit_button(
            "Guardar mi revisión",
            type="primary",
            width="stretch",
        )
    if submitted:
        st.session_state[answers_key] = {
            check.key: str(response)
            for check, response in zip(
                manual_checks,
                edited["Respuesta"].tolist(),
                strict=True,
            )
        }
        st.rerun()

    answered_context = sum(
        saved_answers.get(check.key) in MANUAL_OPTIONS[1:]
        for check in manual_checks
    )
    st.caption(
        f"Checklist completo: {len(result.checks)} preguntas · "
        f"{len(automatic_checks)} calculadas · "
        f"{answered_context}/{len(manual_checks)} cualitativas revisadas. "
        "Las respuestas se conservan durante tu sesión actual."
    )


def render_analysis(
    ticker: str,
    frame: pd.DataFrame,
    strategy: StrategyConfig,
    settings: BacktestConfig,
    fundamentals: FundamentalResult,
    valuation: ValuationResult,
    relative: RelativeStrengthResult,
    risk: RiskResult,
    opportunity: OpportunityResult,
    raw_fundamentals: dict[str, object],
    verification: PriceVerification | None = None,
    journal: object | None = None,
    peer_opportunities: dict[str, OpportunityResult] | None = None,
    peer_fundamentals: dict[str, FundamentalResult] | None = None,
    policy_snapshot: dict[str, object] | None = None,
) -> None:
    with st.expander("Si ya tienes esta acción"):
        entry_price = st.number_input(
            "Precio de entrada (0 = sin posición)",
            min_value=0.0,
            value=0.0,
            step=0.01,
            key=f"entry_price_{ticker}",
            help="Permite comprobar si el cierre ha activado el stop loss configurado.",
        )
    signal = evaluate_latest_signal(
        frame,
        strategy,
        ticker=ticker,
        entry_price=float(entry_price) if entry_price > 0 else None,
    )
    latest = frame.dropna(subset=["sma_long", "rsi"]).iloc[-1]
    extended_report = build_instrument_report(
        ticker=ticker,
        frame=frame,
        info=raw_fundamentals,
        signal=signal,
        fundamentals=fundamentals,
        valuation=valuation,
        relative=relative,
        risk=risk,
        fixed_stop_pct=strategy.stop_loss_pct,
    )
    study = historical_forward_return_study(
        frame,
        current_score=signal.score,
        horizon_days=strategy.forward_horizon_days,
    )
    expected_price = (
        float(latest["close"]) * (1 + float(study.median_return_pct) / 100)
        if study.reliable and study.median_return_pct is not None
        else None
    )
    automatic_snapshot_note = _analysis_snapshot_note(
        "Seguimiento automático al abrir el análisis",
        policy_snapshot,
        COMPARATIVE_STRATEGY_ID,
    )
    auto_snapshot_saved = False
    if journal is not None:
        try:
            existing_snapshots = journal.list_analysis_snapshots(ticker)
            already_recorded = False
            if not existing_snapshots.empty:
                existing_dates = pd.to_datetime(
                    existing_snapshots["analyzed_at"], errors="coerce"
                ).dt.date
                target_date = pd.Timestamp(signal.as_of).date()
                same_day = existing_snapshots.loc[existing_dates == target_date]
                if not same_day.empty:
                    same_opportunity = pd.to_numeric(
                        same_day.get("opportunity_score"), errors="coerce"
                    ).eq(float(opportunity.score))
                    same_entry = pd.to_numeric(
                        same_day.get("entry_score"), errors="coerce"
                    ).eq(float(signal.score))
                    same_method = ~same_day.get(
                        "position_label", pd.Series("", index=same_day.index)
                    ).fillna("").astype(str).str.casefold().eq("plan mensual")
                    if policy_snapshot is not None and "note" in same_day:
                        target_policy = decode_policy_note(automatic_snapshot_note)
                        same_policy = same_day["note"].map(
                            lambda note: (decode_policy_note(note) or {}).get("snapshot_id")
                        ).eq((target_policy or {}).get("snapshot_id"))
                        already_recorded = bool(same_policy.any())
                    else:
                        already_recorded = bool((same_opportunity & same_entry & same_method).any())
            if not already_recorded:
                journal.add_analysis_snapshot(
                    ticker=ticker,
                    analyzed_at=signal.as_of,
                    price=float(latest["close"]),
                    opportunity_score=opportunity.score,
                    confidence_pct=opportunity.confidence_pct,
                    company_score=fundamentals.score,
                    entry_score=signal.score,
                    valuation_score=valuation.score,
                    relative_score=relative.score,
                    risk_score=risk.score,
                    opportunity_label=opportunity.label,
                    entry_label=signal.label,
                    position_label=signal.position_label,
                    expected_return_pct=(
                        study.median_return_pct if study.reliable else None
                    ),
                    positive_rate_pct=(
                        study.positive_rate_pct if study.reliable else None
                    ),
                    expected_price=expected_price,
                    horizon_days=study.horizon_days if study.reliable else None,
                    sector=fundamentals.sector or "",
                    explanation=opportunity.explanation,
                    note=automatic_snapshot_note,
                )
                auto_snapshot_saved = True
        except (JournalStorageError, ValueError, KeyError, AttributeError):
            # El análisis sigue siendo utilizable aunque la base de datos esté
            # temporalmente indisponible; la opción de guardado manual mostrará
            # el error con más detalle.
            pass
    previous = frame["close"].iloc[-2]
    daily_change = (latest["close"] / previous - 1) * 100
    col1, col2, col3, col4 = st.columns(4)
    col1.metric(
        "Atractivo global",
        f"{opportunity.score}/100",
        opportunity.label,
        help="Combina cinco familias de análisis sin ocultar sus notas individuales.",
    )
    col2.metric(
        "Confianza de los datos",
        f"{opportunity.confidence_pct}%",
        help="Cobertura disponible; no es una probabilidad de ganar.",
    )
    col3.metric(
        "Calidad empresarial",
        f"{fundamentals.score}/100" if fundamentals.score is not None else "N/D",
        help="Rentabilidad, crecimiento, deuda y caja. N/D significa que faltan datos suficientes.",
    )
    col4.metric(
        "Valoración",
        f"{valuation.score}/100" if valuation.score is not None else "N/D",
        help="Precio frente a beneficios, crecimiento, caja y patrimonio. Debe compararse dentro del sector.",
    )
    col5, col6, col7, col8 = st.columns(4)
    col5.metric(
        "Momento técnico",
        f"{signal.score}/100",
        help="Resume tendencia, impulso, liderazgo, volumen y calidad de entrada.",
    )
    col6.metric(
        "Fortaleza frente al mercado",
        f"{relative.score}/100" if relative.score is not None else "N/D",
        help="Compara su avance con el índice general y, cuando existe, con su sector.",
    )
    col7.metric(
        "Riesgo controlado",
        f"{risk.score}/100" if risk.score is not None else "N/D",
        help="Una nota alta indica menor volatilidad, menor caída y mejor liquidez; no elimina el riesgo.",
    )
    display_currency = str(
        frame.attrs.get("display_currency") or raw_fundamentals.get("currency") or ""
    )
    col8.metric(
        "Último cierre",
        format_quote_price(float(latest["close"]), display_currency),
        format_pct(daily_change),
    )
    new_position_action = {
        "Entrada fuerte": "Estudiar compra",
        "Entrada interesante": "Preparar entrada",
        "Vigilancia": "Esperar confirmación",
    }.get(signal.label, "No comprar ahora")
    decision_reasons = [
        friendly_factor(factor)
        for factor in (*opportunity.positive_factors, *signal.positive_factors)
    ]
    if not decision_reasons:
        decision_reasons = [opportunity.explanation]
    render_decision_strip(
        new_position_action,
        decision_reasons,
        data_note=(
            f"Datos de precio: {pd.Timestamp(signal.as_of).date()} · "
            f"cobertura {opportunity.confidence_pct}%"
        ),
        position_note=f"Si ya la tienes: {signal.position_label}",
    )
    render_extended_market_report(
        extended_report,
        peer_opportunities=peer_opportunities,
        peer_fundamentals=peer_fundamentals,
    )
    if auto_snapshot_saved:
        st.caption(
            "✓ Seguimiento de hoy guardado automáticamente en «Evolución del análisis»."
        )
    st.caption(
        f"Atractivo global: {opportunity.label} · Momento técnico: {signal.label} · "
        f"Si ya la tienes: {signal.position_label} · "
        f"RSI: {latest['rsi']:.1f}"
    )

    if journal is not None:
        with st.expander("Guardar este análisis y consultar su evolución"):
            st.caption(
                "Se guarda una fotografía privada de las notas y del precio. "
                "Las gráficas se reconstruyen con información actual cuando vuelvas a abrirla."
            )
            personal_note = st.text_area(
                "Nota personal opcional",
                placeholder="Ejemplo: esperar resultados o revisar deuda antes de entrar",
                max_chars=1_000,
                key=f"analysis_note_{ticker}",
            )
            if st.button(
                "Guardar análisis",
                key=f"save_analysis_{ticker}",
                type="primary",
            ):
                try:
                    journal.add_analysis_snapshot(
                        ticker=ticker,
                        analyzed_at=signal.as_of,
                        price=float(latest["close"]),
                        opportunity_score=opportunity.score,
                        confidence_pct=opportunity.confidence_pct,
                        company_score=fundamentals.score,
                        entry_score=signal.score,
                        valuation_score=valuation.score,
                        relative_score=relative.score,
                        risk_score=risk.score,
                        opportunity_label=opportunity.label,
                        entry_label=signal.label,
                        position_label=signal.position_label,
                        expected_return_pct=(
                            study.median_return_pct if study.reliable else None
                        ),
                        positive_rate_pct=(
                            study.positive_rate_pct if study.reliable else None
                        ),
                        expected_price=expected_price,
                        horizon_days=(
                            study.horizon_days if study.reliable else None
                        ),
                        sector=fundamentals.sector or "",
                        explanation=opportunity.explanation,
                        note=_analysis_snapshot_note(
                            personal_note, policy_snapshot, COMPARATIVE_STRATEGY_ID
                        ),
                    )
                except (JournalStorageError, ValueError) as exc:
                    st.error(str(exc))
                else:
                    st.success(
                        f"Análisis de {ticker} guardado. Ya puedes comparar su evolución."
                    )

            try:
                recent_snapshots = journal.list_analysis_snapshots(ticker)
            except JournalStorageError as exc:
                st.warning(str(exc))
            else:
                if recent_snapshots.empty:
                    st.caption("Todavía no has guardado análisis anteriores de esta empresa.")
                else:
                    recent = _analysis_history_method_rows(
                        recent_snapshots, COMPARATIVE_STRATEGY_ID
                    ).reindex(columns=recent_snapshots.columns).head(8).copy()
                    recent["Cambio entrada"] = pd.to_numeric(
                        recent["entry_score"], errors="coerce"
                    ) - pd.to_numeric(
                        recent["entry_score"], errors="coerce"
                    ).shift(-1)
                    visible_recent = recent.loc[
                        :,
                        [
                            "analyzed_at",
                            "price",
                            "opportunity_score",
                            "entry_score",
                            "Cambio entrada",
                            "entry_label",
                            "expected_return_pct",
                            "note",
                        ],
                    ].rename(
                        columns={
                            "analyzed_at": "Fecha",
                            "price": "Precio",
                            "opportunity_score": "Atractivo global",
                            "entry_score": "Entrada",
                            "entry_label": "Lectura",
                            "expected_return_pct": "Retorno histórico",
                            "note": "Nota",
                        }
                    )
                    st.dataframe(
                        visible_recent,
                        width="stretch",
                        hide_index=True,
                        column_config={
                            "Precio": st.column_config.NumberColumn(format="%.2f"),
                            "Atractivo global": st.column_config.ProgressColumn(
                                min_value=0, max_value=100, format="%d"
                            ),
                            "Entrada": st.column_config.ProgressColumn(
                                min_value=0, max_value=100, format="%d"
                            ),
                            "Cambio entrada": st.column_config.NumberColumn(
                                format="%+d"
                            ),
                            "Retorno histórico": st.column_config.NumberColumn(
                                format="%+.1f%%"
                            ),
                        },
                    )

    company_tab, conviction_tab, entry_tab, risk_data_tab = st.tabs(
        [
            "Negocio y valoración",
            "Convicción 3–5 años",
            "Entrada y liderazgo",
            "Riesgos y fuentes",
        ]
    )
    with company_tab:
        if fundamentals.score is None:
            st.warning(
                f"Sólo está disponible el {fundamentals.coverage_pct}% de las métricas necesarias. "
                "La aplicación muestra N/D para no convertir datos ausentes en una nota engañosa."
            )
        else:
            context = " · ".join(
                value for value in (fundamentals.sector, fundamentals.country) if value
            )
            st.caption(
                f"Cobertura de datos: {fundamentals.coverage_pct}%"
                + (f" · {context}" if context else "")
            )
        good_company, company_risks = st.columns(2)
        with good_company:
            st.markdown("**Fortalezas empresariales**")
            if fundamentals.positive_factors:
                for factor in fundamentals.positive_factors:
                    st.markdown(f"- {friendly_factor(factor)}")
            else:
                st.caption("No hay suficientes fortalezas fundamentales disponibles.")
        with company_risks:
            st.markdown("**Debilidades empresariales**")
            if fundamentals.risk_factors:
                for factor in fundamentals.risk_factors:
                    st.markdown(f"- {friendly_factor(factor)}")
            else:
                st.caption("No aparecen debilidades fundamentales con los datos disponibles.")
        st.caption(
            "La nota de calidad no incluye valoración, riesgo país, divisa, regulación, "
            "gobierno corporativo ni ventajas competitivas."
        )
        st.markdown("**¿El precio parece razonable?**")
        if valuation.score is None:
            st.warning(
                f"Cobertura de valoración: {valuation.coverage_pct}%. "
                "Faltan múltiplos suficientes para asignar una nota."
            )
        else:
            st.caption(f"Cobertura de valoración: {valuation.coverage_pct}%")
        valuation_cols = st.columns(2)
        with valuation_cols[0]:
            for factor in valuation.positive_factors:
                st.markdown(f"- {friendly_factor(factor)}")
        with valuation_cols[1]:
            for factor in valuation.risk_factors:
                st.markdown(f"- {friendly_factor(factor)}")
        if valuation.metrics:
            metric_labels = {
                "PER futuro": "PER futuro",
                "PER histórico": "PER histórico",
                "PEG": "PEG",
                "Flujo de caja libre / capitalización (%)": "Rentabilidad de caja",
                "Precio / valor contable": "Precio/valor contable",
            }
            st.dataframe(
                pd.DataFrame(
                    [
                        {"Métrica": metric_labels.get(name, name), "Valor": value}
                        for name, value in valuation.metrics
                    ]
                ),
                width="stretch",
                hide_index=True,
            )

    with conviction_tab:
        render_conviction_analysis(
            ticker,
            raw_fundamentals,
            entry_score=signal.score,
        )

    with entry_tab:
        favorable, caution = st.columns(2)
        with favorable:
            st.markdown("**Lo que favorece una entrada**")
            if signal.positive_factors:
                for factor in signal.positive_factors:
                    st.markdown(f"- {friendly_factor(factor)}")
            else:
                st.caption("No hay factores técnicos positivos suficientes.")
        with caution:
            st.markdown("**Lo que conviene vigilar**")
            if signal.risk_factors:
                for factor in signal.risk_factors:
                    st.markdown(f"- {friendly_factor(factor)}")
            else:
                st.caption("No aparecen alertas técnicas importantes.")
        st.markdown("**Comparación con el mercado**")
        if relative.score is None:
            st.warning("No hay suficiente historial del índice para medir liderazgo relativo.")
        else:
            st.caption(
                f"Índice general: {relative.broad_benchmark or 'N/D'}"
                + (
                    f" · Referencia sectorial: {relative.sector_benchmark}"
                    if relative.sector_benchmark
                    else ""
                )
            )
            strength_cols = st.columns(3)
            strength_cols[0].metric(
                "Rentabilidad 3 meses",
                (
                    format_pct(relative.stock_return_3m_pct)
                    if relative.stock_return_3m_pct is not None
                    else "N/D"
                ),
            )
            strength_cols[1].metric(
                "Ventaja frente al mercado",
                (
                    f"{relative.broad_excess_3m_pct:+.1f} puntos"
                    if relative.broad_excess_3m_pct is not None
                    else "N/D"
                ),
            )
            strength_cols[2].metric(
                "Ventaja frente al sector",
                (
                    f"{relative.sector_excess_3m_pct:+.1f} puntos"
                    if relative.sector_excess_3m_pct is not None
                    else "N/D"
                ),
            )
            for factor in (*relative.positive_factors, *relative.risk_factors):
                st.markdown(f"- {friendly_factor(factor)}")

    with risk_data_tab:
        risk_cols = st.columns(4)
        risk_cols[0].metric(
            "Volatilidad anual",
            (
                f"{risk.annualized_volatility_pct:.1f}%"
                if risk.annualized_volatility_pct is not None
                else "N/D"
            ),
        )
        risk_cols[1].metric(
            "Peor caída en un año",
            (
                f"{risk.max_drawdown_1y_pct:.1f}%"
                if risk.max_drawdown_1y_pct is not None
                else "N/D"
            ),
        )
        risk_cols[2].metric(
            "Movimiento diario típico",
            f"{risk.atr_pct:.1f}%" if risk.atr_pct is not None else "N/D",
        )
        risk_cols[3].metric(
            "Negociación media diaria",
            (
                f"{risk.average_turnover_20d:,.0f}"
                if risk.average_turnover_20d is not None
                else "N/D"
            ),
        )
        for factor in (*risk.positive_factors, *risk.risk_factors):
            st.markdown(f"- {friendly_factor(factor)}")
        source_names = fundamentals.source_names or ("Yahoo Finance",)
        st.markdown("**Procedencia de los datos**")
        st.write(" · ".join(source_names))
        if fundamentals.official_period_end:
            st.caption(
                f"Último periodo oficial utilizado: {fundamentals.official_period_end}"
            )
        if fundamentals.official_url:
            st.markdown(f"[Abrir presentación oficial en SEC EDGAR]({fundamentals.official_url})")
        if verification:
            difference_text = (
                f"{verification.difference_pct:+.2f}%"
                if verification.difference_pct is not None
                else "no comparable"
            )
            if verification.status == "Revisar diferencia":
                st.error(
                    f"El cierre de {verification.provider} difiere {difference_text} "
                    f"del dato principal en {verification.as_of}."
                )
            else:
                st.info(
                    f"Comprobación {verification.provider}: {verification.status} "
                    f"({difference_text}, {verification.as_of})."
                )
        else:
            st.caption(
                "No se ha configurado una segunda fuente de precios. Puedes añadir una "
                "clave gratuita de Alpha Vantage en «Fuentes de datos»."
            )
        for warning in raw_fundamentals.get("_warnings", []):
            st.warning(str(warning))

        msn_links = build_msn_research_links(ticker)
        with st.expander("Contrastar este análisis con MSN Dinero"):
            st.caption(
                "MSN Dinero muestra datos de LSEG, noticias y previsiones de analistas. "
                "La aplicación no los copia ni los introduce automáticamente en el score "
                "porque Microsoft no ofrece una API pública estable para este uso."
            )
            msn_link_col, msn_home_col = st.columns(2)
            with msn_link_col:
                st.link_button(
                    f"Buscar la ficha de {ticker} en MSN",
                    msn_links.search_url,
                    width="stretch",
                )
            with msn_home_col:
                st.link_button(
                    "Abrir MSN Dinero",
                    msn_links.money_url,
                    width="stretch",
                )
            st.markdown(
                """
                **Qué conviene comparar**

                - Que ticker, bolsa y moneda coincidan con los de tu posición.
                - Próximos resultados y cambios recientes en previsiones de analistas.
                - Evolución de ingresos, márgenes, deuda y caja frente a la nota de empresa.
                - Noticias capaces de cambiar la tesis, no sólo el precio de una sesión.

                **Cómo usar el contraste**

                - Si coincide con la app, aumenta la confianza cualitativa, no el score.
                - Si difiere, no promedies los números: revisa fecha, moneda y proveedor.
                - Si aparece un riesgo nuevo o una rebaja fuerte de expectativas, reduce
                  el tamaño orientativo o espera hasta entender la causa.
                """
            )
            st.markdown(
                f"[Ver proveedor, retrasos y condiciones de MSN]({msn_links.disclaimer_url})"
            )

    if entry_price > 0 and signal.position_label in {"Reducir", "Vender"}:
        st.warning(
            f"Para la posición introducida, la lectura de gestión es «{signal.position_label}»."
        )

    plan = calculate_position_plan(
        capital=settings.initial_capital,
        entry_price=float(latest["close"]),
        stop_loss_pct=strategy.stop_loss_pct,
        max_risk_pct=strategy.max_risk_per_trade_pct,
    )
    with st.expander(
        "Plan de compra, stop y límite de beneficio",
        expanded=signal.label in {"Entrada fuerte", "Entrada interesante"},
    ):
        st.caption(
            "Introduce la orden que realmente estudiarías. La app admite una o varias "
            "acciones completas y compras por importe con fracciones. Asume que capital y "
            "cotización están en la misma moneda; no incluye impuestos, cambio de divisa ni gaps."
        )
        order_a, order_b, order_c = st.columns(3)
        broker = order_a.selectbox(
            "Plataforma",
            ["Trade Republic", "Revolut"],
            key=f"order_broker_{ticker}",
        )
        order_mode = order_b.radio(
            "Calcular compra por",
            ["Importe", "Número de acciones"],
            horizontal=True,
            key=f"order_mode_{ticker}",
        )
        order_price = order_c.number_input(
            "Precio límite de compra",
            min_value=0.01,
            value=float(round(float(latest["close"]), 2)),
            step=0.01,
            key=f"order_price_{ticker}",
            help="Puede ser distinto del último cierre si quieres esperar un retroceso.",
        )
        size_a, size_b = st.columns(2)
        if order_mode == "Número de acciones":
            order_quantity = size_a.number_input(
                "Acciones que comprarías",
                min_value=0.000001,
                value=1.0,
                step=1.0,
                format="%.6f",
                key=f"order_quantity_{ticker}",
                help="Admite enteros y fracciones para poder comparar ambos casos.",
            )
            order_amount = None
        else:
            default_amount = min(
                float(settings.initial_capital),
                max(10.0, float(plan.position_value)),
            )
            order_amount = size_a.number_input(
                "Importe que invertirías",
                min_value=1.0,
                value=float(round(default_amount, 2)),
                step=10.0,
                key=f"order_amount_{ticker}",
            )
            order_quantity = None
        order_fee = size_b.number_input(
            "Comisión estimada por orden",
            min_value=0.0,
            value=1.0,
            step=0.25,
            key=f"order_fee_{ticker}",
            help=(
                "Pon 0 si esa operación entra en tu cupo gratuito de Revolut. "
                "Se aplica una vez al comprar y otra al vender."
            ),
        )
        manual_plan = calculate_manual_order_plan(
            capital=float(settings.initial_capital),
            entry_price=float(order_price),
            stop_loss_pct=float(strategy.stop_loss_pct),
            max_risk_pct=float(strategy.max_risk_per_trade_pct),
            quantity=(float(order_quantity) if order_quantity is not None else None),
            investment_amount=(float(order_amount) if order_amount is not None else None),
            trailing_stop_pct=float(strategy.trailing_stop_pct),
            fee_per_order=float(order_fee),
        )
        risk_cols = st.columns(6)
        risk_cols[0].metric("Capital de referencia", f"{settings.initial_capital:,.2f}")
        risk_cols[1].metric("Importe de compra", f"{manual_plan.position_value:,.2f}")
        risk_cols[2].metric("Acciones", f"{manual_plan.quantity:,.6f}")
        risk_cols[3].metric("Stop inicial", f"{manual_plan.stop_price:,.2f}")
        risk_cols[4].metric(
            "Pérdida con comisiones", f"{manual_plan.estimated_loss_with_fees:,.2f}"
        )
        risk_cols[5].metric("Capital restante", f"{manual_plan.capital_remaining:,.2f}")
        if not manual_plan.within_capital:
            st.error("La orden supera el capital de referencia, incluida la compra.")
        elif not manual_plan.within_risk_budget:
            st.warning(
                f"La pérdida estimada supera tu presupuesto de riesgo de "
                f"{manual_plan.risk_budget:,.2f}. Con estos parámetros, el máximo sería "
                f"{manual_plan.maximum_quantity_by_risk:,.6f} acciones "
                f"({manual_plan.maximum_position_value_by_risk:,.2f})."
            )
        else:
            st.success(
                f"La orden cabe en el capital y respeta el riesgo máximo de "
                f"{manual_plan.risk_budget:,.2f}."
            )

        st.markdown("**Límites de venta por beneficio**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Nivel": f"{target.multiple_r}R",
                        "Precio límite": target.price,
                        "Beneficio bruto": target.gross_profit,
                        "Beneficio tras comisiones": target.net_profit_after_exit_fee,
                    }
                    for target in manual_plan.targets
                ]
            ),
            width="stretch",
            hide_index=True,
            column_config={
                "Precio límite": st.column_config.NumberColumn(format="%.2f"),
                "Beneficio bruto": st.column_config.NumberColumn(format="%+.2f"),
                "Beneficio tras comisiones": st.column_config.NumberColumn(format="%+.2f"),
            },
        )
        st.caption(
            "1R, 2R y 3R son referencias calculadas desde el riesgo hasta el stop. "
            "Puedes usar una venta limitada parcial; no son precios previstos."
        )

        with st.expander("Ver cómo subiría el stop"):
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Máximo desde la compra": level.peak_gain_pct,
                            "Precio máximo": level.peak_price,
                            "Nuevo stop": level.stop_price,
                            "Rentabilidad protegida": level.locked_return_pct,
                        }
                        for level in manual_plan.stop_ladder
                    ]
                ),
                width="stretch",
                hide_index=True,
                column_config={
                    "Máximo desde la compra": st.column_config.NumberColumn(format="%+.0f%%"),
                    "Precio máximo": st.column_config.NumberColumn(format="%.2f"),
                    "Nuevo stop": st.column_config.NumberColumn(format="%.2f"),
                    "Rentabilidad protegida": st.column_config.NumberColumn(format="%+.1f%%"),
                },
            )
            st.caption(
                "Regla desplegada: el stop nunca baja y es el mayor entre el stop inicial "
                "y el máximo alcanzado menos la protección dinámica configurada. Se actualiza "
                "con una sesión terminada y se aplica desde la siguiente para evitar usar el "
                "máximo del día de forma retroactiva."
            )

        if broker == "Trade Republic":
            if manual_plan.fractional:
                st.warning(
                    "Trade Republic permite negociar fracciones sólo mediante órdenes de "
                    "mercado. Para la parte fraccionaria no podrás dejar una orden stop o "
                    "limitada automática; usa alertas y vende manualmente."
                )
            else:
                st.info(
                    "Con acciones completas, Trade Republic ofrece órdenes de mercado, "
                    "límite y stop. Comprueba antes de confirmar si admite simultáneamente "
                    "el stop y la venta limitada sobre las mismas unidades."
                )
            st.markdown(
                "[Ayuda oficial de Trade Republic sobre fracciones]"
                "(https://support.traderepublic.com/es-es/1420-How-do-I-trade-fractions)"
            )
        else:
            st.info(
                "Revolut permite introducir una compra por importe o por unidades y ofrece "
                "órdenes stop y límite para acciones. Una orden stop se convierte en orden "
                "de mercado y puede ejecutarse a un precio distinto. Si la app rechaza el "
                "stop de una fracción, conserva la alerta de Stock Signal Lab y vende por "
                "cantidad manualmente."
            )
            st.markdown(
                "[Cómo colocar una orden en Revolut]"
                "(https://help.revolut.com/es-ES/help/wealth/stocks/trading-stocks/"
                "order-execution/place-a-stock-order/) · "
                "[Cómo funciona una orden stop]"
                "(https://help.revolut.com/es-ES/help/wealth/stocks/trading-stocks/"
                "order-types/what-is-a-stop-order/)"
            )
        st.caption(
            "Los stops no garantizan la pérdida máxima: un gap, falta de liquidez o retraso "
            "puede producir una ejecución peor que el nivel indicado."
        )

    entry_guide = build_entry_guide(
        fundamental_score=fundamentals.score,
        technical_score=signal.score,
        entry_label=signal.label,
        maximum_position_value=plan.position_value,
        current_price=float(latest["close"]),
        study=study,
    )
    st.subheader("Guía probabilística de compra")
    guide_cols = st.columns(4)
    guide_cols[0].metric("Guía", entry_guide.label)
    guide_cols[1].metric("Importe inicial orientativo", f"{entry_guide.initial_amount:,.2f}")
    guide_cols[2].metric("Unidades iniciales", f"{entry_guide.initial_quantity:,.3f}")
    guide_cols[3].metric(
        "Máximo según tu riesgo", f"{entry_guide.maximum_position_value:,.2f}"
    )
    st.write(entry_guide.rationale)
    if study.reliable:
        history_cols = st.columns(5)
        history_cols[0].metric("Casos históricos comparables", study.samples)
        history_cols[1].metric(
            f"Retorno mediano a {study.horizon_days} sesiones",
            format_pct(float(study.median_return_pct)),
        )
        history_cols[2].metric(
            "Casos positivos", f"{float(study.positive_rate_pct):.1f}%"
        )
        history_cols[3].metric(
            "Rango histórico central",
            f"{float(study.lower_quartile_pct):+.1f}% a "
            f"{float(study.upper_quartile_pct):+.1f}%",
        )
        history_cols[4].metric(
            "Precio estadístico orientativo",
            f"{float(expected_price):,.2f}",
        )
        st.caption(
            "La estimación es la mediana de señales históricas comparables y no una predicción. "
            "No incorpora resultados fundamentales futuros, noticias, impuestos ni gaps."
        )
    else:
        st.warning(
            f"Sólo se encontraron {study.samples} casos históricos comparables. "
            "Se necesitan al menos 8 para mostrar una estimación de retorno."
        )

    with st.expander("Ver explicación técnica completa"):
        st.write(signal.explanation)
    chart_period = st.segmented_control(
        "Periodo de las gráficas",
        ["1 mes", "3 meses", "1 año", "5 años", "Máximo"],
        default="3 meses",
        key=f"chart_period_{ticker}",
        required=True,
    )
    visible_chart_frame = chart_period_frame(frame, str(chart_period or "3 meses"))
    st.caption(
        f"Gráficas desde {visible_chart_frame.index[0]:%d/%m/%Y} hasta "
        f"{visible_chart_frame.index[-1]:%d/%m/%Y}. La última vela visible es la "
        "utilizada por los indicadores."
    )
    st.plotly_chart(
        price_chart(visible_chart_frame, ticker),
        width="stretch",
        config=PLOTLY_CONFIG,
    )
    st.plotly_chart(
        momentum_chart(visible_chart_frame, strategy.rsi_overbought),
        width="stretch",
        config=PLOTLY_CONFIG,
    )


def _backtest_cache_key(
    ticker: str,
    frame: pd.DataFrame,
    strategy: StrategyConfig,
    settings: BacktestConfig,
) -> tuple[object, ...]:
    """Identifica un resultado sin volver a simular en cada rerun de Streamlit."""

    return (
        ticker,
        len(frame),
        str(frame.index[0]) if not frame.empty else "",
        str(frame.index[-1]) if not frame.empty else "",
        round(float(frame["close"].iloc[-1]), 8) if not frame.empty else None,
        strategy,
        settings,
    )


def render_backtest(
    ticker: str,
    frame: pd.DataFrame,
    strategy: StrategyConfig,
    settings: BacktestConfig,
) -> None:
    st.caption(
        "Esta prueba simula qué habría pasado aplicando las mismas reglas en el pasado. "
        "Incluye costes y límites de pérdida, pero el pasado no garantiza resultados futuros."
    )
    cache_key = _backtest_cache_key(ticker, frame, strategy, settings)
    cached_results: dict[tuple[object, ...], BacktestResult] = st.session_state.setdefault(
        "backtest_results", {}
    )
    recalculate = st.button(
        "Recalcular prueba histórica",
        help="Úsalo si quieres repetir el cálculo. Al abrir esta pestaña se ejecuta automáticamente.",
    )
    if recalculate or cache_key not in cached_results:
        try:
            with st.spinner("Simulando estrategia…"):
                result = run_backtest(frame, strategy, settings)
            cached_results[cache_key] = result
            st.session_state["backtest_results"] = cached_results
        except ValueError as exc:
            st.error(str(exc))
            return
    result = cached_results[cache_key]
    metrics = result.metrics
    cols = st.columns(5)
    cols[0].metric("Resultado de las reglas", format_pct(float(metrics["total_return_pct"])))
    cols[1].metric("Comprar y mantener", format_pct(float(metrics["buy_hold_return_pct"])))
    cols[2].metric(
        "Peor caída temporal",
        format_pct(float(metrics["max_drawdown_pct"])),
        help="Mayor descenso sufrido desde un máximo anterior de la cartera.",
    )
    cols[3].metric(
        "Operaciones ganadoras",
        f"{float(metrics['win_rate_pct']):.1f}%",
        help="Porcentaje de operaciones cerradas con beneficio; no indica cuánto se ganó o perdió.",
    )
    cols[4].metric("Operaciones cerradas", int(metrics["completed_trades"]))
    st.plotly_chart(
        backtest_chart(result.equity_curve),
        width="stretch",
        config=PLOTLY_CONFIG,
    )
    with st.expander("Métricas adicionales"):
        st.json(
            {
                "Capital final": round(float(metrics["final_equity"]), 2),
                "Volatilidad anualizada (%)": round(float(metrics["annualized_volatility_pct"]), 2),
                "Sharpe (tasa 0)": round(float(metrics["sharpe_zero_rate"]), 2),
                "Exposición al mercado (%)": round(float(metrics["market_exposure_pct"]), 2),
            }
        )
    if result.trades.empty:
        st.info("No hubo operaciones cerradas con estas reglas.")
    else:
        st.dataframe(result.trades, width="stretch", hide_index=True)
        st.download_button(
            "Exportar operaciones del backtest",
            result.trades.to_csv(index=False).encode("utf-8"),
            file_name=f"backtest_{ticker}.csv",
            mime="text/csv",
        )


def render_long_horizon_calibration(
    prepared: dict[str, pd.DataFrame],
    summary: list[dict[str, object]],
    settings: BacktestConfig,
    fundamental_results: dict[str, FundamentalResult],
) -> None:
    """Traduce las señales históricas a objetivos de rentabilidad de 30+ días."""

    render_page_intro(
        "VALIDAR MÉTODO",
        "Resultado posterior de las señales",
        "Mide qué ocurrió después de señales históricas a varios plazos y lo compara "
        "con otras alternativas de inversión; no propone una compra actual.",
    )
    st.write(
        "Esta prueba no intenta ganar en una operación rápida. Simula una compra en "
        "la apertura posterior a cada nueva señal y mantiene la inversión durante todo "
        "el periodo elegido. Después compara el resultado neto con Segofactoring y "
        "Civislend en el mismo número de días."
    )
    if not prepared:
        st.info(
            "En el panel «Actualizar datos», elige tus favoritas y al menos cinco años "
            "de historial. Cuantas más empresas válidas, mejor será la muestra."
        )
        return

    horizon_options = {
        "≈ 30 días · 21 sesiones": 21,
        "≈ 2 meses · 42 sesiones": 42,
        "≈ 3 meses · 63 sesiones": 63,
        "≈ 6 meses · 126 sesiones": 126,
        "≈ 12 meses · 252 sesiones": 252,
    }
    control_a, control_b, control_c, control_d = st.columns(4)
    horizon_label = control_a.selectbox(
        "Tiempo mínimo invertido",
        list(horizon_options),
        index=0,
        key="calibration_horizon",
    )
    sego_rate = control_b.number_input(
        "Segofactoring anual (%)",
        min_value=0.0,
        max_value=100.0,
        value=5.5,
        step=0.5,
        key="calibration_sego_rate",
        help="Rentabilidad anual media utilizada como referencia, no como garantía.",
    )
    civislend_rate = control_c.number_input(
        "Civislend anual (%)",
        min_value=0.0,
        max_value=100.0,
        value=10.5,
        step=0.5,
        key="calibration_civislend_rate",
        help="Rentabilidad anual media utilizada como referencia, no como garantía.",
    )
    default_position = min(max(float(settings.initial_capital) / 10.0, 100.0), 5_000.0)
    position_value = control_d.number_input(
        "Importe simulado por empresa",
        min_value=10.0,
        value=float(default_position),
        step=100.0,
        key="calibration_position_value",
        help="Sirve para calcular el peso real de las comisiones fijas.",
    )

    try:
        result = calibrate_score_returns(
            prepared,
            horizon_sessions=horizon_options[horizon_label],
            sego_annual_rate_pct=float(sego_rate),
            civislend_annual_rate_pct=float(civislend_rate),
            position_value=float(position_value),
            fee_per_order=1.0,
            slippage_pct=float(settings.slippage_pct),
            minimum_samples=MINIMUM_RELIABLE_SAMPLES,
        )
    except ValueError as exc:
        st.error(str(exc))
        return

    target_cols = st.columns(4)
    target_cols[0].metric("Horizonte", f"{result.horizon_sessions} sesiones")
    target_cols[1].metric(
        "Meta Segofactoring equivalente",
        format_pct(result.sego_target_return_pct),
    )
    target_cols[2].metric(
        "Meta Civislend equivalente",
        format_pct(result.civislend_target_return_pct),
    )
    target_cols[3].metric(
        "Coste fijo simulado",
        "2,00 €",
        help="1 € en la compra y 1 € en la venta, además del deslizamiento configurado.",
    )
    st.caption(
        "Las metas se convierten desde una tasa anual compuesta al mismo horizonte. "
        "Así no se compara erróneamente un mes de bolsa con un año completo de una "
        "inversión alternativa."
    )

    if result.events.empty:
        st.warning(
            "No existen señales completas con tiempo posterior suficiente. Amplía el "
            "historial o carga más empresas."
        )
        return

    aggregate = result.by_score.loc[
        result.by_score["score_tier"] == "Todas las entradas · 65+"
    ].iloc[0]
    result_cols = st.columns(5)
    result_cols[0].metric("Señales estudiadas", int(aggregate["samples"]))
    result_cols[1].metric(
        "Rentabilidad mediana neta",
        format_pct(float(aggregate["median_net_return_pct"])),
    )
    result_cols[2].metric(
        "Terminó en positivo",
        f"{float(aggregate['positive_rate_pct']):.1f}%",
    )
    result_cols[3].metric(
        "Superó Segofactoring",
        f"{float(aggregate['beat_sego_rate_pct']):.1f}%",
    )
    result_cols[4].metric(
        "Superó Civislend",
        f"{float(aggregate['beat_civislend_rate_pct']):.1f}%",
    )
    if not bool(aggregate["enough_evidence"]):
        st.warning(
            f"{int(aggregate['samples'])} señales corresponden a "
            f"{int(aggregate['temporal_blocks'])} periodos temporales. La cifra es descriptiva; "
            f"se necesitan al menos {MINIMUM_RELIABLE_SAMPLES} periodos no solapados. "
            "Muchas empresas del mismo día no equivalen a pruebas independientes."
        )
    else:
        st.info(
            "La frecuencia de superar Civislend por periodos tiene una banda orientativa del "
            f"95% entre {float(aggregate['beat_civislend_ci_low_pct']):.1f}% y "
            f"{float(aggregate['beat_civislend_ci_high_pct']):.1f}%. "
            "No es una probabilidad de ganar validada fuera de muestra."
        )

    st.plotly_chart(
        return_calibration_chart(result.by_score),
        width="stretch",
        config=PLOTLY_CONFIG,
    )
    visible_calibration = result.by_score.rename(
        columns={
            "score_tier": "Nivel de entrada",
            "samples": "Casos",
            "enough_evidence": "30+ periodos",
            "temporal_blocks": "Periodos",
            "unique_signal_dates": "Fechas distintas",
            "median_net_return_pct": "Mediana neta",
            "positive_rate_pct": "Positivos",
            "beat_sego_rate_pct": "Supera Sego",
            "beat_civislend_rate_pct": "Supera Civislend",
            "lower_quartile_pct": "Cuartil débil",
            "upper_quartile_pct": "Cuartil favorable",
            "median_drawdown_pct": "Caída mediana",
            "worst_decile_drawdown_pct": "Caída del 10% peor",
        }
    )
    visible_calibration["30+ periodos"] = visible_calibration["30+ periodos"].map(
        {True: "Sí", False: "Todavía no"}
    )
    st.dataframe(
        visible_calibration.loc[
            :,
            [
                "Nivel de entrada",
                "Casos",
                "Periodos",
                "Fechas distintas",
                "30+ periodos",
                "Mediana neta",
                "Positivos",
                "Supera Sego",
                "Supera Civislend",
                "Cuartil débil",
                "Cuartil favorable",
                "Caída mediana",
                "Caída del 10% peor",
            ],
        ],
        width="stretch",
        hide_index=True,
        column_config={
            column: st.column_config.NumberColumn(format="%+.1f%%")
            for column in [
                "Mediana neta",
                "Cuartil débil",
                "Cuartil favorable",
                "Caída mediana",
                "Caída del 10% peor",
            ]
        }
        | {
            column: st.column_config.NumberColumn(format="%.1f%%")
            for column in ["Positivos", "Supera Sego", "Supera Civislend"]
        },
    )

    current_rows: list[dict[str, object]] = []
    for row in summary:
        ticker = str(row.get("Ticker") or "")
        current_score = int(row.get("Momento entrada") or 0)
        calibrated = calibration_for_score(result, current_score)
        fundamentals = fundamental_results.get(ticker)
        current_rows.append(
            {
                "Ticker": ticker,
                "Empresa /100": fundamentals.score if fundamentals else None,
                "Entrada /100": current_score,
                "Lectura": row.get("Lectura entrada"),
                "Casos del nivel": (
                    int(calibrated["samples"]) if calibrated is not None else None
                ),
                "Mediana neta": (
                    float(calibrated["median_net_return_pct"])
                    if calibrated is not None
                    else None
                ),
                "Supera Civislend": (
                    float(calibrated["beat_civislend_rate_pct"])
                    if calibrated is not None
                    else None
                ),
                "Evidencia": (
                    "Suficiente"
                    if calibrated is not None
                    and bool(calibrated["enough_evidence"])
                    else "Insuficiente"
                ),
            }
        )
    if current_rows:
        st.markdown("### Cómo se traduce al seguimiento actual")
        st.caption("Pulsa una fila para abrir el análisis completo de esa empresa.")
        render_ticker_dataframe(
            pd.DataFrame(current_rows).sort_values(
                ["Entrada /100", "Empresa /100"],
                ascending=False,
                na_position="last",
            ),
            key="calibration_current_companies",
            column_config={
                "Empresa /100": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Entrada /100": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Mediana neta": st.column_config.NumberColumn(format="%+.1f%%"),
                "Supera Civislend": st.column_config.NumberColumn(format="%.1f%%"),
            },
        )

    currencies = sorted(
        {
            result.currency
            for result in fundamental_results.values()
            if result.currency and result.currency != "EUR"
        }
    )
    if currencies:
        st.warning(
            "Hay cotizaciones en " + ", ".join(currencies) + ". Esta primera calibración "
            "mide el rendimiento en la moneda de cotización; el cambio histórico a euros "
            "puede mejorar o empeorar el resultado real."
        )
    with st.expander("Ver los casos históricos utilizados"):
        events = result.events.rename(
            columns={
                "ticker": "Ticker",
                "signal_date": "Fecha señal",
                "entry_date": "Fecha compra simulada",
                "exit_date": "Fecha final",
                "score": "Score",
                "score_tier": "Nivel",
                "net_return_pct": "Rentabilidad neta",
                "maximum_drawdown_pct": "Peor caída durante el periodo",
                "beat_sego": "Superó Sego",
                "beat_civislend": "Superó Civislend",
            }
        )
        render_ticker_dataframe(
            events.loc[
                :,
                [
                    "Ticker",
                    "Fecha señal",
                    "Fecha compra simulada",
                    "Fecha final",
                    "Score",
                    "Nivel",
                    "Rentabilidad neta",
                    "Peor caída durante el periodo",
                    "Superó Sego",
                    "Superó Civislend",
                ],
            ],
            key="calibration_historical_events",
        )
    st.caption(
        "Usa precios ajustados para incorporar splits y dividendos distribuidos por el "
        "proveedor. La calidad empresarial actual se muestra aparte porque no disponemos "
        "todavía de fundamentales históricos punto en el tiempo; introducirlos en el "
        "pasado produciría look-ahead bias."
    )


def render_operation_form(
    journal: object,
    *,
    form_key: str,
    fixed_fee: float,
    owner_label: str | None = None,
    flash_key: str = "_journal_flash",
    recorded_by: str = "",
    notes_label: str = "Notas",
) -> None:
    """Formulario común para que un usuario o el administrador registre operaciones."""

    heading = (
        f"Registrar operación para {owner_label}"
        if owner_label
        else "Registrar operación"
    )
    st.subheader(heading)
    account_options = ["Trade Republic", "Revolut", "MyInvestor"]
    try:
        if hasattr(journal, "list_portfolio_accounts"):
            saved_accounts = journal.list_portfolio_accounts()
            if not saved_accounts.empty:
                account_options.extend(
                    str(value).strip()
                    for value in saved_accounts.get("account_name", [])
                    if str(value).strip()
                )
    except JournalStorageError:
        pass
    account_options = list(dict.fromkeys(account_options))
    account_options.append("Sin especificar")
    # Conserva lo escrito cuando falla una validación (por ejemplo, una venta
    # superior a la cantidad disponible). Así el usuario puede corregir un solo
    # campo sin tener que volver a introducir toda la operación.
    with st.form(form_key, clear_on_submit=False):
        account_name = st.selectbox(
            "Cuenta / plataforma",
            account_options,
            help="Permite reconciliar una misma empresa mantenida en varios brókeres.",
        )
        ticker = st.text_input("Ticker")
        side = st.selectbox("Tipo", ["Compra", "Venta"])
        quantity = st.number_input(
            "Cantidad",
            min_value=0.000001,
            value=1.0,
            format="%.6f",
        )
        price = st.number_input(
            "Precio",
            min_value=0.000001,
            value=1.0,
            format="%.4f",
        )
        currency = st.selectbox(
            "Moneda",
            ["EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD"],
        )
        fees = st.number_input(
            "Comisión pagada",
            min_value=0.0,
            value=float(fixed_fee),
            format="%.2f",
            help="Por defecto se utiliza 1 unidad monetaria por operación.",
        )
        date_col, time_col = st.columns(2)
        executed_on = date_col.date_input("Fecha", value=date.today())
        executed_time = time_col.time_input(
            "Hora aproximada",
            value=datetime.now().time().replace(second=0, microsecond=0),
            help="Distingue operaciones y fotografías realizadas el mismo día.",
        )
        with st.expander("Cuadre exacto con el bróker", expanded=False):
            settlement_col, fee_col = st.columns(2)
            settlement_text = settlement_col.text_input(
                "Importe liquidado en EUR (opcional)",
                help=(
                    "En una compra, introduce el total cargado. En una venta, el neto "
                    "recibido. Así el resultado conserva el cambio y spread reales."
                ),
            )
            fee_eur_text = fee_col.text_input(
                "Comisión real en EUR (opcional)",
                help="Déjalo vacío si la operación está en EUR o no aparece separada.",
            )
        notes = st.text_area(notes_label)
        submitted = st.form_submit_button("Guardar", type="primary")
    if not submitted:
        return
    if not ticker.strip():
        st.session_state[f"{flash_key}_error"] = "El ticker es obligatorio."
        st.rerun()
    def optional_decimal(value: str, label: str) -> float | None:
        cleaned = value.strip().replace(" ", "").replace(",", ".")
        if not cleaned:
            return None
        try:
            return float(cleaned)
        except ValueError as exc:
            raise ValueError(f"{label} debe ser un número válido.") from exc

    try:
        settlement_amount_eur = optional_decimal(
            settlement_text, "El importe liquidado"
        )
        fee_eur = optional_decimal(fee_eur_text, "La comisión en euros")
        journal.add_operation(
            ticker,
            side,
            quantity,
            price,
            fees,
            datetime.combine(executed_on, executed_time),
            notes,
            currency=currency,
            recorded_by=recorded_by,
            account_name=("" if account_name == "Sin especificar" else account_name),
            settlement_amount_eur=settlement_amount_eur,
            fee_eur=fee_eur,
        )
    except (ValueError, JournalStorageError) as exc:
        st.session_state[f"{flash_key}_error"] = str(exc)
        st.rerun()
    destination = owner_label or (
        account_name if account_name != "Sin especificar" else "el diario"
    )
    st.session_state[flash_key] = (
        f"{side} guardada: {quantity:g} {ticker.strip().upper()} a {price:g} "
        f"{currency} en {destination}."
    )
    st.rerun()


def operation_history_for_display(operations: pd.DataFrame) -> pd.DataFrame:
    """Presenta el diario con etiquetas sencillas sin alterar los datos exportados."""

    return operations.rename(
        columns={
            "id": "ID",
            "ticker": "Empresa",
            "account_name": "Cuenta",
            "side": "Tipo",
            "quantity": "Cantidad",
            "price": "Precio",
            "fees": "Comisión",
            "settlement_amount_eur": "Liquidación EUR",
            "fee_eur": "Comisión EUR",
            "fx_rate_to_eur": "Cambio a EUR",
            "executed_at": "Fecha",
            "notes": "Motivo / notas",
            "currency": "Moneda",
            "recorded_by": "Registrado por",
            "created_at": "Guardado el",
        }
    )


def render_approximate_returns(
    operations: pd.DataFrame,
    latest_prices: dict[str, float],
    fx_snapshot: FxSnapshot,
    *,
    view_key: str,
    default_sell_fee_eur: float,
) -> None:
    """Explica el resultado económico sin presentarlo como liquidación fiscal exacta."""

    st.subheader("Resultado real aproximado")
    st.caption(
        "Parte del importe liquidado por el bróker cuando existe. Si falta, estima "
        "con cantidad, precio, comisión y divisa. Las ventas consumen compras por FIFO."
    )
    if operations.empty:
        st.info("Registra compras y ventas para calcular la rentabilidad.")
        return

    operation_dates = pd.to_datetime(operations.get("executed_at"), errors="coerce")
    years = sorted(
        {int(value) for value in operation_dates.dt.year.dropna().tolist()}
        | {date.today().year},
        reverse=True,
    )
    year_col, tax_col = st.columns(2)
    selected_year = year_col.selectbox(
        "Año de las ventas realizadas",
        years,
        key=f"{view_key}_real_result_year",
    )
    tax_rate = tax_col.number_input(
        "Impuesto estimado sobre ganancias",
        min_value=0.0,
        max_value=100.0,
        value=20.0,
        step=0.5,
        format="%.2f",
        key=f"{view_key}_real_result_tax",
        help=(
            "Es editable y orientativo. No aplica tramos, compensaciones, exenciones "
            "ni circunstancias fiscales personales."
        ),
    )
    with st.expander("Supuestos de vender hoy", expanded=False):
        fee_col, spread_col, fx_col = st.columns(3)
        sell_fee = fee_col.number_input(
            "Comisión por venta",
            min_value=0.0,
            value=float(default_sell_fee_eur),
            step=0.25,
            format="%.2f",
            key=f"{view_key}_real_result_sell_fee",
        )
        spread = spread_col.number_input(
            "Spread / deslizamiento",
            min_value=0.0,
            max_value=100.0,
            value=0.15,
            step=0.05,
            format="%.2f",
            key=f"{view_key}_real_result_spread",
        )
        fx_cost = fx_col.number_input(
            "Coste de cambio de divisa",
            min_value=0.0,
            max_value=100.0,
            value=0.20,
            step=0.05,
            format="%.2f",
            key=f"{view_key}_real_result_fx",
        )
        st.caption(
            "La comisión de compra ya está en cada operación. Estos supuestos sólo "
            "se aplican a la venta hipotética de posiciones todavía abiertas."
        )

    report = build_approximate_return_report(
        operations,
        latest_prices,
        fx_snapshot.rates_per_eur,
        tax_rate_pct=float(tax_rate),
        sell_fee_eur=float(sell_fee),
        spread_pct=float(spread),
        fx_cost_pct=float(fx_cost),
        year=int(selected_year),
    )
    summary = report.summary
    total_return = (
        f"{summary.approximate_return_pct:+.2f}%"
        if summary.approximate_return_pct is not None
        else "N/D"
    )
    metric_cols = st.columns(4)
    metric_cols[0].metric(
        "Resultado realizado neto",
        f"{summary.realized_after_tax_eur:+,.2f} €",
        help=f"Ventas de {summary.year}, después del impuesto configurado.",
    )
    metric_cols[1].metric(
        "Resultado latente neto",
        f"{summary.unrealized_after_tax_eur:+,.2f} €",
        help="Lo que quedaría si se vendiesen hoy las posiciones valoradas.",
    )
    metric_cols[2].metric(
        "Impuesto aproximado",
        f"{summary.estimated_realized_tax_eur + summary.estimated_unrealized_tax_eur:,.2f} €",
        help="La parte latente no se paga mientras no se venda.",
    )
    metric_cols[3].metric(
        "Resultado combinado / coste",
        total_return,
        help=(
            "Resultado neto de las ventas del año más las posiciones abiertas actuales, "
            "dividido por su coste FIFO. No es TWR, XIRR ni rentabilidad anual."
        ),
    )

    if summary.incomplete_operations:
        st.warning(
            f"{summary.incomplete_operations} operación(es) tienen datos incompletos "
            "o no cuadran con las compras registradas. No se han inventado importes."
        )
    if report.missing_prices:
        st.warning(
            "Falta un precio actual para: " + ", ".join(report.missing_prices) + "."
        )
    if report.missing_currencies:
        st.warning(
            "No se pudo convertir la moneda de: "
            + ", ".join(report.missing_currencies)
            + "."
        )
    if summary.approximate_return_pct is None and (
        summary.incomplete_operations
        or report.missing_prices
        or report.missing_currencies
    ):
        st.info(
            "El porcentaje agregado se oculta porque la cobertura es incompleta. "
            "Sí se mantienen visibles los importes que pueden comprobarse."
        )

    st.markdown("#### 1. Posiciones abiertas")
    st.caption(
        "Cuánto pagaste, cuánto vale y qué capital neto estimado quedaría al vender."
    )
    if report.open_positions.empty:
        st.info("No hay posiciones abiertas con precio suficiente para valorarlas.")
    else:
        st.dataframe(
            report.open_positions,
            width="stretch",
            hide_index=True,
            column_config={
                "Has pagado": st.column_config.NumberColumn(format="%.2f €"),
                "Ahora vale": st.column_config.NumberColumn(format="%.2f €"),
                "Coste de vender": st.column_config.NumberColumn(format="%.2f €"),
                "Recibirías si vendieras": st.column_config.NumberColumn(format="%.2f €"),
                "Ganancia antes de impuestos": st.column_config.NumberColumn(format="%+.2f €"),
                "Rentabilidad": st.column_config.NumberColumn(format="%+.2f%%"),
                "Impuesto aproximado": st.column_config.NumberColumn(format="%.2f €"),
                "Ganancia neta estimada": st.column_config.NumberColumn(format="%+.2f €"),
                "Capital neto disponible": st.column_config.NumberColumn(format="%.2f €"),
            },
        )
        st.caption(
            "El impuesto potencial sólo aparece cuando existe ganancia. No se paga "
            "mientras no se venda."
        )

    st.markdown("#### 2. Operaciones cerradas")
    closed_year = report.closed_operations.loc[
        report.closed_operations["Año"] == int(selected_year)
    ]
    if closed_year.empty:
        st.info(f"No hay ventas cerradas registradas en {selected_year}.")
    else:
        st.dataframe(
            closed_year,
            width="stretch",
            hide_index=True,
            column_config={
                "Has pagado por lo vendido": st.column_config.NumberColumn(format="%.2f €"),
                "Recibiste": st.column_config.NumberColumn(format="%.2f €"),
                "Ganancia antes de impuestos": st.column_config.NumberColumn(format="%+.2f €"),
                "Impuesto aproximado": st.column_config.NumberColumn(format="%.2f €"),
                "Ganancia neta": st.column_config.NumberColumn(format="%+.2f €"),
                "Comisión informativa": st.column_config.NumberColumn(format="%.2f €"),
            },
        )
        if (closed_year["Ganancia antes de impuestos"] < 0).any():
            st.info(
                "Una pérdida podría compensar otras ganancias, pero la aplicación "
                "no realiza una liquidación fiscal completa."
            )

    st.markdown(f"#### 3. Resumen de {selected_year}")
    summary_rows = pd.DataFrame(
        [
            ("Total gastado en compras", summary.purchases_eur),
            ("Total recibido por ventas", summary.sales_eur),
            ("Comisiones registradas", summary.fees_eur),
            ("Ganancia o pérdida realizada", summary.realized_pnl_eur),
            ("Impuesto realizado estimado", summary.estimated_realized_tax_eur),
            ("Resultado realizado después de impuestos", summary.realized_after_tax_eur),
            ("Coste de posiciones abiertas", summary.open_cost_eur),
            ("Valor neto si vendieras hoy", summary.open_value_eur),
            ("Costes estimados de salida", summary.estimated_exit_costs_eur),
            ("Ganancia o pérdida latente", summary.unrealized_pnl_eur),
            ("Resultado combinado aproximado", summary.approximate_total_pnl_eur),
        ],
        columns=["Concepto", "Importe"],
    )
    st.dataframe(
        summary_rows,
        width="stretch",
        hide_index=True,
        column_config={
            "Importe": st.column_config.NumberColumn(format="%+.2f €"),
        },
    )
    st.warning(
        "Estimación orientativa basada en las operaciones registradas. No sustituye "
        "el cálculo fiscal del bróker o de un asesor."
    )


def render_historical_closure_form(
    journal: object,
    fx_snapshot: FxSnapshot,
    *,
    view_key: str,
    recorded_by: str,
) -> None:
    """Registra ventas antiguas que una fotografía de cartera no puede reconstruir."""

    if not hasattr(journal, "add_historical_closure"):
        return
    with st.expander("¿Falta una venta anterior? Añadir cierre histórico"):
        st.caption(
            "Una posición que desaparece de una fotografía no demuestra cuánto "
            "ganaste o perdiste. Introduce el coste total de lo vendido y el neto "
            "recibido: se guardarán juntos y no alterarán ninguna posición abierta."
        )
        st.caption(
            "Si el cierre está en USD u otra divisa, se conserva el importe original "
            "en las notas y se fija una conversión EUR aproximada con el cambio BCE "
            "disponible al registrarlo."
        )
        account_options = ["Trade Republic", "Revolut", "MyInvestor", "Otro"]
        with st.form(f"{view_key}_historical_closure_form", clear_on_submit=False):
            identity_col, account_col, currency_col, date_col = st.columns(
                [1, 1.25, 0.8, 1]
            )
            ticker = identity_col.text_input(
                "Ticker",
                placeholder="ORCL, NOW, NKE…",
            )
            account_name = account_col.selectbox(
                "Cuenta donde se vendió",
                account_options,
            )
            closure_currency = currency_col.selectbox(
                "Moneda",
                ["EUR", "USD", "GBP", "CHF", "JPY", "CAD", "AUD"],
            )
            sold_on = date_col.date_input("Fecha de venta", value=date.today())
            quantity_col, quality_col = st.columns(2)
            quantity = quantity_col.number_input(
                "Cantidad vendida",
                min_value=0.000001,
                value=1.0,
                format="%.6f",
                help=(
                    "Si no recuerdas las unidades, usa 1 como lote completo. El resultado "
                    "en euros seguirá siendo correcto, pero la cantidad quedará estimada."
                ),
            )
            quality_label = quality_col.selectbox(
                "Calidad del dato",
                ["Documentado por el bróker", "Estimado desde una fotografía"],
            )
            cost_col, proceeds_col, fee_col = st.columns(3)
            cost_text = cost_col.text_input(
                "Coste total (moneda elegida)",
                placeholder="100,00",
                help="Incluye las comisiones de compra si ya forman parte del coste.",
            )
            proceeds_text = proceeds_col.text_input(
                "Neto recibido (moneda elegida)",
                placeholder="110,00",
                help="Importe abonado después de la comisión de venta.",
            )
            fee_text = fee_col.text_input(
                "Comisión incluida (moneda elegida)",
                value="0",
                help="Es informativa: no se descuenta otra vez del neto recibido.",
            )
            closure_notes = st.text_area(
                "Fuente o notas",
                placeholder="Ej.: ticket del bróker o fotografía de la cartera",
            )
            submitted = st.form_submit_button(
                "Guardar cierre sin alterar la cartera abierta",
                type="primary",
            )
        if not submitted:
            return

        def required_decimal(raw: str, label: str, *, allow_zero: bool = False) -> float:
            cleaned = raw.strip().replace(" ", "").replace(",", ".")
            try:
                value = float(cleaned)
            except ValueError as exc:
                raise ValueError(f"{label} debe ser un número válido.") from exc
            minimum_ok = value >= 0 if allow_zero else value > 0
            if not minimum_ok:
                qualifier = "cero o positivo" if allow_zero else "positivo"
                raise ValueError(f"{label} debe ser {qualifier}.")
            return value

        try:
            if not ticker.strip():
                raise ValueError("El ticker es obligatorio.")
            cost_basis_eur = required_decimal(cost_text, "El coste total")
            net_proceeds_eur = required_decimal(proceeds_text, "El neto recibido")
            sale_fee_eur = required_decimal(
                fee_text, "La comisión", allow_zero=True
            )
            source_amounts = (
                f"Importes originales: coste {cost_basis_eur:.6f} "
                f"{closure_currency}; neto {net_proceeds_eur:.6f} "
                f"{closure_currency}; comisión {sale_fee_eur:.6f} "
                f"{closure_currency}."
            )
            if closure_currency != "EUR":
                cost_basis_eur = float(
                    convert_currency(
                        cost_basis_eur,
                        closure_currency,
                        "EUR",
                        fx_snapshot.rates_per_eur,
                    )
                )
                net_proceeds_eur = float(
                    convert_currency(
                        net_proceeds_eur,
                        closure_currency,
                        "EUR",
                        fx_snapshot.rates_per_eur,
                    )
                )
                sale_fee_eur = float(
                    convert_currency(
                        sale_fee_eur,
                        closure_currency,
                        "EUR",
                        fx_snapshot.rates_per_eur,
                    )
                )
            journal.add_historical_closure(
                ticker=ticker,
                account_name=(
                    account_name if account_name != "Otro" else "Sin especificar"
                ),
                quantity=float(quantity),
                cost_basis_eur=cost_basis_eur,
                net_proceeds_eur=net_proceeds_eur,
                sold_at=datetime.combine(sold_on, datetime.max.time()),
                sale_fee_eur=sale_fee_eur,
                quality=(
                    "Documentado"
                    if quality_label == "Documentado por el bróker"
                    and closure_currency == "EUR"
                    else "Estimado"
                ),
                notes=(
                    f"{source_amounts} {closure_notes}".strip()
                    + (
                        " Conversión aproximada con el cambio BCE disponible al "
                        "registrar el cierre, no con el cambio fiscal de la venta."
                        if closure_currency != "EUR"
                        else ""
                    )
                ),
                recorded_by=recorded_by,
            )
        except (ValueError, JournalStorageError) as exc:
            st.error(str(exc))
        else:
            result = net_proceeds_eur - cost_basis_eur
            st.session_state[f"_{view_key}_journal_flash"] = (
                f"Cierre de {ticker.strip().upper()} guardado: "
                f"resultado {result:+,.2f} €."
            )
            st.rerun()


def _sync_accounts_from_complete_snapshot(
    journal: object,
    positions: pd.DataFrame,
    accounts: pd.DataFrame,
    *,
    snapshot_date: date | str,
) -> None:
    """Alinea los totales de cuenta con una composición declarada como completa."""

    summaries = account_summaries_from_positions(positions)
    summary_by_name = {
        str(row.account_name): row for row in summaries.itertuples(index=False)
    }
    existing_by_name = {
        str(row.account_name): row for row in accounts.itertuples(index=False)
    } if not accounts.empty else {}
    account_names = list(dict.fromkeys([*existing_by_name, *summary_by_name]))
    target = pd.Timestamp(snapshot_date).date().isoformat()
    for account_name in account_names:
        summary = summary_by_name.get(account_name)
        existing = existing_by_name.get(account_name)
        account_type = (
            str(summary.account_type)
            if summary is not None
            else str(getattr(existing, "account_type", "Bróker"))
        )
        journal.upsert_portfolio_account(
            account_name=account_name,
            account_type=account_type,
            investments_value=(
                float(summary.investments_value) if summary is not None else 0.0
            ),
            cash_balance=float(summary.cash_balance) if summary is not None else 0.0,
            currency="EUR",
            status="Actualizada",
            notes=f"Calculada desde la composición completa del {target}.",
        )


def render_portfolio_composition_editor(
    journal: object,
    *,
    portfolio_snapshots: pd.DataFrame,
    accounts: pd.DataFrame,
    actor_username: str,
    view_key: str,
) -> None:
    """Permite declarar ventas sin inventar precios ni operaciones históricas."""

    if portfolio_snapshots.empty or not hasattr(
        journal, "replace_portfolio_snapshot_positions"
    ):
        return
    latest, summary = latest_portfolio_snapshot(portfolio_snapshots)
    if summary is None or latest.empty:
        return

    with st.expander("He vendido o cerrado posiciones"):
        st.caption(
            "Actualizar precios no detecta ventas en Trade Republic, Revolut o "
            "MyInvestor. Marca aquí lo que ya no tienes: se guardará una nueva foto "
            "de hoy y la foto anterior seguirá en el historial."
        )
        editor = latest.loc[
            :, ["platform", "asset_name", "analysis_ticker", "value_eur"]
        ].copy()
        editor.insert(0, "Quitar", False)
        editor = editor.rename(
            columns={
                "platform": "Plataforma",
                "asset_name": "Activo",
                "analysis_ticker": "Ticker",
                "value_eur": "Valor actual",
            }
        )
        edited = st.data_editor(
            editor,
            width="stretch",
            height=min(680, 40 + 35 * len(editor)),
            hide_index=True,
            disabled=["Plataforma", "Activo", "Ticker", "Valor actual"],
            key=f"{view_key}_portfolio_composition_editor_{summary.snapshot_date}",
            column_config={
                "Quitar": st.column_config.CheckboxColumn(
                    "Ya no la tengo",
                    width="small",
                    help="Puedes marcar varias ventas y guardarlas juntas.",
                ),
                "Ticker": st.column_config.TextColumn(width="small"),
                "Activo": st.column_config.TextColumn(width="large"),
                "Valor actual": st.column_config.NumberColumn(format="%.2f €"),
            },
        )
        selected = edited.loc[edited["Quitar"].fillna(False).astype(bool)]
        if not selected.empty:
            names = ", ".join(selected["Activo"].astype(str).tolist())
            st.warning(f"Se retirarán de la cartera actual: {names}.")
        if st.button(
            "Guardar posiciones cerradas",
            type="primary",
            icon=":material/check:",
            width="stretch",
            disabled=selected.empty,
            key=f"{view_key}_save_closed_positions",
        ):
            try:
                removed = [
                    (str(row.Plataforma), str(row.Activo))
                    for row in selected.itertuples(index=False)
                ]
                updated = snapshot_without_positions(
                    portfolio_snapshots,
                    snapshot_date=date.today(),
                    removed=removed,
                )
                journal.replace_portfolio_snapshot_positions(
                    updated,
                    snapshot_date=date.today(),
                    recorded_by=actor_username,
                )
                _sync_accounts_from_complete_snapshot(
                    journal,
                    updated,
                    accounts,
                    snapshot_date=date.today(),
                )
            except (ValueError, JournalStorageError) as exc:
                st.error(str(exc))
            else:
                count = len(selected)
                st.session_state[f"_{view_key}_current_position_flash"] = (
                    f"Cartera actualizada: {count} posición"
                    f"{'es' if count != 1 else ''} cerrada"
                    f"{'s' if count != 1 else ''}."
                )
                st.rerun()


def render_current_position_form(
    journal: object,
    *,
    portfolio_snapshots: pd.DataFrame,
    accounts: pd.DataFrame,
    actor_username: str,
    view_key: str,
) -> None:
    """Alta guiada de una posición actual, sin exigir una fecha de compra inventada."""

    expanded = portfolio_snapshots.empty
    with st.expander("Añadir o actualizar una posición", expanded=expanded):
        st.caption(
            "Copia lo que ves ahora en tu bróker. No hace falta conocer la fecha de compra: "
            "la app guarda una foto de hoy y calcula coste, ganancia y rentabilidad."
        )

        with st.form(f"{view_key}_current_position_search_form"):
            query = st.text_input(
                "Buscar empresa o ETF",
                placeholder="Nintendo, BAE Systems, Netflix…",
                key=f"{view_key}_current_position_query",
            )
            search_submitted = st.form_submit_button(
                "Buscar empresa",
                icon=":material/search:",
            )
        search_state_key = f"{view_key}_current_position_results"
        if search_submitted:
            try:
                found_results = cached_company_search(query)
                st.session_state[search_state_key] = found_results
                if found_results:
                    st.session_state[f"{view_key}_current_position_direct"] = False
            except (DataDownloadError, ValueError) as exc:
                st.session_state[search_state_key] = []
                st.error(str(exc))

        results: list[TickerSearchResult] = st.session_state.get(search_state_key, [])
        selected_result: TickerSearchResult | None = None
        direct_entry = st.checkbox(
            "Escribir el ticker directamente",
            value=not bool(results),
            key=f"{view_key}_current_position_direct",
            help="Úsalo si el buscador no encuentra una cotización concreta.",
        )
        if results and not direct_entry:
            market = st.selectbox(
                "Mercado",
                _search_market_options(results),
                key=f"{view_key}_current_position_market",
            )
            result_indices = _search_result_indices(results, market)
            if result_indices:
                selected_index = st.selectbox(
                    "Empresa y cotización",
                    result_indices,
                    format_func=lambda index: _search_result_label(results[index]),
                    key=f"{view_key}_current_position_result",
                )
                selected_result = results[selected_index]
                if selected_result.details:
                    st.caption(selected_result.details)
            else:
                st.info("No hay resultados en ese mercado.")

        if direct_entry:
            identity_cols = st.columns(2)
            raw_ticker = identity_cols[0].text_input(
                "Ticker",
                placeholder="NFLX, NTDOY, BA.L…",
                key=f"{view_key}_current_position_ticker",
            )
            asset_name = identity_cols[1].text_input(
                "Nombre de la empresa",
                placeholder="Netflix",
                key=f"{view_key}_current_position_name",
            )
        elif selected_result is not None:
            raw_ticker = selected_result.ticker
            asset_name = selected_result.name
        else:
            raw_ticker = ""
            asset_name = ""

        existing_accounts = (
            accounts["account_name"].dropna().astype(str).tolist()
            if not accounts.empty and "account_name" in accounts
            else []
        )
        common_accounts = ["Trade Republic", "Revolut", "MyInvestor"]
        account_options = list(dict.fromkeys([*existing_accounts, *common_accounts]))
        account_options.append("Otra plataforma")
        chosen_account = st.selectbox(
            "¿Dónde la tienes?",
            account_options,
            key=f"{view_key}_current_position_account",
        )
        platform = (
            st.text_input(
                "Nombre de la plataforma",
                placeholder="Interactive Brokers, DEGIRO…",
                key=f"{view_key}_current_position_custom_account",
            )
            if chosen_account == "Otra plataforma"
            else chosen_account
        )

        value_col, reference_col = st.columns(2)
        current_value = value_col.number_input(
            "Valor actual de la posición (€)",
            min_value=0.0,
            value=100.0,
            step=10.0,
            format="%.2f",
            key=f"{view_key}_current_position_value",
            help="El importe total que aparece hoy para esa empresa, ya convertido a euros.",
        )
        reference_kind = reference_col.selectbox(
            "¿Qué otro dato muestra tu bróker?",
            REFERENCE_OPTIONS,
            key=f"{view_key}_current_position_reference_kind",
        )

        reference_value: float | None = None
        quantity: float | None = None
        average_entry_price: float | None = None
        buy_fee = 0.0
        if reference_kind == REFERENCE_GAIN:
            reference_value = st.number_input(
                "Ganancia o pérdida total (€)",
                value=0.0,
                step=5.0,
                format="%.2f",
                key=f"{view_key}_current_position_gain",
                help="Escribe una pérdida con signo menos, por ejemplo -52,89.",
            )
        elif reference_kind == REFERENCE_RETURN:
            reference_value = st.number_input(
                "Rentabilidad desde la compra (%)",
                value=0.0,
                step=0.5,
                format="%.2f",
                key=f"{view_key}_current_position_return",
                help="Escribe -9,67 si el bróker muestra una pérdida del 9,67%.",
            )
        elif reference_kind == REFERENCE_COST:
            reference_value = st.number_input(
                "Dinero invertido (€)",
                min_value=0.0,
                value=100.0,
                step=10.0,
                format="%.2f",
                key=f"{view_key}_current_position_cost",
            )
        else:
            exact_cols = st.columns(3)
            quantity = exact_cols[0].number_input(
                "Cantidad",
                min_value=0.0,
                value=1.0,
                step=0.1,
                format="%.6f",
                key=f"{view_key}_current_position_quantity",
            )
            average_entry_price = exact_cols[1].number_input(
                "Precio medio de compra (€)",
                min_value=0.0,
                value=100.0,
                step=1.0,
                format="%.4f",
                key=f"{view_key}_current_position_entry",
            )
            buy_fee = exact_cols[2].number_input(
                "Comisión de compra (€)",
                min_value=0.0,
                value=1.0,
                step=0.5,
                format="%.2f",
                key=f"{view_key}_current_position_fee",
            )

        with st.expander("Datos opcionales"):
            if reference_kind != REFERENCE_ENTRY:
                optional_cols = st.columns(2)
                optional_quantity = optional_cols[0].number_input(
                    "Cantidad de acciones (si la sabes)",
                    min_value=0.0,
                    value=0.0,
                    step=0.1,
                    format="%.6f",
                    key=f"{view_key}_current_position_optional_quantity",
                )
                optional_entry = optional_cols[1].number_input(
                    "Precio medio de compra en euros (si lo sabes)",
                    min_value=0.0,
                    value=0.0,
                    step=1.0,
                    format="%.4f",
                    key=f"{view_key}_current_position_optional_entry",
                )
                quantity = float(optional_quantity) or None
                average_entry_price = float(optional_entry) or None
            valuation_date = st.date_input(
                "Fecha de esta valoración",
                value=date.today(),
                max_value=date.today(),
                key=f"{view_key}_current_position_date",
                help="Déjala en hoy salvo que estés copiando una captura anterior.",
            )
            comments = st.text_input(
                "Nota personal",
                placeholder="Cuenta de largo plazo, posición parcial…",
                key=f"{view_key}_current_position_comments",
            )

        estimate = None
        try:
            estimate = estimate_current_position(
                current_value_eur=float(current_value),
                reference_kind=reference_kind,
                reference_value=reference_value,
                quantity=quantity,
                average_entry_price=average_entry_price,
                buy_fee_eur=float(buy_fee),
            )
        except ValueError as exc:
            st.caption(f"Completa los importes para calcular el resultado: {exc}")
        if estimate is not None:
            preview_cols = st.columns(3)
            preview_cols[0].metric("Coste calculado", f"{estimate.cost_estimate_eur:,.2f} €")
            preview_cols[1].metric("Ganancia / pérdida", f"{estimate.gain_loss_eur:+,.2f} €")
            preview_cols[2].metric("Rentabilidad", f"{estimate.return_pct:+.2f}%")
            if estimate.warning:
                st.warning(estimate.warning)

        save_disabled = estimate is None or not raw_ticker.strip() or not platform.strip()
        if st.button(
            "Guardar en mi cartera actual",
            type="primary",
            width="stretch",
            disabled=save_disabled,
            key=f"{view_key}_save_current_position",
        ):
            try:
                ticker = resolve_analysis_ticker(raw_ticker)
                display_name = asset_name.strip() or ticker
                assert estimate is not None
                position = {
                    "platform": platform.strip(),
                    "asset_name": display_name,
                    "raw_identifier": raw_ticker.strip().upper(),
                    "analysis_ticker": ticker,
                    "asset_type": (
                        selected_result.instrument_type
                        if selected_result is not None
                        else "Acción / ETF"
                    ),
                    "portfolio_block": "Cartera actual",
                    "quantity": estimate.quantity,
                    "current_price": estimate.current_price,
                    "currency": "EUR",
                    "value_eur": estimate.current_value_eur,
                    "return_pct": estimate.return_pct,
                    "cost_estimate_eur": estimate.cost_estimate_eur,
                    "gain_loss_eur": estimate.gain_loss_eur,
                    "comments": comments,
                    "source": "Introducida manualmente por el usuario",
                    "notes": (
                        "Posición actual calculada con datos declarados por el usuario; "
                        "no representa una operación histórica."
                    ),
                }
                updated_snapshot = snapshot_with_current_position(
                    portfolio_snapshots,
                    snapshot_date=valuation_date,
                    position=position,
                )
                journal.upsert_portfolio_snapshot_positions(
                    updated_snapshot,
                    recorded_by=actor_username,
                )
                platform_rows = updated_snapshot.loc[
                    updated_snapshot["platform"].fillna("").astype(str) == platform.strip()
                ]
                non_cash = (
                    platform_rows["asset_type"].fillna("").astype(str).str.casefold()
                    != "efectivo"
                )
                platform_value = float(
                    pd.to_numeric(
                        platform_rows.loc[non_cash, "value_eur"], errors="coerce"
                    ).fillna(0.0).sum()
                )
                existing_account = (
                    accounts.loc[
                        accounts["account_name"].fillna("").astype(str) == platform.strip()
                    ].head(1)
                    if not accounts.empty
                    else pd.DataFrame()
                )
                cash_balance = (
                    float(existing_account.iloc[0]["cash_balance"])
                    if not existing_account.empty
                    and pd.notna(existing_account.iloc[0]["cash_balance"])
                    else 0.0
                )
                journal.upsert_portfolio_account(
                    account_name=platform.strip(),
                    account_type="Bróker",
                    investments_value=platform_value,
                    cash_balance=cash_balance,
                    currency="EUR",
                    status="Actualizada",
                    notes=f"Calculada con las posiciones del {valuation_date.isoformat()}.",
                )
            except (AssertionError, ValueError, JournalStorageError) as exc:
                st.error(str(exc))
            else:
                st.session_state[f"_{view_key}_current_position_flash"] = (
                    f"{display_name} se ha guardado en tu cartera."
                )
                st.rerun()


def render_private_investments(
    journal: object,
    *,
    actor_username: str,
    view_key: str,
    operations: pd.DataFrame,
    positions_dashboard: pd.DataFrame,
    prepared: dict[str, pd.DataFrame],
    fx_snapshot: FxSnapshot,
    include_alternative_investments: bool = False,
) -> tuple[pd.DataFrame, pd.DataFrame]:
    """Gestiona la cartera actual y, sólo para ddriu, proyectos alternativos."""

    st.subheader("Mi cartera actual")
    st.caption(
        "Añade lo que tienes en cada bróker y consulta el valor, la ganancia o pérdida "
        "y la distribución de tu cartera. Cada usuario ve únicamente sus propios datos."
    )
    position_flash = st.session_state.pop(
        f"_{view_key}_current_position_flash", None
    )
    if position_flash:
        st.success(str(position_flash))
    if include_alternative_investments:
        try:
            investments = journal.list_private_investments()
        except JournalStorageError:
            st.error(
                "La tabla de inversiones privadas todavía no existe en Supabase. "
                "Ejecuta `supabase/migration_private_investments.sql` en SQL Editor."
            )
            investments = pd.DataFrame()
    else:
        investments = pd.DataFrame()
    try:
        accounts = journal.list_portfolio_accounts()
    except (JournalStorageError, AttributeError):
        st.error(
            "La tabla de cuentas todavía no existe en Supabase. "
            "Ejecuta `supabase/migration_portfolio_accounts.sql` en SQL Editor."
        )
        accounts = pd.DataFrame()
    snapshot_storage_ready = hasattr(journal, "list_portfolio_snapshot_positions")
    if snapshot_storage_ready:
        try:
            portfolio_snapshots = journal.list_portfolio_snapshot_positions()
        except JournalStorageError:
            portfolio_snapshots = pd.DataFrame()
            snapshot_storage_ready = False
    else:
        portfolio_snapshots = pd.DataFrame()

    if (
        include_alternative_investments
        and accounts.empty
        and hasattr(journal, "upsert_portfolio_account")
    ):
        try:
            for account_name, account_type in DEFAULT_DDRIU_ACCOUNTS:
                journal.upsert_portfolio_account(
                    account_name=account_name,
                    account_type=account_type,
                    status="Pendiente de actualizar",
                    notes="Cuenta provisional: faltan posiciones e importes.",
                )
            accounts = journal.list_portfolio_accounts()
        except (JournalStorageError, ValueError):
            # La migración remota puede estar todavía pendiente; el mensaje anterior
            # explica cómo habilitar la tabla sin bloquear el resto de la cartera.
            accounts = pd.DataFrame()

    if snapshot_storage_ready:
        render_portfolio_composition_editor(
            journal,
            portfolio_snapshots=portfolio_snapshots,
            accounts=accounts,
            actor_username=actor_username,
            view_key=view_key,
        )
        render_current_position_form(
            journal,
            portfolio_snapshots=portfolio_snapshots,
            accounts=accounts,
            actor_username=actor_username,
            view_key=view_key,
        )
    else:
        st.error(
            "No se pueden guardar posiciones hasta crear la tabla de cartera en Supabase."
        )

    render_reconciled_workbook_import(
        journal, actor_username=actor_username, key=f"{view_key}_reconciled",
    )
    with st.expander("Importar sólo una fotografía de cartera (.xlsx), sin historial"):
        st.caption(
            "Guarda las posiciones tal como aparecen en el archivo, sin inventar compras. "
            "Si faltan cantidades o el coste es estimado, la app lo indica. Volver a subir "
            "la misma fecha actualiza esa fotografía; una fecha nueva crea histórico."
        )
        portfolio_file = st.file_uploader(
            "Excel de cartera",
            type=["xlsx"],
            key=f"{view_key}_portfolio_snapshot_excel",
        )
        if portfolio_file is not None:
            try:
                workbook_snapshot = parse_portfolio_snapshot_excel(
                    portfolio_file.getvalue()
                )
            except (ValueError, ImportError) as exc:
                st.error(str(exc))
            else:
                preview = workbook_snapshot.positions
                preview_cost = float(
                    pd.to_numeric(preview["cost_estimate_eur"], errors="coerce").sum()
                )
                preview_value = float(preview["value_eur"].sum())
                preview_pnl = float(
                    pd.to_numeric(preview["gain_loss_eur"], errors="coerce").sum()
                )
                preview_cols = st.columns(4)
                preview_cols[0].metric("Fecha", workbook_snapshot.snapshot_date)
                preview_cols[1].metric("Valor declarado", f"{preview_value:,.2f} €")
                preview_cols[2].metric("Coste estimado", f"{preview_cost:,.2f} €")
                preview_cols[3].metric("Resultado estimado", f"{preview_pnl:+,.2f} €")
                missing_quantities = int(preview["quantity"].isna().sum())
                if missing_quantities:
                    st.info(
                        f"{missing_quantities} líneas no incluyen cantidad. Se guardarán "
                        "como valoración, no como operaciones de compra."
                    )
                st.dataframe(
                    workbook_snapshot.accounts.rename(
                        columns={
                            "account_name": "Cuenta",
                            "investments_value": "Inversiones €",
                            "cash_balance": "Efectivo €",
                        }
                    ).loc[:, ["Cuenta", "Inversiones €", "Efectivo €"]],
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "Inversiones €": st.column_config.NumberColumn(format="%.2f €"),
                        "Efectivo €": st.column_config.NumberColumn(format="%.2f €"),
                    },
                )
                if not snapshot_storage_ready:
                    st.error(
                        "Falta la tabla de fotografías. Ejecuta "
                        "`supabase/migration_portfolio_snapshots.sql` en Supabase."
                    )
                elif st.button(
                    "Guardar esta fotografía histórica",
                    type="primary",
                    key=f"{view_key}_save_portfolio_snapshot",
                ):
                    try:
                        import_result = import_portfolio_workbook_snapshot(
                            journal,
                            workbook_snapshot,
                            recorded_by=actor_username,
                        )
                    except (ValueError, JournalStorageError) as exc:
                        st.error(str(exc))
                    else:
                        st.success(
                            f"Guardadas {import_result.positions_saved} posiciones, "
                            f"{import_result.accounts_saved} cuentas y "
                            f"{import_result.civislend_created} proyectos nuevos de Civislend."
                        )
                        st.rerun()

    if not accounts.empty:
        account_view = accounts.copy()
        account_view["investments_value"] = pd.to_numeric(
            account_view["investments_value"], errors="coerce"
        ).fillna(0.0)
        account_view["cash_balance"] = pd.to_numeric(
            account_view["cash_balance"], errors="coerce"
        ).fillna(0.0)
        project_values: dict[str, float] = {}
        if not investments.empty:
            project_values = (
                investments.groupby("platform")["current_value"].sum().astype(float).to_dict()
            )
        account_view["source"] = "Valor provisional manual"
        for row_index, row in account_view.iterrows():
            account_name = str(row["account_name"])
            if account_name in project_values:
                account_view.at[row_index, "investments_value"] = project_values[account_name]
                account_view.at[row_index, "source"] = "Calculado con proyectos registrados"
        account_view["total_value"] = (
            account_view["investments_value"] + account_view["cash_balance"]
        )
        euro_accounts = account_view.loc[account_view["currency"] == "EUR"]
        total_accounts = float(euro_accounts["total_value"].sum())
        total_cash = float(euro_accounts["cash_balance"].sum())
        pending_accounts = int(
            (account_view["status"] == "Pendiente de actualizar").sum()
        )
        account_cols = st.columns(3)
        account_cols[0].metric("Valor agregado provisional", f"{total_accounts:,.2f} €")
        account_cols[1].metric("Efectivo declarado", f"{total_cash:,.2f} €")
        account_cols[2].metric("Cuentas pendientes", pending_accounts)
        if len(euro_accounts) != len(account_view):
            st.caption(
                "El total superior suma sólo cuentas declaradas en EUR; los importes en "
                "otras monedas permanecen visibles en la tabla sin mezclarse."
            )
        account_display = account_view.rename(
            columns={
                "account_name": "Cuenta",
                "account_type": "Tipo",
                "investments_value": "Inversiones",
                "cash_balance": "Efectivo",
                "total_value": "Total",
                "currency": "Moneda",
                "status": "Estado",
                "source": "Origen del valor",
                "updated_at": "Actualizada el",
            }
        )
        st.dataframe(
            account_display.loc[
                :,
                [
                    "Cuenta", "Tipo", "Inversiones", "Efectivo", "Total", "Moneda",
                    "Estado", "Origen del valor", "Actualizada el",
                ],
            ],
            width="stretch",
            hide_index=True,
            column_config={
                "Inversiones": st.column_config.NumberColumn(format="%.2f"),
                "Efectivo": st.column_config.NumberColumn(format="%.2f"),
                "Total": st.column_config.NumberColumn(format="%.2f"),
            },
        )
        if total_accounts <= 0:
            st.info(
                "Las cuentas están a cero hasta que introduzcas sus posiciones o importes."
            )
        with st.expander("Actualizar el total provisional de una cuenta"):
            account_names = account_view["account_name"].astype(str).tolist()
            selected_account_name = st.selectbox(
                "Cuenta",
                account_names,
                key=f"{view_key}_portfolio_account_name",
            )
            selected_account = account_view.loc[
                account_view["account_name"] == selected_account_name
            ].iloc[0]
            with st.form(f"{view_key}_portfolio_account_form"):
                account_amount_cols = st.columns(2)
                provisional_investments = account_amount_cols[0].number_input(
                    "Valor de las inversiones",
                    min_value=0.0,
                    value=float(selected_account["investments_value"]),
                    step=100.0,
                    help=(
                        "Para Civislend y Segofactoring, los proyectos registrados debajo "
                        "tienen prioridad sobre este total manual."
                    ),
                )
                provisional_cash = account_amount_cols[1].number_input(
                    "Efectivo disponible",
                    min_value=0.0,
                    value=float(selected_account["cash_balance"]),
                    step=100.0,
                )
                account_currency = st.selectbox(
                    "Moneda",
                    ["EUR", "USD", "GBP", "CHF", "JPY"],
                    index=(
                        ["EUR", "USD", "GBP", "CHF", "JPY"].index(
                            str(selected_account["currency"])
                        )
                        if str(selected_account["currency"])
                        in ["EUR", "USD", "GBP", "CHF", "JPY"]
                        else 0
                    ),
                )
                selected_status = str(selected_account["status"])
                account_status = st.selectbox(
                    "Estado de los datos",
                    PORTFOLIO_ACCOUNT_STATUSES,
                    index=(
                        PORTFOLIO_ACCOUNT_STATUSES.index(selected_status)
                        if selected_status in PORTFOLIO_ACCOUNT_STATUSES
                        else 0
                    ),
                )
                account_notes = st.text_area(
                    "Notas",
                    value=str(selected_account.get("notes") or ""),
                )
                save_account = st.form_submit_button("Actualizar cuenta", type="primary")
            if save_account:
                try:
                    journal.upsert_portfolio_account(
                        account_name=selected_account_name,
                        account_type=str(selected_account["account_type"]),
                        investments_value=float(provisional_investments),
                        cash_balance=float(provisional_cash),
                        currency=account_currency,
                        status=account_status,
                        notes=account_notes,
                    )
                except (ValueError, JournalStorageError) as exc:
                    st.error(str(exc))
                else:
                    st.success(f"{selected_account_name} actualizada.")
                    st.rerun()
    else:
        st.info("Todavía no hay cuentas agregadas para mostrar.")

    if not portfolio_snapshots.empty or not positions_dashboard.empty:
        snapshot_view = portfolio_snapshots.copy()
        if snapshot_view.empty:
            latest_positions = pd.DataFrame()
            latest_date = pd.Timestamp(date.today())
        else:
            latest_positions, latest_summary = latest_portfolio_snapshot(snapshot_view)
            assert latest_summary is not None
            latest_date = pd.Timestamp(latest_summary.snapshot_date)
        latest_positions = reconcile_current_portfolio(
            latest_positions,
            operations,
            positions_dashboard,
        )
        for column in [
            "value_eur", "cost_estimate_eur", "gain_loss_eur", "return_pct"
        ]:
            latest_positions[column] = pd.to_numeric(
                latest_positions[column], errors="coerce"
            )
        latest_value = float(latest_positions["value_eur"].sum())
        latest_cost = float(latest_positions["cost_estimate_eur"].sum())
        latest_pnl = float(latest_positions["gain_loss_eur"].sum())
        latest_prices, price_dates = recent_market_prices(prepared)
        market_positions, market_refresh = refresh_portfolio_snapshot_prices(
            latest_positions,
            latest_prices,
            fx_snapshot.rates_per_eur,
            price_dates=price_dates,
        )
        market_value = float(
            pd.to_numeric(market_positions["value_eur"], errors="coerce")
            .fillna(0.0)
            .sum()
        )
        market_pnl = float(
            pd.to_numeric(market_positions["gain_loss_eur"], errors="coerce")
            .fillna(0.0)
            .sum()
        )
        valuation_difference = market_value - latest_value
        st.subheader("Fotografía de posiciones")
        if snapshot_view.empty:
            st.caption(
                "Vista actual calculada desde el diario de compras y ventas. "
                "Guarda una fotografía si también quieres construir un histórico."
            )
        else:
            st.caption(
                f"Base guardada: {latest_date:%d/%m/%Y}. Vista actual reconciliada: "
                "si una empresa tiene compras o ventas en el diario, su cantidad y coste "
                "proceden del diario. El histórico original se conserva."
            )
        st.caption(
            "Las cifras declaradas son las que copiaste del bróker. La estimación de "
            "mercado usa el último cierre disponible, cantidades guardadas y cambio BCE; "
            "no sustituye el extracto del bróker."
        )
        snapshot_cols = st.columns(4)
        snapshot_cols[0].metric("Valor declarado", f"{latest_value:,.2f} €")
        snapshot_cols[1].metric("Coste estimado", f"{latest_cost:,.2f} €")
        snapshot_cols[2].metric("Resultado según foto", f"{latest_pnl:+,.2f} €")
        snapshot_cols[3].metric("Líneas de cartera", len(latest_positions))
        market_cols = st.columns(4)
        market_cols[0].metric(
            "Estimación de mercado",
            f"{market_value:,.2f} €",
            delta=f"{valuation_difference:+,.2f} € vs foto",
        )
        market_cols[1].metric("Resultado con mercado", f"{market_pnl:+,.2f} €")
        market_cols[2].metric(
            "Actualizadas con cotización",
            f"{market_refresh.market_priced_count}/{len(latest_positions)}",
        )
        market_cols[3].metric(
            "Fecha de mercado",
            market_refresh.market_as_of or "Sin cierres nuevos",
        )
        if market_refresh.manual_count or market_refresh.pending_count:
            st.info(
                f"{market_refresh.manual_count} líneas conservan el valor del bróker y "
                f"{market_refresh.pending_count} no tienen precio disponible. Para que una "
                "posición se recalcule hacen falta ticker y cantidad exacta."
            )

        platform_reconciliation = portfolio_platform_reconciliation(
            latest_positions,
            market_positions,
        ).rename(
            columns={
                "platform": "Plataforma",
                "declared_value_eur": "Valor declarado",
                "declared_gain_loss_eur": "Resultado foto",
                "market_value_eur": "Estimación mercado",
                "market_gain_loss_eur": "Resultado mercado",
                "difference_eur": "Diferencia",
                "market_priced_count": "Con cotización",
                "line_count": "Líneas",
            }
        )
        st.markdown("#### Cuadre por plataforma")
        st.dataframe(
            platform_reconciliation,
            width="stretch",
            hide_index=True,
            column_config={
                "Valor declarado": st.column_config.NumberColumn(format="%.2f €"),
                "Resultado foto": st.column_config.NumberColumn(format="%+.2f €"),
                "Estimación mercado": st.column_config.NumberColumn(format="%.2f €"),
                "Resultado mercado": st.column_config.NumberColumn(format="%+.2f €"),
                "Diferencia": st.column_config.NumberColumn(format="%+.2f €"),
            },
        )
        chart_cols = st.columns(2)
        with chart_cols[0]:
            st.plotly_chart(
                portfolio_snapshot_allocation_chart(market_positions),
                width="stretch",
                config=PLOTLY_CONFIG,
            )
        with chart_cols[1]:
            if snapshot_view.empty:
                st.info(
                    "El histórico empezará cuando guardes una fotografía de cartera."
                )
            else:
                st.plotly_chart(
                    portfolio_snapshot_history_chart(snapshot_view),
                    width="stretch",
                    config=PLOTLY_CONFIG,
                )

        comparison = compare_portfolio_valuations(
            latest_positions,
            market_positions,
        )
        snapshot_display = latest_positions.reset_index(drop=True).copy()
        snapshot_display["market_value_eur"] = comparison["market_value_eur"]
        snapshot_display["market_difference_eur"] = comparison["difference_eur"]
        snapshot_display["market_gain_loss_eur"] = comparison["market_gain_loss_eur"]
        snapshot_display["valuation_status"] = comparison["valuation_status"]
        snapshot_display = snapshot_display.rename(
            columns={
                "platform": "Plataforma",
                "asset_name": "Activo",
                "analysis_ticker": "Ticker para analizar",
                "asset_type": "Tipo",
                "portfolio_block": "Bloque",
                "quantity": "Cantidad",
                "currency": "Moneda",
                "value_eur": "Valor declarado €",
                "market_value_eur": "Estimación mercado €",
                "market_difference_eur": "Diferencia €",
                "return_pct": "Rentabilidad foto %",
                "cost_estimate_eur": "Coste estimado €",
                "gain_loss_eur": "Resultado foto €",
                "market_gain_loss_eur": "Resultado mercado €",
                "valuation_status": "Origen valoración",
                "comments": "Comentarios",
            }
        )
        st.caption("Pulsa una fila con ticker reconocido para abrir su análisis.")
        render_ticker_dataframe(
            snapshot_display.loc[
                :,
                [
                    "Plataforma", "Activo", "Ticker para analizar", "Tipo", "Bloque",
                    "Cantidad", "Moneda", "Valor declarado €", "Estimación mercado €",
                    "Diferencia €", "Coste estimado €", "Resultado foto €",
                    "Resultado mercado €", "Rentabilidad foto %", "Origen valoración",
                    "Comentarios",
                ],
            ],
            key=f"{view_key}_portfolio_snapshot_positions",
            ticker_column="Ticker para analizar",
            column_config={
                "Cantidad": st.column_config.NumberColumn(format="%.4f"),
                "Valor declarado €": st.column_config.NumberColumn(format="%.2f €"),
                "Estimación mercado €": st.column_config.NumberColumn(format="%.2f €"),
                "Diferencia €": st.column_config.NumberColumn(format="%+.2f €"),
                "Coste estimado €": st.column_config.NumberColumn(format="%.2f €"),
                "Resultado foto €": st.column_config.NumberColumn(format="%+.2f €"),
                "Resultado mercado €": st.column_config.NumberColumn(format="%+.2f €"),
                "Rentabilidad foto %": st.column_config.NumberColumn(format="%+.2f%%"),
            },
        )
        analyzable = latest_positions.loc[
            latest_positions["analysis_ticker"].fillna("").astype(str).str.strip() != ""
        ]
        if not analyzable.empty:
            analysis_options = {
                f"{row.analysis_ticker} · {row.asset_name} · {row.platform}": str(
                    row.analysis_ticker
                )
                for row in analyzable.itertuples(index=False)
            }
            analysis_cols = st.columns([3, 1])
            selected_snapshot_position = analysis_cols[0].selectbox(
                "Abrir una posición en el análisis",
                list(analysis_options),
                key=f"{view_key}_snapshot_analysis_position",
            )
            analysis_cols[1].button(
                "Analizar posición",
                type="primary",
                key=f"{view_key}_open_snapshot_analysis",
                on_click=_open_ticker_analysis,
                args=(analysis_options[selected_snapshot_position],),
            )

    if not include_alternative_investments:
        return investments, accounts

    st.divider()
    st.subheader("Proyectos de Civislend y Segofactoring")
    st.caption(
        "Estas inversiones no cotizan en bolsa. Su valor no se descarga: debes "
        "actualizarlo según los datos de cada plataforma."
    )
    with st.expander("Importar o actualizar el Excel de Segofactoring"):
        st.caption(
            "Puedes volver a subir el resumen cuando cambie. La app actualiza las "
            "operaciones ya importadas, conserva participaciones repetidas y no borra "
            "proyectos añadidos manualmente."
        )
        segofactoring_file = st.file_uploader(
            "Resumen de operaciones (.xlsx)",
            type=["xlsx"],
            key=f"{view_key}_segofactoring_excel",
        )
        if segofactoring_file is not None:
            try:
                segofactoring_rows = parse_segofactoring_excel(
                    segofactoring_file.getvalue()
                )
            except (ValueError, ImportError) as exc:
                st.error(str(exc))
            else:
                active_rows = segofactoring_rows.loc[
                    segofactoring_rows["status"] != "Finalizada"
                ]
                completed_rows = segofactoring_rows.loc[
                    segofactoring_rows["status"] == "Finalizada"
                ]
                identity_columns = [
                    "project_name", "start_date", "maturity_date", "invested_amount"
                ]
                duplicate_groups = int(
                    (
                        segofactoring_rows.groupby(identity_columns, dropna=False).size()
                        > 1
                    ).sum()
                )
                import_cols = st.columns(4)
                import_cols[0].metric("Operaciones", len(segofactoring_rows))
                import_cols[1].metric(
                    "Capital pendiente",
                    f"{active_rows['current_value'].sum():,.2f} €",
                )
                import_cols[2].metric("Ya cobradas", len(completed_rows))
                import_cols[3].metric(
                    "Ganancia neta registrada",
                    f"{segofactoring_rows['net_profit'].sum():,.2f} €",
                )
                if duplicate_groups:
                    st.info(
                        f"Hay {duplicate_groups} referencias repetidas. Se conservarán "
                        "como participaciones independientes, igual que en el Excel."
                    )
                st.dataframe(
                    segofactoring_rows.rename(
                        columns={
                            "project_name": "Operación",
                            "source_status": "Estado original",
                            "start_date": "Inversión",
                            "maturity_date": "Vencimiento",
                            "invested_amount": "Invertido €",
                            "net_profit": "Ganancia neta €",
                        }
                    ).loc[
                        :,
                        [
                            "Operación", "Estado original", "Inversión", "Vencimiento",
                            "Invertido €", "Ganancia neta €",
                        ],
                    ],
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "Invertido €": st.column_config.NumberColumn(format="%.2f €"),
                        "Ganancia neta €": st.column_config.NumberColumn(format="%+.2f €"),
                    },
                )
                file_is_current = st.checkbox(
                    "Este archivo está actualizado a hoy",
                    value=False,
                    key=f"{view_key}_segofactoring_current",
                    help=(
                        "Déjalo desmarcado para un piloto antiguo. La cuenta seguirá "
                        "indicando que necesita revisión."
                    ),
                )
                if st.button(
                    "Importar o actualizar estas operaciones",
                    type="primary",
                    key=f"{view_key}_import_segofactoring",
                ):
                    try:
                        import_result = import_segofactoring_rows(
                            journal,
                            segofactoring_rows,
                            recorded_by=actor_username,
                        )
                        existing_sego = (
                            accounts.loc[accounts["account_name"] == "Segofactoring"]
                            if not accounts.empty and "account_name" in accounts.columns
                            else pd.DataFrame()
                        )
                        cash_balance = (
                            float(existing_sego.iloc[0]["cash_balance"])
                            if not existing_sego.empty
                            else 0.0
                        )
                        journal.upsert_portfolio_account(
                            account_name="Segofactoring",
                            account_type="Inversión alternativa",
                            investments_value=float(active_rows["current_value"].sum()),
                            cash_balance=cash_balance,
                            currency="EUR",
                            status=(
                                "Actualizada"
                                if file_is_current
                                else "Pendiente de actualizar"
                            ),
                            notes=(
                                f"Excel importado: {len(segofactoring_rows)} operaciones; "
                                f"{len(active_rows)} pendientes y {len(completed_rows)} cobradas."
                            ),
                        )
                    except (ValueError, JournalStorageError) as exc:
                        st.error(str(exc))
                    else:
                        st.success(
                            f"Importación terminada: {import_result.created} nuevas y "
                            f"{import_result.updated} actualizadas."
                        )
                        st.rerun()
    if investments.empty:
        st.info("Todavía no has registrado proyectos de estas plataformas.")
    else:
        open_investments = investments.loc[investments["status"] != "Finalizada"].copy()
        invested = float(
            pd.to_numeric(open_investments["invested_amount"], errors="coerce").sum()
        )
        current = float(
            pd.to_numeric(open_investments["current_value"], errors="coerce").sum()
        )
        active = int(open_investments["status"].isin(["Activa", "Retrasada"]).sum())
        completed = int((investments["status"] == "Finalizada").sum())
        expected_values = pd.to_numeric(
            open_investments["expected_return_pct"], errors="coerce"
        )
        forecast_mask = expected_values.notna() & (expected_values != 0)
        forecast_investments = open_investments.loc[forecast_mask]
        forecast_invested = float(
            pd.to_numeric(
                forecast_investments["invested_amount"], errors="coerce"
            ).sum()
        )
        weighted_return = (
            float(
                (
                    pd.to_numeric(
                        forecast_investments["invested_amount"], errors="coerce"
                    )
                    * pd.to_numeric(
                        forecast_investments["expected_return_pct"], errors="coerce"
                    )
                ).sum()
                / forecast_invested
            )
            if forecast_invested > 0
            else None
        )
        metric_cols = st.columns(4)
        metric_cols[0].metric("Capital abierto", f"{invested:,.2f} €")
        metric_cols[1].metric("Valor pendiente actual", f"{current:,.2f} €")
        metric_cols[2].metric("Diferencia abierta", f"{current - invested:+,.2f} €")
        metric_cols[3].metric(
            "Rentabilidad esperada media",
            f"{weighted_return:.2f}%" if weighted_return is not None else "N/D",
            help=(
                "Media ponderada sólo cuando el proyecto aporta una previsión. "
                "El resumen de Segofactoring no incluye ese dato."
            ),
        )
        st.caption(
            f"{active} proyectos activos o retrasados y {completed} finalizados. "
            "Los finalizados siguen en el histórico, pero no se cuentan como capital abierto."
        )
        st.plotly_chart(
            private_investments_chart(investments),
            width="stretch",
            config=PLOTLY_CONFIG,
        )
        display = investments.rename(
            columns={
                "id": "ID",
                "platform": "Plataforma",
                "project_name": "Proyecto",
                "invested_amount": "Invertido €",
                "current_value": "Valor actual €",
                "expected_return_pct": "Rentabilidad esperada %",
                "start_date": "Inicio",
                "maturity_date": "Vencimiento",
                "status": "Estado",
                "notes": "Notas",
            }
        )
        st.dataframe(
            display.loc[
                :,
                [
                    "ID", "Plataforma", "Proyecto", "Invertido €", "Valor actual €",
                    "Rentabilidad esperada %", "Inicio", "Vencimiento", "Estado", "Notas",
                ],
            ],
            width="stretch",
            hide_index=True,
            column_config={
                "Invertido €": st.column_config.NumberColumn(format="%.2f €"),
                "Valor actual €": st.column_config.NumberColumn(format="%.2f €"),
                "Rentabilidad esperada %": st.column_config.NumberColumn(format="%.2f%%"),
            },
        )

    add_tab, update_tab = st.tabs(["Añadir proyecto", "Actualizar o eliminar"])
    with add_tab:
        with st.form(f"{view_key}_private_investment_form", clear_on_submit=True):
            platform = st.selectbox("Plataforma", PRIVATE_INVESTMENT_PLATFORMS)
            project_name = st.text_input(
                "Proyecto o referencia",
                placeholder="Ej.: Préstamo promoción Madrid 2026",
            )
            amount_cols = st.columns(3)
            invested_amount = amount_cols[0].number_input(
                "Importe invertido (€)", min_value=0.01, value=1_000.0, step=100.0
            )
            current_value = amount_cols[1].number_input(
                "Valor actual (€)",
                min_value=0.0,
                value=1_000.0,
                step=100.0,
                help="Introduce el capital pendiente más intereses ya cobrados, según tu criterio.",
            )
            expected_return = amount_cols[2].number_input(
                "Rentabilidad esperada (%)",
                min_value=-100.0,
                max_value=1_000.0,
                value=8.0,
                step=0.25,
            )
            date_cols = st.columns(2)
            start_date = date_cols[0].date_input("Fecha de inversión", value=date.today())
            maturity_date = date_cols[1].date_input(
                "Vencimiento previsto", value=date.today() + timedelta(days=365)
            )
            status = st.selectbox("Estado", PRIVATE_INVESTMENT_STATUSES)
            notes = st.text_area("Notas y riesgos")
            submitted = st.form_submit_button("Guardar proyecto", type="primary")
        if submitted:
            try:
                journal.add_private_investment(
                    platform=platform,
                    project_name=project_name,
                    invested_amount=float(invested_amount),
                    current_value=float(current_value),
                    expected_return_pct=float(expected_return),
                    start_date=start_date,
                    maturity_date=maturity_date,
                    status=status,
                    notes=notes,
                    recorded_by=actor_username,
                )
            except (ValueError, JournalStorageError) as exc:
                st.error(str(exc))
            else:
                st.success("Proyecto guardado.")
                st.rerun()

    with update_tab:
        if investments.empty:
            st.caption("Añade un proyecto para poder actualizarlo.")
        else:
            labels = {
                int(row.id): f"{row.platform} · {row.project_name}"
                for row in investments.itertuples(index=False)
            }
            selected_id = st.selectbox(
                "Proyecto",
                list(labels),
                format_func=lambda value: labels[int(value)],
                key=f"{view_key}_private_investment_id",
            )
            selected = investments.loc[investments["id"] == selected_id].iloc[0]
            with st.form(f"{view_key}_update_private_investment"):
                updated_value = st.number_input(
                    "Valor actual (€)",
                    min_value=0.0,
                    value=float(selected["current_value"]),
                    step=50.0,
                )
                updated_status = st.selectbox(
                    "Estado",
                    PRIVATE_INVESTMENT_STATUSES,
                    index=PRIVATE_INVESTMENT_STATUSES.index(str(selected["status"])),
                )
                updated_notes = st.text_area("Notas", value=str(selected["notes"] or ""))
                update_submitted = st.form_submit_button("Actualizar", type="primary")
            if update_submitted:
                try:
                    journal.update_private_investment(
                        int(selected_id),
                        current_value=float(updated_value),
                        status=updated_status,
                        notes=updated_notes,
                    )
                except (ValueError, JournalStorageError) as exc:
                    st.error(str(exc))
                else:
                    st.success("Proyecto actualizado.")
                    st.rerun()
            if st.button(
                "Eliminar proyecto seleccionado",
                key=f"{view_key}_delete_private_investment",
            ):
                journal.delete_private_investment(int(selected_id))
                st.rerun()
    return investments, accounts


def render_portfolio_evolution(
    *,
    operations: pd.DataFrame,
    positions_dashboard: pd.DataFrame,
    prepared: dict[str, pd.DataFrame],
    fx_snapshot: FxSnapshot,
    private_investments: pd.DataFrame,
    portfolio_accounts: pd.DataFrame,
    view_key: str,
) -> None:
    """Muestra evolución diaria/anual y prepara un Excel completo."""

    st.subheader("Evolución y resumen por años")
    st.caption(
        "Las compras añaden capital y las ventas lo retiran. Así puedes ver por separado "
        "el dinero aportado, el valor de lo que mantienes y el resultado acumulado."
    )
    if operations.empty:
        st.info("Registra al menos una compra para crear el seguimiento histórico.")
        return
    result = build_portfolio_history(
        operations,
        prepared,
        fx_snapshot.rates_per_eur,
    )
    if result.missing_tickers:
        st.warning(
            "Para completar la gráfica faltan precios de: "
            + ", ".join(result.missing_tickers)
            + ". Añádelas al radar desde Analizar y actualiza los datos."
        )
    if result.missing_currencies:
        st.warning(
            "No se pudieron convertir a euros estas monedas: "
            + ", ".join(result.missing_currencies)
            + "."
        )
    if result.incomplete_operations:
        st.warning(
            "Hay ventas sin compras suficientes registradas. El resultado agregado "
            "queda pendiente: recibir dinero por una venta no equivale a ganarlo."
        )
    if not result.daily.empty:
        st.plotly_chart(
            portfolio_evolution_chart(result.daily),
            width="stretch",
            config=PLOTLY_CONFIG,
        )
    if not result.annual.empty:
        st.plotly_chart(
            annual_portfolio_chart(result.annual),
            width="stretch",
            config=PLOTLY_CONFIG,
        )
        st.dataframe(
            result.annual,
            width="stretch",
            hide_index=True,
            column_config={
                "Compras EUR": st.column_config.NumberColumn(format="%.2f €"),
                "Ventas EUR": st.column_config.NumberColumn(format="%.2f €"),
                "Aportación neta EUR": st.column_config.NumberColumn(format="%+.2f €"),
                "Comisiones EUR": st.column_config.NumberColumn(format="%.2f €"),
                "Resultado realizado EUR": st.column_config.NumberColumn(format="%+.2f €"),
                "Valor al cierre EUR": st.column_config.NumberColumn(format="%.2f €"),
                "Resultado acumulado EUR": st.column_config.NumberColumn(format="%+.2f €"),
                "Resultado del año EUR": st.column_config.NumberColumn(format="%+.2f €"),
                "Resultado acumulado %": st.column_config.NumberColumn(
                    "Resultado / compras acumuladas", format="%+.2f%%"
                ),
            },
        )
    st.caption(
        "Estimación: compras y ventas usan la liquidación registrada cuando existe; "
        "los valores históricos sin FX fechado usan el cambio actual. El resultado "
        "del año se expresa en euros. El ratio sobre compras acumuladas no es la "
        "rentabilidad anual de la cuenta ni incluye aportaciones y retiradas externas."
    )
    try:
        workbook = build_portfolio_excel(
            operations=operation_history_for_display(operations),
            positions=positions_dashboard,
            annual=result.annual,
            daily=result.daily,
            private_investments=private_investments,
            portfolio_accounts=portfolio_accounts,
        )
    except (ImportError, ModuleNotFoundError) as exc:
        st.error(f"No se pudo preparar Excel: {exc}")
    else:
        st.download_button(
            "Descargar cartera completa en Excel",
            workbook,
            file_name=f"cartera_{view_key}_{date.today().isoformat()}.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            key=f"{view_key}_download_excel",
            type="primary",
        )


def render_journal(
    prepared: dict[str, pd.DataFrame],
    fundamental_results: dict[str, FundamentalResult],
    opportunity_results: dict[str, OpportunityResult],
    strategy: StrategyConfig,
    fx_snapshot: FxSnapshot,
    journal: object,
    *,
    view_key: str,
    title: str,
    description: str,
    actor_username: str,
    shared: bool = False,
    can_delete_all: bool = False,
) -> None:
    header_a, header_b = st.columns([1.7, 1])
    header_a.subheader(title)
    header_a.caption(description)
    header_b.button(
        "Estimar con mercado",
        icon=":material/refresh:",
        width="stretch",
        key=f"{view_key}_refresh_portfolio_prices",
        on_click=_request_portfolio_market_refresh,
    )
    market_dates = [
        pd.Timestamp(frame.index[-1]).date().isoformat()
        for frame in prepared.values()
        if not frame.empty
    ]
    st.caption(
        f"Precios hasta {max(market_dates) if market_dates else 'pendientes'} · "
        f"Almacenamiento: {getattr(journal, 'backend_name', 'diario')}"
    )
    st.caption(
        "La estimación usa últimos cierres y cambio BCE. No sustituye el saldo del "
        "bróker ni puede cuadrar exactamente si faltan cantidades precisas."
    )
    flash_key = f"_{view_key}_journal_flash"
    flash_message = st.session_state.pop(flash_key, None)
    if flash_message:
        st.success(str(flash_message))
    form_error = st.session_state.pop(f"{flash_key}_error", None)
    if form_error:
        st.error(str(form_error))
    fixed_fee = st.number_input(
        "Comisión fija por cada compra o venta",
        min_value=0.0,
        value=1.0,
        step=0.5,
        format="%.2f",
        help=(
            "Se interpreta en euros. Cuando hay tipos del BCE, la app lo convierte "
            "a la moneda de la acción."
        ),
        key=f"{view_key}_fixed_fee",
    )
    current_portfolio_enabled = not shared
    alternative_investments_enabled = (
        current_portfolio_enabled and actor_username.strip().lower() == "ddriu"
    )
    tab_labels = [
        "Posiciones analizadas",
        "Resultado real aproximado",
        "Comprar / vender",
        "Evolución por años",
        "Comparar un cambio",
        "Historial",
    ]
    if current_portfolio_enabled:
        tab_labels.append("Mi cartera actual")
    selected_section = render_subnavigation(
        "Contenido de cartera", tab_labels, key=f"{view_key}_journal_navigation"
    )
    if selected_section == "Comprar / vender":
        render_operation_form(
            journal,
            form_key=f"{view_key}_operation_form",
            fixed_fee=float(fixed_fee),
            owner_label="la cartera del grupo" if shared else None,
            flash_key=flash_key,
            recorded_by=actor_username,
            notes_label="Motivo o acuerdo del grupo" if shared else "Notas",
        )
        return

    operations = journal.list_operations()
    if selected_section == "Resultado real aproximado":
        latest_prices, _ = recent_market_prices(_valuation_market_data(prepared))
        render_approximate_returns(
            operations,
            latest_prices,
            fx_snapshot,
            view_key=view_key,
            default_sell_fee_eur=float(fixed_fee),
        )
        render_historical_closure_form(
            journal,
            fx_snapshot,
            view_key=view_key,
            recorded_by=actor_username,
        )
        return

    if selected_section == "Historial":
        st.subheader("Histórico")
        if operations.empty:
            st.info("El diario todavía está vacío.")
        else:
            if shared:
                contributors = sorted(
                    value
                    for value in operations["recorded_by"].fillna("").astype(str).unique()
                    if value
                )
                if contributors:
                    st.caption(
                        "Movimientos registrados por: " + ", ".join(contributors) + "."
                    )
            st.dataframe(
                operation_history_for_display(operations),
                width="stretch",
                hide_index=True,
            )
            st.download_button(
                "Exportar diario a CSV",
                operations.to_csv(index=False).encode("utf-8"),
                file_name=f"diario_{view_key}.csv",
                mime="text/csv",
                key=f"{view_key}_download_history",
            )
            deletable = operations
            if shared and not can_delete_all:
                recorded_by = operations["recorded_by"].fillna("").astype(str).str.lower()
                deletable = operations.loc[recorded_by == actor_username.lower()]
            if deletable.empty:
                if shared:
                    st.caption(
                        "Puedes eliminar únicamente los movimientos que registraste tú."
                    )
            else:
                delete_pending_key = f"_{view_key}_pending_operation_delete"
                pending_operation_id = st.session_state.get(delete_pending_key)
                if pending_operation_id is not None:
                    pending_rows = deletable.loc[
                        pd.to_numeric(deletable["id"], errors="coerce")
                        == int(pending_operation_id)
                    ]
                    if pending_rows.empty:
                        st.session_state.pop(delete_pending_key, None)
                    else:
                        pending_row = pending_rows.iloc[0]
                        with st.container(border=True):
                            st.warning(
                                "¿Eliminar la operación "
                                f"{pending_row.get('side', '')} de "
                                f"{pending_row.get('ticker', '')} del "
                                f"{str(pending_row.get('executed_at', ''))[:10]}? "
                                "La cartera se recalculará."
                            )
                            confirm_col, cancel_col = st.columns(2)
                            if confirm_col.button(
                                "Sí, eliminar",
                                type="primary",
                                width="stretch",
                                key=f"{view_key}_confirm_delete_operation",
                            ):
                                journal.delete_operation(int(pending_operation_id))
                                st.session_state.pop(delete_pending_key, None)
                                st.session_state[flash_key] = (
                                    "Operación eliminada; la cartera se ha recalculado."
                                )
                                st.rerun()
                            if cancel_col.button(
                                "Cancelar",
                                width="stretch",
                                key=f"{view_key}_cancel_delete_operation",
                            ):
                                st.session_state.pop(delete_pending_key, None)
                                st.rerun()
                operation_labels = {
                    int(row.id): (
                        f"{row.id} · {row.side} {row.ticker} · "
                        f"{str(row.executed_at)[:10]} · {float(row.quantity):g} uds."
                    )
                    for row in deletable.itertuples(index=False)
                }
                operation_id = st.selectbox(
                    "Operación que quieres eliminar",
                    list(operation_labels),
                    format_func=lambda value: operation_labels[int(value)],
                    key=f"{view_key}_delete_operation_id",
                )
                if st.button(
                    "Revisar antes de eliminar",
                    key=f"{view_key}_delete_operation",
                ):
                    st.session_state[delete_pending_key] = int(operation_id)
                    st.rerun()
        return

    positions = journal.open_positions()
    latest_prices, _ = recent_market_prices(_valuation_market_data(prepared))
    positions_dashboard, portfolio_kpis = build_position_dashboard(
        operations,
        positions,
        latest_prices,
        fx_snapshot.rates_per_eur,
        sell_fee_eur=float(fixed_fee),
    )
    if selected_section == "Mi cartera actual" and current_portfolio_enabled:
        render_private_investments(
            journal,
            actor_username=actor_username,
            view_key=view_key,
            operations=operations,
            positions_dashboard=positions_dashboard,
            prepared=prepared,
            fx_snapshot=fx_snapshot,
            include_alternative_investments=alternative_investments_enabled,
        )
        return

    if selected_section == "Evolución por años":
        private_investments = pd.DataFrame()
        portfolio_accounts = pd.DataFrame()
        if alternative_investments_enabled:
            try:
                private_investments = journal.list_private_investments()
            except (JournalStorageError, AttributeError):
                st.error(
                    "La tabla de inversiones privadas todavía no existe en Supabase. "
                    "Ejecuta `supabase/migration_private_investments.sql` en SQL Editor."
                )
        if current_portfolio_enabled:
            try:
                portfolio_accounts = journal.list_portfolio_accounts()
            except (JournalStorageError, AttributeError):
                st.error(
                    "La tabla de cuentas todavía no existe en Supabase. "
                    "Ejecuta `supabase/migration_portfolio_accounts.sql` en SQL Editor."
                )
        render_portfolio_evolution(
            operations=operations,
            positions_dashboard=positions_dashboard,
            prepared=prepared,
            fx_snapshot=fx_snapshot,
            private_investments=private_investments,
            portfolio_accounts=portfolio_accounts,
            view_key=view_key,
        )
        return
    analysis_rows: list[dict[str, object]] = []
    details: dict[str, dict[str, object]] = {}
    dashboard_by_position = {
        (
            str(row.ticker),
            str(row.currency),
            str(getattr(row, "account_name", "") or ""),
        ): row
        for row in positions_dashboard.itertuples(index=False)
    }
    for position in positions.itertuples(index=False):
        ticker = str(position.ticker)
        analysis_ticker = resolve_analysis_ticker(ticker)
        account_name = str(getattr(position, "account_name", "") or "")
        account_label = account_name or "Sin especificar"
        key = f"{ticker} · {account_label} · {position.currency}"
        dashboard_row = dashboard_by_position.get(
            (ticker, str(position.currency), account_name)
        )
        if analysis_ticker not in prepared:
            analysis_rows.append(
                {
                    "Ticker": ticker,
                    "Cuenta": account_label,
                    "Moneda": position.currency,
                    "Cantidad": position.quantity,
                    "Coste medio": position.average_cost,
                    "Coste EUR": (
                        getattr(dashboard_row, "cost_basis_eur", float("nan"))
                        if dashboard_row is not None
                        else float("nan")
                    ),
                    "Lectura": "Faltan precios",
                }
            )
            continue
        frame = prepared[analysis_ticker]
        latest_price = float(frame["close"].iloc[-1])
        signal = evaluate_latest_signal(
            frame,
            strategy,
            ticker=analysis_ticker,
            entry_price=float(position.average_cost),
        )
        fundamentals = fundamental_results[analysis_ticker]
        opportunity = opportunity_results[analysis_ticker]
        quote_currency = fundamentals.currency
        comparable = quote_currency is None or quote_currency == position.currency
        try:
            sell_fee_in_position_currency = convert_currency(
                float(fixed_fee),
                "EUR",
                str(position.currency),
                fx_snapshot.rates_per_eur,
            )
        except ValueError:
            sell_fee_in_position_currency = float(fixed_fee)
        valuation = value_holding(
            quantity=float(position.quantity),
            average_cost=float(position.average_cost),
            cost_basis=float(position.cost_basis),
            current_price=latest_price,
            sell_fee=sell_fee_in_position_currency,
        )
        analysis_rows.append(
            {
                "Ticker": ticker,
                "Cuenta": account_label,
                "Moneda": position.currency,
                "Cantidad": float(position.quantity),
                "Coste medio": float(position.average_cost),
                "Precio actual": latest_price,
                "Beneficio neto EUR": (
                    getattr(dashboard_row, "net_pnl_eur", float("nan"))
                    if dashboard_row is not None and comparable
                    else float("nan")
                ),
                "Rentabilidad neta": (
                    getattr(dashboard_row, "net_return_pct", float("nan"))
                    if dashboard_row is not None and comparable
                    else float("nan")
                ),
                "Beneficio ya realizado": float(position.realized_pnl),
                "Comisiones pagadas": float(position.paid_fees),
                "Calidad negocio": (
                    float(fundamentals.score)
                    if fundamentals.score is not None
                    else float("nan")
                ),
                "Momento técnico": signal.score,
                "Atractivo global": opportunity.score,
                "Lectura": signal.position_label,
                "Origen del coste": (
                    getattr(dashboard_row, "cost_basis_source", "")
                    if dashboard_row is not None
                    else ""
                ),
            }
        )
        details[key] = {
            "position": position,
            "signal": signal,
            "fundamentals": fundamentals,
            "opportunity": opportunity,
            "frame": frame,
            "price": latest_price,
            "valuation": valuation,
            "comparable": comparable,
            "sell_fee": sell_fee_in_position_currency,
        }

    if selected_section == "Posiciones analizadas":
        if positions.empty:
            st.info("Registra una compra para empezar a analizar tu cartera.")
        else:
            portfolio_cols = st.columns(5)
            portfolio_cols[0].metric(
                "Capital pendiente",
                f"{portfolio_kpis.invested_eur:,.2f} EUR",
                help="Coste de las posiciones abiertas, incluidas las compras y sus comisiones.",
            )
            portfolio_cols[1].metric(
                "Valor neto actual",
                (
                    f"{portfolio_kpis.current_net_value_eur:,.2f} EUR"
                    if portfolio_kpis.priced_positions_count
                    else "N/D"
                ),
                help="Valor de las posiciones con precio disponible, descontando una comisión de salida.",
            )
            portfolio_cols[2].metric(
                "Resultado latente",
                (
                    f"{portfolio_kpis.unrealized_pnl_eur:+,.2f} EUR"
                    if portfolio_kpis.coverage_complete
                    else "N/D"
                ),
                delta=(
                    f"{portfolio_kpis.unrealized_return_pct:+.2f}%"
                    if portfolio_kpis.coverage_complete
                    else None
                ),
                help="Beneficio o pérdida si se cerrasen ahora las posiciones valoradas.",
            )
            portfolio_cols[3].metric(
                "Resultado realizado",
                f"{portfolio_kpis.realized_pnl_eur:+,.2f} EUR",
                help="Resultado acumulado de las ventas registradas.",
            )
            portfolio_cols[4].metric(
                "Comisiones pagadas",
                f"{portfolio_kpis.fees_eur:,.2f} EUR",
            )
            st.caption(
                f"{portfolio_kpis.priced_positions_count} de "
                f"{portfolio_kpis.open_positions_count} posiciones tienen precio actualizado. "
                "Los totales convierten monedas con el último tipo del BCE disponible."
            )
            if analysis_rows:
                st.caption("Pulsa una posición para abrir su análisis completo.")
                render_ticker_dataframe(
                    pd.DataFrame(analysis_rows),
                    key=f"{view_key}_open_positions_analysis",
                    column_config={
                        "Coste medio": st.column_config.NumberColumn(format="%.2f"),
                        "Precio actual": st.column_config.NumberColumn(format="%.2f"),
                        "Coste EUR": st.column_config.NumberColumn(format="%.2f"),
                        "Beneficio neto EUR": st.column_config.NumberColumn(format="%+.2f"),
                        "Rentabilidad neta": st.column_config.NumberColumn(format="%+.2f%%"),
                        "Beneficio ya realizado": st.column_config.NumberColumn(format="%+.2f"),
                        "Comisiones pagadas": st.column_config.NumberColumn(format="%.2f"),
                        "Calidad negocio": st.column_config.ProgressColumn(
                            min_value=0, max_value=100, format="%d"
                        ),
                        "Momento técnico": st.column_config.ProgressColumn(
                            min_value=0, max_value=100, format="%d"
                        ),
                        "Atractivo global": st.column_config.ProgressColumn(
                            min_value=0, max_value=100, format="%d"
                        ),
                    },
                )
            missing = [
                str(row.ticker)
                for row in positions.itertuples(index=False)
                if resolve_analysis_ticker(str(row.ticker)) not in prepared
            ]
            if missing:
                st.warning(
                    "Faltan precios para: "
                    + ", ".join(missing)
                    + ". Abre «Analizar» y pulsa «Actualizar análisis»; las posiciones "
                    "guardadas se incluyen automáticamente."
                )
            if details:
                selected_position = st.selectbox(
                    "Ver diagnóstico de una posición",
                    list(details),
                    key=f"{view_key}_holding_detail",
                )
                detail = details[selected_position]
                position = detail["position"]
                signal = detail["signal"]
                valuation = detail["valuation"]
                decision_text = {
                    "Mantener": "La tendencia no activa una salida. Mantener bajo vigilancia.",
                    "Reducir": "La tendencia se debilita. Conviene revisar o reducir el riesgo.",
                    "Vender": "La tendencia o el stop están dañados. Salida a estudiar.",
                }.get(signal.position_label, "Revisar la posición.")
                if signal.position_label == "Mantener":
                    st.success(f"**{signal.position_label}:** {decision_text}")
                else:
                    st.warning(f"**{signal.position_label}:** {decision_text}")
                detail_cols = st.columns(4)
                detail_cols[0].metric("Coste total pendiente", f"{position.cost_basis:,.2f}")
                detail_cols[1].metric("Valor neto si vendes", f"{valuation.net_exit_value:,.2f}")
                detail_cols[2].metric("Punto de equilibrio", f"{valuation.break_even_price:,.2f}")
                detail_cols[3].metric("Comisiones ya pagadas", f"{position.paid_fees:,.2f}")
                if not detail["comparable"]:
                    st.error(
                        "La moneda guardada no coincide con la moneda de cotización. "
                        "No se calcula beneficio ni plan de ventas hasta corregirla."
                    )
                    st.stop()
                profit_plan = build_profit_taking_plan(
                    quantity=float(position.quantity),
                    average_cost=float(position.average_cost),
                    current_price=float(detail["price"]),
                    stop_loss_pct=strategy.stop_loss_pct,
                    fee_per_sale=float(detail["sell_fee"]),
                )
                st.subheader("Plan probabilístico de toma de beneficios")
                if profit_plan.suggested_sell_now_quantity > 0:
                    st.success(
                        f"El precio ya ha alcanzado niveles de beneficio. La guía propone "
                        f"estudiar la venta de {profit_plan.suggested_sell_now_quantity:,.3f} "
                        f"unidades ({profit_plan.suggested_sell_now_pct:.0f}%) y mantener "
                        f"{profit_plan.trailing_quantity:,.3f} con protección dinámica."
                    )
                    sale_cols = st.columns(2)
                    sale_cols[0].metric(
                        "Beneficio neto de esa venta al precio actual",
                        f"{profit_plan.net_profit_if_sold_now:+,.2f}",
                    )
                    sale_cols[1].metric(
                        "Comisión descontada",
                        f"{float(detail['sell_fee']):,.2f} {position.currency}",
                    )
                else:
                    st.info(
                        "Todavía no se ha alcanzado el primer nivel de beneficio. "
                        "La guía no propone una venta parcial por objetivo."
                    )
                level_rows = [
                    {
                        "Nivel": level.name,
                        "Precio orientativo": level.target_price,
                        "Cantidad del tramo": level.quantity,
                        "Beneficio neto del tramo": level.net_profit_vs_cost,
                        "Estado": "Alcanzado" if level.reached else "Pendiente",
                    }
                    for level in profit_plan.levels
                ]
                st.dataframe(
                    pd.DataFrame(level_rows),
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "Precio orientativo": st.column_config.NumberColumn(format="%.2f"),
                        "Cantidad del tramo": st.column_config.NumberColumn(format="%.3f"),
                        "Beneficio neto del tramo": st.column_config.NumberColumn(format="%+.2f"),
                    },
                )
                holding_study = historical_forward_return_study(
                    detail["frame"],
                    current_score=signal.score,
                    horizon_days=strategy.forward_horizon_days,
                )
                if holding_study.reliable:
                    expected_price = float(detail["price"]) * (
                        1 + float(holding_study.median_return_pct) / 100
                    )
                    expected_incremental_profit = (
                        float(position.quantity)
                        * (expected_price - float(detail["price"]))
                        - float(detail["sell_fee"])
                    )
                    estimate_cols = st.columns(3)
                    estimate_cols[0].metric(
                        f"Estimación mediana a {holding_study.horizon_days} sesiones",
                        format_pct(float(holding_study.median_return_pct)),
                    )
                    estimate_cols[1].metric(
                        "Precio estadístico orientativo", f"{expected_price:,.2f}"
                    )
                    estimate_cols[2].metric(
                        "Beneficio incremental estimado",
                        f"{expected_incremental_profit:+,.2f}",
                    )
                    st.caption(
                        f"Basado en {holding_study.samples} casos históricos no solapados. "
                        "Es una estimación retrospectiva, no un beneficio prometido."
                    )
                else:
                    st.caption(
                        "No hay suficientes casos comparables para estimar un beneficio esperado."
                    )
    if selected_section == "Comparar un cambio":
        if not details:
            st.info("Registra y actualiza al menos una posición para comparar cambios.")
        else:
            switch_tax_rate = float(
                st.session_state.get(f"{view_key}_real_result_tax", 20.0)
            )
            switch_spread = float(
                st.session_state.get(f"{view_key}_real_result_spread", 0.15)
            )
            switch_fx_cost = float(
                st.session_state.get(f"{view_key}_real_result_fx", 0.20)
            )
            switch_report = build_approximate_return_report(
                operations,
                latest_prices,
                fx_snapshot.rates_per_eur,
                tax_rate_pct=switch_tax_rate,
                sell_fee_eur=float(fixed_fee),
                spread_pct=switch_spread,
                fx_cost_pct=switch_fx_cost,
                year=date.today().year,
            )
            current_key = st.selectbox(
                "Acción que venderías",
                list(details),
                key=f"{view_key}_switch_current",
            )
            current = details[current_key]
            current_ticker = str(current["position"].ticker)
            alternatives = [ticker for ticker in prepared if ticker != current_ticker]
            if not alternatives:
                st.info("Añade otras empresas al radar para compararlas con tu posición.")
            else:
                candidate_ticker = st.selectbox(
                    "Acción que comprarías",
                    alternatives,
                    key=f"{view_key}_switch_candidate",
                )
                candidate_frame = prepared[candidate_ticker]
                candidate_price = float(candidate_frame["close"].iloc[-1])
                candidate_signal = evaluate_latest_signal(
                    candidate_frame, strategy, ticker=candidate_ticker
                )
                candidate_fundamentals = fundamental_results[candidate_ticker]
                current_currency = str(current["position"].currency)
                candidate_currency = candidate_fundamentals.currency
                if not current["comparable"]:
                    st.error(
                        "La moneda guardada para la posición actual no coincide con su "
                        "moneda de cotización. Corrígela antes de comparar el cambio."
                    )
                elif candidate_currency is None:
                    st.warning(
                        "No se conoce la moneda de la alternativa. Actualiza los datos fundamentales."
                    )
                else:
                    comparison = compare_switch(
                        quantity=float(current["position"].quantity),
                        current_price=float(current["price"]),
                        candidate_price=candidate_price,
                        current_currency=current_currency,
                        candidate_currency=candidate_currency,
                        sell_fee=float(fixed_fee),
                        buy_fee=float(fixed_fee),
                        fx_rates_per_eur=fx_snapshot.rates_per_eur,
                        fee_currency="EUR",
                        fx_as_of=(
                            fx_snapshot.as_of.isoformat()
                            if fx_snapshot.as_of
                            else None
                        ),
                    )
                    if not comparison.compatible_currency:
                        st.error(
                            f"No se calcula el cambio: {current_ticker} está registrado en "
                            f"{current_currency} y {candidate_ticker} cotiza en {candidate_currency}. "
                            "El BCE no ofrece el tipo de cambio necesario."
                        )
                    else:
                        account_label = (
                            str(current["position"].account_name).strip()
                            or "Sin especificar"
                        )
                        current_rows = switch_report.open_positions
                        if not current_rows.empty:
                            current_rows = current_rows.loc[
                                (current_rows["Ticker"] == current_ticker)
                                & (current_rows["Cuenta"] == account_label)
                                & (current_rows["Moneda"] == current_currency)
                            ]
                        if current_rows.empty:
                            st.warning(
                                "No se pudo reconstruir el coste fiscal aproximado de esta "
                                "posición. Se muestran sólo las comisiones conocidas."
                            )
                            switch_cols = st.columns(4)
                            switch_cols[0].metric(
                                "Comisión de venta", f"{fixed_fee:.2f} EUR"
                            )
                            switch_cols[1].metric(
                                "Comisión de compra", f"{fixed_fee:.2f} EUR"
                            )
                            switch_cols[2].metric(
                                "Dinero reinvertido",
                                f"{comparison.cash_invested:,.2f} {candidate_currency}",
                            )
                            switch_cols[3].metric(
                                f"Unidades de {candidate_ticker}",
                                f"{comparison.candidate_quantity:,.4f}",
                            )
                            total_hurdle_pct = comparison.fee_hurdle_pct
                        else:
                            current_result = current_rows.iloc[0]
                            capital_after_sale_eur = float(
                                current_result["Capital neto disponible"]
                            )
                            potential_tax_eur = float(
                                current_result["Impuesto aproximado"]
                            )
                            sale_cost_eur = float(current_result["Coste de vender"])
                            buy_fee_eur = float(fixed_fee)
                            buy_spread_eur = (
                                capital_after_sale_eur * switch_spread / 100.0
                            )
                            buy_fx_eur = (
                                capital_after_sale_eur * switch_fx_cost / 100.0
                                if candidate_currency != "EUR"
                                else 0.0
                            )
                            buy_cost_eur = buy_fee_eur + buy_spread_eur + buy_fx_eur
                            reinvestable_eur = max(
                                0.0, capital_after_sale_eur - buy_cost_eur
                            )
                            try:
                                reinvestable_candidate = convert_currency(
                                    reinvestable_eur,
                                    "EUR",
                                    candidate_currency,
                                    fx_snapshot.rates_per_eur,
                                )
                            except ValueError:
                                reinvestable_candidate = 0.0
                            candidate_quantity_after_costs = (
                                reinvestable_candidate / candidate_price
                                if candidate_price > 0
                                else 0.0
                            )
                            total_rotation_cost_eur = (
                                sale_cost_eur + potential_tax_eur + buy_cost_eur
                            )
                            gross_current_eur = float(current_result["Ahora vale"])
                            total_hurdle_pct = (
                                total_rotation_cost_eur / gross_current_eur * 100.0
                                if gross_current_eur > 0
                                else 0.0
                            )
                            sale_cols = st.columns(3)
                            sale_cols[0].metric(
                                "Coste estimado de vender",
                                f"{sale_cost_eur:,.2f} €",
                            )
                            sale_cols[1].metric(
                                "Impuesto potencial",
                                f"{potential_tax_eur:,.2f} €",
                                help="Cero si la posición lleva pérdida.",
                            )
                            sale_cols[2].metric(
                                "Capital después de vender",
                                f"{capital_after_sale_eur:,.2f} €",
                            )
                            buy_cols = st.columns(3)
                            buy_cols[0].metric(
                                "Coste estimado de comprar",
                                f"{buy_cost_eur:,.2f} €",
                            )
                            buy_cols[1].metric(
                                "Capital reinvertido",
                                f"{reinvestable_eur:,.2f} €",
                            )
                            buy_cols[2].metric(
                                f"Unidades de {candidate_ticker}",
                                f"{candidate_quantity_after_costs:,.4f}",
                            )
                        st.caption(
                            "La alternativa tendría que recuperar aproximadamente "
                            f"un {total_hurdle_pct:.2f}% sólo para cubrir la rotación "
                            "estimada antes de aportar una ventaja real."
                        )
                        technical_gain = candidate_signal.score - current["signal"].score
                        opportunity_gain = (
                            opportunity_results[candidate_ticker].score
                            - current["opportunity"].score
                        )
                        current_quality = current["fundamentals"].score
                        candidate_quality = candidate_fundamentals.score
                        quality_ok = (
                            current_quality is None
                            or candidate_quality is None
                            or candidate_quality >= current_quality - 5
                        )
                        candidate_is_entry = candidate_signal.label in {
                            "Entrada fuerte",
                            "Entrada interesante",
                        }
                        current_is_weak = current["signal"].position_label in {
                            "Reducir",
                            "Vender",
                        }
                        change_worth_studying = (
                            current_is_weak
                            and candidate_is_entry
                            and technical_gain >= 10
                            and opportunity_gain >= 12
                            and quality_ok
                        )
                        if change_worth_studying:
                            st.success(
                                f"**Cambio para estudiar:** {candidate_ticker} mejora "
                                f"{technical_gain:+d} puntos el momento técnico y "
                                f"{opportunity_gain:+d} puntos la oportunidad conjunta, sin una "
                                "calidad claramente inferior con los datos disponibles."
                            )
                        else:
                            st.info(
                                "**No aparece una ventaja suficientemente clara para cambiar.** "
                                "La aplicación exige deterioro de la posición actual, una entrada "
                                "atractiva, 10 puntos de mejora técnica y 12 de oportunidad conjunta."
                            )
                        if comparison.conversion_rate not in (None, 1.0):
                            st.caption(
                                f"Conversión aplicada: 1 {current_currency} = "
                                f"{comparison.conversion_rate:.6f} {candidate_currency} "
                                f"(BCE {comparison.fx_as_of or 'sin fecha disponible'})."
                            )
                        st.caption(
                            "Incluye los supuestos configurados de comisión, impuesto, spread y "
                            "cambio de divisa. No incluye compensaciones fiscales ni la futura "
                            "venta de la nueva acción; sigue siendo una comparación para estudiar, "
                            "no una orden."
                        )


def render_admin_panel(
    accounts: dict[str, AuthConfig],
    prepared: dict[str, pd.DataFrame],
    fx_snapshot: FxSnapshot,
    admin_username: str,
) -> None:
    """Vista agregada y mantenimiento de las carteras de los usuarios."""

    st.subheader("Administración de carteras")
    st.caption(
        "Vista privada del administrador. Cada usuario sólo puede consultar y modificar "
        "su propia cartera."
    )
    flash_message = st.session_state.pop("_admin_flash", None)
    if flash_message:
        st.success(str(flash_message))

    usernames = managed_usernames(accounts)
    if not usernames:
        st.warning("No hay cuentas de usuario configuradas.")
        return

    fixed_fee = st.number_input(
        "Comisión orientativa para valoraciones administrativas",
        min_value=0.0,
        value=1.0,
        step=0.5,
        format="%.2f",
        key="admin_fixed_fee",
    )
    latest_prices, _ = recent_market_prices(prepared)
    snapshots: dict[str, dict[str, object]] = {}
    summary_rows: list[dict[str, object]] = []

    for username in usernames:
        journal = session_journal(cached_journal(username), st.session_state)
        operations = journal.list_operations()
        positions = calculate_open_positions(operations)
        portfolio_snapshot = pd.DataFrame()
        portfolio_snapshot_summary = None
        if hasattr(journal, "list_portfolio_snapshot_positions"):
            stored_portfolio_snapshots = journal.list_portfolio_snapshot_positions()
            portfolio_snapshot, portfolio_snapshot_summary = latest_portfolio_snapshot(
                stored_portfolio_snapshots
            )
        dashboard, kpis = build_position_dashboard(
            operations,
            positions,
            latest_prices,
            fx_snapshot.rates_per_eur,
            sell_fee_eur=float(fixed_fee),
        )
        snapshots[username] = {
            "journal": journal,
            "operations": operations,
            "positions": positions,
            "dashboard": dashboard,
            "kpis": kpis,
            "portfolio_snapshot": portfolio_snapshot,
            "portfolio_snapshot_summary": portfolio_snapshot_summary,
        }
        summary_rows.append(
            {
                "Usuario": username,
                "Nombre": accounts[username].display_name,
                "Operaciones": kpis.operations_count,
                "Posiciones": kpis.open_positions_count,
                "Con precio": (
                    f"{kpis.priced_positions_count}/{kpis.open_positions_count}"
                ),
                "Capital pendiente EUR": kpis.invested_eur,
                "Valor neto EUR": kpis.current_net_value_eur,
                "Resultado latente EUR": kpis.unrealized_pnl_eur,
                "Rentabilidad latente": kpis.unrealized_return_pct,
                "Resultado realizado EUR": kpis.realized_pnl_eur,
                "Comisiones EUR": kpis.fees_eur,
                "Fotografía": (
                    portfolio_snapshot_summary.snapshot_date
                    if portfolio_snapshot_summary is not None
                    else "Sin fotografía"
                ),
                "Valor fotografía EUR": (
                    portfolio_snapshot_summary.value_eur
                    if portfolio_snapshot_summary is not None
                    else None
                ),
                "Última actividad": kpis.latest_activity or "Sin operaciones",
            }
        )

    active_users = sum(
        1
        for snapshot in snapshots.values()
        if len(snapshot["operations"]) > 0
        or snapshot["portfolio_snapshot_summary"] is not None
    )
    total_operations = sum(
        int(snapshot["kpis"].operations_count) for snapshot in snapshots.values()
    )
    total_positions = sum(
        int(snapshot["kpis"].open_positions_count) for snapshot in snapshots.values()
    )
    total_invested = sum(
        float(snapshot["kpis"].invested_eur) for snapshot in snapshots.values()
    )
    total_unrealized = sum(
        float(snapshot["kpis"].unrealized_pnl_eur) for snapshot in snapshots.values()
    )
    admin_cols = st.columns(5)
    admin_cols[0].metric("Usuarios", len(usernames))
    admin_cols[1].metric("Con actividad", active_users)
    admin_cols[2].metric("Operaciones", total_operations)
    admin_cols[3].metric("Posiciones abiertas", total_positions)
    admin_cols[4].metric(
        "Resultado latente conjunto",
        f"{total_unrealized:+,.2f} EUR" if isfinite(total_unrealized) else "N/D",
        help=f"Sobre {total_invested:,.2f} EUR de capital pendiente convertible.",
    )

    overview_tab, register_tab, import_tab, detail_tab = st.tabs(
        [
            "Resumen de usuarios",
            "Añadir posición",
            "Importar fotografía",
            "Detalle e historial",
        ]
    )
    with overview_tab:
        st.dataframe(
            pd.DataFrame(summary_rows),
            width="stretch",
            hide_index=True,
            column_config={
                "Capital pendiente EUR": st.column_config.NumberColumn(format="%.2f"),
                "Valor neto EUR": st.column_config.NumberColumn(format="%.2f"),
                "Resultado latente EUR": st.column_config.NumberColumn(format="%+.2f"),
                "Rentabilidad latente": st.column_config.NumberColumn(format="%+.2f%%"),
                "Resultado realizado EUR": st.column_config.NumberColumn(format="%+.2f"),
                "Comisiones EUR": st.column_config.NumberColumn(format="%.2f"),
                "Valor fotografía EUR": st.column_config.NumberColumn(format="%.2f"),
            },
        )
        if total_positions and not latest_prices:
            st.info(
                "Abre «Analizar» y pulsa «Actualizar análisis» para valorar las "
                "posiciones con precios actuales y calcular sus rendimientos."
            )

    with register_tab:
        selected_owner = st.selectbox(
            "Usuario al que pertenece la operación",
            usernames,
            format_func=lambda value: (
                f"{accounts[value].display_name} ({value})"
            ),
            key="admin_register_owner",
        )
        render_operation_form(
            snapshots[selected_owner]["journal"],
            form_key=f"admin_operation_form_{selected_owner}",
            fixed_fee=float(fixed_fee),
            owner_label=accounts[selected_owner].display_name,
            flash_key="_admin_flash",
            recorded_by=admin_username,
        )

    with import_tab:
        st.caption(
            "Carga una valoración de cartera para un usuario sin inventar compras, "
            "cantidades ni fechas de ejecución. La portada utilizará la fotografía "
            "más reciente de ese usuario."
        )
        selected_import_owner = st.selectbox(
            "Usuario propietario de la fotografía",
            usernames,
            format_func=lambda value: f"{accounts[value].display_name} ({value})",
            key="admin_snapshot_owner",
        )
        render_reconciled_workbook_import(
            cached_journal(selected_import_owner),
            actor_username=admin_username,
            key=f"admin_{selected_import_owner}_reconciled",
        )
        snapshot_file = st.file_uploader(
            "Excel de cartera",
            type=["xlsx"],
            key="admin_snapshot_file",
        )
        if snapshot_file is not None:
            try:
                workbook_snapshot = parse_portfolio_snapshot_excel(
                    snapshot_file.getvalue()
                )
            except (ValueError, ImportError) as exc:
                st.error(str(exc))
            else:
                preview = workbook_snapshot.positions
                preview_value = float(preview["value_eur"].sum())
                preview_cost = float(
                    pd.to_numeric(
                        preview["cost_estimate_eur"], errors="coerce"
                    ).sum()
                )
                preview_pnl = float(
                    pd.to_numeric(preview["gain_loss_eur"], errors="coerce").sum()
                )
                preview_cols = st.columns(4)
                preview_cols[0].metric("Fecha", workbook_snapshot.snapshot_date)
                preview_cols[1].metric("Posiciones", len(preview))
                preview_cols[2].metric("Valor", f"{preview_value:,.2f} €")
                preview_cols[3].metric(
                    "Resultado estimado", f"{preview_pnl:+,.2f} €"
                )
                st.caption(f"Coste estimado total: {preview_cost:,.2f} €")
                st.dataframe(
                    preview.rename(
                        columns={
                            "asset_name": "Activo",
                            "raw_identifier": "Símbolo original",
                            "analysis_ticker": "Ticker de análisis",
                            "value_eur": "Valor €",
                            "return_pct": "Rentabilidad",
                        }
                    ).loc[
                        :,
                        [
                            "Activo",
                            "Símbolo original",
                            "Ticker de análisis",
                            "Valor €",
                            "Rentabilidad",
                        ],
                    ],
                    width="stretch",
                    hide_index=True,
                    column_config={
                        "Valor €": st.column_config.NumberColumn(format="%.2f €"),
                        "Rentabilidad": st.column_config.NumberColumn(format="%+.2f%%"),
                    },
                )
                if st.button(
                    f"Guardar para {accounts[selected_import_owner].display_name}",
                    type="primary",
                    key="admin_save_snapshot",
                ):
                    try:
                        import_result = import_portfolio_workbook_snapshot(
                            snapshots[selected_import_owner]["journal"],
                            workbook_snapshot,
                            recorded_by=admin_username,
                        )
                    except (ValueError, JournalStorageError) as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["_admin_flash"] = (
                            f"Guardadas {import_result.positions_saved} posiciones "
                            f"para {accounts[selected_import_owner].display_name}."
                        )
                        st.rerun()

    with detail_tab:
        selected_detail = st.selectbox(
            "Usuario que quieres revisar",
            usernames,
            format_func=lambda value: (
                f"{accounts[value].display_name} ({value})"
            ),
            key="admin_detail_owner",
        )
        selected_snapshot = snapshots[selected_detail]
        dashboard = selected_snapshot["dashboard"]
        operations = selected_snapshot["operations"]
        if dashboard.empty:
            st.info("Este usuario no tiene posiciones abiertas.")
        else:
            visible_dashboard = dashboard.rename(
                columns={
                    "ticker": "Ticker",
                    "currency": "Moneda",
                    "quantity": "Cantidad",
                    "average_cost": "Coste medio",
                    "cost_basis": "Capital pendiente",
                    "current_price": "Precio actual",
                    "net_value_eur": "Valor neto EUR",
                    "net_pnl_eur": "Resultado EUR",
                    "net_return_pct": "Rentabilidad",
                    "allocation_pct": "Peso en cartera",
                }
            )
            render_ticker_dataframe(
                visible_dashboard,
                key="admin_user_open_positions",
                column_config={
                    "Coste medio": st.column_config.NumberColumn(format="%.2f"),
                    "Capital pendiente": st.column_config.NumberColumn(format="%.2f"),
                    "Precio actual": st.column_config.NumberColumn(format="%.2f"),
                    "Valor neto EUR": st.column_config.NumberColumn(format="%.2f"),
                    "Resultado EUR": st.column_config.NumberColumn(format="%+.2f"),
                    "Rentabilidad": st.column_config.NumberColumn(format="%+.2f%%"),
                    "Peso en cartera": st.column_config.ProgressColumn(
                        min_value=0,
                        max_value=100,
                        format="%.1f%%",
                    ),
                },
            )
        st.markdown("#### Operaciones registradas")
        if operations.empty:
            st.caption("Todavía no hay operaciones.")
        else:
            st.dataframe(operations, width="stretch", hide_index=True)


def _favorites_matching_tags(
    favorites: pd.DataFrame,
    selected_tags: list[str],
) -> pd.DataFrame:
    if favorites.empty or not selected_tags:
        return favorites
    mask = favorites.get("tags", pd.Series("", index=favorites.index)).map(
        lambda value: bool(
            set(favorite_tags_from_value(value)).intersection(selected_tags)
        )
    )
    return favorites.loc[mask].copy()


def _open_favorite_add(destination: str) -> None:
    """Abre el alta de favoritas con la lista de destino ya elegida."""

    st.session_state["_requested_main_navigation"] = "Favoritos"
    st.session_state["_requested_favorite_view"] = "Añadir empresa"
    st.session_state["_requested_favorite_destination"] = destination


def render_favorite_list(
    favorites: pd.DataFrame,
    *,
    title: str,
    journal,
    actor_username: str,
    tag_filter: list[str] | None = None,
    shared: bool = False,
    can_delete_all: bool = False,
) -> None:
    favorites = favorites.copy()
    if "tags" not in favorites.columns:
        favorites["tags"] = ""
    scope_key = "group" if shared else "private"
    revision_key = f"favorite_editor_revision_{scope_key}"
    pending_key = f"_favorite_pending_removal_{scope_key}"
    title_col, add_col = st.columns([4, 1])
    title_col.markdown(f"#### {title}")
    add_col.button(
        "Añadir empresa",
        icon=":material/add:",
        type="primary",
        width="stretch",
        key=f"favorite_add_{scope_key}",
        on_click=_open_favorite_add,
        args=("Lista del grupo" if shared else "Mi lista privada",),
    )
    st.caption(f"{len(favorites)} de {MAX_FAVORITES} empresas guardadas")
    pending_removal = str(st.session_state.get(pending_key) or "").strip().upper()
    if pending_removal:
        with st.container(border=True):
            st.warning(
                f"¿Quitar {pending_removal} de esta lista? La cartera y el diario "
                "no se modificarán."
            )
            confirm_col, cancel_col = st.columns(2)
            if confirm_col.button(
                "Sí, quitar",
                type="primary",
                width="stretch",
                key=f"confirm_favorite_removal_{scope_key}",
            ):
                try:
                    journal.delete_favorite(pending_removal)
                except (JournalStorageError, ValueError) as exc:
                    st.error(str(exc))
                else:
                    st.session_state["_favorites_flash"] = (
                        f"{pending_removal} se ha quitado de la lista."
                    )
                    st.session_state.pop(pending_key, None)
                    st.session_state[revision_key] = (
                        int(st.session_state.get(revision_key, 0) or 0) + 1
                    )
                    st.rerun()
            if cancel_col.button(
                "Cancelar",
                width="stretch",
                key=f"cancel_favorite_removal_{scope_key}",
            ):
                st.session_state.pop(pending_key, None)
                st.session_state[revision_key] = (
                    int(st.session_state.get(revision_key, 0) or 0) + 1
                )
                st.rerun()
    if favorites.empty:
        st.info("Todavía no hay empresas en esta lista.")
        return

    search_value = st.text_input(
        "Buscar dentro de esta lista",
        placeholder="Nombre o ticker",
        key=f"favorite_list_search_{scope_key}",
    ).strip().casefold()
    filtered = _favorites_matching_tags(favorites, tag_filter or [])
    if search_value:
        name_values = filtered["name"].fillna("").astype(str).str.casefold()
        ticker_values = filtered["ticker"].fillna("").astype(str).str.casefold()
        filtered = filtered.loc[
            name_values.str.contains(search_value, regex=False)
            | ticker_values.str.contains(search_value, regex=False)
        ]
    if filtered.empty:
        st.info("Ninguna empresa coincide con la búsqueda o las etiquetas elegidas.")
    else:
        page_size = 25
        page_count = (len(filtered) + page_size - 1) // page_size
        page = 1
        if page_count > 1:
            page = st.selectbox(
                "Página",
                options=list(range(1, page_count + 1)),
                format_func=lambda value: f"Página {value} de {page_count}",
                key=f"favorite_page_{scope_key}",
            )
        page_frame = filtered.iloc[(page - 1) * page_size : page * page_size]
        first_visible = (page - 1) * page_size + 1
        last_visible = first_visible + len(page_frame) - 1
        st.caption(
            f"Mostrando {first_visible}–{last_visible} de {len(filtered)}"
        )
        visible = page_frame.loc[
            :, ["ticker", "name", "exchange", "tags", "recorded_by"]
        ].rename(
            columns={
                "ticker": "Ticker",
                "name": "Empresa",
                "exchange": "Mercado",
                "tags": "Etiquetas",
                "recorded_by": "Añadida por",
            }
        ).reset_index(drop=True)
        visible["Ticker"] = visible["Ticker"].fillna("").astype(str).str.upper()
        visible["Etiquetas"] = visible["Etiquetas"].map(favorite_tags_from_value)
        visible["Analizar"] = False
        visible["Quitar"] = False
        if not shared:
            visible = visible.drop(columns=["Añadida por"])
        action_first = ["Ticker", "Analizar", "Quitar", "Empresa", "Mercado", "Etiquetas"]
        if shared:
            action_first.append("Añadida por")
        visible = visible.loc[:, action_first]

        editor_revision = int(st.session_state.get(revision_key, 0) or 0)
        edited = st.data_editor(
            visible,
            width="stretch",
            height=min(820, 38 + 35 * len(visible)),
            hide_index=True,
            disabled=[
                column
                for column in ["Ticker", "Empresa", "Mercado", "Añadida por"]
                if column in visible.columns
            ],
            key=f"favorite_editor_{scope_key}_{page}_{editor_revision}",
            column_config={
                "Ticker": st.column_config.TextColumn(width="small"),
                "Empresa": st.column_config.TextColumn(width="large"),
                "Mercado": st.column_config.TextColumn(width="medium"),
                "Etiquetas": st.column_config.MultiselectColumn(
                    options=list(FAVORITE_TAGS),
                    width="large",
                    help="Edita la clasificación directamente en la tabla.",
                ),
                "Analizar": st.column_config.CheckboxColumn(
                    width="small",
                    help="Marca para abrir el análisis de esta empresa.",
                ),
                "Quitar": st.column_config.CheckboxColumn(
                    width="small",
                    help="Marca para quitarla de favoritos; no afecta a tu cartera.",
                ),
            },
        )

        original_by_ticker = {
            str(row.get("ticker", "")).strip().upper(): row
            for _, row in page_frame.iterrows()
        }
        for _, edited_row in edited.iterrows():
            selected_ticker = str(edited_row.get("Ticker", "")).strip().upper()
            original_row = original_by_ticker.get(selected_ticker)
            if original_row is None:
                continue
            selected_owner = str(original_row.get("recorded_by", "") or "").lower()
            can_edit_selected = (
                not shared
                or can_delete_all
                or selected_owner == actor_username.lower()
            )
            original_tags = favorite_tags_from_value(original_row.get("tags", ""))
            edited_tags = favorite_tags_from_value(edited_row.get("Etiquetas", []))
            wants_remove = bool(edited_row.get("Quitar", False))
            wants_analysis = bool(edited_row.get("Analizar", False))

            if wants_remove:
                if not can_edit_selected:
                    st.session_state["_favorites_warning"] = (
                        "En la lista del grupo sólo puedes quitar las empresas que tú añadiste."
                    )
                else:
                    st.session_state[pending_key] = selected_ticker
                st.session_state[revision_key] = editor_revision + 1
                st.rerun()

            if edited_tags != original_tags:
                if not can_edit_selected:
                    st.warning(
                        "En la lista del grupo sólo puedes editar las empresas que tú añadiste."
                    )
                else:
                    try:
                        journal.update_favorite_tags(selected_ticker, edited_tags)
                    except (JournalStorageError, ValueError) as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["_favorites_flash"] = (
                            f"Etiquetas de {selected_ticker} actualizadas."
                        )
                st.session_state[revision_key] = editor_revision + 1
                st.rerun()

            if wants_analysis:
                st.session_state[revision_key] = editor_revision + 1
                _open_ticker_analysis(selected_ticker)
                st.rerun()


def render_favorite_tabs(
    private_journal,
    group_journal,
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    *,
    actor_username: str,
    is_admin: bool,
) -> None:
    """Muestra únicamente las listas y sus filtros opcionales."""

    with st.expander("Filtrar por etiquetas"):
        tag_filter = st.multiselect(
            "Etiquetas",
            FAVORITE_TAGS,
            key="favorite_tag_filter",
            help="Si eliges varias, se muestran las empresas que tengan al menos una.",
            label_visibility="collapsed",
        )
    private_tab, group_tab = st.tabs(
        [
            f"Mi lista · {len(private_favorites)}",
            f"Grupo · {len(group_favorites)}",
        ]
    )
    with private_tab:
        render_favorite_list(
            private_favorites,
            title="Mi lista privada",
            journal=private_journal,
            actor_username=actor_username,
            tag_filter=tag_filter,
        )
    with group_tab:
        render_favorite_list(
            group_favorites,
            title="Lista del grupo",
            journal=group_journal,
            actor_username=actor_username,
            tag_filter=tag_filter,
            shared=True,
            can_delete_all=is_admin,
        )


def render_favorites_manager(
    private_journal,
    group_journal,
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    *,
    actor_username: str,
    is_admin: bool,
    favorite_view: str,
) -> None:
    favorite_flash = st.session_state.pop("_favorites_flash", None)
    if favorite_flash:
        st.success(str(favorite_flash))
    favorite_warning = st.session_state.pop("_favorites_warning", None)
    if favorite_warning:
        st.warning(str(favorite_warning))
    if favorite_view == "Mis listas":
        render_page_intro(
            "FAVORITOS",
            "Mis listas",
            "Consulta, clasifica o quita empresas directamente desde su fila.",
        )
        render_favorite_tabs(
            private_journal,
            group_journal,
            private_favorites,
            group_favorites,
            actor_username=actor_username,
            is_admin=is_admin,
        )
        return

    render_page_intro(
        "FAVORITOS",
        "Añadir empresa",
        "Busca por nombre y elige la cotización y el mercado correctos.",
    )
    destinations = ["Mi lista privada", "Lista del grupo"]
    requested_destination = st.session_state.pop(
        "_requested_favorite_destination", None
    )
    if requested_destination in destinations:
        st.session_state["favorite_destination"] = requested_destination
        st.session_state["manual_favorite_destination"] = requested_destination
    destination = st.radio(
        "Dónde guardarla",
        destinations,
        horizontal=True,
        key="favorite_destination",
        help="Guardar una empresa no es una recomendación de compra.",
    )
    with st.form("company_search_form"):
        search_col, button_col = st.columns([4, 1])
        query = search_col.text_input(
            "Nombre o símbolo",
            placeholder="Ejemplo: Nintendo, Kazatomprom, Inditex o Microsoft",
            help=(
                "Puedes escribir el nombre. El buscador muestra acciones y ETF de los "
                "mercados internacionales disponibles en Yahoo."
            ),
            key="favorite_search_query",
        )
        submitted = button_col.form_submit_button(
            "Buscar",
            type="primary",
            width="stretch",
        )
    if submitted:
        st.session_state["favorite_search_last_query"] = query.strip()
        st.session_state.pop("favorite_search_result", None)
        st.session_state.pop("favorite_market_filter", None)
        try:
            st.session_state["favorite_search_results"] = cached_company_search(query)
        except (DataDownloadError, ValueError) as exc:
            st.session_state["favorite_search_results"] = []
            st.error(str(exc))

    results: list[TickerSearchResult] = st.session_state.get(
        "favorite_search_results",
        [],
    )
    if submitted and not results:
        st.warning(
            "No se encontraron acciones o ETF con ese texto. Si has escrito un "
            "ticker válido, puedes guardarlo directamente debajo."
        )
    direct_query = str(
        st.session_state.get("favorite_search_last_query", "") or ""
    ).strip()
    if not results and direct_query:
        direct_ticker = direct_ticker_from_query(direct_query)
        if direct_ticker:
            with st.container(border=True):
                st.markdown(f"#### Añadir `{direct_ticker}` directamente")
                st.caption(
                    "Utiliza esta opción cuando conoces el ticker pero el buscador "
                    "por nombre no devuelve su mercado."
                )
                direct_name = st.text_input(
                    "Nombre de la empresa (opcional)",
                    placeholder="Si lo dejas vacío se mostrará el ticker",
                    key="favorite_direct_name",
                )
                if st.button(
                    f"Guardar {direct_ticker}",
                    type="primary",
                    width="stretch",
                    key="save_direct_favorite",
                ):
                    target = (
                        private_journal
                        if destination == "Mi lista privada"
                        else group_journal
                    )
                    try:
                        target.add_favorite(
                            direct_ticker,
                            direct_name,
                            recorded_by=actor_username,
                        )
                    except (JournalStorageError, ValueError) as exc:
                        st.error(str(exc))
                    else:
                        st.session_state["_favorites_flash"] = (
                            f"{direct_ticker} se ha guardado en {destination.lower()}."
                        )
                        st.session_state.pop("favorite_search_results", None)
                        st.session_state.pop("favorite_search_last_query", None)
                        st.session_state["_return_to_favorite_lists"] = True
                        st.rerun()
    if results:
        market = st.selectbox(
            "Filtrar por mercado o país",
            _search_market_options(results),
            key="favorite_market_filter",
            help="Útil cuando una empresa cotiza en varios países o monedas.",
            on_change=_clear_session_key,
            args=("favorite_search_result",),
        )
        result_indices = _search_result_indices(results, market)
        result_index = st.selectbox(
            "Elige la cotización correcta",
            options=result_indices,
            format_func=lambda index: _search_result_label(results[index]),
            key="favorite_search_result",
        )
        selected = results[result_index]
        st.caption(
            f"Código: {selected.ticker} · Mercado: {selected.exchange or 'no indicado'}"
            + (f" · {selected.details}" if selected.details else "")
        )
        if selected.listing_type in {"ADR / OTC", "Cotización OTC", "GDR internacional"}:
            st.info(
                "Esta es una cotización internacional o extrabursátil. Puede tener "
                "moneda, horario y liquidez distintos de la acción local."
            )
        try:
            selected_fundamentals = cached_fundamentals(selected.ticker)
        except (DataDownloadError, ValueError):
            selected_fundamentals = {}
        suggested_tags = suggest_favorite_tags(
            selected.ticker,
            selected.name,
            selected.instrument_type,
            selected_fundamentals,
        )
        selected_tags = st.multiselect(
            "Etiquetas",
            FAVORITE_TAGS,
            default=suggested_tags,
            max_selections=5,
            key=f"new_favorite_tags_{selected.ticker}",
            help="Puedes aceptar la clasificación automática o corregirla.",
        )
        save_col, analyze_col = st.columns(2)
        save_clicked = save_col.button(
            f"Guardar {selected.ticker}",
            type="primary",
            key="save_favorite",
            width="stretch",
        )
        analyze_col.button(
            "Analizar sin guardar",
            key="analyze_search_result",
            width="stretch",
            on_click=_open_ticker_analysis,
            args=(selected.ticker,),
        )
        if save_clicked:
            target = (
                private_journal
                if destination == "Mi lista privada"
                else group_journal
            )
            try:
                target.add_favorite(
                    selected.ticker,
                    selected.name,
                    selected.exchange,
                    tags=selected_tags,
                    recorded_by=actor_username,
                )
            except (JournalStorageError, ValueError) as exc:
                st.error(str(exc))
            else:
                st.session_state["_favorites_flash"] = (
                    f"{selected.name} se ha guardado en "
                    f"{destination.lower()}."
                )
                st.session_state.pop("favorite_search_results", None)
                st.session_state.pop("favorite_search_last_query", None)
                st.session_state["_return_to_favorite_lists"] = True
                st.rerun()

PLOTLY_CONFIG = {
    "displayModeBar": False,
    "responsive": True,
    "scrollZoom": False,
}


def _numeric_score(value: object) -> float | None:
    try:
        if value is None or pd.isna(value):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _score_text(value: object) -> str:
    score = _numeric_score(value)
    return f"{score:.0f}" if score is not None else "N/D"


def _logout_current_user() -> None:
    # No pending actions, selections, private records or filters survive an
    # explicit sign-out. The page address remains available for the next login.
    st.session_state.clear()
    st.query_params.pop("ticker", None)
    st.query_params.pop("digest", None)


def render_app_header(user: AuthConfig) -> None:
    role = "Administrador" if user.is_admin else f"Hola, {user.display_name}"
    with st.container(key="app_header_container"):
        header_col, account_col = st.columns([7, 1], vertical_alignment="center")
        with header_col:
            st.markdown(
                f"""
                <div class="ssl-app-header">
                    {brand_mark_html()}
                    <div>
                        <h1 class="ssl-app-title">Stock Signal Lab</h1>
                        <p class="ssl-app-subtitle">
                            {html.escape(role)} · señales explicadas, cartera y riesgo
                        </p>
                    </div>
                    <span class="ssl-status-pill">Sólo análisis</span>
                </div>
                """,
                unsafe_allow_html=True,
            )
        with account_col:
            with st.popover(
                "Cuenta",
                icon=":material/account_circle:",
                width="stretch",
            ):
                st.caption(f"Sesión iniciada como {user.display_name}.")
                st.button(
                    "Cerrar sesión",
                    width="stretch",
                    key="header_logout",
                    on_click=_logout_current_user,
                )


def render_analysis_view_guide() -> None:
    """Explica las lecturas actuales sin añadir otra pantalla de configuración."""

    with st.popover(
        "Qué hace cada lectura",
        icon=":material/help_outline:",
        width="stretch",
    ):
        st.caption(
            "Principal: crecimiento y momentum. Complementario: calidad, valoración, "
            "riesgo y tesis. Cada método conserva sus notas y su fecha; no se promedian."
        )
        st.markdown(
            f"**Mi radar**  \n{ANALYSIS_VIEW_DESCRIPTIONS['Radar']}"
        )
        st.markdown(
            f"**Entradas hoy**  \n{ANALYSIS_VIEW_DESCRIPTIONS['Oportunidades']}"
        )
        st.markdown(
            f"**Empresa**  \n{ANALYSIS_VIEW_DESCRIPTIONS['Análisis individual']}"
        )
        st.markdown(
            f"**Estrategias**  \n{ANALYSIS_VIEW_DESCRIPTIONS['Crecimiento y momentum']}"
        )
        st.markdown(
            f"**Validar método**  \n{ANALYSIS_VIEW_DESCRIPTIONS['Resultado posterior']}"
        )


def render_analysis_approach_overview() -> None:
    """Hace visible la política sin ejecutar análisis ni escribir posiciones."""

    st.markdown("### Dos enfoques complementarios")
    st.caption(
        "Principal: crecimiento y momentum para estudiar nuevas entradas. "
        "Complementario: calidad, valoración, riesgo y tesis para contrastar y gestionar. "
        "Cada uno conserva sus notas: no hay score mezclado."
    )
    primary, comparative = st.columns(2)
    primary.button(
        "Abrir crecimiento y momentum",
        icon=":material/trending_up:",
        width="stretch",
        type="primary",
        key="dual_approach_open_primary",
        on_click=_request_analysis_page,
        args=("Crecimiento y momentum",),
    )
    comparative.button(
        "Abrir análisis complementario",
        icon=":material/compare_arrows:",
        width="stretch",
        key="dual_approach_open_comparative",
        on_click=_request_analysis_page,
        args=("Empresa",),
    )
    st.caption(
        "Una entrada poco atractiva hoy no implica vender una posición existente. "
        "La gestión sigue su estrategia, horizonte y tesis documentados. El contexto "
        "cíclico/estacional no es una señal por calendario: requiere evidencia validable."
    )


def _position_strategy_rows(snapshot: pd.DataFrame) -> pd.DataFrame:
    """Lee asignaciones guardadas sin inferir una nueva estrategia ni tesis."""

    if snapshot.empty or "analysis_ticker" not in snapshot:
        return pd.DataFrame()
    rows: list[dict[str, object]] = []
    for source in snapshot.to_dict("records"):
        contexts = position_contexts_from_snapshot([source])
        for ticker, context in contexts.items():
            rows.append({
                "Ticker": ticker,
                "Activo": source.get("asset_name") or ticker,
                "Plataforma": source.get("platform") or "No documentada",
                "Estrategia asignada": context.get("strategy_label") or "No documentada",
                "Horizonte asignado": context.get("horizon") or "No documentado",
                "Tesis guardada": context.get("thesis") or "No documentada",
                "Tesis invalidada": "Sí" if context.get("invalidated") else "No declarada",
            })
    return pd.DataFrame(rows)


def _analysis_snapshot_note(
    note: str,
    policy: dict[str, object] | None,
    method: str | None = None,
) -> str:
    """Conserva la identidad dual: la pantalla no cambia el snapshot canónico.

    ``method`` se admite por compatibilidad con los accesos existentes. Los
    factores de ambos motores ya se conservan dentro de la misma política.
    """

    if policy is None:
        return note
    return encode_policy_note(note, policy)


def _human_analysis_note(note: object) -> str:
    if note is None or isinstance(note, float) and not isfinite(note):
        return ""
    return "\n".join(
        line for line in str(note).splitlines()
        if not line.strip().startswith("[[SSL_ANALYSIS_POLICY]]")
    ).strip()


def _analysis_history_method_rows(snapshots: pd.DataFrame, method: str) -> pd.DataFrame:
    """Reconstruye una única metodología; nunca cruza scores de motores distintos."""

    def history_score(value: object) -> float | None:
        if isinstance(value, bool):
            return None
        numeric = _numeric_score(value)
        return numeric if numeric is not None and isfinite(numeric) and 0 <= numeric <= 100 else None

    records: list[dict[str, object]] = []
    for source in snapshots.to_dict("records"):
        row = dict(source)
        policy = decode_policy_note(row.get("note"))
        legacy_growth = (
            str(row.get("position_label") or "").casefold() == "plan mensual"
            or str(row.get("opportunity_label") or "").casefold().startswith("dinámica")
        )
        if policy is None:
            if legacy_growth != (method == PRIMARY_STRATEGY_ID):
                continue
            row["policy_version"] = "Legacy · sin metadata de política"
            row["data_status"] = "Cobertura no documentada"
            row["method_coverage_pct"] = None
            row["data_issue"] = None
            row["snapshot_id"] = None
            row["position_strategy"] = "No documentada"
            row["position_horizon"] = "No documentado"
        else:
            source_method = str(policy.get("snapshot_method") or "")
            if source_method in {PRIMARY_STRATEGY_ID, COMPARATIVE_STRATEGY_ID}:
                legacy_growth = source_method == PRIMARY_STRATEGY_ID
            position = policy["position"]
            row["policy_version"] = policy["policy_version"]
            row["snapshot_id"] = policy.get("snapshot_id")
            row["position_strategy"] = position.get("strategy_label")
            row["position_horizon"] = position.get("horizon")
            if method == PRIMARY_STRATEGY_ID:
                primary = policy["primary"]
                if history_score(primary.get("score")) is None:
                    continue
                row.update(
                    opportunity_score=history_score(primary.get("score")),
                    company_score=history_score(primary.get("growth_score")),
                    entry_score=history_score(primary.get("momentum_score")),
                    risk_score=history_score(primary.get("context_score")),
                    valuation_score=None,
                    relative_score=None,
                    confidence_pct=history_score(primary.get("confidence_pct")),
                    opportunity_label=primary.get("status"),
                    entry_label=primary.get("entry_reading"),
                    analyzed_at=primary.get("as_of") or row.get("analyzed_at"),
                    data_status=primary.get("data_status"),
                    method_coverage_pct=history_score(primary.get("confidence_pct")),
                    data_issue=primary.get("data_error"),
                )
            else:
                comparative = policy["comparative"]
                row.update(
                    company_score=history_score(comparative.get("quality_score")),
                    valuation_score=history_score(comparative.get("valuation_score")),
                    risk_score=history_score(comparative.get("risk_score")),
                    opportunity_label=comparative.get("reading"),
                    data_status=comparative.get("data_status"),
                    method_coverage_pct=history_score(comparative.get("quality_coverage_pct")),
                    data_issue=comparative.get("data_error"),
                )
                if legacy_growth:
                    # El total y la entrada legacy de un plan mensual pertenecen
                    # al motor principal, no a calidad/valoración/riesgo.
                    row.update(opportunity_score=None, entry_score=None, entry_label=None)
        row["note"] = _human_analysis_note(row.get("note"))
        records.append(row)
    return pd.DataFrame(records)




def _enrich_current_analysis_policy(*args, **kwargs):
    return _apply_analysis_policy(*args, **kwargs, growth_evaluator=evaluate_growth_momentum,
                                  row_enricher=enrich_analysis_rows)


def _analysis_view_context(
    raw_data, raw_fundamentals, reference_data, strategy, journal, *, align_reference_dates=False,
):
    """Reuse pure analysis on navigation; fresh data/configuration invalidate it.

    The owner-scoped journal reads below are small and cached separately. The
    input history is never hashed in full on every click. Provider loads always
    replace frames and increment _market_view_revision before returning here.
    """
    if not raw_data:
        return {}, [], {}, {}, {}, {}, {}
    positions = pd.DataFrame()
    if hasattr(journal, "list_portfolio_snapshot_positions"):
        try:
            positions, _ = latest_portfolio_snapshot(journal.list_portfolio_snapshot_positions())
        except (JournalStorageError, ValueError, AttributeError):
            pass
    held = _portfolio_tracking_tickers(journal)
    position_hash = sha256(positions.to_json(date_format="iso").encode("utf-8")).hexdigest()
    dependencies = {
        "market_revision": int(st.session_state.get("_market_view_revision", 0)),
        "journal_revision": int(st.session_state.get("_view_data_revision", 0)),
        "source_objects": [id(raw_data), id(raw_fundamentals), id(reference_data)],
        "valuation_day": date.today().isoformat(),
        "strategy": asdict(strategy), "positions": position_hash, "held": sorted(held),
        "align_reference_dates": align_reference_dates,
    }

    def build():
        prepared, summary, fundamentals, valuations, relatives, risks, opportunities = prepare_data(
            raw_data, raw_fundamentals, reference_data, strategy,
            **({"align_reference_dates": True} if align_reference_dates else {}),
        )
        if summary:
            summary = _enrich_current_analysis_policy(
                summary, prepared, raw_fundamentals, reference_data, relatives, risks,
                strategy=strategy, position_snapshot=positions, held_tickers=held,
                **({"align_reference_dates": True} if align_reference_dates else {}),
            )
        return prepared, summary, fundamentals, valuations, relatives, risks, opportunities

    result = get_or_build_view(st.session_state, owner=journal.owner,
        view="analysis_context", dependencies=dependencies, builder=build,
        version="fast-navigation-v1", max_entries=4)
    st.session_state["_analysis_view_cache_hit"] = result.cache_hit
    return result.value


def _bind_navigation_owner(owner: str) -> None:
    """Never reuse another authenticated account's local market/view context."""
    previous = st.session_state.get("_navigation_view_owner")
    if previous is not None and previous != owner:
        invalidate_view_cache(st.session_state)
        for key in list(st.session_state):
            if str(key).startswith(("investment_", "_investment_", "_requested_plan_", "_radar_review_", "_radar_fragment_",
                                    "_radar_close_", "_radar_price_",
                                    "analysis_picker_", "favorite_search_", "favorite_list_search_")):
                st.session_state.pop(key, None)
        for key in st.session_state.get("_navigation_sidebar_values", {}):
            st.session_state.pop(key, None)
        for key in ("market_data", "fundamental_data", "reference_data", "price_verifications",
                    "fx_snapshot", "backtest_results", "download_errors", "quick_mode_tickers",
                    "_ssl_session_journal_reads", "_pending_analysis_ticker", "analysis_ticker",
                    "_requested_analysis_ticker", "_growth_scan_tickers", "_growth_scan_completed",
                    "recent_analysis_tickers", "_comparison_seed_tickers", "_last_price_refresh",
                    "home_thesis_ticker",
                    "_portfolio_market_refresh_requested", "_force_all_favorite_refresh",
                    "_navigation_sidebar_values", "_persistent_market_reads",
                    "_cached_market_quotes", "_persistent_market_status", "_persistent_market_poll"):
            st.session_state.pop(key, None)
        st.session_state["_market_view_revision"] = int(st.session_state.get("_market_view_revision", 0)) + 1
        st.session_state["_view_data_revision"] = int(st.session_state.get("_view_data_revision", 0)) + 1
    st.session_state["_navigation_view_owner"] = owner


def _remember_analysis_controls(*, restore=False) -> None:
    """Preserve controls when a page does not render their widget groups."""
    names = {"strategy_profile", "selected_favorite_tickers", "manual_tickers",
             "analysis_years", "analysis_end", "auto_adjust_prices", "alpha_vantage_key",
             "home_view_navigation", "private_journal_navigation", "group_journal_navigation",
             "analysis_navigation", "analysis_company_navigation", "analysis_strategy_navigation",
             "analysis_validation_navigation", "portfolio_navigation", "favorite_view", "more_navigation"}
    names.update({"investment_horizon", "home_horizon_filter"})
    if restore:
        for key, value in st.session_state.get("_navigation_sidebar_values", {}).items():
            if key not in st.session_state:
                st.session_state[key] = value
    else:
        saved = dict(st.session_state.get("_navigation_sidebar_values", {}))
        for key in st.session_state:
            if str(key).startswith("cfg_") or key in names:
                saved[key] = st.session_state[key]
        st.session_state["_navigation_sidebar_values"] = saved


def _request_radar_pause(owner: str, run_id: str) -> None:
    for key in ("_radar_review_execution", "_radar_fragment_defer", "_radar_review_resume",
                "_force_all_favorite_refresh", "_radar_price_refresh"):
        st.session_state.pop(key, None)
    st.session_state["_radar_review_pause"] = (owner, run_id)


_MORNING_REPORT_SCHEDULE = (
    "Horas objetivo (Madrid): Stock Signal Lab a las 09:00 del día siguiente al cierre si hay cobertura. "
    "Arena prepara el informe a las 09:15 de la próxima sesión de EE. UU. y prevé enviarlo "
    "a las 09:30 si hay cobertura suficiente y se superan los controles. "
    "Si faltan datos, la espera puede prolongarse hasta las 13:30. Los horarios no garantizan la entrega."
)

_RADAR_REASONS = {
    **ENTRY_DATA_REASONS,
    "provider_unavailable": "El proveedor no entregó un histórico verificable",
    "provider_timeout": "El proveedor agotó el tiempo de espera del bloque",
    "provider_busy": "El proveedor sigue ocupado; se puede reintentar",
    "missing_completed_close": "La fuente no ha entregado el último cierre verificable",
    "analysis_unavailable": "No se pudo calcular el análisis",
    "fundamentals_incomplete": "Faltan fundamentales con cobertura suficiente",
    "reference_unavailable": "Falta el cierre verificable del índice de referencia",
    "storage_failed": "No se pudo confirmar el guardado",
}


def _render_radar_counts(review: RadarReview, tickers: tuple[str, ...], label: str) -> None:
    """Un precio verificado puede coexistir con un fallo de cálculo o de guardado."""
    total = len(tickers)
    results = [review.outcomes[ticker] for ticker in tickers if ticker in review.outcomes]
    verified = sum(result.price_verified for result in results)
    if review.mode == "prices":
        saved = sum(result.status == "price_only" for result in results)
        details = f"Precios guardados: {saved} · Sin guardar por incidencia: {len(results) - saved}"
    else:
        complete = sum(result.status == "complete" for result in results)
        partial = sum(result.status == "partial" for result in results)
        details = (
            f"Análisis completos: {complete} · Análisis parciales: {partial} · "
            f"Sin análisis por incidencia: {len(results) - complete - partial}"
        )
    st.write(
        f"**{label}: {total}** · Precios validados (fecha/unidades): {verified}  \n"
        f"{details} · Pendientes: {total - len(results)}"
    )


def _render_radar_issues(review: RadarReview) -> None:
    """Agrupa por resultado y causa sin publicar mensajes internos del proveedor."""
    groups: dict[tuple[str, str], list[str]] = {}
    for ticker in review.retryable:
        result = review.outcomes[ticker]
        status = (
            "Precio no guardado" if review.mode == "prices"
            else "Análisis parcial" if result.status == "partial"
            else "Sin análisis"
        )
        code = result.diagnostic_code or {
            "partial": "analysis_partial", "stale": "stale_close", "not_saved": "storage_failed",
        }.get(result.status, "no_data")
        reason = _RADAR_REASONS.get(code, "No se pudo verificar el resultado")
        groups.setdefault((status, reason), []).append(ticker)
    with st.expander("Ver qué ha faltado"):
        for (status, reason), tickers in groups.items():
            if len(tickers) == 1:
                st.write(f"**{status}** · {tickers[0]}: {reason}.")
            else:
                st.write(f"**{status} ({len(tickers)})** · {reason}.  \n{', '.join(tickers)}")
        if review.pending:
            st.write(f"**Pendientes de procesar ({len(review.pending)}):** {', '.join(review.pending)}")


def render_automatic_review_status(
    review: RadarReview | None, *, compatible: bool, now: datetime, working: bool = False,
    activity: str = "", favorite_tickers: frozenset[str] | None = None,
) -> None:
    """Estado del trabajo guardado; consultar esta vista no descarga mercado."""
    if review is None:
        return
    total, pending = len(review.tickers), len(review.pending)
    done = total - pending
    started = pd.Timestamp(review.started_at).tz_convert("Europe/Madrid").strftime("%d/%m · %H:%M")
    busy = review.busy(now)
    title = (
        "Revisión pausada por ti · liberando el bloque en curso" if review.paused and busy
        else "Revisión pausada por ti" if review.paused
        else "Revisión en curso" if working or busy
        else "Revisión pausada" if pending
        else "Revisión terminada con incidencias" if review.retryable
        else "Revisión terminada"
    )
    st.caption(
        f"{title} · iniciada {started} (Madrid) · {done}/{total} con resultado registrado."
    )
    if review.paused and not busy:
        st.caption("El avance confirmado se conserva. Puedes reanudarlo; el próximo cierre puede iniciar otra revisión.")
    if compatible and favorite_tickers is not None:
        favorites = tuple(t for t in review.tickers if t in favorite_tickers)
        extra = tuple(t for t in review.tickers if t not in favorite_tickers)
        _render_radar_counts(review, favorites, "Favoritas")
        if extra:
            _render_radar_counts(review, extra, "Posiciones de cartera fuera de favoritas")
    else:
        _render_radar_counts(review, review.tickers, "Empresas de esta revisión" if compatible else "Revisión anterior")
    if review.mode == "prices":
        st.caption("Esta revisión solo actualiza cierres. Los análisis anteriores se conservan; no se han recalculado.")
    elif not pending and review.retryable:
        st.warning("No quedan empresas en cola, pero faltan análisis completos. Revisa las incidencias.")
    st.caption("Son controles internos de fecha, histórico y unidades; no equivalen a un contraste independiente con otra fuente.")
    if done < total and (working or busy):
        st.progress(done / total, text=(f"Procesadas {done}/{total} · {activity}" if activity else "Avance guardado"))
    if pending or review.retryable:
        _render_radar_issues(review)
    if compatible and not (working or busy) and (pending or review.retryable):
        st.button(
            "Reanudar pendientes" if pending else "Reintentar solo las incidencias",
            icon=":material/refresh:",
            key="radar_resume_review",
            on_click=lambda: st.session_state.update(_radar_review_resume=True),
        )
    elif busy and not working:
        st.button("Comprobar avance", key="radar_check_review")
    elif not compatible:
        st.caption("Es una revisión anterior o con otros ajustes. Puedes iniciar una nueva.")


def _save_radar_checkpoint(journal, review: RadarReview) -> None:
    if not journal.save_radar_review_checkpoint(
        review.checkpoint(), expected_revision=review.revision - 1 or None,
    ):
        raise JournalStorageError("La revisión se ha actualizado desde otra pestaña.")


def _archive_completed_radar_report(journal, review: RadarReview) -> None:
    """Archive persisted closing evidence, never quotes, mail or Arena orders.

    A report-store failure is independent of the already committed review. It
    must not requeue confirmed symbols or mislabel a finished scan as paused.
    """
    if review.pending or review.mode != "analysis":
        return
    st.session_state.pop("_radar_review_report_result", None)
    try:
        result = archive_saved_close_report(journal, reference_time=datetime.now(timezone.utc),
                                            include_methods=True, defer_incomplete=True)
        st.session_state["_radar_review_report_result"] = {
            "owner": journal.owner, "run_id": review.run_id,
            "status": result.status, "session": result.session,
            "report_id": result.report_id, "authorized": result.authorized,
            "error_count": result.error_count,
        }
        st.session_state.pop("_radar_review_report_notice", None)
    except Exception as exc:
        logging.getLogger(__name__).warning("Archivo del cierre no completado: %s", type(exc).__name__)
        st.session_state["_radar_review_report_notice"] = (
            "La revisión terminó, pero no se pudo archivar el informe del cierre. "
            "Los análisis guardados se conservan. Puedes reintentar solo el informe, "
            "sin volver a consultar precios ni enviar correos."
        )


def _render_radar_report_status(journal, review: RadarReview | None, *, compatible: bool) -> None:
    """A separate, explicit archive retry; passive navigation is read-only."""
    if not review or not compatible or review.pending or review.mode != "analysis":
        return
    result = st.session_state.get("_radar_review_report_result")
    if not isinstance(result, dict) or result.get("owner") != journal.owner or result.get("run_id") != review.run_id:
        result = None
    notice = st.session_state.get("_radar_review_report_notice")
    if notice:
        st.warning(notice)
    elif result and result.get("report_id"):
        session = result.get("session") or "sin fecha verificada"
        if result.get("authorized") is True:
            st.success(f"Informe del cierre {session} archivado; supera los controles de datos de Arena.")
        else:
            st.warning(f"Informe del cierre {session} archivado con {result.get('error_count', 0)} "
                       "incidencias de datos; Arena no queda habilitada.")
        st.caption("Archivar este informe no envía correos, no levanta la pausa de Arena ni ejecuta operaciones.")
        st.link_button("Ver informe del cierre", f"?digest={result['report_id']}")
    elif result and result.get("status") == "pending_review":
        st.info("Informe de Arena pendiente: aún no ha llegado la hora de preparación "
                "o faltan datos o controles del cierre. No se confirma ningún envío.")
    elif result and result.get("status") == "empty":
        st.caption("No hay favoritas ni posiciones guardadas para preparar un informe del cierre.")
    else:
        st.caption("Puedes preparar el informe del último cierre con los análisis ya guardados, sin descargar de nuevo.")
    if st.button("Reintentar solo el informe" if notice or result else "Preparar informe con datos guardados",
                 key="radar_archive_report_retry"):
        _archive_completed_radar_report(journal, review)
        st.rerun()


def _run_radar_batch(
    journal, review: RadarReview, worker: str, *, history_days: int,
    auto_adjust: bool, strategy: StrategyConfig, alpha_vantage_key: str = "",
    progress_callback=None,
) -> RadarReview:
    """Download, calculate and save just the claimed batch before yielding."""
    if review.sessions is not None:
        state = st.session_state
        reader = state.get("_radar_close_reader")
        if not isinstance(reader, tuple) or reader[0] != review.run_id:
            reader = (review.run_id, RadarInputReader(journal, now=review.started_at,
                      history_days=history_days, auto_adjust=auto_adjust))
            state["_radar_close_reader"] = reader
        checkpoint, observed = run_close_batch(
            journal, review, reader[1], strategy=strategy, worker=worker,
            now=lambda: datetime.now(timezone.utc), progress=progress_callback,
        )
        state["market_data"] = {**state.get("market_data", {}), **observed.prices}
        if review.mode == "analysis":
            state["fundamental_data"] = {**state.get("fundamental_data", {}), **observed.fundamentals}
            state["reference_data"] = {**state.get("reference_data", {}), **reader[1].references}
        state["_market_view_revision"] = state.get("_market_view_revision", 0) + 1
        state["_view_data_revision"] = state.get("_view_data_revision", 0) + 1
        state.pop("download_errors", None)
        return checkpoint
    claimed = review.claim(worker, datetime.now(timezone.utc))
    _save_radar_checkpoint(journal, claimed)
    batch = claimed.pending[:RADAR_BATCH_SIZE]
    committed = False
    try:
        def report_progress(symbol: str, stage: str) -> None:
            nonlocal claimed
            # Fence a worker that lost its lease before more IO or snapshots.
            # Renew at phase boundaries, not by widening the recovery timeout.
            observed = datetime.now(timezone.utc)
            if claimed.lease_until is not None and observed >= claimed.lease_until - timedelta(minutes=2):
                renewed = claimed.claim(worker, observed)
                _save_radar_checkpoint(journal, renewed)
                claimed = renewed
            if progress_callback is not None:
                progress_callback(symbol, stage)

        clock = pd.Timestamp(claimed.started_at)
        end = clock.tz_convert("Europe/Madrid").date()
        run_references = st.session_state.get("_radar_review_references")
        if not isinstance(run_references, dict) or run_references.get("run_id") != claimed.run_id:
            run_references = {"run_id": claimed.run_id, "symbols": set(), "frames": {}, "token": worker}
            st.session_state["_radar_review_references"] = run_references
        references = run_references.setdefault("frames", {})
        refreshed = load_market_data(
            list(batch), end - timedelta(days=history_days), end, auto_adjust, alpha_vantage_key,
            fundamental_tickers=set(batch), merge_existing=True, refresh_fundamentals=True,
            price_refresh_token=run_references["token"], review_clock=clock,
            review_reference_attempts=run_references["symbols"],
            review_reference_data=references,
            show_progress=False,
            progress_callback=report_progress,
        )
        stale = set(st.session_state.get("_last_price_refresh", {}).get("stale", []))
        diagnostics = st.session_state.get("_last_price_refresh", {}).get("diagnostics", {})
        raw_prices = st.session_state.get("market_data", {})
        raw_fundamentals = st.session_state.get("fundamental_data", {})
        prices = {ticker: raw_prices[ticker] for ticker in batch if ticker in refreshed}
        fundamentals = {ticker: raw_fundamentals.get(ticker, {}) for ticker in prices}
        report_progress("", "Calculando análisis del bloque")
        prepared, summary, fundamental_results, valuations, relatives, risks, opportunities = (
            _analysis_view_context(prices, fundamentals, references, strategy, journal,
                                   align_reference_dates=True)
        )
        policies = {
            str(row["Ticker"]): row["Política de análisis"]
            for row in summary
            if row.get("Ticker") and isinstance(row.get("Política de análisis"), dict)
        }
        dates = {}
        for row in summary:
            ticker = str(row.get("Ticker") or "")
            if ticker not in prices or ticker not in prepared or row.get("Fecha") is None:
                continue
            observed = pd.Timestamp(row["Fecha"]).date()
            if observed == pd.Timestamp(prices[ticker].index[-1]).date():
                dates[ticker] = observed.isoformat()
        # Renew before touching snapshots. If another worker took over an
        # expired claim, the compare-and-swap stops this worker before writes.
        renewed = claimed.claim(worker, datetime.now(timezone.utc))
        _save_radar_checkpoint(journal, renewed)
        claimed = renewed
        saved: set[str] = set()
        if dates:
            report_progress("", "Guardando resultados del bloque")
            sessions = sorted(set(dates.values()))
            pages = [
                journal.list_analysis_snapshots_for_sessions(sessions[offset:offset + 5], tickers=tuple(dates))
                for offset in range(0, len(sessions), 5)
            ]
            if any(page.attrs.get("possibly_truncated") for page in pages):
                raise JournalStorageError("El historial acotado no se pudo verificar completo.")
            observations = pd.concat(pages, ignore_index=True)
            result = persist_analysis_batch_snapshots(
                journal, dates, prepared, fundamental_results, valuations, relatives, risks,
                opportunities, strategy, policy_snapshots=policies,
                existing_snapshots=observations,
            )
            saved = set(result.saved_tickers) | set(result.existing_tickers)
        outcomes = {}
        for ticker in batch:
            price_confirmed = bool(ticker in refreshed and ticker in prepared
                                   and normalized_quote_currency_verified(prepared[ticker]))
            if ticker not in dates:
                verified_date = (pd.Timestamp(raw_prices[ticker].index[-1]).date().isoformat()
                                 if ticker in refreshed and ticker in raw_prices else None)
                outcomes[ticker] = RadarOutcome(
                    "stale" if ticker in stale else "no_data", price_date=verified_date,
                    diagnostic_code=("stale_close" if ticker in stale else
                                     "analysis_unavailable" if verified_date else
                                     diagnostics.get(ticker, "provider_unavailable")),
                    price_verified=bool(price_confirmed and verified_date),
                )
            elif ticker not in saved:
                outcomes[ticker] = RadarOutcome("not_saved", price_date=dates[ticker],
                                               diagnostic_code="storage_failed", price_verified=price_confirmed)
            else:
                status = growth_fundamental_status(fundamentals.get(ticker))
                policy = policies.get(ticker, {})
                complete = price_confirmed and status == "complete" and benchmark_for_ticker(ticker) in references and all(
                    policy.get(method, {}).get("data_status") == "complete"
                    for method in ("primary", "comparative")
                )
                outcomes[ticker] = RadarOutcome(
                    "complete" if complete else "partial",
                    status, dates[ticker], policy.get("snapshot_id") or None,
                    diagnostic_code=(None if complete else
                                     "currency_unverified" if not price_confirmed else
                                     "fundamentals_incomplete" if status != "complete" else
                                     "reference_unavailable" if benchmark_for_ticker(ticker) not in references else
                                     "analysis_partial"),
                    price_verified=price_confirmed,
                )
        checkpoint = claimed.release(outcomes)
        _save_radar_checkpoint(journal, checkpoint)
        committed = True
        return checkpoint
    finally:
        # Streamlit interrupts a page switch with a BaseException. Release the
        # unfinished batch as well as on ordinary errors; CAS protects another
        # worker if the lease already expired. Confirmed batches stay saved.
        if not committed:
            try:
                release_interrupted_block(journal, claimed)
            except (JournalStorageError, ValueError, AttributeError):
                pass


def _radar_review_step(
    journal, universe: list[str], *, strategy: StrategyConfig, history_days: int, auto_adjust: bool,
    alpha_vantage_key: str = "",
    allow_work: bool = True,
    max_batches: int | None = None,
    continue_review: bool = False,
    progress_slot=None,
    close_cycle: bool = False,
    favorite_tickers: frozenset[str] | None = None,
) -> tuple[RadarReview | None, bool]:
    """Read progress on navigation; work only after explicit start/resume."""
    now = datetime.now(timezone.utc)
    context = sha256(json.dumps(
        [sorted(universe), asdict(strategy), history_days, auto_adjust,
         "radar-price-metadata-v2"],
        sort_keys=True, default=str,
    ).encode()).hexdigest()
    price_requested = allow_work and bool(st.session_state.pop("_radar_price_refresh", False))
    start_requested = allow_work and (bool(st.session_state.pop("_force_all_favorite_refresh", False))
                                      or price_requested)
    resume_requested = allow_work and (
        bool(st.session_state.pop("_radar_review_resume", False)) or continue_review)
    stop_requested = st.session_state.pop("_radar_review_pause", None) if allow_work else None
    review = None
    compatible = False
    try:
        review = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
        mode = "prices" if price_requested else "analysis" if start_requested else review.mode if review else "analysis"
        def matches(value):
            if not value:
                return False
            if value.sessions is None:
                return not (close_cycle and start_requested) and value.compatible(context, now)
            settings = radar_context(strategy, history_days,
                                     True if mode == "prices" else auto_adjust, mode)
            return (value.context == settings and set(value.tickers) == set(universe)
                    and (continue_review or value.sessions == published_sessions(universe, now)))
        compatible = matches(review)
        if stop_requested:
            if review and stop_requested == (journal.owner, review.run_id):
                review = pause_cycle(journal, review.run_id, now)
            return review, matches(review)
        if review and review.paused and continue_review:
            return review, compatible
        if start_requested or resume_requested:
            st.session_state.pop("_radar_review_notice", None)
            if review and review.busy(now):
                st.info("Ya hay una revisión en curso. El avance queda guardado por bloques.")
                return review, compatible
            if not universe:
                st.info("No hay favoritas ni posiciones que revisar.")
                return review, compatible
            if resume_requested and not compatible:
                st.info("Inicia una revisión nueva: la lista, los ajustes o la fecha han cambiado.")
                return review, compatible
            if review and review.paused and compatible:
                resumed = review.resume(now)
                _save_radar_checkpoint(journal, resumed)
                review = resumed
            if close_cycle and start_requested:
                review = new_cycle(journal, review, universe, now=now, strategy=strategy,
                    history_days=history_days, auto_adjust=True if mode == "prices" else auto_adjust,
                    mode=mode, refresh=True)
                compatible = matches(review)
            elif not compatible or (start_requested and not review.pending):
                candidate = RadarReview.start(
                    universe, context, now, revision=review.revision + 1 if review else 1,
                )
                _save_radar_checkpoint(journal, candidate)
                review = candidate
                compatible = True
            elif resume_requested and not continue_review and not review.pending and review.retryable:
                candidate = review.retry(now)
                _save_radar_checkpoint(journal, candidate)
                review = candidate
                st.session_state.pop("_radar_review_references", None)
                st.session_state.pop("_radar_close_reader", None)
        if not (start_requested or resume_requested) or not compatible or review.paused or not review.pending:
            return review, compatible
        if max_batches == 0:
            return review, compatible
        worker = uuid4().hex
        progress = progress_slot if progress_slot is not None else st.empty()
        processed = 0
        # The web worker uses one batch per fragment tick. Direct/offline callers
        # can still drain the explicitly requested queue in a single call.
        while review.pending:
            def show_progress(symbol: str = "", stage: str = "Preparando siguiente bloque") -> None:
                progress.empty()
                activity = f"{stage}: {symbol}" if symbol else stage
                st.session_state["_radar_review_last_activity"] = activity
                with progress.container():
                    render_automatic_review_status(review, compatible=True,
                        now=datetime.now(timezone.utc), working=True, activity=activity,
                        favorite_tickers=favorite_tickers)
            show_progress()
            review = _run_radar_batch(
                journal, review, worker, history_days=history_days,
                auto_adjust=True if review.mode == "prices" else auto_adjust,
                strategy=strategy, alpha_vantage_key=alpha_vantage_key,
                progress_callback=show_progress,
            )
            processed += 1
            if max_batches is not None and processed >= max_batches:
                break
        if progress_slot is None:
            progress.empty()
        if processed and not review.pending:
            _archive_completed_radar_report(journal, review)
        return review, True
    except Exception as exc:
        if stop_requested:
            st.warning("No se pudo confirmar la pausa. El avance confirmado se conserva; vuelve a comprobarlo.")
        elif start_requested or resume_requested:
            logging.getLogger(__name__).warning("Revisión de Radar pausada: %s", type(exc).__name__)
            activity = st.session_state.get("_radar_review_last_activity", "Preparando la revisión")
            reason = "Conflicto de guardado" if isinstance(exc, JournalStorageError) else "No se pudo completar el bloque"
            notice = (f"Revisión pausada: {reason.lower()}. Última etapa: {activity}. "
                      "Los bloques confirmados se conservan; puedes reanudar lo pendiente.")
            st.session_state["_radar_review_notice"] = notice
            st.warning(notice)
        elif hasattr(journal, "get_radar_review_checkpoint"):
            st.caption("No se pudo consultar el progreso guardado del Radar.")
        return review, compatible if review is not None else False


@contextmanager
def _analysis_result_surface(enabled: bool):
    """One replaceable surface for saved results and live review progress.

    Clear the previous surface before blocking provider IO. Merely creating a
    new progress placeholder leaves the prior page visible as stale DOM.
    """
    if not enabled:
        yield
        return
    surface = st.empty()
    surface.empty()
    with surface.container():
        yield


@st.fragment(run_every=1.0)
def _radar_review_fragment(
    journal, universe, *, strategy, history_days, auto_adjust, alpha_vantage_key="",
    favorite_tickers: frozenset[str] | None = None,
) -> None:
    """Only an explicitly armed, visible Radar processes one durable batch.

    The full page renders a progress-only state and finishes before the first
    provider call. Native fragment cleanup then owns subsequent updates; saved
    result cards are never kept on a long-running full-page script.
    """
    execution = st.session_state.get("_radar_review_execution")
    if not execution or execution.get("owner") != journal.owner:
        return
    review, compatible = _radar_review_step(
        journal, universe, strategy=strategy, history_days=history_days,
        auto_adjust=auto_adjust, alpha_vantage_key=alpha_vantage_key, allow_work=False,
    )
    if (not review or not compatible or execution.get("run_id") != review.run_id
            or not review.pending or review.paused or review.busy(datetime.now(timezone.utc))):
        st.session_state.pop("_radar_review_execution", None)
        st.rerun()
    slot = st.empty()
    if st.session_state.pop("_radar_fragment_defer", False):
        with slot.container():
            render_automatic_review_status(review, compatible=True,
                now=datetime.now(timezone.utc), working=True, activity="Preparando primer bloque",
                favorite_tickers=favorite_tickers)
        return
    revision = review.revision
    review, compatible = _radar_review_step(
        journal, universe, strategy=strategy, history_days=history_days,
        auto_adjust=auto_adjust, alpha_vantage_key=alpha_vantage_key,
        continue_review=True, max_batches=1, progress_slot=slot,
        favorite_tickers=favorite_tickers,
    )
    if (not review or not compatible or not review.pending or review.paused
            or st.session_state.get("_radar_review_notice") or review.revision == revision):
        st.session_state.pop("_radar_review_execution", None)
        st.rerun()
    with slot.container():
        render_automatic_review_status(review, compatible=True,
            now=datetime.now(timezone.utc), working=True, activity="Bloque guardado; preparando el siguiente",
            favorite_tickers=favorite_tickers)


def _bind_radar_execution_view(view: str) -> None:
    """Leaving the explicit work view never arms downloads in another view."""
    execution = st.session_state.get("_radar_review_execution")
    if execution and execution.get("view") != view:
        st.session_state.pop("_radar_review_execution", None)
        st.session_state.pop("_radar_fragment_defer", None)


@st.fragment(run_every=1.0)
def _show_paused_radar_progress(
    journal, run_id: str, *, compatible: bool, favorite_tickers: frozenset[str] | None = None,
) -> None:
    """Check lease release without reopening the paused download sequence."""
    try:
        current = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    except (JournalStorageError, ValueError):
        st.caption("La pausa se conservó; no se pudo comprobar si ya se liberó el bloque.")
        return
    now = datetime.now(timezone.utc)
    if not current or current.run_id != run_id or not current.paused or not current.busy(now):
        st.rerun()
    render_automatic_review_status(current, compatible=compatible, now=now, favorite_tickers=favorite_tickers)


def render_market_data_status(
    raw_data: dict[str, pd.DataFrame],
    favorite_tickers: list[str],
    *,
    show_refresh: bool = True,
) -> None:
    """Hace visible la frescura del mercado en todas las vistas de análisis."""

    rows = market_data_freshness_rows(raw_data)
    if not rows:
        st.warning(
            "Precios sin cargar. El Radar conserva tus favoritas, pero ninguna lectura "
            "es actual hasta pulsar «Actualizar ahora»."
        )
        if favorite_tickers and show_refresh:
            st.button(
                "Actualizar ahora todas mis favoritas",
                icon=":material/refresh:",
                width="stretch",
                key="force_all_favorite_refresh_empty",
                on_click=_request_all_favorite_refresh,
            )
        return

    market_dates = [row["Última vela"] for row in rows]
    loaded = {str(row["Ticker"]) for row in rows}
    favorite_set = {
        resolve_analysis_ticker(ticker)
        for ticker in favorite_tickers
        if str(ticker).strip()
    }
    favorite_loaded = len(loaded.intersection(favorite_set))
    latest_market_date = max(market_dates)
    oldest_market_date = min(market_dates)
    current_refresh = dict(st.session_state.get("_last_price_refresh", {}) or {})
    failed = list(current_refresh.get("failed", []) or [])

    with st.container(border=True):
        status_a, status_b, status_c = st.columns(3)
        status_a.metric("Precios cargados", len(rows))
        status_b.metric("Última vela disponible", latest_market_date.strftime("%d/%m/%Y"))
        status_c.metric(
            "Favoritas con precio",
            f"{favorite_loaded}/{len(favorite_set)}" if favorite_set else "0/0",
        )
        if oldest_market_date != latest_market_date:
            st.warning(
                "No todas las empresas tienen la misma fecha de mercado: "
                f"desde {oldest_market_date:%d/%m/%Y} hasta "
                f"{latest_market_date:%d/%m/%Y}."
            )
        elif failed:
            st.warning(
                "La última actualización no pudo completar: " + ", ".join(failed)
            )
        else:
            st.caption(
                "La fecha de la vela indica el dato utilizado. La hora de descarga y "
                "el proveedor se pueden comprobar empresa por empresa."
            )
        with st.popover("Comprobar fecha y proveedor", icon=":material/schedule:"):
            st.dataframe(
                pd.DataFrame(rows),
                hide_index=True,
                width="stretch",
                column_config={
                    "Última vela": st.column_config.DateColumn(format="DD/MM/YYYY"),
                },
            )
        if favorite_set and show_refresh:
            st.button(
                "Actualizar ahora todas mis favoritas",
                icon=":material/refresh:",
                width="stretch",
                key="force_all_favorite_refresh",
                on_click=_request_all_favorite_refresh,
                help="Consulta los últimos cierres y guarda el avance después de cada bloque.",
            )


def render_page_intro(eyebrow: str, title: str, description: str) -> None:
    """Cabecera breve y consistente para distinguir cada herramienta."""

    st.markdown(
        f"""
        <section class="ssl-page-intro">
            <div class="ssl-page-intro-copy">
                <span>{html.escape(eyebrow)}</span>
                <h2>{html.escape(title)}</h2>
                <p>{html.escape(description)}</p>
            </div>
            {icon_html(contextual_icon(eyebrow, title), 'ssl-page-intro-icon')}
        </section>
        """,
        unsafe_allow_html=True,
    )


def render_decision_strip(
    action: str,
    reasons: list[str] | tuple[str, ...],
    *,
    data_note: str,
    position_note: str = "",
) -> None:
    """Resume una lectura en el mismo orden mental en todas las empresas."""

    concise_reasons = [
        str(reason).strip() for reason in reasons if str(reason).strip()
    ][:3]
    with st.container(border=True):
        decision_col, context_col = st.columns([1, 2])
        with decision_col:
            st.caption("QUÉ HACER AHORA")
            st.markdown(f"### {action}")
            if position_note:
                st.caption(position_note)
        with context_col:
            st.caption("POR QUÉ")
            if concise_reasons:
                st.write(" · ".join(concise_reasons))
            else:
                st.write("Faltan factores suficientes para justificar una actuación.")
            st.caption(data_note)


def render_subnavigation(
    label: str,
    options: list[str],
    *,
    key: str,
    format_func=None,
    on_change=None,
) -> str:
    """Mantiene todos los submenús en la misma franja visual."""

    with st.container(key=f"section_subnavigation_{key}"):
        selected = st.segmented_control(
            label,
            options,
            key=key,
            required=True,
            label_visibility="collapsed",
            format_func=format_func,
            on_change=on_change,
        )
    return str(selected or options[0])


def render_opportunity_cards(
    summary: list[dict[str, object]],
    *,
    limit: int = 6,
    key_prefix: str = "opportunity_card",
) -> None:
    if not summary:
        return
    ordered = sorted(
        summary,
        key=lambda row: (
            _numeric_score(row.get("Oportunidad")) or -1,
            _numeric_score(row.get("Momento entrada")) or -1,
        ),
        reverse=True,
    )[:limit]
    columns = st.columns(3)
    for index, row in enumerate(ordered):
        raw_ticker = str(row.get("Ticker") or "N/D")
        ticker = html.escape(raw_ticker)
        label = str(row.get("Lectura conjunta") or row.get("Estado") or "Sin lectura")
        entry = html.escape(str(row.get("Lectura entrada") or "Sin lectura"))
        position_label = str(row.get("Si ya la tienes") or "Sin posición")
        tone = signal_tone(label)
        close = _numeric_score(row.get("Cierre"))
        close_text = f"{close:,.2f}" if close is not None else "N/D"
        date_value = html.escape(str(row.get("Fecha") or "Sin fecha"))
        confidence = _numeric_score(row.get("Confianza datos"))
        data_text = (
            f"Cobertura {confidence:.0f}%"
            if confidence is not None
            else str(row.get("Comprobación") or "Pendiente de actualizar")
        )
        with columns[index % len(columns)]:
            with st.container(border=True):
                st.markdown(
                    f"""
                    <div class="ssl-card-top">
                        <span class="ssl-ticker">{ticker}</span>
                        <span class="ssl-badge ssl-{tone}">Global: {html.escape(label)}</span>
                    </div>
                    <div class="ssl-card-footer"><strong>Técnico: {entry}</strong></div>
                    <div class="ssl-score-row">
                        <div class="ssl-score"><span>Atractivo global</span><strong>{_score_text(row.get("Oportunidad"))}/100</strong></div>
                        <div class="ssl-score"><span>Calidad</span><strong>{_score_text(row.get("Calidad empresa"))}</strong></div>
                        <div class="ssl-score"><span>Momento técnico</span><strong>{_score_text(row.get("Momento entrada"))}</strong></div>
                    </div>
                    <div class="ssl-card-footer"><span>Cierre {close_text}</span><span>Si la tienes: {html.escape(position_label)}</span></div>
                    <div class="ssl-card-footer"><span>{html.escape(data_text)}</span><span>{date_value}</span></div>
                    """,
                    unsafe_allow_html=True,
                )
                st.button(
                    f"Ver análisis de {raw_ticker}",
                    key=f"{key_prefix}_{index}_{raw_ticker}",
                    width="stretch",
                    on_click=_open_ticker_analysis,
                    args=(raw_ticker,),
                )


def _valuation_market_data(prepared):
    return valuation_frames(prepared, st.session_state.get("_cached_market_quotes", {}))


@st.fragment(run_every=3600)
def _refresh_saved_market_on_timer(journal):
    if poll_saved_market_revision(journal, st.session_state):
        st.rerun(scope="app")


def _portfolio_snapshot(
    journal: object,
    prepared: dict[str, pd.DataFrame],
    fx_snapshot: FxSnapshot,
    *, use_indicative: bool = True,
) -> tuple[pd.DataFrame, object]:
    operations = journal.list_operations()
    positions = calculate_open_positions(operations)
    latest_prices, _ = recent_market_prices(_valuation_market_data(prepared) if use_indicative else prepared)
    return build_position_dashboard(
        operations,
        positions,
        latest_prices,
        fx_snapshot.rates_per_eur,
        sell_fee_eur=1.0,
    )


_ROTATION_EXCLUDED_ASSET_TERMS = (
    "civislend",
    "segofactoring",
    "sego factoring",
    "crowdlending",
)


def _rotation_excluded_asset_mask(snapshot: pd.DataFrame) -> pd.Series:
    """Marca inversiones ilíquidas que nunca deben entrar en el motor bursátil."""

    if snapshot.empty:
        return pd.Series(False, index=snapshot.index, dtype=bool)
    description = pd.Series("", index=snapshot.index, dtype=str)
    for column in ("platform", "asset_name", "asset_type", "portfolio_block"):
        if column in snapshot:
            description = description.str.cat(
                snapshot[column].fillna("").astype(str), sep=" "
            )
    pattern = "|".join(_ROTATION_EXCLUDED_ASSET_TERMS)
    return description.str.casefold().str.contains(pattern, regex=True, na=False)


def _rotation_eligible_snapshot(snapshot: pd.DataFrame) -> pd.DataFrame:
    """Conserva el snapshot, salvo alternativas explícitamente no rotables."""

    if snapshot.empty:
        return snapshot.copy()
    return snapshot.loc[~_rotation_excluded_asset_mask(snapshot)].copy()


def _current_rotation_tickers(
    dashboard: pd.DataFrame,
    reconciled_snapshot: pd.DataFrame,
) -> list[str]:
    """Tickers realmente abiertos tras reconciliar fotografía y operaciones."""

    values: list[str] = []
    eligible = _rotation_eligible_snapshot(reconciled_snapshot)
    # La presencia del esquema de fotografía indica que la reconciliación ya es
    # autoritativa, aunque no queden filas (por ejemplo, tras vender la última
    # posición). En ese caso no debemos resucitar valores desde un dashboard viejo.
    if "analysis_ticker" in eligible.columns:
        rows = eligible
        if "value_eur" in rows:
            values_eur = pd.to_numeric(rows["value_eur"], errors="coerce")
            rows = rows.loc[values_eur.isna() | (values_eur > 0)]
        values.extend(rows["analysis_ticker"].fillna("").astype(str).tolist())
    elif not dashboard.empty and "ticker" in dashboard:
        rows = dashboard
        if "quantity" in rows:
            quantities = pd.to_numeric(rows["quantity"], errors="coerce")
            rows = rows.loc[quantities.isna() | (quantities > 0)]
        values.extend(rows["ticker"].fillna("").astype(str).tolist())
    return list(
        dict.fromkeys(
            resolve_analysis_ticker(value)
            for value in values
            if str(value).strip()
        )
    )


def _portfolio_tracking_tickers(journal: object, *, strict: bool = False) -> list[str]:
    """Devuelve posiciones vigentes sin resucitar ventas ni alternativas."""

    positions = pd.DataFrame()
    try:
        positions = journal.open_positions()
    except (JournalStorageError, AttributeError, ValueError):
        if strict:
            raise

    operations = pd.DataFrame()
    if hasattr(journal, "list_operations"):
        try:
            operations = journal.list_operations()
        except (JournalStorageError, AttributeError, ValueError):
            if strict:
                raise

    latest = pd.DataFrame()
    has_snapshot = False
    if hasattr(journal, "list_portfolio_snapshot_positions"):
        try:
            stored = journal.list_portfolio_snapshot_positions()
            has_snapshot = not stored.empty
            if has_snapshot:
                latest, _ = latest_portfolio_snapshot(stored)
        except (JournalStorageError, AttributeError, ValueError):
            if strict:
                raise

    if has_snapshot:
        # La foto completa manda sobre operaciones anteriores. Sólo los movimientos
        # posteriores pueden añadir, reducir o cerrar sus tickers.
        current = (
            reconcile_current_portfolio(latest, operations, positions)
            if not operations.empty
            else latest
        )
        eligible = _rotation_eligible_snapshot(current)
        values = (
            eligible["analysis_ticker"].fillna("").astype(str).tolist()
            if "analysis_ticker" in eligible
            else []
        )
    else:
        values = (
            positions["ticker"].fillna("").astype(str).tolist()
            if "ticker" in positions
            else []
        )
    return list(
        dict.fromkeys(
            resolve_analysis_ticker(ticker)
            for ticker in values
            if str(ticker).strip()
        )
    )


def _paper_tracking_tickers(journal: object) -> list[str]:
    """Mantiene valorables estrategia, referencia inicial y órdenes pendientes."""

    required = ("list_paper_simulations", "list_paper_daily_runs")
    if not all(hasattr(journal, method) for method in required):
        return []
    try:
        simulations = journal.list_paper_simulations(status="active")
        if simulations.empty:
            return []
        simulation = simulations.sort_values(["start_date", "id"]).iloc[-1].to_dict()
        runs = journal.list_paper_daily_runs(int(simulation["id"]))
        initial = _paper_json_value(simulation.get("initial_positions_json"), [])
        payloads = [initial if isinstance(initial, list) else []]
        if not runs.empty:
            latest = runs.sort_values(["market_date", "id"]).iloc[-1].to_dict()
            current = _paper_json_value(latest.get("positions_after_json"), [])
            payloads.append(current if isinstance(current, list) else [])
            filled_ids: set[str] = set()
            for value in runs.get("executed_actions_json", []):
                executed = _paper_json_value(value, [])
                if not isinstance(executed, list):
                    continue
                filled_ids.update(
                    str(item.get("order_id"))
                    for item in executed
                    if isinstance(item, dict) and item.get("order_id")
                )
            payloads.append(
                [
                    {"ticker": order.ticker}
                    for order in _paper_pending_orders(runs)
                    if order.status == "pending" and order.id not in filled_ids
                ]
            )
    except (JournalStorageError, AttributeError, TypeError, ValueError, KeyError):
        return []
    return list(
        dict.fromkeys(
            resolve_analysis_ticker(str(row.get("ticker") or ""))
            for payload in payloads
            for row in payload
            if isinstance(row, dict)
            and str(row.get("ticker") or "").strip()
            and str(row.get("valuation_mode") or "market").strip().lower()
            != "frozen"
        )
    )


def _request_portfolio_market_refresh() -> None:
    """Solicita una descarga nueva desde Inicio o Cartera en el siguiente rerun."""
    st.session_state.pop("_ssl_session_journal_reads", None)
    invalidate_view_cache(st.session_state)

    st.session_state["_portfolio_market_refresh_requested"] = True


def _portfolio_allocations(
    dashboard: pd.DataFrame,
    snapshot: pd.DataFrame,
) -> dict[str, float]:
    """Devuelve pesos aproximados sin sumar dos veces operaciones y fotografía."""

    if not snapshot.empty and {"analysis_ticker", "value_eur"}.issubset(snapshot.columns):
        listed = _rotation_eligible_snapshot(snapshot)
        listed["analysis_ticker"] = (
            listed["analysis_ticker"].fillna("").astype(str).str.strip().str.upper()
        )
        listed["analysis_ticker"] = listed["analysis_ticker"].map(
            lambda ticker: resolve_analysis_ticker(ticker) if ticker else ""
        )
        listed["value_eur"] = pd.to_numeric(listed["value_eur"], errors="coerce")
        # El mapa de rotación utiliza el peso dentro de la cartera cotizada.
        # Efectivo, fondos manuales, Civislend y Segofactoring siguen contando
        # para patrimonio, pero no diluyen la concentración de las acciones.
        analyzable = listed.loc[listed["analysis_ticker"] != ""].copy()
        total = float(analyzable["value_eur"].fillna(0.0).sum())
        if total > 0:
            grouped = analyzable.groupby("analysis_ticker")["value_eur"].sum()
            return {
                str(ticker): float(value) / total * 100.0
                for ticker, value in grouped.items()
                if pd.notna(value)
            }
    if not dashboard.empty and {"ticker", "allocation_pct"}.issubset(dashboard.columns):
        return {
            str(row.ticker).strip().upper(): float(row.allocation_pct)
            for row in dashboard.itertuples(index=False)
            if pd.notna(row.allocation_pct)
        }
    return {}


def _favorite_rotation_tickers(
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
) -> list[str]:
    """Universo explícito que puede recibir capital desde la portada."""

    values: list[str] = []
    for frame in (private_favorites, group_favorites):
        if frame.empty or "ticker" not in frame:
            continue
        values.extend(frame["ticker"].fillna("").astype(str).tolist())
    return list(
        dict.fromkeys(
            resolve_analysis_ticker(value)
            for value in values
            if str(value).strip()
        )
    )


def _merge_saved_analysis_summary(
    live_summary: list[dict[str, object]],
    journal: object,
    relevant_tickers: list[str],
) -> list[dict[str, object]]:
    """Completa el radar con la última fotografía profunda, sin fingir frescura."""

    rows = {
        str(row.get("Ticker") or "").strip().upper(): dict(row)
        for row in live_summary
        if str(row.get("Ticker") or "").strip()
    }
    if not hasattr(journal, "list_analysis_snapshots"):
        return list(rows.values())
    try:
        snapshots = journal.list_analysis_snapshots()
    except (JournalStorageError, AttributeError, ValueError):
        return list(rows.values())
    if snapshots.empty or "ticker" not in snapshots:
        return list(rows.values())
    frame = snapshots.copy()
    frame["ticker"] = frame["ticker"].fillna("").astype(str).str.strip().str.upper()
    frame["analyzed_at_parsed"] = pd.to_datetime(
        frame.get("analyzed_at"), errors="coerce"
    )
    canonical_scores = [
        "company_score",
        "entry_score",
        "valuation_score",
        "relative_score",
        "risk_score",
    ]
    if not set(canonical_scores).issubset(frame.columns):
        return list(rows.values())
    canonical_mask = pd.Series(True, index=frame.index)
    for column in canonical_scores:
        canonical_mask &= pd.to_numeric(frame[column], errors="coerce").notna()
    if "position_label" in frame:
        canonical_mask &= ~frame["position_label"].fillna("").astype(str).str.casefold().eq(
            "plan mensual"
        )
    frame = frame.loc[canonical_mask]
    if frame.empty:
        return list(rows.values())
    frame = frame.sort_values("analyzed_at_parsed", ascending=False).drop_duplicates(
        "ticker", keep="first"
    )
    relevant = set(relevant_tickers)
    mappings = {
        "opportunity_score": "Oportunidad",
        "confidence_pct": "Confianza datos",
        "company_score": "Calidad empresa",
        "entry_score": "Momento entrada",
        "valuation_score": "Valoración",
        "relative_score": "Fuerza relativa",
        "risk_score": "Riesgo controlado",
        "opportunity_label": "Lectura conjunta",
        "entry_label": "Lectura entrada",
        "position_label": "Si ya la tienes",
        "price": "Cierre",
        "sector": "Sector",
    }
    for snapshot in frame.to_dict("records"):
        ticker = str(snapshot.get("ticker") or "").strip().upper()
        if not ticker or ticker not in relevant:
            continue
        target = rows.setdefault(ticker, {"Ticker": ticker})
        used_saved = False
        used_saved_scores = False
        for source_column, target_column in mappings.items():
            current = target.get(target_column)
            missing = current is None or (
                not isinstance(current, str) and pd.isna(current)
            ) or current == ""
            saved = snapshot.get(source_column)
            if missing and saved is not None and not pd.isna(saved) and saved != "":
                target[target_column] = saved
                used_saved = True
                used_saved_scores = used_saved_scores or source_column in {
                    "opportunity_score",
                    "company_score",
                    "entry_score",
                    "valuation_score",
                    "relative_score",
                    "risk_score",
                }
        if used_saved:
            analyzed_at = snapshot.get("analyzed_at_parsed")
            saved_date = (
                pd.Timestamp(analyzed_at).date()
                if analyzed_at is not None and not pd.isna(analyzed_at)
                else None
            )
            target["Fecha análisis profundo"] = saved_date
            if used_saved_scores:
                # La fecha y la confianza de los factores rellenados deben ser las
                # de la fotografía profunda, no las del último precio. Las filas
                # históricas anteriores a confidence_pct conservan un 70 prudente.
                target["Fecha"] = saved_date
                saved_confidence = pd.to_numeric(
                    pd.Series([snapshot.get("confidence_pct")]), errors="coerce"
                ).iloc[0]
                if pd.isna(saved_confidence):
                    saved_confidence = 70.0
                current_confidence = pd.to_numeric(
                    pd.Series([target.get("Confianza datos")]), errors="coerce"
                ).iloc[0]
                target["Confianza datos"] = (
                    min(float(current_confidence), float(saved_confidence))
                    if pd.notna(current_confidence)
                    else float(saved_confidence)
                )
            target["Origen análisis"] = "Último análisis profundo guardado"
    return list(rows.values())


def _render_rotation_dashboard(
    dashboard: RotationDashboard,
    candidate_diagnostic: dict[str, object] | None = None,
) -> None:
    """Portada compacta: cartera, cambios que merecen estudio y favoritas."""

    st.markdown("### Mapa de cartera cotizada")
    st.caption(
        f"{dashboard.policy.cadence} Los colores son estados de trabajo, no órdenes. "
        "Rojo exige revisar la tesis; azul exige validar precio, peso y evento antes de comprar."
    )
    legend = " · ".join(
        f"{symbol} **{color}** {ROTATION_COLORS[color]['meaning']}"
        for color, symbol in (
            ("Azul", "🔵"),
            ("Verde", "🟢"),
            ("Amarillo", "🟡"),
            ("Naranja", "🟠"),
            ("Rojo", "🔴"),
            ("Gris", "⚪"),
        )
    )
    st.markdown(legend)

    position_rows = list(dashboard.positions)
    candidate_rows = list(dashboard.candidates)
    switch_rows = list(dashboard.switches)
    color_symbols = {
        "Azul": "🔵 Azul",
        "Verde": "🟢 Verde",
        "Amarillo": "🟡 Amarillo",
        "Naranja": "🟠 Naranja",
        "Rojo": "🔴 Rojo",
        "Gris": "⚪ Gris",
    }
    metrics = st.columns(4)
    metrics[0].metric("Posiciones cotizadas", len(position_rows))
    metrics[1].metric(
        "Mantener / ampliar",
        sum(row["Color"] in {"Verde", "Azul"} for row in position_rows),
    )
    metrics[2].metric(
        "Revisar",
        sum(row["Color"] in {"Naranja", "Rojo"} for row in position_rows),
    )
    diagnostic = dict(candidate_diagnostic or {})
    blue_total = int(
        diagnostic.get("blue")
        if diagnostic.get("blue") is not None
        else sum(row["Color"] == "Azul" for row in candidate_rows)
    )
    candidate_total = int(
        diagnostic.get("candidate_total")
        if diagnostic.get("candidate_total") is not None
        else len(candidate_rows)
    )
    metrics[3].metric("Favoritas azules", f"{blue_total}/{candidate_total}")

    if diagnostic and candidate_total:
        primary_cause = str(diagnostic.get("primary_cause_label") or "").strip()
        if blue_total == 0:
            st.warning(
                "Ahora mismo no hay una favorita azul, pero eso no significa que "
                "ninguna empresa sea invertible. Significa que ninguna puede acreditar a la vez "
                "frescura, cobertura, entrada, score, confianza, calidad y riesgo con "
                f"este horizonte. Principal bloqueo: {primary_cause or 'varios filtros'}."
            )
        else:
            st.success(
                f"{blue_total} favoritas superan todos los guardarraíles del horizonte. "
                "Azul permite estudiarlas; no equivale a una orden de compra."
            )

        with st.expander(
            "Por qué llegan —o no— al azul",
            expanded=blue_total == 0,
            icon=":material/filter_alt:",
        ):
            funnel = st.columns(5)
            funnel[0].metric("Fuera de cartera", candidate_total)
            funnel[1].metric("Con análisis", int(diagnostic.get("analyzed") or 0))
            funnel[2].metric("Vigentes", int(diagnostic.get("fresh") or 0))
            funnel[3].metric("Completas", int(diagnostic.get("complete") or 0))
            funnel[4].metric("Azules", blue_total)
            st.caption(
                "El embudo usa todas las favoritas, no sólo las 15 filas visibles. "
                "Una empresa puede fallar varios controles; la tabla inferior muestra "
                "la primera causa que debe resolverse."
            )
            primary_counts = dict(
                diagnostic.get("primary_rejection_counts") or {}
            )
            reason_rows = [
                {
                    "Bloqueo principal": CANDIDATE_REJECTION_LABELS.get(
                        reason, reason
                    ),
                    "Empresas": int(count or 0),
                }
                for reason, count in primary_counts.items()
                if int(count or 0) > 0
            ]
            if reason_rows:
                reason_frame = pd.DataFrame(reason_rows).sort_values(
                    ["Empresas", "Bloqueo principal"],
                    ascending=[False, True],
                )
                st.dataframe(reason_frame, hide_index=True, width="stretch")
            if int(primary_counts.get("confidence_below") or 0) > 0:
                st.caption(
                    "Las fotografías antiguas que no guardaban confianza exacta se "
                    "tratan con un 70% prudente. Al completar el análisis se sustituye "
                    "por la confianza realmente calculada; no bajamos el umbral para "
                    "fabricar candidatas azules."
                )

            near_misses = list(diagnostic.get("near_misses") or [])
            if near_misses:
                near_frame = pd.DataFrame(
                    [
                        {
                            "Ticker": row.get("ticker"),
                            "Le falta": row.get("primary_reason_label"),
                            "Score": row.get("score"),
                            "Confianza": row.get("confidence"),
                            "Cobertura": row.get("coverage"),
                        }
                        for row in near_misses
                    ]
                )
                st.markdown("**Más próximas al azul**")
                render_ticker_dataframe(
                    near_frame,
                    key=f"home_rotation_near_misses_{dashboard.policy.label}",
                    column_config={
                        "Score": st.column_config.NumberColumn(format="%.1f"),
                        "Confianza": st.column_config.NumberColumn(format="%.0f%%"),
                        "Cobertura": st.column_config.NumberColumn(format="%.0f%%"),
                    },
                )
            if (
                int(diagnostic.get("gray") or 0) > 0
                or int(diagnostic.get("complete") or 0) < candidate_total
            ):
                st.button(
                    "Completar análisis de todas las favoritas",
                    icon=":material/refresh:",
                    width="stretch",
                    key=f"home_rotation_refresh_favorites_{dashboard.policy.label}",
                    on_click=_request_all_favorite_refresh,
                    args=("Radar",),
                    help=(
                        "Abre el radar y revisa las favoritas en lotes pequeños para no "
                        "superar los límites del proveedor de datos."
                    ),
                )
    st.markdown("#### Qué requiere atención")
    priority_rows = build_rotation_priorities(dashboard, limit=5)
    if priority_rows:
        priority_frame = pd.DataFrame(priority_rows)
        priority_frame["Estado"] = priority_frame["Estado"].map(color_symbols)
        render_ticker_dataframe(
            priority_frame,
            key=f"home_rotation_priorities_{dashboard.policy.label}",
            column_config={
                "Ticker": None,
                "Empresa": st.column_config.TextColumn(width="large"),
            },
        )
        st.caption(
            "Máximo cinco asuntos, ordenados por ruptura de tesis, exposición, "
            "calidad de datos y uso potencial del capital. Abrir no ejecuta operaciones."
        )
    else:
        st.success(
            "No hay una acción prioritaria con evidencia suficiente. Mantener también "
            "es una decisión; revisa de nuevo según la cadencia elegida."
        )
    if position_rows:
        st.plotly_chart(
            rotation_allocation_chart(position_rows),
            width="stretch",
            config=PLOTLY_CONFIG,
        )

    positions_tab, switches_tab, candidates_tab = st.tabs(
        ["Posiciones", "Cambios a estudiar", "Favoritas con mejor encaje"]
    )
    with positions_tab:
        if not position_rows:
            st.info("No hay posiciones cotizadas reconocibles en la cartera guardada.")
        else:
            frame = pd.DataFrame(position_rows)
            frame["Estado"] = frame["Color"].map(color_symbols)
            columns = [
                "Estado",
                "Ticker",
                "Empresa",
                "Peso cotizado",
                "Score horizonte",
                "Confianza",
                "Cobertura",
                "Acción",
                "Motivo",
                "Sector",
                "Fecha",
            ]
            render_ticker_dataframe(
                frame.loc[:, [column for column in columns if column in frame]],
                key=f"home_rotation_positions_{dashboard.policy.label}",
                column_config={
                    "Empresa": st.column_config.TextColumn(width="large"),
                    "Peso cotizado": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.1f%%"
                    ),
                    "Score horizonte": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f"
                    ),
                    "Confianza": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f%%"
                    ),
                    "Cobertura": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f%%"
                    ),
                },
            )
    with switches_tab:
        if not dashboard.policy.normal_rotations:
            st.info(
                "En la vista diaria no se proponen saltos normales. Se actualizan riesgo, "
                "precio y frescura; las decisiones se confirman en semanal o mensual."
            )
        elif not switch_rows:
            st.success(
                "Ningún cambio supera ahora todos los filtros de origen débil, favorita "
                "azul, confianza, calidad, riesgo, concentración y coste. No hacer nada es válido."
            )
        else:
            frame = pd.DataFrame(switch_rows)
            render_ticker_dataframe(
                frame,
                key=f"home_rotation_switches_{dashboard.policy.label}",
                ticker_column="Alternativa",
                column_config={
                    "Ventaja score": st.column_config.NumberColumn(format="%+.1f puntos"),
                    "Peso origen": st.column_config.NumberColumn(format="%.1f%%"),
                    "Correlación": st.column_config.NumberColumn(format="%.2f"),
                    "Fricción económica": st.column_config.NumberColumn(format="%.2f €"),
                    "Reserva fiscal": st.column_config.NumberColumn(format="%.2f €"),
                    "Capital prudente": st.column_config.NumberColumn(format="%.2f €"),
                    "Umbral recuperación": st.column_config.NumberColumn(format="%.2f%%"),
                },
            )
            st.caption(
                "El umbral de recuperación indica cuánto tendría que subir la alternativa "
                "sólo para reconstruir el valor bruto previo después de venta, reserva fiscal "
                "y compra. No es una previsión de rentabilidad."
            )
    with candidates_tab:
        if not candidate_rows:
            st.info("No hay favoritas fuera de cartera con análisis comparable.")
        else:
            frame = pd.DataFrame(candidate_rows)
            frame["Estado"] = frame["Color"].map(color_symbols)
            columns = [
                "Estado",
                "Ticker",
                "Empresa",
                "Score horizonte",
                "Confianza",
                "Cobertura",
                "Entrada",
                "Acción",
                "Sector",
                "Fecha",
            ]
            render_ticker_dataframe(
                frame.loc[:, [column for column in columns if column in frame]],
                key=f"home_rotation_candidates_{dashboard.policy.label}",
                column_config={
                    "Empresa": st.column_config.TextColumn(width="large"),
                    "Score horizonte": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f"
                    ),
                    "Confianza": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f%%"
                    ),
                    "Cobertura": st.column_config.ProgressColumn(
                        min_value=0, max_value=100, format="%.0f%%"
                    ),
                },
            )


def _paper_json_value(value: object, fallback: object) -> object:
    """Lee JSON persistido sin propagar una fila antigua o incompleta a la UI."""

    if value is None:
        return fallback
    if isinstance(value, float) and pd.isna(value):
        return fallback
    if isinstance(value, (str, bytes)):
        try:
            return json.loads(value)
        except (TypeError, ValueError, json.JSONDecodeError):
            return fallback
    return value


def _paper_orders_with_known_market_metadata(
    orders: tuple[PaperOrder, ...],
    bars_eur: dict[str, pd.DataFrame],
) -> tuple[PaperOrder, ...]:
    """Añade moneda sólo a parejas con aperturas y FX verificables.

    Una pata sin metadatos invalida toda su pareja para impedir ventas huérfanas.
    Los escenarios forman grupos distintos aunque una entrada externa reutilice
    accidentalmente el mismo ``pair_id``.
    """

    resolved: list[tuple[PaperOrder, tuple[str, str], str]] = []
    invalid_groups: set[tuple[str, str]] = set()
    for order in orders:
        group = (order.scenario, order.pair_id or order.id)
        frame = bars_eur.get(order.ticker)
        currency = ""
        rate_to_eur: float | None = None
        has_open = False
        if frame is not None and not frame.empty and "open" in frame:
            opens = pd.to_numeric(frame["open"], errors="coerce").dropna()
            has_open = bool((opens > 0).any())
            currency = str(frame.attrs.get("currency") or "").strip().upper()
            try:
                rate_to_eur = float(frame.attrs.get("rate_to_eur"))
            except (TypeError, ValueError):
                rate_to_eur = None
        if (
            not has_open
            or len(currency) != 3
            or not currency.isalpha()
            or rate_to_eur is None
            or not isfinite(rate_to_eur)
            or rate_to_eur <= 0
        ):
            invalid_groups.add(group)
        resolved.append((order, group, currency))
    return tuple(
        replace(order, currency=currency)
        for order, group, currency in resolved
        if group not in invalid_groups
    )


def _paper_market_date(
    prepared: dict[str, pd.DataFrame],
    reference_data: dict[str, pd.DataFrame] | None = None,
) -> date | None:
    """Fecha de sesión del laboratorio, anclada al benchmark cuando existe.

    Usar el máximo de bolsas distintas puede inventar una sesión estadounidense
    durante un festivo o fin de semana. SPY es también el benchmark del experimento,
    por lo que su última sesión es el reloj coherente para propuestas y ejecuciones.
    """

    benchmark = (reference_data or {}).get("SPY")
    if benchmark is not None and not benchmark.empty:
        index = pd.to_datetime(benchmark.index, errors="coerce")
        valid = index[~pd.isna(index)]
        if len(valid):
            return pd.Timestamp(valid.max()).date()
    dates = [
        pd.Timestamp(frame.index[-1]).date()
        for frame in prepared.values()
        if frame is not None and not frame.empty
    ]
    return max(dates) if dates else None


def _paper_eur_market_data(
    prepared: dict[str, pd.DataFrame],
    reference_data: dict[str, pd.DataFrame],
    fx_snapshot: FxSnapshot,
    market_snapshot: pd.DataFrame,
    *,
    use_snapshot_fallback: bool = False,
) -> tuple[dict[str, float], dict[str, pd.DataFrame], float | None]:
    """Precios EUR para valorar y aperturas nativas para ejecutar con FX realista."""

    prices: dict[str, float] = {}
    bars: dict[str, pd.DataFrame] = {}
    anchor_date = _paper_market_date(prepared, reference_data)
    for ticker, frame in prepared.items():
        if frame is None or frame.empty or "close" not in frame:
            continue
        frame_date = pd.Timestamp(frame.index[-1]).date()
        if (
            not quote_freshness(frame_date).fresh
            or (anchor_date is not None and frame_date != anchor_date)
        ):
            # Un último precio antiguo no cuenta como cobertura diaria.
            # A daily relative return also needs the SAME session on both sides.
            continue
        currency = str(
            frame.attrs.get("display_currency")
            or frame.attrs.get("quote_currency")
            or ""
        ).upper()
        if not currency:
            continue
        try:
            rate_to_eur = convert_currency(
                1.0,
                currency,
                "EUR",
                fx_snapshot.rates_per_eur,
            )
        except ValueError:
            continue
        closes = pd.to_numeric(frame["close"], errors="coerce").dropna()
        if closes.empty:
            continue
        prices[ticker] = float(closes.iloc[-1]) * rate_to_eur
        if "open" in frame:
            opens = pd.to_numeric(frame["open"], errors="coerce")
            bars[ticker] = pd.DataFrame({"open": opens}, index=frame.index).dropna()
            bars[ticker].attrs["currency"] = currency
            bars[ticker].attrs["rate_to_eur"] = rate_to_eur
            bars[ticker].attrs["fx_rate_as_of"] = (
                fx_snapshot.as_of.isoformat() if fx_snapshot.as_of is not None else None
            )
            # Preserve explicit provider metadata; unknown market hours must not
            # be guessed from the currency (USD can trade on several exchanges).
            for key in ("exchange_timezone", "market_open_time"):
                if frame.attrs.get(key):
                    bars[ticker].attrs[key] = frame.attrs[key]
            if "open_timestamp" in frame:
                bars[ticker]["open_timestamp"] = frame["open_timestamp"]

    # La foto del bróker sólo permite crear la semilla. Una vez iniciado el
    # experimento no puede simular una cotización actual ni inflar la cobertura.
    if use_snapshot_fallback and not market_snapshot.empty and {
        "analysis_ticker",
        "quantity",
        "value_eur",
    }.issubset(market_snapshot.columns):
        snapshot = market_snapshot.copy()
        snapshot["analysis_ticker"] = (
            snapshot["analysis_ticker"].fillna("").astype(str).str.strip().str.upper()
        )
        snapshot["quantity"] = pd.to_numeric(snapshot["quantity"], errors="coerce")
        snapshot["value_eur"] = pd.to_numeric(snapshot["value_eur"], errors="coerce")
        for ticker, rows in snapshot.groupby("analysis_ticker"):
            quantity = float(rows["quantity"].fillna(0.0).sum())
            value = float(rows["value_eur"].fillna(0.0).sum())
            if ticker and quantity > 0 and value > 0:
                prices.setdefault(resolve_analysis_ticker(ticker), value / quantity)

    benchmark_price: float | None = None
    benchmark = reference_data.get("SPY")
    if (
        benchmark is not None and not benchmark.empty and "close" in benchmark
        and quote_freshness(benchmark.index[-1]).fresh
    ):
        currency = str(
            benchmark.attrs.get("display_currency")
            or benchmark.attrs.get("quote_currency")
            or "USD"
        )
        normalized = normalize_price_frame_units(benchmark, currency)
        closes = pd.to_numeric(normalized["close"], errors="coerce").dropna()
        if not closes.empty:
            display_currency = str(
                normalized.attrs.get("display_currency") or "USD"
            ).upper()
            try:
                benchmark_price = convert_currency(
                    float(closes.iloc[-1]),
                    display_currency,
                    "EUR",
                    fx_snapshot.rates_per_eur,
                )
            except ValueError:
                benchmark_price = None
    return prices, bars, benchmark_price


def _paper_seed_identifier(row: pd.Series | dict[str, object]) -> str:
    """Ticker real o identificador estable para una posición manual sin ticker."""

    ticker = str(row.get("analysis_ticker") or "").strip().upper()
    if ticker:
        return resolve_analysis_ticker(ticker)
    # Los fondos de inversión sin ticker (p. ej. la cuenta separada de
    # MyInvestor) no forman parte del laboratorio de rotación bursátil. Los ETF
    # y ETC sí: su tipo no contiene la palabra aislada "fondo" en la importación.
    asset_type = str(row.get("asset_type") or "").strip().casefold()
    if "fondo" in asset_type and "etf" not in asset_type and "etc" not in asset_type:
        return ""
    identity = "|".join(
        (
            str(row.get("platform") or "").strip().casefold(),
            str(row.get("asset_name") or "").strip().casefold(),
            str(row.get("asset_type") or "").strip().casefold(),
        )
    )
    if not identity.replace("|", ""):
        return ""
    return "MANUAL_" + sha256(identity.encode("utf-8")).hexdigest()[:12].upper()


def _paper_seed_payload(
    snapshot: pd.DataFrame,
    prices_eur: dict[str, float],
    summary: list[dict[str, object]],
) -> tuple[list[dict[str, object]], float]:
    """Prepara toda la cartera cotizada y el efectivo, sin inventar precios.

    Una posición con valor declarado pero sin cantidad ni cotización verificable
    se conserva como ``frozen``. Cuenta en el NAV inicial, pero el motor no puede
    revalorizarla ni operarla. Así una cuenta manual (por ejemplo Trade Republic)
    no desaparece sólo porque otra cuenta aporte más detalle de sus posiciones.
    """

    if snapshot.empty:
        return [], 0.0
    rows = _rotation_eligible_snapshot(snapshot)
    row_names = rows.get("asset_name", pd.Series("", index=rows.index))
    row_types = rows.get("asset_type", pd.Series("", index=rows.index))
    row_cash_mask = (
        row_names.fillna("").astype(str).str.casefold().str.contains("efectivo|cash")
        | row_types.fillna("").astype(str).str.casefold().str.contains("efectivo|cash")
    )
    rows = rows.loc[~row_cash_mask].copy()
    sectors = {
        str(row.get("Ticker") or "").strip().upper(): str(
            row.get("Sector") or "Sin clasificar"
        )
        for row in summary
        if str(row.get("Ticker") or "").strip()
    }
    payload: list[dict[str, object]] = []
    if not rows.empty and "value_eur" in rows.columns:
        rows = rows.copy()
        rows["paper_ticker"] = rows.apply(
            _paper_seed_identifier,
            axis=1,
        )
        rows["quantity"] = pd.to_numeric(rows.get("quantity"), errors="coerce")
        rows["value_eur"] = pd.to_numeric(rows["value_eur"], errors="coerce")
        rows["cost_estimate_eur"] = pd.to_numeric(
            rows.get("cost_estimate_eur"), errors="coerce"
        )
        for ticker, group in rows.groupby("paper_ticker"):
            value = float(group["value_eur"].fillna(0.0).sum())
            quantity = float(group["quantity"].fillna(0.0).sum())
            price = prices_eur.get(ticker)
            if not ticker or value <= 0:
                continue

            # Una cantidad declarada permite reconstruir el precio implícito de
            # la fotografía sin fabricar unidades. Si tampoco hay cantidad, sólo
            # una cotización reciente permite estimarla; en caso contrario la línea
            # entra congelada con una unidad contable neutral.
            if (price is None or price <= 0) and quantity > 0:
                price = value / quantity
            valuation_mode = "market"
            if price is not None and price > 0 and quantity <= 0:
                quantity = value / price
            elif price is None or price <= 0:
                valuation_mode = "frozen"
                quantity = 1.0
                price = value
            known_cost = group["cost_estimate_eur"].notna()
            # Si falta el coste de algún lote, ese lote empieza neutro en vez de
            # desaparecer de la base y fabricar una plusvalía ficticia.
            cost_basis = float(
                group.loc[known_cost, "cost_estimate_eur"].sum()
                + group.loc[~known_cost, "value_eur"].fillna(0.0).sum()
            )
            payload.append(
                {
                    "ticker": ticker,
                    "quantity": quantity,
                    "price_eur": price,
                    "value_eur": value,
                    "cost_basis_eur": max(cost_basis, 0.01),
                    "sector": sectors.get(ticker, "Sin clasificar"),
                    "currency": "EUR",
                    "valuation_mode": valuation_mode,
                    "source_accounts": ", ".join(
                        sorted(
                            {
                                str(value).strip()
                                for value in group.get(
                                    "platform", pd.Series("", index=group.index)
                                )
                                if str(value).strip()
                            }
                        )
                    ),
                    "display_name": " / ".join(
                        sorted(
                            {
                                str(value).strip()
                                for value in group.get(
                                    "asset_name", pd.Series("", index=group.index)
                                )
                                if str(value).strip()
                            }
                        )
                    ),
                }
            )

    cash = 0.0
    name_series = snapshot.get("asset_name", pd.Series("", index=snapshot.index))
    type_series = snapshot.get("asset_type", pd.Series("", index=snapshot.index))
    cash_mask = (
        name_series.fillna("").astype(str).str.casefold().str.contains("efectivo|cash")
        | type_series.fillna("").astype(str).str.casefold().str.contains("efectivo|cash")
    )
    if "value_eur" in snapshot:
        cash = float(
            pd.to_numeric(snapshot.loc[cash_mask, "value_eur"], errors="coerce")
            .fillna(0.0)
            .sum()
        )
    return payload, max(0.0, cash)


def _paper_seed_diagnostics(
    snapshot: pd.DataFrame,
    payload: list[dict[str, object]],
) -> dict[str, object]:
    """Distingue capital incluido de capital con valoración de mercado."""

    rows = _rotation_eligible_snapshot(snapshot)
    if not rows.empty:
        row_names = rows.get("asset_name", pd.Series("", index=rows.index))
        row_types = rows.get("asset_type", pd.Series("", index=rows.index))
        row_cash_mask = (
            row_names.fillna("")
            .astype(str)
            .str.casefold()
            .str.contains("efectivo|cash")
            | row_types.fillna("")
            .astype(str)
            .str.casefold()
            .str.contains("efectivo|cash")
        )
        rows = rows.loc[~row_cash_mask].copy()
    if rows.empty or "value_eur" not in rows.columns:
        return {
            "expected": [],
            "seeded": [],
            "missing": [],
            "frozen": [],
            "included_coverage_pct": 0.0,
            "market_coverage_pct": 0.0,
            "coverage_pct": 0.0,
            "total_value_eur": 0.0,
            "included_value_eur": 0.0,
            "market_value_eur": 0.0,
            "accounts": [],
        }
    expected_rows = rows.copy()
    expected_rows["paper_ticker"] = expected_rows.apply(
        _paper_seed_identifier,
        axis=1,
    )
    expected_rows["value_eur"] = pd.to_numeric(
        expected_rows["value_eur"], errors="coerce"
    ).fillna(0.0)
    expected_rows = expected_rows.loc[
        (expected_rows["paper_ticker"] != "")
        & (expected_rows["value_eur"] > 0)
    ]
    expected_values = (
        expected_rows.groupby("paper_ticker")["value_eur"].sum().to_dict()
    )
    seeded = {
        str(row.get("ticker") or "").strip().upper()
        for row in payload
        if str(row.get("ticker") or "").strip()
    }
    frozen = {
        str(row.get("ticker") or "").strip().upper()
        for row in payload
        if str(row.get("ticker") or "").strip()
        and str(row.get("valuation_mode") or "market").strip().lower() == "frozen"
    }
    expected = set(expected_values)
    total_value = float(sum(expected_values.values()))
    included_value = float(
        sum(value for ticker, value in expected_values.items() if ticker in seeded)
    )
    market_value = float(
        sum(
            value
            for ticker, value in expected_values.items()
            if ticker in seeded and ticker not in frozen
        )
    )

    account_rows: list[dict[str, object]] = []
    if "platform" in expected_rows:
        for platform, group in expected_rows.groupby("platform", dropna=False):
            account_value = float(group["value_eur"].sum())
            account_tickers = set(group["paper_ticker"])
            account_included = float(
                group.loc[group["paper_ticker"].isin(seeded), "value_eur"].sum()
            )
            account_market = float(
                group.loc[
                    group["paper_ticker"].isin(seeded - frozen), "value_eur"
                ].sum()
            )
            account_rows.append(
                {
                    "platform": str(platform or "Sin plataforma"),
                    "positions": len(account_tickers),
                    "value_eur": account_value,
                    "included_value_eur": min(account_value, account_included),
                    "market_value_eur": min(account_value, account_market),
                }
            )
    return {
        "expected": sorted(expected),
        "seeded": sorted(seeded),
        "missing": sorted(expected - seeded),
        "frozen": sorted(frozen & expected),
        "included_coverage_pct": (
            included_value / total_value * 100.0 if total_value > 0 else 0.0
        ),
        "market_coverage_pct": (
            market_value / total_value * 100.0 if total_value > 0 else 0.0
        ),
        # Alias conservado para lectores legacy: ahora significa inclusión, no
        # disponibilidad de una cotización fresca.
        "coverage_pct": (
            included_value / total_value * 100.0 if total_value > 0 else 0.0
        ),
        "total_value_eur": total_value,
        "included_value_eur": included_value,
        "market_value_eur": market_value,
        "accounts": sorted(account_rows, key=lambda row: str(row["platform"])),
    }


def _paper_assumptions_from_row(row: dict[str, object]) -> tuple[PaperAssumptions, float | None]:
    raw = _paper_json_value(row.get("assumptions_json"), {})
    values = dict(raw) if isinstance(raw, dict) else {}
    allowed = {item.name for item in fields(PaperAssumptions)}
    assumptions = PaperAssumptions(
        **{key: value for key, value in values.items() if key in allowed}
    )
    benchmark_initial = pd.to_numeric(
        pd.Series([values.get("benchmark_initial_price_eur")]), errors="coerce"
    ).iloc[0]
    return assumptions, (
        float(benchmark_initial) if pd.notna(benchmark_initial) else None
    )


def _paper_position_valuation_mode(
    position: object,
    source: dict[str, object] | None = None,
) -> str:
    """Normaliza el modo y conserva el origen de una posición legacy.

    ``source`` es la fotografía declarada y tiene prioridad: una línea manual
    marcada como ``frozen`` nunca debe convertirse en negociable porque el worker
    conserve temporalmente una versión anterior de ``PaperPosition``.
    """

    source_mode = str((source or {}).get("valuation_mode") or "").strip().lower()
    if source_mode in {"market", "frozen"}:
        return source_mode
    missing_mode = object()
    raw_mode = getattr(position, "valuation_mode", missing_mode)
    if raw_mode is missing_mode:
        return "market"
    normalized = str(raw_mode).strip().lower()
    return normalized if normalized in {"market", "frozen"} else "frozen"


def _paper_position_to_mapping(
    position: object,
    source: dict[str, object] | None = None,
) -> dict[str, object]:
    """Serializa siempre el esquema completo, incluso desde una instancia antigua."""

    return {
        "ticker": str(getattr(position, "ticker", "")).strip().upper(),
        "quantity": float(getattr(position, "quantity", 0.0)),
        "average_cost_eur": float(getattr(position, "average_cost_eur", 0.0)),
        "last_price_eur": float(getattr(position, "last_price_eur", 0.0)),
        "sector": str(getattr(position, "sector", "Sin clasificar")),
        "valuation_mode": _paper_position_valuation_mode(position, source),
    }


def _paper_position_from_mapping(row: dict[str, object]) -> PaperPosition:
    return PaperPosition(
        ticker=str(row.get("ticker") or "").strip().upper(),
        quantity=float(row.get("quantity") or 0.0),
        average_cost_eur=float(row.get("average_cost_eur") or 0.0),
        last_price_eur=float(row.get("last_price_eur") or 0.0),
        sector=str(row.get("sector") or "Sin clasificar"),
        valuation_mode=str(row.get("valuation_mode") or "market").strip().lower(),
    )


def _paper_order_from_mapping(row: dict[str, object]) -> PaperOrder | None:
    try:
        return PaperOrder(
            id=str(row["id"]),
            portfolio_id=str(row["portfolio_id"]),
            signal_date=pd.Timestamp(row["signal_date"]).date(),
            effective_after=pd.Timestamp(row["effective_after"]).date(),
            ticker=str(row["ticker"]),
            side=str(row["side"]),
            target_value_eur=float(row["target_value_eur"]),
            reason=str(row.get("reason") or ""),
            engine_version=str(row.get("engine_version") or PAPER_ENGINE_VERSION),
            status=str(row.get("status") or "pending"),
            scenario=str(row.get("scenario") or "strict"),
            pair_id=str(row.get("pair_id") or ""),
            sector=str(row.get("sector") or "Sin clasificar"),
            currency=str(row.get("currency") or "EUR"),
            environment="paper",
        )
    except (KeyError, TypeError, ValueError):
        return None


def _paper_trade_from_mapping(row: dict[str, object]) -> PaperTrade | None:
    """Reconstruye una ejecución paper; ignora fotografías legacy incompletas."""

    try:
        return PaperTrade(
            ticker=str(row["ticker"]).strip().upper(),
            side=str(row["side"]),
            quantity=float(row["quantity"]),
            price=float(row["price"]),
            currency=str(row.get("currency") or "EUR").upper(),
            fx_rate_to_eur=float(row.get("fx_rate_to_eur") or 1.0),
            gross_eur=float(row["gross_eur"]),
            fee_eur=float(row.get("fee_eur") or 0.0),
            spread_eur=float(row.get("spread_eur") or 0.0),
            slippage_eur=float(row.get("slippage_eur") or 0.0),
            fx_cost_eur=float(row.get("fx_cost_eur") or 0.0),
            net_cash_eur=float(row["net_cash_eur"]),
            realized_pnl_eur=float(row.get("realized_pnl_eur") or 0.0),
            filled_at=pd.Timestamp(row["filled_at"]).date(),
            order_id=str(row["order_id"]),
            scenario=str(row.get("scenario") or "strict"),
            pair_id=str(row.get("pair_id") or ""),
            environment="paper",
        )
    except (KeyError, TypeError, ValueError):
        return None


def _paper_state_from_history(
    simulation: dict[str, object],
    runs: pd.DataFrame,
) -> PaperState:
    initial_payload = _paper_json_value(
        simulation.get("initial_positions_json"), []
    )
    initial_rows = initial_payload if isinstance(initial_payload, list) else []
    initial_modes = {
        str(item.get("ticker") or "").strip().upper(): str(
            item.get("valuation_mode") or "market"
        ).strip().lower()
        for item in initial_rows
        if isinstance(item, dict) and str(item.get("ticker") or "").strip()
    }
    assumptions, benchmark_initial = _paper_assumptions_from_row(simulation)
    state = seed_paper_portfolio(
        initial_rows,
        cash_eur=float(simulation.get("initial_cash_eur") or 0.0),
        benchmark_price_eur=benchmark_initial,
        portfolio_id=str(simulation.get("id") or "paper"),
        as_of=str(simulation.get("start_date")),
        engine_version=str(simulation.get("engine_version") or PAPER_ENGINE_VERSION),
    )
    if runs.empty:
        return state
    ordered = runs.sort_values(["market_date", "id"], ascending=[True, True])
    latest = ordered.iloc[-1].to_dict()
    position_payload = _paper_json_value(latest.get("positions_after_json"), [])
    position_rows: list[dict[str, object]] = []
    for item in position_payload if isinstance(position_payload, list) else []:
        if not isinstance(item, dict):
            continue
        position_row = dict(item)
        ticker = str(position_row.get("ticker") or "").strip().upper()
        if not position_row.get("valuation_mode") and ticker in initial_modes:
            position_row["valuation_mode"] = initial_modes[ticker]
        position_rows.append(position_row)
    positions = tuple(_paper_position_from_mapping(item) for item in position_rows)
    filled_ids: list[str] = []
    trades: list[PaperTrade] = []
    for value in ordered.get("executed_actions_json", []):
        executed = _paper_json_value(value, [])
        if not isinstance(executed, list):
            continue
        for item in executed:
            if not isinstance(item, dict):
                continue
            if item.get("order_id"):
                filled_ids.append(str(item["order_id"]))
            trade = _paper_trade_from_mapping(item)
            if trade is not None:
                trades.append(trade)
    realized_ytd = float(latest.get("realized_pnl_eur") or 0.0)
    persisted_tax_reserve = float(latest.get("tax_reserve_eur") or 0.0)
    current_year_reserve = (
        max(0.0, realized_ytd) * assumptions.tax_reserve_rate_pct / 100.0
    )
    return PaperState(
        portfolio_id=state.portfolio_id,
        as_of=pd.Timestamp(latest["market_date"]).date(),
        cash_eur=float(latest.get("cash_eur") or 0.0),
        positions=positions,
        initial_positions=state.initial_positions,
        initial_cash_eur=state.initial_cash_eur,
        initial_nav_eur=state.initial_nav_eur,
        benchmark_initial_price_eur=state.benchmark_initial_price_eur,
        realized_pnl_ytd_eur=realized_ytd,
        realized_pnl_year=pd.Timestamp(latest["market_date"]).year,
        prior_year_tax_reserve_eur=max(
            0.0,
            persisted_tax_reserve - current_year_reserve,
        ),
        costs_cumulative_eur=float(latest.get("cumulative_costs_eur") or 0.0),
        filled_order_ids=tuple(dict.fromkeys(filled_ids)),
        trades=tuple(trades),
        engine_version=state.engine_version,
    )


def _paper_snapshots_from_runs(runs: pd.DataFrame) -> list[PaperSnapshot]:
    snapshots: list[PaperSnapshot] = []
    if runs.empty:
        return snapshots
    for row in runs.sort_values(["market_date", "id"]).to_dict("records"):
        net = float(row.get("net_nav_eur") or 0.0)
        cash = float(row.get("cash_eur") or 0.0)
        tax = float(row.get("tax_reserve_eur") or 0.0)
        benchmark = pd.to_numeric(
            pd.Series([row.get("benchmark_nav_eur")]), errors="coerce"
        ).iloc[0]
        snapshots.append(
            PaperSnapshot(
                as_of=pd.Timestamp(row["market_date"]).date(),
                nav_gross_eur=net + tax,
                nav_net_eur=net,
                cash_eur=cash,
                holdings_eur=max(0.0, net + tax - cash),
                realized_pnl_ytd_eur=float(row.get("realized_pnl_eur") or 0.0),
                unrealized_pnl_eur=float(row.get("unrealized_pnl_eur") or 0.0),
                tax_reserve_eur=tax,
                liquidation_cost_eur=0.0,
                costs_cumulative_eur=float(row.get("cumulative_costs_eur") or 0.0),
                benchmark_nav_eur=(float(benchmark) if pd.notna(benchmark) else None),
                buy_hold_nav_eur=float(row.get("hold_nav_eur") or 0.0),
                data_coverage_pct=float(row.get("coverage_pct") or 0.0),
                buy_hold_coverage_pct=(
                    float(row["hold_coverage_pct"])
                    if pd.notna(row.get("hold_coverage_pct")) else 0.0
                ),
                benchmark_coverage_pct=(
                    float(row["benchmark_coverage_pct"])
                    if pd.notna(row.get("benchmark_coverage_pct")) else 0.0
                ),
            )
        )
    return snapshots


def _paper_pending_orders(runs: pd.DataFrame) -> tuple[PaperOrder, ...]:
    orders: list[PaperOrder] = []
    if runs.empty:
        return ()
    for value in runs.sort_values(["market_date", "id"]).get(
        "proposed_actions_json", []
    ):
        proposed = _paper_json_value(value, [])
        if not isinstance(proposed, list):
            continue
        for item in proposed:
            if isinstance(item, dict):
                order = _paper_order_from_mapping(item)
                if order is not None:
                    orders.append(order)
    return tuple(orders)


def _paper_has_strict_signal_this_week(
    runs: pd.DataFrame,
    market_date: date,
) -> bool:
    """Evita convertir una regla semanal en cinco rotaciones consecutivas."""

    if runs.empty:
        return False
    target_week = market_date.isocalendar()[:2]
    for row in runs.to_dict("records"):
        try:
            run_date = pd.Timestamp(row.get("market_date")).date()
        except (TypeError, ValueError):
            continue
        if run_date.isocalendar()[:2] != target_week:
            continue
        proposed = _paper_json_value(row.get("proposed_actions_json"), [])
        if isinstance(proposed, list) and any(
            isinstance(item, dict) and item.get("scenario") == "strict"
            for item in proposed
        ):
            return True
    return False


def _record_paper_session(
    journal: object,
    simulation: dict[str, object],
    runs: pd.DataFrame,
    summary: list[dict[str, object]],
    favorite_tickers: list[str],
    prepared: dict[str, pd.DataFrame],
    prices_eur: dict[str, float],
    bars_eur: dict[str, pd.DataFrame],
    benchmark_price_eur: float,
    market_date: date,
) -> None:
    if not us_daily_session_is_closed(market_date):
        raise ValueError(
            "La barra diaria de SPY aún no es registrable: el laboratorio espera "
            "hasta las 16:30 de Nueva York y rechaza fechas futuras o de fin de semana."
        )
    assumptions, _ = _paper_assumptions_from_row(simulation)
    state = _paper_state_from_history(simulation, runs)
    pending = _paper_pending_orders(runs)
    fx_rates_to_eur: dict[str, float] = {"EUR": 1.0}
    dated_fx_rates: dict[date, dict[str, float]] = {}
    for frame in bars_eur.values():
        if frame is None or frame.empty:
            continue
        currency = str(frame.attrs.get("currency") or "").strip().upper()
        try:
            rate_to_eur = float(frame.attrs.get("rate_to_eur"))
        except (TypeError, ValueError):
            continue
        if (
            len(currency) == 3
            and currency.isalpha()
            and isfinite(rate_to_eur)
            and rate_to_eur > 0
        ):
            raw_fx_date = frame.attrs.get("fx_rate_as_of")
            parsed_fx_date = pd.to_datetime(raw_fx_date, errors="coerce")
            if pd.notna(parsed_fx_date):
                dated_fx_rates.setdefault(pd.Timestamp(parsed_fx_date).date(), {})[
                    currency
                ] = rate_to_eur
    state, trades = fill_pending_orders(
        state,
        pending,
        bars_eur,
        fx_rates_to_eur=fx_rates_to_eur,
        assumptions=assumptions,
        as_of=market_date,
        scenario="strict",
        fx_rates_to_eur_by_date=dated_fx_rates,
    )
    state = replace(
        state,
        positions=tuple(
            replace(
                position,
                last_price_eur=(
                    prices_eur.get(position.ticker, position.last_price_eur)
                    if _paper_position_valuation_mode(position) == "market"
                    else position.last_price_eur
                ),
            )
            for position in state.positions
        ),
    )
    rotation_dashboard = build_paper_rotation_dashboard(
        summary,
        state,
        favorite_tickers,
        prepared,
        assumptions,
    )
    orders = _paper_orders_with_known_market_metadata(
        propose_paper_orders(
            rotation_dashboard,
            state,
            assumptions,
            as_of=market_date,
            include_challenger=True,
            pending_orders=pending,
        ),
        bars_eur,
    )
    weekly_guardrail = _paper_has_strict_signal_this_week(runs, market_date)
    if weekly_guardrail:
        orders = tuple(order for order in orders if order.scenario != "strict")
    snapshot = mark_to_market(
        state,
        prices_eur,
        benchmark_price_eur,
        assumptions,
        as_of=market_date,
    )
    warnings: list[str] = []
    if snapshot.data_coverage_pct < 100:
        warnings.append(
            f"Sólo hay precio reciente para {snapshot.data_coverage_pct:.0f}% de las posiciones."
        )
    if snapshot.buy_hold_coverage_pct < 100 or snapshot.benchmark_coverage_pct < 100:
        warnings.append(
            "Comparación pendiente: faltan precios de la cartera original o del índice."
        )
    if pending and not trades:
        warnings.append(
            "Las órdenes siguen pendientes si faltan aperturas, horarios de mercado "
            "o cambio de divisa de la fecha de ejecución; no se inventan operaciones."
        )
    if not any(order.scenario == "strict" for order in orders):
        warnings.append(
            "El método estricto mantiene hoy: no hay salto validado o ya se "
            "utilizó el cupo semanal."
        )
    bar_fingerprint = {
        ticker: {
            "currency": frame.attrs.get("currency", "EUR"),
            "last_date": str(frame.index[-1]) if not frame.empty else None,
            "last_open": (
                float(pd.to_numeric(frame["open"], errors="coerce").dropna().iloc[-1])
                if not frame.empty
                and "open" in frame
                and not pd.to_numeric(frame["open"], errors="coerce").dropna().empty
                else None
            ),
        }
        for ticker, frame in bars_eur.items()
    }
    digest_payload = {
        "market_date": market_date.isoformat(),
        "prices": sorted(prices_eur.items()),
        "bars": bar_fingerprint,
        "benchmark_price_eur": benchmark_price_eur,
        "assumptions": asdict(assumptions),
        "state_before_snapshot": {
            **asdict(state),
            "positions": [
                _paper_position_to_mapping(position) for position in state.positions
            ],
            "initial_positions": [
                _paper_position_to_mapping(position)
                for position in state.initial_positions
            ],
        },
        "pending_orders": [asdict(order) for order in pending],
        "executed_trades": [asdict(trade) for trade in trades],
        "orders": [asdict(order) for order in orders],
        "engine": state.engine_version,
    }
    input_hash = sha256(
        json.dumps(digest_payload, sort_keys=True, default=str).encode("utf-8")
    ).hexdigest()
    journal.upsert_paper_daily_run(
        simulation_id=int(simulation["id"]),
        market_date=market_date,
        signal_as_of=pd.Timestamp(market_date),
        input_hash=input_hash,
        proposed_actions=[asdict(order) for order in orders],
        executed_actions=[asdict(trade) for trade in trades],
        positions_after=[
            _paper_position_to_mapping(position) for position in state.positions
        ],
        cash_eur=snapshot.cash_eur,
        net_nav_eur=snapshot.nav_net_eur,
        hold_nav_eur=snapshot.buy_hold_nav_eur,
        benchmark_nav_eur=float(snapshot.benchmark_nav_eur or 0.0),
        realized_pnl_eur=snapshot.realized_pnl_ytd_eur,
        unrealized_pnl_eur=snapshot.unrealized_pnl_eur,
        cumulative_costs_eur=snapshot.costs_cumulative_eur,
        tax_reserve_eur=snapshot.tax_reserve_eur,
        coverage_pct=snapshot.data_coverage_pct,
        hold_coverage_pct=snapshot.buy_hold_coverage_pct,
        benchmark_coverage_pct=snapshot.benchmark_coverage_pct,
        warnings=warnings,
        rejected=([] if orders else ["Sin movimiento que supere los guardarraíles"]),
        status=(
            "complete" if min(
                snapshot.data_coverage_pct,
                snapshot.buy_hold_coverage_pct,
                snapshot.benchmark_coverage_pct,
            ) >= 100 else "partial"
        ),
        engine_version=state.engine_version,
    )


def _paper_source_snapshot_date(
    snapshot: pd.DataFrame,
    fallback: date,
) -> date:
    """Fecha real de la fotografía que origina la temporada."""

    if snapshot.empty or "snapshot_date" not in snapshot:
        return fallback
    parsed = pd.to_datetime(snapshot["snapshot_date"], errors="coerce").dropna()
    return parsed.max().date() if not parsed.empty else fallback


def _paper_positions_for_storage(
    state: PaperState,
    seed_payload: list[dict[str, object]],
) -> list[dict[str, object]]:
    """Conserva modo y procedencia sin alterar el modelo matemático."""

    metadata = {
        str(row.get("ticker") or "").strip().upper(): row
        for row in seed_payload
        if str(row.get("ticker") or "").strip()
    }
    stored: list[dict[str, object]] = []
    for position in state.positions:
        source = metadata.get(position.ticker, {})
        stored.append(
            {
                "ticker": position.ticker,
                "quantity": position.quantity,
                "price_eur": position.last_price_eur,
                "value_eur": position.market_value_eur,
                "cost_basis_eur": position.cost_basis_eur,
                "sector": position.sector,
                "currency": "EUR",
                "valuation_mode": _paper_position_valuation_mode(position, source),
                "source_accounts": str(source.get("source_accounts") or ""),
                "display_name": str(source.get("display_name") or position.ticker),
            }
        )
    return stored


def _create_paper_simulation_record(
    journal: object,
    *,
    recorded_by: str,
    market_date: date,
    source_snapshot_date: date,
    initial_state: PaperState,
    initial_cash: float,
    benchmark_price: float,
    seed_payload: list[dict[str, object]],
    assumptions: PaperAssumptions,
    name: str,
) -> int:
    """Persiste una temporada reproducible con la cartera declarada completa."""

    assumptions_payload = {
        **asdict(assumptions),
        "benchmark_initial_price_eur": benchmark_price,
    }
    return int(
        journal.create_paper_simulation(
            name=name,
            start_date=market_date,
            initial_nav_eur=initial_state.initial_nav_eur,
            initial_cash_eur=initial_cash,
            initial_positions=_paper_positions_for_storage(
                initial_state,
                seed_payload,
            ),
            assumptions=assumptions_payload,
            source_snapshot_date=source_snapshot_date,
            benchmark_ticker="SPY",
            strategy_key="weekly_rotation_checked_daily_v2_full_nav",
            engine_version=PAPER_ENGINE_VERSION,
            recorded_by=recorded_by,
        )
    )


def _render_paper_simulation_lab(
    user: AuthConfig,
    journal: object,
    prepared: dict[str, pd.DataFrame],
    reference_data: dict[str, pd.DataFrame],
    summary: list[dict[str, object]],
    fx_snapshot: FxSnapshot,
    market_snapshot: pd.DataFrame,
    favorite_tickers: list[str],
    *,
    buy_fee_eur: float,
    sell_fee_eur: float,
    spread_pct: float,
    fx_cost_pct: float,
    tax_rate_pct: float,
) -> None:
    """Laboratorio persistente: propone y mide, pero nunca envía órdenes reales."""

    st.markdown("### Laboratorio virtual")
    st.info(
        "**SIMULACIÓN** · No conecta con tu bróker, no modifica tu cartera real y "
        "no convierte una puntuación técnica en una orden de venta."
    )
    st.caption(
        "Seguimiento diario de una copia de tus posiciones para comprobar el método "
        "antes de plantear cambios reales."
    )
    with st.expander("Cómo funciona el laboratorio", expanded=False):
        st.caption(
            "Al abrir Laboratorio con datos nuevos registra como máximo una valoración por "
            "sesión. Evalúa a diario, pero el método estricto sólo puede iniciar un "
            "salto por semana. Las señales se ejecutan virtualmente desde la primera "
            "apertura posterior; nunca conecta con el bróker. Una lectura débil de "
            "entrada significa «no comprar ahora», no «vender automáticamente»."
        )
    if "valuation_mode" not in getattr(PaperPosition, "__dataclass_fields__", {}):
        st.error(
            "El laboratorio está pausado porque el servidor aún conserva una versión "
            "anterior del motor. Recarga la aplicación después del despliegue; no se "
            "creará ni ejecutará ninguna operación virtual mientras tanto."
        )
        return
    rebuild_notice = st.session_state.pop("paper_rebuild_notice", "")
    if rebuild_notice:
        st.warning(str(rebuild_notice))
    required = (
        "create_paper_simulation",
        "list_paper_simulations",
        "upsert_paper_daily_run",
        "list_paper_daily_runs",
    )
    if not all(hasattr(journal, method) for method in required):
        st.info("El almacenamiento del laboratorio aún no está disponible.")
        return

    try:
        simulations = journal.list_paper_simulations(status="active")
    except (JournalStorageError, ValueError, AttributeError) as exc:
        st.warning(
            "No se pudo abrir el laboratorio. Aplica la migración de simulación "
            f"paper en Supabase y vuelve a intentarlo: {exc}"
        )
        return

    prices_eur, bars_eur, benchmark_price = _paper_eur_market_data(
        prepared,
        reference_data,
        fx_snapshot,
        market_snapshot,
        use_snapshot_fallback=simulations.empty,
    )
    market_date = _paper_market_date(prepared, reference_data)
    session_closed = (
        market_date is not None and us_daily_session_is_closed(market_date)
    )
    if market_date is not None and not session_closed:
        st.warning(
            f"La barra de SPY del {market_date.isoformat()} todavía no se puede "
            "registrar como cierre diario. El laboratorio espera hasta las 16:30 "
            "de Nueva York; tampoco acepta fechas futuras ni de fin de semana. "
            "Se conserva el último registro: no se inicia ni reconstruye una "
            "temporada y no se ejecutan operaciones virtuales con esta barra."
        )
    seed_payload, initial_cash = _paper_seed_payload(
        market_snapshot,
        prices_eur,
        summary,
    )
    seed_diagnostic = _paper_seed_diagnostics(market_snapshot, seed_payload)
    assumptions = PaperAssumptions(
        buy_fee_eur=max(0.0, buy_fee_eur),
        sell_fee_eur=max(0.0, sell_fee_eur),
        spread_pct=max(0.0, spread_pct),
        slippage_pct=0.10,
        fx_cost_pct=max(0.0, fx_cost_pct),
        tax_reserve_rate_pct=max(0.0, tax_rate_pct),
    )
    initial_state: PaperState | None = None
    if seed_payload and session_closed and market_date is not None and benchmark_price is not None:
        initial_state = seed_paper_portfolio(
            seed_payload,
            cash_eur=initial_cash,
            benchmark_price_eur=benchmark_price,
            portfolio_id="preview",
            as_of=market_date,
        )

    account_rows = list(seed_diagnostic.get("accounts") or [])
    account_table = pd.DataFrame(account_rows)
    if not account_table.empty:
        account_table = account_table.rename(
            columns={
                "platform": "Cuenta",
                "positions": "Posiciones",
                "value_eur": "Valor declarado",
                "included_value_eur": "Incluido en NAV",
                "market_value_eur": "Valorable a mercado",
            }
        )

    if simulations.empty:
        if initial_state is None or market_date is None or benchmark_price is None:
            st.info(
                "Para iniciar hacen falta la cartera cotizada, un cierre reciente y "
                "la referencia SPY convertida a euros. Actualiza precios primero."
            )
            return
        st.info(
            f"Semilla preparada: {len(initial_state.positions)} posiciones cotizadas, "
            f"{initial_state.initial_nav_eur:,.2f} € virtuales y "
            f"{float(seed_diagnostic.get('included_coverage_pct') or 0.0):.0f}% "
            "del capital declarado incluido."
        )
        if not account_table.empty:
            st.dataframe(
                account_table,
                hide_index=True,
                width="stretch",
                column_config={
                    "Valor declarado": st.column_config.NumberColumn(format="%.2f €"),
                    "Incluido en NAV": st.column_config.NumberColumn(format="%.2f €"),
                    "Valorable a mercado": st.column_config.NumberColumn(format="%.2f €"),
                },
            )
        frozen_seed = list(seed_diagnostic.get("frozen") or [])
        if frozen_seed:
            st.warning(
                f"{len(frozen_seed)} posiciones se conservarán por su último valor "
                "declarado. No se revalorizarán ni podrán rotarse hasta disponer "
                "de cantidad y precio verificables."
            )
        start_simulation = st.button(
            "Iniciar temporada virtual",
            type="primary",
            icon=":material/science:",
            width="stretch",
            key="paper_start_simulation",
        )
        if start_simulation:
            try:
                _create_paper_simulation_record(
                    journal,
                    recorded_by=user.username,
                    market_date=market_date,
                    source_snapshot_date=_paper_source_snapshot_date(
                        market_snapshot,
                        market_date,
                    ),
                    initial_state=initial_state,
                    initial_cash=initial_cash,
                    benchmark_price=benchmark_price,
                    seed_payload=seed_payload,
                    assumptions=assumptions,
                    name=f"Método prudente · {market_date.isoformat()}",
                )
            except (JournalStorageError, ValueError, AttributeError) as exc:
                st.error(f"No se pudo iniciar la temporada virtual: {exc}")
            else:
                st.rerun()
        return

    simulation = simulations.sort_values(["start_date", "id"]).iloc[-1].to_dict()
    stored_initial = _paper_json_value(simulation.get("initial_positions_json"), [])
    stored_tickers = {
        str(row.get("ticker") or "").strip().upper()
        for row in (stored_initial if isinstance(stored_initial, list) else [])
        if isinstance(row, dict) and str(row.get("ticker") or "").strip()
    }
    expected_tickers = set(seed_diagnostic.get("expected") or [])
    absent_from_season = sorted(expected_tickers - stored_tickers)
    if absent_from_season:
        st.error(
            "La temporada activa es parcial: no representa las dos cuentas. "
            f"Faltan {len(absent_from_season)} posiciones y su saldo no debe usarse "
            "para evaluar el método."
        )
        current_nav = float(simulation.get("initial_nav_eur") or 0.0)
        expected_nav = initial_state.initial_nav_eur if initial_state is not None else 0.0
        correction_metrics = st.columns(3)
        correction_metrics[0].metric("Temporada parcial", f"{current_nav:,.2f} €")
        correction_metrics[1].metric("Dos cuentas", f"{expected_nav:,.2f} €")
        correction_metrics[2].metric(
            "Diferencia no incluida",
            f"{max(0.0, expected_nav - current_nav):,.2f} €",
        )
        if not account_table.empty:
            st.dataframe(
                account_table,
                hide_index=True,
                width="stretch",
                column_config={
                    "Valor declarado": st.column_config.NumberColumn(format="%.2f €"),
                    "Incluido en NAV": st.column_config.NumberColumn(format="%.2f €"),
                    "Valorable a mercado": st.column_config.NumberColumn(format="%.2f €"),
                },
            )
        can_rebuild = (
            initial_state is not None
            and market_date is not None
            and benchmark_price is not None
        )
        rebuild = st.button(
            "Corregir Día 1 con las dos cuentas",
            type="primary",
            icon=":material/restart_alt:",
            width="stretch",
            disabled=not can_rebuild,
            key="paper_rebuild_complete_portfolio",
        )
        if rebuild and can_rebuild and initial_state is not None:
            try:
                _create_paper_simulation_record(
                    journal,
                    recorded_by=user.username,
                    market_date=market_date,
                    source_snapshot_date=_paper_source_snapshot_date(
                        market_snapshot,
                        market_date,
                    ),
                    initial_state=initial_state,
                    initial_cash=initial_cash,
                    benchmark_price=float(benchmark_price),
                    seed_payload=seed_payload,
                    assumptions=assumptions,
                    name=f"Método prudente completo · {market_date.isoformat()}",
                )
            except (JournalStorageError, ValueError, AttributeError) as exc:
                st.error(
                    "No se pudo reconstruir la temporada completa. No se ha modificado "
                    "la cartera real ni se ha ejecutado ninguna orden."
                )
                with st.expander("Detalle técnico", expanded=False):
                    st.code(str(exc))
            else:
                try:
                    journal.set_paper_simulation_status(
                        int(simulation["id"]),
                        "archived",
                    )
                except (JournalStorageError, ValueError, AttributeError) as exc:
                    # La temporada nueva ya es la de id más alto y será la
                    # seleccionada. Evitamos repetir el alta y dejamos visible
                    # que la cabecera antigua necesita archivarse después.
                    st.session_state["paper_rebuild_notice"] = (
                        "La temporada completa se creó, pero la anterior no pudo "
                        f"archivarse automáticamente: {exc}"
                    )
                st.rerun()
        return

    try:
        runs = journal.list_paper_daily_runs(int(simulation["id"]))
    except (JournalStorageError, ValueError, AttributeError) as exc:
        st.warning(f"No se pudo leer el historial virtual: {exc}")
        return

    if session_closed and market_date is not None and benchmark_price is not None:
        last_date = (
            pd.to_datetime(runs["market_date"], errors="coerce").max().date()
            if not runs.empty
            else None
        )
        if last_date is None or market_date > last_date:
            try:
                _record_paper_session(
                    journal,
                    simulation,
                    runs,
                    summary,
                    favorite_tickers,
                    prepared,
                    prices_eur,
                    bars_eur,
                    benchmark_price,
                    market_date,
                )
                runs = journal.list_paper_daily_runs(int(simulation["id"]))
            except (JournalStorageError, ValueError, AttributeError) as exc:
                st.warning(f"La sesión virtual no se pudo registrar: {exc}")

    snapshots = _paper_snapshots_from_runs(runs)
    scorecard = compute_paper_scorecard(snapshots)
    if not snapshots:
        st.info("La temporada está creada; falta una sesión de mercado valorable.")
        return
    latest = snapshots[-1]
    metrics = st.columns(4)
    metrics[0].metric(
        "Virtual neto" if latest.data_coverage_pct >= 100 else "Virtual neto (parcial)",
        f"{latest.nav_net_eur:,.2f} €",
    )
    metrics[1].metric(
        "Frente a mantener",
        "N/D"
        if scorecard.get("excess_vs_hold_pct") is None
        else f"{float(scorecard['excess_vs_hold_pct']):+.2f} pp",
    )
    metrics[2].metric(
        "Frente a S&P 500",
        "N/D"
        if scorecard.get("excess_vs_benchmark_pct") is None
        else f"{float(scorecard['excess_vs_benchmark_pct']):+.2f} pp",
    )
    metrics[3].metric("Costes acumulados", f"{latest.costs_cumulative_eur:,.2f} €")
    drawdown_text = (
        f"{float(scorecard['maximum_drawdown_pct']):.2f}%"
        if scorecard.get("maximum_drawdown_pct") is not None else "N/D"
    )
    st.caption(
        f"Último registro: {latest.as_of.isoformat()} · "
        f"{int(scorecard.get('sessions') or 0)} sesiones · precios frescos sobre "
        f"{latest.data_coverage_pct:.0f}% del valor total · reserva fiscal estimada "
        f"{latest.tax_reserve_eur:,.2f} € · drawdown máximo "
        f"{drawdown_text}."
    )
    st.caption(
        f"Cobertura: estrategia {latest.data_coverage_pct:.0f}% · "
        f"mantener {latest.buy_hold_coverage_pct:.0f}% · "
        f"índice {latest.benchmark_coverage_pct:.0f}%. "
        "Las sesiones antiguas sin cobertura registrada no acreditan una mejora."
    )
    if scorecard.get("status") == "Referencia incompleta":
        st.warning(
            "La comparación está incompleta. El saldo conserva las últimas valoraciones "
            "conocidas, pero no acredita rentabilidad ni ventaja frente a las referencias."
        )
    frozen_initial = [
        row
        for row in (stored_initial if isinstance(stored_initial, list) else [])
        if isinstance(row, dict)
        and str(row.get("valuation_mode") or "market").strip().lower() == "frozen"
    ]
    if frozen_initial:
        frozen_value = sum(
            float(row.get("value_eur") or 0.0) for row in frozen_initial
        )
        st.info(
            f"El saldo incluye {len(frozen_initial)} posiciones manuales por "
            f"{frozen_value:,.2f} €. Permanecen congeladas: no generan rentabilidad, "
            "impuestos ni propuestas de venta hasta tener datos verificables."
        )

    latest_run = runs.sort_values(["market_date", "id"]).iloc[-1].to_dict()
    proposed = _paper_json_value(latest_run.get("proposed_actions_json"), [])
    executed = _paper_json_value(latest_run.get("executed_actions_json"), [])
    strict = [
        item for item in proposed if isinstance(item, dict) and item.get("scenario") == "strict"
    ] if isinstance(proposed, list) else []
    challenger = [
        item for item in proposed if isinstance(item, dict) and item.get("scenario") == "challenger"
    ] if isinstance(proposed, list) else []
    strict_sells = [
        item
        for item in strict
        if str(item.get("side") or "").strip().casefold() in {"venta", "sell"}
    ]
    strict_buys = [
        item
        for item in strict
        if str(item.get("side") or "").strip().casefold() in {"compra", "buy"}
    ]
    decision_columns = st.columns(3)
    with decision_columns[0]:
        st.markdown("**Entrada nueva**")
        if strict_buys:
            st.write(
                "Estudiar "
                + ", ".join(
                    str(item.get("ticker") or "").strip()
                    for item in strict_buys
                    if str(item.get("ticker") or "").strip()
                )
            )
        else:
            st.write("Esperar")
    with decision_columns[1]:
        st.markdown("**Posición existente**")
        if strict_sells:
            st.write(
                "Revisar "
                + ", ".join(
                    str(item.get("ticker") or "").strip()
                    for item in strict_sells
                    if str(item.get("ticker") or "").strip()
                )
            )
        else:
            st.write("Sin salida propuesta")
    with decision_columns[2]:
        st.markdown("**Acción simulada**")
        st.write(
            "Orden virtual para próxima apertura"
            if strict
            else "Ninguna · mantener"
        )
    st.caption(
        "Primero se evalúa si la posición sigue sana; después, por separado, si "
        "existe una alternativa suficientemente mejor tras costes e impuestos."
    )
    if strict:
        st.markdown("**Rotación virtual que se pondría a prueba en la próxima apertura**")
        st.dataframe(
            pd.DataFrame(strict).rename(
                columns={
                    "ticker": "Ticker",
                    "side": "Acción virtual",
                    "target_value_eur": "Importe virtual",
                    "reason": "Motivo",
                }
            ).loc[:, ["Acción virtual", "Ticker", "Importe virtual", "Motivo"]],
            hide_index=True,
            width="stretch",
            column_config={
                "Importe virtual": st.column_config.NumberColumn(format="%.2f €")
            },
        )
    else:
        st.success(
            "En la última sesión registrada el método estricto mantiene la cartera. "
            "No operar también es una "
            "decisión y evita convertir ruido diario en comisiones."
        )
    if strict_sells:
        st.warning(
            "Alerta técnica, no orden real. La simulación sólo estudia la salida si "
            "la tesis se deteriora o existe una alternativa claramente mejor; una "
            "mala puntuación de entrada, por sí sola, no obliga a vender."
        )
    if isinstance(executed, list) and executed:
        st.markdown("**Movimientos virtuales de la última sesión**")
        executed_frame = pd.DataFrame(
            [item for item in executed if isinstance(item, dict)]
        )
        if not executed_frame.empty:
            costs = pd.Series(0.0, index=executed_frame.index)
            for column in ("fee_eur", "spread_eur", "slippage_eur", "fx_cost_eur"):
                if column in executed_frame:
                    costs = costs.add(
                        pd.to_numeric(executed_frame[column], errors="coerce").fillna(0.0),
                        fill_value=0.0,
                    )
            executed_frame["Costes"] = costs
            executed_frame = executed_frame.rename(
                columns={
                    "side": "Acción",
                    "ticker": "Ticker",
                    "gross_eur": "Importe bruto",
                    "realized_pnl_eur": "Resultado realizado",
                    "filled_at": "Ejecución",
                }
            )
            st.dataframe(
                executed_frame.loc[
                    :,
                    [
                        "Acción",
                        "Ticker",
                        "Importe bruto",
                        "Costes",
                        "Resultado realizado",
                        "Ejecución",
                    ],
                ],
                hide_index=True,
                width="stretch",
                column_config={
                    "Importe bruto": st.column_config.NumberColumn(format="%.2f €"),
                    "Costes": st.column_config.NumberColumn(format="%.2f €"),
                    "Resultado realizado": st.column_config.NumberColumn(format="%+.2f €"),
                },
            )
    if challenger:
        with st.expander("Hipótesis challenger · se registra, no se ejecuta", expanded=False):
            st.caption(
                "Sirve para aprender si una regla algo menos estricta habría mejorado "
                "el resultado. No altera ni siquiera la cartera virtual principal."
            )
            st.dataframe(
                pd.DataFrame(challenger).rename(
                    columns={
                        "ticker": "Ticker",
                        "side": "Acción",
                        "target_value_eur": "Importe virtual",
                        "reason": "Motivo",
                    }
                ).loc[:, ["Acción", "Ticker", "Importe virtual", "Motivo"]],
                hide_index=True,
                width="stretch",
            )

    history = pd.DataFrame(
        {
            "Fecha": [snapshot.as_of for snapshot in snapshots],
            "Método neto": [
                snapshot.nav_net_eur if snapshot.data_coverage_pct >= 100 else None
                for snapshot in snapshots
            ],
            "Mantener": [
                snapshot.buy_hold_nav_eur if snapshot.buy_hold_coverage_pct >= 100 else None
                for snapshot in snapshots
            ],
            "S&P 500": [
                snapshot.benchmark_nav_eur if snapshot.benchmark_coverage_pct >= 100 else None
                for snapshot in snapshots
            ],
        }
    ).set_index("Fecha")
    st.line_chart(history, height=280)
    st.caption(
        "Objetivo del laboratorio: comprobar si las reglas mejoran después de costes, "
        "impuestos estimados y riesgo. No promete beneficios diarios ni sustituye una "
        "decisión personal de inversión."
    )


def _render_thesis_override(
    journal: object,
    snapshot: pd.DataFrame,
    held_tickers: list[str],
    *,
    actor_username: str,
    expanded: bool = False,
) -> None:
    """Permite declarar o restablecer una ruptura de tesis sin fingir automatismo."""

    if snapshot.empty or not held_tickers:
        return
    current = thesis_invalidations(snapshot)
    contexts = position_contexts_from_snapshot(snapshot.to_dict("records"))
    with st.expander(
        "Revisión manual de tesis",
        expanded=expanded,
        icon=":material/fact_check:",
    ):
        st.caption(
            "Úsalo sólo si ha cambiado un hecho del negocio, no por una caída de precio. "
            "El rojo significa revisar una posible salida; nunca vender automáticamente."
        )
        selected = st.selectbox(
            "Posición",
            held_tickers,
            key="home_thesis_ticker",
        )
        position_context = contexts.get(selected, {})
        strategy_options = {
            "previous_thesis": "Mantener tesis / estrategia previa",
            "technical": "Momento técnico original",
            PRIMARY_STRATEGY_ID: "Crecimiento y momentum",
            COMPARATIVE_STRATEGY_ID: "Calidad, valoración, tesis y riesgo",
        }
        saved_strategy = str(position_context.get("strategy_id") or "previous_thesis")
        if saved_strategy not in strategy_options:
            strategy_options[saved_strategy] = str(
                position_context.get("strategy_label") or saved_strategy
            )
        st.caption(
            "Asignación manual del plan: guardarlo no compra, vende ni cambia cantidades. "
            "Se aplica a las líneas guardadas del ticker seleccionado. "
            "Sin una asignación explícita se conserva el criterio previo."
        )
        with st.form(f"home_position_plan_form_{selected}"):
            assigned_strategy = st.selectbox(
                "Estrategia de esta posición",
                list(strategy_options),
                index=list(strategy_options).index(saved_strategy),
                format_func=lambda value: strategy_options[value],
            )
            assigned_horizon = st.text_input(
                "Horizonte de esta posición",
                value=(
                    str(position_context.get("horizon") or "")
                    if position_context.get("horizon") != "No documentado"
                    else ""
                ),
                placeholder="Ej.: 6–12 meses; revisión trimestral",
                max_chars=100,
            )
            assigned_thesis = st.text_area(
                "Tesis que justifica mantener esta posición",
                value=str(position_context.get("thesis") or ""),
                max_chars=4000,
            )
            save_plan = st.form_submit_button("Guardar plan de esta posición", width="stretch")
        if save_plan:
            try:
                plan_rows = build_position_plan_update_rows(
                    snapshot,
                    selected,
                    strategy=str(assigned_strategy),
                    horizon=assigned_horizon,
                    thesis=assigned_thesis,
                )
                journal.upsert_portfolio_snapshot_positions(
                    plan_rows,
                    recorded_by=actor_username,
                )
            except (JournalStorageError, ValueError, AttributeError) as exc:
                st.error(str(exc))
            else:
                st.success("Plan guardado; no se ha ejecutado ninguna operación.")
                st.rerun()
        st.markdown("#### Estado de la tesis")
        with st.form(f"home_thesis_form_{selected}"):
            invalidated = st.checkbox(
                "He confirmado que la tesis empresarial se ha invalidado",
                value=selected in current,
            )
            reason = st.text_input(
                "Hecho que ha cambiado la tesis",
                value=current.get(selected, ""),
                placeholder="Ej.: deterioro estructural de caja y retirada de la guía…",
                help="Sólo es obligatorio cuando marcas la tesis como invalidada.",
            )
            submitted = st.form_submit_button(
                "Guardar estado de tesis",
                type="primary",
                width="stretch",
            )
        if submitted:
            try:
                rows = build_thesis_update_rows(
                    snapshot,
                    selected,
                    invalidated=invalidated,
                    reason=reason,
                )
                journal.upsert_portfolio_snapshot_positions(
                    rows,
                    recorded_by=actor_username,
                )
            except (JournalStorageError, ValueError, AttributeError) as exc:
                st.error(str(exc))
            else:
                st.success("Estado de tesis guardado en la fotografía de cartera.")
                st.rerun()


def _search_result_label(result: TickerSearchResult) -> str:
    details = f" — {result.details}" if result.details else ""
    return f"{result.label}{details}"


def _search_market_options(results: list[TickerSearchResult]) -> list[str]:
    markets = sorted(
        {search_result_market_group(result) for result in results},
        key=lambda value: (value == "Otros mercados", value.casefold()),
    )
    return ["Todos los mercados", *markets]


def _search_result_indices(
    results: list[TickerSearchResult],
    market: str,
) -> list[int]:
    return [
        index
        for index, result in enumerate(results)
        if market == "Todos los mercados"
        or search_result_market_group(result) == market
    ]


def _clear_session_key(key: str) -> None:
    """Descarta una selección dependiente cuando cambia su filtro."""

    st.session_state.pop(key, None)


def _set_navigation(
    section: str,
    subsection_key: str | None = None,
    subsection: str | None = None,
) -> None:
    """Encola un cambio de pantalla para aplicarlo antes de crear los widgets."""

    st.session_state["_requested_main_navigation"] = section
    if subsection_key and subsection:
        request_key = {
            "analysis_company_navigation": "_requested_analysis_company_navigation",
            "analysis_strategy_navigation": "_requested_analysis_strategy_navigation",
            "analysis_validation_navigation": "_requested_analysis_validation_navigation",
            "favorite_view": "_requested_favorite_view",
            "portfolio_navigation": "_requested_portfolio_navigation",
            "more_navigation": "_requested_more_navigation",
        }.get(subsection_key)
        if request_key:
            st.session_state[request_key] = subsection


def _open_capital_projection() -> None:
    """Abre la planificación desde una estrategia sin devolverla a Analizar."""

    st.session_state["_requested_main_navigation"] = "Carteras"
    st.session_state["_requested_portfolio_navigation"] = "Plan de capital"


def _request_analysis_page(page: str) -> None:
    """Cambia entre Radar y Entradas sin tocar directamente el widget visible."""

    st.session_state["_requested_main_navigation"] = "Analizar"
    st.session_state["_requested_analysis_navigation"] = page


def _investment_workspace_action(action: str, value: str | None = None) -> None:
    """Passive navigation, except the explicit company-analysis/review actions."""
    if action == "horizon" and value in {"days", "weeks", "long_term"}:
        _set_navigation("Invertir")
        st.session_state["investment_horizon"] = value
    elif action == "company" and value:
        _open_ticker_analysis(value)
    elif action == "portfolio":
        _set_navigation("Carteras", "portfolio_navigation", "Privada")
    elif action == "plan":
        _set_navigation("Carteras", "portfolio_navigation", "Plan por posición")
        st.session_state["_requested_plan_ticker"] = value
    elif action == "results":
        _set_navigation("Resultados")
    elif action == "refresh":
        st.session_state["_investment_review_requested"] = True
    elif action == "model_details":
        _request_analysis_page("Validar")
        st.session_state["_requested_analysis_validation_navigation"] = "Resultados del modelo"
    elif action == "real_returns":
        _set_navigation("Carteras", "portfolio_navigation", "Privada")
        st.session_state["private_journal_navigation"] = "Resultado real aproximado"


def _refresh_investment_review(journal, group_journal):
    """Collect a private, temporary review; never send or reserve an email."""
    owner = str(journal.owner)
    journals = {owner: journal, GROUP_PORTFOLIO_OWNER: group_journal}
    result = {}

    def receive(report, snapshots):
        result.update(owner=owner, report=report, snapshots=snapshots)

    run_daily_alerts(owner=owner, journal_factory=journals.__getitem__, review_receiver=receive)
    return result


def _open_current_investment_home() -> None:
    st.query_params.pop("digest", None)
    _set_navigation("Inicio")


def _saved_investment_context(journal: object, *, with_snapshots: bool = False):
    """Read the exact context for each method, without requesting market data."""
    reader = getattr(journal, "get_latest_daily_score_report", None)
    report = reader() if callable(reader) else None
    preview = st.session_state.get("_investment_manual_review", {})
    manual_report = preview.get("report") if preview.get("owner") == getattr(journal, "owner", None) else None
    if isinstance(manual_report, dict) and (
        not isinstance(report, dict) or str(manual_report.get("as_of") or "") >= str(report.get("as_of") or "")
    ):
        return manual_report, preview.get("snapshots") if with_snapshots else None
    if not isinstance(report, dict):
        return {}, None
    snapshots = None
    if with_snapshots:
        sessions = set()
        for row in report.get("rows", []):
            try:
                sessions.add(date.fromisoformat(str(row.get("session"))).isoformat())
            except (ValueError, TypeError, AttributeError):
                continue
        bounded_reader = getattr(journal, "list_analysis_snapshots_for_sessions", None)
        if sessions and callable(bounded_reader):
            try:
                snapshots = bounded_reader(sorted(sessions, reverse=True)[:5])
            except (JournalStorageError, ValueError, AttributeError):
                st.warning("La revisión de crecimiento está disponible, pero falta enlazar "
                    "el contexto técnico y los planes. Esos apartados quedan pendientes, no son señales de venta.")
    return report, snapshots


def _render_investment_position_plan(journal: object, *, actor_username: str) -> None:
    """Explicit plan editor; never revalues, reconciles or changes quantities on open."""
    st.subheader("Plan por posición")
    st.write("Define para qué mantienes cada posición y qué hecho te haría salir.")
    st.caption("Sólo el botón Guardar cambia el plan. No ejecuta compras o ventas. "
        "El informe diario conservará el plan que conocía al generarse; el nuevo aparecerá en la próxima revisión.")
    try:
        snapshot, _ = latest_portfolio_snapshot(journal.list_portfolio_snapshot_positions())
    except (JournalStorageError, ValueError, AttributeError):
        st.error("No se pudo consultar la fotografía privada. No se ha modificado nada.")
        return
    eligible = _rotation_eligible_snapshot(snapshot)
    tickers = set()
    for value in eligible.get("analysis_ticker", pd.Series(dtype=str)).dropna():
        if str(value).strip():
            try:
                tickers.add(resolve_analysis_ticker(str(value)))
            except ValueError:
                continue
    tickers = sorted(tickers)
    if not tickers:
        st.info("No hay posiciones con ticker en la fotografía guardada. Revisa primero tu cartera.")
        return
    requested = st.session_state.pop("_requested_plan_ticker", None)
    if requested in tickers:
        st.session_state["home_thesis_ticker"] = requested
    elif st.session_state.get("home_thesis_ticker") not in tickers:
        st.session_state["home_thesis_ticker"] = tickers[0]
    _render_thesis_override(journal, snapshot, tickers, actor_username=actor_username, expanded=True)


def _request_all_favorite_refresh(destination: str = "Radar") -> None:
    """Solicita un análisis completo usando los cierres vigentes cuando existen."""

    st.session_state["_force_all_favorite_refresh"] = True
    st.session_state["_requested_main_navigation"] = "Analizar"
    if destination in STRATEGY_OPTIONS:
        st.session_state["_requested_analysis_navigation"] = "Estrategias"
        st.session_state["_requested_analysis_strategy_navigation"] = destination
    else:
        st.session_state["_requested_analysis_navigation"] = (
            destination if destination in ANALYSIS_OPTIONS else "Radar"
        )


def _request_radar_prices() -> None:
    st.session_state["_radar_price_refresh"] = True


def _request_complete_review() -> None:
    """Revisa favoritas y posiciones antes de explorar small caps líquidas."""

    st.session_state["_force_all_favorite_refresh"] = True
    st.session_state["_pending_speculative_discovery"] = True
    st.session_state["_complete_review_started_at"] = pd.Timestamp.now(
        tz="UTC"
    ).isoformat()
    st.session_state["_requested_main_navigation"] = "Analizar"
    st.session_state["_requested_analysis_navigation"] = "Radar"


def _speculative_retry_wait_minutes(
    now: pd.Timestamp | None = None,
) -> int:
    """Minutos que faltan para permitir otra consulta tras un rate limit."""

    raw_retry_after = str(
        st.session_state.get("_speculative_retry_after", "") or ""
    ).strip()
    if not raw_retry_after:
        return 0
    try:
        retry_after = pd.Timestamp(raw_retry_after)
        current = now or pd.Timestamp.now(tz="UTC")
        if retry_after.tzinfo is None:
            retry_after = retry_after.tz_localize("UTC")
        if current.tzinfo is None:
            current = current.tz_localize("UTC")
        seconds = (retry_after - current).total_seconds()
    except (TypeError, ValueError):
        return 0
    if seconds <= 0:
        return 0
    return max(1, int((seconds + 59) // 60))


def _request_speculative_search() -> None:
    """Inicia el screener; si falta revisar favoritas, las completa primero."""

    if _speculative_retry_wait_minutes() > 0:
        return
    st.session_state["_pending_speculative_discovery"] = True
    st.session_state["_requested_main_navigation"] = "Analizar"
    st.session_state["_requested_analysis_navigation"] = "Estrategias"
    st.session_state["_requested_analysis_strategy_navigation"] = "Especulativas"


def _sync_analysis_ticker(source_key: str) -> None:
    """Mantiene la misma empresa activa entre las herramientas de Analizar."""

    ticker = str(st.session_state.get(source_key, "") or "").strip()
    if ticker:
        st.session_state["analysis_ticker"] = resolve_analysis_ticker(ticker)


def _reset_analysis_company_picker() -> None:
    """Limpia el texto de búsqueda sin olvidar la empresa que está abierta."""

    st.session_state["analysis_picker_revision"] = int(
        st.session_state.get("analysis_picker_revision", 0) or 0
    ) + 1
    st.session_state.pop("analysis_picker_results", None)
    st.session_state.pop("analysis_picker_last_query", None)
    st.session_state.pop("analysis_picker_market", None)
    st.session_state.pop("analysis_picker_result", None)


def _continue_search_in_favorites(
    query: str,
    results: list[TickerSearchResult],
) -> None:
    """Lleva una búsqueda rápida a la pantalla donde puede guardarse."""

    st.session_state["_requested_main_navigation"] = "Favoritos"
    st.session_state["_requested_favorite_view"] = "Añadir empresa"
    st.session_state["favorite_search_query"] = query
    st.session_state["favorite_search_results"] = results
    st.session_state.pop("favorite_market_filter", None)
    st.session_state.pop("favorite_search_result", None)


def _open_ticker_analysis(ticker: str) -> None:
    """Abre una ficha con los datos guardados, sin lanzar una descarga."""

    if not ticker.strip():
        return
    normalized = resolve_analysis_ticker(ticker)
    recent = st.session_state.get("recent_analysis_tickers", [])
    st.session_state["recent_analysis_tickers"] = merge_analysis_ticker_sources(
        [normalized],
        recent if isinstance(recent, list) else [],
    )[:20]
    # No se modifican directamente claves pertenecientes a widgets. Streamlit
    # rechaza esos cambios si los menús ya se crearon durante la interacción.
    st.session_state["_requested_main_navigation"] = "Analizar"
    st.session_state["_requested_analysis_navigation"] = "Empresa"
    st.session_state["_requested_analysis_company_navigation"] = (
        "Análisis individual"
    )
    st.session_state["_requested_analysis_ticker"] = normalized
    _reset_analysis_company_picker()


def _request_company_market(ticker: str) -> None:
    """Solicita actualizar una sola ficha mediante su botón explícito."""
    _open_ticker_analysis(ticker)
    st.session_state["_pending_analysis_ticker"] = resolve_analysis_ticker(ticker)


def _open_ticker_comparison(tickers: list[str]) -> None:
    """Lleva una selección múltiple al comparador sin perder sus empresas."""

    selected = merge_analysis_ticker_sources(tickers)[:10]
    if len(selected) < 2:
        return
    st.session_state["_comparison_seed_tickers"] = selected
    st.session_state["_requested_main_navigation"] = "Analizar"
    st.session_state["_requested_analysis_navigation"] = "Empresa"
    st.session_state["_requested_analysis_company_navigation"] = "Comparar empresas"


def _clear_table_selection(revision_key: str, revision: int) -> None:
    st.session_state[revision_key] = revision + 1


def render_ticker_dataframe(
    frame: pd.DataFrame,
    *,
    key: str,
    ticker_column: str = "Ticker",
    column_config: dict[str, object] | None = None,
    height: int | str = "auto",
) -> list[str]:
    """Muestra una tabla con selección múltiple y acciones sin doble significado."""

    visible = frame.reset_index(drop=True)
    revision_key = f"{key}_selection_revision"
    revision = int(st.session_state.get(revision_key, 0) or 0)
    event = st.dataframe(
        visible,
        width="stretch",
        height=height,
        hide_index=True,
        column_config=column_config,
        key=f"{key}_{revision}",
        on_select="rerun",
        selection_mode="multi-row",
    )
    selected_rows = list(getattr(event.selection, "rows", []) or [])
    if not selected_rows or ticker_column not in visible.columns:
        return []
    selected_tickers = merge_analysis_ticker_sources(
        str(visible.iloc[int(row)].get(ticker_column, "") or "")
        for row in selected_rows
        if 0 <= int(row) < len(visible)
    )
    if not selected_tickers:
        return []

    st.caption(
        f"{len(selected_tickers)} seleccionada(s). Abrir muestra una empresa; "
        "Comparar utiliza varias."
    )
    action_a, action_b, action_c = st.columns([1.3, 1.3, 0.8])
    open_ticker = selected_tickers[0]
    if len(selected_tickers) > 1:
        open_ticker = action_a.selectbox(
            "Empresa que quieres abrir",
            selected_tickers,
            key=f"{key}_open_choice_{revision}",
            label_visibility="collapsed",
        )
    else:
        action_a.button(
            f"Abrir {open_ticker}",
            icon=":material/open_in_new:",
            type="primary",
            width="stretch",
            key=f"{key}_open_{revision}",
            on_click=_open_ticker_analysis,
            args=(open_ticker,),
        )
    if len(selected_tickers) > 1:
        action_b.button(
            f"Comparar ({min(len(selected_tickers), 10)})",
            icon=":material/compare_arrows:",
            type="primary",
            width="stretch",
            key=f"{key}_compare_{revision}",
            on_click=_open_ticker_comparison,
            args=(selected_tickers,),
        )
        action_a.button(
            f"Abrir {open_ticker}",
            icon=":material/open_in_new:",
            width="stretch",
            key=f"{key}_open_many_{revision}_{open_ticker}",
            on_click=_open_ticker_analysis,
            args=(open_ticker,),
        )
    else:
        action_b.button(
            "Comparar",
            disabled=True,
            width="stretch",
            key=f"{key}_compare_disabled_{revision}",
            help="Selecciona al menos dos empresas.",
        )
    action_c.button(
        "Limpiar",
        icon=":material/close:",
        width="stretch",
        key=f"{key}_clear_{revision}",
        on_click=_clear_table_selection,
        args=(revision_key, revision),
    )
    return selected_tickers


def _set_growth_radar_group(group: str) -> None:
    """Activa uno de los accesos rápidos del radar dinámico."""

    st.session_state["growth_radar_group"] = group


def _select_growth_radar_ticker(ticker: str) -> None:
    """Selecciona una empresa sin abandonar el plan de crecimiento y momentum."""

    normalized = resolve_analysis_ticker(ticker)
    if normalized:
        st.session_state["growth_selected_ticker"] = normalized


def _close_quick_company_search() -> None:
    """Fuerza un panel nuevo y cerrado después de completar una acción."""

    revision = int(st.session_state.get("quick_company_search_revision", 0) or 0)
    st.session_state["quick_company_search_revision"] = revision + 1
    st.session_state.pop("quick_company_search_results", None)
    st.session_state.pop("quick_company_search_last_query", None)
    st.session_state.pop("quick_company_market_filter", None)
    st.session_state.pop("quick_company_search_result", None)


def _open_quick_company_analysis(ticker: str) -> None:
    _open_ticker_analysis(ticker)
    _close_quick_company_search()


def _save_quick_company_favorite(
    query: str,
    results: list[TickerSearchResult],
) -> None:
    _continue_search_in_favorites(query, results)
    _close_quick_company_search()


def render_quick_company_search() -> None:
    """Buscador compacto disponible sin mantener abierta toda la configuración."""

    revision = int(st.session_state.get("quick_company_search_revision", 0) or 0)
    with st.popover(
        "Buscar empresa",
        icon=":material/search:",
        width="stretch",
        key=f"quick_company_search_popover_{revision}",
    ):
        st.caption(
            "Escribe el nombre normal. No necesitas saber códigos como .T, .MC o .IL."
        )
        with st.form("quick_company_search_form"):
            query = st.text_input(
                "Empresa, ETF o ticker",
                placeholder="Nintendo, Kazatomprom, Inditex…",
                key="quick_company_search_query",
            )
            submitted = st.form_submit_button(
                "Buscar",
                type="primary",
                width="stretch",
            )
        if submitted:
            st.session_state["quick_company_search_last_query"] = query.strip()
            st.session_state.pop("quick_company_market_filter", None)
            st.session_state.pop("quick_company_search_result", None)
            try:
                st.session_state["quick_company_search_results"] = (
                    cached_company_search(query)
                )
            except (DataDownloadError, ValueError) as exc:
                st.session_state["quick_company_search_results"] = []
                st.error(str(exc))

        results: list[TickerSearchResult] = st.session_state.get(
            "quick_company_search_results",
            [],
        )
        if submitted and not results:
            st.warning("No se encontraron acciones o ETF con ese nombre o ticker.")
        if not results:
            direct_ticker = direct_ticker_from_query(
                st.session_state.get("quick_company_search_last_query", "")
            )
            if direct_ticker:
                st.button(
                    f"Abrir {direct_ticker} directamente",
                    icon=":material/open_in_new:",
                    type="primary",
                    width="stretch",
                    key=f"quick_open_direct_{revision}",
                    on_click=_open_quick_company_analysis,
                    args=(direct_ticker,),
                )
            return

        market = st.selectbox(
            "Mercado",
            _search_market_options(results),
            key="quick_company_market_filter",
            on_change=_clear_session_key,
            args=("quick_company_search_result",),
        )
        result_indices = _search_result_indices(results, market)
        if not result_indices:
            st.info("No hay resultados en ese mercado.")
            return
        selected_index = st.selectbox(
            "Cotización",
            result_indices,
            format_func=lambda index: _search_result_label(results[index]),
            key="quick_company_search_result",
        )
        selected = results[selected_index]
        if selected.details:
            st.caption(selected.details)
        open_col, save_col = st.columns(2)
        open_col.button(
            "Abrir análisis",
            type="primary",
            width="stretch",
            key="quick_open_analysis",
            on_click=_open_quick_company_analysis,
            args=(selected.ticker,),
        )
        save_col.button(
            "Guardar",
            width="stretch",
            key="quick_save_favorite",
            on_click=_save_quick_company_favorite,
            args=(query, results),
        )


def render_analysis_company_picker(
    favorite_tickers: list[str],
    favorite_labels: dict[str, str],
    journal: object,
    raw_fundamentals: dict[str, dict[str, object]],
) -> None:
    """Separa empresas conocidas de la búsqueda de una cotización nueva."""

    try:
        snapshots = journal.list_analysis_snapshots()
    except JournalStorageError:
        snapshots = pd.DataFrame()
    saved_tickers = (
        snapshots["ticker"].dropna().astype(str).tolist()
        if not snapshots.empty and "ticker" in snapshots.columns
        else []
    )
    recent_state = st.session_state.get("recent_analysis_tickers", [])
    recent_tickers = recent_state if isinstance(recent_state, list) else []
    suggestion_tickers = merge_analysis_ticker_sources(
        favorite_tickers,
        recent_tickers,
        saved_tickers,
    )

    labels: dict[str, str] = {}
    for ticker in suggestion_tickers:
        if ticker in favorite_labels:
            labels[ticker] = favorite_labels[ticker]
            continue
        fundamentals = raw_fundamentals.get(ticker, {})
        name = str(
            fundamentals.get("longName")
            or fundamentals.get("shortName")
            or ticker
        ).strip()
        source = (
            "vista recientemente"
            if ticker in recent_tickers
            else "análisis guardado"
        )
        labels[ticker] = (
            f"{name} ({ticker}) · {source}" if name != ticker else f"{ticker} · {source}"
        )
    revision = int(st.session_state.get("analysis_picker_revision", 0) or 0)
    # Use a new widget namespace so sessions created by the previous combined
    # selector cannot restore an obsolete label as the selected ticker.
    picker_key = f"analysis_known_company_{revision}"
    active_ticker = str(st.session_state.get("analysis_ticker", "") or "").strip()

    with st.container(border=True):
        st.markdown("#### Elige una empresa")
        st.caption(
            "Abre una empresa conocida o busca una nueva por su nombre o ticker."
        )
        if active_ticker:
            st.caption(f"Empresa abierta ahora: **{active_ticker}**")
        if suggestion_tickers:
            st.markdown("##### Favoritas, recientes y guardadas")
            selector_col, action_col = st.columns([4, 1])
            with selector_col:
                known_ticker = st.selectbox(
                    "Empresa conocida",
                    suggestion_tickers,
                    index=None,
                    placeholder="Elige o filtra una empresa…",
                    format_func=lambda ticker: labels.get(ticker, ticker),
                    filter_mode="fuzzy",
                    key=picker_key,
                    label_visibility="collapsed",
                )
            with action_col:
                open_known = st.button(
                    "Abrir",
                    icon=":material/open_in_new:",
                    type="primary",
                    width="stretch",
                    disabled=not known_ticker,
                    key=f"analysis_company_open_known_{revision}",
                )
            if open_known and known_ticker:
                _open_ticker_analysis(known_ticker)
                st.rerun()

        st.divider()
        st.markdown("##### Buscar una empresa nueva")
        with st.form(f"analysis_manual_search_form_{revision}"):
            query_col, search_col = st.columns([4, 1])
            query = query_col.text_input(
                "Nombre o ticker nuevo",
                placeholder="BAE Systems, Nintendo, ANET, 7974.T…",
                key=f"analysis_manual_query_{revision}",
                label_visibility="collapsed",
            )
            search_action = search_col.form_submit_button(
                "Buscar",
                icon=":material/search:",
                type="primary",
                width="stretch",
            )

        if search_action:
            query = str(query or "").strip()
            st.session_state["analysis_picker_last_query"] = query
            st.session_state.pop("analysis_picker_market", None)
            st.session_state.pop("analysis_picker_result", None)
            try:
                st.session_state["analysis_picker_results"] = cached_company_search(query)
            except (DataDownloadError, ValueError) as exc:
                st.session_state["analysis_picker_results"] = []
                st.error(str(exc))

        results: list[TickerSearchResult] = st.session_state.get(
            "analysis_picker_results",
            [],
        )
        if search_action and query and not results:
            st.warning("No se encontraron cotizaciones con ese nombre o ticker.")
        last_query = str(
            st.session_state.get("analysis_picker_last_query", "") or ""
        ).strip()
        direct_ticker = direct_ticker_from_query(last_query)
        if not results and direct_ticker:
            st.button(
                f"Analizar {direct_ticker} como ticker exacto",
                icon=":material/open_in_new:",
                width="stretch",
                key=f"analysis_picker_direct_{revision}",
                on_click=_open_ticker_analysis,
                args=(direct_ticker,),
            )
        if results:
            market = st.selectbox(
                "Mercado de cotización",
                _search_market_options(results),
                key="analysis_picker_market",
                on_change=_clear_session_key,
                args=("analysis_picker_result",),
            )
            result_indices = _search_result_indices(results, market)
            if result_indices:
                selected_index = st.selectbox(
                    "Resultado",
                    result_indices,
                    format_func=lambda index: _search_result_label(results[index]),
                    key="analysis_picker_result",
                )
                selected_result = results[selected_index]
                if st.button(
                    f"Analizar {selected_result.ticker}",
                    type="primary",
                    icon=":material/open_in_new:",
                    width="stretch",
                    key="analysis_picker_open_result",
                ):
                    _open_ticker_analysis(selected_result.ticker)
                    st.rerun()


def _render_home_shortcuts() -> None:
    st.markdown("### Accesos directos")
    st.caption("Elige una tarea. Aquí no se mezclan resultados ni propuestas de inversión.")
    action_a, action_b, action_c = st.columns(3)
    action_a.button("Abrir análisis", icon=":material/monitoring:", width="stretch",
                    on_click=_set_navigation, args=("Analizar",))
    action_b.button("Buscar y guardar", icon=":material/favorite:", width="stretch",
                    on_click=_set_navigation, args=("Favoritos",))
    action_c.button("Abrir mi cartera", icon=":material/account_balance_wallet:", width="stretch",
                    on_click=_set_navigation, args=("Carteras", "portfolio_navigation", "Privada"))


def render_home(
    user: AuthConfig,
    journal: object,
    group_journal: object,
    prepared: dict[str, pd.DataFrame],
    reference_data: dict[str, pd.DataFrame],
    summary: list[dict[str, object]],
    fx_snapshot: FxSnapshot,
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    section: str = "Hoy",
) -> None:
    if section == "Laboratorio":
        home_view = "Laboratorio"
    else:
        st.button(
            "Ver puntuaciones de cinco sesiones",
            icon=":material/history:",
            key="home_daily_score_history",
            on_click=_request_analysis_page,
            args=("Resumen diario",),
        )
        home_view = render_subnavigation(
            "Qué quieres ver en Inicio",
            ["Resumen", "Decisiones", "Laboratorio", "Accesos"],
            key="home_view_navigation",
        )
    if home_view == "Accesos":
        _render_home_shortcuts()
        return
    stored_snapshots = pd.DataFrame()
    reconciled_report = None
    latest_snapshot = pd.DataFrame()
    market_snapshot = pd.DataFrame()
    snapshot_summary = None
    market_summary = None
    snapshot_refresh = None
    if hasattr(journal, "list_portfolio_snapshot_positions"):
        try:
            stored_snapshots = journal.list_portfolio_snapshot_positions()
            latest_snapshot, snapshot_summary = latest_portfolio_snapshot(
                stored_snapshots
            )
        except (JournalStorageError, ValueError) as exc:
            st.warning(f"No se pudo leer la fotografía de cartera: {exc}")

    valuation_prepared = _valuation_market_data(prepared) if home_view != "Laboratorio" else prepared
    latest_prices, price_dates = recent_market_prices(valuation_prepared)
    # Thesis/plan forms update comments on the persisted baseline only. Saving
    # derived quantities/marks back to that date would replay later trades twice.
    thesis_source_snapshot = latest_snapshot.copy(deep=True)
    market_snapshot = latest_snapshot.copy()
    market_summary = snapshot_summary
    if not market_snapshot.empty:
        market_snapshot, snapshot_refresh = refresh_portfolio_snapshot_prices(
            market_snapshot,
            latest_prices,
            fx_snapshot.rates_per_eur,
            price_dates=price_dates,
        )
        market_snapshot, market_summary = latest_portfolio_snapshot(market_snapshot)

    update_dates = list(price_dates.values())
    if update_dates:
        oldest_date = min(timestamp.date() for timestamp in update_dates)
        newest_date = max(timestamp.date() for timestamp in update_dates)
        update_text = (
            f"precios de mercado {oldest_date.isoformat()}"
            if oldest_date == newest_date
            else f"precios entre {oldest_date.isoformat()} y {newest_date.isoformat()}"
        )
    elif snapshot_summary is not None:
        update_text = f"cartera valorada el {snapshot_summary.snapshot_date}"
    else:
        update_text = "pendiente de actualización"
    if section == "Mi cartera":
        render_page_intro(
            "INICIO",
            "Mi cartera",
            f"Distribución, posiciones y resultados guardados · {update_text}.",
        )
    elif section == "Alertas":
        render_page_intro(
            "INICIO",
            "Alertas",
            f"Señales que merecen revisión hoy · {update_text}.",
        )
    else:
        render_page_intro(
            "INICIO",
            "Hoy",
            f"Hola, {user.display_name}. Tu situación y lo que merece atención · {update_text}.",
        )

    if home_view == "Resumen":
        render_analysis_approach_overview()
        refresh_a, refresh_b = st.columns([1.6, 1])
        with refresh_a:
            if snapshot_refresh is not None:
                st.caption(
                    f"{snapshot_refresh.market_priced_count} posiciones con precio reciente · "
                    f"{snapshot_refresh.manual_count} valores manuales · "
                    f"{snapshot_refresh.pending_count} pendientes."
                )
            st.caption(
                "Las cantidades y costes proceden de tu cartera. Los precios cotizados "
                "se leen de la caché horaria cuando está disponible; navegar no descarga. "
                "El correo tiene su proceso diario independiente. "
                "Fondos e inversiones sin ticker "
                "conservan su último valor manual."
            )
            saved_status = st.session_state.get("_persistent_market_status", {})
            if saved_status.get("status") == "saved":
                st.caption(
                    f"Cabeceras guardadas: {saved_status.get('quotes', 0)}/{saved_status.get('requested', 0)} "
                    f"símbolos · consulta al proveedor: {saved_status.get('latest_retrieval')}. "
                    "Precios indicativos y posiblemente demorados, no cotizaciones en tiempo real. "
                    "La hora de consulta no es la hora exacta del precio; las señales usan velas cerradas."
                )
            elif saved_status.get("status") in {"empty", "unavailable"}:
                st.caption(
                    "Caché horaria todavía sin cobertura utilizable: se conserva la valoración "
                    "guardada. Puedes actualizar explícitamente; no se fabrican precios ni señales."
                )
        refresh_b.button(
            "Actualizar precios ahora",
            icon=":material/refresh:",
            width="stretch",
            key="home_refresh_portfolio",
            on_click=_request_portfolio_market_refresh,
        )

    try:
        private_dashboard, private_kpis = _portfolio_snapshot(
            journal, prepared, fx_snapshot, use_indicative=home_view != "Laboratorio"
        )
        private_operations = journal.list_operations()
        group_dashboard, group_kpis = _portfolio_snapshot(
            group_journal, prepared, fx_snapshot, use_indicative=home_view != "Laboratorio"
        )
    except JournalStorageError as exc:
        st.warning(f"No se pudo construir el resumen de carteras: {exc}")
        private_dashboard = pd.DataFrame()
        group_dashboard = pd.DataFrame()
        private_operations = pd.DataFrame()
        private_kpis = None
        group_kpis = None

    try:
        reconciled_report = load_reconciled_portfolio(
            journal, stored_snapshots, private_operations,
            prepared=valuation_prepared, rates_per_eur=fx_snapshot.rates_per_eur,
            reference_date=date.today(),
            sector_by_ticker={
                str(row.get("Ticker", "")): str(row["Sector"])
                for row in summary
                if row.get("Ticker") and row.get("Sector")
                and str(row["Sector"]).casefold() not in {"sin clasificar", "unknown", "desconocido"}
            },
        )
    except (JournalStorageError, ValueError, TypeError) as exc:
        st.warning(f"La conciliación no está disponible; se muestra la vista anterior, no un total conciliado: {exc}")
    if reconciled_report is not None:
        # The reconciled ledger is anchored to the raw historical snapshot, not
        # to the legacy account-aggregated reconciliation or inferred trades.
        latest_snapshot = reconciled_report.positions.copy()
        market_snapshot = reconciled_report.positions.copy()
    else:
        latest_snapshot, market_snapshot = reconcile_home_views(
            st.session_state, owner=journal.owner, latest_snapshot=latest_snapshot,
            market_snapshot=market_snapshot, operations=private_operations,
            positions_dashboard=private_dashboard, reconcile=reconcile_current_portfolio)
        if not latest_snapshot.empty:
            latest_snapshot, snapshot_summary = latest_portfolio_snapshot(latest_snapshot)
        if not market_snapshot.empty:
            market_snapshot, market_summary = latest_portfolio_snapshot(market_snapshot)

    if home_view == "Resumen":
        if reconciled_report is not None:
            if snapshot_summary is not None:
                st.info(
                    f"Última fotografía guardada: {snapshot_summary.value_eur:,.2f} € "
                    f"en {snapshot_summary.platform_count} plataformas, a {snapshot_summary.snapshot_date}. "
                    "Es una referencia histórica, no el saldo actual tras los movimientos posteriores."
                )
            valuation_dates = pd.to_datetime(
                reconciled_report.positions.get("market_as_of", pd.Series(dtype=object)), errors="coerce",
            ).dropna()
            render_portfolio_overview(
                reconciled_report,
                snapshot_date=snapshot_summary.snapshot_date if snapshot_summary is not None else None,
                valuation_date=valuation_dates.max().date().isoformat() if not valuation_dates.empty else None,
            )
            render_reconciled_accounting_details(reconciled_report)
        position_strategy_rows = _position_strategy_rows(latest_snapshot)
        if not position_strategy_rows.empty:
            with st.expander("Estrategia, horizonte y tesis de mis posiciones"):
                st.caption(
                    "Sólo se muestra lo guardado. Una posición sin asignación mantiene "
                    "su tesis previa; no se reasigna automáticamente al nuevo enfoque. "
                    "Para documentarla, abre Decisiones → Revisión manual de tesis."
                )
                st.dataframe(
                    position_strategy_rows,
                    hide_index=True,
                    width="stretch",
                )

    if home_view in {"Decisiones", "Laboratorio"}:
        rotation_snapshot = _rotation_eligible_snapshot(market_snapshot)
        held_tickers = _current_rotation_tickers(private_dashboard, market_snapshot)
        allocations = _portfolio_allocations(private_dashboard, rotation_snapshot)
        favorite_rotation_tickers = _favorite_rotation_tickers(
            private_favorites,
            group_favorites,
        )
        paper_rotation_tickers = _paper_tracking_tickers(journal)
        summary = _merge_saved_analysis_summary(
            summary,
            journal,
            [*held_tickers, *paper_rotation_tickers, *favorite_rotation_tickers],
        )
        summary = apply_thesis_invalidations(summary, latest_snapshot)

    if home_view == "Resumen" and reconciled_report is None:
        display_summary, uses_market_estimate = preferred_portfolio_summary(
            snapshot_summary,
            market_summary,
            snapshot_refresh,
        )
        if display_summary is not None:
            result_label = (
                "Resultado estimado" if uses_market_estimate else "Resultado según foto"
            )
            value_text = f"{display_summary.value_eur:,.2f} €"
            result_text = (
                f"{display_summary.gain_loss_eur:+,.2f} €"
                if display_summary.gain_loss_eur is not None
                else "N/D"
            )
            result_detail = (
                f"{display_summary.return_pct:+.2f}% acumulado sobre coste declarado; "
                "no es TWR/XIRR ni rentabilidad del periodo"
                if display_summary.return_pct is not None
                else "No se muestra un porcentaje porque faltan costes o resultados de alguna inversión"
            )
            positions_text = display_summary.investment_count
            positions_detail = (
                f"{display_summary.line_count} partidas · "
                f"{display_summary.platform_count} plataformas"
            )
            if uses_market_estimate and snapshot_refresh is not None:
                value_detail = (
                    f"Estimación: {snapshot_refresh.market_priced_count} precios hasta "
                    f"{snapshot_refresh.market_as_of or 'el último cierre'}; resto manual"
                )
            else:
                value_detail = f"Fotografía declarada del {display_summary.snapshot_date}"
        else:
            result_label = "Resultado latente"
            value_text = (
                f"{private_kpis.current_net_value_eur:,.0f} €"
                if private_kpis and private_kpis.coverage_complete
                else "Sin actualizar"
            )
            result_text = (
                f"{private_kpis.unrealized_pnl_eur:+,.0f} €"
                if private_kpis and private_kpis.coverage_complete
                else "N/D"
            )
            result_detail = (
                f"{private_kpis.unrealized_return_pct:+.2f}% sobre posiciones valoradas"
                if private_kpis and private_kpis.coverage_complete
                else "Resultado incompleto: faltan precios o conversiones"
            )
            positions_text = private_kpis.open_positions_count if private_kpis else 0
            positions_detail = (
                f"{private_kpis.operations_count} operaciones registradas"
                if private_kpis
                else "Sin operaciones registradas"
            )
            value_detail = (
                f"{private_kpis.priced_positions_count}/{private_kpis.open_positions_count} "
                "posiciones con precio"
                if private_kpis
                else "Sin posiciones valoradas"
            )
        st.markdown(
            f"""
            <div class="ssl-kpi-grid">
                <div class="ssl-kpi-card">
                    <small>Valor de mi cartera</small>
                    <strong>{value_text}</strong>
                    <em>{value_detail}</em>
                </div>
                <div class="ssl-kpi-card">
                    <small>{result_label}</small>
                    <strong>{result_text}</strong>
                    <em>{result_detail}</em>
                </div>
                <div class="ssl-kpi-card">
                    <small>Inversiones declaradas</small>
                    <strong>{positions_text}</strong>
                    <em>{positions_detail}</em>
                </div>
                <div class="ssl-kpi-card">
                    <small>Seguimiento</small>
                    <strong>{len(private_favorites)} + {len(group_favorites)}</strong>
                    <em>favoritas privadas y del grupo</em>
                </div>
            </div>
            """,
            unsafe_allow_html=True,
        )
        if (
            snapshot_summary is not None
            and market_summary is not None
            and snapshot_refresh is not None
            and snapshot_refresh.market_priced_count
        ):
            market_difference = market_summary.value_eur - snapshot_summary.value_eur
            st.info(
                f"Estimación con mercado: {market_summary.value_eur:,.2f} € "
                f"({market_difference:+,.2f} € frente a la fotografía). "
                f"Se han recalculado {snapshot_refresh.market_priced_count} de "
                f"{snapshot_summary.line_count} líneas hasta "
                f"{snapshot_refresh.market_as_of or 'el último cierre'}. No es el saldo "
                "en tiempo real del bróker."
            )
        if group_kpis is not None and group_kpis.open_positions_count:
            st.caption(
                f"Cartera del grupo: {group_kpis.open_positions_count} posiciones · "
                + (
                    f"resultado latente {group_kpis.unrealized_pnl_eur:+,.2f} EUR."
                    if group_kpis.coverage_complete
                    else "resultado pendiente de valoración completa."
                )
            )

    tax_rate = float(st.session_state.get("private_real_result_tax", 20.0))
    buy_fee = float(st.session_state.get("private_fixed_fee", 1.0))
    sell_fee = float(st.session_state.get("private_real_result_sell_fee", buy_fee))
    spread_pct = float(st.session_state.get("private_real_result_spread", 0.15))
    fx_cost_pct = float(st.session_state.get("private_real_result_fx", 0.20))

    if home_view == "Resumen":
        if not latest_snapshot.empty and "analysis_ticker" in latest_snapshot:
            blank_ticker = (
                latest_snapshot["analysis_ticker"]
                .fillna("")
                .astype(str)
                .str.strip()
                == ""
            )
            other_assets = latest_snapshot.loc[
                blank_ticker | _rotation_excluded_asset_mask(latest_snapshot)
            ].copy()
            if not other_assets.empty:
                other_value = float(
                    pd.to_numeric(other_assets["value_eur"], errors="coerce")
                    .fillna(0.0)
                    .sum()
                )
                with st.expander(
                    f"Otros activos · {other_value:,.2f} € (sin propuestas de rotación)",
                    expanded=False,
                ):
                    st.caption(
                        "Se conservan en el patrimonio. No se comparan con favoritas "
                        "ni se operan en el laboratorio."
                    )
                    other_columns = [
                        column
                        for column in ["asset_name", "platform", "value_eur", "notes"]
                        if column in other_assets
                    ]
                    st.dataframe(
                        other_assets.loc[:, other_columns].rename(
                            columns={
                                "asset_name": "Activo",
                                "platform": "Plataforma",
                                "value_eur": "Valor guardado",
                                "notes": "Notas",
                            }
                        ),
                        hide_index=True,
                        width="stretch",
                        column_config={
                            "Valor guardado": st.column_config.NumberColumn(format="%.2f €")
                        },
                    )
            else:
                st.caption("No hay partidas excluidas en la fotografía actual.")
        else:
            st.caption("Aún no hay una fotografía completa con partidas manuales.")

    if home_view == "Decisiones":
        if reconciled_report is not None:
            render_position_review_table(build_position_review_rows(
                reconciled_report.positions, summary, prepared, reference_date=date.today(),
            ))
        st.markdown("### Decisiones de cartera")
        st.caption(
            "Primero protege las posiciones actuales; después compara sólo alternativas "
            "que superen costes, impuestos, riesgo y calidad."
        )
        st.button(
            "Revisar toda mi cartera y buscar oportunidades",
            icon=":material/radar:",
            width="stretch",
            type="primary",
            key="home_complete_review",
            on_click=_request_complete_review,
            help=(
                "Actualiza posiciones y favoritas, aplica los filtros completos y "
                "después explora un universo separado de small caps líquidas."
            ),
        )
        st.caption(
            "La revisión no envía órdenes al bróker: prepara datos y propuestas para "
            "que puedas decidir."
        )
        rotation_horizon = st.segmented_control(
            "Horizonte del mapa de decisiones",
            list(HORIZON_POLICIES),
            default="Mensual",
            key="home_rotation_horizon",
            help=(
                "Diario vigila; semanal confirma; mensual es la frecuencia preferente "
                "para estudiar rotaciones; anual revisa tesis y asignación."
            ),
        ) or "Mensual"
        rotation_report = build_approximate_return_report(
            private_operations,
            latest_prices,
            fx_snapshot.rates_per_eur,
            tax_rate_pct=tax_rate,
            sell_fee_eur=sell_fee,
            spread_pct=spread_pct,
            fx_cost_pct=fx_cost_pct,
            year=date.today().year,
        )
        recovery_hurdles = build_recovery_hurdles(
            rotation_report.open_positions,
            summary,
            favorite_rotation_tickers,
            snapshot=rotation_snapshot,
            tax_rate_pct=tax_rate,
            sell_fee_eur=sell_fee,
            buy_fee_eur=buy_fee,
            spread_pct=spread_pct,
            fx_cost_pct=fx_cost_pct,
        )
        pair_correlations = build_pair_correlations(
            prepared,
            held_tickers,
            favorite_rotation_tickers,
        )
        rotation_dashboard = build_rotation_dashboard(
            summary,
            held_tickers,
            favorite_rotation_tickers,
            company_names=_analysis_company_names(
                st.session_state.get("fundamental_data", {}),
                private_favorites, group_favorites, rotation_snapshot,
            ),
            allocations_pct=allocations,
            horizon=rotation_horizon,
            recovery_hurdles=recovery_hurdles,
            pair_correlations=pair_correlations,
        )
        candidate_diagnostic = summarize_candidate_eligibility(
            summary,
            held_tickers,
            favorite_rotation_tickers,
            horizon=rotation_horizon,
        )
        _render_rotation_dashboard(rotation_dashboard, candidate_diagnostic)
        _render_thesis_override(
            journal,
            thesis_source_snapshot,
            held_tickers,
            actor_username=user.username,
        )
        if not summary:
            st.info(
                "Abre «Analizar → Radar» y actualiza las empresas que sigues. Las "
                "posiciones abiertas se añadirán automáticamente."
            )
        else:
            with st.expander("Ver las tres empresas que más destacan en el radar"):
                render_opportunity_cards(summary, limit=3)

    if home_view == "Laboratorio":
        _render_paper_simulation_lab(
            user,
            journal,
            prepared,
            reference_data,
            summary,
            fx_snapshot,
            market_snapshot,
            favorite_rotation_tickers,
            buy_fee_eur=buy_fee,
            sell_fee_eur=sell_fee,
            spread_pct=spread_pct,
            fx_cost_pct=fx_cost_pct,
            tax_rate_pct=tax_rate,
        )
        st.caption(
            "El laboratorio compara sólo activos cotizados. Civislend, Segofactoring, "
            "efectivo y partidas sin ticker siguen en tu patrimonio real, pero no se operan aquí."
        )

def render_opportunities_page(
    raw_data: dict[str, pd.DataFrame],
    prepared: dict[str, pd.DataFrame],
    summary: list[dict[str, object]],
    strategy: StrategyConfig,
    backtest: BacktestConfig,
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    opportunity_results: dict[str, OpportunityResult],
    raw_fundamentals: dict[str, dict[str, object]],
    price_verifications: dict[str, PriceVerification],
    journal: object,
    favorite_tickers: list[str],
    include_company_detail: bool = True,
    radar_review: RadarReview | None = None,
    show_entries_shortcut: bool = True,
) -> None:
    render_page_intro(
        "RADAR COMPARATIVO",
        "Todas mis empresas",
        "Favoritas con lectura guardada, en espera o pendientes. "
        "«Entradas hoy» añade los filtros de precio y riesgo.",
    )
    if show_entries_shortcut:
        st.button(
            "Ver sólo las entradas que pasan el filtro de hoy",
            icon=":material/target:",
            key="radar_open_entries",
            on_click=_request_analysis_page,
            args=("Oportunidades",),
        )
    try:
        saved_snapshots = journal.list_analysis_snapshots()
    except JournalStorageError as exc:
        saved_snapshots = pd.DataFrame()
        st.warning(f"No se pudo leer el último análisis guardado: {exc}")
    verified_review = radar_review.saved_readings if radar_review else {}
    if radar_review:
        pending_or_failed = set(radar_review.tickers).difference(verified_review)
        summary = [row for row in summary if row.get("Ticker") not in pending_or_failed]
    catalog_summary = build_opportunity_catalog(
        favorite_tickers, saved_snapshots, summary, verified_review=verified_review,
    )
    if not catalog_summary:
        st.info(
            "Todavía no tienes empresas en el radar. Guarda una favorita o abre "
            "«Empresa» para buscar y analizar la primera."
        )
        return

    expected = published_sessions([row["Ticker"] for row in catalog_summary], datetime.now(timezone.utc))
    coverage = opportunity_coverage(catalog_summary, expected_sessions=expected)
    # Recalculation time is not the price date. Keep old values for reference
    # without labelling a stale/error result as an updated present-day reading.
    catalog_summary = [
        {
            **row,
            "Comprobación": (
                "Datos históricos; pendiente de actualizar"
                if not quote_freshness(
                    row.get("Fecha"), reference_date=pd.Timestamp.now(tz="Europe/Madrid").date(),
                ).fresh and quote_freshness(
                    row.get("Fecha"), reference_date=pd.Timestamp.now(tz="Europe/Madrid").date(),
                ).business_age is not None
                else "Lectura no disponible"
            ),
        }
        if row.get("Comprobación") in {"Actualizado en esta sesión", VERIFIED_RADAR_READING}
        and row.get("Ticker") not in coverage["tickers"]
        else row
        for row in catalog_summary
    ]
    updated_count = coverage["available"]
    pending_count = coverage["pending"]
    strong_count = coverage["strong"]
    candidate_count = coverage["candidate"]
    waiting_count = coverage["waiting"]
    count_label = lambda value: measured_count_label(
        value, available=updated_count, total=coverage["total"],
    )
    radar_metrics = st.columns(4)
    radar_metrics[0].metric("Con lectura reciente", updated_count, f"de {len(catalog_summary)}")
    radar_metrics[1].metric("Entradas fuertes", count_label(strong_count))
    radar_metrics[2].metric("Candidatas", count_label(candidate_count))
    radar_metrics[3].metric("Sin lectura reciente", pending_count,
                            help="Empresas del catálogo sin lectura vigente. No es la cola de la revisión.")
    if coverage["status"] == "unavailable":
        st.warning(
            "Revisión no disponible: no hay cálculos recientes suficientes para contar "
            "entradas. N/D no significa cero oportunidades. Las notas guardadas siguen "
            "visibles como históricas; actualiza los datos o revisa la incidencia de carga."
        )
    elif coverage["status"] == "partial":
        st.warning(
            f"Revisión parcial: {updated_count}/{coverage['total']} empresas con lectura "
            "reciente. ≥ indica un mínimo observado; N/D no confirma ausencia de "
            "oportunidades en las pendientes. No es una señal de venta."
        )
    if coverage["oldest_date"] is not None:
        start_date, end_date = coverage["oldest_date"], coverage["newest_date"]
        dates = start_date.strftime("%d/%m/%Y")
        if start_date != end_date:
            dates += " – " + end_date.strftime("%d/%m/%Y")
        st.caption(
            f"Fechas de precio utilizadas: {dates}. Son fechas del dato, no la hora "
            f"de revisión ni cotizaciones en tiempo real. En espera con lectura: {waiting_count}."
        )
    st.caption(
        "Una empresa en espera sigue formando parte del radar. «Entrada fuerte» describe "
        "el momento técnico; «Entradas hoy» comprueba además precio, evento y beneficio/riesgo."
    )

    held_tickers = set(_portfolio_tracking_tickers(journal))
    exit_tickers = {
        row["Ticker"] for row in catalog_summary
        if row.get("Ticker") in held_tickers and row.get("Ticker") in coverage["tickers"]
        and row.get("Si ya la tienes") in {"Reducir", "Vender"}
    }
    radar_views = ["Todas", "Entradas fuertes", "Candidatas", "Mi cartera", "Reducir / vender"]
    view_counts = {
        "Todas": len(catalog_summary),
        "Entradas fuertes": strong_count,
        "Candidatas": candidate_count,
        "Mi cartera": sum(row.get("Ticker") in held_tickers for row in catalog_summary),
        "Reducir / vender": len(exit_tickers),
    }
    radar_view = st.segmented_control(
        "Qué quieres revisar",
        radar_views,
        default="Todas",
        key="opportunity_radar_view",
        label_visibility="collapsed",
        format_func=lambda value: f"{value} · " + (
            count_label(view_counts[value]) if value in {"Entradas fuertes", "Candidatas"}
            else str(view_counts[value])
        ),
    )
    if radar_view == "Entradas fuertes":
        visible_catalog = [
            row
            for row in catalog_summary
            if row.get("Lectura entrada") == "Entrada fuerte"
            and row.get("Ticker") in coverage["tickers"]
        ]
    elif radar_view == "Candidatas":
        visible_catalog = [
            row
            for row in catalog_summary
            if row.get("Lectura entrada") in {"Entrada interesante", "Entrada candidata"}
            and row.get("Ticker") in coverage["tickers"]
        ]
    elif radar_view == "Mi cartera":
        visible_catalog = [
            row for row in catalog_summary if row.get("Ticker") in held_tickers
        ]
    elif radar_view == "Reducir / vender":
        visible_catalog = [row for row in catalog_summary if row.get("Ticker") in exit_tickers]
    else:
        visible_catalog = catalog_summary
    st.caption(
        f"Vista «{radar_view}»: {len(visible_catalog)} {'empresa' if len(visible_catalog) == 1 else 'empresas'}. Las notas antiguas "
        "siguen marcadas como pendientes hasta volver a actualizarlas."
    )
    scored_summary = [
        row
        for row in visible_catalog
        if _numeric_score(row.get("Oportunidad")) is not None
    ]
    if scored_summary:
        render_opportunity_cards(scored_summary)
    elif visible_catalog:
        st.info("Estas empresas todavía no tienen una nota utilizable.")
    else:
        st.info("Ahora mismo no hay empresas dentro de este filtro.")
    global_candidates = sum(
        row.get("Ticker") in coverage["tickers"] and row.get("Ticker") not in held_tickers
        and row.get("Lectura conjunta") in {"Oportunidad destacada", "Candidata"}
        for row in catalog_summary
    )
    if updated_count:
        st.caption(f"Total del radar · Lecturas recientes: {updated_count} · "
                   f"Candidatas por valoración global fuera de cartera: {global_candidates} · "
                   f"Posiciones para revisar por reducción o venta: {len(exit_tickers)} · Sin lectura reciente: {pending_count}.")
    if not visible_catalog:
        return

    st.markdown(f"### Lista · {radar_view}")
    st.caption(
        "Una nota guardada sirve como referencia, pero no se presenta como actual. "
        "La columna Comprobación te indica cuáles debes volver a revisar. Marca una "
        "empresa para abrirla o varias para compararlas."
    )
    radar = pd.DataFrame(visible_catalog)
    if "Momento entrada" in radar.columns:
        radar = radar.sort_values(
            ["Oportunidad", "Momento entrada"],
            ascending=[False, False],
            na_position="last",
        ).reset_index(drop=True)
        radar.insert(0, "Ranking", range(1, len(radar) + 1))
    essential_columns = [
        "Ranking",
        "Ticker",
        "Oportunidad",
        "Calidad empresa",
        "Momento entrada",
        "Lectura entrada",
        "Lectura conjunta",
        "Si ya la tienes",
        "Comprobación",
        "Fecha",
    ]
    essential_columns = [
        column for column in essential_columns if column in radar.columns
    ]
    essential_radar = radar.loc[:, essential_columns].rename(
        columns={
            "Oportunidad": "Atractivo global",
            "Calidad empresa": "Calidad negocio",
            "Momento entrada": "Momento técnico",
            "Lectura entrada": "Señal técnica",
        }
    )
    render_ticker_dataframe(
        essential_radar,
        key="opportunity_essential_table",
        column_config={
            "Atractivo global": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            "Calidad negocio": st.column_config.ProgressColumn(
                "Empresa /100", min_value=0, max_value=100, format="%d"
            ),
            "Momento técnico": st.column_config.ProgressColumn(
                "Entrada /100", min_value=0, max_value=100, format="%d"
            ),
        },
    )

    with st.expander("Ver indicadores y ranking completo"):
        full_radar = radar.rename(
            columns={
                "Oportunidad": "Atractivo global",
                "Calidad empresa": "Calidad negocio",
                "Momento entrada": "Momento técnico",
            }
        )
        render_ticker_dataframe(
            full_radar,
            key="opportunity_full_table",
            column_config={
                "Atractivo global": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Confianza datos": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d%%"
                ),
                "Calidad negocio": st.column_config.ProgressColumn(
                    "Empresa /100", min_value=0, max_value=100, format="%d"
                ),
                "Momento técnico": st.column_config.ProgressColumn(
                    "Entrada /100", min_value=0, max_value=100, format="%d"
                ),
                "Valoración": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Fuerza relativa": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Riesgo controlado": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Fuerza 3 meses": st.column_config.NumberColumn(format="%+.1f%%"),
                "Desde su máximo": st.column_config.NumberColumn(format="%+.1f%%"),
                "Actividad": st.column_config.NumberColumn(format="%.2fx"),
            },
        )

    if not include_company_detail:
        return
    if not raw_data:
        st.info(
            "Tus favoritas ya están en el radar. Pulsa «Actualizar cartera y análisis» "
            "para comprobar de nuevo sus precios y señales."
        )
        return
    if not prepared:
        st.error(
            "Las favoritas permanecen en el radar, pero no hay suficiente histórico "
            "válido para recalcular sus señales."
        )
        return

    if st.session_state.get("analysis_ticker") not in prepared:
        st.session_state.pop("analysis_ticker", None)
    selected = st.selectbox(
        "Empresa que quieres entender mejor",
        list(prepared),
        key="analysis_ticker",
    )
    recent = st.session_state.get("recent_analysis_tickers", [])
    st.session_state["recent_analysis_tickers"] = merge_analysis_ticker_sources(
        [selected],
        recent if isinstance(recent, list) else [],
    )[:20]
    render_analysis(
        selected,
        prepared[selected],
        strategy,
        backtest,
        fundamental_results[selected],
        valuation_results[selected],
        relative_results[selected],
        risk_results[selected],
        opportunity_results[selected],
        raw_fundamentals.get(selected, {}),
        price_verifications.get(selected),
        journal,
        opportunity_results,
        fundamental_results,
    )


def _entry_opportunity_company_name(
    ticker: str,
    raw_fundamentals: dict[str, dict[str, object]],
    favorite_labels: dict[str, str],
) -> str:
    info = raw_fundamentals.get(ticker, {})
    name = str(info.get("longName") or info.get("shortName") or "").strip()
    if name:
        return name
    label = str(favorite_labels.get(ticker, "") or "").strip()
    if not label:
        # Las listas antiguas pueden conservar el símbolo corto del bróker
        # (por ejemplo CEBS) mientras el análisis usa CEBS.DE.
        label = next(
            (
                str(candidate_label or "").strip()
                for candidate_ticker, candidate_label in favorite_labels.items()
                if resolve_analysis_ticker(str(candidate_ticker)) == ticker
            ),
            "",
        )
    marker = f" ({ticker})"
    if marker in label:
        candidate = label.split(marker, 1)[0].strip()
        if candidate:
            return candidate
    return ticker


def _build_entry_opportunities(
    prepared: dict[str, pd.DataFrame],
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    raw_fundamentals: dict[str, dict[str, object]],
    favorite_labels: dict[str, str],
    strategy: StrategyConfig,
) -> tuple[list[EntryOpportunityResult], list[str]]:
    results: list[EntryOpportunityResult] = []
    errors: list[str] = []
    for ticker, frame in prepared.items():
        try:
            signal = evaluate_latest_signal(frame, strategy, ticker=ticker)
            fundamentals = fundamental_results[ticker]
            valuation = valuation_results[ticker]
            relative = relative_results[ticker]
            risk = risk_results[ticker]
            info = raw_fundamentals.get(ticker, {})
            results.append(
                evaluate_entry_opportunity(
                    ticker=ticker,
                    company_name=_entry_opportunity_company_name(
                        ticker,
                        raw_fundamentals,
                        favorite_labels,
                    ),
                    frame=frame,
                    signal=signal,
                    fundamental_score=fundamentals.score,
                    fundamental_coverage=fundamentals.coverage_pct,
                    valuation_score=valuation.score,
                    valuation_coverage=valuation.coverage_pct,
                    relative_score=relative.score,
                    relative_coverage=relative.coverage_pct,
                    risk_score=risk.score,
                    risk_coverage=risk.coverage_pct,
                    info=info,
                    sector=str(
                        info.get("industry")
                        or fundamentals.sector
                        or info.get("sector")
                        or ""
                    ),
                    market=fundamentals.country or str(info.get("country") or ""),
                )
            )
        except (KeyError, TypeError, ValueError) as exc:
            errors.append(f"{ticker}: {exc}")
    return results, errors


def render_speculative_opportunities(
    results: list[EntryOpportunityResult],
    risk_results: dict[str, RiskResult],
    raw_fundamentals: dict[str, dict[str, object]],
    discoveries: list[SpeculativeCandidate],
) -> None:
    """Muestra sólo el universo externo y deja visibles todos sus descartes."""

    st.markdown("### Oportunidades especulativas controladas")
    st.caption(
        "Small caps líquidas de Nasdaq/NYSE. El screener sólo descubre nombres: "
        "para ser candidata deben superar después Entradas, liquidez, cobertura, "
        "beneficio/riesgo 2:1 y el filtro de no perseguir una subida explosiva."
    )
    if not discoveries:
        st.info(
            "Todavía no se ha ejecutado el screener externo. No se mezclan small caps "
            "nuevas con tus favoritas hasta que lo solicites."
        )
        return
    result_by_ticker = {result.ticker: result for result in results}
    discovery_by_ticker = {item.ticker: item for item in discoveries}
    assessments = []
    for ticker, discovery in discovery_by_ticker.items():
        opportunity = result_by_ticker.get(ticker)
        risk = risk_results.get(ticker)
        if opportunity is None or risk is None:
            continue
        assessments.append(
            assess_speculative_candidate(
                opportunity,
                risk,
                raw_fundamentals.get(ticker, {}),
                discovery,
            )
        )
    assessments = rank_speculative_assessments(assessments)
    pending = len(discoveries) - len(assessments)
    eligible = [assessment for assessment in assessments if assessment.eligible]
    metrics = st.columns(3)
    metrics[0].metric("Universo revisado", len(discoveries))
    metrics[1].metric("Superan todos los controles", len(eligible))
    metrics[2].metric("Sin lectura completa", pending)
    if eligible:
        st.success(
            f"{len(eligible)} candidata{'s' if len(eligible) != 1 else ''} merece"
            " revisión manual. No equivale a una orden ni a una rentabilidad esperada."
        )
    else:
        st.info(
            "Ninguna small cap supera hoy todos los controles. No operar también es "
            "un resultado válido."
        )
    rows: list[dict[str, object]] = []
    for assessment in assessments:
        opportunity = result_by_ticker[assessment.ticker]
        rows.append(
            {
                "Ticker": assessment.ticker,
                "Estado": assessment.label,
                "Score especulativo": assessment.score,
                "Entrada hoy": opportunity.opportunity_score,
                "Timing": opportunity.timing.score,
                "Capitalización": assessment.market_cap,
                "Negociación diaria": assessment.daily_turnover,
                "B/R": opportunity.zones.risk_reward,
                "Cambio 1 sesión": opportunity.timing.return_1d_pct,
                "Motivo": " · ".join(assessment.reasons),
            }
        )
    if rows:
        render_ticker_dataframe(
            pd.DataFrame(rows),
            key="speculative_opportunities_table",
            column_config={
                "Score especulativo": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Entrada hoy": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Timing": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Capitalización": st.column_config.NumberColumn(format="%.0f USD"),
                "Negociación diaria": st.column_config.NumberColumn(format="%.0f USD"),
                "B/R": st.column_config.NumberColumn(format="%.2f"),
                "Cambio 1 sesión": st.column_config.NumberColumn(format="%+.1f%%"),
            },
        )
    with st.expander("Riesgos que el proveedor no puede verificar por completo"):
        st.warning(
            "Antes de operar hay que comprobar noticias, promociones, suspensiones, "
            "dilución, ampliaciones y consumo de caja en fuentes oficiales. El tamaño "
            "máximo debe calcularse desde la pérdida aceptable, no desde el potencial."
        )


def _opportunity_sort_value(
    result: EntryOpportunityResult,
    order: str,
) -> float:
    if order == "Momento técnico":
        return float(result.technical_score)
    if order == "Timing":
        return float(result.timing.score)
    if order == "Beneficio/riesgo":
        return float(result.zones.risk_reward or -1)
    if order == "Momentum 20 sesiones":
        return float(result.timing.return_20d_pct or -999)
    if order == "Volumen":
        return float(result.timing.volume_ratio or -1)
    return float(result.opportunity_score)


def _render_entry_opportunity_card(
    result: EntryOpportunityResult,
    *,
    rank: int,
) -> None:
    safe_key = result.ticker.replace(".", "_").replace("^", "_")
    with st.container(border=True):
        st.caption(f"#{rank} · {result.status_label}")
        st.markdown(
            f"### {non_linking_ticker_text(result.ticker)} · "
            f"Entrada hoy {result.opportunity_score}/100"
        )
        if result.company_name != result.ticker:
            st.caption(result.company_name)
        st.write(f"Entrada preferida: **{result.zones.preferred_entry.label}**")
        st.caption(
            f"Momento técnico {result.technical_score} · Timing {result.timing.score} · "
            f"Cobertura {result.confidence_pct}%"
        )
        st.button(
            f"Abrir {non_linking_ticker_text(result.ticker)}",
            key=f"entry_opportunity_card_{rank}_{safe_key}",
            width="stretch",
            on_click=_open_ticker_analysis,
            args=(result.ticker,),
        )


def _render_entry_opportunity_detail(
    result: EntryOpportunityResult,
    journal: object,
) -> None:
    timing = result.timing
    zones = result.zones
    safe_key = result.ticker.replace(".", "_").replace("^", "_")
    with st.expander(
        f"{non_linking_ticker_text(result.ticker)} · {result.company_name} · "
        f"{result.status_label}"
    ):
        st.write(result.explanation)
        score_a, score_b, score_c, score_d = st.columns(4)
        score_a.metric(
            "Momento técnico",
            f"{result.technical_score}/100",
            result.technical_label,
            delta_color="off",
        )
        score_b.metric(
            "Timing actual",
            "BLOQUEADO" if result.event.blocked else f"{timing.score}/100",
        )
        score_c.metric(
            "Empresa",
            f"{result.fundamental_score}/100"
            if result.fundamental_score is not None
            else "N/D",
        )
        score_d.metric("Entrada hoy", f"{result.opportunity_score}/100")

        st.markdown("#### Precio y riesgo")
        price_a, price_b, price_c, price_d = st.columns(4)
        price_a.metric("Precio actual", f"{result.price:.2f}")
        price_b.metric("Entrada preferida", zones.preferred_entry.label)
        price_c.metric("Invalidación técnica", f"{zones.invalidation:.2f}")
        price_d.metric(
            "Beneficio / riesgo",
            f"{zones.risk_reward:.2f}"
            if zones.risk_reward is not None
            else "N/D",
        )
        st.caption(
            f"Agresiva {zones.aggressive_entry.label} · Excelente "
            f"{zones.excellent_entry.label} · Riesgo hasta invalidación "
            f"{zones.risk_to_stop_pct:.1f}%"
            if zones.risk_to_stop_pct is not None
            else (
                f"Agresiva {zones.aggressive_entry.label} · Excelente "
                f"{zones.excellent_entry.label} · Riesgo N/D"
            )
        )
        st.caption(
            f"Zonas construidas con {zones.basis}. Son referencias, no precios de "
            "ejecución garantizados."
        )
        st.caption(
            f"Ruptura: {zones.breakout:.2f}"
            if zones.breakout is not None
            else "Ruptura: N/D"
        )
        if zones.target is not None:
            st.caption(
                f"Objetivo técnico para calcular B/R: {zones.target:.2f}. No es una "
                "previsión de precio ni una garantía de salida."
            )

        st.markdown("#### Indicadores utilizados")
        indicator_rows = pd.DataFrame(
            [
                {
                    "RSI": timing.rsi,
                    "MACD": timing.macd,
                    "Señal MACD": timing.macd_signal,
                    "SMA20": timing.sma20,
                    "SMA50": timing.sma50,
                    "SMA200": timing.sma200,
                    "Ruptura": timing.breakout_price,
                    "ATR %": timing.atr_pct,
                    "Volumen": timing.volume_ratio,
                    "1 sesión %": timing.return_1d_pct,
                    "5 sesiones %": timing.return_5d_pct,
                    "20 sesiones %": timing.return_20d_pct,
                    "60 sesiones %": timing.return_60d_pct,
                    "Desde señal %": timing.gap_from_signal_pct,
                    "Gap apertura %": timing.gap_from_previous_close_pct,
                    "Desde SMA20 %": timing.distance_sma20_pct,
                    "Desde SMA50 %": timing.distance_sma50_pct,
                    "Desde máximo 20d %": timing.distance_high_20d_pct,
                    "Desde máximo 52s %": timing.distance_high_52w_pct,
                }
            ]
        )
        st.dataframe(
            indicator_rows,
            width="stretch",
            hide_index=True,
            column_config={
                "Volumen": st.column_config.NumberColumn(format="%.2fx"),
                **{
                    column: st.column_config.NumberColumn(format="%.2f")
                    for column in [
                        "MACD",
                        "Señal MACD",
                        "SMA20",
                        "SMA50",
                        "SMA200",
                        "Ruptura",
                    ]
                },
                **{
                    column: st.column_config.NumberColumn(format="%+.1f%%")
                    for column in indicator_rows.columns
                    if column
                    not in {
                        "RSI",
                        "Volumen",
                        "MACD",
                        "Señal MACD",
                        "SMA20",
                        "SMA50",
                        "SMA200",
                        "Ruptura",
                    }
                },
                "RSI": st.column_config.NumberColumn(format="%.1f"),
            },
        )
        factor_a, factor_b = st.columns(2)
        with factor_a:
            st.markdown("**A favor**")
            if result.positive_factors:
                for factor in result.positive_factors:
                    st.markdown(f"- ✓ {friendly_factor(factor)}")
            else:
                st.caption("No hay fortalezas suficientes con los datos disponibles.")
        with factor_b:
            st.markdown("**En contra**")
            if result.risk_factors:
                for factor in result.risk_factors:
                    st.markdown(f"- ⚠ {friendly_factor(factor)}")
            else:
                st.caption("No aparecen advertencias adicionales.")
        st.caption(
            f"Señal originada el {timing.signal_date.date()} a "
            f"{timing.signal_price:.2f} · datos de precio {timing.as_of.date()} · "
            f"{result.event.label}."
        )
        action_a, action_b = st.columns(2)
        action_a.button(
            "Abrir análisis completo",
            type="primary",
            width="stretch",
            key=f"entry_opportunity_detail_{safe_key}",
            on_click=_open_ticker_analysis,
            args=(result.ticker,),
        )
        save_clicked = action_b.button(
            "Guardar oportunidad",
            width="stretch",
            key=f"save_entry_opportunity_{safe_key}",
            help=(
                "Guarda precio, momento técnico y score de entrada. El timing y la "
                "zona quedan anotados para poder contrastarlos más adelante."
            ),
        )
        if save_clicked:
            try:
                journal.add_analysis_snapshot(
                    ticker=result.ticker,
                    analyzed_at=timing.as_of,
                    price=result.price,
                    opportunity_score=result.opportunity_score,
                    company_score=result.fundamental_score,
                    entry_score=result.technical_score,
                    valuation_score=None,
                    relative_score=None,
                    risk_score=None,
                    opportunity_label=result.status_label,
                    entry_label=result.technical_label,
                    position_label=result.position_action,
                    sector=result.sector,
                    explanation=result.explanation,
                    note=(
                        f"Timing {timing.score}/100; señal {timing.signal_price:.2f}; "
                        f"entrada preferida {zones.preferred_entry.label}; "
                        f"invalidación {zones.invalidation:.2f}; {result.event.label}"
                    ),
                )
            except (JournalStorageError, AttributeError, TypeError, ValueError) as exc:
                st.error(f"No se pudo guardar la oportunidad: {exc}")
            else:
                st.success("Oportunidad guardada en el historial privado.")


def render_entry_opportunities_page(
    prepared: dict[str, pd.DataFrame],
    strategy: StrategyConfig,
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    raw_fundamentals: dict[str, dict[str, object]],
    journal: object,
    favorite_tickers: list[str],
    favorite_labels: dict[str, str],
    *,
    radar_review: RadarReview | None = None,
    policy_snapshots: dict[str, dict[str, object]] | None = None,
    reference_time: object | None = None,
    show_methods: bool = False,
) -> None:
    """Nueva capa: distingue una buena señal de un buen precio de entrada."""

    render_page_intro(
        "🎯 OPORTUNIDADES",
        "Entradas de hoy",
        ("Cada método muestra su propia lectura del último cierre publicado."
         if show_methods else "Parte del Radar y separa lo comprable ahora de lo que debe esperar por precio, "
         "exceso de subida o un evento próximo."),
    )
    if not show_methods:
        st.button(
            "Volver a todas mis empresas",
            icon=":material/arrow_back:",
            key="entries_back_to_radar",
            on_click=_request_analysis_page,
            args=("Radar",),
        )
    if show_methods:
        from src.daily_digest_ui import render_methods_sections
        from src.saved_close_report import read_radar_methods
        try:
            report = read_radar_methods(journal, favorites=favorite_tickers,
                held=_portfolio_tracking_tickers(journal), reference_time=reference_time,
                company_names=favorite_labels)
        except (JournalStorageError, ValueError, AttributeError):
            st.warning("No se pudieron leer los análisis guardados. La cobertura no se puede confirmar.")
        else:
            st.caption("Lecturas guardadas del último cierre publicado de cada mercado. No son órdenes.")
            render_methods_sections(report["rows"])
        show_combined = st.toggle("Ver lectura conjunta de tendencia, precio y riesgo",
                                  key="_radar_show_combined")
        if not show_combined or not prepared:
            return
    if not prepared:
        st.info(
            "Todavía no hay precios actualizados para esta lectura. Elige favoritas en "
            "«Actualizar datos» y pulsa actualizar; el Radar actual permanece intacto."
        )
        return

    clock = pd.Timestamp(reference_time) if reference_time is not None else pd.Timestamp.now(tz="UTC")
    review_total = len(radar_review.tickers) if radar_review is not None else len(prepared)
    if radar_review and radar_review.sessions is not None:
        # Reconstruct the identity only. The existing gate still requires the
        # identical *persisted* result, calendar, normalized price and quality.
        policy_snapshots = dict(policy_snapshots or {})
        for ticker, outcome in radar_review.outcomes.items():
            if outcome.status != "complete" or ticker not in prepared or ticker not in policy_snapshots:
                continue
            try:
                policy_snapshots[ticker] = seal_close_policy(
                    policy_snapshots[ticker], prepared[ticker], strategy, ticker, outcome.price_date)
            except (ValueError, KeyError, TypeError):
                pass
    gate = verified_entry_prices(prepared, review=radar_review, policies=policy_snapshots, now=clock)
    if gate.excluded:
        st.warning(
            f"Revisión parcial: {len(gate.prices)}/{review_total} precios y análisis confirmados para entradas. "
            "Los históricos, pendientes y valores con incidencias no cuentan como compras ni como cero oportunidades."
        )
        with st.expander(f"Tabla de decisión histórica · {len(gate.excluded)} lecturas no operativas"):
            st.markdown("### Tabla de decisión histórica · no operativa")
            historical_rows = []
            for ticker, code in gate.excluded.items():
                frame = prepared.get(ticker)
                has_frame = isinstance(frame, pd.DataFrame) and not frame.empty
                historical_rows.append({
                    "Empresa": favorite_labels.get(ticker, ticker),
                    "Fecha del cierre guardado": str(pd.Timestamp(frame.index[-1]).date()) if has_frame else "Sin dato",
                    "Cierre guardado": float(frame["close"].iloc[-1]) if has_frame and "close" in frame else None,
                    "Estado": ENTRY_DATA_REASONS.get(code, "Sin verificación suficiente"),
                })
            st.dataframe(pd.DataFrame(historical_rows), hide_index=True, width="stretch")
    if not gate.prices:
        st.warning("Revisión no disponible para confirmar nuevas entradas. Completa Radar o revisa sus incidencias. "
                   "No se presentan lecturas antiguas como si fueran actuales y esto no genera ventas.")
        return
    prepared = gate.prices

    results, errors = _build_entry_opportunities(
        prepared,
        fundamental_results,
        valuation_results,
        relative_results,
        risk_results,
        raw_fundamentals,
        favorite_labels,
        strategy,
    )
    if errors:
        with st.expander(f"{len(errors)} empresas sin lectura completa"):
            for error in errors:
                st.caption(error)
    if not results:
        st.warning("No hay ninguna empresa con datos suficientes para calcular oportunidades.")
        return

    counts = opportunity_status_counts(results)
    count_label = lambda count: measured_count_label(count, available=len(results), total=review_total)
    status_metrics = st.columns(4)
    status_metrics[0].metric("Comprables ahora", count_label(counts[STATUS_BUYABLE]))
    status_metrics[1].metric("Esperar precio", count_label(counts[STATUS_WAIT_PRICE]))
    status_metrics[2].metric("Demasiado extendidas", count_label(counts[STATUS_EXTENDED]))
    status_metrics[3].metric("Evento próximo", count_label(counts[STATUS_EVENT]))
    st.caption(
        f"{len(results)} empresas con controles de cierre, unidades y análisis completos para esta revisión. Sólo las verdes pasan a la vez "
        "los filtros de tendencia, timing, score conjunto y beneficio/riesgo."
    )

    held_tickers = set(_portfolio_tracking_tickers(journal))
    favorite_set = {
        resolve_analysis_ticker(ticker) for ticker in favorite_tickers
    }
    concentrations = actionable_sector_concentrations(results, minimum_count=2)
    if concentrations:
        descriptions = [
            f"{sector}: {', '.join(non_linking_ticker_text(ticker) for ticker in tickers)}"
            for sector, tickers in sorted(concentrations.items())
        ]
        with st.expander(
            f"Diversificación: {len(concentrations)} sectores concentran entradas válidas"
        ):
            st.warning(
                "Varias entradas verdes representan una apuesta económica semejante. "
                "No conviene sumar todas como si fueran independientes."
            )
            for description in descriptions:
                st.caption(description)

    st.markdown("### Entradas que pasan todos los filtros")
    buyable = sorted(
        (result for result in results if result.status_code == STATUS_BUYABLE),
        key=lambda result: (
            result.opportunity_score,
            result.timing.score,
        ),
        reverse=True,
    )[:5]
    if buyable:
        top_columns = st.columns(min(len(buyable), 3))
        for index, result in enumerate(buyable, start=1):
            with top_columns[(index - 1) % len(top_columns)]:
                _render_entry_opportunity_card(result, rank=index)
    else:
        st.info(
            "Hoy ninguna empresa supera todos los filtros. Esto es un resultado válido: "
            "el sistema no rellena la pantalla con compras por obligación."
        )

    near_entries = sorted(
        (
            result
            for result in results
            if result.status_code in {STATUS_WAIT_PRICE, STATUS_EXTENDED}
        ),
        key=lambda result: (result.opportunity_score, result.timing.score),
        reverse=True,
    )[:3]
    if near_entries:
        st.markdown("### Más cercanas, pero todavía conviene esperar")
        near_columns = st.columns(min(len(near_entries), 3))
        for index, result in enumerate(near_entries, start=1):
            with near_columns[(index - 1) % len(near_columns)]:
                _render_entry_opportunity_card(result, rank=index)

    with st.expander("Filtrar y ordenar", expanded=False):
        filter_a, filter_b, filter_c = st.columns(3)
        minimum_score = filter_a.slider(
            "Entrada hoy mínima",
            0,
            100,
            0,
            key="entry_opportunity_minimum_score",
        )
        scope = filter_b.selectbox(
            "Conjunto",
            ["Todas las actualizadas", "Sólo favoritas", "Sólo cartera"],
            key="entry_opportunity_scope",
        )
        order = filter_c.selectbox(
            "Ordenar por",
            [
                "Entrada hoy",
                "Momento técnico",
                "Timing",
                "Beneficio/riesgo",
                "Momentum 20 sesiones",
                "Volumen",
            ],
            key="entry_opportunity_order",
        )
        sectors = sorted({result.sector for result in results})
        markets = sorted({result.market for result in results})
        sector_filter = filter_a.multiselect(
            "Sector",
            sectors,
            key="entry_opportunity_sector",
        )
        market_filter = filter_b.multiselect(
            "Mercado",
            markets,
            key="entry_opportunity_market",
        )
        minimum_rr = filter_c.slider(
            "Beneficio/riesgo mínimo",
            0.0,
            5.0,
            0.0,
            0.25,
            key="entry_opportunity_minimum_rr",
        )
        option_a, option_b = st.columns(2)
        status_filter = option_a.selectbox(
            "Estado de entrada",
            ["Todos", "Comprables", "Esperar precio", "Extendidas", "Evento próximo"],
            key="entry_opportunity_status_filter",
        )
        exclude_events = option_b.checkbox(
            "Ocultar resultados próximos",
            key="entry_opportunity_exclude_events",
        )

    visible = []
    for result in results:
        if result.opportunity_score < minimum_score:
            continue
        if scope == "Sólo favoritas" and result.ticker not in favorite_set:
            continue
        if scope == "Sólo cartera" and result.ticker not in held_tickers:
            continue
        if sector_filter and result.sector not in sector_filter:
            continue
        if market_filter and result.market not in market_filter:
            continue
        status_codes = {
            "Comprables": {STATUS_BUYABLE},
            "Esperar precio": {STATUS_WAIT_PRICE},
            "Extendidas": {STATUS_EXTENDED},
            "Evento próximo": {STATUS_EVENT},
        }
        if status_filter != "Todos" and result.status_code not in status_codes[status_filter]:
            continue
        if exclude_events and result.event.days_until is not None and result.event.days_until <= 3:
            continue
        if minimum_rr and (result.zones.risk_reward or 0) < minimum_rr:
            continue
        visible.append(result)
    visible.sort(key=lambda result: _opportunity_sort_value(result, order), reverse=True)

    st.markdown("### Tabla de decisión")
    st.caption(
        f"{len(visible)} de {len(results)} empresas. Selecciona una fila para abrirla; "
        "selecciona varias para compararlas."
    )
    rows = []
    for result in visible:
        rows.append(
            {
                "Ticker": result.ticker,
                "Empresa": result.company_name,
                "Precio": result.price,
                "Momento técnico": result.technical_score,
                "Timing": result.timing.score,
                "Empresa /100": result.fundamental_score,
                "Entrada hoy": result.opportunity_score,
                "Cobertura": result.confidence_pct,
                "Evento próximo": result.event.label,
                "Gap señal": result.timing.gap_from_signal_pct,
                "Zona entrada": result.zones.preferred_entry.label,
                "B/R": result.zones.risk_reward,
                "Estado": result.status_label,
                "Si la tienes": (
                    result.position_action if result.ticker in held_tickers else "—"
                ),
                "Actualizado": result.timing.as_of.date(),
            }
        )
    table = pd.DataFrame(rows)
    if not table.empty:
        render_ticker_dataframe(
            table,
            key="entry_opportunities_table",
            height=min(720, 42 + 35 * len(table)),
            column_config={
                "Precio": st.column_config.NumberColumn(format="%.2f"),
                "Gap señal": st.column_config.NumberColumn(format="%+.1f%%"),
                "B/R": st.column_config.NumberColumn(format="%.2f"),
                "Cobertura": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d%%"
                ),
                **{
                    column: st.column_config.ProgressColumn(
                        min_value=0,
                        max_value=100,
                        format="%d",
                    )
                    for column in [
                        "Momento técnico",
                        "Timing",
                        "Empresa /100",
                        "Entrada hoy",
                    ]
                },
            },
        )
    else:
        st.info("Ninguna empresa cumple ahora los filtros elegidos.")
        return

    st.markdown("### Por qué comprar o esperar")
    st.caption(
        "Abre una ficha para ver el fundamento del rango. Los detalles se limitan a "
        "las primeras 25 filas para que la página siga siendo ágil en móvil."
    )
    for result in visible[:25]:
        _render_entry_opportunity_detail(result, journal)


def render_speculative_opportunities_page(
    prepared: dict[str, pd.DataFrame],
    strategy: StrategyConfig,
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    raw_fundamentals: dict[str, dict[str, object]],
    favorite_labels: dict[str, str],
    discoveries: list[SpeculativeCandidate],
) -> None:
    """Mantiene el universo especulativo fuera de las entradas convencionales."""

    render_page_intro(
        "ESTRATEGIA DE ALTO RIESGO",
        "Oportunidades especulativas",
        "Busca small caps líquidas fuera de tus favoritas y exige después controles "
        "de timing, liquidez, cobertura y beneficio/riesgo.",
    )
    st.warning(
        "Esta estrategia no comparte el tamaño de una posición normal. Una candidata "
        "debe revisarse manualmente y dimensionarse desde la pérdida máxima aceptable."
    )
    st.button(
        "Reintentar screener" if discoveries else "Buscar small caps líquidas",
        icon=":material/travel_explore:",
        key="start_speculative_search",
        width="stretch",
        on_click=_request_speculative_search,
        disabled=_speculative_retry_wait_minutes() > 0,
        help=(
            "Consulta un universo externo de Nasdaq/NYSE y después descarga el "
            "histórico y los fundamentales de un máximo de 12 candidatas."
        ),
    )
    speculative_error = str(
        st.session_state.get("_speculative_discovery_error", "") or ""
    )
    if speculative_error:
        retry_wait = _speculative_retry_wait_minutes()
        retry_note = (
            f" Podrás volver a intentarlo en unos {retry_wait} minutos."
            if retry_wait
            else " Ya puedes volver a intentarlo."
        )
        st.warning(f"{speculative_error}{retry_note}")
        if discoveries:
            st.caption(
                "Mientras tanto se mantiene visible el último universo encontrado; "
                "no se ha borrado por este fallo temporal."
            )
    if not discoveries:
        st.info(
            "El screener sólo se ejecuta cuando lo solicitas. Sus resultados no se "
            "mezclan con tus favoritas ni con Entradas hoy."
        )
        return
    if not prepared:
        st.info(
            "El universo se conserva, pero todavía faltan precios para aplicar los "
            "controles completos. Vuelve a intentarlo cuando termine la actualización."
        )
        return

    results, errors = _build_entry_opportunities(
        prepared,
        fundamental_results,
        valuation_results,
        relative_results,
        risk_results,
        raw_fundamentals,
        favorite_labels,
        strategy,
    )
    if errors:
        with st.expander(f"{len(errors)} empresas sin lectura completa"):
            for error in errors:
                st.caption(error)
    render_speculative_opportunities(
        results,
        risk_results,
        raw_fundamentals,
        discoveries,
    )


def render_company_analysis_page(
    prepared: dict[str, pd.DataFrame],
    strategy: StrategyConfig,
    backtest: BacktestConfig,
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    opportunity_results: dict[str, OpportunityResult],
    raw_fundamentals: dict[str, dict[str, object]],
    price_verifications: dict[str, PriceVerification],
    journal: object,
    *,
    policy_snapshots: dict[str, dict[str, object]] | None = None,
    summary_rows: list[dict[str, object]] | None = None,
) -> None:
    """Muestra sólo la empresa activa; el radar no repite este detalle."""

    selected_value = str(st.session_state.get("analysis_ticker", "") or "").strip()
    if not selected_value:
        st.info("Elige una empresa arriba para ver su lectura completa.")
        return
    selected = resolve_analysis_ticker(selected_value)
    st.button(
        f"Actualizar datos de {selected}",
        icon=":material/refresh:",
        key="company_contextual_refresh",
        on_click=_request_company_market,
        args=(selected,),
    )
    if selected not in prepared:
        try:
            saved = journal.list_analysis_snapshots(selected)
        except (JournalStorageError, AttributeError):
            saved = pd.DataFrame()
        if saved.empty:
            st.info(f"{selected} no tiene una lectura guardada. Actualiza sus datos para analizarla.")
        else:
            row = saved.iloc[0]
            observed = pd.to_datetime(row.get("analyzed_at"), errors="coerce", utc=True)
            st.caption(
                "Última lectura guardada · "
                + (observed.strftime("%d/%m/%Y") if pd.notna(observed) else "fecha no disponible")
                + " · no se ha consultado el mercado al abrir la ficha."
            )
            policy = decode_policy_note(row.get("note")) or {}
            st.write("**Para una nueva entrada:** " + str(
                policy.get("primary", {}).get("entry_reading") or row.get("entry_label") or "Sin lectura",
            ))
            st.write("**Si ya la tienes:** " + str(
                policy.get("position", {}).get("management_reading") or row.get("position_label") or "Sin lectura",
            ))
            confidence = _numeric_score(row.get("confidence_pct"))
            st.caption(f"Cobertura registrada: {confidence:.0f}%" if confidence is not None
                       else "Cobertura no disponible para esta lectura.")
        return
    recent = st.session_state.get("recent_analysis_tickers", [])
    st.session_state["recent_analysis_tickers"] = merge_analysis_ticker_sources(
        [selected],
        recent if isinstance(recent, list) else [],
    )[:20]
    policy = (policy_snapshots or {}).get(selected, {})
    reading = next((row for row in summary_rows or [] if row.get("Ticker") == selected), {})
    observed = pd.to_datetime(reading.get("Fecha"), errors="coerce")
    date_label = observed.strftime("%d/%m/%Y") if pd.notna(observed) else "fecha no disponible"
    st.caption(f"Vela utilizada: {date_label} · no es cotización en directo.")
    st.write("**Para una nueva entrada:** " + str(
        policy.get("primary", {}).get("entry_reading") or reading.get("Lectura entrada") or "Sin lectura",
    ))
    st.write("**Si ya la tienes:** " + str(
        policy.get("position", {}).get("management_reading") or reading.get("Si ya la tienes") or "Sin lectura",
    ))
    confidence = _numeric_score(policy.get("primary", {}).get("confidence_pct"))
    st.caption(f"Cobertura de la lectura principal: {confidence:.0f}%" if confidence is not None
               else "Cobertura de la lectura principal no disponible.")
    if not st.toggle("Mostrar gráficos e indicadores", key=f"company_detail_{selected}"):
        return
    render_analysis(
        selected,
        prepared[selected],
        strategy,
        backtest,
        fundamental_results[selected],
        valuation_results[selected],
        relative_results[selected],
        risk_results[selected],
        opportunity_results[selected],
        raw_fundamentals.get(selected, {}),
        price_verifications.get(selected),
        journal,
        opportunity_results,
        fundamental_results,
        policy_snapshot=policy,
    )


def render_staircase_projection(
    *,
    username: str,
    liquid_capital: float,
    monthly_total: float,
    current_strategy_value: float,
    initial_staircase_pct: float,
) -> None:
    """Simula aportaciones fijas y una ampliación condicionada de la escalera."""

    is_ddriu = username.strip().lower() == "ddriu"
    st.markdown("### Capital inicial, aportaciones y horizonte")
    st.caption(
        "Separa el dinero que tú aportas del rendimiento estimado. La escalera sólo "
        "recibe más aportación después de un año favorable; nunca se amplía una pérdida."
    )
    with st.expander("1. Capital que ya tienes", expanded=True):
        initial_a, initial_b, initial_c, initial_d = st.columns(4)
        initial_civislend = initial_a.number_input(
            "Civislend actual (€)",
            min_value=0.0,
            value=1_500.0 if is_ddriu else 0.0,
            step=250.0,
            key="projection_initial_civislend",
        )
        initial_factoring = initial_b.number_input(
            "Sego/facturas actual (€)",
            min_value=0.0,
            value=1_850.0 if is_ddriu else 0.0,
            step=250.0,
            key="projection_initial_factoring",
        )
        initial_equities = initial_c.number_input(
            "Acciones actuales (€)",
            min_value=0.0,
            value=float(liquid_capital),
            step=100.0,
            key="projection_initial_equities",
        )
        suggested_dynamic = min(float(current_strategy_value), float(initial_equities))
        if is_ddriu and suggested_dynamic <= 0:
            suggested_dynamic = min(640.0, float(initial_equities))
        initial_dynamic = initial_d.number_input(
            "De ellas, escalera (€)",
            min_value=0.0,
            value=float(suggested_dynamic),
            step=50.0,
            help="Incluye las posiciones abiertas siguiendo esta estrategia, no todas tus acciones.",
            key="projection_initial_dynamic",
        )

    with st.expander("2. Aportación mensual y reparto", expanded=True):
        monthly_a, monthly_b, monthly_c, monthly_d = st.columns(4)
        monthly_total = monthly_a.number_input(
            "Aportación mensual total (€)",
            min_value=0.0,
            value=float(monthly_total),
            step=50.0,
            help=(
                "Todo el dinero nuevo que prevés repartir entre Civislend, facturas, "
                "acciones tradicionales y la estrategia escalonada."
            ),
            key="projection_monthly_total",
        )
        monthly_civislend = monthly_b.number_input(
            "Aportación mensual Civislend (€)",
            min_value=0.0,
            value=250.0 if is_ddriu else 0.0,
            step=50.0,
            key="projection_monthly_civislend",
        )
        monthly_factoring = monthly_c.number_input(
            "Aportación mensual facturas (€)",
            min_value=0.0,
            value=250.0 if is_ddriu else 0.0,
            step=50.0,
            key="projection_monthly_factoring",
        )
        initial_staircase_pct = monthly_d.slider(
            "% inicial para la escalera",
            0.0,
            100.0,
            float(initial_staircase_pct),
            1.0,
            format="%.0f%%",
            help="Porcentaje del total mensual reservado inicialmente a esta estrategia.",
            key="projection_initial_staircase_pct",
        )

        fixed_monthly = float(monthly_civislend) + float(monthly_factoring)
        initial_dynamic_eur = float(monthly_total) * float(initial_staircase_pct) / 100.0
        initial_traditional_eur = (
            float(monthly_total) - fixed_monthly - initial_dynamic_eur
        )
        if fixed_monthly > float(monthly_total):
            st.error(
                "Las aportaciones a Civislend y facturas superan el dinero mensual total."
            )
            return
        if initial_traditional_eur < 0:
            st.error(
                "El porcentaje dinámico deja una aportación negativa para acciones tradicionales."
            )
            return

        split_a, split_b, split_c, split_d = st.columns(4)
        split_a.metric("Civislend/mes", f"{float(monthly_civislend):,.0f} €")
        split_b.metric("Facturas/mes", f"{float(monthly_factoring):,.0f} €")
        split_c.metric("Acciones tradicionales/mes", f"{initial_traditional_eur:,.0f} €")
        split_d.metric("Escalera inicial/mes", f"{initial_dynamic_eur:,.0f} €")

    with st.expander("3. Regla de ampliación y supuestos", expanded=False):
        scale_a, scale_b, scale_c = st.columns(3)
        step_pct = scale_a.slider(
            "Aumento tras un año favorable",
            0.0,
            15.0,
            5.0,
            1.0,
            format="%.0f puntos",
            key="projection_step_pct",
        )
        available_pct = (
            100.0
            if float(monthly_total) <= 0
            else 100.0 * (float(monthly_total) - fixed_monthly) / float(monthly_total)
        )
        default_maximum = min(max(float(initial_staircase_pct), 40.0), available_pct)
        maximum_dynamic_pct = scale_b.number_input(
            "Máximo mensual para la escalera (%)",
            min_value=0.0,
            max_value=100.0,
            value=float(default_maximum),
            step=5.0,
            key="projection_maximum_dynamic_pct",
        )
        scale_threshold = scale_c.number_input(
            "Rentabilidad mínima para ampliarla (%)",
            min_value=0.0,
            max_value=50.0,
            value=10.0,
            step=1.0,
            key="projection_scale_threshold",
        )

        civislend_return = 10.5
        factoring_return = 6.0
        traditional_return = 8.0
        central_dynamic_return = 10.0
        traditional_volatility = 16.0
        dynamic_volatility = 28.0
        show_projection_assumptions = st.checkbox(
            "Editar rentabilidades y volatilidad",
            value=False,
            key="projection_show_assumptions",
            help=(
                "Déjalo cerrado para utilizar supuestos centrales fáciles de comparar. "
                "Ábrelo sólo si quieres construir otro escenario."
            ),
        )
        if show_projection_assumptions:
            return_a, return_b, return_c, return_d = st.columns(4)
            civislend_return = return_a.number_input(
                "Civislend anual (%)",
                value=10.5,
                step=0.5,
                key="projection_civislend_return",
            )
            factoring_return = return_b.number_input(
                "Facturas anual (%)",
                value=6.0,
                step=0.5,
                key="projection_factoring_return",
            )
            traditional_return = return_c.number_input(
                "Acciones tradicionales (%)",
                value=8.0,
                step=0.5,
                key="projection_traditional_return",
            )
            central_dynamic_return = return_d.number_input(
                "Escalera esperada en la simulación (%)",
                value=10.0,
                step=0.5,
                key="projection_dynamic_return",
            )
            volatility_a, volatility_b = st.columns(2)
            traditional_volatility = volatility_a.number_input(
                "Volatilidad tradicional (%)",
                min_value=0.0,
                value=16.0,
                step=1.0,
                key="projection_traditional_volatility",
            )
            dynamic_volatility = volatility_b.number_input(
                "Volatilidad escalera (%)",
                min_value=0.0,
                value=28.0,
                step=1.0,
                key="projection_dynamic_volatility",
            )
        else:
            st.caption(
                "Supuestos centrales: Civislend 10,5% · facturas 6% · acciones 8% · "
                "escalera 10%. Volatilidad: acciones 16% y escalera 28%."
            )

    projection_config = StaircaseProjectionConfig(
        start_date=date.today(),
        initial_civislend=float(initial_civislend),
        initial_factoring=float(initial_factoring),
        initial_equities=float(initial_equities),
        initial_staircase=float(initial_dynamic),
        monthly_total=float(monthly_total),
        monthly_civislend=float(monthly_civislend),
        monthly_factoring=float(monthly_factoring),
        initial_staircase_pct=float(initial_staircase_pct),
        staircase_step_pct=float(step_pct),
        maximum_staircase_pct=float(maximum_dynamic_pct),
        scale_return_threshold_pct=float(scale_threshold),
        civislend_return_pct=float(civislend_return),
        factoring_return_pct=float(factoring_return),
        traditional_equity_return_pct=float(traditional_return),
        traditional_equity_volatility_pct=float(traditional_volatility),
        staircase_volatility_pct=float(dynamic_volatility),
    )
    try:
        projection_config.validate()
        projections = project_scenarios(
            projection_config,
            DEFAULT_SCENARIOS,
            months=120,
        )
        projection_summary = summarize_projection(
            projections,
            default_horizons(projection_config.start_date),
        )
        simulation = simulate_projection_ranges(
            projection_config,
            expected_staircase_return_pct=float(central_dynamic_return),
            simulations=1_000,
            months=120,
            seed=42,
        )
    except ValueError as exc:
        st.error(f"Configuración de proyección inválida: {exc}")
        return

    central_projection = projections.loc[projections["scenario"] == "Central 10%"]
    central_ten_year = central_projection.loc[central_projection["month"] == 120].iloc[0]
    simulation_ten_year = simulation.loc[simulation["month"] == 120].iloc[0]
    projection_metrics = st.columns(4)
    projection_metrics[0].metric(
        "Capital inicial incluido",
        f"{projection_config.initial_total:,.0f} €",
    )
    projection_metrics[1].metric(
        "Aportado en 10 años",
        f"{central_ten_year['contributed']:,.0f} €",
    )
    projection_metrics[2].metric(
        "Central determinista",
        f"{central_ten_year['total_value']:,.0f} €",
        f"{central_ten_year['estimated_profit']:,.0f} € sobre aportaciones",
    )
    projection_metrics[3].metric(
        "Recorridos simulados por encima de aportaciones",
        (
            ">99%"
            if simulation_ten_year["probability_above_contributions_pct"] >= 99.5
            else f"{simulation_ten_year['probability_above_contributions_pct']:.0f}%"
        ),
        help=(
            "Frecuencia dentro de 1.000 recorridos y de estos supuestos. No es la "
            "probabilidad real ni una garantía."
        ),
    )

    display_summary = projection_summary.drop(columns=["Meses"]).copy()
    st.dataframe(
        display_summary,
        width="stretch",
        hide_index=True,
        column_config={
            column: st.column_config.NumberColumn(format="%.0f €")
            for column in display_summary.columns
            if column != "Horizonte"
        },
    )
    st.plotly_chart(
        staircase_projection_chart(projections),
        width="stretch",
        config={"displaylogo": False},
        key="capital_staircase_projection_chart",
    )
    st.plotly_chart(
        staircase_range_chart(simulation),
        width="stretch",
        config={"displaylogo": False},
        key="capital_staircase_range_chart",
    )

    uncertainty_rows = []
    for label, month in default_horizons(projection_config.start_date):
        row = simulation.loc[simulation["month"] == month]
        if row.empty:
            continue
        current = row.iloc[0]
        uncertainty_rows.append(
            {
                "Horizonte": label,
                "Desfavorable P10": current["p10"],
                "Central P50": current["p50"],
                "Favorable P90": current["p90"],
                "Recorridos sobre aportaciones": current[
                    "probability_above_contributions_pct"
                ],
                "% medio destinado a escalera": current["average_staircase_allocation_pct"],
            }
        )
    uncertainty_frame = pd.DataFrame(uncertainty_rows)
    with st.expander("Ver intervalos y probabilidad por horizonte"):
        st.dataframe(
            uncertainty_frame,
            width="stretch",
            hide_index=True,
            column_config={
                "Desfavorable P10": st.column_config.NumberColumn(format="%.0f €"),
                "Central P50": st.column_config.NumberColumn(format="%.0f €"),
                "Favorable P90": st.column_config.NumberColumn(format="%.0f €"),
                "Recorridos sobre aportaciones": st.column_config.NumberColumn(
                    format="%.1f%%"
                ),
                "% medio destinado a escalera": st.column_config.NumberColumn(
                    format="%.1f%%"
                ),
            },
        )
    st.warning(
        "El stop limita el riesgo planificado, pero un gap puede ejecutar la venta a un "
        "precio peor. Las proyecciones no incluyen impuestos ni garantizan rentabilidad."
    )


def render_capital_projection_page(username: str) -> None:
    """Aísla la simulación patrimonial del radar de selección de empresas."""

    is_ddriu = username.strip().lower() == "ddriu"
    default_liquid = 4_400.0 if is_ddriu else 10_000.0
    liquid_capital = float(
        st.session_state.get("growth_liquid_capital", default_liquid) or default_liquid
    )
    monthly_total = float(
        st.session_state.get("growth_monthly_investable", 1_000.0) or 0.0
    )
    current_strategy_value = float(
        st.session_state.get(
            "growth_current_strategy_value",
            640.0 if is_ddriu else 0.0,
        )
        or 0.0
    )
    initial_staircase_pct = float(
        st.session_state.get("growth_monthly_allocation", 20.0) or 0.0
    )

    render_page_intro(
        "PLANIFICACIÓN",
        "Proyección de capital",
        "Separa cuánto aportas de cuánto podría valer el conjunto desde diciembre hasta "
        "10 años. No interviene en el score ni promete una rentabilidad.",
    )
    st.info(
        "Los valores iniciales toman como referencia la configuración de Crecimiento y "
        "momentum cuando ya la has utilizado. Puedes cambiarlos aquí sin alterar el radar."
    )
    render_staircase_projection(
        username=username,
        liquid_capital=liquid_capital,
        monthly_total=monthly_total,
        current_strategy_value=current_strategy_value,
        initial_staircase_pct=initial_staircase_pct,
    )


def _analysis_company_names(
    raw_fundamentals: dict[str, dict[str, object]],
    *catalogs: pd.DataFrame,
) -> dict[str, str]:
    """Recupera nombres de favoritas/cartera y prefiere metadatos completos."""

    names: dict[str, str] = {}
    for catalog in catalogs:
        if catalog is None:
            continue
        for row in catalog.to_dict("records"):
            raw_ticker = next((
                value for key in ("analysis_ticker", "ticker")
                if isinstance((value := row.get(key)), str) and value.strip()
            ), "")
            if not raw_ticker:
                continue
            ticker = resolve_analysis_ticker(raw_ticker)
            names[ticker] = resolve_company_name(raw_ticker, names.get(ticker), row)
    for raw_ticker, info in raw_fundamentals.items():
        ticker = resolve_analysis_ticker(raw_ticker)
        names[ticker] = resolve_company_name(raw_ticker, info, names.get(ticker))
    return names


def _favorite_company_names(
    favorite_labels: dict[str, str],
) -> dict[str, str]:
    """Conserva el nombre legible al normalizar símbolos usados por brókeres."""

    names: dict[str, str] = {}
    for raw_ticker, label in favorite_labels.items():
        ticker = resolve_analysis_ticker(raw_ticker)
        marker = f" ({raw_ticker})"
        name = str(label).split(marker, 1)[0].strip() if marker in str(label) else ""
        if name and name.upper() != raw_ticker.upper():
            names.setdefault(ticker, name)
    return names


def _benchmark_pending_row(
    ticker: str,
    *,
    name: str,
    source: str,
    in_portfolio: bool,
) -> dict[str, object]:
    return {
        "Ticker": ticker,
        "Empresa": name,
        "Origen": source,
        "En cartera": "Sí" if in_portfolio else "No",
        "Lectura": "Pendiente de actualizar",
        "Puntuación": float("nan"),
        "Ventaja vs S&P": float("nan"),
        "Rentabilidad empresa": float("nan"),
        "Rentabilidad S&P 500": float("nan"),
        "Histórico favorable": float("nan"),
        "Ventanas": float("nan"),
        "Estrategias favorables": "Sin datos actuales",
        "Cobertura": 0,
        "Mejor plazo": "N/D",
        "Corto": float("nan"),
        "Medio": float("nan"),
        "Largo": float("nan"),
        "Momento técnico": float("nan"),
        "Atractivo global": float("nan"),
        "Crecimiento": float("nan"),
        "Calidad": float("nan"),
        "Convicción": float("nan"),
        "Valoración": float("nan"),
        "Riesgo": float("nan"),
        "Si ya la tienes": "Revisar",
        "Periodo comparado": "N/D",
        "Datos hasta": None,
    }


def render_benchmark_outperformance_page(
    prepared: dict[str, pd.DataFrame],
    strategy: StrategyConfig,
    raw_fundamentals: dict[str, dict[str, object]],
    reference_data: dict[str, pd.DataFrame],
    valuation_results: dict[str, ValuationResult],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    opportunity_results: dict[str, OpportunityResult],
    journal: object,
    favorite_tickers: list[str],
    favorite_labels: dict[str, str],
    private_favorites: pd.DataFrame | None = None,
) -> None:
    """Ordena cartera y favoritas por evidencia relativa, no por promesas."""

    render_page_intro(
        "VENTAJA RELATIVA",
        "Ventaja relativa frente al mercado",
        "Cruza fuerza frente al S&P 500 con Momento técnico, Atractivo global, Crecimiento, Calidad, "
        "Convicción, Valoración y Riesgo. Una nota alta es una prioridad de estudio, "
        "no una rentabilidad garantizada.",
    )
    st.info(
        "La comparación responde a tres preguntas distintas: corto plazo (1–3 meses), "
        "medio plazo (6–12 meses) y largo plazo (3–5 años). Cambiar de plazo no vuelve "
        "a descargar datos."
    )

    held_tickers = set(_portfolio_tracking_tickers(journal))
    private_tickers = (
        private_favorites["ticker"].fillna("").astype(str).tolist()
        if private_favorites is not None
        and not private_favorites.empty
        and "ticker" in private_favorites
        else favorite_tickers
    )
    resolved_favorites = {
        resolve_analysis_ticker(ticker) for ticker in private_tickers if ticker
    }
    universe = merge_analysis_ticker_sources(
        [resolve_analysis_ticker(ticker) for ticker in private_tickers],
        sorted(held_tickers),
    )
    if not universe:
        st.warning(
            "Todavía no hay cartera ni favoritas que comparar. Guarda una empresa "
            "o registra una posición para empezar."
        )
        return

    controls_a, controls_b = st.columns([2, 1])
    with controls_a:
        selected_horizon = st.segmented_control(
            "Plazo",
            [definition.key for definition in BENCHMARK_HORIZONS],
            default="medium",
            key="benchmark_horizon",
            format_func=lambda key: next(
                definition.label
                for definition in BENCHMARK_HORIZONS
                if definition.key == key
            ),
        )
    with controls_b:
        st.button(
            "Actualizar la comparación con el mercado",
            icon=":material/refresh:",
            type="primary",
            width="stretch",
            key="benchmark_refresh_all",
            on_click=_request_all_favorite_refresh,
            args=("Ventaja relativa",),
            help="Actualiza el universo de esta comparación. Guarda cada bloque antes de continuar.",
        )
    selected_horizon = str(selected_horizon or "medium")
    benchmark_frame = reference_data.get("SPY")
    if benchmark_frame is not None and not benchmark_frame.empty:
        # SPY's quote currency is USD. This annotation does not convert its
        # historical returns to EUR or license comparisons with other currencies.
        benchmark_frame = normalize_price_frame_units(benchmark_frame, "USD")
    st.caption(
        "Comparación en la moneda de cotización verificada. Sin FX histórico "
        "común, las acciones en una divisa distinta de SPY no reciben un ranking "
        "de ventaja. La rentabilidad en euros puede ser diferente."
    )
    favorite_names = _favorite_company_names(favorite_labels)
    assessments: dict[str, object] = {}
    base_rows: dict[str, dict[str, object]] = {}

    for ticker in universe:
        info = raw_fundamentals.get(ticker, {})
        name = str(
            info.get("shortName")
            or info.get("longName")
            or favorite_names.get(ticker)
            or ticker
        ).strip()
        is_favorite = ticker in resolved_favorites
        in_portfolio = ticker in held_tickers
        source = (
            "Cartera y favorita"
            if is_favorite and in_portfolio
            else "Cartera"
            if in_portfolio
            else "Favorita"
        )
        frame = prepared.get(ticker)
        if frame is None or frame.empty:
            base_rows[ticker] = _benchmark_pending_row(
                ticker,
                name=name,
                source=source,
                in_portfolio=in_portfolio,
            )
            continue

        signal = None
        try:
            signal = evaluate_latest_signal(frame, strategy, ticker=ticker)
        except ValueError:
            pass
        growth = None
        try:
            growth = evaluate_growth_momentum(
                ticker=ticker,
                frame=frame,
                info=info,
                relative=relative_results.get(ticker),
                risk=risk_results.get(ticker),
                broad_market=reference_data.get(benchmark_for_ticker(ticker)),
                config=GrowthMomentumConfig(),
            )
        except ValueError:
            pass
        fundamental_filter = evaluate_fundamental_filter(info, ticker)
        quote_type = str(info.get("quoteType") or "").upper()
        conviction = (
            None
            if quote_type in {"ETF", "MUTUALFUND"}
            else evaluate_conviction(
                info,
                ticker,
                entry_score=signal.score if signal is not None else None,
            )
        )
        risk = risk_results.get(ticker)
        valuation = valuation_results.get(ticker)
        opportunity = opportunity_results.get(ticker)
        strategy_evidence = {
            "technical": StrategyEvidence(
                signal.score if signal is not None else None,
                100 if signal is not None else 0,
            ),
            "opportunity": StrategyEvidence(
                opportunity.score if opportunity is not None else None,
                opportunity.confidence_pct if opportunity is not None else 0,
            ),
            "growth": StrategyEvidence(
                growth.score if growth is not None else None,
                growth.confidence_pct if growth is not None else 0,
            ),
            "fundamental": StrategyEvidence(
                fundamental_filter.score,
                fundamental_filter.coverage_pct,
            ),
            "conviction": StrategyEvidence(
                conviction.automatic_score if conviction is not None else None,
                conviction.automatic_coverage_pct if conviction is not None else 0,
            ),
            "valuation": StrategyEvidence(
                valuation.score if valuation is not None else None,
                valuation.coverage_pct if valuation is not None else 0,
            ),
            "risk": StrategyEvidence(
                risk.score if risk is not None else None,
                risk.coverage_pct if risk is not None else 0,
            ),
        }
        comparison_frame = frame
        currency_hint = str(info.get("currency") or "").strip()
        if currency_hint:
            comparison_frame = normalize_price_frame_units(frame, currency_hint)
        assessment = evaluate_benchmark_outperformance(
            ticker=ticker,
            stock=comparison_frame,
            benchmark=benchmark_frame,
            strategies=strategy_evidence,
        )
        assessments[ticker] = assessment
        selected = assessment.for_horizon(selected_horizon)
        horizon_scores = {
            horizon.key: (
                float(horizon.score) if horizon.score is not None else float("nan")
            )
            for horizon in assessment.horizons
        }
        period_label = (
            f"{selected.period_sessions} sesiones"
            if selected.period_sessions is not None
            else "N/D"
        )
        base_rows[ticker] = {
            "Ticker": ticker,
            "Empresa": name,
            "Origen": source,
            "En cartera": "Sí" if in_portfolio else "No",
            "Lectura": selected.status,
            "Puntuación": (
                float(selected.score) if selected.score is not None else float("nan")
            ),
            "Ventaja vs S&P": (
                selected.excess_return_pct
                if selected.excess_return_pct is not None
                else float("nan")
            ),
            "Rentabilidad empresa": (
                selected.stock_return_pct
                if selected.stock_return_pct is not None
                else float("nan")
            ),
            "Rentabilidad S&P 500": (
                selected.benchmark_return_pct
                if selected.benchmark_return_pct is not None
                else float("nan")
            ),
            "Histórico favorable": (
                selected.historical_beat_rate_pct
                if selected.historical_beat_rate_pct is not None
                else float("nan")
            ),
            "Ventanas": (
                selected.historical_windows
                if selected.historical_windows
                else float("nan")
            ),
            "Estrategias favorables": (
                " · ".join(selected.favorable_strategies)
                if selected.favorable_strategies
                else "Ninguna confirmada"
            ),
            "Cobertura": selected.coverage_pct,
            "Mejor plazo": assessment.best_horizon or "N/D",
            "Corto": horizon_scores["short"],
            "Medio": horizon_scores["medium"],
            "Largo": horizon_scores["long"],
            "Momento técnico": (
                float(signal.score) if signal is not None else float("nan")
            ),
            "Atractivo global": (
                float(opportunity.score)
                if opportunity is not None
                else float("nan")
            ),
            "Crecimiento": (
                float(growth.score) if growth is not None else float("nan")
            ),
            "Calidad": (
                float(fundamental_filter.score)
                if fundamental_filter.score is not None
                else float("nan")
            ),
            "Convicción": (
                float(conviction.automatic_score)
                if conviction is not None and conviction.automatic_score is not None
                else float("nan")
            ),
            "Valoración": (
                float(valuation.score)
                if valuation is not None and valuation.score is not None
                else float("nan")
            ),
            "Riesgo": (
                float(risk.score)
                if risk is not None and risk.score is not None
                else float("nan")
            ),
            "Si ya la tienes": signal.position_label if signal is not None else "Revisar",
            "Periodo comparado": period_label,
            "Moneda de comparación": assessment.comparison_currency or "Sin verificar",
            "Datos hasta": pd.Timestamp(frame.index[-1]).date(),
        }

    candidate_statuses = {"Ventaja fuerte a validar", "Candidata a superar"}
    loaded_count = sum(ticker in assessments for ticker in universe)
    selected_candidates = sum(
        assessment.for_horizon(selected_horizon).status in candidate_statuses
        for assessment in assessments.values()
    )
    selected_watch = sum(
        assessment.for_horizon(selected_horizon).status == "Vigilar"
        for assessment in assessments.values()
    )
    summary_cols = st.columns(4)
    summary_cols[0].metric("Universo", len(universe), "cartera + favoritas privadas")
    summary_cols[1].metric("Con histórico", loaded_count, f"de {len(universe)}")
    summary_cols[2].metric("Candidatas", selected_candidates)
    summary_cols[3].metric("En vigilancia", selected_watch)

    filter_a, filter_b = st.columns(2)
    universe_filter = filter_a.selectbox(
        "Qué empresas ver",
        ["Todo el universo", "Sólo mi cartera", "Sólo favoritas"],
        key="benchmark_universe_filter",
    )
    reading_filter = filter_b.selectbox(
        "Nivel mínimo",
        ["Todas, incluidas pendientes", "Candidatas", "Candidatas y vigilancia"],
        key="benchmark_reading_filter",
    )
    visible_rows = list(base_rows.values())
    if universe_filter == "Sólo mi cartera":
        visible_rows = [row for row in visible_rows if row["En cartera"] == "Sí"]
    elif universe_filter == "Sólo favoritas":
        visible_rows = [row for row in visible_rows if "Favorita" in str(row["Origen"])]
    if reading_filter == "Candidatas":
        visible_rows = [row for row in visible_rows if row["Lectura"] in candidate_statuses]
    elif reading_filter == "Candidatas y vigilancia":
        visible_rows = [
            row
            for row in visible_rows
            if row["Lectura"] in {*candidate_statuses, "Vigilar"}
        ]

    status_order = {
        "Ventaja fuerte a validar": 0,
        "Candidata a superar": 1,
        "Vigilar": 2,
        "Sin ventaja actual": 3,
        "Historial largo insuficiente": 4,
        "Datos insuficientes": 5,
        "Pendiente de actualizar": 6,
    }
    visible_rows.sort(
        key=lambda row: (
            status_order.get(str(row["Lectura"]), 9),
            -float(row["Puntuación"])
            if pd.notna(row["Puntuación"])
            else 0.0,
            -float(row["Ventaja vs S&P"])
            if pd.notna(row["Ventaja vs S&P"])
            else 0.0,
        )
    )
    if not visible_rows:
        st.warning(
            "Ninguna empresa pasa este filtro con la evidencia disponible. Amplía el "
            "nivel a vigilancia o revisa todo el universo; no se rellenan huecos con "
            "suposiciones."
        )
    else:
        leaders = [
            str(row["Ticker"])
            for row in visible_rows
            if row["Lectura"] in candidate_statuses
        ][:6]
        if leaders:
            st.success("Mejor alineadas en este plazo: " + ", ".join(leaders) + ".")
        table = pd.DataFrame(visible_rows)
        table.insert(0, "Ranking", range(1, len(table) + 1))
        st.caption(
            "Marca una empresa para abrir su análisis o varias para compararlas. Los "
            "puntos de ventaja son rentabilidad de la empresa menos rentabilidad del S&P 500."
        )
        render_ticker_dataframe(
            table,
            key=f"benchmark_outperformance_{selected_horizon}",
            height=720,
            column_config={
                "Puntuación": st.column_config.ProgressColumn(
                    "Plazo elegido /100", min_value=0, max_value=100, format="%d"
                ),
                "Ventaja vs S&P": st.column_config.NumberColumn(format="%+.1f pp"),
                "Rentabilidad empresa": st.column_config.NumberColumn(format="%+.1f%%"),
                "Rentabilidad S&P 500": st.column_config.NumberColumn(format="%+.1f%%"),
                "Histórico favorable": st.column_config.NumberColumn(format="%.0f%%"),
                "Cobertura": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d%%"
                ),
                "Corto": st.column_config.ProgressColumn(
                    "Corto /100", min_value=0, max_value=100, format="%d"
                ),
                "Medio": st.column_config.ProgressColumn(
                    "Medio /100", min_value=0, max_value=100, format="%d"
                ),
                "Largo": st.column_config.ProgressColumn(
                    "Largo /100", min_value=0, max_value=100, format="%d"
                ),
                "Momento técnico": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Atractivo global": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Crecimiento": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Calidad": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Convicción": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Valoración": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Riesgo": st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                ),
                "Datos hasta": st.column_config.DateColumn(format="DD/MM/YYYY"),
            },
        )
        st.download_button(
            "Descargar comparación completa",
            table.to_csv(index=False).encode("utf-8-sig"),
            file_name=f"candidatas_vs_sp500_{selected_horizon}.csv",
            mime="text/csv",
            width="stretch",
            key=f"benchmark_download_{selected_horizon}",
        )

    with st.expander("Cómo se calcula y qué significa"):
        st.markdown(
            """
            - **Corto (1–3 meses):** fuerza frente al S&P 500, oportunidad actual,
              entrada técnica y riesgo.
            - **Medio (6–12 meses):** fuerza sostenida, crecimiento y momentum,
              calidad fundamental y riesgo.
            - **Largo (3–5 años):** historial relativo largo, checklist de convicción,
              calidad, valoración y riesgo. Sin tres años de precios se marca como
              historial insuficiente.
            - **Histórico favorable:** porcentaje de ventanas no solapadas en las que
              la empresa superó al índice. El número de ventanas se muestra al lado.

            «Candidata» significa que varias lecturas coinciden y que la rentabilidad
            relativa observada es positiva. No es una probabilidad calibrada ni una
            recomendación automática de compra.
            """
        )
        st.warning(
            "Monedas distintas o sin verificar quedan pendientes: no se interpreta "
            "el retorno local de una acción como ventaja en euros frente al índice. "
            "Los retornos comparables tampoco incluyen impuestos, spreads o comisiones."
        )


def _fundamental_technical_reading(
    fundamental_score: int | None,
    entry_score: int | None,
) -> str:
    """Mantiene negocio y momento separados, pero ofrece una lectura conjunta."""

    if fundamental_score is None:
        return "Completar datos empresariales"
    if entry_score is None:
        return "Falta momento técnico"
    if fundamental_score >= 65 and entry_score >= 65:
        return "Estudiar entrada"
    if fundamental_score >= 65:
        return "Buena empresa; esperar precio"
    if entry_score >= 65:
        return "Momentum con fundamentos débiles"
    return "No prioritaria ahora"


def render_fundamental_filter_page(
    prepared: dict[str, pd.DataFrame],
    raw_fundamentals: dict[str, dict[str, object]],
    strategy: StrategyConfig,
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    favorite_labels: dict[str, str],
) -> None:
    """Pestaña independiente para el filtro fundamental de siete métricas."""

    render_page_intro(
        "FILTRO DE NEGOCIO",
        "Calidad fundamental rápida",
        "Comprueba siete fundamentos antes de estudiar la entrada. La nota no indica "
        "que la acción vaya a subir ni sustituye el análisis técnico.",
    )
    st.info(
        "La regla de la captura es un buen primer control, pero los límites cambian "
        "según el sector. La aplicación ajusta el PER y el margen bruto, excluye ratios "
        "no comparables y enseña la cobertura para no convertir datos ausentes en ceros."
    )

    scope = st.radio(
        "Empresas que quieres filtrar",
        ["Mi lista privada", "Mi lista privada y la del grupo"],
        horizontal=True,
        key="fundamental_filter_scope",
    )
    included_group = (
        group_favorites
        if scope == "Mi lista privada y la del grupo"
        else pd.DataFrame()
    )
    universe, scoped_labels = build_favorite_catalog(
        private_favorites,
        included_group,
    )
    if not universe:
        universe = sorted(raw_fundamentals)
    labels = {**favorite_labels, **scoped_labels}

    rows: list[dict[str, object]] = []
    results: dict[str, FundamentalFilterResult] = {}
    for ticker in universe:
        info = raw_fundamentals.get(ticker, {})
        result = evaluate_fundamental_filter(info, ticker)
        results[ticker] = result
        entry_score: int | None = None
        if ticker in prepared:
            try:
                entry_score = evaluate_latest_signal(
                    prepared[ticker], strategy, ticker=ticker
                ).score
            except (KeyError, TypeError, ValueError):
                entry_score = None
        values = {check.key: check.formatted_value for check in result.checks}
        name = str(
            info.get("longName")
            or info.get("shortName")
            or labels.get(ticker, ticker).split(" (")[0]
            or ticker
        ).strip()
        rows.append(
            {
                "Ticker": ticker,
                "Empresa": name,
                "Fundamental": result.score,
                "Cobertura": result.coverage_pct,
                "Cumple": f"{result.passed}/{result.evaluated}",
                "Momento técnico": entry_score,
                "Lectura": _fundamental_technical_reading(result.score, entry_score),
                "PER": values.get("pe", "N/D"),
                "ROIC": values.get("roic", "N/D"),
                "Crecimiento": values.get("eps_growth", "N/D"),
                "ROE": values.get("roe", "N/D"),
                "Margen operativo": values.get("ebit_margin", "N/D"),
            }
        )

    if not rows:
        st.warning("Añade favoritas o abre una empresa para poder aplicar el filtro.")
        return

    table = pd.DataFrame(rows)
    table["_orden"] = pd.to_numeric(table["Fundamental"], errors="coerce").fillna(-1)
    table = table.sort_values(
        ["_orden", "Cobertura", "Ticker"], ascending=[False, False, True]
    ).drop(columns="_orden")
    complete_count = sum(result.score is not None for result in results.values())
    strong_count = sum(
        result.score is not None and result.score >= 65 for result in results.values()
    )
    metric_a, metric_b, metric_c = st.columns(3)
    metric_a.metric("Empresas del filtro", len(universe))
    metric_b.metric("Con nota suficiente", complete_count)
    metric_c.metric("Fundamentos ≥ 65", strong_count)

    st.markdown("### Resultado")
    st.caption(
        "Selecciona una o varias filas para abrir su análisis o compararlas. Una nota "
        "alta con momento bajo significa esperar, no comprar automáticamente."
    )
    selected = render_ticker_dataframe(
        table,
        key="fundamental_filter_table",
        height=520,
        column_config={
            "Fundamental": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            "Cobertura": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d%%"
            ),
            "Momento técnico": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
        },
    )

    detail_ticker = selected[0] if selected else str(table.iloc[0]["Ticker"])
    detail_result = results[detail_ticker]
    with st.expander(
        f"Detalle de {detail_ticker}: {detail_result.label}",
        expanded=bool(selected),
    ):
        st.caption(
            f"Sector: {detail_result.sector} · cobertura "
            f"{detail_result.coverage_pct}% · {detail_result.passed} reglas cumplidas."
        )
        if detail_result.warning:
            st.warning(detail_result.warning)
        check_rows = pd.DataFrame(
            [
                {
                    "Métrica": check.label,
                    "Dato": check.formatted_value,
                    "Regla": check.rule,
                    "Resultado": check.status,
                    "Cómo leerla": check.explanation,
                }
                for check in detail_result.checks
            ]
        )
        st.dataframe(check_rows, hide_index=True, width="stretch")

    with st.expander("Cómo se combinan las distintas maneras de análisis"):
        st.markdown(
            """
            - **Calidad fundamental:** decide si el negocio merece estudio y qué datos faltan.
            - **Crecimiento:** busca aceleración del negocio y liderazgo de precio.
            - **Entrada técnica:** decide si el precio actual ofrece una configuración razonable.
            - **Cartera:** utiliza tu coste, tamaño y riesgo para mantener, ampliar, reducir o salir.

            Las alertas pueden reunir las cuatro lecturas en un solo correo por empresa. Así
            no recibes cuatro mensajes contradictorios ni confundes calidad con timing.
            """
        )


def render_growth_candidate_overview(
    results: dict[str, GrowthMomentumResult],
    *,
    held_tickers: list[str] | tuple[str, ...] = (),
    portfolio_snapshot: pd.DataFrame | None = None,
    names: dict[str, str] | None = None,
    currencies: dict[str, str] | None = None,
    prepared: dict[str, pd.DataFrame] | None = None,
    universe: list[str] | tuple[str, ...] = (),
    comparison_rows: list[dict[str, object]] | None = None,
    reference_date: date | None = None,
    holdings_verified: bool = True,
    fundamental_info: dict[str, dict[str, object]] | None = None,
) -> tuple[list[str], list[str], bool]:
    """Una sola tabla de decisión; las notas y el plan se abren a petición."""

    rows = build_growth_candidate_rows(
        results,
        held_tickers=held_tickers,
        portfolio_snapshot=portfolio_snapshot,
        names=names,
        currencies=currencies,
        prepared=prepared,
        universe=universe,
        comparison_rows=comparison_rows or [],
        reference_date=reference_date or pd.Timestamp.now(tz="Europe/Madrid").date(),
        fundamental_info=fundamental_info,
    )
    if not holdings_verified:
        st.warning(
            "Cartera sin verificar: no se identifican nuevas entradas hasta poder "
            "comprobar las posiciones abiertas. No es una señal de venta."
        )
        for row in rows:
            if not row["En cartera"]:
                row["Grupo"] = "Esperar"
                row["Qué revisar"] = "Verificar cartera antes de considerar una entrada"
                row["Entrada / stop orientativos"] = "Pendiente de verificar cartera"
    groups = list(GROWTH_CANDIDATE_GROUPS)
    grouped = {group: [row for row in rows if row["Grupo"] == group] for group in groups}
    recent_growth_reading = any(
        _numeric_score(row.get("Nota principal")) is not None
        and quote_freshness(
            row.get("Fecha"),
            reference_date=reference_date or pd.Timestamp.now(tz="Europe/Madrid").date(),
        ).fresh
        for row in rows
    )
    if not recent_growth_reading:
        st.warning(
            "Crecimiento y momentum no disponibles con datos recientes. Los grupos "
            "de entrada muestran N/D, no cero oportunidades. Las empresas pendientes "
            "siguen visibles en Esperar y en Mi cartera; no es una señal de venta."
        )
    if st.session_state.get("growth_action_group") not in groups:
        st.session_state["growth_action_group"] = next(
            (group for group in groups if grouped[group]), "Mi cartera"
        )
    st.markdown("### Qué merece revisión")
    active = st.radio(
        "Qué quieres revisar",
        groups,
        horizontal=True,
        format_func=lambda group: f"{group} · " + (
            "N/D" if not recent_growth_reading and group in {"Entradas fuertes", "Candidatas"}
            else str(len(grouped[group]))
        ),
        key="growth_action_group",
        label_visibility="collapsed",
    )
    st.caption(
        "Primero, Mi cartera: gestionar lo que ya tienes y revisar posibles ampliaciones. "
        "Después, Entradas fuertes: nuevas oportunidades con la señal más exigente de "
        "crecimiento y momentum; Candidatas: pasan el nivel inicial, pero no el fuerte. "
        "Esperar: precio, señal o datos pendientes. «Fuerte» no significa que la acción "
        "esté barata ni que debas comprarla: confirma precio, costes, peso y riesgo. "
        "La señal del motor sigue visible aunque la verificación empresarial esté pendiente."
    )
    visible_rows = []
    for row in grouped[active]:
        weight = row.get("Peso cartera %")
        holding = "No" if holdings_verified else "N/D"
        if row["En cartera"]:
            holding = (
                f"Sí · {float(weight):.1f}%"
                if weight is not None and isfinite(float(weight)) else "Sí · peso N/D"
            )
        visible_rows.append({
            "Ticker": row["Ticker"],
            "Empresa": row["Empresa"],
            "En cartera / peso": holding,
            "Señal de entrada": (
                row["Lectura principal"] if quote_freshness(row.get("Fecha"), reference_date=reference_date).fresh
                and (row["Datos completos"] or row["Verificación empresarial"] == "Pendiente")
                else "Pendiente de datos recientes"
            ),
            "Qué revisar": row["Qué revisar"],
            "Entrada / stop orientativos": row["Entrada / stop orientativos"],
            "Motivo": row["Motivo"],
            "Actualizado": row.get("Fecha") or "N/D",
        })
        if fundamental_info is not None:
            visible_rows[-1]["Verificación empresarial"] = row["Verificación empresarial"]
    selection: list[str] = []
    if visible_rows:
        selection = render_ticker_dataframe(
            pd.DataFrame(visible_rows),
            key="growth_action_table_" + {
                "Mi cartera": "portfolio", "Entradas fuertes": "strong",
                "Candidatas": "candidates", "Esperar": "waiting",
            }[active],
            height=min(460, 85 + 48 * len(visible_rows)),
            column_config={
                "Ticker": None,
                "Empresa": st.column_config.TextColumn(width="large"),
                "En cartera / peso": st.column_config.TextColumn(width="small"),
                "Señal de entrada": st.column_config.TextColumn(width="small"),
                "Verificación empresarial": st.column_config.TextColumn(width="small"),
                "Qué revisar": st.column_config.TextColumn(width="medium"),
                "Entrada / stop orientativos": st.column_config.TextColumn(width="medium"),
                "Motivo": st.column_config.TextColumn(width="large"),
                "Actualizado": st.column_config.TextColumn(width="small"),
            },
        )
        st.download_button(
            "Descargar esta lista",
            pd.DataFrame(visible_rows).to_csv(index=False).encode("utf-8-sig"),
            file_name="candidatas_crecimiento_momentum.csv",
            mime="text/csv",
            key="growth_action_download",
        )
    else:
        st.info(
            "No hay empresas en este grupo. Que no haya nuevas entradas no significa "
            "que debas vender lo que ya tienes. Revisa los otros filtros y los datos pendientes."
        )
    snapshot_dates = sorted({
        str(row["Fecha peso cartera"]) for row in rows if row.get("Fecha peso cartera")
    })
    if snapshot_dates:
        st.caption(
            "Pesos según la última fotografía guardada: " + ", ".join(snapshot_dates)
            + ". Base: activos cotizados analizables; no es sincronización con el bróker."
        )
    st.caption(
        "El último cierre es una referencia, no una orden ni una zona de compra validada. "
        "El stop es teórico: los gaps y el deslizamiento pueden aumentar la pérdida. "
        "Datos incompletos no se convierten en señales de compra o venta."
    )
    detail = st.toggle(
        "Ver análisis detallado y tamaño orientativo",
        value=False,
        key="growth_show_detail",
    )
    return [row["Ticker"] for row in grouped[active]], selection, detail


def _accounting_metric_currency(info: dict[str, object], metric: str) -> str:
    """Label money in its statement units, never its stock's quote currency."""
    periods = info.get("_metric_periods")
    metadata = periods.get(metric) if isinstance(periods, dict) else None
    components = metadata.get("components") if isinstance(metadata, dict) else None
    components = components if isinstance(components, (list, tuple)) else []
    units = {str(item.get("unit") or "").strip().upper()
             for item in components or [] if isinstance(item, dict) and item.get("unit")}
    if len(units) > 1:
        return ""
    unit = next(iter(units)) if units else str(info.get("financialCurrency") or "").strip().upper()
    return unit if len(unit) == 3 and unit.isalpha() else ""


def render_growth_momentum_page(
    prepared: dict[str, pd.DataFrame],
    raw_fundamentals: dict[str, dict[str, object]],
    reference_data: dict[str, pd.DataFrame],
    relative_results: dict[str, RelativeStrengthResult],
    risk_results: dict[str, RiskResult],
    fx_snapshot: FxSnapshot,
    journal: object,
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    username: str = "",
    *,
    comparative_summary: list[dict[str, object]] | None = None,
    portfolio_snapshot: pd.DataFrame | None = None,
    held_tickers: list[str] | tuple[str, ...] | None = None,
) -> None:
    """Muestra el enfoque principal sin modificar las notas comparativas."""

    is_ddriu = username.strip().lower() == "ddriu"
    render_page_intro(
        "ENFOQUE PRINCIPAL",
        "Crecimiento y momentum",
        "Crecimiento empresarial, fortaleza del precio y contexto de mercado. "
        "El análisis complementario de calidad, valoración, riesgo y tesis sigue disponible "
        "con sus propias notas. No se modifican las inversiones sin ticker.",
    )
    st.info(
        "Busca empresas que ya muestran crecimiento y fortaleza. Si no aparece una "
        "entrada válida, la aportación mensual queda disponible: no es obligatorio comprar."
    )
    st.caption(
        "El contexto cíclico/estacional requiere evidencia con fecha, horizonte y límites. "
        "No se presume una ventaja por el mes del año; sin evidencia permanece pendiente. "
        "Esperar una nueva entrada no es una orden de venta para posiciones existentes."
    )

    overview_area = st.container()
    if portfolio_snapshot is None:
        portfolio_snapshot = pd.DataFrame()
        if hasattr(journal, "list_portfolio_snapshot_positions"):
            try:
                portfolio_snapshot, _ = latest_portfolio_snapshot(
                    journal.list_portfolio_snapshot_positions()
                )
            except (JournalStorageError, ValueError, AttributeError):
                st.warning("No se pudo verificar la fotografía de cartera; los pesos quedan pendientes.")
    holdings_verified = True
    if held_tickers is None:
        try:
            held_tickers = _portfolio_tracking_tickers(journal, strict=True)
        except (JournalStorageError, ValueError, AttributeError):
            holdings_verified = False
            held_tickers = []
            st.warning("No se pudieron confirmar las posiciones abiertas. Contrasta la cartera antes de comprar.")
    private_held = list(dict.fromkeys(
        resolve_analysis_ticker(ticker) for ticker in held_tickers if str(ticker).strip()
    ))

    with st.expander("Listas y cobertura de datos", expanded=False):
        scan_scope = st.radio(
            "Listas que quieres revisar",
            ["Mi lista privada", "Mi lista privada y la del grupo"],
            horizontal=True,
            key="growth_favorite_scope",
            help="La lista del grupo puede contener ideas compartidas por los cuatro usuarios.",
        )
        included_group = (
            group_favorites
            if scan_scope == "Mi lista privada y la del grupo"
            else pd.DataFrame()
        )
        favorite_universe, _ = build_favorite_catalog(
            private_favorites,
            included_group,
        )
        favorite_universe = list(
            dict.fromkeys(resolve_analysis_ticker(ticker) for ticker in favorite_universe)
        )
        loaded_favorites = [ticker for ticker in favorite_universe if ticker in prepared]
        complete_fundamentals = [
            ticker
            for ticker in loaded_favorites
            if growth_fundamental_status(raw_fundamentals.get(ticker)) == "complete"
        ]
        partial_fundamentals = [
            ticker
            for ticker in loaded_favorites
            if growth_fundamental_status(raw_fundamentals.get(ticker))
            in {"partial", "error"}
        ]
        scan_cols = st.columns(4)
        scan_cols[0].metric("Favoritas en la lista", len(favorite_universe))
        scan_cols[1].metric("Precio y momentum cargados", len(loaded_favorites))
        scan_cols[2].metric("Análisis empresarial completo", len(complete_fundamentals))
        scan_cols[3].metric("Datos parciales o con error", len(partial_fundamentals))
        completed_scan = st.session_state.pop("_growth_scan_completed", {}) or {}
        if isinstance(completed_scan, int):
            completed_scan = {"requested": completed_scan, "complete": completed_scan}
        if completed_scan:
            reviewed_count = int(completed_scan.get("requested", 0) or 0)
            complete_count = int(completed_scan.get("complete", 0) or 0)
            partial_count = int(completed_scan.get("partial", 0) or 0)
            error_count = int(completed_scan.get("error", 0) or 0)
            st.success(
                f"Bloque revisado: {reviewed_count} empresas; {complete_count} con datos "
                f"empresariales suficientes, {partial_count} parciales y {error_count} con error. "
                "El radar conserva los bloques anteriores."
            )
        if favorite_universe:
            remaining_count = sum(
                ticker not in prepared
                or growth_fundamental_status(raw_fundamentals.get(ticker)) != "complete"
                for ticker in favorite_universe
            )
            if remaining_count:
                st.caption(
                    f"{remaining_count} empresas no reúnen todavía precio o fundamentales "
                    "completos. Ya se han intentado automáticamente; permanecen visibles como "
                    "datos parciales y se volverán a comprobar en la próxima revisión diaria."
                )
        else:
            st.warning(
                "Esta lista todavía no tiene favoritas. Añádelas en Favoritos o utiliza "
                "las empresas cargadas manualmente en la barra lateral."
            )

    with st.expander("Capital y riesgo (opcional)", expanded=False):
        with st.container():
            st.markdown("**Capital para el cálculo orientativo**")
            capital_a, capital_b, capital_c, capital_d = st.columns(4)
            liquid_capital = capital_a.number_input(
                "Cartera líquida aproximada (€)",
                min_value=100.0,
                value=4_400.0 if is_ddriu else 10_000.0,
                step=500.0,
                help="No incluye Sego ni Civislend si no puedes disponer de ese dinero rápidamente.",
                key="growth_liquid_capital",
            )
            monthly_investable = capital_b.number_input(
                "Dinero mensual total para invertir (€)",
                min_value=0.0,
                value=1_000.0,
                step=50.0,
                help=(
                    "Incluye las aportaciones a Civislend, facturas, acciones tradicionales "
                    "y la estrategia escalonada."
                ),
                key="growth_monthly_investable",
            )
            current_strategy_value = capital_c.number_input(
                "Ya invertido con esta estrategia (€)",
                min_value=0.0,
                value=640.0 if is_ddriu else 0.0,
                step=100.0,
                help="Sirve para no superar el techo reservado al bloque dinámico.",
                key="growth_current_strategy_value",
            )
            current_open_risk = capital_d.number_input(
                "Riesgo ya abierto (€)",
                min_value=0.0,
                value=0.0,
                step=10.0,
                help="Suma de las pérdidas previstas hasta la invalidación de las posiciones dinámicas abiertas.",
                key="growth_current_open_risk",
            )

        with st.container():
            st.markdown("**Límites de la estrategia**")
            limits_a, limits_b, limits_c = st.columns(3)
            monthly_allocation = limits_a.slider(
                "% mensual para esta estrategia",
                5.0,
                50.0,
                20.0,
                1.0,
                format="%.0f%%",
                key="growth_monthly_allocation",
            )
            strategy_cap = limits_b.slider(
                "Techo sobre cartera líquida",
                5.0,
                40.0,
                15.0,
                1.0,
                format="%.0f%%",
                key="growth_strategy_cap",
            )
            normal_risk = limits_c.slider(
                "Riesgo normal por entrada",
                0.10,
                1.50,
                0.50,
                0.05,
                format="%.2f%%",
                key="growth_normal_risk",
            )

            max_open_risk = 2.0
            max_sector = 20.0
            watch_score = 65
            candidate_score = 75
            strong_score = 82
            minimum_turnover_millions = 5.0
            commission_per_order = 1.0
            show_growth_advanced = st.checkbox(
                "Mostrar ajustes avanzados",
                value=False,
                key="growth_show_advanced",
            )
            if show_growth_advanced:
                advanced_a, advanced_b = st.columns(2)
                max_open_risk = advanced_a.slider(
                    "Riesgo máximo simultáneo",
                    0.50,
                    5.0,
                    2.0,
                    0.25,
                    format="%.2f%%",
                    key="growth_max_open_risk",
                )
                max_sector = advanced_b.slider(
                    "Máximo del bloque dinámico en un sector",
                    5.0,
                    40.0,
                    20.0,
                    1.0,
                    format="%.0f%%",
                    key="growth_max_sector",
                )
                score_a, score_b, score_c = st.columns(3)
                watch_score = score_a.slider(
                    "Vigilancia desde", 50, 75, 65, key="growth_watch_score"
                )
                candidate_score = score_b.slider(
                    "Entrada candidata", 60, 90, 75, key="growth_candidate_score"
                )
                strong_score = score_c.slider(
                    "Entrada fuerte", 70, 95, 82, key="growth_strong_score"
                )
                execution_a, execution_b = st.columns(2)
                minimum_turnover_millions = execution_a.number_input(
                    "Liquidez diaria preferida (millones €)",
                    min_value=0.0,
                    value=5.0,
                    step=1.0,
                    key="growth_min_turnover_millions",
                )
                commission_per_order = execution_b.number_input(
                    "Comisión por compra o venta (€)",
                    min_value=0.0,
                    value=1.0,
                    step=0.25,
                    key="growth_commission_per_order",
                )

        config = GrowthMomentumConfig(
            monthly_allocation_pct=float(monthly_allocation),
            strategy_cap_pct=float(strategy_cap),
            normal_risk_pct=float(normal_risk),
            max_open_risk_pct=float(max_open_risk),
            max_sector_pct=float(max_sector),
            min_turnover_eur=float(minimum_turnover_millions) * 1_000_000.0,
            watch_score=int(watch_score),
            candidate_score=int(candidate_score),
            strong_score=int(strong_score),
            commission_per_order_eur=float(commission_per_order),
        )
        try:
            config.validate()
        except ValueError as exc:
            st.error(f"Configuración dinámica inválida: {exc}")
            return

        monthly_budget = float(monthly_investable) * config.monthly_allocation_pct / 100
        strategy_limit = float(liquid_capital) * config.strategy_cap_pct / 100
        remaining_limit = max(strategy_limit - float(current_strategy_value), 0.0)
        summary_cols = st.columns(4)
        summary_cols[0].metric(
            "Reserva mensual dinámica",
            f"{monthly_budget:,.2f} €",
            help="Puede acumularse si este mes no aparece una entrada válida.",
        )
        summary_cols[1].metric(
            "Espacio hasta el techo",
            f"{remaining_limit:,.2f} €",
            help=f"Techo configurado: {strategy_limit:,.2f} €.",
        )
        summary_cols[2].metric(
            "Pérdida normal máxima",
            f"{float(liquid_capital) * config.normal_risk_pct / 100:,.2f} €",
            help="Los sectores de mayor incertidumbre utilizan una cifra inferior.",
        )
        maximum_open_risk_eur = float(liquid_capital) * config.max_open_risk_pct / 100
        summary_cols[3].metric(
            "Riesgo abierto disponible",
            f"{max(maximum_open_risk_eur - float(current_open_risk), 0.0):,.2f} €",
            help="Suma de las pérdidas previstas si se activaran todos los niveles de invalidación.",
        )
        st.caption(
            "La estimación del capital a diciembre, 1, 2, 3, 4 y 10 años está ahora "
            "separada del radar."
        )
        st.button(
            "Abrir proyección de capital",
            icon=":material/monitoring:",
            width="stretch",
            key="growth_open_capital_projection",
            on_click=_open_capital_projection,
        )

    candidate_universe = list(dict.fromkeys([*favorite_universe, *private_held]))
    if not favorite_universe:
        candidate_universe = list(dict.fromkeys([*prepared, *private_held]))
    radar_prepared = {
        ticker: frame for ticker, frame in prepared.items() if ticker in candidate_universe
    }
    results: dict[str, GrowthMomentumResult] = {}
    calculation_errors: dict[str, str] = {}
    for ticker, frame in radar_prepared.items():
        try:
            results[ticker] = evaluate_growth_momentum(
                ticker=ticker,
                frame=frame,
                info=raw_fundamentals.get(ticker, {}),
                relative=relative_results.get(ticker),
                risk=risk_results.get(ticker),
                broad_market=reference_data.get(benchmark_for_ticker(ticker)),
                config=config,
            )
        except (ValueError, KeyError, TypeError, IndexError) as exc:
            calculation_errors[ticker] = str(exc) or "Análisis pendiente de datos."

    company_names = _analysis_company_names(
        raw_fundamentals, private_favorites, included_group, portfolio_snapshot,
    )
    table_comparisons = [dict(row) for row in comparative_summary or []]
    for ticker, issue in calculation_errors.items():
        table_comparisons.append({"Ticker": ticker, "Incidencia principal": issue})
    with overview_area:
        visible_tickers, selected_rows, show_detail = render_growth_candidate_overview(
            results,
            held_tickers=private_held,
            portfolio_snapshot=portfolio_snapshot,
            names=company_names,
            currencies={ticker: str(info.get("currency") or "")
                        for ticker, info in raw_fundamentals.items()},
            prepared=prepared,
            universe=candidate_universe,
            comparison_rows=table_comparisons,
            holdings_verified=holdings_verified,
            fundamental_info=raw_fundamentals,
        )
    if not show_detail:
        return
    ordered_tickers = [ticker for ticker in visible_tickers if ticker in results]
    if not ordered_tickers:
        st.info("Este grupo no tiene todavía un análisis completo para abrir. Completa sus datos primero.")
        return
    selection_marker = (tuple(visible_tickers), tuple(selected_rows))
    if (selected_rows and selected_rows[0] in ordered_tickers
            and st.session_state.get("_growth_detail_selection") != selection_marker):
        st.session_state["growth_selected_ticker"] = selected_rows[0]
    st.session_state["_growth_detail_selection"] = selection_marker

    quick_tickers = [
        ticker
        for ticker in ordered_tickers
        if growth_fundamental_status(raw_fundamentals.get(ticker)) != "complete"
    ]
    if quick_tickers:
        deep_batch = next_growth_analysis_batch(
            quick_tickers,
            set(prepared),
            raw_fundamentals,
            limit=25,
        )
        with st.expander(f"Datos parciales · {len(quick_tickers)} empresas"):
            st.info(
                "Tienen precio y momentum, pero aún no reúnen al menos dos métricas "
                "empresariales útiles. Se mantienen visibles, aunque no se presentan "
                "como entradas completas."
            )
            if deep_batch and st.button(
                f"Reintentar ahora las primeras {len(deep_batch)}",
                width="stretch",
                icon=":material/fact_check:",
                key="growth_complete_fundamentals",
            ):
                st.session_state["_growth_scan_tickers"] = deep_batch
                st.rerun()
    if st.session_state.get("growth_selected_ticker") not in ordered_tickers:
        st.session_state.pop("growth_selected_ticker", None)
    selected = st.selectbox(
        "Empresa para preparar el plan",
        ordered_tickers,
        format_func=lambda ticker: (
            f"{company_names[ticker]} · {ticker}"
            if company_names.get(ticker, ticker) != ticker else ticker
        ),
        key="growth_selected_ticker",
    )
    automatic_result = results[selected]
    sector_options = ["automatic", *SECTOR_PROFILES]
    sector_choice = st.selectbox(
        "Perfil sectorial aplicado",
        sector_options,
        index=0,
        format_func=lambda value: (
            f"Automático · {automatic_result.sector_label}"
            if value == "automatic"
            else SECTOR_PROFILES[value].label
        ),
        help="Corrígelo si el proveedor clasifica mal una empresa híbrida.",
        key=f"growth_sector_override_{selected}",
    )
    selected_result = automatic_result
    if sector_choice != "automatic":
        selected_result = evaluate_growth_momentum(
            ticker=selected,
            frame=prepared[selected],
            info=raw_fundamentals.get(selected, {}),
            relative=relative_results.get(selected),
            risk=risk_results.get(selected),
            broad_market=reference_data.get(benchmark_for_ticker(selected)),
            config=config,
            sector_override=sector_choice,
        )

    selected_readings = build_growth_candidate_rows(
        {selected: selected_result},
        held_tickers=private_held,
        portfolio_snapshot=portfolio_snapshot,
        prepared={selected: prepared[selected]},
        comparison_rows=table_comparisons,
        reference_date=pd.Timestamp.now(tz="Europe/Madrid").date(),
        fundamental_info=raw_fundamentals,
    )
    selected_reading = next(row for row in selected_readings if row["Ticker"] == selected)
    review_ready = selected_reading["Precio referencia"] is not None and holdings_verified

    score_cols = st.columns(5)
    score_cols[0].metric("Lectura dinámica", f"{selected_result.score}/100", selected_result.label)
    score_cols[1].metric(
        "Crecimiento",
        f"{selected_result.growth_score}/100"
        if selected_result.growth_score is not None
        else "N/D",
    )
    score_cols[2].metric("Momentum", f"{selected_result.momentum_score}/100")
    score_cols[3].metric("Mercado y riesgo", f"{selected_result.context_score}/100")
    score_cols[4].metric("Datos disponibles", f"{selected_result.confidence_pct}%")
    message = (
        f"**{selected_result.label}.** La nota total es {selected_result.score}/100. "
        "Antes de utilizar dinero real deben completarse las comprobaciones sectoriales."
    )
    if not selected_reading["Datos completos"] or not holdings_verified:
        st.warning(
            "Lectura calculada, no una entrada vigente: "
            + (str(selected_reading["Motivo"]) if holdings_verified else "cartera sin verificar")
            + ". Actualiza o verifica los datos antes de preparar una compra."
        )
        for reason in selected_reading["Motivos de verificación"]:
            st.caption(str(reason))
    elif review_ready:
        st.success(message)
    elif selected_result.label in {"Vigilancia activa", "Esperar mejor precio"}:
        st.info(message)
    else:
        st.warning(message)

    comparison_row = next(
        (
            row
            for row in comparative_summary or []
            if str(row.get("Ticker") or "").strip().upper() == selected
        ),
        {},
    )
    previous_policy = comparison_row.get("Política de análisis", {})
    selected_policy = build_policy_snapshot(
        comparison_row or {
            "Ticker": selected,
            "Fecha": selected_result.as_of,
            "Cierre": selected_result.price,
            "Moneda": raw_fundamentals.get(selected, {}).get("currency"),
            "Fuente": "Yahoo Finance / yfinance · cierre diario",
        },
        growth_result=selected_result,
        fundamental_info=raw_fundamentals.get(selected, {}),
        fundamental_filter=evaluate_fundamental_filter(
            raw_fundamentals.get(selected, {}), selected
        ),
        position_context=(
            previous_policy.get("position", {})
            if isinstance(previous_policy, dict)
            else {}
        ),
        held=selected in private_held,
        config={
            "growth": asdict(config),
            "technical": (
                previous_policy.get("config", {}).get("technical")
                if isinstance(previous_policy, dict)
                else None
            ),
        },
    )
    with st.expander("Contraste complementario y gestión de la posición"):
        def comparative_score(key: str, fallback: str) -> str:
            value = comparison_row.get(key, comparison_row.get(fallback))
            try:
                numeric = float(value)
            except (TypeError, ValueError):
                return "N/D"
            return f"{numeric:.0f}/100" if isfinite(numeric) else "N/D"

        comparison_cols = st.columns(3)
        comparison_cols[0].metric(
            "Calidad comparativa",
            comparative_score("Calidad comparativa", "Calidad empresa"),
        )
        comparison_cols[1].metric(
            "Valoración comparativa",
            comparative_score("Valoración comparativa", "Valoración"),
        )
        comparison_cols[2].metric(
            "Riesgo comparativo",
            comparative_score("Riesgo comparativo", "Riesgo controlado"),
        )
        st.caption(
            f"Principal: datos de precio hasta {selected_result.as_of.date()} · "
            f"cobertura {selected_result.confidence_pct}% (no probabilidad de ganar). "
            f"Complementario: {comparison_row.get('Fecha') or 'fecha no disponible'}. "
            "N/D significa que no hay una evaluación comparable disponible."
        )
        for issue_key in ("Incidencia principal", "Incidencia comparativa"):
            if comparison_row.get(issue_key):
                st.warning(f"{issue_key}: {comparison_row[issue_key]}")
        st.write(
            "Gestión de una posición existente: "
            + str(comparison_row.get("Gestión posición") or "Revisar estrategia y tesis guardadas")
        )
        st.caption(
            f"Estrategia: {comparison_row.get('Estrategia posición') or 'No documentada'} · "
            f"horizonte: {comparison_row.get('Horizonte posición') or 'No documentado'}. "
            "Una entrada pendiente no invalida por sí sola la tesis."
        )
        if comparison_row.get("Diferencia enfoques"):
            st.write(str(comparison_row["Diferencia enfoques"]))
        for label, key in (
            ("Contexto cíclico", "Contexto cíclico"),
            ("Contexto estacional", "Contexto estacional"),
        ):
            st.caption(f"{label}: {comparison_row.get(key) or 'sin evidencia validada'}.")

    selected_info = raw_fundamentals.get(selected, {})
    selected_data_status = growth_fundamental_status(selected_info)
    with st.expander(
        "Datos empresariales utilizados",
        expanded=selected_data_status != "complete",
    ):
        metric_specs = (
            ("Crecimiento de ingresos", "revenueGrowth", "percent"),
            ("Crecimiento del beneficio", "earningsGrowth", "percent"),
            ("Margen operativo", "operatingMargins", "percent"),
            ("Rentabilidad sobre recursos propios", "returnOnEquity", "percent"),
            ("Flujo de caja libre", "freeCashflow", "money"),
        )
        company_metric_rows: list[dict[str, str]] = []
        for metric_label, metric_key, metric_kind in metric_specs:
            raw_value = selected_info.get(metric_key)
            try:
                numeric_value = float(raw_value)
            except (TypeError, ValueError):
                numeric_value = float("nan")
            if pd.isna(numeric_value):
                display_value = "N/D"
            elif metric_kind == "percent":
                display_value = f"{numeric_value * 100:+.1f}%"
            else:
                accounting_currency = _accounting_metric_currency(selected_info, metric_key)
                display_value = f"{numeric_value:,.0f} {accounting_currency or '· moneda contable no verificada'}"
            company_metric_rows.append(
                {"Dato": metric_label, "Valor disponible": display_value}
            )
        st.dataframe(
            pd.DataFrame(company_metric_rows),
            hide_index=True,
            width="stretch",
        )
        providers = [
            str(provider)
            for provider in selected_info.get("_providers", [])
            if provider
        ]
        period_end = str(selected_info.get("_official_period_end") or "").strip()
        source_text = ", ".join(providers) if providers else "fuente gratuita sin confirmar"
        period_text = f" · cierre contable {period_end}" if period_end else ""
        st.caption(f"Fuentes: {source_text}{period_text}.")
        if selected_data_status != "complete":
            st.warning(
                "La fuente gratuita no ha entregado todavía al menos dos métricas "
                "empresariales. El precio y el momentum sí se calculan, pero esta "
                "empresa no puede convertirse en entrada fuerte con esos datos incompletos."
            )
            if st.button(
                f"Reintentar sólo {selected}",
                icon=":material/refresh:",
                width="stretch",
                key=f"growth_retry_selected_{selected}",
            ):
                st.session_state["_growth_scan_tickers"] = [selected]
                st.rerun()

    factor_a, factor_b = st.columns(2)
    with factor_a:
        st.markdown("**Lo que apoya la hipótesis**")
        if selected_result.positive_factors:
            for factor in selected_result.positive_factors:
                st.markdown(f"- {friendly_factor(factor)}")
        else:
            st.caption("No hay suficientes factores favorables cuantificados.")
    with factor_b:
        st.markdown("**Lo que puede hacerla fallar**")
        if selected_result.risk_factors:
            for factor in selected_result.risk_factors:
                st.markdown(f"- {friendly_factor(factor)}")
        else:
            st.caption("No aparecen alertas cuantificadas importantes.")

    plan = None
    entry_price = float(selected_result.price)
    if not review_ready:
        st.info(
            str(selected_reading["Qué revisar"])
            + ". No se propone tamaño de entrada mientras esta revisión esté pendiente. "
            "La lectura de entrada no decide por sí sola vender una posición existente."
        )

    else:
        st.markdown("### Tamaño orientativo de la entrada")
        quote_currency = str(
            raw_fundamentals.get(selected, {}).get("currency") or ""
        ).strip()
        plan_inputs_a, plan_inputs_b, plan_inputs_c = st.columns(3)
        entry_price = plan_inputs_a.number_input(
            (
                f"Precio que estás considerando ({quote_currency})"
                if quote_currency
                else "Precio que estás considerando"
            ),
            min_value=0.01,
            value=float(selected_result.price),
            step=0.01,
            key=f"growth_entry_price_{selected}",
        )
        manual_stop = plan_inputs_b.number_input(
            "Distancia hasta la invalidación",
            min_value=1.0,
            max_value=40.0,
            value=float(selected_result.atr_stop_pct),
            step=0.5,
            format="%.1f",
            help="La propuesta usa ATR y el perfil sectorial. Puedes sustituirla por un soporte razonado.",
            key=f"growth_stop_{selected}_{selected_result.sector_key}",
        )
        current_sector_value = plan_inputs_c.number_input(
            "Ya invertido en el mismo sector o tema (€)",
            min_value=0.0,
            value=0.0,
            step=100.0,
            help=(
                "Incluye empresas diferentes que dependan de la misma narrativa, como nuclear y uranio. "
                "El límite sectorial se calcula dentro del bloque dinámico."
            ),
            key=f"growth_sector_value_{selected_result.sector_key}",
        )
        try:
            entry_price_eur = quote_price_to_eur(
                float(entry_price),
                quote_currency,
                fx_snapshot.rates_per_eur,
            )
        except ValueError as exc:
            st.error(
                "No se puede calcular una cantidad fiable sin convertir la cotización "
                f"a euros: {exc}"
            )
            st.caption(
                "Completa primero el análisis empresarial para obtener la moneda o espera "
                "a que el Banco Central Europeo publique un tipo compatible."
            )
            return
        if quote_currency.upper() != "EUR":
            st.caption(
                f"Conversión aplicada: una acción a {float(entry_price):,.2f} {quote_currency} "
                f"equivale aproximadamente a {entry_price_eur:,.2f} € por unidad."
            )
        try:
            plan = calculate_growth_position_plan(
                result=selected_result,
                config=config,
                liquid_capital=float(liquid_capital),
                monthly_investable=float(monthly_investable),
                current_strategy_value=float(current_strategy_value),
                current_sector_value=float(current_sector_value),
                current_open_risk=float(current_open_risk),
                entry_price=float(entry_price),
                entry_price_eur=entry_price_eur,
                manual_stop_pct=float(manual_stop),
            )
        except ValueError as exc:
            st.error(str(exc))
            return
    
        plan_cols = st.columns(4)
        plan_cols[0].metric(
            "Entrada máxima este mes",
            f"{plan.suggested_position_value:,.2f} €",
            help="Es el menor límite entre presupuesto mensual, riesgo, tamaño sectorial y techo de estrategia.",
        )
        plan_cols[1].metric("Cantidad aproximada", f"{plan.quantity:,.4f}")
        plan_cols[2].metric(
            "Invalidación orientativa",
            f"{plan.stop_price:,.2f} {quote_currency}",
            f"-{plan.stop_distance_pct:.1f}%",
        )
        plan_cols[3].metric(
            "Pérdida si se ejecutara allí",
            f"{plan.loss_at_stop:,.2f} €",
            help="Puede ser mayor durante un gap o si el activo tiene poca liquidez.",
        )
        st.caption(
            f"Referencia 2R: {plan.reference_target_2r:,.2f} {quote_currency} · Comisión de ida y vuelta: "
            f"{plan.round_trip_commission:,.2f} € ({plan.commission_drag_pct:.2f}% de la entrada) · "
            f"Riesgo sectorial utilizado: {selected_result.suggested_risk_pct:.3f}% de la cartera líquida · "
            f"Capacidad restante del sector/tema: {plan.remaining_sector_capacity:,.2f} €."
        )
        if plan.suggested_position_value <= 0:
            st.error("El bloque dinámico ya ha alcanzado su techo; no queda capacidad configurada.")
        elif selected_result.label not in {"Entrada fuerte", "Entrada candidata"}:
            st.warning(
                "El cálculo de tamaño no convierte la señal en compra. Con la lectura actual, "
                "la aplicación reservaría el dinero y esperaría confirmación."
            )

    profile = SECTOR_PROFILES[selected_result.sector_key]
    with st.expander(f"Validación obligatoria · {profile.label}", expanded=True):
        st.write(profile.description)
        st.caption(
            f"Tamaño máximo individual: {selected_result.max_position_pct:.1f}% de la cartera líquida · "
            f"Máximo por sector/tema: {config.max_sector_pct:.1f}% del bloque dinámico · "
            f"Riesgo simultáneo total: {config.max_open_risk_pct:.2f}%."
        )
        for check in selected_result.manual_checks:
            st.checkbox(
                check,
                value=False,
                key=f"growth_check_{selected}_{selected_result.sector_key}_{abs(hash(check))}",
            )
        st.caption(
            "Estas casillas son una lista de preparación. La aplicación no afirma que "
            "una comprobación esté resuelta sólo porque la marques."
        )

    with st.expander("Guardar esta evaluación para medir si funcionó"):
        note = st.text_area(
            "Hipótesis o nota personal",
            placeholder="Ejemplo: crecimiento de contratos; invalidar si recorta guía o pierde soporte",
            max_chars=1_000,
            key=f"growth_note_{selected}",
        )
        if st.button(
            "Guardar evaluación dinámica",
            type="primary",
            key=f"growth_save_{selected}",
        ):
            plan_description = (
                f"entrada orientativa máxima {plan.suggested_position_value:.2f} €."
                if plan is not None else "observación sin plan de entrada vigente."
            )
            explanation = (
                "Estrategia Crecimiento y momentum. "
                f"Total {selected_result.score}/100; crecimiento "
                f"{selected_result.growth_score if selected_result.growth_score is not None else 'N/D'}; "
                f"momentum {selected_result.momentum_score}; contexto {selected_result.context_score}; "
                f"lectura {selected_result.label}; perfil {selected_result.sector_label}; "
                + plan_description
            )
            try:
                journal.add_analysis_snapshot(
                    ticker=selected,
                    analyzed_at=selected_result.as_of,
                    price=float(entry_price),
                    opportunity_score=selected_result.score,
                    confidence_pct=selected_result.confidence_pct,
                    company_score=selected_result.growth_score,
                    entry_score=selected_result.momentum_score,
                    valuation_score=None,
                    relative_score=(
                        relative_results[selected].score
                        if selected in relative_results
                        else None
                    ),
                    risk_score=selected_result.context_score,
                    opportunity_label=f"Dinámica · {selected_result.label}",
                    entry_label=selected_result.label,
                    position_label="Plan mensual" if plan is not None else "Sin plan de entrada",
                    horizon_days=126,
                    sector=selected_result.sector_label,
                    explanation=explanation,
                    note=_analysis_snapshot_note(note, selected_policy, PRIMARY_STRATEGY_ID),
                )
            except (JournalStorageError, ValueError) as exc:
                st.error(str(exc))
            else:
                st.success(
                    "Evaluación guardada. Podrás contrastarla después con el precio real."
                )


def _comparison_groups(
    prepared: dict[str, pd.DataFrame],
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
    fundamental_results: dict[str, FundamentalResult],
) -> dict[str, list[str]]:
    groups: dict[str, set[str]] = {"Todas las cargadas": set(prepared)}
    for ticker, result in fundamental_results.items():
        if ticker in prepared and result.sector:
            groups.setdefault(f"Sector · {result.sector}", set()).add(ticker)
    for favorites in (private_favorites, group_favorites):
        if favorites.empty:
            continue
        for favorite in favorites.itertuples(index=False):
            ticker = str(favorite.ticker).strip().upper()
            if ticker not in prepared:
                continue
            for tag in favorite_tags_from_value(getattr(favorite, "tags", "")):
                groups.setdefault(f"Etiqueta · {tag}", set()).add(ticker)
    return {
        name: sorted(tickers)
        for name, tickers in groups.items()
        if len(tickers) >= 2
    }


def render_sector_comparison(
    prepared: dict[str, pd.DataFrame],
    fundamental_results: dict[str, FundamentalResult],
    valuation_results: dict[str, ValuationResult],
    risk_results: dict[str, RiskResult],
    private_favorites: pd.DataFrame,
    group_favorites: pd.DataFrame,
) -> None:
    st.subheader("Comparador sectorial")
    st.write(
        "Compara empresas semejantes sin confundir sus precios nominales. Todas parten "
        "de 100 y la nota de liderazgo sólo indica quién ha destacado dentro del grupo elegido."
    )
    if len(prepared) < 2:
        st.info(
            "En «Analizar», selecciona al menos dos favoritas en «Actualizar datos» "
            "para utilizar el comparador."
        )
        return

    groups = _comparison_groups(
        prepared,
        private_favorites,
        group_favorites,
        fundamental_results,
    )
    seeded_tickers = [
        ticker
        for ticker in st.session_state.pop("_comparison_seed_tickers", [])
        if ticker in prepared
    ][:10]
    if len(seeded_tickers) >= 2 and "Todas las cargadas" in groups:
        st.session_state["comparison_group"] = "Todas las cargadas"
        st.session_state["comparison_tickers_Todas las cargadas"] = seeded_tickers
    group_name = st.selectbox(
        "Sector o grupo",
        options=list(groups),
        key="comparison_group",
        help=(
            "Los sectores proceden de los datos empresariales y las etiquetas son las "
            "categorías que habéis guardado en favoritos."
        ),
    )
    available = groups[group_name]
    selection_key = f"comparison_tickers_{group_name}"
    previous_selection = st.session_state.get(selection_key, [])
    valid_previous = [ticker for ticker in previous_selection if ticker in available]
    default_selection = valid_previous or available[: min(5, len(available))]
    selected_tickers = st.multiselect(
        "Empresas que quieres comparar",
        options=available,
        default=default_selection,
        max_selections=10,
        key=selection_key,
    )
    horizon = st.segmented_control(
        "Horizonte",
        options=list(HORIZON_SESSIONS),
        default="6 meses",
        key="comparison_horizon",
    )
    if len(selected_tickers) < 2:
        st.info("Elige entre 2 y 10 empresas.")
        return

    try:
        comparison = compare_sector(
            prepared,
            selected_tickers,
            horizon_label=str(horizon or "6 meses"),
        )
    except ValueError as exc:
        st.warning(str(exc))
        return

    st.plotly_chart(
        normalized_comparison_chart(
            comparison.normalized_prices,
            title=f"Evolución comparable · {comparison.horizon_label}",
        ),
        width="stretch",
        config=PLOTLY_CONFIG,
    )
    st.caption(
        "100 es el punto de partida común. Un valor de 118 significa una subida del "
        "18% desde ese comienzo; no significa que la acción cueste 118."
    )

    metrics = comparison.metrics.copy()
    metrics["company_score"] = [
        fundamental_results.get(ticker).score
        if fundamental_results.get(ticker)
        else None
        for ticker in metrics.index
    ]
    metrics["valuation_score"] = [
        valuation_results.get(ticker).score
        if valuation_results.get(ticker)
        else None
        for ticker in metrics.index
    ]
    metrics["risk_score"] = [
        risk_results.get(ticker).score if risk_results.get(ticker) else None
        for ticker in metrics.index
    ]
    leader = str(metrics.index[0])
    leader_score = metrics.iloc[0]["leadership_score"]
    st.success(
        f"**Líder bursátil del grupo: {leader} ({leader_score:.0f}/100).** "
        "Ha combinado mejor comportamiento relativo y control de caídas entre las "
        "seleccionadas; no implica que esté barata ni que vaya a seguir liderando."
    )

    visible_metrics = metrics.reset_index().rename(
        columns={
            "ticker": "Ticker",
            "leadership_score": "Liderazgo",
            "horizon_return_pct": f"Rentabilidad {comparison.horizon_label}",
            "return_1m_pct": "1 mes",
            "return_3m_pct": "3 meses",
            "return_6m_pct": "6 meses",
            "return_1y_pct": "1 año",
            "annualized_volatility_pct": "Volatilidad",
            "max_drawdown_pct": "Peor caída",
            "distance_high_pct": "Desde máximo anual",
            "company_score": "Empresa",
            "valuation_score": "Valoración",
            "risk_score": "Riesgo controlado",
        }
    )
    st.caption("Pulsa una fila para abrir el análisis completo de la empresa.")
    render_ticker_dataframe(
        visible_metrics.loc[
            :,
            [
                "Ticker",
                "Liderazgo",
                f"Rentabilidad {comparison.horizon_label}",
                "1 mes",
                "3 meses",
                "6 meses",
                "1 año",
                "Volatilidad",
                "Peor caída",
                "Desde máximo anual",
                "Empresa",
                "Valoración",
                "Riesgo controlado",
            ],
        ],
        key="sector_comparison_companies",
        column_config={
            "Liderazgo": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            "Empresa": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            "Valoración": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            "Riesgo controlado": st.column_config.ProgressColumn(
                min_value=0, max_value=100, format="%d"
            ),
            **{
                column: st.column_config.NumberColumn(format="%+.1f%%")
                for column in [
                    f"Rentabilidad {comparison.horizon_label}",
                    "1 mes",
                    "3 meses",
                    "6 meses",
                    "1 año",
                    "Peor caída",
                    "Desde máximo anual",
                ]
            },
            "Volatilidad": st.column_config.NumberColumn(format="%.1f%%"),
        },
    )

    chart_col, explanation_col = st.columns([3, 2])
    with chart_col:
        st.plotly_chart(
            risk_return_chart(
                comparison.metrics,
                horizon_label=comparison.horizon_label,
            ),
            width="stretch",
            config=PLOTLY_CONFIG,
        )
    with explanation_col:
        st.markdown("#### Cómo interpretarlo")
        st.markdown(
            """
            - **Arriba e izquierda:** mejor rentabilidad con movimientos más contenidos.
            - **Arriba e derecha:** más rentabilidad, pero también más variación y riesgo.
            - **Abajo:** ha perdido terreno durante el periodo elegido.
            - **Liderazgo:** combina 3, 6 y 12 meses con la caída máxima anual.

            Calidad, valoración y riesgo permanecen separados para que una subida reciente
            no convierta automáticamente una empresa cara o débil en una buena candidata.
            """
        )

    with st.expander("Ver si estas empresas se mueven casi igual"):
        st.plotly_chart(
            correlation_heatmap(comparison.correlations),
            width="stretch",
            config=PLOTLY_CONFIG,
        )
        st.caption(
            "Cerca de 1 significa movimientos diarios muy parecidos; cerca de 0, poca "
            "relación. La correlación histórica puede cambiar y no garantiza diversificación."
        )


def render_saved_analysis_history(
    journal: object,
    prepared: dict[str, pd.DataFrame] | None = None,
) -> None:
    st.subheader("Historial de análisis guardados")
    st.write(
        "Comprueba cómo han cambiado el precio y las notas desde cada revisión. "
        "Al abrir el detalle de una empresa se guarda como máximo una fotografía "
        "automática por día y combinación de notas. También puedes añadir notas manuales. "
        "Es un seguimiento de decisiones, no un registro de operaciones."
    )
    try:
        snapshots = journal.list_analysis_snapshots()
    except JournalStorageError as exc:
        st.error(str(exc))
        st.info(
            "Si es la primera vez que utilizas esta función, aplica la versión actual "
            "de supabase/schema.sql."
        )
        return
    if snapshots.empty:
        st.info(
            "Todavía no hay análisis guardados. Abre el detalle de una empresa: "
            "la primera revisión del día se registrará automáticamente."
        )
        return

    method_labels = {
        PRIMARY_STRATEGY_ID: "Principal · crecimiento y momentum",
        COMPARATIVE_STRATEGY_ID: "Complementario · calidad, valoración y riesgo",
    }
    method_frames = {
        method: _analysis_history_method_rows(snapshots, method)
        for method in method_labels
    }
    available_methods = [method for method, frame in method_frames.items() if not frame.empty]
    if not available_methods:
        st.info("No hay fotografías con una metodología identificable.")
        return
    if st.session_state.get("saved_history_method") not in available_methods:
        st.session_state.pop("saved_history_method", None)
    selected_method = st.selectbox(
        "Metodología del historial",
        available_methods,
        format_func=lambda value: method_labels[value],
        key="saved_history_method",
    )
    snapshots = method_frames[selected_method]
    st.caption(
        "Cada gráfica conserva el significado de sus factores. Una fotografía dual "
        "puede verse en ambos métodos, pero nunca se mezcla el total de momentum con "
        "las notas comparativas. Las revisiones legacy sin metadata siguen identificadas."
    )
    tickers = sorted(snapshots["ticker"].dropna().astype(str).unique())
    if st.session_state.get("saved_history_ticker") not in tickers:
        st.session_state.pop("saved_history_ticker", None)
    selected_ticker = st.selectbox(
        "Empresa",
        tickers,
        key="saved_history_ticker",
    )
    selected = snapshots.loc[snapshots["ticker"] == selected_ticker].copy()
    selected["analyzed_at"] = pd.to_datetime(
        selected["analyzed_at"], errors="coerce"
    )
    selected = selected.sort_values("analyzed_at")
    selected["timing_score"] = pd.to_numeric(
        selected["note"].fillna("").astype(str).str.extract(
            r"Timing\s+(\d{1,3})/100",
            expand=False,
        ),
        errors="coerce",
    )
    frame = (prepared or {}).get(selected_ticker)
    if frame is not None and not frame.empty and "close" in frame:
        closes = pd.to_numeric(frame["close"], errors="coerce").dropna().copy()
        closes.index = pd.to_datetime(closes.index).tz_localize(None)

        def subsequent_return(row: pd.Series, sessions: int) -> float | None:
            analyzed_at = pd.Timestamp(row["analyzed_at"])
            if analyzed_at.tzinfo is not None:
                analyzed_at = analyzed_at.tz_localize(None)
            future = closes.loc[closes.index > analyzed_at]
            if len(future) < sessions:
                return None
            initial = float(row["price"])
            if initial <= 0:
                return None
            return (float(future.iloc[sessions - 1]) / initial - 1.0) * 100.0

        for sessions in (1, 5, 20):
            selected[f"subsequent_return_{sessions}d"] = selected.apply(
                subsequent_return,
                axis=1,
                sessions=sessions,
            )
    else:
        for sessions in (1, 5, 20):
            selected[f"subsequent_return_{sessions}d"] = None
    action_col, count_col = st.columns([2, 3])
    action_col.button(
        f"Abrir análisis actualizado de {selected_ticker}",
        type="primary",
        width="stretch",
        on_click=_open_ticker_analysis,
        args=(selected_ticker,),
    )
    count_col.info(f"{len(selected)} revisiones guardadas de {selected_ticker}.")

    is_primary_history = selected_method == PRIMARY_STRATEGY_ID
    factor_labels = (
        {
            "opportunity_score": "Nota principal",
            "company_score": "Crecimiento",
            "entry_score": "Momentum",
            "risk_score": "Contexto mercado",
        }
        if is_primary_history
        else {
            "company_score": "Calidad negocio",
            "valuation_score": "Valoración",
            "risk_score": "Riesgo",
            "entry_score": "Momento técnico",
        }
    )
    evolution = selected.set_index("analyzed_at")[list(factor_labels)].rename(columns=factor_labels)
    st.line_chart(evolution, height=330)

    visible = selected.sort_values("analyzed_at", ascending=False).rename(
        columns={
            "id": "ID",
            "analyzed_at": "Fecha",
            "price": "Precio",
            "opportunity_score": "Atractivo global",
            "company_score": "Calidad negocio",
            "entry_score": "Momento técnico",
            "timing_score": "Timing",
            "valuation_score": "Valoración",
            "risk_score": "Riesgo",
            "opportunity_label": "Lectura conjunta",
            "entry_label": "Lectura entrada",
            "expected_return_pct": "Retorno histórico",
            "positive_rate_pct": "Casos positivos",
            "expected_price": "Precio estadístico",
            "horizon_days": "Sesiones",
            "note": "Nota personal",
            "subsequent_return_1d": "Retorno posterior 1d",
            "subsequent_return_5d": "Retorno posterior 5d",
            "subsequent_return_20d": "Retorno posterior 20d",
            "policy_version": "Política guardada",
            "data_status": "Estado de datos",
            "method_coverage_pct": "Cobertura principal %" if is_primary_history else "Cobertura negocio %",
            "data_issue": "Incidencia de datos",
            "snapshot_id": "ID de política",
            "position_strategy": "Estrategia posición",
            "position_horizon": "Horizonte posición",
        }
    )
    if is_primary_history:
        visible = visible.rename(
            columns={
                "Atractivo global": "Nota principal",
                "Calidad negocio": "Crecimiento",
                "Momento técnico": "Momentum",
                "Riesgo": "Contexto mercado",
            }
        )
    factor_columns = list(factor_labels.values())
    visible_columns = [
        "ID", "Fecha", "Precio",
        *([] if is_primary_history else ["Atractivo global", "Timing"]),
        *factor_columns,
        "Lectura conjunta", "Lectura entrada", "Sesiones",
        *([] if is_primary_history else ["Retorno histórico", "Casos positivos", "Precio estadístico"]),
        "Retorno posterior 1d", "Retorno posterior 5d", "Retorno posterior 20d",
        "Política guardada", "Estado de datos",
        "Cobertura principal %" if is_primary_history else "Cobertura negocio %",
        "Incidencia de datos", "Estrategia posición", "Horizonte posición",
        "Nota personal", "ID de política",
    ]
    st.dataframe(
        visible.loc[
            :,
            [column for column in visible_columns if column in visible],
        ],
        width="stretch",
        hide_index=True,
        column_config={
            "Precio": st.column_config.NumberColumn(format="%.2f"),
            "Precio estadístico": st.column_config.NumberColumn(format="%.2f"),
            "Retorno histórico": st.column_config.NumberColumn(format="%+.1f%%"),
            "Casos positivos": st.column_config.NumberColumn(format="%.1f%%"),
            "Retorno posterior 1d": st.column_config.NumberColumn(format="%+.1f%%"),
            "Retorno posterior 5d": st.column_config.NumberColumn(format="%+.1f%%"),
            "Retorno posterior 20d": st.column_config.NumberColumn(format="%+.1f%%"),
            **{
                column: st.column_config.ProgressColumn(
                    min_value=0, max_value=100, format="%d"
                )
                for column in factor_columns
            },
        },
    )

    with st.expander("Eliminar una fotografía guardada"):
        ids = selected.sort_values("analyzed_at", ascending=False)["id"].astype(int)
        labels = {
            int(row.id): (
                f"{pd.Timestamp(row.analyzed_at).date()} · "
                f"{method_labels[selected_method]}"
            )
            for row in selected.itertuples(index=False)
        }
        snapshot_id = st.selectbox(
            "Revisión",
            options=ids.tolist(),
            format_func=lambda value: labels.get(value, str(value)),
            key="delete_snapshot_id",
        )
        if st.button("Eliminar revisión", key="delete_snapshot_button"):
            try:
                journal.delete_analysis_snapshot(int(snapshot_id))
            except JournalStorageError as exc:
                st.error(str(exc))
            else:
                st.success("La revisión se ha eliminado.")
                st.rerun()


def _render_manual_email_review(journal: object, preferences: object, *, mail_configured: bool) -> None:
    """Un envío explícito por cuenta y sesión; nunca ejecuta el lote general."""

    owner = journal.owner
    owner_key = sha256(owner.encode()).hexdigest()
    attempt_key = f"_manual_email_review_{owner_key}"
    attempt = st.session_state.get(attempt_key)
    ready = bool(mail_configured and preferences.enabled and preferences.email)
    st.markdown("#### Revisar ahora y recibir el resumen")
    st.write(f"Destino guardado: {preferences.email or 'sin configurar'}.")
    st.caption(
        "Este botón inicia una revisión manual. No cambia tus preferencias ni "
        "tus posiciones, operaciones o planes."
    )
    source = "Origen: tus favoritas guardadas y tus posiciones abiertas"
    source += (
        ", más las favoritas y posiciones del grupo porque lo tienes activado."
        if preferences.include_group
        else "; la cartera del grupo no está incluida."
    )
    st.caption(source)
    st.caption(
        "Se descargan precios y datos fundamentales de las fuentes de la aplicación. "
        "Puede haber retrasos o datos parciales: N/D no equivale a una señal negativa. "
        "Se usan las preferencias guardadas, no los cambios sin guardar del formulario."
    )
    if not ready:
        st.info(
            "Para iniciar la revisión, conecta el canal de correo y guarda una dirección "
            "con las alertas automáticas activadas."
        )
    requested = st.button(
        "Revisar mis favoritas y enviarme el resumen",
        key=f"manual_email_review_send_{owner_key}",
        disabled=not ready or attempt is not None,
        width="stretch",
    )
    retry_requested = False
    if attempt is not None:
        if attempt.get("status") != "complete":
            st.warning(
                "La revisión se inició, pero no hay un resultado confirmado. No se puede "
                "saber si SMTP aceptó algún correo. El reintento queda bloqueado en esta "
                "sesión para evitar duplicados."
            )
        else:
            accepted = attempt["accepted"]
            already_reserved = not accepted and not attempt["issues"] and attempt.get("skipped", 0) > 0
            metrics = st.columns(4)
            metrics[0].metric("Empresas solicitadas", attempt["requested"])
            metrics[1].metric("Con precios", attempt["with_prices"])
            metrics[2].metric("Con precios recientes", attempt["fresh_prices"])
            metrics[3].metric("Correos aceptados por SMTP", accepted)
            if accepted:
                st.info(
                    f"SMTP aceptó {accepted} correo(s) para {attempt['email']}. "
                    "Esto no confirma su llegada a la bandeja de entrada; revisa también "
                    "spam. No se repetirá el envío desde esta sesión."
                )
            elif already_reserved:
                st.info(
                    "Ya hay un envío registrado o reservado para ese cierre. "
                    "No se envió otra copia."
                )
            else:
                st.warning(
                    "No consta ningún correo aceptado por SMTP en esta revisión. "
                    "No se confirma ningún envío."
                )
            partial = (
                attempt["issues"] > 0
                or attempt["with_prices"] < attempt["requested"]
                or attempt["fresh_prices"] < attempt["requested"]
            )
            if partial:
                st.warning(
                    f"Revisión parcial: {attempt['issues']} incidencia(s); puede faltar "
                    "información o alguno de los correos. Los contadores anteriores no "
                    "confirman que se haya completado todo el proceso."
                )
            if not accepted and attempt["issues"]:
                st.warning(
                    "Las incidencias pueden incluir una respuesta SMTP incierta: cero "
                    "aceptaciones registradas no garantiza que el servidor no aceptara "
                    "un mensaje. Se bloquea el reintento en esta sesión para evitar "
                    "duplicados."
                )
            elif not accepted and not already_reserved:
                confirmed = st.checkbox(
                    "Confirmo que quiero reintentar esta revisión sin aceptación SMTP registrada",
                    key=f"manual_email_review_retry_confirm_{owner_key}_{attempt['number']}",
                )
                retry_requested = st.button(
                    "Reintentar la revisión y el envío",
                    key=f"manual_email_review_retry_{owner_key}_{attempt['number']}",
                    disabled=not ready or not confirmed,
                    width="stretch",
                )

    if (requested and attempt is None or retry_requested) and ready:
        # Se guarda antes de cualquier lectura remota o SMTP. Una interrupción,
        # rerun o doble clic no debe volver a ejecutar el envío a ciegas.
        attempt_number = int(attempt.get("number", 0)) + 1 if attempt else 1
        st.session_state[attempt_key] = {
            "status": "started", "email": preferences.email, "number": attempt_number,
        }
        try:
            with st.spinner("Revisando tus empresas y preparando el correo…"):
                summary = run_daily_alerts(owner=owner)
            result = {
                "status": "complete", "email": preferences.email,
                "number": attempt_number, "accepted": summary.emails_sent,
                "requested": summary.tickers_checked,
                "with_prices": summary.tickers_with_prices,
                "fresh_prices": summary.tickers_with_fresh_prices,
                "issues": len(summary.errors),
                "skipped": getattr(summary, "emails_skipped", 0),
            }
        except Exception:
            # No exponer errores de proveedores/credenciales ni suponer que una
            # excepción implica cero aceptaciones previas por el servidor.
            result = {
                "status": "unknown", "email": preferences.email, "number": attempt_number,
            }
        st.session_state[attempt_key] = result
        st.rerun()


def render_email_alert_settings(journal: object) -> None:
    """Preferencias privadas, prueba del canal y revisión manual aislada."""

    st.subheader("Alertas por correo")
    st.write(
        "El resumen de cierre separa técnico, crecimiento + momentum y tesis de largo plazo. "
        "El correo de Arena se gestiona por separado. Los avisos configurados y el seguimiento "
        "de posiciones siguen usando el riesgo y la tesis guardados."
    )
    st.info(
        "Una alerta invita a revisar los datos; no compra, vende ni envía órdenes a "
        "ningún broker. El precio puede cambiar antes de que leas el mensaje."
    )
    try:
        preferences = journal.get_alert_preferences()
    except (JournalStorageError, AttributeError) as exc:
        st.error(f"No se pudieron cargar las alertas: {exc}")
        st.caption(
            "El administrador debe ejecutar la versión actual de supabase/schema.sql."
        )
        return

    journal_owner = getattr(journal, "owner", None)
    if (
        not isinstance(journal_owner, str)
        or not journal_owner.strip()
        or journal_owner == GROUP_PORTFOLIO_OWNER
        or preferences.owner != journal_owner
    ):
        st.error("No se pueden gestionar alertas de una cuenta distinta de la sesión.")
        return

    with st.expander("Estado de los dos correos"):
        read_status = getattr(journal, "get_daily_digest_status", None)
        if callable(read_status) and preferences.enabled and preferences.email:
            from src.alert_runner import _daily_digest_delivery_key
            from src.saved_close_report import latest_completed_us_session

            try:
                close = latest_completed_us_session()
                state = read_status(_daily_digest_delivery_key(journal_owner, preferences.email, close))
            except (JournalStorageError, ValueError):
                st.caption("Stock Signal Lab · no se pudo consultar el registro del envío.")
            else:
                label = {"sent": "Aceptado por el servidor de correo",
                         "reserved": "Reservado; aceptación no confirmada",
                         "uncertain": "No confirmado; no se reenvía automáticamente",
                         "failed": "Falló; se conserva la reserva"}.get(state, "Sin reserva registrada")
                st.caption(f"Stock Signal Lab · cierre {close}: {label}. No acredita recepción en bandeja.")
        st.link_button("Ejecuciones de Stock Signal Lab",
                       "https://github.com/ddriu/stock-signal-lab/actions/workflows/daily-alerts.yml")
        st.link_button("Ejecuciones de Arena",
                       "https://github.com/ddriu/stock-signal-lab/actions/workflows/arena-mail-recovery.yml")

    with st.form("email_alert_preferences_form"):
        email_address = st.text_input(
            "Correo que recibirá los avisos",
            value=preferences.email,
            placeholder="tu.nombre@gmail.com",
            help="Sólo el backend privado puede leer esta dirección.",
        )
        enabled = st.toggle(
            "Activar mis alertas automáticas",
            value=preferences.enabled,
        )
        type_a, type_b, type_c = st.columns(3)
        with type_a:
            alert_buy = st.checkbox(
                "Entradas interesantes",
                value=preferences.alert_buy,
                help=(
                    "Avisa de candidatas de Crecimiento y momentum que todavía "
                    "no tienes, según el umbral y los controles de entrada. No "
                    "requiere consenso con la comparación fundamental."
                ),
            )
        with type_b:
            alert_reduce = st.checkbox(
                "Revisar / reducir",
                value=preferences.alert_reduce,
                help="Revisa el riesgo y la tesis de posiciones con un plan guardado.",
            )
        with type_c:
            alert_sell = st.checkbox(
                "Posible salida",
                value=preferences.alert_sell,
                help=(
                    "Revisa salidas por riesgo, stop o deterioro de tesis. Una mala "
                    "nota de entrada aislada no implica vender una posición."
                ),
            )
        minimum_buy_score = st.slider(
            "Puntuación mínima para avisar de una posible entrada",
            min_value=55,
            max_value=85,
            value=min(max(preferences.minimum_buy_score, 55), 85),
            step=5,
            help=(
                "65 incluye entradas interesantes; 75 es más selectivo y normalmente "
                "produce menos avisos."
            ),
        )
        include_group = st.checkbox(
            "Incluir favoritas y posiciones de la cartera del grupo",
            value=preferences.include_group,
        )
        only_changes = st.checkbox(
            "Avisar sólo cuando cambie la señal",
            value=preferences.only_changes,
            help="Evita repetir alertas accionables; el resumen diario se mantiene.",
        )
        saved = st.form_submit_button(
            "Guardar mis preferencias",
            type="primary",
            width="stretch",
        )
    if saved:
        try:
            values = normalize_alert_preferences(
                owner=journal_owner,
                email=email_address,
                enabled=enabled,
                alert_buy=alert_buy,
                alert_reduce=alert_reduce,
                alert_sell=alert_sell,
                include_group=include_group,
                minimum_buy_score=minimum_buy_score,
                only_changes=only_changes,
            )
            journal.save_alert_preferences(values)
            st.success("Preferencias guardadas.")
            st.rerun()
        except (ValueError, JournalStorageError) as exc:
            st.error(str(exc))

    mail_configured = load_email_config().configured
    if mail_configured:
        st.success("El canal de correo está conectado.")
    else:
        st.warning(
            "Las preferencias pueden guardarse, pero el administrador todavía debe "
            "conectar la cuenta Gmail del proyecto."
        )
    st.caption(_MORNING_REPORT_SCHEDULE)
    test_disabled = not bool(preferences.email) or not mail_configured
    if st.button(
        "Enviarme un correo de prueba",
        disabled=test_disabled,
        width="stretch",
    ):
        try:
            receipt = send_test_email(preferences.email)
            if receipt is not None and receipt.status == "smtp_accepted":
                st.success(
                    "SMTP aceptó el correo de prueba; no confirma su llegada a la bandeja "
                    "de entrada. Revisa también spam."
                )
            else:
                st.warning("No consta confirmación SMTP del correo de prueba.")
        except (EmailConfigurationError, EmailDeliveryError) as exc:
            st.error(str(exc))

    _render_manual_email_review(journal, preferences, mail_configured=mail_configured)

    with st.expander("¿Qué empresas se revisan y cuándo se avisa?"):
        st.markdown(
            """
            - Tus favoritas privadas y todas tus posiciones abiertas.
            - Opcionalmente, las favoritas y posiciones de la cartera del grupo.
            - **Estrategia principal:** Crecimiento y momentum, con sus propios
              criterios y controles. La calidad fundamental es una comparación
              independiente: no se mezclan las notas ni se exige consenso.
            - **Entradas:** candidatas que todavía no figuran en tu cartera y
              cumplen los criterios de la estrategia y el umbral guardado.
            - **Posiciones abiertas:** se revisa el riesgo, el stop y la tesis del
              plan guardado. Sin un plan no se inventa una estrategia; una mala
              nota de entrada aislada no obliga a reducir ni vender.
            - **Resumen diario:** una sola fila por empresa con lectura técnica,
              crecimiento, calidad fundamental y oportunidad. Incluye N/D cuando
              falta una fuente, sin convertir esa ausencia en una nota negativa.
            - **Alerta accionable:** destaca candidatas de la estrategia principal
              o cambios de riesgo y tesis de posiciones. Con «Avisar sólo cuando
              cambie la señal», no se repite el mismo estado hasta que cambie.

            La revisión programada utiliza el perfil Equilibrado. Si cambias el perfil
            sólo durante una sesión, la pantalla puede mostrar notas distintas.

            Los precios diarios gratuitos pueden contener retrasos, huecos o ajustes.
            Comprueba siempre la cotización y las noticias antes de actuar.
            """
        )
    try:
        states = journal.list_alert_states()
    except (JournalStorageError, AttributeError):
        states = pd.DataFrame()
    if not states.empty:
        evaluated_times = pd.to_datetime(
            states["evaluated_at"], errors="coerce", utc=True
        ).dt.tz_convert("Europe/Madrid")
        notified_values = states.get(
            "notified_at", pd.Series(index=states.index, dtype=object)
        )
        notified_times = pd.to_datetime(
            notified_values, errors="coerce", utc=True
        ).dt.tz_convert("Europe/Madrid")
        latest_evaluated = (
            evaluated_times.max() if evaluated_times.notna().any() else pd.NaT
        )
        latest_review_mask = (
            evaluated_times.dt.date == latest_evaluated.date()
            if pd.notna(latest_evaluated)
            else pd.Series(False, index=states.index)
        )
        audit_metrics = st.columns(3)
        audit_metrics[0].metric(
            "Lecturas de la última revisión", int(latest_review_mask.sum())
        )
        audit_metrics[1].metric("Con correo registrado", int(notified_times.notna().sum()))
        audit_metrics[2].metric(
            "Última revisión",
            (
                latest_evaluated.strftime("%d/%m %H:%M")
                if pd.notna(latest_evaluated)
                else "N/D"
            ),
        )
        st.caption(
            "Trazabilidad automática: «Último correo» sólo cambia después de que el "
            "servidor SMTP acepte el resumen; una revisión sin novedades no lo borra. "
            "El correo indica por separado cuántas favoritas se solicitaron, cuántas "
            "tuvieron precios y cuáles quedaron con datos parciales."
        )
        states = states.copy()
        states["review_status"] = latest_review_mask.map(
            {True: "Última revisión", False: "Lectura anterior"}
        )
        visible = states.rename(
            columns={
                "ticker": "Ticker",
                "company_name": "Empresa",
                "entry_score": "Entrada",
                "entry_label": "Momento",
                "growth_score": "Crecimiento",
                "fundamental_score": "Fundamental",
                "opportunity_score": "Atractivo global",
                "opportunity_status": "Estado global",
                "data_note": "Cobertura",
                "review_status": "Vigencia",
                "position_label": "Si ya la tienes",
                "price": "Último cierre",
                "evaluated_at": "Revisada",
                "notified_at": "Último correo",
            }
        )
        render_ticker_dataframe(
            visible.loc[
                :,
                [
                    "Ticker",
                    "Empresa",
                    "Entrada",
                    "Momento",
                    "Crecimiento",
                    "Fundamental",
                    "Atractivo global",
                    "Estado global",
                    "Si ya la tienes",
                    "Último cierre",
                    "Revisada",
                    "Último correo",
                    "Cobertura",
                    "Vigencia",
                ],
            ],
            key="alert_states_companies",
        )


def render_methodology() -> None:
    st.subheader("Guía sencilla")
    st.markdown(
        """
        **Cómo leer las señales**

        - **Entrada fuerte (75+):** configuración técnica especialmente completa; no garantiza una subida.
        - **Entrada interesante (65+):** reúne suficiente fuerza para estudiarla con más detalle.
        - **Vigilancia (55+):** promete, pero todavía le falta confirmación.
        - **Esperar:** puede ser una buena empresa, pero el precio está demasiado acelerado.
        - **Mantener / Reducir / Vender:** son lecturas separadas para quien ya posee la acción.

        **Diccionario rápido**

        - **Tendencia:** dirección general del precio durante varios meses.
        - **Impulso:** velocidad con la que está subiendo o bajando.
        - **Nuevo máximo o ruptura:** supera una zona que antes no podía superar.
        - **Actividad o volumen:** cuánto se negocia comparado con un día normal.
        - **Peor caída temporal:** mayor pérdida sufrida desde un máximo anterior.
        - **Atractivo global:** combina calidad, valoración, momento, fortaleza
          frente al mercado y riesgo. No sustituye las cinco notas individuales.
        - **Entrada hoy:** conserva el momento técnico y pregunta si
          el precio actual todavía ofrece un timing razonable. Utiliza distancia desde
          la señal, ATR, medias, ruptura, RSI, volumen, evento próximo y beneficio/riesgo.
          Una empresa excelente puede aparecer como «esperar precio».
        - **Zona de entrada:** rango técnico construido con soportes, medias, ATR y
          ruptura. No es un precio exacto ni garantiza que una orden llegue a ejecutarse.
        - **Confianza de datos:** indica cuántas métricas están disponibles; no es
          la probabilidad de ganar dinero.
        - **Cambio de acción:** descuenta una comisión en euros al vender y otra al
          comprar. Si cambia la moneda utiliza el último tipo de referencia del BCE.
        - **R:** riesgo inicial por acción. Con un stop del 8%, 1R equivale al 8%
          del precio medio de compra.
        - **Beneficio esperado:** mediana histórica de señales parecidas, no una
          rentabilidad garantizada.
        - **Resultado posterior:** frecuencia histórica con la que una nueva señal,
          mantenida durante todo el periodo, terminó en positivo o superó la tasa
          anual equivalente de Segofactoring y Civislend. Exige 30
          periodos temporales no solapados, no 30 acciones del mismo día. Sigue
          siendo una descripción histórica, no una predicción validada.
        - **Crecimiento y momentum:** estrategia para una parte del dinero
          mensual nuevo. Mantiene separadas las notas de crecimiento empresarial,
          fortaleza del precio y contexto de mercado/riesgo. Adapta el tamaño y las
          comprobaciones a tecnología, consumo, energía, biotecnología, industria,
          finanzas y ETF sin modificar Sego, Civislend ni el score principal.
        - **Stop por volatilidad:** distancia orientativa calculada con ATR y un
          multiplicador sectorial. Sirve para dimensionar; un gap puede ejecutarse
          peor y en biotecnología no protege de un resultado clínico adverso.
        - **Liderazgo sectorial:** posición relativa dentro de las empresas elegidas,
          basada en rentabilidad y caídas; no mide monopolio ni garantiza continuidad.

        La nota de empresa utiliza rentabilidad, crecimiento, deuda y caja. La valoración
        examina múltiplos y generación de caja. La nota de entrada combina tendencia,
        impulso de uno y tres meses, MACD, rupturas, cercanía a máximos, volumen y calidad
        del precio. La fortaleza relativa compara la acción con el mercado y el sector.
        Ninguna de estas notas es una probabilidad calibrada de beneficio.

        **Controles contra sesgos incluidos**

        - Los indicadores sólo usan datos presentes y pasados; no se rellenan hacia atrás.
        - La señal del cierre se ejecuta en la siguiente apertura.
        - El backtest incluye comisión, deslizamiento y gaps a través del stop.
        - Las estimaciones de retorno usan eventos no solapados y no se muestran
          con menos de ocho casos comparables.
        - La calibración compra en la apertura siguiente y descuenta comisiones.
          Exige 30+ periodos y calcula una banda orientativa por bloques temporales;
          no demuestra independencia entre regímenes ni éxito fuera de muestra.

        **Limitaciones que siguen abiertas**

        - *Sobreoptimización:* cambiar muchos parámetros hasta maximizar el pasado degrada la validez futura.
          Reserva un periodo fuera de muestra y usa walk-forward antes de extraer conclusiones.
        - *Sesgo de supervivencia:* una lista actual de tickers omite empresas deslistadas o quebradas.
        - *Look-ahead e intradía:* con velas diarias no conocemos la secuencia exacta entre máximo y mínimo.
          El trailing stop actualizado al cierre se aplica desde la sesión siguiente.
        - Yahoo/yfinance continúa siendo la fuente práctica de precios y contexto. Para
          tickers estadounidenses se intentan contrastar las cuentas con SEC EDGAR.
        - La comparación opcional con Alpha Vantage detecta diferencias, pero no convierte
          los datos gratuitos en cotizaciones profesionales en tiempo real.
        - MSN Dinero abre una segunda lectura basada en datos de LSEG, noticias y
          expectativas. Se consulta manualmente y no modifica el score ni el backtest.
        - Dividendos, fiscalidad, préstamos de valores y el coste de cambio del broker no están modelados.
        - Los tipos del BCE son referencias informativas y pueden diferir del cambio real del broker.
        - La primera calibración de 30+ días mide cada cotización en su propia moneda;
          para una comparación estricta con objetivos en euros falta incorporar el
          histórico diario de divisas.
        - Los niveles de venta y stops son referencias: una orden puede ejecutarse
          a otro precio durante gaps o mercados volátiles.
        - Las correlaciones y el liderazgo dependen del periodo y del grupo elegido;
          pueden cambiar cuando cambia el régimen de mercado.
        """
    )


def _route_query(*, ticker: str | None = None) -> dict[str, str]:
    params = {}
    release = st.query_params.get("release")
    if isinstance(release, str) and 0 < len(release) <= 64 and release.replace("-", "").isalnum():
        params["release"] = release
    if ticker:
        params["ticker"] = ticker
    return params


def _render_route_links(keys, pages, *, selected: str, primary: bool = False) -> None:
    with st.container(key="main_navigation_container" if primary else f"local_navigation_{selected}"):
        columns = st.columns(len(keys), gap="small")
        for column, key in zip(columns, keys):
            label = ROUTES[key].label
            if not primary:
                label = {"hoy": "Resumen", "radar": "Resumen", "cartera": "Mi cartera",
                         "favoritas": "Mis listas"}.get(key, label)
            with column:
                with st.container(key=f"{'main' if primary else 'local'}_link_{key}_{'active' if selected == key else 'idle'}"):
                    st.page_link(pages[key], label=label, width="stretch", query_params=_route_query())


def _render_more_routes(pages, *, is_admin: bool) -> None:
    st.header("Más")
    st.caption("Resultados, métodos y ajustes. Tu revisión diaria y tus favoritas están en la barra principal.")
    for title, keys in TOOLS_GROUPS:
        st.subheader(title)
        for key in keys:
            st.page_link(pages[key], width="content", query_params=_route_query())
    if is_admin:
        st.subheader("Configuración")
        st.page_link(pages["administracion"], width="content", query_params=_route_query())
    with st.expander("Guía y riesgos"):
        render_methodology()


def run_app() -> None:
    """Use native page addresses so the browser owns history and deep links."""
    pages = {}

    def renderer(route: Route):
        def render():
            main(route=route, pages=pages)
        return render

    for key, route in ROUTES.items():
        pages[key] = st.Page(
            renderer(route), title=route.label, url_path=route.path, default=key == "hoy",
        )
    st.navigation(list(pages.values()), position="hidden").run()


def main(*, route: Route | None = None, pages=None) -> None:
    apply_visual_theme()
    authenticated_user = require_login()
    _bind_navigation_owner(authenticated_user.username)
    _remember_analysis_controls()
    _remember_analysis_controls(restore=True)
    accounts = load_auth_accounts()
    if route and route.admin and not authenticated_user.is_admin:
        render_app_header(authenticated_user)
        _render_route_links(PRIMARY_ROUTES, pages, selected="mas", primary=True)
        st.warning("Esta página requiere una cuenta de administración.")
        return
    try:
        journal = session_journal(cached_journal(authenticated_user.username), st.session_state)
        group_journal = session_journal(cached_journal(GROUP_PORTFOLIO_OWNER), st.session_state)
    except JournalStorageError as exc:
        st.error(str(exc))
        st.stop()
    render_app_header(authenticated_user)
    if route is not None:
        st.session_state["main_navigation"] = route.section
        for key, value in route.selection:
            st.session_state[key] = value
        if route.key == "empresa":
            direct = direct_ticker_from_query(st.query_params.get("ticker", ""))
            if direct:
                st.session_state["analysis_ticker"] = resolve_analysis_ticker(direct)
        if route.key == "favoritas-anadir" and st.session_state.pop("_return_to_favorite_lists", False):
            st.switch_page(pages["favoritas"], query_params=_route_query())
    requested_main_navigation = st.session_state.pop(
        "_requested_main_navigation", None
    )
    if requested_main_navigation in MAIN_OPTIONS:
        st.session_state["main_navigation"] = requested_main_navigation
    requested_analysis_navigation = st.session_state.pop(
        "_requested_analysis_navigation", None
    )
    requested_analysis_company_navigation = st.session_state.pop(
        "_requested_analysis_company_navigation", None
    )
    requested_analysis_strategy_navigation = st.session_state.pop(
        "_requested_analysis_strategy_navigation", None
    )
    requested_analysis_validation_navigation = st.session_state.pop(
        "_requested_analysis_validation_navigation", None
    )
    requested_favorite_view = st.session_state.pop(
        "_requested_favorite_view", None
    )
    requested_portfolio_navigation = st.session_state.pop(
        "_requested_portfolio_navigation", None
    )
    requested_more_navigation = st.session_state.pop(
        "_requested_more_navigation", None
    )
    if st.session_state.get("main_navigation") not in MAIN_OPTIONS:
        st.session_state["main_navigation"] = "Inicio"
    requested_route = requested_analysis_navigation or (
        "Radar" if route is not None and requested_main_navigation == "Analizar"
        else st.session_state.get("analysis_navigation")
    )
    if requested_route == "Más análisis":
        legacy_tool = str(st.session_state.get("analysis_tool_navigation", ""))
        if legacy_tool == "Comparar empresas":
            requested_route = "Empresa"
            st.session_state["analysis_company_navigation"] = "Comparar empresas"
        elif legacy_tool == "Prueba con el pasado":
            requested_route = "Validar"
            st.session_state["analysis_validation_navigation"] = "Backtest técnico"
        elif legacy_tool == "Plan de capital":
            st.session_state["main_navigation"] = "Carteras"
            st.session_state["portfolio_navigation"] = "Plan de capital"
            requested_route = "Radar"
        else:
            requested_route = "Validar"
            st.session_state["analysis_validation_navigation"] = (
                "Evolución del análisis"
            )
    if (
        requested_route == "Estrategias"
        and st.session_state.get("analysis_strategy_navigation")
        == "Resultado tras 30+ días"
    ):
        requested_route = "Validar"
        st.session_state["analysis_validation_navigation"] = "Resultado posterior"
    if requested_route in LEGACY_ANALYSIS_ROUTES:
        parent, child_key, child_value = LEGACY_ANALYSIS_ROUTES[str(requested_route)]
        st.session_state["analysis_navigation"] = parent
        if child_key and child_value:
            st.session_state[child_key] = child_value
    elif requested_route in ANALYSIS_OPTIONS:
        st.session_state["analysis_navigation"] = requested_route
    else:
        st.session_state["analysis_navigation"] = "Radar"
    if requested_analysis_company_navigation in COMPANY_OPTIONS:
        st.session_state["analysis_company_navigation"] = (
            requested_analysis_company_navigation
        )
    if requested_analysis_strategy_navigation in STRATEGY_OPTIONS:
        st.session_state["analysis_strategy_navigation"] = (
            requested_analysis_strategy_navigation
        )
    if requested_analysis_validation_navigation in VALIDATION_OPTIONS:
        st.session_state["analysis_validation_navigation"] = (
            requested_analysis_validation_navigation
        )
    if requested_favorite_view in {"Mis listas", "Añadir empresa"}:
        st.session_state["favorite_view"] = requested_favorite_view
    if requested_portfolio_navigation in {
        "Privada",
        "Grupo",
        "Plan de capital",
        "Plan por posición",
    }:
        st.session_state["portfolio_navigation"] = requested_portfolio_navigation
    if requested_more_navigation in {
        "Alertas por correo",
        "Administración",
        "Guía y riesgos",
    }:
        st.session_state["more_navigation"] = requested_more_navigation
    if st.session_state.get("analysis_company_navigation") not in COMPANY_OPTIONS:
        st.session_state["analysis_company_navigation"] = COMPANY_OPTIONS[0]
    if st.session_state.get("analysis_strategy_navigation") not in STRATEGY_OPTIONS:
        st.session_state["analysis_strategy_navigation"] = STRATEGY_OPTIONS[0]
    if st.session_state.get("analysis_validation_navigation") not in VALIDATION_OPTIONS:
        st.session_state["analysis_validation_navigation"] = VALIDATION_OPTIONS[0]

    if route is not None and requested_main_navigation in MAIN_OPTIONS:
        destination = route_for_state(st.session_state, admin=authenticated_user.is_admin)
        ticker = (
            direct_ticker_from_query(st.session_state.get("_requested_analysis_ticker", ""))
            if destination.key == "empresa" else None
        )
        if destination.key != route.key or (
            destination.key == "empresa" and ticker and ticker != st.query_params.get("ticker")
        ):
            st.switch_page(pages[destination.key], query_params=_route_query(ticker=ticker))

    # Native navigation is the single source of truth in the browser.
    # main() without a native page is also usable by Streamlit AppTest.
    if route is not None:
        _render_route_links(PRIMARY_ROUTES, pages, selected=route.group, primary=True)
        if route.group in LOCAL_ROUTES:
            _render_route_links(LOCAL_ROUTES[route.group], pages, selected=route.key)
        elif route.key != "mas":
            st.caption(f"Más / {route.label}")
        selected_section = route.section
    else:
        selected_section = st.segmented_control(
            "Navegación principal",
            MAIN_OPTIONS,
            key="main_navigation",
            required=True,
            label_visibility="collapsed",
            format_func=lambda value: {
                "Inicio": "⌂  Hoy",
                "Invertir": "↗  Invertir",
                "Resultados": "✓  Resultados",
                "Analizar": "◎  Radar",
                "Favoritos": "♡  Favoritos",
                "Carteras": "▱  Cartera",
                "Más": "⚙  Más",
            }[value],
        )
    analysis_section = ""
    analysis_detail = ""
    favorite_view = ""
    portfolio_section = ""
    more_section = ""
    if route is not None:
        analysis_section = str(st.session_state.get("analysis_navigation", "")) if selected_section == "Analizar" else ""
        if analysis_section in {"Empresa", "Estrategias", "Validar"}:
            analysis_detail = str(st.session_state.get({
                "Empresa": "analysis_company_navigation", "Estrategias": "analysis_strategy_navigation",
                "Validar": "analysis_validation_navigation",
            }[analysis_section], ""))
        favorite_view = str(st.session_state.get("favorite_view", "")) if selected_section == "Favoritos" else ""
        portfolio_section = str(st.session_state.get("portfolio_navigation", "")) if selected_section == "Carteras" else ""
        more_section = str(st.session_state.get("more_navigation", "")) if selected_section == "Más" else ""
    elif selected_section == "Analizar":
        analysis_section = render_subnavigation(
            "Qué quieres hacer",
            ANALYSIS_OPTIONS,
            key="analysis_navigation",
            format_func=lambda value: ANALYSIS_LABELS[value],
            on_change=_reset_analysis_company_picker,
        )
        if analysis_section == "Empresa":
            analysis_detail = render_subnavigation(
                "Empresa",
                COMPANY_OPTIONS,
                key="analysis_company_navigation",
                format_func=lambda value: (
                    "↗ Análisis individual"
                    if value == "Análisis individual"
                    else "◇ Comparar"
                ),
            )
        elif analysis_section == "Estrategias":
            analysis_detail = render_subnavigation(
                "Estrategia",
                STRATEGY_OPTIONS,
                key="analysis_strategy_navigation",
            )
        elif analysis_section == "Validar":
            analysis_detail = render_subnavigation(
                "Validación",
                VALIDATION_OPTIONS,
                key="analysis_validation_navigation",
            )
        current_reading = (
            analysis_detail
            if analysis_section in {"Empresa", "Estrategias", "Validar"}
            and analysis_detail
            else analysis_section
        )
        current_description = ANALYSIS_VIEW_DESCRIPTIONS.get(current_reading)
        if current_description:
            st.caption(current_description)
        if analysis_section != "Empresa":
            guide_col, search_col = st.columns([1, 2])
            with guide_col:
                render_analysis_view_guide()
            with search_col:
                render_quick_company_search()
        else:
            render_analysis_view_guide()
    elif selected_section == "Favoritos":
        favorite_options = ["Mis listas", "Añadir empresa"]
        if st.session_state.pop("_return_to_favorite_lists", False):
            st.session_state["favorite_view"] = "Mis listas"
        if st.session_state.get("favorite_view") not in favorite_options:
            st.session_state["favorite_view"] = "Mis listas"
        favorite_view = render_subnavigation(
            "Favoritos",
            favorite_options,
            key="favorite_view",
            format_func=lambda value: (
                "♡ Mis listas" if value == "Mis listas" else "+ Añadir"
            ),
        )
    elif selected_section == "Carteras":
        portfolio_options = ["Privada", "Plan por posición", "Grupo", "Plan de capital"]
        if st.session_state.get("portfolio_navigation") not in portfolio_options:
            st.session_state["portfolio_navigation"] = "Privada"
        portfolio_section = render_subnavigation(
            "Cartera",
            portfolio_options,
            key="portfolio_navigation",
            format_func=lambda value: {
                "Privada": "▱ Mi cartera",
                "Grupo": "◎ Grupo",
                "Plan de capital": "↗ Planificar",
                "Plan por posición": "✓ Plan por posición",
            }[value],
        )
    elif selected_section == "Más":
        more_options = ["Alertas por correo"]
        if authenticated_user.is_admin:
            more_options.append("Administración")
        more_options.append("Guía y riesgos")
        if st.session_state.get("more_navigation") not in more_options:
            st.session_state["more_navigation"] = "Guía y riesgos"
        more_section = render_subnavigation(
            "Más secciones",
            more_options,
            key="more_navigation",
            format_func=lambda value: {
                "Alertas por correo": "◌ Alertas",
                "Administración": "⚙ Administración",
                "Guía y riesgos": "? Guía y riesgos",
            }.get(value, value),
        )

    layout_analysis_section = analysis_detail or analysis_section
    if route is not None and route.key != "empresa":
        st.session_state.pop("_pending_analysis_ticker", None)
    if route is not None and route.group != "cartera":
        st.session_state.pop("_portfolio_market_refresh_requested", None)
    apply_section_layout(str(selected_section), layout_analysis_section)
    # These screens do not consume market analysis. Returning before the shared
    # sidebar/load/prepare path also leaves pending explicit work for its page.
    requested_digest = st.query_params.get("digest")
    if requested_digest or (selected_section == "Analizar" and analysis_section == "Resumen diario"):
        from src.daily_digest_ui import render_daily_score_page

        if requested_digest:
            st.button("Volver a Hoy", key="exit_archived_digest", on_click=_open_current_investment_home)
        render_daily_score_page(journal, report_id=str(requested_digest) if requested_digest else None)
        return
    if route is not None and route.key == "mas":
        _render_more_routes(pages, is_admin=authenticated_user.is_admin)
        return
    if selected_section == "Más" and more_section != "Administración":
        if more_section == "Alertas por correo":
            if persistent_journal_enabled():
                render_email_alert_settings(journal)
            else:
                st.warning("Las alertas necesitan almacenamiento persistente.")
        else:
            render_methodology()
        return
    if selected_section == "Carteras" and portfolio_section == "Plan de capital":
        render_capital_projection_page(authenticated_user.username)
        return
    if selected_section == "Carteras" and portfolio_section == "Plan por posición":
        _render_investment_position_plan(journal, actor_username=authenticated_user.username)
        return
    if selected_section in {"Inicio", "Invertir"}:
        new_preview = None
        if st.session_state.pop("_investment_review_requested", False):
            with st.spinner("Consultando cierres y recalculando tu revisión. Puede tardar; no se envían correos…"):
                try:
                    preview = _refresh_investment_review(journal, group_journal)
                except Exception:
                    preview = {}
            if preview:
                st.session_state["_investment_manual_review"] = preview
                new_preview = preview["report"]
            else:
                st.warning("No se pudo completar una revisión con cierres verificables. "
                           "Se conserva la última lectura; no se ha enviado correo.")
        try:
            report, snapshots = _saved_investment_context(journal, with_snapshots=True)
        except (JournalStorageError, ValueError, AttributeError):
            st.error("No se pudo consultar la revisión guardada. No se ejecutó ninguna operación ni envío.")
            return
        if new_preview is not None and report.get("review_mode") != "manual_preview":
            st.warning("La consulta sólo obtuvo cierres anteriores al informe guardado. "
                       "Se conserva el informe más reciente.")
        if report.get("review_mode") == "manual_preview":
            reviewed = report.get("review_observed_count", 0)
            total = len(report.get("rows", []))
            checked_at = pd.to_datetime(report.get("review_at"), errors="coerce", utc=True)
            when = (checked_at.tz_convert("Europe/Madrid").strftime("%d/%m a las %H:%M")
                    if pd.notna(checked_at) else "")
            st.info(f"Revisión manual{(' · ' + when) if when else ''} · "
                    f"{reviewed}/{total} lecturas calculadas en esta consulta. "
                    "Las restantes pueden ser lecturas guardadas o estar pendientes. "
                    "Visible en esta sesión, sin correo ni cambio del informe archivado.")
        renderer = render_investment_home if selected_section == "Inicio" else render_investment_workspace
        renderer(journal, report=report, snapshots=snapshots, on_action=_investment_workspace_action)
        return
    if selected_section == "Resultados":
        render_investment_results(journal, on_action=_investment_workspace_action)
        return
    if (selected_section == "Carteras" and portfolio_section in {"Privada", "Grupo"}
            and st.session_state.get(f"{'private' if portfolio_section == 'Privada' else 'group'}_journal_navigation")
                in {"Historial", "Comprar / vender"}
            and not st.session_state.get("_portfolio_market_refresh_requested")):
        if persistent_journal_enabled():
            render_journal({}, {}, {}, StrategyConfig(),
                st.session_state.get("fx_snapshot", FxSnapshot(as_of=None, rates_per_eur={"EUR": 1.0})),
                journal if portfolio_section == "Privada" else group_journal,
                view_key="private" if portfolio_section == "Privada" else "group",
                title="Mi cartera privada" if portfolio_section == "Privada" else "Cartera del grupo",
                description="Movimientos guardados; navegar no actualiza el mercado.",
                actor_username=authenticated_user.username,
                shared=portfolio_section == "Grupo", can_delete_all=authenticated_user.is_admin)
        else:
            st.warning("Las carteras necesitan almacenamiento persistente.")
        return
    if (
        selected_section == "Analizar"
        and analysis_section == "Validar"
        and analysis_detail == "Resultados del modelo"
    ):
        import src.model_results_ui as _model_results_view
        import src.model_results_tracking_ui as _model_tracking_view

        # Existing authenticated sessions can retain the previous view modules
        # even after their helpers have been updated on disk. Refresh the view
        # contract before binding its renderers; never clear account state.
        if getattr(_model_results_view, "MODEL_RESULTS_PRESENTATION_VERSION", "") != "cohort-controls-v1":
            _model_results_view = importlib.reload(_model_results_view)
        if getattr(_model_tracking_view, "TRACKING_PRESENTATION_VERSION", "") != "measurement-recovery-v3":
            _model_tracking_view = importlib.reload(_model_tracking_view)
        from src.model_results_tracking import git_revision

        _model_results_view.render_model_results_page(journal, git_sha=git_revision())
        _model_tracking_view.render_model_tracking_page(journal)
        return
    # Keep the audit outside the live-radar refresh path. Reading historical
    # recommendations must never generate new snapshots or send notifications.
    if (
        selected_section == "Analizar"
        and analysis_section == "Validar"
        and analysis_detail == "Auditoría de estrategias"
    ):
        from src.strategy_audit_ui import render_strategy_audit

        render_strategy_audit(journal)
        return
    favorite_storage_error = ""
    try:
        private_favorites = journal.list_favorites()
        group_favorites = group_journal.list_favorites()
    except JournalStorageError as exc:
        private_favorites = pd.DataFrame()
        group_favorites = pd.DataFrame()
        favorite_storage_error = str(exc)
    favorite_tickers, favorite_labels = build_favorite_catalog(
        private_favorites,
        group_favorites,
    )
    if selected_section == "Favoritos":
        if not persistent_journal_enabled():
            st.warning("Los favoritos necesitan almacenamiento persistente.")
        elif favorite_storage_error:
            st.error(favorite_storage_error)
        else:
            render_favorites_manager(
                journal, group_journal, private_favorites, group_favorites,
                actor_username=authenticated_user.username,
                is_admin=authenticated_user.is_admin, favorite_view=favorite_view,
            )
        return
    _remember_analysis_controls(restore=True)
    allow_batch = selected_section == "Analizar" and (
        analysis_section in {"Estrategias", "Validar"} or analysis_detail == "Comparar empresas"
    )
    with st.popover("Ajustes de análisis", icon=":material/tune:"):
        (
            tickers, start, end, auto_adjust, alpha_vantage_key, strategy, backtest, load_clicked,
        ) = build_sidebar(favorite_tickers, favorite_labels, allow_batch=allow_batch)
    _remember_analysis_controls()
    if favorite_storage_error:
        st.warning(
            "Los favoritos todavía no están disponibles. Hay que aplicar la "
            "actualización de la base de datos."
        )
    try:
        strategy.validate()
        backtest.validate()
    except ValueError as exc:
        st.error(f"Configuración inválida: {exc}")
        st.stop()

    if selected_section == "Analizar" and analysis_detail == "Análisis individual":
        requested = st.session_state.get("_requested_analysis_ticker")
        if isinstance(requested, str) and requested:
            st.session_state["analysis_ticker"] = requested
    requested_pending_ticker = str(
        st.session_state.get("_pending_analysis_ticker", "")
    ).strip().upper()
    pending_analysis_ticker = (
        resolve_analysis_ticker(requested_pending_ticker)
        if requested_pending_ticker
        else ""
    )
    requested_active_ticker = str(
        st.session_state.get("analysis_ticker", "")
    ).strip().upper()
    active_analysis_ticker = (
        resolve_analysis_ticker(requested_active_ticker)
        if requested_active_ticker
        else ""
    )
    requested_growth_scan_tickers = [
        resolve_analysis_ticker(str(ticker))
        for ticker in st.session_state.pop("_growth_scan_tickers", [])
        if str(ticker).strip()
    ]
    requested_growth_scan_tickers = list(
        dict.fromkeys(requested_growth_scan_tickers)
    )[:25]
    automatic_review_page = selected_section == "Analizar" and (
        analysis_section in {"Radar", "Oportunidades"}
        or (
            analysis_section == "Estrategias"
            and analysis_detail
            in {
                "Crecimiento y momentum",
                "Calidad fundamental",
                "Ventaja relativa",
                "Especulativas",
            }
        )
    )
    review_position_tickers: list[str] = []
    personal_radar = route is not None and route.key in {"radar", "entradas"}
    review_view_key = route.key if route is not None else f"{selected_section}/{analysis_section}/{analysis_detail}"
    _bind_radar_execution_view(review_view_key)
    if automatic_review_page:
        try:
            review_position_tickers = [
                *_portfolio_tracking_tickers(journal),
                *([] if personal_radar else _portfolio_tracking_tickers(group_journal)),
            ]
        except JournalStorageError:
            review_position_tickers = []
    review_favorite_tickers = list(private_favorites.get("ticker", [])) if personal_radar else favorite_tickers
    if (
        analysis_section == "Estrategias"
        and analysis_detail == "Ventaja relativa"
        and not private_favorites.empty
    ):
        review_favorite_tickers = [
            str(ticker).strip().upper()
            for ticker in private_favorites.get("ticker", [])
            if str(ticker).strip()
        ]
    review_universe = list(
        dict.fromkeys(
            resolve_analysis_ticker(str(ticker))
            for ticker in [*review_favorite_tickers, *review_position_tickers]
            if str(ticker).strip()
        )
    )
    review_suffix = authenticated_user.username.strip().lower() or "usuario"
    today_key = date.today().isoformat()
    radar_review, radar_compatible = None, False
    if automatic_review_page and not favorite_storage_error:
        radar_review, radar_compatible = _radar_review_step(
            journal, review_universe, strategy=strategy,
            history_days=max(1, (end - start).days), auto_adjust=auto_adjust,
            alpha_vantage_key=alpha_vantage_key,
            allow_work=False,
        )
    growth_scan_tickers = requested_growth_scan_tickers
    if requested_pending_ticker and requested_pending_ticker != pending_analysis_ticker:
        st.info(
            f"{requested_pending_ticker} es el símbolo mostrado por el bróker; "
            f"el análisis utilizará {pending_analysis_ticker}."
        )
    portfolio_refresh_requested = bool(
        st.session_state.pop("_portfolio_market_refresh_requested", False)
    )
    auto_refresh_key = f"_portfolio_auto_refresh_done_{review_suffix}"
    auto_refresh_date_key = f"_portfolio_auto_refresh_date_{review_suffix}"
    auto_refreshed_key = f"_portfolio_auto_refreshed_{review_suffix}"
    auto_refresh_total_key = f"_portfolio_auto_refresh_total_{review_suffix}"
    # Navigation is read-only. The scheduled close collector and an explicit
    # refresh button own updates; opening a new session must not fetch prices.
    portfolio_auto_refresh = False
    portfolio_refresh_cycle = bool(
        portfolio_refresh_requested or portfolio_auto_refresh
    )

    should_load_market = bool(
        load_clicked
        or pending_analysis_ticker
        or growth_scan_tickers
        or portfolio_refresh_cycle
    )
    if should_load_market:
        invalidate_view_cache(st.session_state, owner=authenticated_user.username)
        held_tickers: list[str] = []
        owners_to_load = [authenticated_user.username, GROUP_PORTFOLIO_OWNER]
        if authenticated_user.is_admin and load_clicked:
            owners_to_load.extend(managed_usernames(accounts))
        for owner in dict.fromkeys(owners_to_load):
            try:
                owner_journal = (
                    journal
                    if owner == authenticated_user.username
                    else group_journal
                    if owner == GROUP_PORTFOLIO_OWNER
                    else cached_journal(owner)
                )
            except JournalStorageError as exc:
                st.warning(
                    f"No se pudo consultar la cartera de {owner}: {exc}"
                )
                continue
            held_tickers.extend(_portfolio_tracking_tickers(owner_journal))
        # La cartera del experimento puede divergir de la real con el tiempo.
        # Sus posiciones siguen entrando en el refresco para no congelar su NAV.
        held_tickers.extend(_paper_tracking_tickers(journal))
        held_tickers = list(dict.fromkeys(held_tickers))
        # Home refreshes the real and paper books. Scanning every favorite on
        # each home visit delayed the balance behind many reruns; the full
        # universe has its explicit review button and the daily email job.
        daily_favorite_tickers: list[str] = []
        automatic_daily_batch: list[str] = []
        if portfolio_refresh_cycle:
            if (
                portfolio_refresh_requested
                or st.session_state.get(auto_refresh_date_key) != today_key
            ):
                st.session_state[auto_refresh_date_key] = today_key
                st.session_state[auto_refreshed_key] = []
                st.session_state.pop(auto_refresh_key, None)
            daily_refreshed = list(
                st.session_state.get(auto_refreshed_key, []) or []
            )
            automatic_daily_batch = next_daily_refresh_batch(
                held_tickers,
                daily_favorite_tickers,
                daily_refreshed,
                limit=20,
            )
            daily_universe = merge_analysis_ticker_sources(
                held_tickers,
                daily_favorite_tickers,
            )
            st.session_state[auto_refresh_total_key] = len(daily_universe)
            if not automatic_daily_batch:
                st.session_state[auto_refresh_key] = today_key
        base_tickers = (
            tickers
            if load_clicked or pending_analysis_ticker
            else []
        )
        loading_daily_batch = False
        if growth_scan_tickers:
            tickers_to_load = growth_scan_tickers
        elif pending_analysis_ticker and not load_clicked:
            tickers_to_load = [pending_analysis_ticker]
        elif load_clicked:
            tickers_to_load = analysis_refresh_tickers(
                base_tickers,
                held_tickers,
                pending_ticker=pending_analysis_ticker,
                active_ticker=active_analysis_ticker,
            )
        elif portfolio_refresh_cycle:
            tickers_to_load = automatic_daily_batch
            loading_daily_batch = bool(automatic_daily_batch)
        else:
            tickers_to_load = analysis_refresh_tickers(
                base_tickers,
                held_tickers,
                pending_ticker=pending_analysis_ticker,
                active_ticker=active_analysis_ticker,
            )
        refreshed_tickers: set[str] = set()
        if tickers_to_load:
            deep_tickers = (
                {
                    *(growth_scan_tickers or tickers),
                    *(
                        [pending_analysis_ticker]
                        if pending_analysis_ticker
                        else []
                    ),
                    *(
                        [active_analysis_ticker]
                        if active_analysis_ticker
                        else []
                    ),
                }
                if load_clicked or pending_analysis_ticker or growth_scan_tickers
                else set(held_tickers)
            )
            force_new_prices = bool(
                load_clicked
                or pending_analysis_ticker
                or portfolio_refresh_requested
            )
            price_refresh_token = (
                str(pd.Timestamp.now(tz="UTC").value)
                if force_new_prices
                else today_key
                if growth_scan_tickers or portfolio_refresh_cycle
                else ""
            )
            refreshed_tickers = load_market_data(
                tickers_to_load,
                start,
                end,
                auto_adjust,
                alpha_vantage_key,
                fundamental_tickers=deep_tickers,
                merge_existing=bool(
                    growth_scan_tickers
                    or portfolio_refresh_cycle
                    or pending_analysis_ticker
                ),
                refresh_fundamentals=bool(growth_scan_tickers or force_new_prices),
                price_refresh_token=price_refresh_token,
            )
        if loading_daily_batch:
            recent_prices, _ = recent_market_prices(
                st.session_state.get("market_data", {})
            )
            refreshed_tickers.intersection_update(recent_prices)
            completed_daily = merge_analysis_ticker_sources(
                st.session_state.get(auto_refreshed_key, []) or [],
                [
                    ticker
                    for ticker in automatic_daily_batch
                    if ticker in refreshed_tickers
                ],
            )
            st.session_state[auto_refreshed_key] = completed_daily
            remaining_daily = next_daily_refresh_batch(
                held_tickers,
                daily_favorite_tickers,
                completed_daily,
                limit=20,
            )
            if not remaining_daily:
                st.session_state[auto_refresh_key] = today_key
            elif refreshed_tickers:
                # Cada pasada es pequeña. Los éxitos quedan recordados y los
                # fallos se reintentan sin descargar otra vez todo el universo.
                st.rerun()
            else:
                st.warning(
                    "La actualización diaria se ha pausado por el límite del "
                    "proveedor. Se reintentará sólo lo pendiente en el próximo rerun."
                )
        if growth_scan_tickers:
            refresh_summary = dict(
                st.session_state.get("_last_fundamental_refresh", {}) or {}
            )
            # El mensaje debe reflejar lo descargado de verdad. Antes se
            # anunciaban hasta 200 revisadas aunque el límite profundo era 25.
            refresh_summary.setdefault("requested", len(growth_scan_tickers))
            st.session_state["_growth_scan_completed"] = refresh_summary
        st.session_state.pop("_pending_analysis_ticker", None)
    favorites_reviewed = not review_universe or bool(
        radar_review and radar_compatible and not radar_review.pending
    )
    if (
        automatic_review_page
        and st.session_state.get("_pending_speculative_discovery")
        and not requested_growth_scan_tickers
        and favorites_reviewed
    ):
        st.session_state.pop("_pending_speculative_discovery", None)
        try:
            discoveries = cached_speculative_candidates()
        except Exception as exc:
            previous = list(
                st.session_state.get("_speculative_candidates", []) or []
            )
            remembered = speculative_candidate_memory()
            if not previous:
                previous = list(remembered.get("candidates", []) or [])
            st.session_state["_speculative_candidates"] = previous
            st.session_state["_speculative_discovery_error"] = (
                speculative_discovery_error_message(exc)
            )
            if previous and not st.session_state.get("_speculative_discovery_at"):
                st.session_state["_speculative_discovery_at"] = str(
                    remembered.get("as_of", "") or ""
                )
            if is_speculative_rate_limit_error(exc):
                st.session_state["_speculative_retry_after"] = (
                    pd.Timestamp.now(tz="UTC")
                    + pd.Timedelta(minutes=SPECULATIVE_RETRY_COOLDOWN_MINUTES)
                ).isoformat()
            else:
                st.session_state.pop("_speculative_retry_after", None)
        else:
            discovered_at = pd.Timestamp.now(tz="UTC").isoformat()
            st.session_state["_speculative_candidates"] = discoveries
            st.session_state.pop("_speculative_discovery_error", None)
            st.session_state.pop("_speculative_retry_after", None)
            st.session_state["_growth_scan_tickers"] = [
                candidate.ticker for candidate in discoveries
            ]
            st.session_state["_speculative_discovery_at"] = discovered_at
            remembered = speculative_candidate_memory()
            remembered["candidates"] = list(discoveries)
            remembered["as_of"] = discovered_at
        st.session_state["_requested_main_navigation"] = "Analizar"
        st.session_state["_requested_analysis_navigation"] = "Estrategias"
        st.session_state["_requested_analysis_strategy_navigation"] = (
            "Especulativas"
        )
        st.rerun()
    if not automatic_review_page:
        for error in st.session_state.get("download_errors", []):
            st.warning(error)

    passive_catalog = (route is not None and not should_load_market and
        (route.key == "radar" or (route.key == "entradas" and not st.session_state.get("_radar_show_combined"))))
    if not should_load_market and not passive_catalog:
        try:
            cached_tickers = _portfolio_tracking_tickers(journal)
            if selected_section == "Analizar":
                cached_tickers = list(dict.fromkeys([
                    *cached_tickers, *(favorite_tickers if automatic_review_page else tickers),
                    *([active_analysis_ticker] if active_analysis_ticker else []),
                ]))
            hydrate_saved_market(journal, st.session_state, tickers=cached_tickers,
                history=selected_section in {"Analizar", "Carteras"} or (
                    selected_section == "Inicio" and st.session_state.get("home_view_navigation") == "Laboratorio"),
                auto_adjust=auto_adjust, start=start, end=end)
        except (JournalStorageError, ValueError, AttributeError):
            # A missing cache/migration must never turn into a provider call or
            # prevent access to the saved portfolio and explicit refresh button.
            pass

    if not passive_catalog:
        _refresh_saved_market_on_timer(journal)
    raw_data: dict[str, pd.DataFrame] = st.session_state.get("market_data", {})
    raw_fundamentals: dict[str, dict[str, object]] = st.session_state.get(
        "fundamental_data", {}
    )
    reference_data: dict[str, pd.DataFrame] = st.session_state.get("reference_data", {})
    price_verifications: dict[str, PriceVerification] = st.session_state.get(
        "price_verifications", {}
    )
    fx_snapshot: FxSnapshot = st.session_state.get(
        "fx_snapshot",
        FxSnapshot(as_of=None, rates_per_eur={"EUR": 1.0}),
    )
    (
        prepared,
        summary,
        fundamental_results,
        valuation_results,
        relative_results,
        risk_results,
        opportunity_results,
    ) = ({}, [], {}, {}, {}, {}, {}) if passive_catalog else _analysis_view_context(
        raw_data, raw_fundamentals, reference_data, strategy, journal,
        **({"align_reference_dates": True} if route is not None and route.key == "entradas" else {}),
    )
    policy_snapshots = {
        str(row["Ticker"]): row["Política de análisis"]
        for row in summary
        if row.get("Ticker") and isinstance(row.get("Política de análisis"), dict)
    }
    snapshot_batch_tickers = growth_scan_tickers
    if snapshot_batch_tickers and prepared:
        try:
            batch_snapshot_result = persist_analysis_batch_snapshots(
                journal,
                snapshot_batch_tickers,
                prepared,
                fundamental_results,
                valuation_results,
                relative_results,
                risk_results,
                opportunity_results,
                strategy,
                policy_snapshots=policy_snapshots,
            )
        except (JournalStorageError, AttributeError, ValueError) as exc:
            st.session_state["_analysis_snapshot_batch_error"] = str(exc)
        else:
            st.session_state["_analysis_snapshot_batch_result"] = {
                "saved": batch_snapshot_result.saved_count,
                "existing": len(batch_snapshot_result.existing_tickers),
                "failed": len(batch_snapshot_result.failures),
            }
            st.session_state.pop("_analysis_snapshot_batch_error", None)
    requested_focus_value = str(
        st.session_state.get("_requested_analysis_ticker", "")
    ).strip()
    requested_focus_ticker = (
        resolve_analysis_ticker(requested_focus_value)
        if requested_focus_value
        else ""
    )
    if requested_focus_ticker and requested_focus_ticker in prepared:
        # Se aplica antes de crear el selectbox de detalle. Así el acceso desde
        # Favoritos no intenta modificar un widget ya instanciado.
        st.session_state["analysis_ticker"] = requested_focus_ticker
        st.session_state.pop("_requested_analysis_ticker", None)
    elif requested_focus_ticker and requested_focus_ticker not in raw_data:
        # La descarga falló o el proveedor no reconoce la cotización. El radar
        # conserva la favorita y el aviso de descarga explica cómo corregirla.
        st.session_state.pop("_requested_analysis_ticker", None)

    if selected_section == "Analizar" and analysis_section == "Panel anterior":
        render_home(
            authenticated_user,
            journal,
            group_journal,
            prepared,
            reference_data,
            summary,
            fx_snapshot,
            private_favorites,
            group_favorites,
            section="Laboratorio" if route and route.key == "laboratorio" else "Hoy",
        )

    elif selected_section == "Analizar":
        with _analysis_result_surface(automatic_review_page):
            if route is not None and analysis_section == "Radar":
                st.button(
                    "Actualizar análisis", key="radar_primary_refresh",
                    icon=":material/refresh:", type="primary",
                    disabled=(not review_universe
                        or bool(st.session_state.get("_force_all_favorite_refresh")
                                or st.session_state.get("_radar_review_resume")
                                or st.session_state.get("_radar_price_refresh")
                                or st.session_state.get("_radar_review_execution"))
                        or bool(radar_review and radar_review.busy(datetime.now(timezone.utc)))),
                    on_click=_request_all_favorite_refresh,
                )
                st.button("Actualizar precios", key="radar_prices_refresh",
                    icon=":material/refresh:",
                    disabled=(not review_universe or bool(st.session_state.get("_radar_review_execution"))
                              or bool(radar_review and radar_review.busy(datetime.now(timezone.utc)))),
                    on_click=_request_radar_prices)
                st.caption("Tus favoritas privadas y posiciones se revisan por mercado, aunque cierres la aplicación. "
                           "Los botones permiten revisar o retomar con los cierres vigentes; las visitas no descargan precios.")
            elif analysis_section in {"Radar", "Oportunidades", "Estrategias"} and (
                route is None or route.key != "entradas"
            ):
                render_market_data_status(raw_data, favorite_tickers, show_refresh=analysis_section == "Radar")
            if analysis_section == "Radar":
                st.caption(_MORNING_REPORT_SCHEDULE)
            if automatic_review_page:
                review_favorites = frozenset(
                    resolve_analysis_ticker(str(ticker))
                    for ticker in review_favorite_tickers if str(ticker).strip()
                )
                requested_review = bool(st.session_state.get("_force_all_favorite_refresh")
                                        or st.session_state.get("_radar_review_resume")
                                        or st.session_state.get("_radar_price_refresh"))
                if not favorite_storage_error:
                    radar_review, radar_compatible = _radar_review_step(
                        journal, review_universe, strategy=strategy,
                        history_days=max(1, (end - start).days), auto_adjust=auto_adjust,
                        alpha_vantage_key=alpha_vantage_key,
                        max_batches=0, close_cycle=route is not None,
                    )
                if requested_review and not favorite_storage_error:
                    if (radar_review and radar_compatible and radar_review.pending and not radar_review.paused
                            and not radar_review.busy(datetime.now(timezone.utc))):
                        st.session_state["_radar_review_execution"] = {
                            "owner": journal.owner, "run_id": radar_review.run_id, "view": review_view_key,
                        }
                execution = st.session_state.get("_radar_review_execution")
                if (route is not None and route.key == "radar" and radar_review
                        and radar_review.pending and not radar_review.paused
                        and ((execution and execution.get("run_id") == radar_review.run_id)
                             or radar_review.busy(datetime.now(timezone.utc)))):
                    # The execution is armed above. Rendering the button before
                    # then leaves it absent during all later fragment ticks.
                    st.button("Pausar revisión", key="radar_pause_review", icon=":material/pause:",
                        on_click=_request_radar_pause, args=(journal.owner, radar_review.run_id),
                        help="Detiene la secuencia sin borrar los bloques confirmados.")
                if execution and not favorite_storage_error:
                    if (radar_review and radar_compatible and radar_review.pending and not radar_review.paused
                            and execution.get("owner") == journal.owner
                            and execution.get("run_id") == radar_review.run_id):
                        # The initial fragment renders only. The page must finish
                        # and remove stale results before any provider IO begins.
                        st.session_state["_radar_fragment_defer"] = True
                        _radar_review_fragment(
                            journal, review_universe, strategy=strategy,
                            history_days=max(1, (end - start).days), auto_adjust=auto_adjust,
                            alpha_vantage_key=alpha_vantage_key, favorite_tickers=review_favorites,
                        )
                        st.caption("Puedes cambiar de página; los bloques confirmados quedan guardados. "
                                   "Para continuar al volver, pulsa «Reanudar pendientes».")
                        return
                    st.session_state.pop("_radar_review_execution", None)
                notice = st.session_state.pop("_radar_review_notice", None)
                if notice:
                    st.warning(notice)
                if route is None or route.key != "entradas":
                    now = datetime.now(timezone.utc)
                    if radar_review and radar_review.paused and radar_review.busy(now):
                        _show_paused_radar_progress(journal, radar_review.run_id, compatible=radar_compatible,
                                                    favorite_tickers=review_favorites)
                    else:
                        render_automatic_review_status(radar_review, compatible=radar_compatible, now=now,
                                                       favorite_tickers=review_favorites)
                    _render_radar_report_status(journal, radar_review, compatible=radar_compatible)
                    if st.session_state.get("download_errors"):
                        with st.expander("Detalles guardados de la última consulta"):
                            for error in st.session_state["download_errors"]:
                                st.warning(error)
            if analysis_section == "Radar":
                render_opportunities_page(
                    raw_data,
                    prepared,
                    summary,
                    strategy,
                    backtest,
                    fundamental_results,
                    valuation_results,
                    relative_results,
                    risk_results,
                    opportunity_results,
                    raw_fundamentals,
                    price_verifications,
                    journal,
                    favorite_tickers,
                    include_company_detail=False,
                    radar_review=radar_review if radar_compatible else None,
                    show_entries_shortcut=route is None,
                )
            elif analysis_section == "Oportunidades":
                render_entry_opportunities_page(
                    prepared,
                    strategy,
                    fundamental_results,
                    valuation_results,
                    relative_results,
                    risk_results,
                    raw_fundamentals,
                    journal,
                    review_favorite_tickers if personal_radar else favorite_tickers,
                    favorite_labels,
                    radar_review=radar_review if radar_compatible else None,
                    policy_snapshots=policy_snapshots,
                    show_methods=route is not None,
                )
            elif (
                analysis_section == "Estrategias"
                and analysis_detail == "Ventaja relativa"
            ):
                render_benchmark_outperformance_page(
                    prepared,
                    strategy,
                    raw_fundamentals,
                    reference_data,
                    valuation_results,
                    relative_results,
                    risk_results,
                    opportunity_results,
                    journal,
                    favorite_tickers,
                    favorite_labels,
                    private_favorites,
                )
            elif (
                analysis_section == "Empresa"
                and analysis_detail == "Análisis individual"
            ):
                render_page_intro(
                    "ANÁLISIS DE EMPRESA",
                    "Entender una empresa",
                    "Busca una sola vez y revisa qué apoya la inversión, qué puede fallar "
                    "y si el precio ofrece una entrada razonable.",
                )
                render_analysis_company_picker(
                    favorite_tickers,
                    favorite_labels,
                    journal,
                    raw_fundamentals,
                )
                render_company_analysis_page(
                    prepared,
                    strategy,
                    backtest,
                    fundamental_results,
                    valuation_results,
                    relative_results,
                    risk_results,
                    opportunity_results,
                    raw_fundamentals,
                    price_verifications,
                    journal,
                    policy_snapshots=policy_snapshots,
                    summary_rows=summary,
                )
            elif (
                analysis_section == "Empresa"
                and analysis_detail == "Comparar empresas"
            ):
                render_page_intro(
                    "COMPARAR",
                    "Comparar empresas",
                    "Compara negocios semejantes; el precio nominal de una acción no indica "
                    "si está más barata o es mejor que otra.",
                )
                render_sector_comparison(
                    prepared,
                    fundamental_results,
                    valuation_results,
                    risk_results,
                    private_favorites,
                    group_favorites,
                )
            elif (
                analysis_section == "Estrategias"
                and analysis_detail == "Crecimiento y momentum"
            ):
                render_growth_momentum_page(
                    prepared,
                    raw_fundamentals,
                    reference_data,
                    relative_results,
                    risk_results,
                    fx_snapshot,
                    journal,
                    private_favorites,
                    group_favorites,
                    authenticated_user.username,
                    comparative_summary=summary,
                )
            elif (
                analysis_section == "Estrategias"
                and analysis_detail == "Calidad fundamental"
            ):
                render_fundamental_filter_page(
                    prepared,
                    raw_fundamentals,
                    strategy,
                    private_favorites,
                    group_favorites,
                    favorite_labels,
                )
            elif analysis_section == "Estrategias" and analysis_detail == "Especulativas":
                render_speculative_opportunities_page(
                    prepared,
                    strategy,
                    fundamental_results,
                    valuation_results,
                    relative_results,
                    risk_results,
                    raw_fundamentals,
                    favorite_labels,
                    list(st.session_state.get("_speculative_candidates", []) or []),
                )
            elif analysis_section == "Validar" and analysis_detail == "Resultado posterior":
                render_long_horizon_calibration(
                    prepared,
                    summary,
                    backtest,
                    fundamental_results,
                )
            elif analysis_section == "Validar" and analysis_detail == "Evolución del análisis":
                render_page_intro(
                    "VALIDAR MÉTODO",
                    "Evolución del análisis",
                    "Consulta cómo cambiaron el precio y las notas entre revisiones; no es "
                    "un registro de compras y ventas.",
                )
                render_saved_analysis_history(journal, prepared)
            elif (
                analysis_section == "Validar"
                and analysis_detail == "Backtest técnico"
                and not prepared
            ):
                st.info("Actualiza empresas antes de ejecutar una prueba histórica.")
            elif analysis_section == "Validar" and analysis_detail == "Backtest técnico":
                render_page_intro(
                    "VALIDAR MÉTODO",
                    "Backtest técnico",
                    "Simula las reglas sobre datos históricos. Sirve para detectar una "
                    "estrategia frágil; no predice la próxima subida.",
                )
                preferred_backtest = str(
                    st.session_state.get("analysis_ticker", "") or ""
                )
                if preferred_backtest not in prepared:
                    preferred_backtest = next(iter(prepared))
                if st.session_state.get("backtest_select") not in prepared:
                    st.session_state["backtest_select"] = preferred_backtest
                selected_backtest = st.selectbox(
                    "Empresa para la prueba histórica",
                    list(prepared),
                    key="backtest_select",
                    on_change=_sync_analysis_ticker,
                    args=("backtest_select",),
                )
                st.info(
                    "El cálculo se ejecuta automáticamente con el historial ya descargado. "
                    "Cambiar de pestaña no vuelve a consultar el mercado."
                )
                render_backtest(
                    selected_backtest,
                    prepared[selected_backtest],
                    strategy,
                    backtest,
                )

    elif selected_section == "Favoritos":
        if not persistent_journal_enabled():
            st.warning(
                "Los favoritos necesitan almacenamiento persistente. En local se "
                "guardan en SQLite; en la web hay que conectar Supabase."
            )
        elif favorite_storage_error:
            st.error(favorite_storage_error)
            st.info(
                "Ejecuta la versión actual de supabase/schema.sql para crear la "
                "tabla de favoritos."
            )
        else:
            render_favorites_manager(
                journal,
                group_journal,
                private_favorites,
                group_favorites,
                actor_username=authenticated_user.username,
                is_admin=authenticated_user.is_admin,
                favorite_view=favorite_view,
            )

    elif selected_section == "Carteras" and portfolio_section == "Plan de capital":
        render_capital_projection_page(authenticated_user.username)

    elif selected_section == "Carteras":
        if not persistent_journal_enabled():
            st.warning("Las carteras necesitan almacenamiento persistente.")
        else:
            target_journal = journal if portfolio_section == "Privada" else group_journal
            try:
                render_journal(
                    prepared,
                    fundamental_results,
                    opportunity_results,
                    strategy,
                    fx_snapshot,
                    target_journal,
                    view_key="private" if portfolio_section == "Privada" else "group",
                    title=(
                        "Mi cartera privada"
                        if portfolio_section == "Privada"
                        else "Cartera del grupo"
                    ),
                    description=(
                        "Sólo tú puedes consultar y modificar estos movimientos."
                        if portfolio_section == "Privada"
                        else (
                            "Compartida entre Luci, Fer, Xavi y ddriu. Todos pueden "
                            "verla y registrar decisiones."
                        )
                    ),
                    actor_username=authenticated_user.username,
                    shared=portfolio_section == "Grupo",
                    can_delete_all=authenticated_user.is_admin,
                )
            except JournalStorageError as exc:
                st.error(str(exc))
                st.info("Comprueba la conexión con Supabase y vuelve a intentarlo.")

    elif selected_section == "Más":
        if more_section == "Alertas por correo":
            if persistent_journal_enabled():
                render_email_alert_settings(journal)
            else:
                st.warning("Las alertas necesitan almacenamiento persistente.")
        elif more_section == "Administración":
            if persistent_journal_enabled():
                try:
                    render_admin_panel(
                        accounts,
                        prepared,
                        fx_snapshot,
                        authenticated_user.username,
                    )
                except JournalStorageError as exc:
                    st.error(f"No se pudo cargar el panel administrador: {exc}")
            else:
                st.warning("El panel multiusuario necesita almacenamiento persistente.")
        else:
            render_methodology()

    st.divider()
    st.caption(
        "Señales probabilísticas con fines informativos y educativos. No constituyen asesoramiento financiero "
        "ni garantizan resultados futuros."
    )


if __name__ == "__main__":
    run_app()
