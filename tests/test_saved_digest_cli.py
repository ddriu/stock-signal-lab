"""One-off saved-close CLI is scoped, private and separate from Arena."""
from types import SimpleNamespace

import pytest

import scripts.send_saved_digest as cli


@pytest.fixture
def scoped(monkeypatch):
    monkeypatch.setenv("REPORT_OWNER", "synthetic-owner")
    monkeypatch.setenv("GITHUB_REPOSITORY_OWNER", "synthetic-owner")
    monkeypatch.setenv("SAVED_DIGEST_EXPECTED_SESSION", "2026-11-30")
    monkeypatch.delenv("SAVED_DIGEST_REPORT_ID", raising=False)
    journal = SimpleNamespace(owner="synthetic-owner")
    monkeypatch.setattr(cli, "create_journal", lambda _: journal)
    return journal


@pytest.mark.parametrize("key", ["REPORT_OWNER", "GITHUB_REPOSITORY_OWNER"])
def test_cli_without_explicit_owner_or_session_never_reads_backend(scoped, monkeypatch, key):
    monkeypatch.delenv(key)
    monkeypatch.setattr(cli, "create_journal", lambda _: pytest.fail("No unscoped data"))
    assert cli.main() == 1


def test_cli_owner_mismatch_is_closed(scoped, monkeypatch):
    monkeypatch.setenv("REPORT_OWNER", "another-owner")
    monkeypatch.setattr(cli, "create_journal", lambda _: pytest.fail("No mismatched data"))
    assert cli.main() == 1


def test_cli_can_resolve_latest_closed_session_without_manual_date(scoped, monkeypatch):
    monkeypatch.delenv("SAVED_DIGEST_EXPECTED_SESSION")
    monkeypatch.setattr(cli, "latest_completed_us_session", lambda: "2026-11-30")
    monkeypatch.setattr(cli, "archive_saved_close_report", lambda _: SimpleNamespace(
        session="2026-11-30", report_id="c" * 64))
    calls = []
    monkeypatch.setattr(cli, "send_saved_close_digest", lambda journal, **kwargs:
        calls.append(kwargs) or SimpleNamespace(status="sent", session="2026-11-30"))
    assert cli.main() == 0
    assert calls == [{"report_id": "c" * 64, "expected_session": "2026-11-30"}]


def test_cli_uses_exact_pinned_report_instead_of_latest_or_rebuilding(scoped, monkeypatch):
    monkeypatch.setenv("SAVED_DIGEST_REPORT_ID", "a" * 64)
    monkeypatch.setattr(cli, "archive_saved_close_report", lambda _: pytest.fail("Pinned report must not change"))
    calls = []
    monkeypatch.setattr(cli, "send_saved_close_digest", lambda journal, **kwargs:
        calls.append((journal, kwargs)) or SimpleNamespace(status="sent", session="2026-11-30"))
    assert cli.main() == 0
    assert calls == [(scoped, {"report_id": "a" * 64, "expected_session": "2026-11-30"})]


def test_cli_without_report_archives_only_saved_data_and_pins_returned_id(scoped, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, "archive_saved_close_report", lambda journal:
        calls.append(("archive", journal)) or SimpleNamespace(session="2026-11-30", report_id="b" * 64))
    monkeypatch.setattr(cli, "send_saved_close_digest", lambda journal, **kwargs:
        calls.append(("send", journal, kwargs)) or SimpleNamespace(status="already_claimed", session="2026-11-30"))
    assert cli.main() == 0
    assert calls == [("archive", scoped), ("send", scoped,
        {"report_id": "b" * 64, "expected_session": "2026-11-30"})]


def test_cli_does_not_send_newer_session_under_old_recovery_request(scoped, monkeypatch):
    monkeypatch.setattr(cli, "archive_saved_close_report", lambda _: SimpleNamespace(
        session="2026-12-01", report_id="c" * 64))
    monkeypatch.setattr(cli, "send_saved_close_digest", lambda *_args, **_kwargs: pytest.fail("Wrong day"))
    assert cli.main() == 1


def test_cli_errors_do_not_publish_addresses_tokens_or_provider_bodies(scoped, monkeypatch, capsys):
    monkeypatch.setattr(cli, "archive_saved_close_report",
        lambda _: (_ for _ in ()).throw(RuntimeError("private@example.invalid PRIVATE_TOKEN")))
    assert cli.main() == 1
    captured = capsys.readouterr()
    assert "RuntimeError" in captured.err
    assert "private@example" not in captured.err + captured.out
    assert "PRIVATE_TOKEN" not in captured.err + captured.out


@pytest.mark.parametrize("status,code", [("sent", 0), ("already_claimed", 0), ("disabled", 0),
    ("uncertain", 1), ("accepted_unconfirmed", 1)])
def test_cli_reports_uncertain_or_unconfirmed_deliveries_as_failure(scoped, monkeypatch, status, code):
    monkeypatch.setenv("SAVED_DIGEST_REPORT_ID", "a" * 64)
    monkeypatch.setattr(cli, "send_saved_close_digest", lambda *_args, **_kwargs:
        SimpleNamespace(status=status, session="2026-11-30"))
    assert cli.main() == code
