"""Send the next Arena session after the daily market report has been saved."""

from datetime import date, datetime, timezone
from html import escape
from zoneinfo import ZoneInfo
import os
import re
from time import sleep

import exchange_calendars
import requests

from src.alerts import is_valid_email
from src.arena_data_quality import arena_report_authorized
from src.arena_universe import read_arena_universe_policy
from src.email_sender import load_email_config, send_email
from src.morning_review import arena_coverage, coverage_ready, morning
from src.storage import create_journal

ARENA = "https://ddriu-arena-ia.gabledtapir.chatgpt.site"
RECOVERABLE_PREPARE_CODES = frozenset({
    "model_plan_incomplete", "model_rate_limited", "model_provider_unavailable",
    "lease_busy", "lease_expired", "quotes_unavailable",
    "transport_timeout", "transport_error",
})


class ArenaDigestError(RuntimeError):
    """Safe stage/code only: no recipient, credentials or provider body in CI."""

    def __init__(self, phase, code, http_status=None):
        self.phase, self.code, self.http_status = phase, code, http_status
        self.smtp_accepted = False
        super().__init__(f"Arena {phase}: {code}" + (f" (HTTP {http_status})" if http_status else ""))


def _failure_code(response):
    try:
        body = response.json()
        message = body.get("error", "") if isinstance(body, dict) else ""
    except (ValueError, TypeError):
        message = ""
    if not isinstance(message, str):
        return "http_error"
    # Quality guards are not SMTP failures and must not be blindly retried.
    if message.startswith("Datos de Arena no verificados:"):
        return "quote_data_unverified" if any(code in message for code in (
            "quote_", "previous_close_", "corporate_")) else "report_data_unverified"
    if "error de OpenRouter (402)" in message:
        return "model_provider_payment_required"
    if "error de OpenRouter (429)" in message:
        return "model_rate_limited"
    if re.search(r"error de OpenRouter \(5\d{2}\)", message):
        return "model_provider_unavailable"
    for text, code in (
        ("Hay una ronda pendiente con otro informe.", "report_conflict"),
        ("Las decisiones guardadas no corresponden al informe actualizado.", "report_conflict"),
        ("La Arena está procesando otra ronda.", "lease_busy"),
        ("La sesión de ejecución caducó.", "lease_expired"),
        ("El informe carece de señales válidas o tiene duplicados.", "report_no_signals"),
        ("No se pudieron obtener cotizaciones", "quotes_unavailable"),
        ("Falta cotización", "quotes_unavailable"),
        ("La ronda requiere un informe renovado y una sesión futura.", "report_or_session_not_ready"),
        ("Todavía no está disponible el informe de Streamlit", "report_not_ready"),
        ("La bolsa ya abrió.", "execution_window_closed"),
        ("La temporada está cerrada.", "season_closed"),
    ):
        if text in message:
            return code
    if "Las respuestas válidas quedan guardadas. Puedes reintentar." in message:
        return "model_plan_incomplete"
    return "http_error"


def _arena_mail_body(subject, intro, groups, note, link_label, url):
    """Same short, structured information for HTML and plain-text readers."""
    plain = [subject, *intro, ""]
    blocks = [
        "<!doctype html><html lang='es'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'></head>"
        "<body style='margin:0;color:#17253c;background:#ffffff;font:15px/1.5 Arial,sans-serif'>"
        "<div style='max-width:560px;margin:0 auto;padding:16px'>",
        f"<h1 style='font-size:21px;margin:0 0 8px'>{escape(subject)}</h1>",
        *(f"<p style='margin:4px 0'>{escape(line)}</p>" for line in intro),
    ]
    for name, items in groups:
        plain.extend([name, *(f"  {label}: {value}" for label, value in items), ""])
        blocks.extend(["<div style='border:1px solid #d5e0e9;border-radius:8px;margin:12px 0;padding:10px 12px'>",
                       f"<h2 style='font-size:17px;margin:0 0 4px'>{escape(name)}</h2>",
                       *(f"<p style='margin:4px 0'><strong>{escape(label)}:</strong> {escape(value)}</p>"
                         for label, value in items), "</div>"])
    plain.extend([note, f"{link_label}: {url}"])
    blocks.extend([f"<p>{escape(note)}</p>",
                   f"<p><a href='{escape(url, quote=True)}'>{escape(link_label)}</a></p>",
                   "</div></body></html>"])
    return subject, "\n".join(plain), "".join(blocks)


def _usd(value, *, signed=False):
    amount = f"{value:+.2f}" if signed else f"{value:.2f}"
    return amount.replace(".", ",") + " USD"


def _arena_plan_actions(plan, signals):
    buys, sells = [], []
    reason = None
    for order in plan["orders"]:
        ticker = str(order["ticker"])
        if order["action"] == "buy":
            label = signals.get(ticker)
            buys.append(f"{ticker} ({_usd(order['usd'])})" + (f" · Radar: {label}" if label else ""))
        elif order["action"] == "sell":
            sells.append(ticker)
        else:
            raise ValueError("La orden prevista no tiene una acción válida.")
        if reason is None:
            excerpt = " ".join(str(order.get("reason") or "").split())
            if excerpt:
                reason = (f"Motivo · {ticker}", excerpt if len(excerpt) <= 100 else excerpt[:99].rstrip() + "…")
    actions = []
    if buys:
        actions.append(("Compra", " · ".join(buys)))
    if sells:
        actions.append(("Vende", ", ".join(sells) + " (posición completa en cada valor)"))
    if not actions:
        return [("Mantiene", "Cartera sin órdenes nuevas.")]
    if reason:
        actions.append(reason)
    return actions


def render_digest(digest, *, report=None):
    if digest.get("mode") == "status":
        return render_status_digest(digest)
    opening = datetime.fromisoformat(digest["open_at"]).astimezone(ZoneInfo("Europe/Madrid"))
    subject = f"Arena DDRIU · plan del {opening:%d/%m/%Y}"
    intro = [f"Plan simulado para la apertura del {opening:%d/%m/%Y a las %H:%M} (Madrid).",
             f"Basado en el cierre guardado del {digest['report_day']}."]
    signals = {}
    if report and report.get("arena_quality"):
        manifest = report["arena_quality"]
        pending = (report.get("arena_universe") or {}).get("pending_count", 0)
        eligible = set(manifest["eligible_tickers"])
        required = manifest["required_count"]
        intro.append(f"Radar: {len(eligible)} de {required + pending} disponibles · "
                     f"Pendientes: {pending} · Bloqueados por calidad: {required - len(eligible)}.")
        if not coverage_ready(required, required + pending):
            intro.append("Cobertura parcial: no se alcanzó el 95 % evaluado. Solo se usaron señales verificadas.")
        gaps = [item["ticker"] for item in (report.get("arena_universe") or {}).get("pending", [])]
        if gaps:
            intro.append("Sin verificar: " + ", ".join(gaps[:8]) + (" y más en Radar." if len(gaps) > 8 else "."))
        labels = {"entry_strong": "Entrada fuerte", "entry_candidate": "Candidata",
                  "wait": "Esperar mejor precio"}
        signals = {row["ticker"]: labels.get(row["status"], "Sin lectura")
                   for row in report["rows"] if row["ticker"] in eligible}
        if any(order["action"] == "buy" and order["ticker"] not in signals
               for entry in digest["standings"] for order in entry["plan"]["orders"]):
            raise ArenaDigestError("prepare", "invalid_response")
    groups = [(entry["name"], _arena_plan_actions(entry["plan"], signals)) for entry in digest["standings"]]
    return _arena_mail_body(subject, intro, groups,
        "Órdenes previstas, no ejecutadas; sujetas al efectivo y a los límites de la liga.",
        "Ver planes, carteras y comisiones en Arena", ARENA + "/#decisiones")


def render_status_digest(digest):
    """A missed planning window must not look like a new buy/hold decision."""
    report_day = date.fromisoformat(digest["report_day"])
    subject = f"Arena DDRIU · estado y cierre del {report_day:%d/%m/%Y}"
    last = digest.get("last_session_day")
    intro = ["Resumen de estado. No hay decisiones nuevas: la apertura ya pasó.",
             f"Cierre de Stock Signal Lab: {report_day:%d/%m/%Y}. Última ronda liquidada: {last or 'ninguna'}."]
    groups = [(entry["name"], [("Mercado acumulado", _usd(entry["market_pnl"], signed=True))])
              for entry in digest["standings"]]
    return _arena_mail_body(subject, intro, groups, "Carteras y operaciones exclusivamente simuladas.",
        "Ver clasificación y rondas guardadas en Arena", ARENA + "/")


def send_arena_digest(expected_session=None, *, report_id=None, recovery_summary=False):
    if os.getenv("GITHUB_REPOSITORY_OWNER") != "ddriu" or not os.getenv("GITHUB_ACTIONS"):
        return "omitted_not_deployment"
    journal = create_journal("ddriu")
    if report_id is not None:
        if not isinstance(report_id, str) or re.fullmatch(r"[0-9a-f]{64}", report_id) is None:
            raise ArenaDigestError("report", "invalid_report_identity")
        report = journal.get_daily_score_report(report_id)
    else:
        report = journal.get_latest_daily_score_report()
        if report and report.get("review_mode") == "stock_close_digest":
            report = journal.get_latest_daily_score_report(for_arena=True)
    if not report:
        return "omitted_no_report"
    if report_id is not None and report.get("report_id") != report_id:
        return "omitted_report_identity_mismatch"
    if report.get("review_mode") == "stock_close_digest":
        return "omitted_unverified_report"
    report_day = date.fromisoformat(report["as_of"])
    if expected_session is not None and report_day != expected_session:
        return "omitted_session_mismatch"
    calendar = exchange_calendars.get_calendar("XNYS")
    if not calendar.is_session(report_day):
        return "omitted_nontrading_report"
    session = calendar.next_session(report_day)
    opening, closing = calendar.session_open(session), calendar.session_close(session)
    now = datetime.now(timezone.utc)
    status_only = bool(recovery_summary and now >= opening)
    if now < calendar.session_close(report_day) or (now >= opening and not status_only):
        return "omitted_outside_execution_window"
    window = morning(report_day.isoformat(), stock=False)
    if now < window.start:
        return "pending_morning"
    planning_only = not status_only and now < window.mail
    if status_only:
        from src.saved_close_report import latest_completed_us_session
        if latest_completed_us_session(reference_time=now) != report_day.isoformat():
            return "omitted_stale_status_report"
    # Calendar, coverage, currency and persisted price identities must be
    # verified before even requesting credentials or asking models to plan.
    policy = read_arena_universe_policy(journal, reference_time=now)
    if not arena_report_authorized(report, expected_session=report_day.isoformat(),
                                   owner="ddriu", universe_policy=policy):
        return "omitted_unverified_report"
    # A previous deployment may already have pinned a smaller verified-only
    # universe. Respect the shared baseline but never start it prematurely.
    if (not status_only and now < window.cutoff and report.get("arena_universe")
            and not coverage_ready(*arena_coverage(report))):
        return "pending_coverage"

    config = None if planning_only else load_email_config()
    if not planning_only and (not config.configured or not config.sender_email):
        raise ArenaDigestError("config", "smtp_not_configured")
    try:
        response = requests.post(
            f"{journal.url}/rest/v1/rpc/arena_mail_credentials",
            headers=journal.headers, json={}, timeout=12, allow_redirects=False,
        )
    except requests.Timeout:
        raise ArenaDigestError("credentials", "transport_timeout") from None
    except requests.RequestException:
        raise ArenaDigestError("credentials", "transport_error") from None
    if not response.ok:
        raise ArenaDigestError("credentials", "http_error", response.status_code)
    try:
        settings = response.json()
    except ValueError:
        raise ArenaDigestError("credentials", "invalid_response") from None
    if (not isinstance(settings, dict) or not is_valid_email(settings.get("recipient", ""))
            or not all(isinstance(settings.get(key), str) and settings[key] for key in ("site_token", "job_token"))):
        raise ArenaDigestError("credentials", "invalid_credentials")
    headers = {
        "OAI-Sites-Authorization": "Bearer " + settings["site_token"],
        "X-Arena-Mail-Token": settings["job_token"],
    }

    def arena(payload):
        phase = payload["action"]
        try:
            res = requests.post(ARENA + "/api/arena/daily-mail", headers=headers, json=payload,
                                timeout=145, allow_redirects=False)
        except requests.Timeout:
            raise ArenaDigestError(phase, "transport_timeout") from None
        except requests.RequestException:
            raise ArenaDigestError(phase, "transport_error") from None
        if not res.ok:
            raise ArenaDigestError(phase, _failure_code(res), res.status_code)
        try:
            data = res.json()
        except ValueError:
            raise ArenaDigestError(phase, "invalid_response") from None
        if not isinstance(data, dict) or not isinstance(data.get("status"), str):
            raise ArenaDigestError(phase, "invalid_response")
        return data

    payload = {
        "action": "plan" if planning_only else "prepare",
        "report_day": report_day.isoformat(), "report_id": report["report_id"],
        "session": session.date().isoformat(), "open_at": opening.isoformat(), "close_at": closing.isoformat(),
    }
    if status_only:
        payload = {"action": "summary", "report_day": report_day.isoformat(),
                   "report_id": report["report_id"], "session": report_day.isoformat(),
                   "next_session": session.date().isoformat()}
    data = arena(payload)
    if data["status"] == "accepted":
        return "already_accepted"
    if data["status"] == "paused":
        return "paused_data_quality"
    if data["status"] in {"pending_morning", "pending_coverage"}:
        return data["status"]
    if planning_only and data["status"] == "planned" and "delivery_id" not in data:
        return "planned_without_delivery"
    if planning_only:
        raise ArenaDigestError("plan", "reservation_uncertain")
    if data["status"] != "ready":
        raise ArenaDigestError(payload["action"], "reservation_uncertain")
    if not isinstance(data.get("digest"), dict) or not isinstance(data.get("delivery_id"), str):
        raise ArenaDigestError("prepare", "invalid_response")
    if status_only and (data["digest"].get("mode") != "status"
                        or data["digest"].get("report_day") != report_day.isoformat()):
        raise ArenaDigestError("summary", "invalid_response")
    if not status_only and datetime.now(timezone.utc) >= opening:
        # A long prepare can straddle the opening. Leave the reservation for
        # reconciliation, but never transmit these decisions as today's plan.
        return "omitted_opened_after_prepare"
    digest = data["digest"]
    if not status_only:
        try:
            declared_open = datetime.fromisoformat(digest.get("open_at"))
        except (TypeError, ValueError):
            raise ArenaDigestError("prepare", "invalid_response") from None
        if (digest.get("mode") == "status" or digest.get("report_day") != report_day.isoformat()
                or digest.get("session", payload["session"]) != payload["session"]
                or declared_open.tzinfo is None or declared_open.timestamp() != opening.timestamp()):
            raise ArenaDigestError("prepare", "invalid_response")
    subject, plain, html = render_digest(digest, report=report)
    try:
        receipt = send_email(settings["recipient"], subject, plain, html, config=config)
    except Exception as error:
        receipt = getattr(error, "smtp_receipt", None)
        if receipt is None:
            raise ArenaDigestError("send", "smtp_unconfirmed") from None
    if getattr(receipt, "status", None) != "smtp_accepted":
        raise ArenaDigestError("send", "smtp_unconfirmed")
    confirmation_payload = {"action": "confirm", "session": session.date().isoformat(), "delivery_id": data["delivery_id"]}
    if status_only:
        confirmation_payload.update(session=report_day.isoformat(), delivery_kind="summary")
    try:
        confirmation = arena(confirmation_payload)
    except ArenaDigestError as error:
        error.smtp_accepted = True
        raise
    if confirmation["status"] != "accepted":
        error = ArenaDigestError("confirm", "reservation_uncertain")
        error.smtp_accepted = True
        raise error
    kind = "Resumen de estado de Arena" if status_only else "Correo de decisiones de Arena"
    print(f"{kind} del cierre {report_day.isoformat()} aceptado por Gmail.")
    return "sent"


def _record_status(status):
    """Distinguish an omission from delivery, including in Actions summaries."""
    print(f"Arena: estado={status}.")
    output = os.getenv("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"status={status}\n")
    summary = os.getenv("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write(f"\nArena · estado: `{status}`. No se reenvían resúmenes de Stock Signal Lab.\n")


def main():
    """Separate scheduled stage: a failed Arena must not masquerade as SMTP."""
    import sys
    from src.digest_schedule import daily_digest_session_date
    session = None
    anchored = os.getenv("ARENA_EXPECTED_SESSION", "").strip()
    if anchored:
        try:
            session = date.fromisoformat(anchored)
        except ValueError:
            print("::error::Arena: sesión de origen inválida; no se intenta correo.", file=sys.stderr)
            return 1
    elif os.getenv("GITHUB_EVENT_NAME") == "schedule":
        session = daily_digest_session_date()
        # A late recovery may read an already saved report. Unlike the Stock
        # analysis window, its limit is the actual next exchange opening.
        # send_arena_digest enforces report close < now < next session open.
    for attempt in range(2):
        try:
            options = {}
            identifier = os.getenv("ARENA_REPORT_ID", "").strip()
            if identifier:
                options["report_id"] = identifier
            if os.getenv("ARENA_ALLOW_STATUS_RECOVERY", "").lower() == "true":
                options["recovery_summary"] = True
            status = send_arena_digest(expected_session=session, **options)
            _record_status(status or "completed")
            return 0
        except ArenaDigestError as error:
            if (attempt == 0 and error.phase in {"prepare", "plan"}
                    and error.code in RECOVERABLE_PREPARE_CODES):
                print(f"::warning::Arena pendiente: código={error.code}; un único reintento de preparación. Se conservan las decisiones válidas.", file=sys.stderr)
                sleep(3)
                continue
            _record_status("accepted_unconfirmed" if error.smtp_accepted else
                           "unconfirmed_not_retried" if error.phase == "send" or
                           error.code == "reservation_uncertain" else "pending")
            print(f"::error::Correo Arena pendiente: fase={error.phase}; código={error.code}; HTTP={error.http_status or 'N/D'}. No se reenvían resúmenes de Stock Signal Lab.", file=sys.stderr)
            return 1
        except Exception:
            _record_status("pending")
            print("::error::Correo Arena pendiente: fallo no clasificado; no se publican detalles privados ni se reenvían otros correos.", file=sys.stderr)
            return 1


if __name__ == "__main__":
    raise SystemExit(main())
