"""
Market data crawler — yfinance post-event price tracker (Step 17).

Fetches stock prices for ranked companies at +1/+3/+7 days after an event
and compares them to their respective market baseline (^TWII for TW stocks,
^GSPC for US-listed stocks).

Usage:
    from crawlers.market_data import fetch_price_movements
    results = fetch_price_movements(
        companies=[{"canonical_name_en": "TSMC", "ticker_tw": "2330", "exchange": "TWSE"}],
        start_date="2025-01-10",
    )
"""
from __future__ import annotations

import logging
from datetime import date, timedelta
from typing import Any

logger = logging.getLogger(__name__)

# ── Anaconda/macOS _sqlite3 workaround ────────────────────────────────────────
# yfinance uses peewee + SQLite for its TZ and Cookie caches, which triggers
# the same _sqlite3 symbol-not-found crash on macOS with Anaconda Python.
# Swap in yfinance's own no-op dummy caches before the first Ticker() call.
try:
    import yfinance.cache as _yf_cache
    _yf_cache._TzCacheManager._tz_cache = _yf_cache._TzCacheDummy()
    _yf_cache._CookieCacheManager._Cookie_cache = _yf_cache._CookieCacheDummy()
except Exception:
    pass  # best-effort; will fail loudly later if yfinance is truly broken
# ─────────────────────────────────────────────────────────────────────────────

DAY_OFFSETS = [1, 3, 7]

# yfinance market baseline indices
_BASELINE: dict[str, str] = {
    "TWSE":   "^TWII",
    "TPEx":   "^TWII",
    "NYSE":   "^GSPC",
    "NASDAQ": "^GSPC",
}
_DEFAULT_BASELINE = "^GSPC"


def _yf_ticker(ticker: str | None, ticker_tw: str | None, exchange: str | None) -> str | None:
    """Return the yfinance-compatible ticker string for a company."""
    if exchange in ("TWSE", "TPEx") and ticker_tw:
        return f"{ticker_tw}.TW"
    if ticker:
        return ticker
    if ticker_tw:
        return f"{ticker_tw}.TW"
    return None


def _baseline_ticker(exchange: str | None) -> str:
    return _BASELINE.get(exchange or "", _DEFAULT_BASELINE)


def _get_close_prices(yf_ticker: str, from_date: date, to_date: date) -> dict[date, float]:
    """
    Download daily closing prices for `yf_ticker` between from_date and to_date (inclusive).
    Returns {date: close_price}.  Returns {} on any error.
    """
    try:
        import yfinance as yf
        ticker_obj = yf.Ticker(yf_ticker)
        df = ticker_obj.history(
            start=from_date.isoformat(),
            end=(to_date + timedelta(days=1)).isoformat(),
            auto_adjust=True,
        )
        if df.empty:
            return {}
        # Index is timezone-aware; normalise to plain date keys
        return {d.date(): float(row["Close"]) for d, row in df.iterrows()}
    except Exception as exc:
        logger.warning("yfinance fetch failed for %s: %s", yf_ticker, exc)
        return {}


def _nearest_close(prices: dict[date, float], target: date, search_forward: bool = True) -> tuple[date | None, float | None]:
    """
    Return the nearest available trading-day close at or after (search_forward=True)
    or at or before (search_forward=False) `target`.
    Searches up to 7 calendar days in either direction.
    """
    direction = 1 if search_forward else -1
    for delta in range(8):
        d = target + timedelta(days=direction * delta)
        if d in prices:
            return d, prices[d]
    return None, None


def fetch_price_movement(
    yf_ticker: str,
    baseline_ticker: str,
    start_date: date,
    day_offsets: list[int] = DAY_OFFSETS,
) -> dict[str, Any]:
    """
    Fetch price movements for a single company ticker vs its market baseline.

    Returns a dict with:
      ticker, baseline_ticker,
      data_points: [{days, date, price, change_pct, baseline_change_pct, vs_market_pct}]
      error: str | None
    """
    max_offset = max(day_offsets)
    fetch_to = start_date + timedelta(days=max_offset + 10)  # buffer for non-trading days
    today = date.today()
    if fetch_to > today:
        fetch_to = today

    stock_prices = _get_close_prices(yf_ticker, start_date, fetch_to)
    base_prices = _get_close_prices(baseline_ticker, start_date, fetch_to)

    if not stock_prices:
        return {
            "ticker": yf_ticker,
            "baseline_ticker": baseline_ticker,
            "data_points": [],
            "error": f"No price data returned for {yf_ticker}",
        }

    # Base price: nearest trading day at or after start_date
    base_date, base_price = _nearest_close(stock_prices, start_date, search_forward=True)
    base_bl_date, base_bl_price = _nearest_close(base_prices, start_date, search_forward=True)

    data_points: list[dict[str, Any]] = []

    for offset in day_offsets:
        target = start_date + timedelta(days=offset)
        t_date, t_price = _nearest_close(stock_prices, target, search_forward=True)
        bl_date, bl_price = _nearest_close(base_prices, target, search_forward=True)

        if t_price is None or base_price is None:
            data_points.append({"days": offset, "date": None, "price": None,
                                 "change_pct": None, "baseline_change_pct": None,
                                 "vs_market_pct": None})
            continue

        change_pct = (t_price - base_price) / base_price * 100

        bl_change_pct: float | None = None
        vs_market_pct: float | None = None
        if bl_price is not None and base_bl_price is not None and base_bl_price != 0:
            bl_change_pct = (bl_price - base_bl_price) / base_bl_price * 100
            vs_market_pct = change_pct - bl_change_pct

        data_points.append({
            "days": offset,
            "date": t_date.isoformat() if t_date else None,
            "price": round(t_price, 2),
            "change_pct": round(change_pct, 2),
            "baseline_change_pct": round(bl_change_pct, 2) if bl_change_pct is not None else None,
            "vs_market_pct": round(vs_market_pct, 2) if vs_market_pct is not None else None,
        })

    return {
        "ticker": yf_ticker,
        "baseline_ticker": baseline_ticker,
        "base_price": round(base_price, 2) if base_price else None,
        "base_date": base_date.isoformat() if base_date else None,
        "data_points": data_points,
        "error": None,
    }


def fetch_price_movements(
    companies: list[dict[str, Any]],
    start_date: str,
) -> list[dict[str, Any]]:
    """
    Batch-fetch price movements for a list of company dicts.

    Each company dict must have: canonical_name_en, and ideally ticker / ticker_tw / exchange.
    start_date: ISO date string "YYYY-MM-DD" — the event date to measure from.

    Returns a list of result dicts (one per company), each matching the
    CompanyPriceMovement schema.
    """
    try:
        sd = date.fromisoformat(start_date)
    except ValueError:
        return [{"error": f"Invalid start_date: {start_date!r}", "data_points": []}]

    results: list[dict[str, Any]] = []
    for c in companies:
        name = c.get("canonical_name_en", "?")
        ticker = c.get("ticker")
        ticker_tw = c.get("ticker_tw")
        exchange = c.get("exchange")

        yf_t = _yf_ticker(ticker, ticker_tw, exchange)
        if not yf_t:
            results.append({
                "canonical_name_en": name,
                "yf_ticker": None,
                "exchange": exchange,
                "baseline_ticker": None,
                "data_points": [],
                "error": "No ticker available",
            })
            continue

        bl_t = _baseline_ticker(exchange)
        movement = fetch_price_movement(yf_t, bl_t, sd)
        movement["canonical_name_en"] = name
        movement["exchange"] = exchange
        results.append(movement)

    return results
