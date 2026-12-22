"""Reproduce incomplete provider responses, never contacting the network."""
from types import SimpleNamespace

import pandas as pd
import pytest
import requests

from src import data_loader as loader
from src.radar_inputs import _checked


def chart():
    # Sydney's regular opening falls on the previous UTC day. The last bar
    # is corroborated by the provider's end-of-session trade metadata.
    times = [int(pd.Timestamp(t).timestamp()) for t in
             ("2024-12-17T23:00Z", "2024-12-18T23:00Z", "2024-12-19T05:10Z")]
    return {"meta": {"symbol": "TEST.AX", "currency": "AUD", "dataGranularity": "1d",
                     "exchangeTimezoneName": "Australia/Sydney",
                     "regularMarketTime": times[-1], "regularMarketPrice": 1.74},
            "timestamp": times,
            "indicators": {"quote": [{"open": [2., 1.78, 1.78], "high": [2., 1.805, 1.805],
                                      "low": [1.71, 1.73, 1.73], "volume": [719, 101, 101],
                                      "close": [1.81, None, 1.7400000095367432]}],
                           "adjclose": [{"adjclose": [1.80, None, 1.7400000095367432]}]}}


def observe(monkeypatch, response, *, first_error=None, clock="2024-12-19T06:00Z"):
    def get(url, **kwargs):
        assert "finance.yahoo.com" in url
        if first_error and "query1." in url:
            raise first_error
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"chart": {"result": [response]}})

    monkeypatch.setattr(loader.requests, "get", get)
    monkeypatch.setattr(loader.yf, "download", lambda *a, **k: pytest.fail("No metadata"))
    return loader.download_prices("TEST.AX", "2024-12-18", "2024-12-19",
        require_chart_metadata=True, validator=lambda t, f: _checked(t, f, clock, True, "AUD")[0])


def test_final_bar_is_used_whole_without_losing_any_historical_session(monkeypatch):
    frame = observe(monkeypatch, chart())
    assert frame.index.tolist() == list(pd.to_datetime(["2024-12-18", "2024-12-19"]))
    assert frame.attrs["confirmed_final_bar"] == "2024-12-19"
    assert frame.close.iloc[0] == pytest.approx(1.80)
    assert frame.close.iloc[-1] == 1.7400000095367432
    assert frame.volume.iloc[-1] == 101
    before_margin = observe(monkeypatch, chart(), clock="2024-12-19T05:15Z")
    assert before_margin.index[-1] == pd.Timestamp("2024-12-18")


@pytest.mark.parametrize("defect", [
    "two_closes", "different_open", "different_volume", "wrong_time", "wrong_price",
    "wrong_opening", "too_early", "bad_adjustment", "other_duplicate", "bad_history",
    "currency", "identity", "non_null_placeholder", "overflow",
])
def test_duplicate_is_not_a_license_to_repair_bad_data(monkeypatch, defect):
    row = chart()
    quote = row["indicators"]["quote"][0]
    meta = row["meta"]
    if defect == "two_closes":
        quote["close"][1] = 1.74
    elif defect == "non_null_placeholder":
        quote["close"][1] = float("nan")
    elif defect == "overflow":
        quote["high"][1:] = [1e50, 1e50]
        quote["close"][-1] = row["indicators"]["adjclose"][0]["adjclose"][-1] = 1e49
        meta["regularMarketPrice"] = 1e48
    elif defect == "different_open":
        quote["open"][1] = 1.75
    elif defect == "different_volume":
        quote["volume"][1] = 90
    elif defect == "wrong_time":
        meta["regularMarketTime"] -= 1
    elif defect == "wrong_price":
        meta["regularMarketPrice"] = 1.73
    elif defect == "wrong_opening":
        row["timestamp"][1] += 60
    elif defect == "too_early":
        row["timestamp"][-1] -= 3600
        meta["regularMarketTime"] = row["timestamp"][-1]
    elif defect == "bad_adjustment":
        row["indicators"]["adjclose"][0]["adjclose"][-1] = None
    elif defect == "other_duplicate":
        row["timestamp"][0] = row["timestamp"][1]
    elif defect == "bad_history":
        quote["low"][0] = 1.89
    elif defect == "currency":
        meta["currency"] = "USD"
    elif defect == "identity":
        meta["symbol"] = "OTHER.AX"
    with pytest.raises(loader.DataDownloadError):
        observe(monkeypatch, row)


def test_transport_fallback_validates_a_whole_second_response(monkeypatch):
    frame = observe(monkeypatch, chart(), first_error=requests.Timeout("provider"))
    assert len(frame.attrs["provider_attempts"]) == 1
    assert frame.attrs["provider_attempts"][0]["code"] == "download_unavailable"
    assert frame.attrs["quote_currency"] == "AUD"
    invalid = chart()
    invalid["indicators"]["quote"][0]["high"][0] = 1.
    with pytest.raises(loader.DataDownloadError) as failed:
        observe(monkeypatch, invalid, first_error=requests.Timeout("provider"))
    assert failed.value.code == "invalid_ohlc"


def test_provider_rate_limit_is_not_retried_with_another_host(monkeypatch):
    error = requests.HTTPError(response=SimpleNamespace(status_code=429))
    with pytest.raises(loader.DataDownloadError) as failed:
        observe(monkeypatch, chart(), first_error=error)
    assert failed.value.code == "provider_unavailable"
    assert len(failed.value.attempts) == 1
