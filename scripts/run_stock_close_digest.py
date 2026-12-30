"""Independent scheduled delivery from saved, explicitly dated closes."""
from __future__ import annotations

from datetime import datetime, timezone
import os
from time import sleep
from zoneinfo import ZoneInfo

import exchange_calendars
import pandas as pd

from src.alert_runner import _daily_digest_delivery_key
from src.hourly_market_schedule import DAILY_CLOSE_PUBLICATION_MARGIN
from src.morning_review import morning
from src.saved_close_report import archive_saved_close_report, latest_completed_us_session
from src.saved_digest_delivery import send_saved_close_digest
from src.storage import GROUP_PORTFOLIO_OWNER, create_journal, load_supabase_config


MAX_CUTOFF_WAIT_SECONDS = 180
PENDING_AT_CUTOFF = frozenset({"pending_review", "pending_data"})


def closing_target(now):
    clock = pd.Timestamp(now).tz_convert("UTC")
    calendar = exchange_calendars.get_calendar("XNYS")
    session = latest_completed_us_session(reference_time=clock)
    close = calendar.session_close(session)
    local = clock.tz_convert(ZoneInfo("Europe/Madrid"))
    if clock < close + DAILY_CLOSE_PUBLICATION_MARGIN:
        return "pending_publication", session, close
    if (local.date() - close.tz_convert(ZoneInfo("Europe/Madrid")).date()).days > 1:
        return "omitted_no_recent_session", session, close
    return "due", session, close


def deliver_owner(journal, group, *, now, sender=None):
    state, session, _ = closing_target(now)
    if state != "due":
        return state
    preference = journal.get_alert_preferences()
    if preference.owner != journal.owner:
        raise ValueError("Wrong preference scope")
    if not preference.enabled or not preference.email.strip():
        return "omitted_disabled"
    reservation = journal.get_daily_digest_status(_daily_digest_delivery_key(
        journal.owner, preference.email, session))
    if reservation is not None:
        return "accepted_previously" if reservation == "sent" else "unconfirmed_not_retried"

    window = morning(session, stock=True)
    if pd.Timestamp(now) < window.mail:
        return "pending_review"
    archive = archive_saved_close_report(journal, reference_time=now, include_methods=True,
                                         stock_only=True, defer_incomplete=True)
    if archive.status == "pending_review":
        return archive.status
    if not archive.report_id:
        return "omitted_empty_universe"
    if archive.session != session:
        raise ValueError("Stock report does not match the scheduled session")
    result = send_saved_close_digest(journal, report_id=archive.report_id, expected_session=session,
        reference_time=now, sender=sender, scheduled=True, delayed=pd.Timestamp(now) >= window.cutoff,
        group_journal=group if preference.include_group else None)
    if result.status == "already_claimed":
        return "accepted_previously" if result.ledger_status == "sent" else "unconfirmed_not_retried"
    return {"sent": "smtp_accepted", "disabled": "omitted_disabled",
            "uncertain": "unconfirmed_not_retried"}.get(result.status, result.status)


def _record(status, session, *, scope=None):
    # One runner handles several journals. Never infer the primary delivery
    # from an SMTP acceptance in a different scope or log recipient details.
    label = f" · ámbito {scope}" if scope else ""
    print(f"Stock Signal Lab · cierre {session}{label} · estado={status}.")
    path = os.getenv("GITHUB_STEP_SUMMARY")
    if path:
        detail = {
            "pending_review": "Pendiente: revisión o cobertura incompleta; no se ha intentado el envío.",
            "pending_data": "Pendiente: faltan observaciones verificadas para enviar el resumen.",
            "smtp_accepted": "Aceptado por el servidor de correo; no acredita recepción en bandeja.",
            "accepted_previously": "Aceptado en un intento anterior; no se ha reenviado.",
        }.get(status, "Este estado no acredita recepción en bandeja.")
        with open(path, "a", encoding="utf-8") as output:
            output.write(f"\nStock Signal Lab · cierre **{session}**{label} · `{status}`. {detail}\n")


def main():
    clock = datetime.now(timezone.utc)
    if (os.getenv("GITHUB_ACTIONS") != "true" or not os.getenv("GITHUB_REPOSITORY_OWNER")
            or load_supabase_config() is None):
        _record("omitted_unscoped", "N/D")
        return 1
    state, session, _ = closing_target(clock)
    if state != "due":
        _record(state, session)
        return 0
    try:
        group = create_journal(GROUP_PORTFOLIO_OWNER)
        preferences = group.list_enabled_alert_preferences()
    except Exception as exc:
        _record(f"pending_storage_{type(exc).__name__}", session)
        return 1
    if not preferences:
        _record("omitted_no_enabled_recipients", session)
    errors = 0
    cutoff = morning(session, stock=True).cutoff
    primary = os.environ["GITHUB_REPOSITORY_OWNER"]

    def attempt(preference, reference_time):
        nonlocal errors
        scope = "principal" if preference.owner == primary else "adicional"
        try:
            journal = create_journal(preference.owner)
            if journal.owner != preference.owner or journal.owner == GROUP_PORTFOLIO_OWNER:
                raise ValueError("Wrong owner scope")
            status = deliver_owner(journal, group, now=reference_time)
        except Exception as exc:
            status = "pending_error_" + type(exc).__name__
            errors += 1
        else:
            errors += status in {"accepted_unconfirmed", "unconfirmed_not_retried"}
        _record(status, session, scope=scope)
        if status in PENDING_AT_CUTOFF and reference_time >= cutoff:
            print(f"::error::Stock · ámbito {scope} · cierre {session}: sin datos suficientes "
                  "tras el corte. No se ha reservado ni enviado correo.")
            errors += 1
        return status

    deferred = [preference for preference in preferences
                if attempt(preference, clock) in PENDING_AT_CUTOFF]
    # A scheduler can start just before the cutoff and miss the next wake-up.
    # Keep one nearby retry in the same job, only for owners not yet sent.
    if deferred and clock < cutoff:
        remaining = (cutoff - datetime.now(timezone.utc)).total_seconds()
        if remaining <= MAX_CUTOFF_WAIT_SECONDS:
            if remaining > 0:
                sleep(remaining)
            retry_at = datetime.now(timezone.utc)
            retry_state, retry_session, _ = closing_target(retry_at)
            if retry_at >= cutoff and retry_state == "due" and retry_session == session:
                for preference in deferred:
                    attempt(preference, retry_at)
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
