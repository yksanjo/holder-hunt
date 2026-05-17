"""Payout processor.

Default mode is DRY: writes a CSV (wallet,amount,mint), prints to stdout,
and never touches a private key. This matches pumpscan's airdrop-planner
pattern — same safety stance.

Execute mode (AIRDROP_EXECUTE=1) shells out to sol-agent-wallet:

    sol-agent-wallet bulk-transfer \\
        --mint <SOAG_MINT> \\
        --csv /tmp/holder-hunt-payouts.csv

Anything sol-agent-wallet returns on stdout as a Solscan tx signature
gets written back into the payouts table. If sol-agent-wallet is missing
or fails, the row stays 'pending' so the next cron run can retry safely.
"""

from __future__ import annotations

import csv
import io
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from . import barutan, db
from .config import Config


def process_pending(cfg: Config, csv_out: str | None = None) -> dict[str, Any]:
    cfg.require("soag_mint")
    with db.connect(cfg.db_path) as conn:
        rows = [dict(r) for r in db.pending_payouts(conn)]

    if not rows:
        return {"sent": 0, "skipped": 0, "csv": None, "dry_run": not cfg.airdrop_execute}

    rows_with_wallet = [r for r in rows if r["wallet"]]
    rows_without_wallet = [r for r in rows if not r["wallet"]]

    # Apply Barutan badge multipliers (vault lookup, fails open to 1.0x).
    boosted = barutan.apply_multipliers(rows_with_wallet, cfg.vault_api_url)
    multiplier_summary = _summarize_multipliers(boosted)

    csv_text = _render_csv(cfg.soag_mint, boosted)

    if csv_out:
        Path(csv_out).expanduser().write_text(csv_text)

    result: dict[str, Any] = {
        "csv_path": csv_out,
        "csv": csv_text,
        "skipped_unclaimed": len(rows_without_wallet),
        "dry_run": not cfg.airdrop_execute,
        "sent": 0,
        "errors": [],
        "barutan": multiplier_summary,
    }

    if not cfg.airdrop_execute:
        return result

    # Execute mode — shell out to sol-agent-wallet
    bin_path = shutil.which(cfg.sol_agent_wallet_bin) or cfg.sol_agent_wallet_bin
    if not Path(bin_path).exists() and not shutil.which(bin_path):
        result["errors"].append(
            f"sol-agent-wallet not found at {bin_path!r}; staying in dry-run mode."
        )
        return result

    csv_path = Path(csv_out or "/tmp/holder-hunt-payouts.csv").expanduser()
    csv_path.write_text(csv_text)

    try:
        proc = subprocess.run(
            [bin_path, "bulk-transfer", "--mint", cfg.soag_mint, "--csv", str(csv_path)],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except (subprocess.SubprocessError, FileNotFoundError) as e:
        result["errors"].append(f"sol-agent-wallet invocation failed: {e}")
        return result

    if proc.returncode != 0:
        result["errors"].append(f"sol-agent-wallet exited {proc.returncode}: {proc.stderr.strip()}")
        return result

    # Parse signatures from sol-agent-wallet stdout: expect lines like
    # "<wallet>,<amount>,<signature>" or JSON with a `signatures` array.
    sigs_by_wallet = _parse_signatures(proc.stdout)
    now = int(time.time())  # noqa: F841 — kept for parity with prior interface
    sent = 0
    with db.connect(cfg.db_path) as conn:
        for r in boosted:
            sig = sigs_by_wallet.get(r["wallet"])
            if not sig:
                continue
            db.mark_payout_sent(conn, r["puzzle_id"], r["user_id"], sig)
            sent += 1
        conn.commit()
    result["sent"] = sent
    return result


def _summarize_multipliers(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Tally how many rows got each tier; used for report copy."""
    by_tier: dict[str, int] = {}
    bonus_total = 0.0
    base_total = 0.0
    for r in rows:
        tier = r.get("barutan_tier") or "base"
        by_tier[tier] = by_tier.get(tier, 0) + 1
        base = float(r.get("base_amount") or 0)
        boosted = float(r.get("amount") or 0)
        base_total += base
        bonus_total += boosted - base
    return {
        "by_tier": by_tier,
        "base_total": round(base_total, 6),
        "bonus_total": round(bonus_total, 6),
    }


def _render_csv(mint: str, rows: list[dict[str, Any]]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["wallet", "amount", "mint"])
    for r in rows:
        w.writerow([r["wallet"], r["amount"], mint])
    return buf.getvalue()


def _parse_signatures(stdout: str) -> dict[str, str]:
    """Best-effort: accept either CSV lines `wallet,amount,sig` or JSON
    `{ "signatures": [{wallet, signature}] }`. Anything else returns {}.
    """
    import json as _json

    stdout = stdout.strip()
    if not stdout:
        return {}

    if stdout.startswith("{"):
        try:
            data = _json.loads(stdout)
            return {row["wallet"]: row["signature"] for row in data.get("signatures", [])}
        except (ValueError, KeyError):
            return {}

    out: dict[str, str] = {}
    for line in stdout.splitlines():
        parts = [p.strip() for p in line.split(",")]
        if len(parts) >= 3:
            out[parts[0]] = parts[-1]
    return out
