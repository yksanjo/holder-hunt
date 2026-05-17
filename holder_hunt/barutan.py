"""Barutan badge multiplier lookup.

Reads the wallet's current badge tier from the SOAG Vault public API:

    GET https://vault.soag.fun/api/badge?wallet=<pubkey>
    -> { "tier": "gold" | "silver" | "bronze" | null, "multiplier": 2.0 | 1.5 | 1.2 | 1.0 }

Source of truth is Streamflow lock state (vault reads it live), not the cNFT
itself. That way a cancelled lock immediately stops paying multiplier even
before the vault's badge-sync job burns the badge.

Failure mode: if the API is unreachable, returns (1.0, None) and logs a
warning — payouts continue at base rate rather than blocking on infra.
"""

from __future__ import annotations

import logging
import urllib.error
import urllib.parse
import urllib.request
from typing import Optional

import json as _json

log = logging.getLogger(__name__)

# In-memory cache per process run (CLI invocations are short-lived anyway).
_CACHE: dict[str, tuple[float, Optional[str]]] = {}


def fetch_multiplier(
    wallet: str,
    api_url: str,
    timeout: float = 4.0,
) -> tuple[float, Optional[str]]:
    """Return (multiplier, tier) for `wallet`. Falls back to (1.0, None)."""
    if not wallet or not api_url:
        return 1.0, None
    if wallet in _CACHE:
        return _CACHE[wallet]

    url = f"{api_url.rstrip('/')}?{urllib.parse.urlencode({'wallet': wallet})}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = _json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError) as e:
        log.warning("barutan lookup failed for %s: %s", wallet, e)
        result = (1.0, None)
        _CACHE[wallet] = result
        return result

    tier = payload.get("tier")
    try:
        mult = float(payload.get("multiplier") or 1.0)
    except (TypeError, ValueError):
        mult = 1.0

    # Defensive: clamp to known safe range so a misconfigured vault can't
    # drain the treasury through a 100x payout.
    mult = max(1.0, min(mult, 3.0))
    result = (mult, tier)
    _CACHE[wallet] = result
    return result


def apply_multipliers(
    rows: list[dict],
    api_url: str,
) -> list[dict]:
    """Return new rows with `amount` multiplied and `barutan_tier` annotated.

    Original `amount` is preserved as `base_amount` so the report can show
    both numbers (e.g. "100 SOAG × 1.5 Silver = 150 SOAG").
    """
    out: list[dict] = []
    for r in rows:
        wallet = r.get("wallet")
        if not wallet:
            out.append({**r, "base_amount": r.get("amount"), "barutan_tier": None, "multiplier": 1.0})
            continue
        mult, tier = fetch_multiplier(wallet, api_url)
        base = float(r.get("amount") or 0)
        boosted = round(base * mult, 6)
        out.append({
            **r,
            "base_amount": base,
            "amount": boosted,
            "multiplier": mult,
            "barutan_tier": tier,
        })
    return out


def reset_cache() -> None:
    """Test hook."""
    _CACHE.clear()
