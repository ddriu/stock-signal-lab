"""Scheduled price and analysis collection. It cannot send mail or run Arena."""
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import logging
import os
from time import monotonic

from src.radar_cycle import scheduled_cycle
from src.storage import GROUP_PORTFOLIO_OWNER, create_journal, load_supabase_config


def _review_owners(owners, deadline, quiet):
    """Give each scope a first turn, then reclaim unused time for long queues."""
    failed = False
    for turn in range(2):
        remaining = []
        for index, name in enumerate(owners):
            budget = (deadline - monotonic()) / (len(owners) - index)
            if budget <= 0:
                print("Radar automático: pendiente por límite de ejecución; continúa en el siguiente intento.")
                return failed
            try:
                with redirect_stdout(quiet), redirect_stderr(quiet):
                    journal = create_journal(name)
                    if journal.owner != name:
                        raise ValueError("Wrong Radar scope")
                    review = scheduled_cycle(journal, time_budget=budget, max_batches=60,
                        now=lambda: datetime.now(timezone.utc))
                # Resume from the journal, never from a stale in-memory queue.
                # A second turn is not a retry of failures or of user-paused work.
                if (turn == 0 and review and review.pending and not review.paused
                        and review.worker is None and review.mode == "analysis"):
                    remaining.append(name)
                    continue
                state = ("sin_lista" if review is None else "pausado_por_usuario" if review.paused
                         else "pendiente" if review.pending
                         else "con_incidencias" if review.retryable else "completo")
                print(f"Radar automático: {state}. Bloques confirmados no se repiten.")
            except Exception as exc:
                print(f"::error::Radar automático: trabajo pendiente ({type(exc).__name__}).")
                failed = True
        owners = remaining
    return failed


def main():
    owner = os.getenv("RADAR_OWNER", "").strip()
    if (os.getenv("GITHUB_ACTIONS") != "true" or not owner
            or owner != os.getenv("GITHUB_REPOSITORY_OWNER") or load_supabase_config() is None):
        print("Radar automático: omitido_sin_ámbito_verificado.")
        return 1
    deadline = monotonic() + 15 * 60
    previous_level = logging.root.manager.disable
    try:
        # Provider libraries can log the private watchlist; keep their stdout
        # and stderr out of this public workflow even on unexpected failures.
        logging.disable(logging.CRITICAL)
        with open(os.devnull, "w", encoding="utf-8") as quiet:
            with redirect_stdout(quiet), redirect_stderr(quiet):
                group = create_journal(GROUP_PORTFOLIO_OWNER)
                preferences = group.list_enabled_alert_preferences()
            owners = [owner, *dict.fromkeys(p.owner for p in preferences if p.owner != owner)]
            if any(p.include_group for p in preferences) and GROUP_PORTFOLIO_OWNER not in owners:
                owners.append(GROUP_PORTFOLIO_OWNER)
            return int(_review_owners(owners, deadline, quiet))
    except Exception as exc:
        print(f"::error::Radar automático: no se pudo comprobar el ámbito ({type(exc).__name__}).")
        return 1
    finally:
        logging.disable(previous_level)


if __name__ == "__main__":
    raise SystemExit(main())
