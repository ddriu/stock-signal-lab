"""Archive an explicitly requested saved-data report, never quotes or deliveries.

The email schedule is not a data-availability clock. A late job can archive the
latest completed US close without widening SMTP/Arena's execution windows.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

import exchange_calendars
import pandas as pd

from src.daily_digest import (
    _calendar_name, _sessions as _daily_sessions,
    build_daily_score_report, seal_daily_score_report,
)
from src.instruments import resolve_analysis_ticker
from src.morning_review import arena_coverage, coverage_ready, morning, stock_coverage
from src.arena_universe import read_arena_universe_policy
from src.journal import validate_radar_checkpoint_owner
from src.portfolio_snapshot import read_portfolio_scope
from src.storage import GROUP_PORTFOLIO_OWNER
from src.supabase_journal import JournalStorageError

SAVED_CLOSE_REPORT_VERSION = "saved-close-report-v1"
_SNAPSHOT_TICKER_BATCH_SIZE = 25


@dataclass(frozen=True)
class SavedCloseReportResult:
    status: str
    session: str
    report_id: str = ""
    authorized: bool = False
    error_count: int = 0
    eligible_count: int = 0
    valid_count: int = 0
    row_count: int = 0
    unchanged: bool = False


def _clock(reference_time=None) -> pd.Timestamp:
    clock = pd.Timestamp.now(tz="UTC") if reference_time is None else pd.Timestamp(reference_time)
    if pd.isna(clock) or clock.tzinfo is None:
        raise ValueError("El archivo de cierre necesita una hora con zona horaria.")
    return clock.tz_convert("UTC")


def latest_completed_us_session(*, reference_time=None) -> str:
    """Use official exchange closes, including early closes and holidays."""
    clock = _clock(reference_time)
    calendar = exchange_calendars.get_calendar("XNYS")
    session = calendar.date_to_session(pd.Timestamp(clock.date()), direction="previous")
    if calendar.session_close(session) > clock:
        session = calendar.previous_session(session)
    return session.date().isoformat()


def _sessions(session: str, universe: Iterable[str], clock: pd.Timestamp, *, methods=False) -> tuple[str, ...]:
    calendar = exchange_calendars.get_calendar("XNYS")
    day = pd.Timestamp(session)
    result = set()
    for _ in range(5):
        result.add(day.date().isoformat())
        day = calendar.previous_session(day)
    # A US holiday is not necessarily a holiday for the foreign favorites.
    # Reuse the report's own calendar contract, then page the union in <=5 dates.
    seen_calendars = {"XNYS"}
    for ticker in universe:
        name = _calendar_name(ticker)
        if name not in seen_calendars:
            days, _ = _daily_sessions(ticker, session, clock, publication_margin=methods)
            result.update(days)
            seen_calendars.add(name)
    return tuple(sorted(result, reverse=True))


def _symbols(values: Iterable[object]) -> set[str]:
    return {resolve_analysis_ticker(str(value).strip()) for value in values
            if isinstance(value, str) and value.strip()}


def build_saved_close_report(
    snapshots: pd.DataFrame, *, favorite_tickers: Iterable[str],
    held_tickers: Iterable[str] = (), company_names: Mapping[str, object] | None = None,
    reference_time=None,
    arena_universe_policy: Mapping[str, object] | None = None,
    arena_policy_owner: str | None = None,
    include_methods: bool = False,
) -> dict[str, object]:
    """Pure saved-input reconstruction: missing inputs stay N/D and blocked."""
    clock = _clock(reference_time)
    session = latest_completed_us_session(reference_time=clock)
    favorites, held = _symbols(favorite_tickers), _symbols(held_tickers)
    if not favorites | held:
        raise ValueError("No hay favoritas ni posiciones para archivar una revisión.")
    report = build_daily_score_report(
        snapshots, tickers=sorted(favorites | held), held_tickers=held,
        company_names=company_names, favorite_tickers=sorted(favorites),
        as_of=session, reference_time=clock,
        arena_universe_policy=arena_universe_policy, arena_policy_owner=arena_policy_owner,
        include_methods=include_methods,
    )
    # This archive's target is explicitly the completed US close. Foreign and
    # unknown-only universes may have an older/no display anchor; keep every row
    # and its real session unchanged, not a fabricated US observation.
    if report.get("as_of") is not None and report["as_of"] > session:
        raise ValueError("El informe contiene un cierre posterior al objetivo.")
    status = "verified" if report["arena_quality"].get("authorized") is True else "blocked"
    return seal_daily_score_report({**report, "as_of": session, "review_mode": "saved_close_archive",
        "saved_close_report": {"version": SAVED_CLOSE_REPORT_VERSION,
            "source": "persisted_analysis_snapshots", "target_calendar": "XNYS",
            "session": session, "status": status,
            "mail_attempted": False, "arena_activated": False, "operations_validated": False}})


def _owner_frame(frame, owner: str) -> pd.DataFrame:
    if not isinstance(frame, pd.DataFrame):
        raise JournalStorageError("El archivo necesita filas guardadas con formato verificable.")
    if "owner" in frame and not frame["owner"].eq(owner).fillna(False).all():
        raise JournalStorageError("El archivo contiene datos de otro propietario.")
    return frame


def _catalog_for_close(journal, owner):
    favorites_frame = _owner_frame(journal.list_favorites(), owner)
    if not favorites_frame.empty and ("ticker" not in favorites_frame
            or any(not isinstance(value, str) or not value.strip() for value in favorites_frame["ticker"])):
        raise JournalStorageError("Las favoritas contienen un símbolo no verificable.")
    favorites = _symbols(favorites_frame.get("ticker", []))
    names = {str(row["ticker"]): row.get("name") or row["ticker"]
             for row in favorites_frame.to_dict("records") if isinstance(row.get("ticker"), str)}
    latest, positions = read_portfolio_scope(journal)
    held = _symbols(positions.get("ticker", []))
    if not latest.empty:
        held |= _symbols(latest.get("analysis_ticker", []))
        for row in latest.to_dict("records"):
            if isinstance(row.get("analysis_ticker"), str):
                names.setdefault(row["analysis_ticker"], row.get("asset_name") or row["analysis_ticker"])
    return favorites, held, names


def _read_close_snapshots(journal, owner, universe, sessions):
    pages = []
    for date_offset in range(0, len(sessions), 5):
        for offset in range(0, len(universe), _SNAPSHOT_TICKER_BATCH_SIZE):
            page = _owner_frame(journal.list_analysis_snapshots_for_sessions(
                sessions[date_offset:date_offset + 5],
                tickers=tuple(universe[offset:offset + _SNAPSHOT_TICKER_BATCH_SIZE])), owner)
            if page.attrs.get("possibly_truncated"):
                raise JournalStorageError("El archivo de cierre no pudo verificar todo el historial acotado.")
            pages.append(page)
    return pd.concat(pages, ignore_index=True) if pages else pd.DataFrame()


def read_radar_methods(journal, *, favorites, held, reference_time=None, company_names=None):
    """Current market-by-market entries. Only bounded journal reads, no network providers."""
    from src.radar_inputs import published_sessions

    owner = validate_radar_checkpoint_owner(getattr(journal, "owner", None))
    clock = _clock(reference_time)
    universe = sorted(_symbols(favorites) | _symbols(held))
    sessions = published_sessions(universe, clock)
    anchor = max((value for value in sessions.values() if value), default=clock.date().isoformat())
    needed = sorted({day for day in sessions.values() if day})
    snapshots = _read_close_snapshots(journal, owner, universe, needed)
    return build_daily_score_report(snapshots, tickers=universe, held_tickers=held,
        company_names=company_names, as_of=anchor, reference_time=clock, include_methods=True)


def read_group_closing_rows(journal, *, reference_time, exclude=()):
    """Only the opted-in, existing group scope; never attach it to Arena."""
    if getattr(journal, "owner", None) != GROUP_PORTFOLIO_OWNER:
        raise ValueError("No se pudo verificar el alcance del grupo.")
    clock = _clock(reference_time)
    session = latest_completed_us_session(reference_time=clock)
    favorites, held, names = _catalog_for_close(journal, GROUP_PORTFOLIO_OWNER)
    universe = sorted((favorites | held) - set(exclude))
    if not universe:
        return []
    frames = _read_close_snapshots(journal, journal.owner, universe, _sessions(session, universe, clock, methods=True))
    return build_daily_score_report(frames, tickers=universe, held_tickers=held & set(universe), company_names=names,
        as_of=session, reference_time=clock, include_methods=True)["rows"]


def _pinned_arena_close(journal, session, favorites, policy):
    """A later manual Radar refresh must not replace the four models' shared inputs."""
    from src.arena_data_quality import arena_report_authorized

    latest = getattr(journal, "get_latest_daily_score_report", None)
    if not callable(latest):
        return None
    report = latest(for_arena=True)
    if (not isinstance(report, dict) or report.get("as_of") != session
            or report.get("review_mode") != "saved_close_archive"
            or not arena_report_authorized(report, expected_session=session,
                                           owner=journal.owner, universe_policy=policy)):
        return None
    manifest = report["arena_quality"]
    if manifest["favorite_tickers"] != sorted(favorites):
        return None
    return SavedCloseReportResult(status="verified", session=session, report_id=report["report_id"],
        authorized=True, eligible_count=manifest["eligible_count"], valid_count=manifest["valid_count"],
        row_count=len(report["rows"]), unchanged=True)


def archive_saved_close_report(journal, *, reference_time=None, include_methods=False,
                               stock_only=False, defer_incomplete=False) -> SavedCloseReportResult:
    """Read only this journal's universe; append its exact immutable report.

    No preference enumeration, provider download, alert claim, SMTP, simulation,
    portfolio write or Arena request is reachable from this service.
    """
    owner = validate_radar_checkpoint_owner(getattr(journal, "owner", None))
    if owner.lower() in {"anon", "anonymous", "public", GROUP_PORTFOLIO_OWNER}:
        raise ValueError("El archivo necesita un propietario privado explícito.")
    clock = _clock(reference_time)
    session = latest_completed_us_session(reference_time=clock)
    window = morning(session, stock=stock_only) if defer_incomplete else None
    if window and clock < window.start:
        return SavedCloseReportResult(status="pending_review", session=session)
    arena_universe_policy = None if stock_only else read_arena_universe_policy(journal, reference_time=clock)
    favorites, held, names = _catalog_for_close(journal, owner)
    universe = sorted(favorites | held)
    if not universe:
        return SavedCloseReportResult(status="empty", session=session)
    if window and not stock_only:
        pinned = _pinned_arena_close(journal, session, favorites, arena_universe_policy)
        if pinned:
            return pinned
    snapshots = _read_close_snapshots(journal, owner, universe,
                                      _sessions(session, universe, clock, methods=include_methods))
    report = build_saved_close_report(snapshots,
        favorite_tickers=favorites, held_tickers=held, company_names=names, reference_time=clock,
        arena_universe_policy=arena_universe_policy, arena_policy_owner=owner,
        include_methods=include_methods)
    coverage = stock_coverage(report["rows"], favorites) if stock_only else None
    if window and clock < window.cutoff:
        checked, total = ((coverage["checked"], coverage["total"]) if stock_only
                          else arena_coverage(report))
        if not coverage_ready(checked, total) or (not stock_only and not report["arena_quality"]["authorized"]):
            return SavedCloseReportResult(status="pending_review", session=session,
                                          row_count=total, valid_count=checked)
    if stock_only:
        # A Stock digest must never replace a pinned Arena decision baseline or
        # use its authorization as a prerequisite to reach SMTP.
        report = seal_daily_score_report({**report, "review_mode": "stock_close_digest",
            "favorite_coverage": coverage,
            "arena_quality": {**report["arena_quality"], "authorized": False},
            "saved_close_report": {**report["saved_close_report"], "status": "stock_only"}})
    identifier = report["report_id"]
    previous = journal.get_daily_score_report(identifier)
    if previous is not None and previous != report:
        raise JournalStorageError("El informe archivado no conserva su versión exacta.")
    if previous is None and journal.save_daily_score_report(report) != identifier:
        raise JournalStorageError("La identidad del informe archivado no coincide.")
    quality = report["arena_quality"]
    return SavedCloseReportResult(status=report["saved_close_report"]["status"],
        session=session, report_id=identifier, authorized=quality.get("authorized") is True,
        error_count=len(quality.get("errors", [])), eligible_count=quality.get("eligible_count", 0),
        valid_count=quality.get("valid_count", 0), row_count=len(report["rows"]),
        unchanged=previous is not None)
