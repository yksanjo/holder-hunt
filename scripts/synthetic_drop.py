"""Synthetic puzzle drop — bypasses pumpscan for UX testing.

Inserts a hand-crafted easy puzzle into the DB, then posts the puzzle
card to the configured chat with working inline buttons. Use only for
end-to-end UX verification.

  python scripts/synthetic_drop.py
"""

from __future__ import annotations

import asyncio
import os
import time
from pathlib import Path

# Load .env before importing config (Config reads env at import time).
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

from telegram import Bot, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ParseMode

from holder_hunt import db, messages
from holder_hunt.config import Config


# Mirrors the wallet from Yoshi's tweet: 264-day history, 63 pump.fun bags.
SYNTHETIC = {
    "slot":          "easy",
    "question":      "Is this a REAL COLLECTOR or a ROTATING TRADER?",
    "payload":       {
        "history_days":     264,
        "total_swaps":      1847,
        "pump_bags":        63,
        "last_active_days": 3,
    },
    "answer":        "real_collector",
    # Recognizable test placeholder (Solana burn address) so Solscan link
    # opens to an obviously-not-mine wallet during the demo.
    "source_wallet": "1nc1nerator11111111111111111111111111111111",
    "source_mint":   None,
}


async def main() -> None:
    cfg = Config.from_env()
    cfg.require("telegram_bot_token", "telegram_group_chat_id")
    db.init_db(cfg.db_path)

    now = int(time.time())
    reveal_ts = now + 600  # 10 minutes — gives time to click + try /me /board

    with db.connect(cfg.db_path) as conn:
        day = db.next_day_number(conn)
        puzzle_id = db.insert_puzzle(
            conn,
            slot=SYNTHETIC["slot"],
            day=day,
            question=SYNTHETIC["question"],
            payload=SYNTHETIC["payload"],
            answer=SYNTHETIC["answer"],
            source_wallet=SYNTHETIC["source_wallet"],
            source_mint=SYNTHETIC["source_mint"],
            drop_ts=now,
            reveal_ts=reveal_ts,
        )
        conn.commit()

    body = messages._render_easy_body(SYNTHETIC["payload"])
    head = f"🎯 *HOLDER HUNT — Day #{day} · EASY · [SYNTHETIC TEST]*"
    sep = "─" * 33
    text = (
        f"{head}\n{sep}\n{body}\n\n*{SYNTHETIC['question']}*\n\n"
        f"⏰ Reveal manually after click\n💰 Pool: {cfg.daily_prize_total} SOAG (test)"
    )
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("💎 Real Collector", callback_data=f"g:{puzzle_id}:real_collector"),
        InlineKeyboardButton("🔄 Rotating Trader", callback_data=f"g:{puzzle_id}:rotating"),
    ]])

    bot = Bot(token=cfg.telegram_bot_token)
    msg = await bot.send_message(
        chat_id=cfg.telegram_group_chat_id,
        text=text,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb,
    )
    with db.connect(cfg.db_path) as conn:
        db.attach_group_msg(conn, puzzle_id, msg.message_id)
        conn.commit()
    print(f"✓ Posted synthetic puzzle #{puzzle_id} (day {day}) to chat {cfg.telegram_group_chat_id}")
    print(f"  Correct answer: {SYNTHETIC['answer']}")


if __name__ == "__main__":
    asyncio.run(main())
