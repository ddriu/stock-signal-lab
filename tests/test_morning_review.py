"""Replay December timing and counts, never real tickers or services."""
from datetime import timedelta

import pandas as pd
import pytest

from scripts import run_arena_data, send_arena_digest as arena
from scripts.run_stock_close_digest import deliver_owner
from src.alerts import normalize_alert_preferences
from src.analysis_policy import decode_policy_note, encode_policy_note
from src.arena_data_quality import arena_report_authorized
from src.arena_universe_policy import build_arena_universe_policy
from src.journal import TradingJournal
from src.morning_review import arena_coverage, coverage_ready, morning, stock_coverage
from src.saved_close_report import archive_saved_close_report, build_saved_close_report
from test_arena_digest import mail_case, response  # simulated transport, no network
from test_radar_close_circuit import _observation
from test_saved_close_report import Journal

DAY = "2026-12-23"
US = [f"US{i:03}" for i in range(138)]
OTHER = [f"EU{i:03}.MC" for i in range(35)] + ["A.ZZ", "B.ZZ"]
HELD = [f"H{i:03}" for i in range(8)]


def snapshot(ticker, *, blocked=False, recovered=False, partial=False, day=DAY):
    row = _observation(ticker, day=day)
    if recovered:
        row["created_at"] = "2026-12-24T07:23:21Z"
    policy = decode_policy_note(row["note"])
    policy["primary"].update(growth_score=60, momentum_score=59, context_score=55)
    if ticker.endswith(".MC"):
        policy["currency"] = "EUR"
    if blocked:
        policy["data_quality"].update(block_entry=True, status="blocked")
    if partial:
        policy["primary"].update(data_status="partial", score=None)
        policy["comparative"].update(data_status="partial")
    return {**row, "note": encode_policy_note("QA", policy)}


def journal_for(tickers, rows, *, owner="synthetic-a"):
    journal = Journal(owner=owner, favorites=tickers, observations=rows)
    policy = build_arena_universe_policy(journal.owner, "verified_only",
        approved_at="2026-12-15T13:08:00Z", reference_time=DAY + "T22:00:00Z")
    journal.get_arena_universe_policy = lambda: policy
    return journal


def at(clock):
    return f"2026-12-24T{clock}:00Z"


def scheduled(journal, clock, stock):
    return archive_saved_close_report(journal, reference_time=at(clock),
        stock_only=stock, include_methods=True, defer_incomplete=True)


def test_december_recovery_does_not_freeze_early_subset_or_count_extra_holdings(
        tmp_path, mail_case, monkeypatch):
    # 95 analyses, 11 US vetoes, plus 58 later US observations (4 partial).
    # The two further price-only recoveries cannot certify analyses.
    rows = [snapshot(t, blocked=t in US[60:71]) for t in US[:71] + OTHER[:24] + HELD]
    rows.extend(snapshot(t, recovered=True, partial=t in US[125:129]) for t in US[71:129])
    journal = journal_for(US + OTHER, rows, owner="ddriu")
    journal.open_positions = lambda: pd.DataFrame({"ticker": HELD})
    early = build_saved_close_report(journal.observations, favorite_tickers=US + OTHER,
        held_tickers=HELD, reference_time=at("06:23"), include_methods=True,
        arena_universe_policy=journal.get_arena_universe_policy(), arena_policy_owner=journal.owner)
    assert len(early["rows"]) == 183
    assert stock_coverage(early["rows"], US + OTHER) == {"checked": 95, "total": 173, "unsupported": 2}
    assert arena_coverage(early) == (71, 138)
    assert early["arena_quality"]["eligible_count"] == 60
    for stock in (True, False):
        for clock in ("06:23", "07:24", "07:30"):
            assert scheduled(journal, clock, stock).status == "pending_review"
    for stock, clock, counts in ((True, "08:00", (153, 173)), (False, "08:15", (125, 138))):
        result = scheduled(journal, clock, stock)
        assert result.status == "pending_review"
        assert (result.valid_count, result.row_count) == counts
        assert scheduled(journal, "12:29", stock).status == "pending_review"
    assert not journal.archived
    stock = scheduled(journal, "12:30", True)
    plan = scheduled(journal, "12:30", False)
    assert stock.report_id != plan.report_id and not stock.authorized and plan.authorized
    assert journal.archived[stock.report_id]["favorite_coverage"] == {
        "checked": 153, "total": 173, "unsupported": 2}
    assert arena_coverage(journal.archived[plan.report_id]) == (125, 138)
    assert set(journal.archived[plan.report_id]["arena_quality"]["eligible_tickers"]) == (
        set(US[:60]) | set(US[71:125]))

    # Exercise both real renderers against those exact synthetic archives.
    # Stock uses SQLite claims. The Arena Worker contract is simulated here,
    # including its acknowledgment on a repeated call (tested in JS too).
    db = TradingJournal(tmp_path / "december.sqlite", owner=journal.owner)
    db.save_alert_preferences(normalize_alert_preferences(owner=db.owner, enabled=True,
        email="synthetic@example.invalid", include_group=False))
    for method in ("get_alert_preferences", "save_daily_score_report", "get_daily_score_report",
                   "get_daily_digest_status", "claim_daily_digest", "finish_daily_digest"):
        setattr(journal, method, getattr(db, method))
    for report in journal.archived.values():
        db.save_daily_score_report(report)
    mail_case.now = pd.Timestamp(at("12:30")).to_pydatetime()
    mail_case.digest.update(report_day=DAY, open_at="2026-12-24T14:30:00Z")
    mail_case.journal.get_daily_score_report = db.get_daily_score_report
    mail_case.journal.get_arena_universe_policy = journal.get_arena_universe_policy
    monkeypatch.setattr(arena, "arena_report_authorized", arena_report_authorized)
    for stock_status, arena_status in [("smtp_accepted", "sent"), ("accepted_previously", "already_accepted")]:
        assert deliver_owner(journal, None, now=mail_case.now, sender=arena.send_email) == stock_status
        assert arena.send_arena_digest(report_id=plan.report_id) == arena_status
        mail_case.prepare = response({"status": "accepted"})
    assert len(mail_case.messages) == 2
    assert "153/173 compatibles" in mail_case.messages[0][0][2]
    assert "114 de 138 disponibles" in mail_case.messages[1][0][2]
    assert mail_case.posts[1][1]["json"]["close_at"] == "2026-12-24T18:00:00+00:00"


def test_dec30_radar_fanout_then_staggered_wakeups_preserve_one_delivery_per_channel(
        tmp_path, monkeypatch, mail_case):
    # 175 favorites + 8 positions: 154 complete, 4 partial, 25 unavailable.
    # All times below are Madrid wall times. No live journal, models or mail.
    day = "2026-12-29"
    rows = [snapshot(t, day=day, partial=t in US[125:129])
            for t in US[:129] + OTHER[:24] + HELD[:5]]
    journal = journal_for(US + OTHER, rows, owner="ddriu")
    journal.open_positions = lambda: pd.DataFrame({"ticker": HELD})
    db = TradingJournal(tmp_path / "dec30.sqlite", owner=journal.owner)
    db.save_alert_preferences(normalize_alert_preferences(owner=db.owner, enabled=True,
        email="synthetic@example.invalid", include_group=False))
    for method in ("get_alert_preferences", "save_daily_score_report", "get_daily_score_report",
                   "get_daily_digest_status", "claim_daily_digest", "finish_daily_digest",
                   "get_latest_daily_score_report"):
        setattr(journal, method, getattr(db, method))
    monkeypatch.setenv("ARENA_DATA_OWNER", journal.owner)
    monkeypatch.setenv("ARENA_CLOSE_CIRCUIT", "true")
    monkeypatch.setattr(run_arena_data, "create_journal", lambda owner: journal)
    outputs = []
    monkeypatch.setattr(run_arena_data, "_stage_output", lambda **values: outputs.append(values))
    monkeypatch.setattr(arena, "arena_report_authorized", arena_report_authorized)
    mail_case.journal.get_daily_score_report = db.get_daily_score_report
    mail_case.journal.get_arena_universe_policy = journal.get_arena_universe_policy
    mail_case.digest.update(report_day=day, open_at="2026-12-30T14:30:00Z")
    mail_case.prepare = response({"status": "ready", "delivery_id": "d" * 64, "digest": mail_case.digest})

    def clock(hm):
        return pd.Timestamp(f"2026-12-30T{hm}:00+01:00").to_pydatetime()

    def stage(hm):
        mail_case.now = clock(hm)
        assert run_arena_data.main(now=mail_case.now) == 0
        return outputs[-1]

    def stock(hm):
        return deliver_owner(journal, None, now=clock(hm), sender=arena.send_email)

    # Stock and Arena are woken independently by Radar before the cutoff.
    assert stock("12:13") == "pending_review"
    assert stage("12:13")["status"] == "pending_review"
    assert not mail_case.messages and not mail_case.posts
    assert db.get_latest_daily_score_report(for_arena=True) is None

    # Missing 13:30 on both schedules need not lose the entire day.
    assert stock("13:47") == "smtp_accepted"
    assert db.get_latest_daily_score_report(for_arena=True) is None
    ready = stage("13:53")
    assert ready["status"] == "ready" and ready["report_session"] == day
    assert arena.send_arena_digest(report_id=ready["report_id"], recovery_summary=True) == "sent"
    mail_case.prepare = response({"status": "accepted"})
    assert stock("14:17") == "accepted_previously"
    assert stage("14:23") == ready
    assert arena.send_arena_digest(report_id=ready["report_id"], recovery_summary=True) == "already_accepted"
    assert stock("16:17") == "accepted_previously"
    assert stage("16:35") == {**ready, "status": "status_only"}
    # Worker reports the earlier decision-mail claim to a late status request.
    mail_case.summary = response({"status": "accepted"})
    assert arena.send_arena_digest(report_id=ready["report_id"], recovery_summary=True) == "already_accepted"
    assert [kw["json"]["action"] for _, kw in mail_case.posts if "action" in kw["json"]] == [
        "prepare", "confirm", "prepare", "summary"]
    assert len(mail_case.messages) == 2
    assert "153/173 compatibles" in mail_case.messages[0][0][2]
    assert "cobertura parcial" in mail_case.messages[0][0][1]


@pytest.mark.parametrize("stock,clock", [(True, "08:00"), (False, "08:15")])
def test_at_95_percent_only_actual_favorites_of_the_right_session_count(stock, clock):
    rows = [snapshot(t) for t in US[:18]]
    rows.append(_observation(US[18], day="2026-12-22"))
    journal = journal_for(US[:20], rows)
    assert scheduled(journal, clock, stock).status == "pending_review"
    journal.observations = pd.DataFrame(rows + [snapshot(US[18])])
    assert scheduled(journal, "07:59" if stock else "08:14", stock).status == "pending_review"
    result = scheduled(journal, clock, stock)
    assert result.report_id and result.authorized is not stock
    assert not coverage_ready(9499, 10000) and not coverage_ready(0, 0)


def test_radar_refresh_cannot_change_arena_decisions_but_stock_can_use_new_evidence():
    journal = journal_for(US[:20], [snapshot(t) for t in US[:19]])
    first = scheduled(journal, "08:15", False)
    assert first.authorized and first.eligible_count == 19
    journal.get_latest_daily_score_report = lambda *, for_arena: (
        journal.archived[first.report_id] if for_arena else pytest.fail("Wrong scope"))
    journal.observations = pd.DataFrame([snapshot(t) for t in US[:20]])
    retry = scheduled(journal, "08:30", False)
    assert retry.unchanged and retry.report_id == first.report_id and len(journal.archived) == 1
    stock = scheduled(journal, "08:30", True)
    assert journal.archived[stock.report_id]["favorite_coverage"]["checked"] == 20
    assert not stock.authorized


def test_stock_follows_close_arena_follows_opening_across_holidays_and_dst():
    # Early close on Thursday 24th, no XNYS opening on Christmas Day.
    assert morning("2026-12-24", stock=True).mail.isoformat() == "2026-12-25T09:00:00+01:00"
    assert morning("2026-12-24", stock=False).start.isoformat() == "2026-12-28T09:15:00+01:00"
    assert morning("2026-03-27", stock=True).mail.isoformat() == "2026-03-28T09:00:00+01:00"
    window = morning("2026-03-27", stock=False)
    assert window.mail.isoformat() == "2026-03-30T09:30:00+02:00"
    assert window.cutoff - window.mail == timedelta(hours=4)
