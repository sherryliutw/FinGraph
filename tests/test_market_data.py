"""
tests/test_market_data.py — Unit tests for crawlers/market_data.py.

All yfinance network calls are mocked.  No real HTTP I/O.
"""
from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from crawlers.market_data import (
    DAY_OFFSETS,
    _baseline_ticker,
    _get_close_prices,
    _nearest_close,
    _yf_ticker,
    fetch_price_movement,
    fetch_price_movements,
)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _price_df(day_price_map: dict[date, float]) -> pd.DataFrame:
    """Build a minimal yfinance-style history DataFrame from {date: close}."""
    index = pd.DatetimeIndex(
        [pd.Timestamp(d, tz="UTC") for d in sorted(day_price_map)]
    )
    return pd.DataFrame(
        {"Close": [day_price_map[d] for d in sorted(day_price_map)]},
        index=index,
    )


def _mock_ticker(price_map: dict[date, float]) -> MagicMock:
    """Return a yfinance.Ticker mock whose .history() yields price_map."""
    t = MagicMock()
    t.history.return_value = _price_df(price_map)
    return t


def _consecutive_prices(
    start: date,
    count: int,
    start_price: float = 100.0,
    step: float = 1.0,
) -> dict[date, float]:
    """Return count consecutive trading-day prices starting from start."""
    return {start + timedelta(days=i): start_price + i * step for i in range(count)}


# ── _yf_ticker ────────────────────────────────────────────────────────────────

class TestYfTicker:
    def test_tw_exchange_returns_ticker_tw_dot_tw(self):
        assert _yf_ticker(None, "2330", "TWSE") == "2330.TW"

    def test_tpex_exchange_returns_ticker_tw_dot_tw(self):
        assert _yf_ticker(None, "6505", "TPEx") == "6505.TW"

    def test_us_exchange_returns_plain_ticker(self):
        assert _yf_ticker("NVDA", None, "NASDAQ") == "NVDA"

    def test_us_exchange_prefers_ticker_over_ticker_tw(self):
        assert _yf_ticker("TSM", "2330", "NYSE") == "TSM"

    def test_fallback_to_ticker_tw_dot_tw_when_no_exchange(self):
        assert _yf_ticker(None, "2330", None) == "2330.TW"

    def test_plain_ticker_used_when_no_exchange_and_no_ticker_tw(self):
        assert _yf_ticker("NVDA", None, None) == "NVDA"

    def test_returns_none_when_both_tickers_missing(self):
        assert _yf_ticker(None, None, "TWSE") is None

    def test_returns_none_when_all_none(self):
        assert _yf_ticker(None, None, None) is None


# ── _baseline_ticker ──────────────────────────────────────────────────────────

class TestBaselineTicker:
    def test_twse_uses_taiex(self):
        assert _baseline_ticker("TWSE") == "^TWII"

    def test_tpex_uses_taiex(self):
        assert _baseline_ticker("TPEx") == "^TWII"

    def test_nyse_uses_sp500(self):
        assert _baseline_ticker("NYSE") == "^GSPC"

    def test_nasdaq_uses_sp500(self):
        assert _baseline_ticker("NASDAQ") == "^GSPC"

    def test_unknown_exchange_defaults_to_sp500(self):
        assert _baseline_ticker("OTHER") == "^GSPC"

    def test_none_exchange_defaults_to_sp500(self):
        assert _baseline_ticker(None) == "^GSPC"


# ── _nearest_close ────────────────────────────────────────────────────────────

class TestNearestClose:
    def _prices(self) -> dict[date, float]:
        mon = date(2026, 3, 23)  # Monday
        # Mon/Tue/Wed available; Thu/Fri/weekend missing; next Mon available
        return {
            mon:                       100.0,
            mon + timedelta(days=1):   101.0,  # Tue
            mon + timedelta(days=2):   102.0,  # Wed
            mon + timedelta(days=7):   107.0,  # next Monday
        }

    def test_exact_date_match(self):
        prices = self._prices()
        target = date(2026, 3, 23)
        d, p = _nearest_close(prices, target, search_forward=True)
        assert d == target
        assert p == 100.0

    def test_forward_search_skips_weekend(self):
        prices = self._prices()
        # Thursday — not in prices, next available is next Monday (+4 days)
        target = date(2026, 3, 26)  # Thu
        d, p = _nearest_close(prices, target, search_forward=True)
        assert d == date(2026, 3, 30)  # next Monday
        assert p == 107.0

    def test_backward_search(self):
        prices = self._prices()
        # Thursday — backward search finds Wednesday
        target = date(2026, 3, 26)  # Thu
        d, p = _nearest_close(prices, target, search_forward=False)
        assert d == date(2026, 3, 25)  # Wed
        assert p == 102.0

    def test_returns_none_none_when_no_close_within_7_days(self):
        prices = {date(2026, 3, 1): 50.0}
        target = date(2026, 3, 20)  # >7 days away
        d, p = _nearest_close(prices, target, search_forward=True)
        assert d is None
        assert p is None

    def test_empty_prices_returns_none_none(self):
        d, p = _nearest_close({}, date(2026, 3, 23))
        assert d is None
        assert p is None

    def test_searches_exactly_7_days(self):
        target = date(2026, 3, 23)
        prices = {target + timedelta(days=7): 99.0}
        d, p = _nearest_close(prices, target, search_forward=True)
        assert d == target + timedelta(days=7)

    def test_does_not_search_beyond_7_days(self):
        target = date(2026, 3, 23)
        prices = {target + timedelta(days=8): 99.0}
        d, p = _nearest_close(prices, target, search_forward=True)
        assert d is None


# ── _get_close_prices ─────────────────────────────────────────────────────────

class TestGetClosePrices:
    def test_returns_date_to_float_mapping(self):
        start = date(2026, 3, 24)
        price_map = _consecutive_prices(start, 3)
        with patch("yfinance.Ticker", return_value=_mock_ticker(price_map)):
            result = _get_close_prices("2330.TW", start, start + timedelta(days=9))
        assert len(result) == 3
        assert result[start] == pytest.approx(100.0)
        assert result[start + timedelta(days=1)] == pytest.approx(101.0)

    def test_empty_dataframe_returns_empty_dict(self):
        ticker_mock = MagicMock()
        ticker_mock.history.return_value = pd.DataFrame()
        with patch("yfinance.Ticker", return_value=ticker_mock):
            result = _get_close_prices("INVALID", date(2026, 3, 24), date(2026, 3, 31))
        assert result == {}

    def test_exception_returns_empty_dict(self):
        ticker_mock = MagicMock()
        ticker_mock.history.side_effect = RuntimeError("network error")
        with patch("yfinance.Ticker", return_value=ticker_mock):
            result = _get_close_prices("2330.TW", date(2026, 3, 24), date(2026, 3, 31))
        assert result == {}

    def test_requests_one_extra_day_beyond_to_date(self):
        """yfinance history end is exclusive — we must add 1 day."""
        ticker_mock = MagicMock()
        ticker_mock.history.return_value = pd.DataFrame()
        to_date = date(2026, 3, 31)
        with patch("yfinance.Ticker", return_value=ticker_mock):
            _get_close_prices("TSM", date(2026, 3, 24), to_date)
        call_kwargs = ticker_mock.history.call_args[1]
        assert call_kwargs["end"] == (to_date + timedelta(days=1)).isoformat()


# ── fetch_price_movement ──────────────────────────────────────────────────────

class TestFetchPriceMovement:
    """Test through fetch_price_movement by patching _get_close_prices."""

    _START = date(2026, 3, 24)  # Monday

    def _tw_prices(self) -> dict[date, float]:
        """TSMC prices: Mon=600, Tue=606, Thu=612, Mon+7=621."""
        return {
            self._START:                          600.0,   # base (day 0)
            self._START + timedelta(days=1):      606.0,   # day +1
            self._START + timedelta(days=3):      612.0,   # day +3
            self._START + timedelta(days=7):      621.0,   # day +7
        }

    def _twii_prices(self) -> dict[date, float]:
        """TAIEX prices: parallel movement."""
        return {
            self._START:                          20000.0,
            self._START + timedelta(days=1):      20100.0,
            self._START + timedelta(days=3):      20200.0,
            self._START + timedelta(days=7):      20300.0,
        }

    def _nvda_prices(self) -> dict[date, float]:
        return {
            self._START:                          800.0,
            self._START + timedelta(days=1):      816.0,   # +2 %
            self._START + timedelta(days=3):      832.0,   # +4 %
            self._START + timedelta(days=7):      848.0,   # +6 %
        }

    def _gspc_prices(self) -> dict[date, float]:
        return {
            self._START:                          5000.0,
            self._START + timedelta(days=1):      5025.0,  # +0.5 %
            self._START + timedelta(days=3):      5050.0,  # +1.0 %
            self._START + timedelta(days=7):      5100.0,  # +2.0 %
        }

    # ── helpers ────────────────────────────────────────────────────────────────

    def _run(self, stock_map, baseline_map, ticker="2330.TW", bl="^TWII"):
        side_effects = [stock_map, baseline_map]
        with patch(
            "crawlers.market_data._get_close_prices", side_effect=side_effects
        ):
            return fetch_price_movement(ticker, bl, self._START)

    # ── TW ticker (2330.TW) ────────────────────────────────────────────────────

    def test_tw_returns_three_data_points(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        assert len(result["data_points"]) == 3
        assert [dp["days"] for dp in result["data_points"]] == [1, 3, 7]

    def test_tw_day1_return_correct(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        dp1 = result["data_points"][0]
        # (606 - 600) / 600 * 100 = 1.0
        assert dp1["days"] == 1
        assert dp1["change_pct"] == pytest.approx(1.0)
        assert dp1["price"] == pytest.approx(606.0)

    def test_tw_day3_return_correct(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        dp3 = result["data_points"][1]
        # (612 - 600) / 600 * 100 = 2.0
        assert dp3["change_pct"] == pytest.approx(2.0)

    def test_tw_day7_return_correct(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        dp7 = result["data_points"][2]
        # (621 - 600) / 600 * 100 = 3.5
        assert dp7["change_pct"] == pytest.approx(3.5)

    def test_tw_baseline_is_taiex(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        assert result["baseline_ticker"] == "^TWII"

    def test_tw_base_price_and_date(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        assert result["base_price"] == pytest.approx(600.0)
        assert result["base_date"] == self._START.isoformat()

    # ── US ticker (NVDA) ───────────────────────────────────────────────────────

    def test_us_ticker_baseline_is_sp500(self):
        result = self._run(self._nvda_prices(), self._gspc_prices(), "NVDA", "^GSPC")
        assert result["baseline_ticker"] == "^GSPC"

    def test_us_day1_return_correct(self):
        result = self._run(self._nvda_prices(), self._gspc_prices(), "NVDA", "^GSPC")
        dp1 = result["data_points"][0]
        # (816 - 800) / 800 * 100 = 2.0
        assert dp1["change_pct"] == pytest.approx(2.0)

    # ── Baseline comparison (vs_market_pct) ────────────────────────────────────

    def test_vs_market_is_stock_return_minus_baseline(self):
        result = self._run(self._nvda_prices(), self._gspc_prices(), "NVDA", "^GSPC")
        dp1 = result["data_points"][0]
        # stock +2.0 %, S&P +0.5 % → vs_market = +1.5 %
        assert dp1["baseline_change_pct"] == pytest.approx(0.5)
        assert dp1["vs_market_pct"] == pytest.approx(1.5)

    def test_vs_market_day3(self):
        result = self._run(self._nvda_prices(), self._gspc_prices(), "NVDA", "^GSPC")
        dp3 = result["data_points"][1]
        # stock +4 %, S&P +1 % → vs_market = +3 %
        assert dp3["vs_market_pct"] == pytest.approx(3.0)

    def test_vs_market_day7(self):
        result = self._run(self._nvda_prices(), self._gspc_prices(), "NVDA", "^GSPC")
        dp7 = result["data_points"][2]
        # stock +6 %, S&P +2 % → vs_market = +4 %
        assert dp7["vs_market_pct"] == pytest.approx(4.0)

    def test_tw_vs_market_comparison(self):
        result = self._run(self._tw_prices(), self._twii_prices())
        dp1 = result["data_points"][0]
        # stock +1.0 %, TAIEX (20100-20000)/20000*100 = +0.5 % → vs_market = +0.5 %
        assert dp1["baseline_change_pct"] == pytest.approx(0.5)
        assert dp1["vs_market_pct"] == pytest.approx(0.5)

    # ── Weekend / holiday gaps ─────────────────────────────────────────────────

    def test_weekend_gap_resolved_forward(self):
        """Day +1 falls on a weekend — nearest forward close is used."""
        start = date(2026, 3, 27)  # Friday
        # Only Mon available for the +1 day target (Saturday)
        stock_prices = {
            start:                         100.0,
            start + timedelta(days=3):     103.0,  # Monday (+3 days from Fri)
            start + timedelta(days=5):     105.0,
            start + timedelta(days=7):     107.0,
        }
        baseline_prices = {
            start:                         1000.0,
            start + timedelta(days=3):     1010.0,
            start + timedelta(days=5):     1015.0,
            start + timedelta(days=7):     1020.0,
        }
        with patch(
            "crawlers.market_data._get_close_prices",
            side_effect=[stock_prices, baseline_prices],
        ):
            result = fetch_price_movement("2330.TW", "^TWII", start)

        # Day +1 target is Saturday; nearest forward is Monday (+3)
        dp1 = result["data_points"][0]
        assert dp1["price"] == pytest.approx(103.0)
        assert dp1["change_pct"] == pytest.approx(3.0)

    def test_holiday_gap_all_offsets_still_populated(self):
        """Even with gaps, all three offsets are present in data_points."""
        start = date(2026, 3, 24)
        # Only day 0, 2, 5, 8 available (simulating patchy calendar)
        stock_prices = {
            start:                         100.0,
            start + timedelta(days=2):     102.0,
            start + timedelta(days=5):     105.0,
            start + timedelta(days=8):     108.0,
        }
        baseline_prices = {k: v * 10 for k, v in stock_prices.items()}
        with patch(
            "crawlers.market_data._get_close_prices",
            side_effect=[stock_prices, baseline_prices],
        ):
            result = fetch_price_movement("2330.TW", "^TWII", start)

        assert len(result["data_points"]) == 3
        # None of the change_pct values should be None (nearest forward fills them)
        for dp in result["data_points"]:
            assert dp["change_pct"] is not None

    # ── Missing / invalid tickers ──────────────────────────────────────────────

    def test_delisted_ticker_returns_error_dict(self):
        with patch(
            "crawlers.market_data._get_close_prices", return_value={}
        ):
            result = fetch_price_movement("DELISTED.TW", "^TWII", date(2026, 3, 24))

        assert result["error"] is not None
        assert "DELISTED.TW" in result["error"]
        assert result["data_points"] == []

    def test_invalid_ticker_does_not_crash(self):
        with patch(
            "crawlers.market_data._get_close_prices", return_value={}
        ):
            result = fetch_price_movement("????", "^GSPC", date(2026, 3, 24))

        assert result["error"] is not None
        assert result["data_points"] == []

    def test_missing_baseline_data_sets_baseline_fields_to_none(self):
        """If baseline fetch returns {}, vs_market_pct should be None, not crash."""
        stock_prices = _consecutive_prices(date(2026, 3, 24), 10)
        with patch(
            "crawlers.market_data._get_close_prices",
            side_effect=[stock_prices, {}],  # baseline empty
        ):
            result = fetch_price_movement("2330.TW", "^TWII", date(2026, 3, 24))

        assert result["error"] is None
        for dp in result["data_points"]:
            assert dp["baseline_change_pct"] is None
            assert dp["vs_market_pct"] is None
            assert dp["change_pct"] is not None  # stock return still works

    def test_offset_with_no_price_within_7_days_is_none(self):
        """An offset where no price exists within 7 days yields None fields."""
        start = date(2026, 3, 24)
        # Only base price; nothing for +1, +3, +7
        stock_prices = {start: 100.0}
        baseline_prices = {start: 5000.0}
        with patch(
            "crawlers.market_data._get_close_prices",
            side_effect=[stock_prices, baseline_prices],
        ):
            result = fetch_price_movement("2330.TW", "^TWII", start)

        for dp in result["data_points"]:
            assert dp["price"] is None
            assert dp["change_pct"] is None


# ── fetch_price_movements (batch) ─────────────────────────────────────────────

class TestFetchPriceMovements:
    _START_STR = "2026-03-24"
    _START = date(2026, 3, 24)

    def _prices(self) -> dict[date, float]:
        return _consecutive_prices(self._START, 10)

    def test_returns_one_result_per_company(self):
        companies = [
            {"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"},
            {"canonical_name_en": "NVIDIA", "ticker": "NVDA", "exchange": "NASDAQ"},
        ]
        with patch(
            "crawlers.market_data._get_close_prices", return_value=self._prices()
        ):
            results = fetch_price_movements(companies, self._START_STR)

        assert len(results) == 2

    def test_tw_company_uses_taiex_baseline(self):
        companies = [
            {"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"},
        ]
        with patch(
            "crawlers.market_data._get_close_prices", return_value=self._prices()
        ):
            results = fetch_price_movements(companies, self._START_STR)

        assert results[0]["baseline_ticker"] == "^TWII"

    def test_us_company_uses_sp500_baseline(self):
        companies = [
            {"canonical_name_en": "NVIDIA", "ticker": "NVDA", "exchange": "NASDAQ"},
        ]
        with patch(
            "crawlers.market_data._get_close_prices", return_value=self._prices()
        ):
            results = fetch_price_movements(companies, self._START_STR)

        assert results[0]["baseline_ticker"] == "^GSPC"

    def test_canonical_name_en_propagated(self):
        companies = [
            {"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"},
        ]
        with patch(
            "crawlers.market_data._get_close_prices", return_value=self._prices()
        ):
            results = fetch_price_movements(companies, self._START_STR)

        assert results[0]["canonical_name_en"] == "TSMC"

    def test_company_with_no_ticker_returns_error(self):
        companies = [
            {"canonical_name_en": "Mystery Co", "ticker": None, "ticker_tw": None, "exchange": "TWSE"},
        ]
        results = fetch_price_movements(companies, self._START_STR)
        assert results[0]["error"] == "No ticker available"
        assert results[0]["data_points"] == []

    def test_invalid_start_date_returns_error_list(self):
        companies = [{"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"}]
        results = fetch_price_movements(companies, "not-a-date")
        assert len(results) == 1
        assert "Invalid start_date" in results[0]["error"]

    def test_empty_company_list_returns_empty_list(self):
        results = fetch_price_movements([], self._START_STR)
        assert results == []

    def test_delisted_ticker_does_not_abort_batch(self):
        """One bad ticker must not prevent other companies from being processed."""
        companies = [
            {"canonical_name_en": "Bad Co", "ticker": "DEAD", "exchange": "NYSE"},
            {"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"},
        ]
        price_data = self._prices()
        # First company → empty (delisted); second → real data
        with patch(
            "crawlers.market_data._get_close_prices",
            side_effect=[{}, {}, price_data, price_data],
        ):
            results = fetch_price_movements(companies, self._START_STR)

        assert len(results) == 2
        assert results[0]["error"] is not None      # Bad Co
        assert results[1]["error"] is None           # TSMC
        assert len(results[1]["data_points"]) == 3
