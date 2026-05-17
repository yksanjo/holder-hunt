"""Manual-payout reporting.

`holder-hunt report` generates a copy-pasteable summary of who owes
SOAG, writes a dated CSV, and (optionally) DMs the same summary to the
operator via Telegram.

The intended daily loop:

    holder-hunt reveal                       # cron, scores guesses
    holder-hunt report --dm                  # cron, sends you the list
    sol-agent-wallet bulk-transfer ...       # you, ~60s
    holder-hunt confirm-payout YYYY-MM-DD    # you, marks 'sent'
"""

from __future__ import annotations

import asyncio
import csv
import io
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import db
from .config import Config


def _today_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")


def _csv_dir(cfg: Config) -> Path:
    return cfg.db_path.parent / "payouts"


def _csv_path(cfg: Config, date_iso: str) -> Path:
    return _csv_dir(cfg) / f"{date_iso}.csv"


def build_report(cfg: Config, date_iso: str | None = None) -> dict[str, Any]:
    """Collect pending payouts and shape them into a structured report."""
    date_iso = date_iso or _today_iso()

    with db.connect(cfg.db_path) as conn:
        rows = conn.execute(
            """
            SELECT
                p.puzzle_id,
                p.user_id,
                p.amount,
                p.wallet,
                p.status,
                pl.handle,
                z.day,
                z.slot,
                z.answer,
                z.source_wallet
            FROM payouts p
            JOIN players  pl USING (user_id)
            JOIN puzzles  z  ON z.id = p.puzzle_id
            WHERE p.status = 'pending' AND p.wallet IS NOT NULL
            ORDER BY z.day, z.slot, p.amount DESC
            """
        ).fetchall()

        unclaimed = conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM payouts
            WHERE status IN ('pending', 'unclaimed') AND wallet IS NULL
            """
        ).fetchone()["n"]

    grouped: dict[tuple[int, str], dict[str, Any]] = {}
    total_amount = 0.0
    wallets = set()

    for r in rows:
        key = (r["day"], r["slot"])
        if key not in grouped:
            grouped[key] = {
                "day":           r["day"],
                "slot":          r["slot"],
                "answer":        r["answer"],
                "source_wallet": r["source_wallet"],
                "winners":       [],
            }
        grouped[key]["winners"].append({
            "handle":    r["handle"] or "anon",
            "amount":    float(r["amount"]),
            "wallet":    r["wallet"],
            "puzzle_id": r["puzzle_id"],
            "user_id":   r["user_id"],
        })
        total_amount += float(r["amount"])
        wallets.add(r["wallet"])

    return {
        "date":             date_iso,
        "mint":             cfg.soag_mint,
        "puzzles":          list(grouped.values()),
        "total_amount":     total_amount,
        "wallet_count":     len(wallets),
        "unclaimed_winners": unclaimed,
        "csv_path":         str(_csv_path(cfg, date_iso)),
    }


def write_csv(cfg: Config, report: dict[str, Any]) -> Path:
    _csv_dir(cfg).mkdir(parents=True, exist_ok=True)
    path = Path(report["csv_path"])
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["wallet", "amount", "mint"])
    for puzzle in report["puzzles"]:
        for win in puzzle["winners"]:
            w.writerow([win["wallet"], win["amount"], cfg.soag_mint])
    path.write_text(buf.getvalue())
    return path


def render_terminal(report: dict[str, Any]) -> str:
    lines: list[str] = []
    lines.append("╔══════════════════════════════════════════════╗")
    lines.append(f"║  PAYOUT REPORT — {report['date']:<27}║")
    lines.append("╚══════════════════════════════════════════════╝")
    lines.append("")

    if not report["puzzles"]:
        if report["unclaimed_winners"]:
            lines.append(
                f"  ⚠️  No claimable payouts, but {report['unclaimed_winners']} "
                "winner(s) need to /setwallet first."
            )
        else:
            lines.append("  No pending payouts. 🎉")
        return "\n".join(lines)

    for puzzle in report["puzzles"]:
        slot = puzzle["slot"].upper()
        lines.append(f"  Day #{puzzle['day']} · {slot}  →  answer was: {puzzle['answer']}")
        medals = ["🥇", "🥈", "🥉"]
        for i, w in enumerate(puzzle["winners"]):
            m = medals[i] if i < len(medals) else "  "
            lines.append(
                f"    {m} @{w['handle']:<14} {int(w['amount']):>8,} SOAG  →  "
                f"{w['wallet'][:6]}…{w['wallet'][-4:]}"
            )
        lines.append("")

    lines.append("─" * 50)
    lines.append(
        f"  TOTAL TO SEND: {int(report['total_amount']):,} SOAG "
        f"to {report['wallet_count']} wallet(s)"
    )
    if report["unclaimed_winners"]:
        lines.append(
            f"  ⚠️  {report['unclaimed_winners']} winner(s) have no payout wallet — "
            f"they need to /setwallet to claim."
        )
    lines.append("")
    lines.append(f"  CSV saved: {report['csv_path']}")
    lines.append("")
    lines.append("  Send these from your treasury wallet using EITHER:")
    lines.append("")
    lines.append("    • Phantom / Solflare UI: open wallet, send SOAG to each address")
    lines.append("    • Solana CLI:")
    for puzzle in report["puzzles"]:
        for w in puzzle["winners"]:
            lines.append(
                f"        spl-token transfer {report['mint']} "
                f"{int(w['amount'])} {w['wallet']} --fund-recipient --allow-unfunded-recipient"
            )
    lines.append("")
    lines.append(f"  After sending, run:")
    lines.append(f"    holder-hunt confirm-payout {report['date']}")
    return "\n".join(lines)


def _esc(s: str) -> str:
    """Escape minimal characters for Telegram HTML parse mode."""
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def render_telegram(report: dict[str, Any]) -> str:
    """HTML-formatted summary for DM. Keep terse — TG has 4096 char limit."""
    lines: list[str] = []
    lines.append(f"📋 <b>PAYOUT REPORT — {_esc(report['date'])}</b>")
    lines.append("─" * 33)

    if not report["puzzles"]:
        if report["unclaimed_winners"]:
            lines.append(
                f"⚠️ No claimable payouts, but {report['unclaimed_winners']} "
                "winner(s) need to /setwallet."
            )
        else:
            lines.append("No pending payouts. 🎉")
        return "\n".join(lines)

    for puzzle in report["puzzles"]:
        slot = puzzle["slot"].upper()
        lines.append(f"<b>Day #{puzzle['day']} · {slot}</b>  →  {_esc(puzzle['answer'])}")
        medals = ["🥇", "🥈", "🥉"]
        for i, w in enumerate(puzzle["winners"]):
            m = medals[i] if i < len(medals) else "  "
            wallet_short = f"{w['wallet'][:6]}…{w['wallet'][-4:]}"
            lines.append(
                f"{m} @{_esc(w['handle'])} — {int(w['amount']):,} SOAG → "
                f"<code>{_esc(wallet_short)}</code>"
            )
        lines.append("")

    lines.append("─" * 33)
    lines.append(
        f"<b>Total:</b> {int(report['total_amount']):,} SOAG to "
        f"{report['wallet_count']} wallet(s)"
    )
    if report["unclaimed_winners"]:
        lines.append(
            f"⚠️ {report['unclaimed_winners']} unclaimed (no payout wallet set)"
        )
    lines.append("")
    lines.append(f"CSV: <code>{_esc(report['csv_path'])}</code>")
    lines.append("")
    lines.append("Send from your treasury wallet (Phantom/Solflare UI, or CLI):")
    cli_lines = []
    for puzzle in report["puzzles"]:
        for w in puzzle["winners"]:
            cli_lines.append(
                f"spl-token transfer {report['mint']} {int(w['amount'])} "
                f"{w['wallet']} --fund-recipient --allow-unfunded-recipient"
            )
    if cli_lines:
        lines.append(f"<pre>{_esc(chr(10).join(cli_lines))}</pre>")
    lines.append(f"Then: <code>holder-hunt confirm-payout {_esc(report['date'])}</code>")
    return "\n".join(lines)


async def send_to_telegram(cfg: Config, text: str) -> None:
    """Send the report to the configured chat (DM during testing, group later)."""
    from telegram import Bot
    from telegram.constants import ParseMode

    cfg.require("telegram_bot_token", "telegram_group_chat_id")
    bot = Bot(token=cfg.telegram_bot_token)
    await bot.send_message(
        chat_id=cfg.telegram_group_chat_id,
        text=text[:4000],
        parse_mode=ParseMode.HTML,
        disable_web_page_preview=True,
    )


def confirm_payout(cfg: Config, date_iso: str) -> dict[str, Any]:
    """Mark every wallet in the dated CSV as 'sent' in the payouts table."""
    path = _csv_path(cfg, date_iso)
    if not path.exists():
        return {"ok": False, "error": f"No CSV at {path}"}

    wallets: list[str] = []
    with path.open() as f:
        rdr = csv.reader(f)
        next(rdr, None)  # header
        for row in rdr:
            if row and len(row) >= 1:
                wallets.append(row[0].strip())

    if not wallets:
        return {"ok": False, "error": "CSV had no wallet rows."}

    placeholders = ",".join("?" * len(wallets))
    with db.connect(cfg.db_path) as conn:
        cur = conn.execute(
            f"""
            UPDATE payouts
            SET status = 'sent', tx_signature = COALESCE(tx_signature, 'manual')
            WHERE status = 'pending' AND wallet IN ({placeholders})
            """,
            wallets,
        )
        marked = cur.rowcount
        conn.commit()
    return {"ok": True, "marked": marked, "csv": str(path), "wallets": len(wallets)}
