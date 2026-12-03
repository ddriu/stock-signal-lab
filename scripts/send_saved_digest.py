"""Explicit owner-scoped catch-up of an exact saved close; no market downloads."""
from __future__ import annotations

import os
import sys

from src.saved_close_report import archive_saved_close_report
from src.saved_close_report import latest_completed_us_session
from src.saved_digest_delivery import send_saved_close_digest
from src.storage import create_journal


def main() -> int:
    owner = os.getenv("REPORT_OWNER", "").strip()
    repository_owner = os.getenv("GITHUB_REPOSITORY_OWNER", "").strip()
    expected_session = os.getenv("SAVED_DIGEST_EXPECTED_SESSION", "").strip()
    if not owner or owner != repository_owner:
        print("::error::La recuperación necesita propietario explícito y sesión esperada.", file=sys.stderr)
        return 1
    try:
        if not expected_session:
            expected_session = latest_completed_us_session()
        journal = create_journal(owner)
        if getattr(journal, "owner", None) != owner:
            raise ValueError("Mismatched report owner")
        identifier = os.getenv("SAVED_DIGEST_REPORT_ID", "").strip()
        if not identifier:
            archived = archive_saved_close_report(journal)
            if archived.session != expected_session or not archived.report_id:
                raise ValueError("El cierre disponible no coincide con el solicitado.")
            identifier = archived.report_id
        result = send_saved_close_digest(journal, report_id=identifier,
            expected_session=expected_session)
    except Exception as exc:
        print(f"::error::No se pudo recuperar el resumen guardado ({type(exc).__name__}). "
              "No se han liberado reservas ni reenviado intentos previos.", file=sys.stderr)
        return 1
    print(f"Resumen guardado: estado={result.status}; sesión={result.session}. "
          "Sin proveedores, modelos ni operaciones.")
    return 0 if result.status in {"sent", "already_claimed", "disabled", "pending_data"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
