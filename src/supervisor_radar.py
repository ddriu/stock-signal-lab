"""Read-only Radar coverage, not the coverage of an archived Stock email."""
from collections import Counter
from dataclasses import dataclass
from datetime import datetime

import pandas as pd

from src.hourly_market_schedule import _calendar_name
from src.instruments import resolve_analysis_ticker
from src.journal import validate_radar_checkpoint_owner
from src.radar_inputs import published_sessions
from src.radar_review import RadarReview


@dataclass(frozen=True)
class RadarCoverage:
    total: int
    unsupported: int
    complete: int
    partial: int
    missing: int
    stale: int
    pending: int

    @property
    def checked(self) -> int:
        return self.complete + self.partial


def check_radar(journal, now: datetime) -> RadarCoverage:
    """Inspect saved outcomes for current favorites only, using each venue's clock.

    A venue may have rolled over since the US close, or stayed closed on a
    local holiday. The queue's start time proves neither freshness nor coverage.
    """
    owner = validate_radar_checkpoint_owner(journal.owner)
    frame = journal.list_favorites()
    if (not isinstance(frame, pd.DataFrame) or "ticker" not in frame
            or any(not isinstance(t, str) or not t.strip() for t in frame["ticker"])
            or ("owner" in frame and not frame["owner"].eq(owner).fillna(False).all())):
        raise ValueError("No se pudo verificar la lista de favoritas del Radar.")
    favorites = {resolve_analysis_ticker(t) for t in frame["ticker"]}
    supported = {t for t in favorites if _calendar_name(t) is not None}
    expected = published_sessions(supported, now)
    review = RadarReview.from_checkpoint(journal.get_radar_review_checkpoint())
    counts = Counter()
    for ticker, session in expected.items():
        outcome = review.outcomes.get(ticker) if review else None
        if outcome is None:
            counts["pending"] += 1
        elif (not session or not review.sessions or review.sessions.get(ticker) != session
              or outcome.status == "stale" or (outcome.price_date and outcome.price_date != session)):
            counts["stale"] += 1
        elif (review.mode == "analysis" and outcome.status in {"complete", "partial"}
              and outcome.price_verified and outcome.snapshot_id):
            counts[outcome.status] += 1
        else:
            counts["missing"] += 1
    return RadarCoverage(total=len(supported), unsupported=len(favorites) - len(supported),
                         complete=counts["complete"], partial=counts["partial"],
                         missing=counts["missing"], stale=counts["stale"], pending=counts["pending"])
