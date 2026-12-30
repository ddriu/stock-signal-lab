"""Scheduled price and analysis collection. It cannot send mail or run Arena."""
from collections import Counter
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime, timezone
import logging
import os
from time import monotonic

from src.radar_cycle import scheduled_cycle
from src.storage import GROUP_PORTFOLIO_OWNER, create_journal, load_supabase_config


def _report_review(review, scope):
    """Queue exhaustion is not full analysis coverage or evidence of delivery."""
    if review is None or review.paused:
        state = "sin_lista" if review is None else "pausado_por_usuario"
        print(f"Radar automático: {state}. Ámbito {scope}.")
        return
    counts = Counter(outcome.status for outcome in review.outcomes.values())
    pending = len(review.pending)
    total = len(review.tickers)
    if pending:
        state = "pendiente"
    elif counts["complete"] < total:
        state = "con_incidencias"
    else:
        state = "completo"
    # Warn in Actions without failing the collector: the downstream workers
    # independently assess their coverage, timing and delivery reservations.
    prefix = "" if state == "completo" else "::warning::"
    print(f"{prefix}Radar automático: {state}. Ámbito {scope}. "
          f"Análisis completos={counts['complete']}/{total}, parciales={counts['partial']}, "
          f"sin datos={counts['no_data']}, pendientes={pending}, obsoletos={counts['stale']}, "
          f"sin guardar={counts['not_saved']}, solo precio={counts['price_only']}. "
          "Bloques confirmados no se repiten.")


def _review_owners(owners, deadline, quiet):
    """Give each scope a first turn, then reclaim unused time for long queues."""
    failed = False
    primary = owners[0]
    for turn in range(2):
        remaining = []
        for index, name in enumerate(owners):
            scope = "principal" if name == primary else "adicional"
            budget = (deadline - monotonic()) / (len(owners) - index)
            if budget <= 0:
                print(f"::warning::Radar automático: pendiente por límite de ejecución. Ámbito {scope}; "
                      "continúa en el siguiente intento.")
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
                _report_review(review, scope)
            except Exception as exc:
                print(f"::error::Radar automático: trabajo pendiente ({type(exc).__name__}). Ámbito {scope}.")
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
