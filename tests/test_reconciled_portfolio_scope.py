"""Use the same effective holdings in every private Radar reader."""
import pandas as pd
import pytest

from src.alert_runner import _snapshot_positions
from src.daily_digest_ui import _catalog
from src.hourly_market_refresh import market_universe
from src.journal import TradingJournal
from src.portfolio_snapshot import read_portfolio_scope
from src.radar_cycle import portfolio_context
from src.saved_close_report import _catalog_for_close
from src.supabase_journal import JournalStorageError


def test_snapshot_then_one_broker_sale_and_new_buy(tmp_path):
    journal = TradingJournal(tmp_path / "ledger.sqlite", owner="qa")
    journal.add_operation("OLD", "Compra", 1, 150, 0, "2026-10-12", account_name="A")
    journal.add_operation("ASTS", "Compra", 1, 130, 0, "2026-10-12", account_name="A")
    photo = pd.DataFrame([dict(snapshot_date="2026-12-18", platform=account,
        asset_name="AST", analysis_ticker="ASTS", asset_type="Acción", value_eur=amount)
        for account, amount in (("A", 130), ("B", 75))])
    journal.upsert_portfolio_snapshot_positions(photo, recorded_by="qa")
    current, costs = read_portfolio_scope(journal)
    assert costs.empty and len(current) == 2 and current.value_eur.sum() == 205
    journal.add_operation("ASTS", "Venta", 1, 150, 0, "2026-12-21", account_name="A")
    journal.add_operation("NEW", "Compra", 1, 50, 0, "2026-12-21", account_name="A")
    held = {"ASTS", "NEW"}
    assert set(market_universe(journal)) == _catalog(journal)[1] == _catalog_for_close(journal, "qa")[1] == held
    assert set(_snapshot_positions(journal)) == held
    positions, tickers = portfolio_context(journal)
    assert set(tickers) == held
    assert positions.loc[positions.analysis_ticker == "ASTS", "platform"].tolist() == ["B"]
    assert len(journal.list_operations()) == 4
    assert len(journal.list_portfolio_snapshot_positions()) == 2


def test_unverifiable_portfolio_cannot_be_treated_as_empty(tmp_path, monkeypatch):
    journal = TradingJournal(tmp_path / "ledger.sqlite", owner="qa")
    photo = pd.DataFrame({"owner": ["not-qa"]})
    monkeypatch.setattr(journal, "list_portfolio_snapshot_positions", lambda: photo)
    with pytest.raises(JournalStorageError):
        market_universe(journal)
    photo["owner"] = "qa"
    photo.attrs["possibly_truncated"] = True
    with pytest.raises(JournalStorageError):
        read_portfolio_scope(journal)
