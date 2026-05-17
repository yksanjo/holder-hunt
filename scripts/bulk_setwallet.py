"""Bulk wallet importer — operator-side backfill.

Reads stdin (or a file) of the form:

    @Viper_3d   CwBBq73tF76dbqnuwwbdKtXzRfySJZtaPPUXsHHT9mQ2
    @EarwaX007  9zPx...K4   <tx_sig_optional>
    justcyph    4xK2...mN8s  <tx_sig_optional>     # @ prefix optional

For each row:
  1. Looks up the player by handle (case-insensitive).
  2. Sets players.payout_wallet.
  3. Auto-claims any unclaimed payouts for this user (same SQL the bot's
     /setwallet handler runs).
  4. If a tx_signature is provided, marks any matching pending payouts as
     'sent' with that signature — for recording yesterday's already-paid
     winners.

Usage:
    cat wallets.txt | python scripts/bulk_setwallet.py
    python scripts/bulk_setwallet.py wallets.txt

Nothing is written until valid rows are parsed. Comments (# ...) and blank
lines are skipped.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# Load .env before importing config (matches scripts/tool_drop.py pattern).
_env_path = Path(__file__).resolve().parent.parent / ".env"
if _env_path.exists():
    for _line in _env_path.read_text().splitlines():
        _line = _line.strip()
        if not _line or _line.startswith("#") or "=" not in _line:
            continue
        _k, _, _v = _line.partition("=")
        _k = _k.strip()
        _v = _v.strip().strip('"').strip("'")
        if _k and _k not in os.environ:
            os.environ[_k] = _v

from holder_hunt import db
from holder_hunt.config import Config


def parse_input(raw: str) -> list[tuple[str, str, str | None]]:
    """Parse `(handle, wallet, tx_sig?)` tuples from text.

    Tolerates `@handle` prefix, comments (`#`), CSV or whitespace delimiters.
    Skips empty/comment lines and rows that don't have at least handle+wallet.
    """
    rows: list[tuple[str, str, str | None]] = []
    for lineno, line in enumerate(raw.splitlines(), 1):
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        # Strip inline comments
        if "#" in line:
            line = line.split("#", 1)[0].strip()
        # Allow either commas or whitespace as separators
        parts = [p.strip() for p in (line.replace(",", " ").split()) if p.strip()]
        if len(parts) < 2:
            print(f"  ⚠️  line {lineno}: need at least handle + wallet — skipping ({line!r})")
            continue
        handle = parts[0].lstrip("@")
        wallet = parts[1]
        if len(wallet) < 32 or len(wallet) > 64:
            print(f"  ⚠️  line {lineno}: wallet length {len(wallet)} looks wrong — skipping ({wallet})")
            continue
        tx_sig = parts[2] if len(parts) >= 3 else None
        rows.append((handle, wallet, tx_sig))
    return rows


def apply(cfg: Config, rows: list[tuple[str, str, str | None]]) -> None:
    if not rows:
        print("\nNothing to apply.")
        return

    now = int(time.time())
    total_updated = 0
    total_claimed = 0
    total_sent    = 0

    with db.connect(cfg.db_path) as conn:
        for handle, wallet, tx_sig in rows:
            # Case-insensitive handle match.
            player = conn.execute(
                "SELECT user_id FROM players WHERE LOWER(handle) = LOWER(?) LIMIT 1",
                (handle,),
            ).fetchone()
            if not player:
                print(f"  ✗ @{handle}: no matching player in DB — skipping")
                continue
            user_id = player["user_id"]

            db.upsert_player(conn, user_id, handle, now)
            db.set_payout_wallet(conn, user_id, wallet)

            # Auto-claim unclaimed payouts (same logic as bot.cmd_setwallet).
            claim_cur = conn.execute(
                """
                UPDATE payouts
                SET wallet = ?, status = 'pending'
                WHERE user_id = ? AND status = 'unclaimed' AND (wallet IS NULL OR wallet = '')
                """,
                (wallet, user_id),
            )
            claimed = claim_cur.rowcount

            sent = 0
            if tx_sig:
                # Mark every pending payout (now or previously claimed) for
                # this wallet as 'sent' with the supplied signature.
                sent_cur = conn.execute(
                    """
                    UPDATE payouts
                    SET status = 'sent', tx_signature = ?
                    WHERE user_id = ? AND wallet = ? AND status = 'pending'
                    """,
                    (tx_sig, user_id, wallet),
                )
                sent = sent_cur.rowcount

            total_updated += 1
            total_claimed += claimed
            total_sent    += sent
            extra = f", marked sent {sent}" if tx_sig else ""
            print(f"  ✓ @{handle}: wallet set, claimed {claimed}{extra}")

        conn.commit()

    print(
        f"\n── Done. Players updated: {total_updated} · "
        f"payouts claimed: {total_claimed} · payouts marked sent: {total_sent}."
    )


def main() -> None:
    cfg = Config.from_env()
    db.init_db(cfg.db_path)

    if len(sys.argv) > 1 and sys.argv[1] not in ("-", "/dev/stdin"):
        raw = Path(sys.argv[1]).read_text()
        source = sys.argv[1]
    else:
        if sys.stdin.isatty():
            print("Paste wallet rows then send EOF (Ctrl-D):")
        raw = sys.stdin.read()
        source = "<stdin>"

    rows = parse_input(raw)
    print(f"Parsed {len(rows)} row(s) from {source}.")
    for handle, wallet, tx_sig in rows:
        tail = f"  tx_sig={tx_sig[:8]}…" if tx_sig else ""
        print(f"  @{handle:<16} {wallet[:6]}…{wallet[-4:]}{tail}")
    print()
    apply(cfg, rows)


if __name__ == "__main__":
    main()
