"""Thin HTTP client for the pumpscan API. Used to source real puzzle data."""

from __future__ import annotations

from typing import Any

import httpx


class PumpscanClient:
    def __init__(self, base_url: str, timeout: float = 60.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    async def collectors(
        self,
        mints: list[str],
        holders_per_token: int = 25,
        recency_days: int = 30,
    ) -> dict[str, Any]:
        body = {
            "mints": mints,
            "holdersPerToken": holders_per_token,
            "recencyDays": recency_days,
        }
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(f"{self.base_url}/api/collectors", json=body)
            r.raise_for_status()
            return r.json()

    async def analyze(self, mint: str) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            r = await client.post(
                f"{self.base_url}/api/analyze", json={"mint": mint}
            )
            r.raise_for_status()
            return r.json()
