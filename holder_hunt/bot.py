"""Telegram bot handlers — /start, /play, /me, /board, /chipin, /verify,
/setwallet, plus the inline-keyboard callback that records guesses.

This module exposes `build_application(cfg)` which returns a configured
python-telegram-bot Application. The CLI wraps it for polling mode; for
production webhook deployment, swap `run_polling` for `run_webhook`.
"""

from __future__ import annotations

import json
import time
from typing import Any

from telegram import (
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Update,
)
from telegram.constants import ParseMode
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from . import db, messages
from .config import Config

PUMPSCAN_REPO_URL = "https://github.com/yksanjo/pumpscan"
POOL_DASHBOARD_URL = "https://musicailab.com/pumpscan/pool"


# ────────────────────────────────────────────────────────────────
#  /start
# ────────────────────────────────────────────────────────────────

async def cmd_start(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    user = update.effective_user
    if not user or not update.effective_message:
        return
    with db.connect(cfg.db_path) as conn:
        db.upsert_player(conn, user.id, user.username or user.first_name or "anon", int(time.time()))
        conn.commit()
    await update.effective_message.reply_text(
        messages.WELCOME, parse_mode=ParseMode.MARKDOWN
    )
    await update.effective_message.reply_text(
        messages.HOW, parse_mode=ParseMode.MARKDOWN
    )


# ────────────────────────────────────────────────────────────────
#  /play  — show currently-open puzzle
# ────────────────────────────────────────────────────────────────

async def cmd_play(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    if not update.effective_message:
        return
    now = int(time.time())
    with db.connect(cfg.db_path) as conn:
        # First check if there's an open puzzle that's been paused (play_enabled=0)
        paused = conn.execute(
            "SELECT id FROM puzzles WHERE revealed = 0 AND drop_ts <= ? "
            "AND reveal_ts > ? AND play_enabled = 0 ORDER BY drop_ts DESC LIMIT 1",
            (now, now),
        ).fetchone()
        puzzle = db.latest_open_puzzle(conn, now)
    if paused:
        await update.effective_message.reply_text(
            "Today's puzzle is live in the group's pinned message. "
            "Tap the pinned post at the top of the chat to play. ☝️"
        )
        return
    if not puzzle:
        await update.effective_message.reply_text(
            "No open puzzle right now. Next drop is on schedule — check back soon."
        )
        return
    text, kb, parse_mode = _puzzle_message(puzzle, cfg)
    await update.effective_message.reply_text(
        text, parse_mode=parse_mode, reply_markup=kb, disable_web_page_preview=True
    )


def _puzzle_message(puzzle: Any, cfg: Config) -> tuple[str, InlineKeyboardMarkup, str]:
    """Render an open puzzle card + its answer keyboard. Returns (text, kb, parse_mode)."""
    payload = json.loads(puzzle["payload_json"])
    reveal_in = _humanize_until(puzzle["reveal_ts"])
    pid = puzzle["id"]
    day = puzzle["day"]

    # Tool puzzle — uses bucket layout from payload so /play renders any metric correctly.
    if payload.get("kind") == "tool_top10":
        mint = payload.get("mint", "")
        symbol = payload.get("symbol", "?")
        metric_label = payload.get("metric_label", "Top 10 holder concentration")
        hint = payload.get("hint", f"Read the <b>{metric_label}</b> number")
        bucket_labels = payload.get("buckets") or ["<30%", "30-50%", "50-70%", ">70%"]
        bucket_slugs  = payload.get("bucket_slugs") or ["lt30", "30_50", "50_70", "gt70"]
        text = (
            f"🎯 <b>HOLDER HUNT — Day #{day} · TOOL PUZZLE</b>\n"
            "─────────────────────────────────\n"
            "Today's question is a <b>LOOKUP</b>, not a guess.\n"
            "The answer is in pumpscan.\n\n"
            "<b>Step 1</b> · Open https://pumpscan.musicailab.com\n"
            "<b>Step 2</b> · Paste this mint:\n"
            f"<code>{mint}</code>\n"
            f"<b>Step 3</b> · {hint}\n"
            "<b>Step 4</b> · Tap the right bucket below\n\n"
            f"<b>What is the {metric_label} of ${symbol}?</b>\n\n"
            f"⏰ Reveal in {reveal_in}\n"
            f"💰 Pool: {cfg.daily_prize_total:,} SOAG"
        )
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(label, callback_data=f"g:{pid}:{slug}")
            for label, slug in zip(bucket_labels, bucket_slugs)
        ]])
        return text, kb, ParseMode.HTML

    # Classic easy puzzle (Real Collector vs Rotating Trader).
    head = f"🎯 *HOLDER HUNT — Day #{day} · {puzzle['slot'].upper()}*"
    sep = "─" * 33
    if puzzle["slot"] == "easy":
        body = messages._render_easy_body(payload)
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton("💎 Real Collector", callback_data=f"g:{pid}:real_collector"),
            InlineKeyboardButton("🔄 Rotating Trader", callback_data=f"g:{pid}:rotating"),
        ]])
    else:
        body = messages._render_hard_body(payload)
        kb = InlineKeyboardMarkup([[
            InlineKeyboardButton(
                "Submit ranking via DM",
                url=f"https://t.me/{cfg.telegram_bot_token.split(':')[0]}",
            )
        ]])
    text = (
        f"{head}\n{sep}\n{body}\n\n*{puzzle['question']}*\n\n"
        f"⏰ Reveal in {reveal_in}\n💰 Pool: {cfg.daily_prize_total} SOAG"
    )
    return text, kb, ParseMode.MARKDOWN


# ────────────────────────────────────────────────────────────────
#  guess callback (inline button)
# ────────────────────────────────────────────────────────────────

async def cb_guess(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    query = update.callback_query
    if not query or not query.data or not query.from_user:
        return
    parts = query.data.split(":")
    if len(parts) != 3 or parts[0] != "g":
        await query.answer("Invalid guess.")
        return
    puzzle_id = int(parts[1])
    guess = parts[2]
    now = int(time.time())

    with db.connect(cfg.db_path) as conn:
        puzzle = db.get_puzzle(conn, puzzle_id)
        if not puzzle:
            await query.answer("Puzzle not found.")
            return
        if now >= puzzle["reveal_ts"]:
            await query.answer("Reveal window closed.")
            return
        db.upsert_player(
            conn, query.from_user.id,
            query.from_user.username or query.from_user.first_name or "anon",
            now,
        )
        inserted = db.record_guess(conn, puzzle_id, query.from_user.id, guess, now)
        conn.commit()

    if inserted:
        await query.answer(f"Locked in: {guess.replace('_', ' ')}", show_alert=False)
    else:
        await query.answer("You already guessed on this puzzle.", show_alert=False)


# ────────────────────────────────────────────────────────────────
#  /me  — profile
# ────────────────────────────────────────────────────────────────

async def cmd_me(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    if not update.effective_user or not update.effective_message:
        return
    with db.connect(cfg.db_path) as conn:
        row = db.get_player(conn, update.effective_user.id)
    if not row:
        await update.effective_message.reply_text(
            "You haven't played yet. Use /play to see today's puzzle."
        )
        return
    await update.effective_message.reply_text(
        messages.render_profile(dict(row)), parse_mode=ParseMode.MARKDOWN
    )


# ────────────────────────────────────────────────────────────────
#  /board
# ────────────────────────────────────────────────────────────────

async def cmd_board(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    if not update.effective_message:
        return
    with db.connect(cfg.db_path) as conn:
        rows = [dict(r) for r in db.leaderboard(conn, limit=25)]
    if not rows:
        await update.effective_message.reply_text("No players yet — be the first with /play.")
        return
    await update.effective_message.reply_text(
        messages.render_leaderboard(rows), parse_mode=ParseMode.MARKDOWN
    )


# ────────────────────────────────────────────────────────────────
#  /chipin
# ────────────────────────────────────────────────────────────────

async def cmd_chipin(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    if not update.effective_message:
        return
    cfg.require("chipin_wallet")
    thirty_days_ago = int(time.time()) - 30 * 86_400
    with db.connect(cfg.db_path) as conn:
        rows = [dict(r) for r in db.top_chipins(conn, thirty_days_ago, limit=5)]
    await update.effective_message.reply_text(
        messages.render_chipin(cfg.chipin_wallet, rows), parse_mode=ParseMode.MARKDOWN
    )


# ────────────────────────────────────────────────────────────────
#  /verify
# ────────────────────────────────────────────────────────────────

async def cmd_verify(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    if not update.effective_message:
        return
    with db.connect(cfg.db_path) as conn:
        balance = db.pool_balance(conn)
    await update.effective_message.reply_text(
        messages.render_verify(PUMPSCAN_REPO_URL, POOL_DASHBOARD_URL, balance),
        parse_mode=ParseMode.MARKDOWN,
        disable_web_page_preview=True,
    )


# ────────────────────────────────────────────────────────────────
#  /setwallet <address>
# ────────────────────────────────────────────────────────────────

async def cmd_setwallet(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if not ctx.args or len(ctx.args[0]) < 32 or len(ctx.args[0]) > 64:
        await update.effective_message.reply_text(
            "Usage: /setwallet <solana-address>\n\n"
            "Example: /setwallet 9zPxFvGq3sN4kT8aB7cD2eR5...wH3"
        )
        return
    wallet = ctx.args[0].strip()
    now = int(time.time())
    with db.connect(cfg.db_path) as conn:
        db.upsert_player(conn, user.id, user.username or user.first_name or "anon", now)
        db.set_payout_wallet(conn, user.id, wallet)
        # Retroactively claim any unclaimed payouts this user has earned.
        cur = conn.execute(
            """
            UPDATE payouts
            SET wallet = ?, status = 'pending'
            WHERE user_id = ? AND status = 'unclaimed' AND (wallet IS NULL OR wallet = '')
            """,
            (wallet, user.id),
        )
        claimed = cur.rowcount
        conn.commit()
    msg = messages.render_set_wallet(wallet)
    if claimed:
        msg += f"\n\n🎉 Claimed {claimed} pending payout(s) — they'll be sent in the next operator run."
    await update.effective_message.reply_text(msg, parse_mode=ParseMode.MARKDOWN)


# ────────────────────────────────────────────────────────────────
#  /rank <ABCDE>  — hard-mode submission
# ────────────────────────────────────────────────────────────────

async def cmd_rank(update: Update, ctx: ContextTypes.DEFAULT_TYPE) -> None:
    cfg: Config = ctx.application.bot_data["cfg"]
    user = update.effective_user
    if not user or not update.effective_message:
        return
    if not ctx.args:
        await update.effective_message.reply_text(
            "Usage: /rank ABCDE  (5 letters, most→least likely)"
        )
        return
    raw = ctx.args[0].upper().replace(",", "")
    if sorted(raw) != ["A", "B", "C", "D", "E"]:
        await update.effective_message.reply_text(
            "Ranking must be a permutation of A B C D E."
        )
        return
    now = int(time.time())
    with db.connect(cfg.db_path) as conn:
        puzzle = db.latest_open_puzzle(conn, now)
        if not puzzle or puzzle["slot"] != "hard":
            await update.effective_message.reply_text("No open hard puzzle right now.")
            return
        db.upsert_player(conn, user.id, user.username or user.first_name or "anon", now)
        inserted = db.record_guess(conn, puzzle["id"], user.id, ",".join(raw), now)
        conn.commit()
    if inserted:
        await update.effective_message.reply_text(f"Locked in: {','.join(raw)}")
    else:
        await update.effective_message.reply_text("You already submitted a ranking.")


# ────────────────────────────────────────────────────────────────
#  application factory
# ────────────────────────────────────────────────────────────────

def build_application(cfg: Config) -> Application:
    cfg.require("telegram_bot_token")
    app = Application.builder().token(cfg.telegram_bot_token).build()
    app.bot_data["cfg"] = cfg

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(CommandHandler("play", cmd_play))
    app.add_handler(CommandHandler("me", cmd_me))
    app.add_handler(CommandHandler("board", cmd_board))
    app.add_handler(CommandHandler("chipin", cmd_chipin))
    app.add_handler(CommandHandler("verify", cmd_verify))
    app.add_handler(CommandHandler("setwallet", cmd_setwallet))
    app.add_handler(CommandHandler("rank", cmd_rank))
    app.add_handler(CallbackQueryHandler(cb_guess, pattern=r"^g:\d+:"))
    return app


# ────────────────────────────────────────────────────────────────
#  helpers
# ────────────────────────────────────────────────────────────────

def _humanize_until(target_ts: int) -> str:
    delta = target_ts - int(time.time())
    if delta <= 0:
        return "any moment"
    hours = delta // 3600
    minutes = (delta % 3600) // 60
    if hours > 0:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m"
