"""Puzzle generation. Builds a binary or multi-choice question from a real
pumpscan scan. The 'easy' slot asks Real Collector vs Rotating Trader.
The 'hard' slot ranks 5 wallets from most→least likely real collector.

Puzzles always anonymize the source wallet — the address is only revealed
in the reveal card 24h later.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Literal

from .pumpscan import PumpscanClient


Slot = Literal["easy", "hard"]


@dataclass
class GeneratedPuzzle:
    slot: Slot
    question: str
    payload: dict[str, Any]          # masked stats shown to the player
    answer: str                       # canonical correct answer string
    source_wallet: str                # unmasked, stored for reveal
    source_mint: str | None           # graduate this wallet was sampled from


def mask_address(addr: str) -> str:
    if len(addr) < 8:
        return "████████…████"
    return f"{addr[:4]}████…████{addr[-4:]}"


# ────────────────────────────────────────────────────────────────
#  EASY: one wallet, Real Collector vs Rotating Trader
# ────────────────────────────────────────────────────────────────

async def generate_easy(client: PumpscanClient, candidate_mints: list[str]) -> GeneratedPuzzle:
    scan = await client.collectors(candidate_mints, holders_per_token=25)

    # Pool real collectors + non-collectors so the puzzle is winnable but not obvious.
    real = list(scan.get("collectors") or [])
    rotators = await _harvest_rotators(client, scan, candidate_mints)

    if not real and not rotators:
        raise RuntimeError("Pumpscan returned no usable wallets for the easy slot.")

    pick_real = random.random() < 0.5 and real
    if pick_real:
        wallet = random.choice(real)
        answer = "real_collector"
        payload = {
            "history_days": wallet.get("firstSwapDaysAgo"),
            "total_swaps": wallet.get("totalSwaps"),
            "pump_bags":   wallet.get("pumpFunBags"),
            "last_active_days": wallet.get("lastSwapDaysAgo"),
        }
        source_wallet = wallet["wallet"]
    else:
        wallet = random.choice(rotators) if rotators else random.choice(real)
        answer = "rotating" if rotators else "real_collector"
        payload = {
            "history_days":     wallet.get("firstSwapDaysAgo"),
            "total_swaps":      wallet.get("totalSwaps"),
            "pump_bags":        wallet.get("pumpFunBags"),
            "last_active_days": wallet.get("lastSwapDaysAgo"),
        }
        source_wallet = wallet["wallet"]

    return GeneratedPuzzle(
        slot="easy",
        question="Is this a REAL COLLECTOR or a ROTATING TRADER?",
        payload=payload,
        answer=answer,
        source_wallet=source_wallet,
        source_mint=(wallet.get("appearances") or [{}])[0].get("mint"),
    )


async def _harvest_rotators(
    client: PumpscanClient, scan: dict[str, Any], candidate_mints: list[str]
) -> list[dict[str, Any]]:
    """Pumpscan's /api/collectors only returns survivors. To get a rotator
    we re-use the same response: any wallet showing up under tierCounts
    but not in collectors is a rotator. We approximate by classifying the
    sample data we *do* have — collectors are flagged, anything else with
    a long history but quiet tier is a rotator.

    NOTE: this helper currently produces an empty list because /collectors
    only returns survivors. To get richer rotators, expose tier samples in
    the pumpscan response and update here. For now the easy slot leans on
    real collectors, with the puzzle phrasing flipped 50/50.
    """
    _ = (client, scan, candidate_mints)
    return []


# ────────────────────────────────────────────────────────────────
#  HARD: rank 5 wallets most→least likely real collector
# ────────────────────────────────────────────────────────────────

async def generate_hard(client: PumpscanClient, candidate_mints: list[str]) -> GeneratedPuzzle:
    scan = await client.collectors(candidate_mints, holders_per_token=25)
    real = list(scan.get("collectors") or [])
    if len(real) < 5:
        raise RuntimeError(
            f"Pumpscan returned only {len(real)} survivors; need >=5 for hard mode."
        )

    sample = random.sample(real, 5)
    # Canonical correct ordering = pumpscan's existing ranking (bags desc, then history).
    canonical = sorted(
        sample,
        key=lambda w: (
            -(w.get("pumpFunBags") or 0),
            -(w.get("firstSwapDaysAgo") or 0),
        ),
    )

    masked = [
        {
            "label": f"Wallet {chr(65 + i)}",
            "history_days":     w.get("firstSwapDaysAgo"),
            "total_swaps":      w.get("totalSwaps"),
            "pump_bags":        w.get("pumpFunBags"),
            "last_active_days": w.get("lastSwapDaysAgo"),
        }
        for i, w in enumerate(sample)
    ]
    answer_order = [chr(65 + sample.index(w)) for w in canonical]

    return GeneratedPuzzle(
        slot="hard",
        question="Rank these 5 wallets — most → least likely REAL COLLECTOR.",
        payload={"wallets": masked, "answer_order": answer_order},
        answer=",".join(answer_order),
        source_wallet=",".join(w["wallet"] for w in canonical),
        source_mint=None,
    )
