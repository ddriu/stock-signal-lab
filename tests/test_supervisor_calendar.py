"""Calendar parity and offline PostgreSQL validation. No external API or database."""
from datetime import date
import json
from pathlib import Path
import shutil
import subprocess

import pytest

from scripts.supervisor_calendar import END, LIMITS, ORIGIN, VENUES, generate_sql, pack
from src.hourly_market_schedule import _SUFFIX_CALENDARS, _calendar_name
from src.instruments import ANALYSIS_TICKER_ALIASES, resolve_analysis_ticker


ROOT = Path(__file__).resolve().parents[1]


def test_venues_and_coverage():
    assert set(_SUFFIX_CALENDARS.values()) <= set(VENUES)
    for market in VENUES:
        days, codes = pack(market)
        assert len(days) == (LIMITS.get(market, END) - ORIGIN).days + 1
        assert set(days) == {"-", *codes}
        assert all(open_at < close_at for open_at, close_at in codes.values())


def test_holidays_early_closes_and_negative_offsets():
    def hours(market, day):
        days, codes = pack(market)
        return codes.get(days[(date.fromisoformat(day) - ORIGIN).days])

    assert hours("XNYS", "2026-11-30") == (870, 1260)
    assert hours("XNYS", "2026-12-24") == (870, 1080)
    assert hours("XNYS", "2026-12-25") is None
    assert hours("XNYS", "2027-01-01") is None
    assert hours("XNYS", "2027-03-15") == (810, 1200)
    assert hours("XNYS", "2035-12-31") == (870, 1260)
    assert hours("XASX", "2026-12-08")[0] == -60


@pytest.fixture(scope="module")
def sql():
    return generate_sql()


def test_compact_private_calendar(sql):
    migration = ROOT / "supabase/migrations/20261231150234_market_supervisor_cron.sql"
    assert sql in migration.read_text(encoding="utf-8")
    assert len(sql.encode()) < 150_000
    assert "enable row level security" in sql
    assert "revoke all on function" in sql
    assert "grant " not in sql
    assert "interval '20 minutes'" in sql


@pytest.mark.skipif(not shutil.which("node") or not (ROOT / "node_modules/@electric-sql/pglite").is_dir(),
                    reason="optional local PGlite integration test")
def test_sql_matches_application_in_isolation(sql):
    tickers = [*ANALYSIS_TICKER_ALIASES, *("T" + suffix for suffix in _SUFFIX_CALENDARS),
               "^GSPC", "^IBEX", "^VIX", "BTC-USD", "EURUSD=X", "BRK.A", "US0378331005",
               " service    now ", "AMD", "X.Y.PA", ".L", "DEMO.XQ", "BHP.ax", "7974.T"]
    expected = [[resolve_analysis_ticker(ticker), _calendar_name(resolve_analysis_ticker(ticker))]
                for ticker in tickers]
    script = """
import { PGlite } from '@electric-sql/pglite';
import { readFileSync } from 'node:fs';
const db = new PGlite();
const {sql,tickers} = JSON.parse(readFileSync(0,'utf8'));
await db.exec(`create role anon; create role authenticated; create role service_role;
    create schema supervisor_private; set time zone 'Pacific/Auckland';` + sql);
const aliases = await db.query(`select supervisor_private.analysis_ticker(x) as symbol,
    supervisor_private.ticker_market(x) as market from unnest($1::text[]) as tickers(x)`, [tickers]);
const sessions = await db.query(`select supervisor_private.published_session(m, t::timestamptz)::text as day
    from (values
      ('XNYS','2026-12-01 10:45+01'), ('XNYS','2026-12-24 18:19:59+00'),
      ('XNYS','2026-12-24 18:20+00'), ('XNYS','2027-01-04 14:30+01'),
      ('XTKS','2027-01-04 14:30+01'), ('XSES','2027-01-05 10:45+01'),
      ('XNYS','2036-01-02 10:45+01')) as checks(m,t)`);
console.log(JSON.stringify([aliases.rows.map(r => [r.symbol,r.market]), sessions.rows.map(r => r.day)]));
await db.close();
"""
    result = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, timeout=40,
                            input=json.dumps({"sql": sql, "tickers": tickers}),
                            capture_output=True, text=True, check=True)
    actual, days = json.loads(result.stdout)
    assert actual == expected
    assert days == ["2026-11-30", "2026-12-23", "2026-12-24", "2026-12-31",
                    "2027-01-04", None, None]
