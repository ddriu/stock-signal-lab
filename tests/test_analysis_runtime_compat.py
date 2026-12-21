"""Offline hot-deployment regressions; no providers, journal or email runner."""
from pathlib import Path
import subprocess
import sys

import pytest


ROOT = Path(__file__).resolve().parents[1]


def _run(scenario: str) -> None:
    script = f"scenario = {scenario!r}\n" + '''
import importlib
import sys
from unittest.mock import patch

import app
from src.runtime_compat import ANALYSIS_MODULE_ORDER, prepare_analysis_runtime
for name in ANALYSIS_MODULE_ORDER:
    importlib.import_module(name)
import src.data_sources as sources
import src.data_loader as loader
import src.analysis_data_quality as quality
import src.analysis_policy as policy
import src.growth_candidates as growth
import src.daily_digest as digest
import src.daily_digest_ui as ui
import src.alert_runner as alerts
import src.analysis_snapshots as snapshots

app.st.session_state["runtime_compat_sentinel"] = {"quantity": 3}
if scenario == "missing_digest_helpers":
    for key in ("daily_score_reading", "daily_score_coverage", "daily_score_sort_key"):
        delattr(digest, key)
    # Reproduce the old-loaded-digest/new-UI import failure, before repair.
    sys.modules.pop("src.daily_digest_ui")
    try:
        importlib.import_module("src.daily_digest_ui")
    except ImportError:
        pass
    else:
        raise AssertionError("The old digest unexpectedly supported the new UI")
elif scenario == "old_provider":
    sources.FUNDAMENTAL_PROVENANCE_VERSION = "previous-provider-method"
elif scenario == "old_quality":
    del quality.QUALITY_PRESENTATION_VERSION
elif scenario == "old_virtual_digest":
    del digest.DIGEST_PRESENTATION_VERSION
elif scenario == "old_snapshot_storage":
    del snapshots.PRIMARY_PERSISTENCE_VERSION
elif scenario == "missing_coverage_helper":
    del digest.daily_score_overview
    sys.modules.pop("src.daily_digest_ui")
    try:
        importlib.import_module("src.daily_digest_ui")
    except ImportError:
        pass
    else:
        raise AssertionError("The old digest unexpectedly supported coverage UI")
elif scenario == "old_close_evidence":
    import src.runtime_compat as compat
    compat.RADAR_CLOSE_RUNTIME_VERSION = "radar-pause-runtime-v1"
    sys.modules["src.saved_close_report"].archive_saved_close_report = lambda *, stock_only: None
    sys.modules["src.opportunity_status"].opportunity_coverage = lambda rows, reference_date=None: {}
    del sys.modules["src.opportunity_catalog"]._verified_entry
elif scenario == "old_compat":
    import src.runtime_compat as compat
    del compat.RUNTIME_COMPAT_VERSION
    compat._VERSIONS["src.daily_digest"] = ("DIGEST_VERSION", "daily-score-report-v2")
    del digest.DIGEST_PRESENTATION_VERSION
elif scenario == "stale_consumer_binding":
    alerts.render_daily_score_email = lambda *args, **kwargs: None
elif scenario != "current":
    raise AssertionError(scenario)

real_reload = importlib.reload
reloaded = []
def tracked_reload(module):
    reloaded.append(module.__name__)
    return real_reload(module)

# Network and transport must not be needed by a compatibility import repair.
with patch("requests.sessions.Session.request", side_effect=AssertionError("No network")), \\
     patch("src.email_sender.send_email", side_effect=AssertionError("No email")), \\
     patch.object(importlib, "reload", side_effect=tracked_reload):
    real_reload(app)

expected = [] if scenario == "current" else [name for name in ANALYSIS_MODULE_ORDER
    if not (scenario in {"missing_digest_helpers", "missing_coverage_helper"} and name == "src.daily_digest_ui")]
if scenario in {"old_compat", "old_close_evidence"}:
    expected.insert(0, "src.runtime_compat")
if scenario == "old_close_evidence":
    expected.extend(["src.opportunity_catalog", "src.opportunity_status"])
    import inspect
    assert "defer_incomplete" in inspect.signature(app.archive_saved_close_report).parameters
    assert app.opportunity_coverage([], expected_sessions={})["available"] == 0
    assert sys.modules["src.radar_cycle"].RadarInputReader is app.RadarInputReader
    assert sys.modules["src.radar_cycle"].read_portfolio_scope is sys.modules["src.portfolio_snapshot"].read_portfolio_scope
assert reloaded == expected, (reloaded, expected)
ui = importlib.import_module("src.daily_digest_ui")
assert callable(ui.render_daily_score_page)
assert sources.FUNDAMENTAL_PROVENANCE_VERSION == "fundamental_provenance_v2"
assert quality.QUALITY_PRESENTATION_VERSION == "dated_quality_coverage_v2"
assert loader.download_sec_fundamental_snapshot is sources.download_sec_fundamental_snapshot
assert policy.assess_analysis_data_quality is quality.assess_analysis_data_quality
assert growth.assess_analysis_data_quality is quality.assess_analysis_data_quality
assert ui.daily_score_reading is digest.daily_score_reading
assert ui.daily_score_overview is digest.daily_score_overview
assert snapshots.PRIMARY_PERSISTENCE_VERSION == "independent-primary-storage-v1"
assert app.persist_analysis_batch_snapshots is snapshots.persist_analysis_batch_snapshots
assert app.run_daily_alerts is alerts.run_daily_alerts
assert alerts.render_daily_score_email is digest.render_daily_score_email
assert alerts.download_fundamental_snapshot is loader.download_fundamental_snapshot
assert app.download_fundamental_snapshot is loader.download_fundamental_snapshot
assert app.st.session_state["runtime_compat_sentinel"] == {"quantity": 3}
with patch.object(importlib, "reload", side_effect=AssertionError("No repeated reload")):
    assert prepare_analysis_runtime() == ()
'''
    result = subprocess.run([sys.executable, "-c", script], cwd=ROOT,
                            capture_output=True, text=True, timeout=45)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("scenario", ["missing_digest_helpers", "old_provider", "old_quality",
                                     "stale_consumer_binding", "old_virtual_digest", "old_snapshot_storage", "missing_coverage_helper", "old_compat", "old_close_evidence", "current"])
def test_ordered_runtime_repair_preserves_bindings_and_never_repeats_for_current_modules(scenario):
    _run(scenario)
