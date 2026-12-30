"""One technical alert on a failed scheduled check; never a digest or a retry."""

import os
import re

from src.email_sender import send_email
from src.storage import load_supabase_config
from src.supabase_journal import SupabaseTradingJournal


REPOSITORY = "ddriu/stock-signal-lab"
OWNER = REPOSITORY.split("/")[0]
CHECKS = {
    "RADAR": "actualización de favoritas",
    "STOCK": "correo de Stock Signal Lab",
    "ARENA": "ronda de Arena",
    "MAIL_ARENA": "correo de Arena",
    "DUPLICATE": "posible duplicado",
    "UNVERIFIED": "evidencia insuficiente",
    "INFRA": "ejecución del supervisor",
}


def _notify(slot, run_id):
    # Never fall back to a local journal or enumerate other accounts.
    config = load_supabase_config()
    if config is None:
        return False
    journal = SupabaseTradingJournal(config.url, config.secret_key, OWNER)
    preference = journal.get_alert_preferences()
    if preference.owner != OWNER or not preference.enabled or not preference.email:
        return False

    # No provider output, addresses or free-form strings enter the message.
    codes = set(os.getenv("SUPERVISOR_CODES", "").split(","))
    detail = (", ".join(text for code, text in CHECKS.items() if code in codes)
              if codes <= CHECKS.keys() else "incidencia sin clasificar")
    link = f"https://github.com/{REPOSITORY}/actions/runs/{run_id}"
    subject = f"Incidencia · Supervisor Stock y Arena · {slot} (Madrid)"
    message = f"Comprobación de las {slot} (Madrid). Revisa: {detail}."
    try:
        receipt = send_email(preference.email, subject, f"{message}\n\nVer ejecución: {link}",
                             f'<p>{message}</p><p><a href="{link}">Ver ejecución en GitHub</a></p>')
    except Exception as error:
        # SMTP DATA can have succeeded even if the connection failed at QUIT.
        receipt = getattr(error, "smtp_receipt", None)
    return getattr(receipt, "status", None) == "smtp_accepted"


def main() -> int:
    slot = os.getenv("SUPERVISOR_SLOT")
    run_id = os.getenv("GITHUB_RUN_ID", "")
    if (os.getenv("GITHUB_ACTIONS") != "true" or os.getenv("GITHUB_REPOSITORY") != REPOSITORY
            or os.getenv("GITHUB_REF") != "refs/heads/main" or os.getenv("GITHUB_EVENT_NAME") != "schedule"
            or os.getenv("GITHUB_RUN_ATTEMPT") != "1" or os.getenv("SUPERVISOR_FAILED") != "true"
            or slot not in {"10:45", "14:30"} or not re.fullmatch(r"[1-9][0-9]{0,19}", run_id)):
        return 0
    try:
        if _notify(slot, run_id):
            print("Supervisor: aviso técnico aceptado por SMTP.")
            return 0
    except Exception:
        # The public runner must not expose provider errors or recipients.
        pass
    print("::error::Supervisor: aviso técnico no confirmado. No se reintentará.")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
