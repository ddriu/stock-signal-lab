"""Local authenticated Chrome fixture. Test credentials and synthetic provider only.

Run: SSL_RADAR_BROWSER_QA_DIR=/path/to/empty/dir PYTHONPATH=. streamlit run
tests/browser_close_circuit_fixture.py --server.address=127.0.0.1 --server.headless=true
"""
import os
from pathlib import Path
import sqlite3
from time import sleep

import numpy as np
import pandas as pd
import requests
import streamlit as st

import app
from src import auth, radar_inputs
from src.auth import AuthConfig, hash_password
from src.hourly_market_schedule import _calendar
from src.journal import TradingJournal
from src.storage import GROUP_PORTFOLIO_OWNER


ROOT = Path(os.environ["SSL_RADAR_BROWSER_QA_DIR"]).resolve()
ROOT.mkdir(parents=True, exist_ok=True)
USERS = {"qa", "qa2"}


@st.cache_resource
def accounts():
    return {user: AuthConfig(user, hash_password("local-radar-qa", iterations=100_000),
                             display_name=user) for user in USERS}


@st.cache_resource
def journal_for(owner):
    if owner not in USERS | {GROUP_PORTFOLIO_OWNER}:
        raise ValueError("This sandbox does not have that owner.")
    journal = TradingJournal(ROOT / f"{owner}.sqlite", owner=owner)
    if journal.list_favorites().empty:
        if owner == "qa":
            for i in range(178):
                ticker = f"QA{i:03d}{('', '.L', '.MC')[i%3]}"
                journal.add_favorite(ticker, name=f"Empresa QA {i:03d}", recorded_by=owner)
            for ticker in ("BROKEN", "UNKNOWN.MU"):
                journal.add_favorite(ticker, name=ticker, recorded_by=owner)
        elif owner == "qa2":
            journal.add_favorite("ANOTHER", name="Solo cuenta QA2", recorded_by=owner)
    return journal


def forbidden(*args, **kwargs):
    raise AssertionError("This local browser fixture cannot make external HTTP calls.")


# Session script bindings are captured by provider functions submitted to the
# pool. Bind the real authenticated journal via the reader, not via globals.
class LocalReader(radar_inputs.RadarInputReader):
    def __init__(self, journal, **kwargs):
        owner = journal.owner
        def prices(*args, **named):
            return _price_for(owner, *args, **named)
        def fundamentals(*args):
            return _fundamentals_for(owner, *args)
        super().__init__(journal, **kwargs, price_loader=prices, fundamental_loader=fundamentals)


def _price_for(owner, ticker, start, end, *, auto_adjust, **kwargs):
    log_request(owner, ticker, "prices")
    sleep(0.18)
    if ticker == "BROKEN":
        raise RuntimeError("Proveedor simulado sin respuesta")
    days = _calendar(ticker).sessions_in_range(pd.Timestamp(start), pd.Timestamp(end))
    close = np.linspace(80., 100., len(days))
    frame = pd.DataFrame({"open": close, "high": close + 1, "low": close - 1,
                          "close": close, "volume": 1_000_000}, index=days)
    frame.attrs.update(ticker=ticker, provider="Proveedor QA",
        quote_currency="GBp" if ticker.endswith(".L") else "EUR" if ticker.endswith(".MC") else "USD",
        auto_adjust=auto_adjust, adjustment_status="provider_confirmed")
    return frame


def _fundamentals_for(owner, ticker):
    log_request(owner, ticker, "fundamentals")
    return {"symbol": ticker, "sector": "Technology"}


def log_request(owner, ticker, phase):
    if owner not in USERS:
        raise ValueError("Unexpected provider owner")
    with sqlite3.connect(ROOT / f"{owner}.sqlite") as connection:
        connection.execute("CREATE TABLE IF NOT EXISTS qa_provider_calls(ticker TEXT, phase TEXT)")
        connection.execute("INSERT INTO qa_provider_calls VALUES (?, ?)", (ticker, phase))


auth.load_auth_accounts = accounts
app.load_auth_accounts = accounts
app.cached_journal = journal_for
app.RadarInputReader = LocalReader
app.cached_download = forbidden
app.load_market_data = forbidden
app.persistent_journal_enabled = lambda: True
requests.sessions.Session.request = forbidden

app.run_app()
