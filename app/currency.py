"""Currency normalization — §11.

Every monetary reward is priced into two reference currencies, USD and INR, so the
whole dataset is sortable and comparable regardless of what a source quoted. The raw
`reward_amount` / `reward_currency` are never touched; `reward_usd` / `reward_inr`
are *derived* columns computed here and stored alongside the reward they price.

Rates come from Frankfurter (free, key-less, ECB-backed) and are cached in `fx_rates`
**once per UTC day**: the first conversion of the day hits the API and stores the day's
multipliers; every later conversion that day — across items and across re-runs — reads
the cache. One API call per day, never per item.

Design seams:
  * The converter takes an injected `client`, so tests drive it fully offline.
  * It NEVER raises into the pipeline. A provider outage falls back to the most recent
    cached rates; if there are none at all, conversions return (None, None) and the item
    simply carries null priced columns rather than aborting the scrape.
"""

from __future__ import annotations

import sqlite3
import sys
from datetime import datetime, timezone

from . import db
from .config import settings
from .models import RawItem
from .net import RateLimitedClient
from .rewards import parse_valuation

# The currencies we can price. Deliberately tied to what rewards.parse_reward can emit
# (USD/INR/EUR/GBP) — a constant next to the code that depends on it, not a config knob.
SUPPORTED = ("USD", "INR", "EUR", "GBP")


def _today() -> str:
    """UTC calendar day, YYYY-MM-DD — the fx_rates cache key (see db.FX_RATES_DDL)."""
    return datetime.now(timezone.utc).date().isoformat()


class CurrencyConverter:
    """Prices rewards into USD/INR, caching the day's rates in `fx_rates`.

    Construct once per run and reuse: the rates map is loaded lazily on the first
    conversion and then held in memory, so a single run makes at most one API call
    even before the DB cache kicks in for subsequent days.
    """

    def __init__(self, conn: sqlite3.Connection, client: RateLimitedClient | None = None):
        self._conn = conn
        self._client = client
        self._owns_client = client is None
        self._rates: dict[str, tuple[float, float]] | None = None  # currency → (to_usd, to_inr)

    # ── public API ───────────────────────────────────────────────────────────────

    def enrich(self, item: RawItem) -> RawItem:
        """Set item.reward_usd / reward_inr from its raw reward, and populate valuation fields.
        Returns the same item."""
        item.reward_usd, item.reward_inr = self.convert(item.reward_amount, item.reward_currency)
        # Parse valuation context ("sold for $X", "ARR $Xk") from title + description.
        # These are kept in separate columns — never treated as earnable rewards.
        if item.valuation_amount is None:  # sources can pre-fill this; don't overwrite
            val_amount, val_currency, _ = parse_valuation(
                item.title, item.description, " ".join(item.raw_tags or [])
            )
            item.valuation_amount = val_amount
            item.valuation_currency = val_currency
        return item

    def convert(self, amount: float | None, currency: str | None) -> tuple[float | None, float | None]:
        """(amount, currency) → (usd, inr). Non-monetary or unknown currency → (None, None)."""
        if amount is None or not currency:
            return None, None
        rate = self._rates_map().get(currency.upper())
        if rate is None:
            return None, None
        to_usd, to_inr = rate
        return round(amount * to_usd, 2), round(amount * to_inr, 2)

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()

    def __enter__(self) -> "CurrencyConverter":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # ── rate loading (lazy, cached, fail-soft) ─────────────────────────────────────

    def _rates_map(self) -> dict[str, tuple[float, float]]:
        if self._rates is None:
            self._rates = self._load_rates()
        return self._rates

    def _load_rates(self) -> dict[str, tuple[float, float]]:
        day = _today()

        cached = db.get_fx_rates(self._conn, day)
        if cached:  # already fetched today — the common path, zero network
            return cached

        try:
            fresh = self._fetch_rates()
        except Exception as exc:  # provider down / malformed — degrade, never abort
            stale = db.get_latest_fx_rates(self._conn)
            note = "using stale cached rates" if stale else "no cache — rewards stay unpriced"
            print(f"[currency] FX fetch failed ({type(exc).__name__}: {exc}); {note}", file=sys.stderr)
            return stale

        db.store_fx_rates(self._conn, day, fresh)
        # Commit the cache immediately: it's a self-contained daily write, independent of
        # item ingestion, so it must survive even if a later per-item step rolls back.
        self._conn.commit()
        return fresh

    def _fetch_rates(self) -> dict[str, tuple[float, float]]:
        """One Frankfurter call (base USD) → {currency: (rate_to_usd, rate_to_inr)}.

        Frankfurter's `/latest?from=USD&to=INR,EUR,GBP` returns "units of X per 1 USD".
        From that single response every pair we need is derivable:
            1 unit of C = (1 / per_usd[C]) USD  and  (INR_per_usd / per_usd[C]) INR.
        """
        if self._client is None:
            self._client = RateLimitedClient(settings.request_delay_seconds)

        targets = [c for c in SUPPORTED if c != "USD"]
        data = self._client.get_json(
            f"{settings.fx_api_url}/latest",
            params={"from": "USD", "to": ",".join(targets)},
        )

        rates = {k.upper(): float(v) for k, v in data.get("rates", {}).items()}
        per_usd = {"USD": 1.0}
        for code in targets:
            if code in rates:
                per_usd[code] = rates[code]

        inr_per_usd = per_usd.get("INR")
        if inr_per_usd is None:
            raise ValueError("FX response missing INR — cannot price to INR")

        return {code: (1.0 / units, inr_per_usd / units) for code, units in per_usd.items()}
