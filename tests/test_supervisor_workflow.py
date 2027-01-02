"""Deployment and times must never be able to trigger the collectors or mail digests."""
from pathlib import Path
import re

FLOW = (Path(__file__).parents[1] / ".github/workflows/market-supervisor.yml").read_text()


def test_only_deploy_smoke_on_main_no_second_schedule():
    assert "schedule" not in FLOW and "workflow_dispatch" not in FLOW
    assert "branches: [main]" in FLOW
    assert "runs-on: ubuntu-latest" in FLOW and "contents: read" in FLOW
    assert "pull_request" not in FLOW and "workflow_run:" not in FLOW
    assert "persist-credentials: false" in FLOW
    assert "github.repository == 'ddriu/stock-signal-lab'" in FLOW


def test_deploy_probe_cannot_notify_or_trigger_production_work():
    commands = re.findall(r"run: (.+)", FLOW)
    assert commands == ["python -m pip install -r requirements.txt",
                        "python -m scripts.supervise_market"]
    for forbidden in ("EMAIL_", "SMTP", "notify_supervisor", "continue-on-error",
                      "secrets.GITHUB_TOKEN", "SUPERVISOR_SCHEDULE"):
        assert forbidden not in FLOW
    assert "node scripts/test_supervisor_cron.mjs" in (
        Path(__file__).parents[1] / ".github/workflows/tests.yml").read_text()
