"""Synthetic supervisor incident alerts: no network or live mail."""
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts import notify_supervisor_failure as cli


@pytest.fixture
def incident(monkeypatch):
    env = {"GITHUB_ACTIONS": "true", "GITHUB_REPOSITORY": "ddriu/stock-signal-lab",
           "GITHUB_REF": "refs/heads/main", "GITHUB_EVENT_NAME": "schedule",
           "GITHUB_RUN_ATTEMPT": "1", "GITHUB_RUN_ID": "12345", "SUPERVISOR_FAILED": "true",
           "SUPERVISOR_SLOT": "10:45", "SUPERVISOR_CODES": "RADAR,MAIL_ARENA,RADAR"}
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    row = {"owner": "ddriu", "enabled": True, "email": "owner@example.invalid"}
    config = Mock(return_value=SimpleNamespace(url="https://db.invalid", secret_key="private-key"))
    request = Mock(return_value=SimpleNamespace(json=lambda: [row]))
    sender = Mock(return_value=SimpleNamespace(status="smtp_accepted"))
    monkeypatch.setattr(cli, "load_supabase_config", config)
    monkeypatch.setattr(cli.SupabaseTradingJournal, "_request", request)
    monkeypatch.setattr(cli, "send_email", sender)
    return SimpleNamespace(row=row, config=config, request=request, sender=sender)


@pytest.mark.parametrize(("key", "value"), [
    ("GITHUB_ACTIONS", ""), ("GITHUB_REPOSITORY", "other/stock-signal-lab"),
    ("GITHUB_REF", "refs/heads/qa"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("GITHUB_EVENT_NAME", "pull_request"), ("GITHUB_EVENT_NAME", "push"),
    ("GITHUB_RUN_ATTEMPT", "2"), ("GITHUB_RUN_ID", "12345?secret"), ("GITHUB_RUN_ID", ""),
    ("SUPERVISOR_FAILED", "false"), ("SUPERVISOR_FAILED", ""), ("SUPERVISOR_SLOT", "09:30"),
])
def test_no_credentials_or_delivery_outside_first_scheduled_failure(incident, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert cli.main() == 0
    incident.config.assert_not_called()
    incident.request.assert_not_called()
    incident.sender.assert_not_called()


@pytest.mark.parametrize("slot", ["10:45", "14:30"])
def test_one_owner_only_get_and_one_technical_alert(incident, monkeypatch, slot, capsys):
    monkeypatch.setenv("SUPERVISOR_SLOT", slot)
    assert cli.main() == 0
    incident.request.assert_called_once()
    args, kwargs = incident.request.call_args
    assert args == ("GET",)
    assert kwargs["endpoint"] == "https://db.invalid/rest/v1/email_alert_preferences"
    assert kwargs["params"]["owner"] == "eq.ddriu" and kwargs["params"]["limit"] == "1"
    incident.sender.assert_called_once()
    address, subject, plain, html = incident.sender.call_args.args
    assert address == incident.row["email"] and slot in subject
    for body in (plain, html):
        assert slot in body and body.count("actualización de favoritas") == 1
        assert "correo de Arena" in body
        assert "https://github.com/ddriu/stock-signal-lab/actions/runs/12345" in body
    captured = capsys.readouterr()
    assert address not in captured.out + captured.err


@pytest.mark.parametrize("codes", ["", "STOCK,<private>", "unknown\n::error::private"])
def test_unknown_codes_cannot_enter_alert_or_logs(incident, monkeypatch, capsys, codes):
    monkeypatch.setenv("SUPERVISOR_CODES", codes)
    assert cli.main() == 0
    assert "incidencia sin clasificar" in incident.sender.call_args.args[2]
    captured = capsys.readouterr()
    assert "private" not in str(incident.sender.call_args) + captured.out + captured.err


@pytest.mark.parametrize("updates", [{"owner": "other"}, {"enabled": False}, {"email": ""}])
def test_unavailable_or_disabled_owner_never_gets_mail(incident, updates):
    incident.row.update(updates)
    assert cli.main() == 1
    incident.sender.assert_not_called()


@pytest.mark.parametrize("failure", ["storage", "smtp", "unconfirmed", "after_acceptance"])
def test_never_retry_or_publish_private_errors(incident, capsys, failure):
    error = RuntimeError("private-key owner@example.invalid")
    if failure == "storage":
        incident.request.side_effect = error
    elif failure == "unconfirmed":
        incident.sender.return_value = None
    else:
        if failure == "after_acceptance":
            error.smtp_receipt = incident.sender.return_value
        incident.sender.side_effect = error
    assert cli.main() == (0 if failure == "after_acceptance" else 1)
    incident.request.assert_called_once()
    assert incident.sender.call_count == (0 if failure == "storage" else 1)
    captured = capsys.readouterr()
    assert "private-key" not in captured.out + captured.err
    assert "owner@example.invalid" not in captured.out + captured.err
