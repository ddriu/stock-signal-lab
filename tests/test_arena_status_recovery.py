"""Late Arena mail is a status report, never a retrospective decision."""
from datetime import datetime

import pytest

from scripts import send_arena_digest as cli
from test_arena_digest import mail_case  # shared synthetic transport fixture


def test_after_open_recovery_sends_labeled_status_without_prepare(mail_case, monkeypatch, capsys):
    mail_case.now = datetime.fromisoformat("2026-11-13T16:00:00+00:00")
    mail_case.digest.update(mode="status", last_session_day="2026-11-12",
                           planning_status="no_current_plan")
    mail_case.summary = mail_case.prepare
    original = cli.requests.post

    def post(url, **kwargs):
        if kwargs.get("json", {}).get("action") == "summary":
            mail_case.posts.append((url, kwargs))
            return mail_case.summary
        return original(url, **kwargs)

    monkeypatch.setattr(cli.requests, "post", post)
    assert cli.send_arena_digest(recovery_summary=True) == "sent"
    assert "Resumen de estado de Arena del cierre 2026-11-12 aceptado por Gmail" in capsys.readouterr().out
    actions = [kwargs["json"].get("action") for _, kwargs in mail_case.posts]
    assert actions == [None, "summary", "confirm"]
    payload = mail_case.posts[1][1]["json"]
    assert payload["session"] == "2026-11-12"
    assert payload["next_session"] == "2026-11-13"
    assert mail_case.posts[-1][1]["json"]["delivery_kind"] == "summary"
    subject, plain, html = mail_case.messages[0][0][1:]
    assert "estado y cierre" in subject
    assert "No hay decisiones nuevas" in plain
    assert "Mantener la cartera" not in plain
    assert "Decisiones para la próxima sesión" not in plain
    assert all(label not in plain and label not in html for label in ("Compra:", "Vende:", "Mantiene:", "SYNTH", "<pre>"))
    assert "Última ronda liquidada: 2026-11-12" in plain
    assert "Mercado acumulado: +4,00 USD" in plain
    assert f"href='{cli.ARENA}/'>Ver clasificación y rondas guardadas en Arena" in html


def test_explicit_report_id_does_not_read_latest(mail_case):
    report = mail_case.report.copy()
    mail_case.journal.get_daily_score_report = lambda identifier: report
    mail_case.journal.get_latest_daily_score_report = lambda: pytest.fail("Do not swap the pinned report")
    assert cli.send_arena_digest(report_id=report["report_id"]) == "sent"


def test_unknown_quality_409_is_safe_and_not_blindly_retried():
    from test_arena_digest import response
    assert cli._failure_code(response({"error": "Datos de Arena no verificados: quote_session_unverified."}, 409)) == "quote_data_unverified"
    assert "quote_data_unverified" not in cli.RECOVERABLE_PREPARE_CODES


def test_after_open_does_not_send_a_decision_digest_from_mixed_version(mail_case, monkeypatch):
    mail_case.now = datetime.fromisoformat("2026-11-13T16:00:00+00:00")
    original = cli.requests.post

    def post(url, **kwargs):
        if kwargs.get("json", {}).get("action") == "summary":
            return mail_case.prepare  # older/incorrect response lacks mode=status
        return original(url, **kwargs)

    monkeypatch.setattr(cli.requests, "post", post)
    with pytest.raises(cli.ArenaDigestError, match="invalid_response"):
        cli.send_arena_digest(recovery_summary=True)
    assert mail_case.messages == []
