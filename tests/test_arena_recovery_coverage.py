"""Reproduce the overnight coverage gap without a provider, mail or models."""
from src.arena_universe_policy import build_arena_universe_policy
from src.saved_close_report import archive_saved_close_report
from test_saved_close_report import Journal, observation


def test_recovery_uses_only_snapshots_visible_at_each_cutoff():
    day = "2026-12-21"
    us = [f"US{i:03}" for i in range(138)]
    foreign = [f"EU{i:03}.MC" for i in range(35)] + ["A.ZZ", "B.ZZ"]
    # All rows are in the same fixture, including intraday observations and
    # the 74 post-cutoff recoveries. Neither can certify the early report.
    rows = [observation(t, day, created=day + "T17:10:00Z") for t in foreign[:18]]
    rows.append(observation(us[0], day, created="2026-12-22T02:11:00Z"))
    rows.extend(observation(t, day, score=70, created=day + "T20:55:00Z") for t in us[1:])
    rows.extend(observation(t, day, created="2026-12-22T08:47:00Z") for t in us[1:75])
    journal = Journal(favorites=us + foreign, observations=rows)
    policy = build_arena_universe_policy(journal.owner, "verified_only",
        approved_at="2026-12-15T13:08:00Z", reference_time="2026-12-21T18:00:00Z")
    journal.get_arena_universe_policy = lambda: policy

    for clock, scored, verified in (("06:51", 19, 1), ("08:50", 93, 75)):
        result = archive_saved_close_report(journal, include_methods=True,
            reference_time=f"2026-12-22T{clock}:00Z")
        report = journal.archived[result.report_id]
        assert result.session == day and result.row_count == 175
        assert sum(row["score"] is not None for row in report["rows"]) == scored
        assert report["arena_universe"]["required_count"] == 138
        assert report["arena_universe"]["pending_count"] == 138 - verified
        assert report["arena_quality"]["eligible_tickers"] == us[:verified]
        assert result.authorized and result.valid_count == verified
    assert [r["arena_quality"]["valid_count"] for r in journal.archived.values()] == [1, 75]
