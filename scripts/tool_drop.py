"""Tool-puzzle drop — posts a Top-10 concentration puzzle to the group.

Players open pumpscan, scan the mint, read the number, tap a bucket.
The bot records each guess; top 3 earliest correct = winners.

  python scripts/tool_drop.py <MINT>            # dry-run preview
  python scripts/tool_drop.py <MINT> --post     # actually post to group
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


PUMPSCAN_URL = "https://pumpscan.musicailab.com"


# Metric registry — each entry defines how to pull a value from the pumpscan
# /api/analyze response, the bucket boundaries, and the labels shown to players.
# Buckets are (upper_bound_exclusive, callback_slug, display_label). The last
# bucket should use a sentinel upper bound (101 for percentages, etc.).
METRICS: dict[str, dict] = {
    "top10": {
        "label":   "Top 10 holder concentration",
        "fetcher": lambda r: r["concentration"]["top10Pct"],
        "buckets": [
            (30,  "lt30",   "<30%"),
            (50,  "30_50",  "30-50%"),
            (70,  "50_70",  "50-70%"),
            (101, "gt70",   ">70%"),
        ],
        "unit":  "%",
        "hint":  'Open the analysis, find the "Concentration" panel, read the Top 10 line.',
    },
    "top25": {
        "label":   "Top 25 holder concentration",
        "fetcher": lambda r: r["concentration"]["top25Pct"],
        "buckets": [
            (40,  "lt40",   "<40%"),
            (60,  "40_60",  "40-60%"),
            (80,  "60_80",  "60-80%"),
            (101, "gt80",   ">80%"),
        ],
        "unit":  "%",
        "hint":  'Open the analysis, find the "Concentration" panel, read the Top 25 line.',
    },
}


def bucket_for(metric: str, value: float) -> tuple[str, str]:
    """Return (callback_data slug, display label) for the bucket of a metric."""
    cfg = METRICS[metric]
    for upper, slug, label in cfg["buckets"]:
        if value < upper:
            return slug, label
    # Shouldn't reach — last bucket should be a catch-all
    last = cfg["buckets"][-1]
    return last[1], last[2]


async def scan(mint: str) -> dict:
    async with httpx.AsyncClient(timeout=60) as client:
        r = await client.post(f"{PUMPSCAN_URL}/api/analyze", json={"mint": mint})
        r.raise_for_status()
        return r.json()


def render_card(*, day: int, mint: str, symbol: str, prize: int, metric: str) -> str:
    cfg = METRICS[metric]
    return (
        f"🎯 <b>HOLDER HUNT — Day #{day} · TOOL PUZZLE</b>\n"
        f"─────────────────────────────────\n"
        f"Today's question is a <b>LOOKUP</b>, not a guess.\n"
        f"The answer is in pumpscan.\n\n"
        f"<b>Step 1</b> · Open {PUMPSCAN_URL}\n"
        f"<b>Step 2</b> · Paste this mint:\n"
        f"<code>{mint}</code>\n"
        f"<b>Step 3</b> · {cfg['hint']}\n"
        f"<b>Step 4</b> · Tap the right bucket below\n\n"
        f"<b>What is the {cfg['label']} of ${symbol}?</b>\n\n"
        f"⏰ Reveal in 24h\n"
        f"💰 Pool: {prize:,} SOAG (split 25k/15k/10k across top 3)\n"
        f"🔍 Methodology: github.com/yksanjo/pumpscan"
    )


def keyboard(puzzle_id: int, metric: str) -> InlineKeyboardMarkup:
    cfg = METRICS[metric]
    row = [
        InlineKeyboardButton(label, callback_data=f"g:{puzzle_id}:{slug}")
        for _, slug, label in cfg["buckets"]
    ]
    return InlineKeyboardMarkup([row])


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("mint")
    ap.add_argument("--metric", default="top10", choices=sorted(METRICS.keys()),
                    help="Which pumpscan metric to ask about (default: top10).")
    ap.add_argument("--post", action="store_true", help="Actually post to the group (default: dry-run preview).")
    args = ap.parse_args()

    metric_cfg = METRICS[args.metric]

    cfg = Config.from_env()
    cfg.require("telegram_bot_token", "telegram_group_chat_id")
    db.init_db(cfg.db_path)

    print(f"Scanning {args.mint} via {PUMPSCAN_URL} (metric: {args.metric}) …")
    data = await scan(args.mint)
    if "error" in data:
        print(f"❌ pumpscan error: {data['error']}")
        sys.exit(1)

    value = metric_cfg["fetcher"](data)
    answer_slug, answer_label = bucket_for(args.metric, value)
    symbol = data["vitals"]["symbol"]
    name = data["vitals"]["name"]
    mcap = data["vitals"]["mcapUsd"]
    holders = data["vitals"]["holders"]
    verdict = data["verdict"]

    print()
    print(f"  Token:    {name} (${symbol})")
    print(f"  Verdict:  {verdict}")
    print(f"  MCap:     ${mcap:,.0f}")
    print(f"  Holders:  {holders:,}")
    print(f"  {metric_cfg['label']}: {value:.2f}{metric_cfg['unit']}   "
          f"→ answer: {answer_label}  ({answer_slug})")
    print()

    now = int(time.time())
    reveal_ts = now + 24 * 3600

    # In dry-run we don't touch the DB — only --post writes the puzzle row.
    if not args.post:
        with db.connect(cfg.db_path) as conn:
            day_preview = db.next_day_number(conn)
        text = render_card(day=day_preview, mint=args.mint, symbol=symbol,
                           prize=cfg.daily_prize_total, metric=args.metric)
        print("───────────── PREVIEW ─────────────")
        print(text.replace("<b>", "").replace("</b>", "").replace("<code>", "").replace("</code>", ""))
        print("───────────────────────────────────")
        print(f"\nAnswer would be: {answer_slug}  ({answer_label})")
        print("\nDRY RUN — nothing written to DB. Re-run with --post to drop into the group.")
        return

    bucket_labels = [b[2] for b in metric_cfg["buckets"]]
    bucket_slugs  = [b[1] for b in metric_cfg["buckets"]]

    with db.connect(cfg.db_path) as conn:
        day = db.next_day_number(conn)
        puzzle_id = db.insert_puzzle(
            conn,
            slot="easy",
            day=day,
            question=f"{metric_cfg['label']} of ${symbol}?",
            payload={
                "kind":         "tool_top10",   # generic tool-puzzle kind
                "metric":       args.metric,
                "metric_label": metric_cfg["label"],
                "mint":         args.mint,
                "symbol":       symbol,
                "value":        value,
                "unit":         metric_cfg["unit"],
                "buckets":      bucket_labels,
                "bucket_slugs": bucket_slugs,
                "hint":         metric_cfg["hint"],
            },
            answer=answer_slug,
            source_wallet=args.mint,
            source_mint=args.mint,
            drop_ts=now,
            reveal_ts=reveal_ts,
        )
        conn.commit()

    text = render_card(day=day, mint=args.mint, symbol=symbol,
                       prize=cfg.daily_prize_total, metric=args.metric)
    kb = keyboard(puzzle_id, args.metric)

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
        await bot.pin_chat_message(chat_id=cfg.telegram_group_chat_id, message_id=msg.message_id, disable_notification=True)
        print(f"\n✓ Puzzle posted (msg_id={msg.message_id}) and pinned.")
    except Exception as e:
        print(f"\n✓ Puzzle posted (msg_id={msg.message_id}).  Pin failed: {e}")


if __name__ == "__main__":
    asyncio.run(main())
