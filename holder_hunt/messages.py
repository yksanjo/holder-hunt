"""All player-facing strings. Telegram markdown-safe.

Keep these terse and ritualistic — they're posted twice a day. Avoid
emoji slop, but use a small set of recurring icons (🎯 ✅ 💎 🔄 🥇🥈🥉)
to make the cards instantly recognizable in a busy group chat.
"""

from __future__ import annotations

from typing import Any

from .puzzles import GeneratedPuzzle, mask_address


# ────────────────────────────────────────────────────────────────
#  Puzzle cards
# ────────────────────────────────────────────────────────────────

def render_puzzle_card(
    puzzle: GeneratedPuzzle,
    day: int,
    pool_total: int,
    chipin_credit: str | None,
    reveal_in: str,
) -> str:
    head = f"🎯 *HOLDER HUNT — Day #{day} · {puzzle.slot.upper()}*"
    sep = "─" * 33
    if puzzle.slot == "easy":
        body = _render_easy_body(puzzle.payload)
    else:
        body = _render_hard_body(puzzle.payload)

    footer = f"⏰ Reveal in {reveal_in}\n💰 Pool: {pool_total} SOAG"
    if chipin_credit:
        footer += f" (+ boost from {chipin_credit})"
    return f"{head}\n{sep}\n{body}\n\n*{puzzle.question}*\n\n{footer}"


def _render_easy_body(payload: dict[str, Any]) -> str:
    return (
        "Mystery wallet: `████████…████`\n"
        f"History:        {payload.get('history_days')} days\n"
        f"Total swaps:    {payload.get('total_swaps')}\n"
        f"pump.fun bags:  {payload.get('pump_bags')}\n"
        f"Last activity:  {payload.get('last_active_days')} days ago"
    )


def _render_hard_body(payload: dict[str, Any]) -> str:
    lines = []
    for w in payload.get("wallets", []):
        lines.append(
            f"*{w['label']}* — {w['history_days']}d hx · "
            f"{w['total_swaps']} swaps · {w['pump_bags']} bags · "
            f"last {w['last_active_days']}d"
        )
    return "\n".join(lines)


# ────────────────────────────────────────────────────────────────
#  Reveal card
# ────────────────────────────────────────────────────────────────

def render_reveal_card(
    day: int,
    slot: str,
    answer_label: str,
    source_wallet: str,
    short_explanation: str,
    winners: list[tuple[str, float, str | None]],
    explorer_url_for_wallet: str,
    is_tool_puzzle: bool = False,
) -> str:
    """HTML-formatted reveal card (avoids Markdown's underscore-italic edge cases)."""
    head = f"✅ <b>DAY #{day} · {slot.upper()} — REVEALED</b>"
    sep = "─" * 33

    if is_tool_puzzle:
        # source_wallet is actually the mint for tool puzzles
        intro = (
            f"Mint scanned:\n"
            f"   <code>{_esc_html(source_wallet)}</code>  →  "
            f'<a href="{_esc_html(explorer_url_for_wallet)}">Solscan</a>\n\n'
        )
    else:
        intro = (
            f"The mystery wallet was:\n"
            f"   <code>{_esc_html(mask_address(source_wallet))}</code>  →  "
            f'<a href="{_esc_html(explorer_url_for_wallet)}">Solscan</a>\n\n'
        )

    body = (
        intro
        + f"Answer: <b>{_esc_html(answer_label)}</b>\n"
        + f"   {_esc_html(short_explanation)}\n"
    )

    if winners:
        body += "\nToday's split:"
        medals = ["🥇", "🥈", "🥉"]
        for i, (handle, amount, sig_link) in enumerate(winners):
            medal = medals[i] if i < len(medals) else "  "
            if sig_link:
                tx = f' → <a href="{_esc_html(sig_link)}">tx</a>'
            else:
                tx = ""
            body += f"\n   {medal} @{_esc_html(handle)} — {int(amount):,} SOAG{tx}"
    else:
        body += "\nNo correct guesses this round. Pool rolls forward."
    return f"{head}\n{sep}\n{body}"


def _esc_html(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


# ────────────────────────────────────────────────────────────────
#  Welcome + help
# ────────────────────────────────────────────────────────────────

WELCOME = (
    "👋 *Welcome to Holder Hunt.*\n\n"
    "Every day, pumpscan pulls real on-chain data from pump.fun "
    "graduates. You guess what kind of wallet you're looking at. "
    "Right answers split the daily $SOAG pool.\n\n"
    "This is research disguised as a game. Methodology is open-source.\n\n"
    "Use /play to see today's puzzle, /board for the leaderboard, "
    "/chipin to boost the prize pool, or /verify to audit the data."
)


HOW = (
    "*How it works*\n"
    "1. Two puzzles drop daily (one easy, one hard, 12h apart)\n"
    "2. You see anonymized wallet data\n"
    "3. Tap your guess (one per puzzle)\n"
    "4. Answer revealed 24h later\n"
    "5. Top scorers split the SOAG pool\n\n"
    "Streaks matter more than single wins."
)


def render_profile(row: dict[str, Any]) -> str:
    handle = row.get("handle") or "anon"
    wallet = row.get("payout_wallet") or "_(none — set with /setwallet)_"
    return (
        f"*@{handle}*\n"
        "─────────────────────────────\n"
        f"Streak:    {row.get('streak', 0)} 🔥\n"
        f"Correct:   {row.get('correct_count', 0)} / {row.get('played_count', 0)}\n"
        f"Points:    {row.get('points', 0)}\n"
        f"Payout:    {wallet}\n"
    )


def render_leaderboard(rows: list[dict[str, Any]]) -> str:
    lines = ["🏆 *LEADERBOARD*", "─" * 29]
    for i, r in enumerate(rows, 1):
        handle = r.get("handle") or "anon"
        lines.append(
            f"{i:>2}. @{handle:<14} {r.get('streak', 0):>3}🔥  "
            f"{r.get('correct_count', 0)}/{r.get('played_count', 0)}  "
            f"· {r.get('points', 0)} pts"
        )
    return "\n".join(lines)


def render_chipin(wallet: str, top_rows: list[dict[str, Any]]) -> str:
    head = "*BOOST TODAY'S PRIZE POOL*"
    body = (
        f"\nSend any amount of $SOAG or SOL to:\n\n"
        f"   `{wallet}`\n\n"
        "Auto-detected within 60 seconds. Your handle is "
        "credited on the next puzzle card."
    )
    if top_rows:
        body += "\n\n*Top contributors (30d):*\n"
        medals = ["🥇", "🥈", "🥉"]
        for i, row in enumerate(top_rows[:5]):
            medal = medals[i] if i < len(medals) else "  "
            handle = row.get("handle") or mask_address(row.get("from_wallet", ""))
            body += f"  {medal} {handle} — {row.get('total', 0):g} SOAG\n"
    return head + body


def render_verify(pumpscan_repo: str, pool_url: str, pool_balance_soag: float) -> str:
    return (
        "*EVERY PUZZLE USES REAL DATA*\n"
        "─────────────────────────────\n"
        "Reproduce any puzzle yourself:\n\n"
        "   `npx pumpscan collectors <mint>`\n\n"
        f"Pumpscan repo:    {pumpscan_repo}\n"
        f"Live pool:        {pool_balance_soag:g} SOAG → {pool_url}\n\n"
        "This bot is open. Receipts are public."
    )


def render_set_wallet(wallet: str) -> str:
    return f"✅ Payout wallet saved:\n`{wallet}`"
