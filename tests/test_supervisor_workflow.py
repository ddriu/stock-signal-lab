"""Deployment and times must never be able to trigger the collectors or mail digests."""
from pathlib import Path
import re

from scripts.supervise_market import SLOTS

FLOW = (Path(__file__).parents[1] / ".github/workflows/market-supervisor.yml").read_text()


def test_only_madrid_market_slots_and_smoke_on_main():
    assert set(re.findall(r'- cron: "([^"]+)"', FLOW)) == set(SLOTS) == {
        "45 10 * * 1-5", "30 14 * * 1-5"}
    assert FLOW.count('timezone: "Europe/Madrid"') == 2
    assert "branches: [main]" in FLOW
    assert "runs-on: ubuntu-latest" in FLOW and "contents: read" in FLOW
    assert "pull_request" not in FLOW and "workflow_run:" not in FLOW
    assert "persist-credentials: false" in FLOW
    assert "github.repository == 'ddriu/stock-signal-lab'" in FLOW


def test_audit_and_technical_alert_are_isolated():
    commands = re.findall(r"run: (.+)", FLOW)
    assert commands == ["python -m pip install -r requirements.txt",
                        "python -m scripts.supervise_market",
                        "python -m scripts.notify_supervisor_failure"]
    audit, notify = FLOW.split("run: python -m scripts.supervise_market")
    assert "EMAIL_" not in audit and "EMAIL_SMTP_PASSWORD" in notify
    assert "SUPERVISOR_SCHEDULE: ${{ github.event.schedule }}" in audit
    for guard in ("failure()", "steps.audit.outcome == 'failure'", "github.run_attempt == '1'",
                  "github.ref == 'refs/heads/main'", "github.event_name == 'schedule'"):
        assert guard in notify
    assert "continue-on-error" not in FLOW
    assert "secrets.GITHUB_TOKEN" not in FLOW
