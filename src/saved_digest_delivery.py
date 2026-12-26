"""Deliver a saved closing report without reopening providers or simulations.

This is a distinct, explicitly scoped catch-up path. It does not widen the
normal nightly analysis window and uses the same durable claim as that job.
"""
from __future__ import annotations

from dataclasses import dataclass
from html import escape

from src.alert_runner import _daily_digest_delivery_key
from src.alerts import AlertPreferences
from src.daily_digest import render_daily_score_email
from src.daily_digest_storage import digest_identifier, digest_market_date, normalized_digest_report
from src.email_sender import EmailConfigurationError, load_email_config, send_email
from src.journal import validate_radar_checkpoint_owner
from src.morning_review import stock_gaps
from src.saved_close_report import latest_completed_us_session
from src.storage import GROUP_PORTFOLIO_OWNER


@dataclass(frozen=True)
class SavedDigestDeliveryResult:
    status: str
    session: str
    report_id: str
    smtp_accepted: bool = False
    error_type: str = ""
    ledger_status: str | None = None


def send_saved_close_digest(journal, *, report_id: str, expected_session: str,
                           reference_time=None, sender=None, scheduled=False,
                           delayed=True, group_journal=None) -> SavedDigestDeliveryResult:
    """Send only the exact, latest completed archived close to its enabled owner.

    No recipient override, owner enumeration, provider request, model call,
    notification-state update, simulation or real trade is reachable here.
    Existing reserved/failed/uncertain/sent claims are never released.
    """
    owner = validate_radar_checkpoint_owner(getattr(journal, "owner", None))
    if owner.lower() in {"anon", "anonymous", "public", GROUP_PORTFOLIO_OWNER}:
        raise ValueError("La recuperación necesita un propietario privado explícito.")
    identifier = digest_identifier(report_id)
    session = digest_market_date(expected_session)
    if session != latest_completed_us_session(reference_time=reference_time):
        raise ValueError("La recuperación no corresponde al último cierre completado.")
    preference = journal.get_alert_preferences()
    if not isinstance(preference, AlertPreferences) or preference.owner != owner:
        raise ValueError("Las preferencias no corresponden al propietario.")
    if preference.enabled is not True or not preference.email.strip():
        return SavedDigestDeliveryResult("disabled", session, identifier)
    report = journal.get_daily_score_report(identifier)
    if not isinstance(report, dict):
        raise ValueError("No se encontró la versión exacta del informe guardado.")
    stored_id, stored_session, _ = normalized_digest_report(report)
    archive = report.get("saved_close_report")
    if (stored_id != identifier or stored_session != session
            or report.get("review_mode") not in {"saved_close_archive", "stock_close_digest"}
            or not isinstance(archive, dict) or archive.get("session") != session
            or archive.get("source") != "persisted_analysis_snapshots"):
        raise ValueError("El informe guardado no acredita el cierre solicitado.")
    # Partial coverage stays visible, but an entirely empty/stale saved review
    # must not be sent as zero opportunities or as an updated report.
    rows = report.get("rows", [])
    if not any(isinstance(row, dict) and row.get("session") == session and row.get("snapshot_id")
               and (not scheduled or any(method.get("verified") is True
                    for method in (row.get("methods") or {}).values())) for row in rows):
        return SavedDigestDeliveryResult("pending_data", session, identifier)
    subject, plain, html = render_daily_score_email(report,
        app_url=f"https://stock-signal-lab-ddriu.streamlit.app/?digest={identifier}")
    notice = ((f"Entrega retrasada del cierre {session}. Se recupera el informe guardado; "
               "no es una señal de entrada actual.") if delayed else
              f"Resumen del cierre {session}. Cada mercado conserva su fecha de cierre; no son cotizaciones en vivo.")
    coverage = report.get("favorite_coverage")
    if coverage:
        checked, total = coverage["checked"], coverage["total"]
        notice += (f" Favoritas con análisis verificado en al menos un método: {checked}/{total} compatibles."
                   f" Faltan {total - checked}. Sin mercado compatible: {coverage['unsupported']}.")
        if checked < total:
            _, missing = stock_gaps(rows, report["arena_quality"]["favorite_tickers"])
            if len(missing) == total - checked:
                notice += " Sin verificar: " + ", ".join(sorted(missing)[:8])
                notice += " y más en Radar." if len(missing) > 8 else "."
    if preference.include_group and group_journal is not None:
        from src.digest_methods import methods_email
        from src.saved_close_report import read_group_closing_rows

        group_title = "Comparación de grupo · datos guardados aparte del informe personal"
        try:
            group_rows = read_group_closing_rows(group_journal, reference_time=reference_time,
                exclude={row.get("ticker") for row in rows if isinstance(row, dict)})
            group_lines, group_blocks = methods_email(group_rows) if group_rows else (
                ["Sin valores adicionales del grupo."], ["<p>Sin valores adicionales del grupo.</p>"])
        except Exception:
            group_lines, group_blocks = (["Datos del grupo pendientes; se conserva el informe personal."],
                                         ["<p>Datos del grupo pendientes; se conserva el informe personal.</p>"])
        plain += "\n\n" + group_title + "\n" + "\n".join(group_lines)
        group_html = ("<div style='max-width:560px;margin:0 auto;padding:16px;border-top:1px solid #d5e0e9'>"
                      f"<h2 style='font-size:17px'>{escape(group_title)}</h2>"
                      + "".join(group_blocks) + "</div>")
        html = html.replace("</body>", group_html + "</body>", 1)
    elif preference.include_group:
        # The saved archive is owner-personal. Preserve the preference and be
        # explicit about this recovery's scope instead of reading other users.
        notice += (" Solo incluye tus favoritas y cartera personales: "
                   "la comparación de grupo solicitada no se ha regenerado.")
    if delayed:
        subject += " · entrega retrasada"
    plain = notice + "\n\n" + plain
    # Put the notice at the top even for clients that collapse the subject.
    marker = html.lower().find("<body")
    body_end = html.find(">", marker) if marker >= 0 else -1
    notice_html = ('<p style="max-width:560px;margin:12px auto 0;padding:0 16px;'
                   f'font-size:14px;line-height:1.5"><strong>{escape(notice)}</strong></p>')
    html = (html[:body_end + 1] + notice_html + html[body_end + 1:]
            if body_end >= 0 else notice_html + html)
    transport = sender
    if transport is None:
        # A known missing configuration is not an ambiguous SMTP attempt and
        # must not consume the one durable session claim.
        config = load_email_config()
        if not config.configured or not config.sender_email:
            raise EmailConfigurationError("El transporte del resumen guardado no está configurado.")
        transport = lambda *args: send_email(*args, config=config)
    key = _daily_digest_delivery_key(owner, preference.email, session)
    if not journal.claim_daily_digest(key, session, identifier):
        return SavedDigestDeliveryResult("already_claimed", session, identifier, ledger_status=(
            journal.get_daily_digest_status(key) if scheduled else None))

    error_type = ""
    try:
        receipt = transport(preference.email, subject, plain, html)
    except Exception as exc:
        receipt = getattr(exc, "smtp_receipt", None)
        error_type = type(exc).__name__
    accepted = getattr(receipt, "status", None) == "smtp_accepted"
    status = "sent" if accepted else "uncertain"
    try:
        journal.finish_daily_digest(key, status, error_type=error_type)
        if scheduled and journal.get_daily_digest_status(key) != status:
            raise RuntimeError("No se ha podido confirmar el registro del envío.")
    except Exception as exc:
        return SavedDigestDeliveryResult("accepted_unconfirmed" if accepted else "uncertain",
            session, identifier, accepted, type(exc).__name__)
    return SavedDigestDeliveryResult(status, session, identifier, accepted, error_type)
