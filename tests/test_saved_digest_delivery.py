"""Saved-close catch-up: real persistent claims, synthetic inputs and SMTP only."""
from copy import deepcopy
from types import SimpleNamespace

import pandas as pd
import pytest

from src.alert_runner import _daily_digest_delivery_key
from src.alerts import normalize_alert_preferences
from src.analysis_policy import encode_policy_note
from src.daily_digest import seal_daily_score_report
from src.journal import TradingJournal
from src.saved_close_report import build_saved_close_report
from src.saved_digest_delivery import send_saved_close_digest


CLOCK = "2026-12-01T10:23:15Z"  # Actual late job: 11:23 Madrid, before today's US close.


def saved_report(*, day="2026-11-30", missing=False):
    policy = {"policy_version": "dual_strategy_v1", "snapshot_method": "dual",
        "ticker": "SYNTH", "as_of": day, "source": "Synthetic fixture", "price": 100,
        "currency": "USD", "config": {},
        "primary": {"id": "growth_momentum", "strategy_id": "growth_momentum",
            "score": 85, "growth_score": 80, "momentum_score": 85,
            "context_score": 90, "status": "Entrada fuerte", "data_status": "complete"},
        "comparative": {}, "position": {"invalidated": False},
        "data_quality": {"status": "ok", "block_entry": False, "reasons": []}}
    snapshots = pd.DataFrame([] if missing else [{"id": 1, "ticker": "SYNTH",
        "analyzed_at": day, "created_at": day + "T22:00:00Z", "price": 100,
        "note": encode_policy_note("Synthetic", policy)}])
    return build_saved_close_report(snapshots, favorite_tickers=["SYNTH", "MISSING"],
        reference_time=CLOCK)


@pytest.fixture
def sandbox(tmp_path):
    db = tmp_path / "catchup.sqlite3"
    journal = TradingJournal(db, owner="synthetic-owner")
    journal.save_alert_preferences(normalize_alert_preferences(owner=journal.owner,
        email="recipient@example.invalid", enabled=True, include_group=False))
    report = saved_report()
    journal.save_daily_score_report(report)
    return SimpleNamespace(db=db, journal=journal, report=report, sent=[])


def deliver(qa, **kwargs):
    def sender(*args):
        qa.sent.append(args)
        return SimpleNamespace(status="smtp_accepted")
    return send_saved_close_digest(qa.journal, report_id=qa.report["report_id"],
        expected_session="2026-11-30", reference_time=CLOCK,
        sender=kwargs.pop("sender", sender), **kwargs)


def test_actual_late_start_sends_exact_saved_close_once_with_clear_delay_label(sandbox):
    qa = sandbox
    before = deepcopy(qa.report)
    result = deliver(qa)
    assert result.status == "sent" and result.smtp_accepted is True
    assert result.session == "2026-11-30" and result.report_id == qa.report["report_id"]
    assert len(qa.sent) == 1
    recipient, subject, plain, html = qa.sent[0]
    assert recipient == "recipient@example.invalid"
    assert "entrega retrasada" in subject.lower() and "2026-11-30" in subject
    assert "no es una señal de entrada actual" in plain.lower()
    assert "entrega retrasada" in html.lower()
    assert "MISSING" in str(qa.report) and qa.report["rows"][1]["score"] is None
    assert qa.journal.get_daily_score_report(qa.report["report_id"]) == before
    qa.journal = TradingJournal(qa.db, owner=qa.journal.owner)
    again = deliver(qa)
    assert again.status == "already_claimed" and len(qa.sent) == 1


@pytest.mark.parametrize("status", ["reserved", "sent", "failed", "uncertain"])
def test_normal_runner_claims_block_recovery_even_with_new_report(sandbox, status):
    qa = sandbox
    key = _daily_digest_delivery_key(qa.journal.owner, "recipient@example.invalid", "2026-11-30")
    assert qa.journal.claim_daily_digest(key, "2026-11-30", qa.report["report_id"])
    if status != "reserved":
        qa.journal.finish_daily_digest(key, status)
    qa.report = seal_daily_score_report({**qa.report, "limitations": ["Additional synthetic note"]})
    qa.journal.save_daily_score_report(qa.report)
    assert deliver(qa).status == "already_claimed"
    assert qa.sent == []


def test_recovery_claim_blocks_normal_runner_key(sandbox):
    qa = sandbox
    assert deliver(qa).status == "sent"
    key = _daily_digest_delivery_key(qa.journal.owner, "recipient@example.invalid", "2026-11-30")
    assert qa.journal.claim_daily_digest(key, "2026-11-30", qa.report["report_id"]) is False


def test_recovery_honors_disabled_preferences_without_claim(sandbox):
    qa = sandbox
    qa.journal.save_alert_preferences(normalize_alert_preferences(owner=qa.journal.owner,
        email="recipient@example.invalid", enabled=False))
    assert deliver(qa).status == "disabled" and qa.sent == []
    key = _daily_digest_delivery_key(qa.journal.owner, "recipient@example.invalid", "2026-11-30")
    assert qa.journal.claim_daily_digest(key, "2026-11-30", qa.report["report_id"])


def test_group_preference_is_preserved_and_personal_recovery_limit_is_visible(sandbox, monkeypatch):
    qa = sandbox
    preference = normalize_alert_preferences(owner=qa.journal.owner,
        email="recipient@example.invalid", enabled=True, include_group=True, only_changes=True)
    qa.journal.save_alert_preferences(preference)
    monkeypatch.setattr(qa.journal, "list_enabled_alert_preferences",
        lambda: pytest.fail("No other recipients or group accounts during catch-up"), raising=False)
    assert deliver(qa).status == "sent"
    _, _, plain, html = qa.sent[0]
    assert "favoritas y cartera personales" in plain
    assert "comparación de grupo solicitada no se ha regenerado" in plain
    assert "comparación de grupo solicitada no se ha regenerado" in html
    assert qa.journal.get_alert_preferences() == preference


def test_recovery_never_reads_another_owners_report_or_preferences(sandbox):
    qa = sandbox
    qa.journal = TradingJournal(qa.db, owner="other-test-owner")
    assert deliver(qa).status == "disabled" and qa.sent == []
    qa.journal.save_alert_preferences(normalize_alert_preferences(owner=qa.journal.owner,
        email="other@example.invalid", enabled=True, include_group=False))
    with pytest.raises(ValueError, match="versión exacta"):
        deliver(qa)
    assert qa.sent == []


@pytest.mark.parametrize("change", ["wrong_session", "bad_hash", "normal_report", "all_missing"])
def test_invalid_or_stale_archives_never_claim_or_send(sandbox, monkeypatch, change):
    qa = sandbox
    if change == "wrong_session":
        report = seal_daily_score_report({**qa.report, "as_of": "2026-11-27"})
    elif change == "bad_hash":
        report = {**qa.report, "limitations": ["Tampered"]}
    elif change == "normal_report":
        report = seal_daily_score_report({**qa.report, "review_mode": "normal"})
    else:
        report = saved_report(missing=True)
    monkeypatch.setattr(qa.journal, "get_daily_score_report", lambda _: report)
    monkeypatch.setattr(qa.journal, "claim_daily_digest", lambda *_: pytest.fail("No invalid claim"))
    with pytest.raises(ValueError):
        deliver(qa)
    assert qa.sent == []


def test_expected_session_must_be_latest_completed_close(sandbox, monkeypatch):
    qa = sandbox
    monkeypatch.setattr(qa.journal, "claim_daily_digest", lambda *_: pytest.fail("No stale claim"))
    with pytest.raises(ValueError):
        send_saved_close_digest(qa.journal, report_id=qa.report["report_id"],
            expected_session="2026-11-27", reference_time=CLOCK,
            sender=lambda *_: pytest.fail("No stale mail"))


@pytest.mark.parametrize("after_acceptance", [False, True])
def test_transport_exception_is_not_retried_and_acceptance_is_preserved(sandbox, after_acceptance):
    qa = sandbox
    def transport(*args):
        qa.sent.append(args)
        error = RuntimeError("Private transport message")
        if after_acceptance:
            error.smtp_receipt = SimpleNamespace(status="smtp_accepted")
        raise error
    result = deliver(qa, sender=transport)
    assert result.status == ("sent" if after_acceptance else "uncertain")
    assert result.smtp_accepted is after_acceptance
    assert "Private" not in str(result)
    assert deliver(qa).status == "already_claimed" and len(qa.sent) == 1


def test_sender_without_acceptance_receipt_is_not_called_success(sandbox):
    qa = sandbox
    assert deliver(qa, sender=lambda *_: None).status == "uncertain"
    assert deliver(qa).status == "already_claimed"


def test_missing_transport_config_fails_before_consuming_claim(sandbox, monkeypatch):
    import src.saved_digest_delivery as service
    from src.email_sender import EmailConfigurationError
    qa = sandbox
    monkeypatch.setattr(service, "load_email_config", lambda: SimpleNamespace(configured=False))
    monkeypatch.setattr(qa.journal, "claim_daily_digest", lambda *_: pytest.fail("No claim without config"))
    with pytest.raises(EmailConfigurationError):
        send_saved_close_digest(qa.journal, report_id=qa.report["report_id"],
            expected_session="2026-11-30", reference_time=CLOCK)


def test_status_persistence_failure_after_acceptance_never_resends(sandbox, monkeypatch):
    qa = sandbox
    monkeypatch.setattr(qa.journal, "finish_daily_digest",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(RuntimeError("Private storage detail")))
    result = deliver(qa)
    assert result.status == "accepted_unconfirmed" and result.smtp_accepted
    assert deliver(qa).status == "already_claimed" and len(qa.sent) == 1


def test_saved_recovery_builds_real_utf8_mime_and_receipt_without_providers(sandbox, monkeypatch):
    from email import policy
    from email.parser import BytesParser
    from src import data_loader, email_sender

    qa = sandbox
    for name in ("download_prices", "download_fundamental_snapshot"):
        monkeypatch.setattr(data_loader, name, lambda *_args, **_kwargs: pytest.fail("No provider during recovery"))

    class LocalSMTP:
        def __init__(self, host, port, **_kwargs):
            assert (host, port) == ("smtp.example.invalid", 465)

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return None

        def login(self, username, password):
            assert (username, password) == ("synthetic", "test-only")

        def send_message(self, message):
            qa.sent.append(message.as_bytes())
            return {}

    monkeypatch.setattr(email_sender.smtplib, "SMTP_SSL", LocalSMTP)
    config = email_sender.EmailConfig(host="smtp.example.invalid", port=465,
        username="synthetic", password="test-only", sender_email="sender@example.invalid")
    receipt = deliver(qa, sender=lambda *args: email_sender.send_email(*args, config=config))
    assert receipt.status == "sent" and receipt.smtp_accepted
    parsed = BytesParser(policy=policy.default).parsebytes(qa.sent[0])
    assert "entrega retrasada" in parsed["Subject"] and "2026-11-30" in parsed["Subject"]
    assert parsed["To"] == "recipient@example.invalid"
    assert parsed.is_multipart()
    assert "no es una señal de entrada actual" in parsed.get_body(preferencelist=("plain",)).get_content()
    assert "entrega retrasada" in parsed.get_body(preferencelist=("html",)).get_content().lower()
    assert len(qa.sent) == 1
