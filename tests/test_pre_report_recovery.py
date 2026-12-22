"""Scheduled catch-up must neither send anything nor bypass a live lease."""
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import recover_radar_before_report as job
from src.radar_review import RadarReview


NOW = datetime(2026, 12, 22, 6, 50, tzinfo=timezone.utc)


@pytest.fixture
def worker(monkeypatch):
    pref = SimpleNamespace(owner="qa", enabled=True, email="qa@example.invalid")
    journal = SimpleNamespace(owner="qa", get_alert_preferences=lambda: pref,
        get_radar_review_checkpoint=lambda: None, get_daily_digest_status=lambda key: None,
        get_latest_daily_score_report=lambda **kw: None)
    calls = []

    def run(journal, **opts):
        calls.append((journal, opts))
        return SimpleNamespace(paused=False, pending=(), retryable=())

    monkeypatch.setattr(job, "create_journal", lambda owner: journal)
    monkeypatch.setattr(job, "scheduled_cycle", run)
    return journal, calls


@pytest.mark.parametrize("channel", ["stock", "arena"])
def test_scheduled_wake_can_recover_missed_cron_but_never_after_open(worker, channel):
    journal, calls = worker
    assert job.recover("qa", channel, clock=lambda: NOW) == "completo"
    assert calls[0][0] is journal and 0 < calls[0][1]["time_budget"] <= 360
    assert job.recover("qa", channel, clock=lambda: NOW.replace(hour=15)) == "fuera_de_ventana"
    assert len(calls) == 1


def test_monday_keeps_arena_open_for_friday_without_reopening_stock_mail(worker):
    monday = NOW - timedelta(days=1)
    assert job.recover("qa", "stock", clock=lambda: monday) == "omitted_no_recent_session"
    assert job.recover("qa", "arena", clock=lambda: monday) == "completo"
    assert len(worker[1]) == 1


@pytest.mark.parametrize("status", ["reserved", "sent", "uncertain"])
def test_no_work_against_reserved_stock_or_pinned_arena(worker, monkeypatch, status):
    journal, calls = worker
    journal.get_daily_digest_status = lambda key: status
    monkeypatch.setattr(job, "_authorized_saved_report", lambda *a, **k: {"as_of": "2026-12-21"})
    assert job.recover("qa", "stock", clock=lambda: NOW) == "ya_reservado"
    assert job.recover("qa", "arena", clock=lambda: NOW) == "informe_fijado"
    assert not calls


def test_another_worker_keeps_its_lease_until_preflight_budget_runs_out(worker):
    journal, calls = worker
    active = RadarReview.start(["GOOD"], "a" * 64, NOW).claim("b" * 32, NOW)
    journal.get_radar_review_checkpoint = active.checkpoint
    waits = []
    outcome = job.recover("qa", "stock", clock=lambda: NOW, timer=lambda: sum(waits), wait=waits.append)
    assert outcome == "pendiente" and sum(waits) == 360 and not calls


def test_scheduled_preflight_is_private_and_never_uses_smtp(worker, monkeypatch, capsys):
    for key, value in {"GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "schedule",
                       "GITHUB_REF": "refs/heads/main", "GITHUB_REPOSITORY_OWNER": "qa",
                       "RADAR_OWNER": "qa", "RADAR_REPORT": "stock"}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(job, "load_supabase_config", lambda: True)
    attempts = []

    def fail(*args, **kwargs):
        attempts.append(1)
        print("private-ticker")
        raise ValueError("private-address")

    monkeypatch.setattr(job, "recover", fail)
    assert job.main() == 1
    output = capsys.readouterr().out
    assert "private" not in output and "warning" in output
    monkeypatch.setenv("GITHUB_EVENT_NAME", "workflow_run")
    assert job.main() == 0 and len(attempts) == 1
    for name in ("daily-alerts", "arena-mail-recovery"):
        config = (Path(__file__).parents[1] / f".github/workflows/{name}.yml").read_text()
        step = config.split("      - name: Recuperar cierres pendientes")[1].split("      - name:")[0]
        assert "github.event_name == 'schedule'" in step and "continue-on-error: true" in step
        assert "scripts.recover_radar_before_report" in step
        assert "EMAIL_" not in step and "OPENROUTER" not in step
