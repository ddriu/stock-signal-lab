"""One bounded Radar pass on a scheduled wake-up, without mail or models."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timedelta, timezone
import logging
import os
from time import monotonic, sleep

import exchange_calendars

from scripts.run_arena_data import _authorized_saved_report, _target_session
from scripts.run_stock_close_digest import closing_target
from src.alert_runner import _daily_digest_delivery_key
from src.hourly_market_schedule import DAILY_CLOSE_PUBLICATION_MARGIN
from src.radar_cycle import scheduled_cycle
from src.radar_review import RadarReview
from src.storage import create_journal, load_supabase_config


def recover(owner, channel, *, clock, timer=monotonic, wait=sleep):
    now = clock()
    calendar = exchange_calendars.get_calendar("XNYS")
    if channel == "stock":
        status, session, _ = closing_target(now)
        if status != "due":
            return status
    elif channel == "arena":
        # A Friday close can still be actionable before Monday's opening,
        # even though Stock's delivery window has already expired.
        session = _target_session(now)
        if not session:
            return "fuera_de_ventana"
        if now < calendar.session_close(session) + DAILY_CLOSE_PUBLICATION_MARGIN:
            return "pending_publication"
    else:
        raise ValueError("Unknown report")
    opening = calendar.session_open(calendar.next_session(session))
    # Leave the actual delivery/decision steps time to run. They check their
    # own calendars again and can still issue a labelled late status.
    budget = min(360, (opening - now - timedelta(minutes=10)).total_seconds())
    if budget <= 0:
        return "fuera_de_ventana"
    deadline = timer() + budget
    journal = create_journal(owner)
    if journal.owner != owner:
        raise ValueError("Wrong Radar scope")
    if channel == "stock":
        pref = journal.get_alert_preferences()
        if pref.owner != owner or not pref.enabled or not pref.email.strip():
            return "desactivado"
        key = _daily_digest_delivery_key(owner, pref.email, session)
        if journal.get_daily_digest_status(key) is not None:
            return "ya_reservado"
    elif _authorized_saved_report(journal, session, now, closing_worker=True) is not None:
        return "informe_fijado"

    # A parallel scheduled collector owns any active lease. Let it finish,
    # reading only its checkpoint; never force a second review or steal work.
    while timer() < deadline:
        review = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
        if not review or not review.busy(clock()):
            break
        wait(min(10, max(0, deadline - timer())))
    remaining = deadline - timer()
    if remaining <= 0:
        return "pendiente"
    result = scheduled_cycle(journal, now=clock, time_budget=remaining, max_batches=60)
    if result and result.paused:
        return "pausado"
    if not result or result.pending:
        return "pendiente"
    return "parcial" if result.retryable else "completo"


def main():
    owner = os.getenv("RADAR_OWNER", "").strip()
    channel = os.getenv("RADAR_REPORT")
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_EVENT_NAME") != "schedule"
            or os.getenv("GITHUB_REF") != "refs/heads/main" or channel not in {"stock", "arena"}
            or not owner or owner != os.getenv("GITHUB_REPOSITORY_OWNER")
            or load_supabase_config() is None):
        return 0
    previous = logging.root.manager.disable
    try:
        logging.disable(logging.CRITICAL)
        with open(os.devnull, "w", encoding="utf-8") as quiet:
            with redirect_stdout(quiet), redirect_stderr(quiet):
                result = recover(owner, channel, clock=lambda: datetime.now(timezone.utc))
    except Exception as exc:
        print(f"::warning::Recuperación de Radar no completada ({type(exc).__name__}).")
        return 1
    finally:
        logging.disable(previous)
    print(f"Radar previo al informe: {result}. Solo se utilizan datos guardados y verificados.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
