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


@pytest.mark.parametrize("status", [401, 403, 429])
def test_provider_block_is_not_retried_with_another_host(monkeypatch, status):
    error = requests.HTTPError(response=SimpleNamespace(status_code=status))
    with pytest.raises(loader.DataDownloadError) as failed:
        observe(monkeypatch, chart(), first_error=error)
    assert failed.value.code == "provider_unavailable"
    assert len(failed.value.attempts) == 1


def daily_chart(*, padding=False):
    dates = ["2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24"]
    if padding:
        dates.insert(0, "2026-11-18")
    times = [int(pd.Timestamp(f"{day}T14:30Z").timestamp()) for day in dates]
    return {
        "meta": {"symbol": "TEST", "currency": "USD", "dataGranularity": "1d",
                 "exchangeTimezoneName": "America/New_York"},
        "timestamp": times,
        "indicators": {
            "quote": [{key: [value] * len(times) for key, value in
                       {"open": 100., "high": 105., "low": 95., "close": 101., "volume": 500}.items()}],
            "adjclose": [{"adjclose": [90.] * (len(times) - 1) + [101.]}],
        },
    }


def with_gap():
    row = daily_chart()
    row["indicators"]["adjclose"][0]["adjclose"][1] = None
    return row


def request_series(monkeypatch, calls, first, second, *, clock="2026-11-24T21:21Z"):
    def get(url, **kwargs):
        assert url in (loader.YAHOO_CHART_URL.format(symbol="TEST"),
                       loader.YAHOO_CHART_BACKUP.format(symbol="TEST"))
        calls.append((url, kwargs))
        value = first if len(calls) == 1 else second
        if isinstance(value, Exception):
            raise value
        return SimpleNamespace(raise_for_status=lambda: None,
                               json=lambda: {"chart": {"result": [value]}})

    monkeypatch.setattr(loader.requests, "get", get)
    monkeypatch.setattr(loader.yf, "download", lambda *a, **k: pytest.fail("No metadata"))
    return loader.download_prices("TEST", "2026-11-19", "2026-11-24",
        require_chart_metadata=True, validator=lambda t, f: _checked(t, f, clock, True, "USD")[0])


@pytest.mark.parametrize("gap", ["adjustment", "all_adjustments", "close", "empty_session"])
def test_adjustment_gap_uses_complete_second_window_without_padding(monkeypatch, gap):
    calls = []
    first = with_gap()
    if gap == "all_adjustments":
        del first["indicators"]["adjclose"]
    elif gap == "close":
        first["indicators"]["quote"][0]["close"][1] = None
    elif gap == "empty_session":
        for values in first["indicators"]["quote"][0].values():
            values[1] = None
    second = daily_chart(padding=True)
    second["indicators"]["adjclose"][0]["adjclose"][2] = 87.
    result = request_series(monkeypatch, calls, first, second)
    assert len(calls) == 2 and "query1." in calls[0][0] and "query2." in calls[1][0]
    primary, backup = [kwargs["params"] for _, kwargs in calls]
    assert backup["period1"] < primary["period1"] and backup["period2"] == primary["period2"]
    assert backup["interval"] == "1d" and backup["includeAdjustedClose"] == "true"
    assert result.index.tolist() == list(pd.to_datetime(
        ["2026-11-19", "2026-11-20", "2026-11-23", "2026-11-24"]))
    assert result.close.tolist() == pytest.approx([90., 87., 90., 101.])
    assert result.high.iloc[1] == pytest.approx(105 * 87 / 101)
    assert result.attrs["provider"] == "Yahoo Finance (serie alternativa)"
    assert result.attrs["provider_attempts"] == [
        {"provider": "Yahoo Finance (conexión directa)", "code": "adjustment_unverified"}]
    assert result.attrs["adjustment_status"] == "provider_confirmed"
    assert not result.attrs.get("invalid_adjusted_sessions")


@pytest.mark.parametrize("bad", [0., -1., float("inf"), float("nan"), True, "90"])
def test_adjustment_conflict_prevents_retry_even_alongside_a_gap(monkeypatch, bad):
    calls = []
    first = with_gap()
    first["indicators"]["adjclose"][0]["adjclose"][0] = bad
    with pytest.raises(loader.DataDownloadError) as failed:
        request_series(monkeypatch, calls, first, daily_chart())
    assert failed.value.code == "adjustment_unverified"
    assert len(calls) == 1


@pytest.mark.parametrize("defect", ["negative_volume", "inverted_range", "zero_close",
                                    "identity", "misaligned_adjustment", "duplicate", "currency"])
def test_gap_cannot_conceal_conflicting_history(monkeypatch, defect):
    calls = []
    first = with_gap()
    quote = first["indicators"]["quote"][0]
    if defect == "negative_volume":
        quote["volume"][0] = -1
    elif defect == "inverted_range":
        quote["low"][1] = 115.
    elif defect == "zero_close":
        quote["close"][1] = 0.
    elif defect == "identity":
        first["meta"]["symbol"] = "OTHER"
    elif defect == "currency":
        first["meta"]["currency"] = "AUD"
    elif defect == "misaligned_adjustment":
        first["indicators"]["adjclose"][0]["adjclose"].pop()
    elif defect == "duplicate":
        first["timestamp"][1] = first["timestamp"][0]
    with pytest.raises(loader.DataDownloadError):
        request_series(monkeypatch, calls, first, daily_chart())
    assert len(calls) == 1


@pytest.mark.parametrize("defect", ["complementary_gap", "lost_gap_date", "lost_valid_date",
                                    "changed_quote", "changed_adjustment", "changed_currency",
                                    "changed_identity", "stale", "blocked", "timeout"])
def test_incomplete_or_conflicting_retry_never_supplies_a_partial_history(monkeypatch, defect):
    calls = []
    second = daily_chart()
    quote = second["indicators"]["quote"][0]
    adjusted = second["indicators"]["adjclose"][0]["adjclose"]
    if defect == "complementary_gap":
        adjusted[0] = None
    elif defect in {"lost_gap_date", "lost_valid_date", "stale"}:
        index = {"lost_gap_date": 1, "lost_valid_date": 0, "stale": -1}[defect]
        for values in [second["timestamp"], adjusted, *quote.values()]:
            values.pop(index)
    elif defect == "changed_quote":
        quote["open"][1] = 102.
    elif defect == "changed_adjustment":
        adjusted[0] = 93.
    elif defect == "changed_currency":
        second["meta"]["currency"] = "EUR"
    elif defect == "changed_identity":
        second["meta"]["symbol"] = "OTHER"
    elif defect == "blocked":
        second = requests.HTTPError(response=SimpleNamespace(status_code=429))
    elif defect == "timeout":
        second = requests.Timeout("private detail")
    with pytest.raises(loader.DataDownloadError) as failed:
        request_series(monkeypatch, calls, with_gap(), second)
    assert len(calls) == len(failed.value.attempts) == 2
    assert failed.value.attempts[0]["code"] == "adjustment_unverified"
    if defect in {"complementary_gap", "blocked", "timeout"}:
        assert failed.value.code == "adjustment_unverified"
    assert "private detail" not in str(failed.value.attempts)


@pytest.mark.parametrize("adjustment", [None, 0., -1.])
def test_open_adjustment_gap_does_not_trigger_a_second_request(monkeypatch, adjustment):
    calls = []
    first = daily_chart()
    first["indicators"]["adjclose"][0]["adjclose"][-1] = adjustment
    first["indicators"]["quote"][0]["open"][-1] = 106.
    result = request_series(monkeypatch, calls, first, daily_chart(), clock="2026-11-24T21:10Z")
    assert len(calls) == 1
    assert result.index[-1] == pd.Timestamp("2026-11-23")


def test_unrequested_dates_cannot_be_used_as_history_on_retry(monkeypatch):
    calls = []
    first = daily_chart(padding=True)
    first["indicators"]["adjclose"][0]["adjclose"][2] = None
    result = request_series(monkeypatch, calls, first, daily_chart())
    assert len(calls) == 2
    assert result.index[0] == pd.Timestamp("2026-11-19")
    assert len(result) == 4
