"""Audit only: never collect quotes, run models, claim a delivery or send mail."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import os

import exchange_calendars
import requests

from src.alert_runner import _daily_digest_delivery_key
from src.morning_review import MADRID, coverage_ready, morning
from src.storage import load_supabase_config
from src.supervisor_radar import check_radar
from src.supabase_journal import SupabaseTradingJournal

OWNER = "ddriu"
SLOTS = {"45 10 * * 1-5": "10:45", "30 14 * * 1-5": "14:30"}


@dataclass(frozen=True)
class Session:
    day: str
    close: str
    opening: str


def market_session(now, *, probe=False):
    nyse = exchange_calendars.get_calendar("XNYS")
    day = now.astimezone(MADRID).date()
    if not nyse.is_session(day):
        if not probe:
            return None
        day = nyse.date_to_session(day, direction="previous").date()
    return Session(day.isoformat(), nyse.previous_session(day).date().isoformat(),
                   nyse.session_open(day).isoformat())


def _get(journal, resource, **params):
    response = requests.get(f"{journal.url}/rest/v1/{resource}", params=params,
                            headers=journal.headers, timeout=15, allow_redirects=False)
    if response.status_code != 200:
        raise ValueError("No se pudo consultar la evidencia de entrega.")
    return response.json()


def stock_evidence(journal, session):
    pref = journal.get_alert_preferences()
    if pref.owner != OWNER or not pref.enabled or not pref.email.strip():
        raise ValueError("No se puede identificar al destinatario principal.")
    key = _daily_digest_delivery_key(OWNER, pref.email, session.close)
    rows = _get(journal, "daily_digest_deliveries", owner=f"eq.{OWNER}",
                market_date=f"eq.{session.close}", limit=2,
                select="owner,market_date,delivery_key,stock_report_id,status,finished_at")
    if not isinstance(rows, list) or any(row["owner"] != OWNER or
                                         row["market_date"] != session.close for row in rows):
        raise ValueError("Ámbito incorrecto.")
    if not rows:
        return "missing"
    if len(rows) > 1:
        return "duplicate"
    rec = rows[0]
    if rec["delivery_key"] != key:
        return "wrong_recipient"
    if rec["status"] in {"reserved", "failed", "uncertain"}:
        return rec["status"]
    if rec["status"] != "sent" or not rec["finished_at"] or not rec["stock_report_id"]:
        raise ValueError("Confirmación no verificable.")
    evidence = _get(journal, "stock_close_reports", owner=f"eq.{OWNER}",
                    market_date=f"eq.{session.close}", report_id=f"eq.{rec['stock_report_id']}",
                    select="report_id,as_of:report_json->>as_of,mode:report_json->>review_mode")
    if evidence != [{"report_id": rec["stock_report_id"], "as_of": session.close,
                     "mode": "stock_close_digest"}]:
        raise ValueError("El envío no está vinculado al cierre correcto.")
    return "sent"


def arena_evidence(journal, session):
    data = _get(journal, "rpc/supervisor_arena_status", p_session=session.day,
                p_close=session.close, p_open=session.opening)
    if (not isinstance(data, dict)
            or any(type(data[k]) is not int or data[k] < 0 for k in ("decisions", "rounds"))
            or any(type(data[k]) is not bool for k in ("verified", "paused"))
            or any(data[k] not in {None, "reserved", "accepted"} for k in ("normal", "summary"))):
        raise ValueError("Respuesta no verificable.")
    return data


def assess(session, slot, radar, stock, arena):
    """Distinguish a normal coverage wait from a missing, invalid or duplicate claim."""
    issues, waiting = set(), set()
    final = slot == "14:30"
    # Friday's digest was due on Saturday, not on the next trading morning.
    stock_due = final or morning(session.close, stock=True).cutoff.date().isoformat() < session.day
    if not radar.checked or (final and not coverage_ready(radar.checked, radar.total)):
        issues.add("RADAR")
    elif not coverage_ready(radar.checked, radar.total):
        waiting.add("RADAR")

    if stock == "duplicate":
        issues.add("DUPLICATE")
    if stock != "sent":
        (waiting if not stock_due and stock in {"missing", "reserved"} else issues).add("STOCK")

    if arena["rounds"] > 1 or (arena["normal"] and arena["summary"]):
        issues.add("DUPLICATE")
    if not (arena["rounds"] == 1 and arena["verified"] and arena["decisions"] == 4
            and not arena["paused"]):
        invalid = (arena["paused"] or arena["normal"] == "accepted" or arena["summary"]
                   or (arena["rounds"] and not arena["verified"]))
        (issues if final or invalid else waiting).add("ARENA")
    if arena["normal"] != "accepted" or arena["summary"]:
        (issues if final or arena["summary"] else waiting).add("MAIL_ARENA")
    return issues, waiting


def _result(issues, waiting=()):
    codes = ",".join(sorted(issues))
    if os.getenv("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            output.write(f"codes={codes}\n")
    if codes:
        print(f"::error::Supervisor: {codes}. Sin reejecución ni reenvío de informes.")
    elif waiting:
        print("Pendiente dentro de plazo: " + ", ".join(sorted(waiting)))
    else:
        print("Supervisor: comprobación correcta.")
    return int(bool(codes))


def run(now):
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_REF") != "refs/heads/main"
            or os.getenv("GITHUB_REPOSITORY") != f"{OWNER}/stock-signal-lab"):
        raise ValueError("Ámbito incorrecto.")
    event = os.getenv("GITHUB_EVENT_NAME")
    probe = event == "push"
    if not probe and event != "schedule":
        raise ValueError("Evento desconocido.")
    slot = "14:30" if probe else SLOTS[os.environ["SUPERVISOR_SCHEDULE"]]
    session = market_session(now, probe=probe)
    if not session:
        print("XNYS sin sesión. Sin acceso a datos ni avisos.")
        return 0
    if not probe and slot == "10:45" and now.astimezone(MADRID).strftime("%H:%M") >= "14:30":
        print("Turno matinal sobrepasado: corresponde el control final.")
        return 0
    config = load_supabase_config()
    if not config:
        raise ValueError("Sin conexión de supervisión.")
    journal = SupabaseTradingJournal(config.url, config.secret_key, OWNER)
    radar = check_radar(journal, now)
    stock = stock_evidence(journal, session)
    arena = arena_evidence(journal, session)
    issues, waiting = assess(session, slot, radar, stock, arena)
    if probe:
        # Connectivity test only: the session can be incomplete on deploy.
        print("Diagnóstico de despliegue: lecturas Radar, Stock y Arena verificadas. Sin avisos.")
        return 0
    print(f"Supervisor {slot} Madrid · sesión {session.day} · cierre {session.close}")
    print(f"Radar: {radar.complete} completas, {radar.partial} parciales, {radar.missing} sin datos,"
          f" {radar.pending} pendientes y {radar.stale} obsoletas de {radar.total} compatibles;"
          f" {radar.unsupported} sin cobertura.")
    print(f"Stock: {stock}. Arena: {arena['rounds']} ronda(s), {arena['decisions']}/4 decisiones,"
          f" correo={arena['normal'] or 'sin reserva'}, resumen={arena['summary'] or 'sin reserva'}.")
    return _result(issues, waiting)


def main(*, now=None):
    try:
        return run(now or datetime.now(timezone.utc))
    except Exception:
        # Errors may contain request headers, account identifiers or private bodies.
        return _result({"UNVERIFIED"})


if __name__ == "__main__":
    raise SystemExit(main())
