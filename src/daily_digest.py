"""One observed, versioned five-session growth report for web and email.

No prices, signals, orders, scores or email are generated here. Saved policy
outputs retain their session, recording time and data-quality limitations.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from html import escape
import hashlib
import json
import math
from urllib.parse import urlsplit

import pandas as pd

from src.analysis_policy import PRIMARY_STRATEGY_ID, decode_policy_note
from src.analysis_data_quality import GROWTH_METRICS
from src.instruments import is_isin_identifier, resolve_analysis_ticker, resolve_company_name
from src.arena_data_quality import build_arena_quality_manifest
from src.arena_universe import resolve_arena_universe
from src.arena_universe_policy import normalize_arena_universe_policy

DIGEST_VERSION = "daily-score-report-v2"
DIGEST_PRESENTATION_VERSION = "compact-mobile-v3"
DIGEST_SCOPE_VERSION = "isin-market-scope-v1"
APP_URL = "https://stock-signal-lab-ddriu.streamlit.app/"
_SUFFIX_CALENDARS = {
    ".MC": "XMAD", ".PA": "XPAR", ".AS": "XAMS", ".DE": "XETR",
    ".F": "XFRA", ".MI": "XMIL", ".HK": "XHKG", ".L": "XLON",
    ".IL": "XLON", ".T": "XTKS", ".TO": "XTSE", ".V": "XTSX",
    ".AX": "XASX", ".SW": "XSWX", ".CO": "XCSE", ".ST": "XSTO",
    ".HE": "XHEL", ".OL": "XOSL", ".IR": "XDUB", ".VI": "XWBO",
    ".WA": "XWAR", ".LS": "XLIS", ".BR": "XBRU", ".SI": "XSES",
    ".KS": "XKRX", ".KQ": "XKRX", ".TW": "XTAI", ".SS": "XSHG",
    ".SA": "BVMF", ".MX": "XMEX", ".NZ": "XNZE", ".TA": "XTAE",
    ".JO": "XJSE", ".IS": "XIST", ".US": "XNYS",
}
_US_SHARE_CLASSES = {"BRK.A", "BRK.B", "BF.A", "BF.B"}
_MISSING_ANALYSIS_REASON = (
    "No hay análisis guardado para esta sesión; primero hay que completar o registrar "
    "la revisión. Esto no acredita un fallo de los fundamentales."
)


def _text(value: object) -> str:
    if value is None:
        return ""
    value = str(value).strip()
    return "" if value.lower() in {"nan", "none", "<na>", "nat"} else value


def _symbol(value: object) -> str:
    try:
        return resolve_analysis_ticker(_text(value))
    except ValueError:
        return ""


def _score(value: object) -> int | float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or not 0 <= number <= 100:
        return None
    return int(number) if number.is_integer() else number


def _day(value: object) -> str | None:
    try:
        result = pd.Timestamp(value)
        return None if pd.isna(result) else result.date().isoformat()
    except (TypeError, ValueError, OverflowError):
        return None


def _canonical(value: object) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def seal_daily_score_report(report: Mapping[str, object]) -> dict[str, object]:
    """Identity covers the exact payload, including any selected alerts."""
    result = {key: value for key, value in report.items() if key != "report_id"}
    result["report_id"] = hashlib.sha256(_canonical(result).encode("utf-8")).hexdigest()
    return result


def _calendar_name(ticker: str) -> str:
    symbol = ticker.upper()
    if is_isin_identifier(symbol):
        return "no_verificado"
    for suffix, calendar in _SUFFIX_CALENDARS.items():
        if symbol.endswith(suffix):
            return calendar
    # Never invent US sessions for a foreign exchange suffix we do not know.
    if "." in symbol and symbol not in _US_SHARE_CLASSES:
        return "no_verificado"
    return "XNYS"


def _utc_clock(value: object | None = None) -> pd.Timestamp:
    clock = pd.Timestamp.now(tz="UTC") if value is None else pd.Timestamp(value)
    if pd.isna(clock) or clock.tzinfo is None:
        raise ValueError("La hora de referencia debe incluir zona horaria.")
    return clock.tz_convert("UTC")


def _session_close(ticker: str, session: str) -> pd.Timestamp | None:
    name = _calendar_name(ticker)
    if name == "no_verificado":
        return None
    try:
        import exchange_calendars as calendars
        close = pd.Timestamp(calendars.get_calendar(name).session_close(pd.Timestamp(session)))
        return close.tz_localize("UTC") if close.tzinfo is None else close.tz_convert("UTC")
    except (ImportError, ValueError, KeyError, TypeError):
        return None


def _sessions(ticker: str, anchor: str, reference_time: object | None = None,
              *, publication_margin=False) -> tuple[list[str], str]:
    name = _calendar_name(ticker)
    if name == "no_verificado":
        return [], name
    try:
        import exchange_calendars as calendars
        end, clock = pd.Timestamp(anchor), _utc_clock(reference_time)
        if publication_margin:
            from src.hourly_market_schedule import DAILY_CLOSE_PUBLICATION_MARGIN
            clock -= DAILY_CLOSE_PUBLICATION_MARGIN
        calendar = calendars.get_calendar(name)
        sessions = calendar.sessions_in_range(end - pd.Timedelta(days=40), end)
        completed = []
        for session in sessions:
            close = _session_close(ticker, session.date().isoformat())
            if close is not None and close <= clock:
                completed.append(session.date().isoformat())
        return completed[-5:][::-1], name
    except (ImportError, ValueError, KeyError, TypeError):
        return [], name


def _quality(policy: Mapping[str, object] | None) -> dict[str, object]:
    if policy is None:
        return {"status": "unknown", "block_entry": True,
                "reasons": [_MISSING_ANALYSIS_REASON]}
    quality = policy.get("data_quality") if policy else None
    if not isinstance(quality, Mapping):
        return {"status": "unknown", "block_entry": True,
                "reasons": ["El análisis guardado no acredita la fecha de los fundamentales; revisar los datos antes de comprar."]}
    reasons = quality.get("reasons", [])
    result = {"status": _text(quality.get("status")) or "unknown",
            "block_entry": quality.get("block_entry") is not False,
            "reasons": [_text(item) for item in reasons if _text(item)] if isinstance(reasons, (list, tuple)) else [],
            "comparability_key": _text(quality.get("comparability_key")),
            "input_version": _text(quality.get("input_version"))[:80]}
    # Only the public, whitelisted provenance assessed by the policy belongs
    # in this report. Never copy the provider's whole info/account payload.
    coverage = quality.get("coverage")
    if isinstance(coverage, Mapping):
        result["coverage"] = {key: coverage.get(key) for key in (
            "applicable", "numeric_metrics", "dated_metrics", "undated_metrics", "missing_metrics")}
    periods = quality.get("metric_periods")
    if isinstance(periods, Mapping):
        result["metric_periods"] = {key: {field: metadata.get(field) for field in (
            "source", "periodicity", "period_end", "filed_at", "comparable")}
            for key, metadata in periods.items() if key in GROWTH_METRICS and isinstance(metadata, Mapping)}
    return result


def daily_score_reading(row: Mapping[str, object]) -> dict[str, object]:
    """Separate engine output from data sufficiency, including saved v1 reports.

    A high raw label is evidence of what the engine calculated, not permission
    to buy. Rendering never upgrades a legacy/pending operational status.
    """
    quality = row.get("quality")
    quality = quality if isinstance(quality, Mapping) else {}
    blocked = (quality.get("block_entry") is not False or _score(row.get("score")) is None
               or _text(row.get("status")) == "review_data")
    raw_reasons = quality.get("reasons")
    reasons = [_text(reason) for reason in raw_reasons if _text(reason)] if isinstance(raw_reasons, (list, tuple)) else []
    if _score(row.get("score")) is None:
        # A display correction for archived reports, not a change to their seal
        # or stored data. The missing analysis must not be blamed on a provider
        # or fundamental metric that may never have been assessed that session.
        reasons = [_MISSING_ANALYSIS_REASON, *(
            reason for reason in reasons
            if reason != _MISSING_ANALYSIS_REASON
            and not reason.startswith("El análisis guardado no acredita la fecha de los fundamentales")
        )]
    if blocked and not reasons:
        reasons = ["Falta una revisión completa con datos fechados; no se confirma una entrada nueva."]
    status = _text(row.get("status"))
    decision = ("Compra no confirmada" if blocked else
                "Revisar antes de ampliar" if row.get("held") and status in {"entry_strong", "entry_candidate"} else
                "Estudiar entrada" if status in {"entry_strong", "entry_candidate"} else
                "Sin entrada nueva")
    return {"signal": _text(row.get("label")) or "Sin señal guardada",
            "verification": "Datos pendientes" if blocked else "Datos suficientes",
            "decision": decision, "blocked": blocked, "reasons": reasons}


def daily_score_sort_key(row: Mapping[str, object]) -> tuple:
    reading = daily_score_reading(row)
    status, raw = _text(row.get("status")), _text(row.get("label"))
    score = _score(row.get("score"))
    priority = (0 if not reading["blocked"] and status == "entry_strong" else
                1 if reading["blocked"] and raw == "Entrada fuerte" and score is not None else
                2 if not reading["blocked"] and status == "entry_candidate" else 3)
    return (not bool(row.get("held")), priority, -(score if score is not None else -1), _text(row.get("ticker")))


def daily_score_coverage(rows: Iterable[Mapping[str, object]]) -> dict[str, int]:
    """Counts of the exact report, not a separate/recomputed recommendation."""
    counts = dict(total=0, with_score=0, missing_score=0, sufficient_data=0, pending_data=0,
                  strong_verified=0, strong_pending=0, candidate_verified=0)
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        counts["total"] += 1
        counts["with_score" if _score(row.get("score")) is not None else "missing_score"] += 1
        reading = daily_score_reading(row)
        counts["pending_data" if reading["blocked"] else "sufficient_data"] += 1
        if reading["blocked"] and row.get("label") == "Entrada fuerte" and _score(row.get("score")) is not None:
            counts["strong_pending"] += 1
        elif not reading["blocked"] and row.get("status") == "entry_strong":
            counts["strong_verified"] += 1
        elif not reading["blocked"] and row.get("status") == "entry_candidate":
            counts["candidate_verified"] += 1
    return counts


def daily_score_overview(rows: Iterable[Mapping[str, object]]) -> dict[str, object]:
    """One read-only coverage explanation shared by the page and email.

    A count among observed scores is not a complete universe result when the
    remaining session analyses are missing. Raw strong signals and verified
    purchase candidacies remain separate, using their existing classification.
    """
    coverage = daily_score_coverage(rows)
    total, available = coverage["total"], coverage["with_score"]
    status = "unavailable" if not available else "partial" if available < total else "complete"
    if not total:
        coverage_text = "Revisión no disponible: no hay empresas incluidas en este informe."
    elif not available:
        coverage_text = (
            f"Revisión no disponible: 0/{total} empresas con nota de la sesión. "
            "La ausencia de análisis no es un recuento de cero oportunidades."
        )
    elif available < total:
        coverage_text = (
            f"Revisión parcial: {available}/{total} empresas con nota de la sesión; "
            "no es un recuento completo del universo."
        )
    else:
        coverage_text = (
            f"Notas disponibles: {available}/{total} empresas de la sesión. "
            "La verificación empresarial se indica por separado."
        )
    if available:
        counts_text = (
            f"Entre las {available} empresas con nota: {coverage['strong_verified']} "
            "entradas fuertes con datos suficientes · "
            f"{coverage['strong_pending']} señales fuertes del motor pendientes de verificar · "
            f"{coverage['candidate_verified']} candidatas con datos suficientes."
        )
    else:
        counts_text = "Entradas fuertes y candidatas: N/D; no hay notas disponibles para medirlas."
    return {"status": status, "coverage": coverage, "coverage_text": coverage_text,
            "counts_text": counts_text, "text": coverage_text + " " + counts_text}


def _identity(policy: Mapping[str, object]) -> str:
    primary, quality = policy["primary"], policy.get("data_quality") or {}
    return _canonical({"version": policy.get("policy_version"), "method": policy.get("snapshot_method"),
        "strategy": primary.get("strategy_id") or primary.get("id"), "profile": primary.get("sector_key"),
        "config": policy.get("config"), "source": policy.get("source"), "currency": policy.get("currency"),
        "fundamentals": quality.get("comparability_key") if isinstance(quality, Mapping) else None})


def _plain_reason(primary: Mapping[str, object]) -> str:
    factors = []
    for key in ("risk_factors", "positive_factors"):
        value = primary.get(key)
        if isinstance(value, (tuple, list)):
            factors.extend(value)
    translations = (
        ("por debajo de la media intermedia", "El precio sigue por debajo de la media de 50 sesiones."),
        ("debajo de la media larga", "El precio está por debajo de la media de 200 sesiones."),
        ("conviene no perseguirla", "El precio se ha alejado de su media corta: esperar una entrada menos exigente."),
        ("por encima de la media intermedia", "El precio mantiene la media de 50 sesiones."),
    )
    for needle, translated in translations:
        if any(needle in str(factor).lower() for factor in factors):
            return translated
    return "La nota resume crecimiento, fuerza del precio y contexto; no mide una probabilidad de ganar."


def _comparison(current: Mapping[str, object], previous: Mapping[str, object] | None) -> tuple[float | int | None, str, str]:
    if previous is None:
        return None, "Falta la revisión de la sesión anterior; no se calcula un cambio diario.", "missing_previous"
    if _identity(current) != _identity(previous):
        return None, "Análisis actualizado: cambió el perfil, la fuente, los datos o las reglas; las notas no son directamente comparables.", "not_comparable"
    now, before = _score(current["primary"].get("score")), _score(previous["primary"].get("score"))
    if now is None or before is None:
        return None, "Faltan notas verificables para comparar estas dos sesiones.", "missing_previous"
    delta = now - before
    if abs(delta) <= 2:
        return delta, "Sin cambios importantes en la puntuación desde la sesión anterior.", "stable"
    changes = []
    for key, label in (("momentum_score", "la fuerza del precio"), ("growth_score", "el crecimiento empresarial"), ("context_score", "el contexto de mercado y riesgo")):
        new, old = _score(current["primary"].get(key)), _score(previous["primary"].get(key))
        if new is not None and old is not None and new != old:
            changes.append((abs(new - old), new - old, f"{'Sube' if new > old else 'Baja'} {label} de {old:g} a {new:g}."))
    relevant = [item for item in changes if (item[1] > 0) == (delta > 0)] or changes
    sentence = max(relevant, default=(0, 0, "Cambió la combinación de factores observados."))[2]
    return delta, sentence, "changed"


def build_daily_score_report(
    snapshots: pd.DataFrame, *, tickers: Iterable[str] | None = None,
    held_tickers: Iterable[str] = (), company_names: Mapping[str, object] | None = None,
    as_of: date | str | None = None, reference_time: object | None = None,
    favorite_tickers: Iterable[str] | None = None,
    arena_exclusions: Mapping[str, str] | None = None,
    arena_universe_policy: Mapping[str, object] | None = None,
    arena_policy_owner: str | None = None,
    include_methods: bool = False,
) -> dict[str, object]:
    """Dated, deterministic observed history; never backfill missing scores."""
    held = {_symbol(value) for value in held_tickers if _symbol(value)}
    names = {_symbol(key): value for key, value in (company_names or {}).items() if _symbol(key)}
    universe = {_symbol(value) for value in tickers if _symbol(value)} if tickers is not None else set()
    source = snapshots.to_dict("records") if isinstance(snapshots, pd.DataFrame) else []
    clock = _utc_clock(reference_time)
    available_dates = [day for row in source if (day := _day(row.get("analyzed_at"))) and day <= clock.date().isoformat()]
    requested_anchor = _day(as_of) if as_of is not None else max(available_dates, default=None)
    if tickers is None:
        universe.update(_symbol(row.get("ticker")) for row in source
            if _symbol(row.get("ticker")) and (day := _day(row.get("analyzed_at")))
            and requested_anchor and day <= requested_anchor)
    universe |= held
    # A US holiday must not hide a completed European session. Conversely an
    # open US session must not be certified just because Europe has closed.
    # Each participant contributes only its own already-completed sessions.
    calendars = {ticker: _sessions(ticker, requested_anchor, clock, publication_margin=include_methods)
                 for ticker in universe} if requested_anchor else {}
    reference_dates = sorted({day for dates, _ in calendars.values() for day in dates}, reverse=True)[:5]
    anchor = reference_dates[0] if reference_dates else None
    seen: dict[tuple[str, str], list[dict[str, object]]] = {}
    for row in source:
        ticker, day = _symbol(row.get("ticker")), _day(row.get("analyzed_at"))
        if not ticker or not day or anchor and day > anchor:
            continue
        if ticker not in universe:
            continue
        policy = decode_policy_note(row.get("note"))
        if policy and (_symbol(policy.get("ticker")) != ticker or _day(policy.get("as_of")) != day):
            policy = None
        if policy and (policy["primary"].get("strategy_id") or policy["primary"].get("id")) != PRIMARY_STRATEGY_ID:
            policy = None
        timestamp = pd.to_datetime(row.get("created_at"), errors="coerce", utc=True)
        close = _session_close(ticker, day)
        if pd.isna(timestamp) or close is None or timestamp < close or timestamp > clock:
            policy = None
        created = timestamp.isoformat() if pd.notna(timestamp) else ""
        seen.setdefault((ticker, day), []).append({"policy": policy, "created": created,
            "id": _text(row.get("id")), "snapshot_id": _text((policy or {}).get("snapshot_id")),
            "price": row.get("price"), "entry_score": _score(row.get("entry_score")),
            "entry_label": _text(row.get("entry_label"))})
    rows, calendar_status = [], "complete"
    for ticker in sorted(universe):
        dates, calendar = calendars.get(ticker, ([], _calendar_name(ticker)))
        if len(dates) != 5:
            calendar_status = "incomplete"
        history, policies, revisions = [], [], 0
        for day in dates:
            observations = seen.get((ticker, day), [])
            observations.sort(key=lambda item: (item["created"], int(item["id"]) if item["id"].isdigit() else -1, item["snapshot_id"]))
            valid = [item for item in observations if item["policy"]]
            if include_methods:
                # A later legacy/company snapshot without a completed-close
                # attestation must not hide a verified analysis of that day.
                verified = [item for item in valid if
                    (item["policy"].get("closed_price_validation") or {}).get("contract") == "completed-daily-v1"]
                valid = verified if verified else valid
            observation = valid[-1] if valid else None
            policy = observation["policy"] if observation else None
            revised = len({item["snapshot_id"] for item in valid}) > 1
            revisions += int(revised)
            history.append({"session": day, "score": _score(policy["primary"].get("score")) if policy else None,
                "snapshot_id": observation["snapshot_id"] if observation else None,
                "recorded_at": (observation["created"] or None) if observation else None, "revised": revised})
            policies.append(policy)
        current = policies[0] if policies else None
        current_observations = seen.get((ticker, dates[0]), []) if dates else []
        selected_observation = next((item for item in reversed(current_observations)
            if current and item["policy"] is current), None)
        raw_price = selected_observation.get("price") if selected_observation else None
        try:
            price = None if isinstance(raw_price, bool) else float(raw_price)
            price = price if price is not None and math.isfinite(price) and price > 0 else None
        except (TypeError, ValueError, OverflowError):
            price = None
        policy_price = (current or {}).get("price")
        price_bound = (price is not None and isinstance(policy_price, (int, float))
            and not isinstance(policy_price, bool) and math.isfinite(policy_price)
            and math.isclose(price, policy_price, rel_tol=1e-9, abs_tol=1e-9))
        primary, quality = current["primary"] if current else {}, _quality(current)
        score = _score(primary.get("score"))
        label = _text(primary.get("status")) or "Sin dato de esta sesión"
        delta, reason, comparison = (_comparison(current, policies[1] if len(policies) > 1 else None) if current else
            (None, "No hay una revisión de crecimiento y momentum guardada para esta sesión.", "no_data"))
        is_held = ticker in held
        blocked = quality["block_entry"] or score is None or primary.get("data_status") != "complete"
        status = "review_data" if blocked else "entry_strong" if label == "Entrada fuerte" else "entry_candidate" if label == "Entrada candidata" else "wait"
        if blocked:
            next_step = "Actualizar y revisar los datos; no interpretar la ausencia de información como una venta."
        elif is_held:
            next_step = ("Revisar la tesis y la exposición: existe una invalidación declarada; contrastar el motivo antes de decidir."
                if bool(current["position"].get("invalidated")) else
                "Revisar precio, peso y riesgo antes de ampliar; una buena entrada no autoriza una compra automática."
                if status.startswith("entry_") else
                "No ampliar por esta señal; revisar la estrategia y el riesgo de la posición, sin vender solo por la nota.")
        elif status.startswith("entry_"):
            next_step = "Candidata a estudiar: confirmar valoración, precio de entrada, próximo evento y tamaño."
        else:
            next_step = "Esperar para una compra nueva; la tendencia todavía no cumple esta estrategia."
        methods = {}
        if include_methods or (current and current.get("closed_price_validation")):
            from src.digest_methods import method_readings
            methods["methods"] = method_readings(current, selected_observation or {},
                session=dates[0] if dates else None, price_bound=price_bound, quality=quality)
            if current and is_held:
                methods["position_review"] = _email_excerpt(current["position"].get("management_reading"))
        rows.append({"ticker": ticker, "company_name": resolve_company_name(ticker, names.get(ticker), current or {}),
            "held": is_held, "score": score, "label": label, "history": history, "change": delta,
            "change_reason": reason, "comparison_status": comparison, "next_step": next_step, "status": status,
            "quality": quality, "chart_comment": _plain_reason(primary) if current else "Sin lectura técnica guardada.",
            "momentum_score": _score(primary.get("momentum_score")), "growth_score": _score(primary.get("growth_score")),
            "context_score": _score(primary.get("context_score")), "session": dates[0] if dates else None,
            "calendar": calendar, "recorded_at": history[0]["recorded_at"] if history else None,
            "primary_data_status": primary.get("data_status"),
            "price": price, "price_session": dates[0] if price is not None and dates else None,
            "price_currency": (current or {}).get("currency"),
            "price_source": "analysis_snapshot" if selected_observation else None,
            "price_identity_verified": price_bound,
            "revision_count": revisions, "source": _text((current or {}).get("source")),
            "policy_version": _text((current or {}).get("policy_version")), "snapshot_id": (current or {}).get("snapshot_id"),
            **methods})
    rows.sort(key=daily_score_sort_key)
    arena_quality, arena_universe = resolve_arena_universe(rows, favorite_tickers=favorite_tickers,
        expected_session=_day(as_of) if as_of is not None else None,
        exclusions=arena_exclusions, policy=arena_universe_policy, owner=arena_policy_owner,
        reference_time=clock.isoformat())
    strict_context = None
    if arena_universe_policy is not None:
        policy = normalize_arena_universe_policy(arena_universe_policy,
            owner=arena_policy_owner, reference_time=clock)
        if policy["mode"] == "strict" and policy["approved_at"] is not None:
            # An explicit return to strict must append a new immutable report,
            # not reuse the pre-consent report ID and leave the old mode latest.
            strict_context = policy
    return seal_daily_score_report({"version": DIGEST_VERSION, "as_of": anchor,
        "session_dates": reference_dates, "calendar_status": calendar_status,
        "arena_quality": arena_quality,
        **({"arena_universe": arena_universe} if arena_universe is not None else {}),
        **({"arena_policy_context": strict_context} if strict_context is not None else {}),
        "rows": rows, "limitations": ["Las notas son salidas observadas del modelo, no probabilidades de beneficio.",
            "No se rellenan sesiones sin análisis ni se mezclan estrategias.",
            "La comparación entre empresas no incorpora comisiones, divisa ni valoración de una operación concreta."]})


def virtual_tracking_lines(value: object) -> list[str]:
    """Render only the sealed virtual summary, without collecting or trading."""
    if not isinstance(value, Mapping):
        return []
    labels = {"updated": "Actualizado", "unchanged": "Sin cambios",
        "waiting_for_signals": "Esperando señales nuevas", "needs_new_activation": "Requiere una activación nueva",
        "partial_error": "Actualización incompleta", "partial_failure": "Actualización incompleta", "error": "Error de actualización",
        "no_activated_experiments": "Sin experimento activado", "no_experiments": "Sin experimento activado",
        "no_activation": "Sin experimento activado",
        "disabled": "Desactivado"}
    status = _text(value.get("status"))

    def count(key):
        raw = value.get(key)
        try:
            numeric = float(raw)
        except (ValueError, TypeError, OverflowError):
            return "N/D"
        return f"{int(numeric)}" if not isinstance(raw, bool) and math.isfinite(numeric) and numeric >= 0 and numeric.is_integer() else "N/D"

    lines = ["Laboratorio virtual · " + labels.get(status, "Estado pendiente de verificar") + ".",
        f"Órdenes nuevas: {count('new_proposals')} propuestas · {count('new_fills')} ejecuciones virtuales. "
        f"Propuestas pendientes para próximas aperturas: {count('pending_proposals')}.",
        "Recuentos de A–D y dos modalidades independientes; no son operaciones de tu cartera real."]
    if status not in {"updated", "unchanged", "waiting_for_signals", "no_activated_experiments", "no_experiments", "no_activation", "disabled"}:
        lines.append("No se confirma una actualización completa del laboratorio; revisa sus incidencias.")
    lines.append(f"Experimentos compatibles: {count('ready_experiments')} · Históricos conservados sin actualizar: {count('preserved_experiments')}.")
    experiments = value.get("experiments")
    for experiment in experiments if isinstance(experiments, (list, tuple)) else ():
        if not isinstance(experiment, Mapping):
            continue
        source = "Crecimiento + momentum" if experiment.get("source") == "growth" else "Técnica original" if experiment.get("source") == "technical" else "Fuente sin verificar"
        cohort = "verificación guardada entonces" if experiment.get("cohort") == "verified" else "motor bruto"
        state = _text(experiment.get("status"))
        if state not in {"updated", "unchanged", "waiting_for_signals"}:
            reason = {"frozen_engine_changed": "versión incompatible", "inconsistent_headers": "configuración incompatible",
                "unsupported_source_or_cohort": "cohorte incompatible", "partial_activation": "activación incompleta",
                "collector_backlog": "recogidas atrasadas", "error": "incidencia de recogida"}.get(state, "estado pendiente de verificar")
            lines.append(f"{source} · {cohort}: registro conservado, no actualizado ({reason}); no se confirman nuevas órdenes de este experimento.")
            continue
        budget = experiment.get("budget_usd")
        try:
            amount = float(budget)
            funding = f" · presupuesto limitado {amount:,.0f} USD" if not isinstance(budget, bool) and math.isfinite(amount) and amount >= 0 else ""
        except (ValueError, TypeError, OverflowError):
            funding = ""
        lines.append(f"{source} · {cohort}{funding}; la modalidad teórica aporta 100 USD por entrada.")
    operations = value.get("operations")
    for item in operations[:5] if isinstance(operations, (list, tuple)) else ():
        if not isinstance(item, Mapping) or item.get("is_real_execution") is not False:
            continue
        event = item.get("event_type")
        if event not in {"order_proposed", "order_filled"} or item.get("side") not in {"buy", "sell"}:
            continue
        action = "Compra" if item["side"] == "buy" else "Venta"
        phase = "propuesta virtual" if event == "order_proposed" else "ejecutada virtualmente"
        model = _text(item.get("strategy")) or "N/D"
        mode = "presupuesto" if item.get("mode") == "budget" else "teórico" if item.get("mode") == "theoretical" else "N/D"
        clock_key = "intended_open_at" if event == "order_proposed" else "executed_at"
        clock = _text(item.get(clock_key)) or "hora N/D"
        detail = f"{action} {_text(item.get('ticker')) or 'instrumento N/D'} · {phase} · modelo {model}/{mode} · {clock}."
        if event == "order_proposed":
            detail += " Sin ejecución ni precio confirmado."
        elif (price := _text(item.get("price_native"))):
            detail += f" Precio registrado: {price} en moneda de cotización."
        lines.append(detail)
    if value.get("operations_preview_truncated") is True:
        lines.append("Vista limitada a cinco órdenes nuevas; consulta el registro completo en la aplicación.")
    lines.append(f"Recogida: {_text(value.get('available_at')) or 'hora N/D'} · "
                 f"Incidencias de proceso: {count('issues')} · Incidencias del registro: {count('ledger_incidents')}.")
    lines.append("Sólo simulación: las propuestas pueden cambiar o quedar sin ejecución; no se envían órdenes al bróker.")
    return lines


def _email_excerpt(value: object, maximum: int = 170) -> str:
    """Bound presentation only; the sealed report retains the full evidence."""
    text = " ".join(_text(value).split())
    if len(text) <= maximum:
        return text
    # Never clip halfway through a qualification/negation and reverse its sense.
    for separator in (". ", "; "):
        first = text.split(separator, 1)[0]
        if len(first) <= maximum:
            return first + ". Más detalle en el informe."
    return "Motivo extenso: consulta la explicación completa antes de decidir."


def _email_delta(row: Mapping[str, object]) -> str:
    if row.get("comparison_status") not in {"changed", "stable"}:
        return "Sin comparación"
    value = row.get("change")
    try:
        change = float(value)
    except (ValueError, TypeError, OverflowError):
        return "Sin comparación"
    if isinstance(value, bool) or not math.isfinite(change) or abs(change) > 100:
        return "Sin comparación"
    return f"{change:+g} puntos" + (" · estable" if row.get("comparison_status") == "stable" else "")


def render_daily_score_email(report: Mapping[str, object], *, app_url: str = APP_URL) -> tuple[str, str, str]:
    """Compact, UTF-8 escaped rendering; no recalculation or transport."""
    url = app_url if urlsplit(app_url).scheme in {"http", "https"} else APP_URL
    date_label = _text(report.get("as_of")) or "sin sesión verificada"
    subject = f"Stock Signal Lab · resumen del cierre {date_label}"
    lines = [subject, "Crecimiento + momentum · las notas no son probabilidades de ganar.", ""]
    blocks = []
    all_rows = [row for row in report.get("rows") or [] if isinstance(row, Mapping)]
    if any("methods" in row for row in all_rows):
        return _render_methods_close_email(report, all_rows, url, subject)
    overview = daily_score_overview(all_rows)["text"]
    lines.extend([overview, "Datos suficientes no equivale a una compra autorizada.", ""])
    blocks.append(f"<p><strong>{escape(overview)}</strong><br>Datos suficientes no equivale a una compra autorizada.</p>")
    virtual_lines = virtual_tracking_lines(report.get("virtual_tracking"))
    if virtual_lines:
        lines.extend(["LABORATORIO VIRTUAL", *virtual_lines, ""])
        blocks.append("<h2>Laboratorio virtual</h2>" + "".join(f"<p>{escape(line)}</p>" for line in virtual_lines))
    pending_strong = sorted((row for row in all_rows
        if daily_score_reading(row)["blocked"] and row.get("label") == "Entrada fuerte"
        and _score(row.get("score")) is not None), key=lambda row: (-float(row["score"]), _text(row.get("ticker"))))
    if pending_strong:
        pending_names = " · ".join(f"{_text(row.get('company_name')) or _text(row.get('ticker'))} ({_text(row.get('ticker'))}): {_score(row.get('score')):g}/100" for row in pending_strong[:3])
        pending_message = "Señales fuertes pendientes: " + pending_names + ". Compra no confirmada; revisar la procedencia y las fechas de los datos."
        lines.extend([pending_message, ""])
        blocks.append(f"<p>{escape(pending_message)}</p>")
    incidents = {item.get("ticker"): item for item in report.get("incidents", []) if isinstance(item, Mapping)}
    positions = {item.get("ticker"): item for item in report.get("positions", []) if isinstance(item, Mapping)}
    alerts, alert_tickers = [], set()
    for alert in report.get("alerts") or []:
        if not isinstance(alert, Mapping):
            continue
        ticker = _symbol(alert.get("ticker"))
        if ticker and ticker not in alert_tickers:
            alerts.append(alert)
            alert_tickers.add(ticker)
    alerts.sort(key=lambda alert: (not bool(alert.get("held")),
        alert.get("kind") not in {"Venta", "Revisión de tesis", "Revisión de riesgo"}))
    other_alerts = alerts[3:]
    alerts = alerts[:3]
    if alerts:
        lines.append("CAMBIOS QUE REVISAR")
        alert_html = []
        for alert in alerts:
            name = resolve_company_name(_symbol(alert.get("ticker")) or "SIN-DATO", alert.get("company_name"))
            title = _text(alert.get("title")) or "Revisar posición"
            reason = _email_excerpt(alert.get("change_reason"))
            step = _text(alert.get("next_step")) or "Revisar la evidencia; no se ejecuta ninguna orden."
            context = " · ".join(filter(None, [_text(alert.get("strategy_label")), _text(alert.get("horizon")),
                _text(alert.get("as_of")), _text(alert.get("data_source")), _text(alert.get("policy_version"))]))
            auxiliary = " · ".join(filter(None, [_text(alert.get("opportunity_status")), _text(alert.get("event_label"))]))
            risks = alert.get("risk_factors")
            risk = _text(risks[0]) if isinstance(risks, (list, tuple)) and risks else ""
            positives = alert.get("positive_factors")
            positive = _text(positives[0]) if isinstance(positives, (list, tuple)) and positives else ""
            incident = incidents.get(alert.get("ticker"), {})
            extra = " · ".join(filter(None, [auxiliary, _email_excerpt(positive),
                _email_excerpt(risk), _email_excerpt(incident.get("reason"))]))
            limitation = _text(alert.get("data_limitations"))
            held = bool(alert.get("held")) or any(row.get("ticker") == alert.get("ticker") and row.get("held") for row in report.get("rows", []))
            scope = "En cartera" if held else "Favorita / posible entrada nueva"
            lines.extend([f"{name} ({_text(alert.get('ticker'))}): {title}. {reason} {step}", scope, context, extra, limitation])
            alert_html.append(f"<li style='margin:0 0 12px'><strong>{escape(name)} ({escape(_text(alert.get('ticker')))}) · {escape(title)}</strong><br>{scope}: {escape(reason)}<br>Siguiente paso: {escape(step)}<br>{escape(extra)}<br><small style='color:#64748b'>{escape(context)} {escape(limitation)}</small></li>")
        blocks.append("<h2 style='font-size:18px'>Cambios que revisar</h2><ul style='padding-left:20px'>" + "".join(alert_html) + "</ul>")
        if other_alerts:
            remaining = f"Otros {len(other_alerts)} avisos en el informe completo: " + ", ".join(_text(item.get("ticker")) for item in other_alerts)
            lines.append(remaining)
            blocks.append(f"<p style='font-size:13px'>{escape(remaining)}</p>")
    # An alert must not consume the score-table quota or hide its company's note.
    eligible = sorted(all_rows, key=daily_score_sort_key)
    displayed = eligible[:5]
    cells = []
    lines.append("PUNTUACIONES Y CAMBIOS")
    for row in displayed:
        name = f"{_text(row.get('company_name'))} ({_text(row.get('ticker'))})"
        score = _score(row.get("score"))
        note = f"{score:g}/100" if isinstance(score, (float, int)) else "sin dato"
        delta = _email_delta(row)
        reading = daily_score_reading(row)
        quality_text = " ".join(reading["reasons"])
        interpretation = f"Motor: {reading['signal']} · {reading['verification']} · {reading['decision']}"
        source = " · ".join(filter(None, [_text(row.get("source")), _text(row.get("session")), _text(row.get("policy_version"))]))
        reason = _email_excerpt(quality_text if reading["blocked"] else row.get("change_reason") or row.get("chart_comment"))
        position, incident = positions.get(row.get("ticker"), {}), incidents.get(row.get("ticker"), {})
        review = " · ".join(filter(None, [_text(position.get("reading")),
            _email_excerpt(position.get("reason")), _text(incident.get("as_of")),
            _text(incident.get("next_step"))]))
        scope = 'En cartera' if row.get('held') else 'Favorita'
        lines.extend([f"{name} · {note} · {delta} · {scope}", interpretation,
            reason, review, source, ""])
        cells.append(f"<tr><td style='padding:10px 8px;border-bottom:1px solid #e2e8f0;vertical-align:top;width:43%;overflow-wrap:anywhere'><strong>{escape(name)}</strong><br><span style='color:#475569'>{escape(note)} · {escape(delta)}</span><br><small>{scope}</small></td><td style='padding:10px 8px;border-bottom:1px solid #e2e8f0;vertical-align:top;overflow-wrap:anywhere'><strong>{escape(reading['decision'])}</strong><br><span>Motor: {escape(reading['signal'])} · {escape(reading['verification'])}</span><br>{escape(reason)}<br>{escape(review)}<br><small style='color:#64748b'>{escape(source)}</small></td></tr>")
    if not displayed and not alerts:
        lines.append("No hay puntuaciones guardadas para esta sesión. No se interpreta como una venta.")
    blocks.append("<h2 style='font-size:18px;margin:18px 0 8px'>Puntuaciones y cambios</h2><p style='font-size:13px;color:#64748b'>Extracto de hasta 5 empresas; primero tu cartera. Cinco sesiones y explicación completa en la aplicación.</p><table role='table' style='width:100%;table-layout:fixed;border-collapse:collapse;font-size:14px;line-height:1.4'><thead><tr><th style='text-align:left;padding:8px'>Empresa · nota</th><th style='text-align:left;padding:8px'>Qué revisar</th></tr></thead><tbody>" + "".join(cells) + "</tbody></table>")
    candidates = [row for row in eligible if not row.get("held")
        and row.get("status") == "entry_strong" and not daily_score_reading(row)["blocked"]][:3]
    lines.extend(["", "POSIBLES ENTRADAS · HASTA TRES"])
    candidate_html = []
    for row in candidates:
        title = f"{_text(row.get('company_name')) or _text(row.get('ticker'))} ({_text(row.get('ticker'))}) · {_score(row.get('score')):g}/100"
        # Keep the condition complete; do not truncate a negation or risk gate.
        condition = _text(row.get("next_step")) or "Confirmar precio, próximo evento, riesgo y tamaño antes de comprar."
        source = " · ".join(filter(None, [_text(row.get("source")), _text(row.get("session"))]))
        lines.extend([title, condition, source])
        candidate_html.append(f"<li style='margin-bottom:10px'><strong>{escape(title)}</strong><br>{escape(condition)}<br><small>{escape(source)}</small></li>")
    if not candidates:
        lines.append("No hay entradas fuertes verificadas en este informe; no equivale a vender tu cartera.")
    blocks.append("<h2 style='font-size:18px'>Posibles entradas · hasta tres</h2>" +
        ("<ul style='padding-left:20px'>" + "".join(candidate_html) + "</ul>" if candidates else
         "<p>No hay entradas fuertes verificadas en este informe; no equivale a vender tu cartera.</p>"))
    used = alert_tickers | {row.get("ticker") for row in displayed}
    pending = [item for ticker, item in incidents.items() if ticker not in used][:max(0, 5 - len(used))]
    if pending:
        lines.append("DATOS PENDIENTES")
        incident_html = []
        for item in pending:
            message = " · ".join(filter(None, [_text(item.get("ticker")), _text(item.get("as_of")), _text(item.get("reason")), _text(item.get("next_step"))]))
            lines.append(message)
            incident_html.append(f"<li>{escape(message)}</li>")
        blocks.append("<h2>Datos pendientes</h2><ul>" + "".join(incident_html) + "</ul>")
    identifier = _text(report.get("report_id"))
    lines.extend([f"Historial completo de {len(all_rows)} empresas: {url}",
        "Una entrada nueva no equivale a mantener o vender una posición existente. No se ejecutan órdenes.",
        f"Informe de puntuaciones: {identifier}"])
    html = "<!doctype html><html lang='es'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'></head><body style='margin:0;padding:12px;background:#ffffff;font-family:Arial,sans-serif;color:#17253c'><div style='max-width:600px;margin:auto;font-size:14px;line-height:1.45'>" + f"<h1 style='font-size:21px;margin:8px 0'>Stock Signal Lab · cierre {escape(date_label)}</h1><p>Crecimiento + momentum · notas sobre 100, no probabilidad de ganar.</p>" + "".join(blocks) + f"<p><a href='{escape(url, quote=True)}'>Ver las {len(all_rows)} empresas y su detalle</a></p><p style='font-size:12px;color:#64748b'>Una mala entrada no obliga a vender lo que ya tienes. No se ejecutan órdenes. Las lecturas de otros enfoques siguen separadas en la aplicación.</p><small style='overflow-wrap:anywhere'>Informe: {escape(identifier)}</small></div></body></html>"
    return subject, "\n".join(lines), html


def _render_methods_close_email(report, rows, url, subject):
    from src.digest_methods import methods_coverage_partial, methods_email

    if methods_coverage_partial(rows):
        subject += " · cobertura parcial"
    lines, blocks = methods_email(rows)
    held = [row for row in rows if row.get("held")]
    if held:
        sample = []
        for row in held[:3]:
            reading = daily_score_reading(row)
            sample.append(f"{row['ticker']} · {row.get('position_review') or reading['decision']} "
                          f"· cierre {row.get('session') or 'N/D'}")
        heading = "Tu cartera · no son entradas nuevas"
        lines.extend([heading, *sample, ""])
        blocks.extend([f"<h2 style='font-size:18px'>{heading}</h2>",
                       "<ul style='padding-left:22px'>" + "".join(
                           f"<li>{escape(line)}</li>" for line in sample) + "</ul>"])
    virtual = virtual_tracking_lines(report.get("virtual_tracking"))
    if virtual:
        lines.extend(["Laboratorio virtual", *virtual, ""])
        blocks.extend(["<h2 style='font-size:17px'>Laboratorio virtual</h2>",
                       "<p>" + "<br>".join(escape(line) for line in virtual) + "</p>"])
    disclaimer = ("Cada método conserva su propia puntuación. Datos incompletos no significan venta. "
                  "No se ejecutan órdenes.")
    identifier = _text(report.get("report_id"))
    lines.extend([disclaimer, "Ver todas las empresas y el informe exacto: " + url, "Informe: " + identifier])
    html = ("<!doctype html><html lang='es'><head><meta charset='utf-8'>"
            "<meta name='viewport' content='width=device-width,initial-scale=1'></head>"
            "<body style='margin:0;font:15px/1.5 Arial,sans-serif'>"
            "<div style='max-width:560px;margin:0 auto;padding:16px'>"
            f"<h1 style='font-size:19px'>{escape(subject)}</h1>" + "".join(blocks)
            + f"<p>{escape(disclaimer)}</p><p><a href='{escape(url, quote=True)}'>Ver todas y el informe exacto</a></p>"
            + f"<small style='overflow-wrap:anywhere'>Informe: {escape(identifier)}</small></div></body></html>")
    return subject, "\n".join([subject, "", *lines]), html
