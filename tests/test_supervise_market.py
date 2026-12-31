"""Scheduled supervisor with synthetic, read-only PostgREST responses."""
from datetime import datetime
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import supervise_market as cli
from src.supervisor_radar import RadarCoverage


AM = datetime.fromisoformat("2026-12-30T09:45:00+00:00")
PM = datetime.fromisoformat("2026-12-30T13:30:00+00:00")
SESSION = cli.Session("2026-12-30", "2026-12-29", "2026-12-30T14:30:00+00:00")
RADAR = RadarCoverage(total=100, unsupported=2, complete=90, partial=5, missing=5, stale=0, pending=0)
ARENA = dict(decisions=4, rounds=1, verified=True, paused=False, normal="accepted", summary=None)
EMPTY = dict(ARENA, decisions=0, rounds=0, verified=False, normal=None)
EMAIL = "synthetic@example.invalid"
KEY = "sb_secret_synthetic"


@pytest.mark.parametrize(("clock", "day", "close", "opening"), [
    ("2026-12-18T10:45+01:00", "2026-12-18", "2026-12-17", "14:30"),
    ("2026-12-21T14:30+01:00", "2026-12-21", "2026-12-18", "14:30"),
    ("2027-01-04T10:45+01:00", "2027-01-04", "2026-12-31", "14:30"),
    ("2026-03-16T13:30+00:00", "2026-03-16", "2026-03-13", "13:30"),
    ("2026-07-07T22:15+00:00", "2026-07-08", "2026-07-07", "13:30"),
])
def test_madrid_trading_day_and_actual_nyse_open(clock, day, close, opening):
    session = cli.market_session(datetime.fromisoformat(clock))
    assert session == cli.Session(day, close, f"{day}T{opening}:00+00:00")
    issues, waiting = cli.assess(session, "10:45", RADAR, "missing", ARENA)
    if day in {"2026-12-21", "2027-01-04", "2026-03-16"}:
        assert issues == {"STOCK"} and not waiting  # Stock was due over the weekend.
    else:
        assert not issues and waiting == {"STOCK"}


def test_precise_coverage_threshold_excludes_unsupported_and_counts_verified_partial():
    assert cli.assess(SESSION, "14:30", RADAR, "sent", ARENA) == (set(), set())
    low = RadarCoverage(10000, 0, 9499, 0, 501, 0, 0)
    expected = {"RADAR", "STOCK", "ARENA", "MAIL_ARENA"}
    assert cli.assess(SESSION, "10:45", low, "missing", EMPTY) == (set(), expected)
    assert cli.assess(SESSION, "14:30", low, "missing", EMPTY) == (expected, set())
    none = RadarCoverage(0, 2, 0, 0, 0, 0, 0)
    assert cli.assess(SESSION, "10:45", none, "sent", ARENA) == ({"RADAR"}, set())


@pytest.mark.parametrize(("stock", "changes", "errors"), [
    ("duplicate", {}, {"DUPLICATE", "STOCK"}),
    ("wrong_recipient", {}, {"STOCK"}),
    ("uncertain", {}, {"STOCK"}),
    ("failed", {}, {"STOCK"}),
    ("sent", {"rounds": 2}, {"DUPLICATE", "ARENA"}),
    ("sent", {"summary": "reserved"}, {"DUPLICATE", "MAIL_ARENA"}),
    ("sent", {"verified": False}, {"ARENA"}),
    ("sent", {"decisions": 3}, {"ARENA"}),
    ("sent", {"paused": True}, {"ARENA"}),
])
def test_inconsistent_or_failed_even_in_the_morning(stock, changes, errors):
    assert cli.assess(SESSION, "10:45", RADAR, stock, {**ARENA, **changes}) == (errors, set())


def test_reservations_wait_only_until_final_and_summary_never_counts_as_decisions():
    reserved = dict(ARENA, normal="reserved")
    assert cli.assess(SESSION, "10:45", RADAR, "reserved", reserved) == (set(), {"STOCK", "MAIL_ARENA"})
    assert cli.assess(SESSION, "14:30", RADAR, "reserved", reserved) == ({"STOCK", "MAIL_ARENA"}, set())
    summary = dict(EMPTY, summary="accepted")
    assert cli.assess(SESSION, "14:30", RADAR, "sent", summary) == ({"ARENA", "MAIL_ARENA"}, set())


@pytest.fixture
def audit(monkeypatch, tmp_path):
    output = tmp_path / "output"
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "ddriu/stock-signal-lab",
           "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "schedule",
           "GITHUB_OUTPUT": str(output), "SUPERVISOR_SCHEDULE": "45 10 * * 1-5"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    url = "https://db.example.invalid"
    pref = {"owner": cli.OWNER, "email": EMAIL, "enabled": True}
    delivery = dict(owner=cli.OWNER, market_date=SESSION.close, stock_report_id="a" * 64,
                    delivery_key=cli._daily_digest_delivery_key(cli.OWNER, EMAIL, SESSION.close),
                    status="sent", finished_at="2026-12-30T08:12:34Z")
    report = dict(report_id=delivery["stock_report_id"], as_of=SESSION.close, mode="stock_close_digest")
    data = {"email_alert_preferences": [pref], "daily_digest_deliveries": [delivery],
            "stock_close_reports": [report], "rpc/supervisor_arena_status": dict(ARENA)}
    config = Mock(return_value=SimpleNamespace(url=url, secret_key=KEY))
    radar = Mock(return_value=RADAR)
    calls = []

    def request(self, method, url, **kwargs):
        assert method.lower() == "get" and url.startswith("https://db.example.invalid/rest/v1/")
        resource = url.removeprefix("https://db.example.invalid/rest/v1/")
        assert kwargs["headers"]["apikey"] == KEY
        assert not kwargs.get("data") and not kwargs.get("json")
        if resource != "email_alert_preferences":
            assert kwargs["allow_redirects"] is False
        calls.append((resource, kwargs["params"]))
        payload = data[resource]
        if isinstance(payload, Exception):
            raise payload
        return SimpleNamespace(status_code=200, json=lambda: payload, raise_for_status=lambda: None)

    monkeypatch.setattr(cli.requests.Session, "request", request)
    monkeypatch.setattr(cli, "load_supabase_config", config)
    monkeypatch.setattr(cli, "check_radar", radar)
    return SimpleNamespace(config=config, radar=radar, calls=calls, output=output, data=data,
                           db=cli.SupabaseTradingJournal(url, KEY, cli.OWNER), delivery=delivery,
                           pref=pref, report=report)


def test_repeated_checks_read_the_same_evidence_without_creating_anything(audit, monkeypatch, capsys):
    for clock, slot in ((AM, "45 10 * * 1-5"), (PM, "30 14 * * 1-5")):
        monkeypatch.setenv("SUPERVISOR_SCHEDULE", slot)
        assert cli.run(clock) == 0
    assert audit.calls[:4] == audit.calls[4:] and len(audit.calls) == 8
    params = dict(audit.calls)
    assert set(params) == set(audit.data)
    for resource in ("email_alert_preferences", "daily_digest_deliveries", "stock_close_reports"):
        assert params[resource]["owner"] == "eq.ddriu"
    assert params["daily_digest_deliveries"]["market_date"] == "eq.2026-12-29"
    assert params["daily_digest_deliveries"]["limit"] == 2
    assert params["stock_close_reports"]["report_id"] == "eq." + audit.delivery["stock_report_id"]
    assert params["stock_close_reports"]["market_date"] == "eq.2026-12-29"
    assert params["rpc/supervisor_arena_status"] == dict(p_session=SESSION.day, p_close=SESSION.close,
                                                         p_open=SESSION.opening)
    assert audit.output.read_text() == "codes=\ncodes=\n"
    logs = capsys.readouterr().out
    assert "10:45" in logs and "14:30" in logs
    assert not any(token in logs for token in (KEY, EMAIL, audit.delivery["delivery_key"]))


@pytest.mark.parametrize("status", ["missing", "duplicate", "wrong_recipient", "reserved", "failed", "uncertain"])
def test_only_single_expected_stock_delivery_can_be_sent(audit, status):
    rows = audit.data["daily_digest_deliveries"]
    if status == "missing":
        rows.clear()
    elif status == "duplicate":
        rows.append(dict(audit.delivery))
    elif status == "wrong_recipient":
        audit.delivery["delivery_key"] = "b" * 64
    else:
        audit.delivery["status"] = status
    assert cli.stock_evidence(audit.db, SESSION) == status
    assert "stock_close_reports" not in dict(audit.calls)


@pytest.mark.parametrize(("part", "key", "value"), [
    ("pref", "enabled", False), ("pref", "owner", "other"),
    ("delivery", "owner", "other"), ("delivery", "market_date", "2026-12-28"),
    ("delivery", "finished_at", None), ("delivery", "stock_report_id", None),
    ("report", "mode", "saved_close_archive"), ("report", "as_of", "2026-12-28"),
])
def test_unverifiable_stock_scope_or_report_is_rejected(audit, part, key, value):
    getattr(audit, part)[key] = value
    with pytest.raises(ValueError):
        cli.stock_evidence(audit.db, SESSION)


@pytest.mark.parametrize(("field", "value"), [
    ("decisions", True), ("rounds", -1), ("verified", 1), ("paused", "false"),
    ("normal", "sent"), ("summary", "unknown"),
])
def test_rpc_response_must_match_private_status_types(audit, field, value):
    audit.data["rpc/supervisor_arena_status"][field] = value
    with pytest.raises(ValueError):
        cli.arena_evidence(audit.db, SESSION)


@pytest.mark.parametrize("clock", ["2027-01-01T10:45+01:00", "2026-12-26T10:45+01:00",
                                   "2026-12-30T13:30+00:00"])
def test_holiday_weekend_or_superseded_morning_does_not_read(audit, clock):
    assert cli.main(now=datetime.fromisoformat(clock)) == 0
    audit.config.assert_not_called()
    assert not audit.calls and not audit.output.exists()


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_ACTIONS", "false"), ("GITHUB_REF", "refs/heads/qa"),
    ("GITHUB_REPOSITORY", "other/stock-signal-lab"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("SUPERVISOR_SCHEDULE", "unexpected"),
])
def test_unknown_context_fails_before_backend_access(audit, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert cli.main(now=AM) == 1
    assert audit.output.read_text() == "codes=UNVERIFIED\n"
    audit.config.assert_not_called()


def test_push_probe_on_holiday_reads_previous_session_but_does_not_notify(audit, monkeypatch):
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.delenv("SUPERVISOR_SCHEDULE")
    audit.data["daily_digest_deliveries"] = []
    audit.data["rpc/supervisor_arena_status"] = EMPTY
    assert cli.main(now=datetime.fromisoformat("2027-01-01T10:45+01:00")) == 0
    assert dict(audit.calls)["rpc/supervisor_arena_status"]["p_session"] == "2026-12-31"
    assert dict(audit.calls)["daily_digest_deliveries"]["market_date"] == "eq.2026-12-30"
    assert not audit.output.exists()


def test_scheduled_codes_stay_empty_while_waiting_then_identify_missing_channels(audit, monkeypatch):
    audit.data["daily_digest_deliveries"] = []
    audit.data["rpc/supervisor_arena_status"] = EMPTY
    audit.radar.return_value = RadarCoverage(100, 2, 85, 5, 10, 0, 0)
    assert cli.main(now=AM) == 0
    monkeypatch.setenv("SUPERVISOR_SCHEDULE", "30 14 * * 1-5")
    assert cli.main(now=PM) == 1
    assert audit.output.read_text() == "codes=\ncodes=ARENA,MAIL_ARENA,RADAR,STOCK\n"


def test_technical_error_is_private_and_next_check_can_recover(audit, monkeypatch, capsys):
    audit.data["rpc/supervisor_arena_status"] = RuntimeError(f"{EMAIL} {KEY}")
    assert cli.main(now=AM) == 1
    audit.data["rpc/supervisor_arena_status"] = ARENA
    monkeypatch.setenv("SUPERVISOR_SCHEDULE", "30 14 * * 1-5")
    assert cli.main(now=PM) == 0
    assert audit.output.read_text() == "codes=UNVERIFIED\ncodes=\n"
    logs = capsys.readouterr()
    assert not any(secret in logs.out + logs.err for secret in (EMAIL, KEY))
