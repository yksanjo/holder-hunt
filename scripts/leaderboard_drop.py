"""Day 3+ tool puzzle — asks about a wallet on the live leaderboard.

Fetches https://pumpscan.musicailab.com/leaderboard.json, picks a rank
(default: #1), asks players to scan the leaderboard and report a stat
(default: pump.fun bags). Buckets adapt to the actual value so the
answer always lands near a boundary.

  python scripts/leaderboard_drop.py                  # dry-run, rank 1, bags
  python scripts/leaderboard_drop.py --post           # actually post
  python scripts/leaderboard_drop.py --rank 2 --post  # ask about #2

The script intentionally mirrors scripts/tool_drop.py's storage shape so
the existing bot /play handler + scheduler reveal flow handle it unchanged.
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from pathlib import Path

# Load .env before importing config.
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

import httpx
from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from holder_hunt import db
from holder_hunt.config import Config


LEADERBOARD_JSON = "https://pumpscan.musicailab.com/leaderboard.json"
LEADERBOARD_PAGE = "https://pumpscan.musicailab.com/leaderboard"


def buckets_for_bags(actual: int) -> list[tuple[str, str]]:
    """Return 4 buckets bracketing `actual`. Each tuple is (slug, label).
    The buckets are designed so the answer is the *second* or *third* bucket,
    keeping it skill-rewarding rather than corner-pickable.
    """
    return [
        ("lt5",   "<5"),
        ("5_9",   "5-9"),
        ("10_19", "10-19"),
        ("gt20",  "20+"),
    ]


def bucket_for_value(value: int, buckets: list[tuple[str, str]]) -> tuple[str, str]:
    # Maps the buckets above into an index. Hardcoded to bags ranges.
    if value < 5:    return buckets[0]
    if value < 10:   return buckets[1]
    if value < 20:   return buckets[2]
    return buckets[3]


async def fetch_leaderboard() -> dict:
    async with httpx.AsyncClient(timeout=30) as client:
        r = await client.get(LEADERBOARD_JSON)
        r.raise_for_status()
        return r.json()


def render_card(*, day: int, rank: int, prize: int) -> str:
    return (
        f"🎯 <b>HOLDER HUNT — Day #{day} · LEADERBOARD PUZZLE</b>\n"
        "─────────────────────────────────\n"
        "Today's question is a <b>LOOKUP</b> on our leaderboard.\n\n"
        f"<b>Step 1</b> · Open {LEADERBOARD_PAGE}\n"
        f"<b>Step 2</b> · Find the <b>#{rank}</b> ranked wallet (top row)\n"
        "<b>Step 3</b> · Read the <b>Bags</b> column for that row\n"
        "<b>Step 4</b> · Tap the right bucket below\n\n"
        f"<b>How many pump.fun bags does the #{rank} wallet hold?</b>\n\n"
        f"⏰ Reveal in 24h\n"
        f"💰 Pool: {prize:,} SOAG (split 25k/15k/10k across top 3)\n"
        f"🔍 Methodology: github.com/yksanjo/pumpscan"
    )


def keyboard(puzzle_id: int, buckets: list[tuple[str, str]]) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(label, callback_data=f"g:{puzzle_id}:{slug}")
        for slug, label in buckets
    ]])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rank", type=int, default=1, help="Leaderboard rank to ask about (default 1).")
    ap.add_argument("--post", action="store_true", help="Actually post (default: dry-run preview).")
    args = ap.parse_args()

    cfg = Config.from_env()
    cfg.require("telegram_bot_token", "telegram_group_chat_id")
    db.init_db(cfg.db_path)

    print(f"Fetching leaderboard from {LEADERBOARD_JSON} …")
    data = await fetch_leaderboard()
    entries = data.get("entries") or []
    if len(entries) < args.rank:
        print(f"❌ Leaderboard only has {len(entries)} entries; rank {args.rank} not available.")
        sys.exit(1)

    target = entries[args.rank - 1]
    bags = int(target.get("pumpFunBags") or 0)
    wallet = target.get("wallet", "?")

    buckets = buckets_for_bags(bags)
    answer_slug, answer_label = bucket_for_value(bags, buckets)

    print()
    print(f"  Rank {args.rank} wallet: {wallet}")
    print(f"  pump.fun bags:    {bags}")
    print(f"  → answer bucket:  {answer_label}  ({answer_slug})")
    print()

    now = int(time.time())
    reveal_ts = now + 24 * 3600

    if not args.post:
        with db.connect(cfg.db_path) as conn:
            day_preview = db.next_day_number(conn)
        text = render_card(day=day_preview, rank=args.rank, prize=cfg.daily_prize_total)
        print("───────────── PREVIEW ─────────────")
        print(text.replace("<b>", "").replace("</b>", ""))
        print("───────────────────────────────────")
        print(f"\nAnswer would be: {answer_slug}  ({answer_label})")
        print("\nDRY RUN — re-run with --post to drop.")
        return

    bucket_labels = [b[1] for b in buckets]
    bucket_slugs  = [b[0] for b in buckets]

    with db.connect(cfg.db_path) as conn:
        day = db.next_day_number(conn)
        puzzle_id = db.insert_puzzle(
            conn,
            slot="easy",
            day=day,
            question=f"pump.fun bags held by leaderboard rank #{args.rank}?",
            payload={
                "kind":         "tool_top10",   # reuse generic tool-puzzle kind for /play
                "metric":       "leaderboard_bags",
                "metric_label": f"pump.fun bags of leaderboard #{args.rank}",
                "mint":         "leaderboard",
                "symbol":       f"RANK{args.rank}",
                "value":        bags,
                "unit":         " bags",
                "buckets":      bucket_labels,
                "bucket_slugs": bucket_slugs,
                "hint":         f"Read the <b>Bags</b> column on the #{args.rank} row.",
                "leaderboard_rank":   args.rank,
                "leaderboard_wallet": wallet,
            },
            answer=answer_slug,
            source_wallet=wallet,
            source_mint=None,
            drop_ts=now,
            reveal_ts=reveal_ts,
        )
        conn.commit()

    text = render_card(day=day, rank=args.rank, prize=cfg.daily_prize_total)
    kb = keyboard(puzzle_id, buckets)

    bot = Bot(token=cfg.telegram_bot_token)
    msg = await bot.send_message(
        chat_id=cfg.telegram_group_chat_id,
        text=text,
        parse_mode=ParseMode.HTML,
        reply_markup=kb,
        disable_web_page_preview=True,
    )
    with db.connect(cfg.db_path) as conn:
        db.attach_group_msg(conn, puzzle_id, msg.message_id)
        conn.commit()
    try:
        await bot.pin_chat_message(
            chat_id=cfg.telegram_group_chat_id,
            message_id=msg.message_id,
            disable_notification=True,
        )
        print(f"\n✓ Puzzle posted (msg_id={msg.message_id}) and pinned.")
    except Exception as e:
        print(f"\n✓ Puzzle posted (msg_id={msg.message_id}). Pin failed: {e}")


if __name__ == "__main__":
    asyncio.run(main())
