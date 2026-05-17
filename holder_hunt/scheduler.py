"""Cron-driven puzzle lifecycle: drop → wait 24h → reveal → payout.

Each step is its own idempotent CLI command so cron can be dumb. Re-running
`drop` for a slot that already dropped today is a no-op. Same for `reveal`.
"""

from __future__ import annotations

import json
import time
from typing import Any

import httpx
from telegram import Bot
from telegram.constants import ParseMode

from . import db, messages, payouts
from .config import Config
from .pumpscan import PumpscanClient
from .puzzles import GeneratedPuzzle, generate_easy, generate_hard


SOLSCAN = "https://solscan.io/account/{addr}"


# ────────────────────────────────────────────────────────────────
#  drop a puzzle (post to group chat + persist)
# ────────────────────────────────────────────────────────────────

async def drop_puzzle(cfg: Config, slot: str, candidate_mints: list[str]) -> dict[str, Any]:
    cfg.require("telegram_bot_token", "telegram_group_chat_id", "pumpscan_api_base")
    now = int(time.time())

    client = PumpscanClient(cfg.pumpscan_api_base)
    if slot == "easy":
        puzzle = await generate_easy(client, candidate_mints)
    elif slot == "hard":
        puzzle = await generate_hard(client, candidate_mints)
    else:
        raise ValueError(f"Unknown slot {slot!r}")

    reveal_ts = now + 24 * 3600
    with db.connect(cfg.db_path) as conn:
        day = db.next_day_number(conn) if slot == "easy" else _current_day(conn)
        puzzle_id = db.insert_puzzle(
            conn,
            slot=slot,
            day=day,
            question=puzzle.question,
            payload=puzzle.payload,
            answer=puzzle.answer,
            source_wallet=puzzle.source_wallet,
            source_mint=puzzle.source_mint,
            drop_ts=now,
            reveal_ts=reveal_ts,
        )
        conn.commit()

    msg_id = await _post_puzzle_to_group(cfg, puzzle, day, reveal_ts, puzzle_id)

    if msg_id:
        with db.connect(cfg.db_path) as conn:
            db.attach_group_msg(conn, puzzle_id, msg_id)
            conn.commit()

    return {
        "puzzle_id": puzzle_id,
        "slot": slot,
        "day": day,
        "answer": puzzle.answer,
        "source_wallet": puzzle.source_wallet,
        "reveal_ts": reveal_ts,
        "group_msg_id": msg_id,
    }


async def _post_puzzle_to_group(
    cfg: Config,
    puzzle: GeneratedPuzzle,
    day: int,
    reveal_ts: int,
    puzzle_id: int,
) -> int | None:
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    body = (
        messages._render_easy_body(puzzle.payload)
        if puzzle.slot == "easy"
        else messages._render_hard_body(puzzle.payload)
    )
    head = f"🎯 *HOLDER HUNT — Day #{day} · {puzzle.slot.upper()}*"
    sep = "─" * 33
    pool_total = cfg.daily_prize_total
    body_text = (
        f"{head}\n{sep}\n{body}\n\n*{puzzle.question}*\n\n"
        f"⏰ Reveal in 24h\n💰 Pool: {pool_total} SOAG"
    )

    if puzzle.slot == "easy":
        kb = InlineKeyboardMarkup(
            [[
                InlineKeyboardButton("💎 Real Collector", callback_data=f"g:{puzzle_id}:real_collector"),
                InlineKeyboardButton("🔄 Rotating Trader", callback_data=f"g:{puzzle_id}:rotating"),
            ]]
        )
    else:
        kb = InlineKeyboardMarkup(
            [[InlineKeyboardButton("Submit ranking: /rank ABCDE", callback_data=f"noop:{puzzle_id}")]]
        )

    bot = Bot(token=cfg.telegram_bot_token)
    msg = await bot.send_message(
        chat_id=cfg.telegram_group_chat_id,
        text=body_text,
        parse_mode=ParseMode.MARKDOWN,
        reply_markup=kb,
    )
    return msg.message_id


# ────────────────────────────────────────────────────────────────
#  reveal due puzzles + post the reveal card
# ────────────────────────────────────────────────────────────────

async def reveal_due(cfg: Config) -> list[dict[str, Any]]:
    cfg.require("telegram_bot_token", "telegram_group_chat_id")
    now = int(time.time())
    revealed: list[dict[str, Any]] = []

    with db.connect(cfg.db_path) as conn:
        due = [dict(r) for r in db.latest_unrevealed_puzzles(conn, now)]

    bot = Bot(token=cfg.telegram_bot_token)
    for puzzle in due:
        result = await _reveal_one(cfg, bot, puzzle)
        revealed.append(result)
    return revealed


async def _reveal_one(cfg: Config, bot: Bot, puzzle: dict[str, Any]) -> dict[str, Any]:
    now = int(time.time())

    with db.connect(cfg.db_path) as conn:
        all_rows = conn.execute(
            "SELECT user_id FROM guesses WHERE puzzle_id = ?",
            (puzzle["id"],),
        ).fetchall()
        all_ids = {r["user_id"] for r in all_rows}
        correct = db.correct_guessers(conn, puzzle["id"], puzzle["answer"])
        correct_ids = {r["user_id"] for r in correct}

        db.apply_scoring(conn, puzzle["id"], correct_ids, all_ids, now)
        db.mark_revealed(conn, puzzle["id"])

        winners_payload = []
        if correct:
            top3 = correct[:3]
            split = _split_prize(cfg.daily_prize_total, len(top3))
            for (row, amount) in zip(top3, split):
                wallet = row["payout_wallet"]
                db.insert_payout(conn, puzzle["id"], row["user_id"], amount, wallet, now)
                winners_payload.append({
                    "user_id": row["user_id"],
                    "handle": row["handle"] or "anon",
                    "amount": amount,
                    "wallet": wallet,
                })
        conn.commit()

    # Post reveal card to group.
    payload = json.loads(puzzle["payload_json"])
    is_tool = payload.get("kind") == "tool_top10"
    answer_label = _label(puzzle["answer"], payload)
    explanation = _short_explanation(puzzle)
    winners_for_card: list[tuple[str, float, str | None]] = [
        (w["handle"], w["amount"], None) for w in winners_payload
    ]
    explorer_url = SOLSCAN.format(addr=puzzle["source_wallet"]) if not is_tool else (
        f"https://solscan.io/token/{puzzle['source_wallet']}"
    )
    text = messages.render_reveal_card(
        day=puzzle["day"],
        slot=puzzle["slot"],
        answer_label=answer_label,
        source_wallet=puzzle["source_wallet"],
        short_explanation=explanation,
        winners=winners_for_card,
        explorer_url_for_wallet=explorer_url,
        is_tool_puzzle=is_tool,
    )
    try:
        await bot.send_message(
            chat_id=cfg.telegram_group_chat_id,
            text=text,
            parse_mode=ParseMode.HTML,
            disable_web_page_preview=True,
        )
    except Exception as e:
        # Don't fail the whole reveal if TG hiccups; data is already saved.
        print(f"[reveal] failed to post group message: {e}")

    return {
        "puzzle_id": puzzle["id"],
        "slot": puzzle["slot"],
        "day": puzzle["day"],
        "answer": puzzle["answer"],
        "winners": winners_payload,
    }


# ────────────────────────────────────────────────────────────────
#  payout — emit CSV or call sol-agent-wallet
# ────────────────────────────────────────────────────────────────

def run_payouts(cfg: Config, csv_out: str | None = None) -> dict[str, Any]:
    return payouts.process_pending(cfg, csv_out=csv_out)


# ────────────────────────────────────────────────────────────────
#  helpers
# ────────────────────────────────────────────────────────────────

def _split_prize(total: int, n_winners: int) -> list[float]:
    if n_winners <= 0:
        return []
    if n_winners == 1:
        return [float(total)]
    if n_winners == 2:
        return [total * 0.6, total * 0.4]
    # 3 winners or more — 50/30/20 across top 3, rest get 0
    shares = [total * 0.5, total * 0.3, total * 0.2]
    return shares[:n_winners] + [0.0] * max(0, n_winners - 3)


def _current_day(conn) -> int:
    row = conn.execute("SELECT MAX(day) AS d FROM puzzles").fetchone()
    return row["d"] or 1


def _label(answer: str, payload: dict[str, Any] | None = None) -> str:
    # Prefer the bucket layout stored on the puzzle if available — this works
    # for any metric (top10, top25, gini, future ones) without hardcoding.
    if payload and isinstance(payload.get("buckets"), list) and isinstance(payload.get("bucket_slugs"), list):
        for slug, lbl in zip(payload["bucket_slugs"], payload["buckets"]):
            if slug == answer:
                return lbl
    # Fallback for older puzzles created before bucket_slugs was stored.
    tool_labels = {
        "lt30":  "<30%",  "30_50": "30-50%",  "50_70": "50-70%",  "gt70":  ">70%",
        "lt40":  "<40%",  "40_60": "40-60%",  "60_80": "60-80%",  "gt80":  ">80%",
    }
    if answer in tool_labels:
        return tool_labels[answer]
    return {
        "real_collector": "💎 REAL COLLECTOR",
        "rotating":       "🔄 ROTATING TRADER",
    }.get(answer, answer)


def _short_explanation(puzzle: dict[str, Any]) -> str:
    payload = json.loads(puzzle["payload_json"])
    if puzzle["slot"] == "easy":
        return (
            f"{payload.get('history_days')}-day history · "
            f"{payload.get('total_swaps')} swaps · "
            f"{payload.get('pump_bags')} pump.fun bags · "
            f"last active {payload.get('last_active_days')}d ago."
        )
    return f"Canonical ranking by pump.fun bags then history length: {puzzle['answer']}"
