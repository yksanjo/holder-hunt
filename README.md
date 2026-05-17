# 🎯 Holder Hunt

> Daily on-chain prediction game for Solana. Two puzzles a day, real
> pump.fun data, $SOAG split among top scorers. Powered by
> [pumpscan](https://github.com/yksanjo/pumpscan).

## What it is

A Telegram bot that posts two puzzles a day to a public group chat. Each
puzzle is built from real pumpscan output — anonymized wallet stats from
recent pump.fun graduates. Players guess, the answer is revealed 24h
later, the top scorers split that day's $SOAG pool.

This is research disguised as a game. The methodology is reproducible
from the open-source pumpscan repo — every puzzle is auditable.

## Quick start

```bash
git clone https://github.com/yksanjo/holder-hunt
cd holder-hunt
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e '.[dev]'

cp .env.example .env
# Fill in TELEGRAM_BOT_TOKEN, TELEGRAM_GROUP_CHAT_ID,
# PUMPSCAN_API_BASE, SOAG_MINT, CHIPIN_WALLET

holder-hunt init-db
holder-hunt doctor          # sanity check
holder-hunt serve           # runs the bot
```

## Cron — the daily loop (manual payout mode)

```cron
# Easy puzzle drops at 00:00 UTC
0 0 * * *   cd /path/to/holder-hunt && .venv/bin/holder-hunt drop easy <mint1> <mint2> <mint3>

# Hard puzzle drops at 12:00 UTC
0 12 * * *  cd /path/to/holder-hunt && .venv/bin/holder-hunt drop hard <mint1> <mint2> <mint3>

# Reveal whatever is due (run hourly — idempotent)
5 * * * *   cd /path/to/holder-hunt && .venv/bin/holder-hunt reveal

# DM the operator the daily payout report (after reveals)
15 13 * * * cd /path/to/holder-hunt && .venv/bin/holder-hunt report --dm
```

> The `drop` mints can be any pump.fun graduates you want as the source
> pool. Rotate them weekly to keep the data fresh.

## Daily operator loop (~60s/day)

```
00:00 UTC   ── cron drops easy puzzle
12:00 UTC   ── cron drops hard puzzle
24:00 UTC   ── cron reveals both, allocates SOAG to top scorers
13:15 UTC   ── cron DMs you the payout report

You:
  1. See the DM. Tap the code block to copy the bulk-transfer command.
  2. Run it in your terminal. sol-agent-wallet sends SOAG from the treasury.
  3. Run:   holder-hunt confirm-payout YYYY-MM-DD
     ↑ marks the wallets as 'sent' so tomorrow's report won't include them.
```

If you don't want auto-DMs, just run `holder-hunt report` interactively when you wake up — same output, no Telegram message.

## Architecture

```
┌────────────────────────────────────────────────────────────┐
│  cron      ──drop──▶  pumpscan API  ──▶  puzzle generator │
│                                              │             │
│                                              ▼             │
│  cron      ──reveal─▶  SQLite (state)  ◀── TG bot          │
│                                              │  buttons    │
│                                              ▼             │
│  cron      ──payout─▶  CSV  ──▶ sol-agent-wallet ──▶ chain │
└────────────────────────────────────────────────────────────┘
```

- **pumpscan** sources real holder data
- **SQLite** is the only persistent state (`~/.holder-hunt/state.db`)
- **sol-agent-wallet** is the only path to mainnet — gated behind
  `AIRDROP_EXECUTE=1`
- Default mode is dry-run: `payout` writes a CSV, prints to stdout,
  and never holds a key

## Commands

| Command | What it does |
|---------|--------------|
| `holder-hunt serve` | Run the Telegram bot (polling mode) |
| `holder-hunt drop easy <mints...>` | Drop the easy puzzle (Real Collector vs Rotating Trader) |
| `holder-hunt drop hard <mints...>` | Drop the hard puzzle (rank 5 wallets) |
| `holder-hunt reveal` | Reveal any due puzzles + score guesses + create payout rows |
| `holder-hunt report [--dm]` | Show today's pending payouts + write dated CSV. `--dm` also sends report to Telegram. |
| `holder-hunt confirm-payout <YYYY-MM-DD>` | After you've manually sent SOAG, mark those rows as 'sent' |
| `holder-hunt payout` | Process pending payouts (dry-run unless `AIRDROP_EXECUTE=1`) — only for automated mode |
| `holder-hunt doctor` | Show config + ping pumpscan |
| `holder-hunt init-db` | Create the SQLite schema |

## Bot commands (players)

| Command | Description |
|---------|-------------|
| `/start` | Welcome + how it works |
| `/play` | Show the currently-open puzzle (with guess buttons) |
| `/me` | Your streak, score, payout wallet |
| `/board` | Top 25 leaderboard |
| `/setwallet <addr>` | Set your payout wallet |
| `/rank ABCDE` | Submit a hard-mode ranking |
| `/chipin` | How to boost the prize pool |
| `/verify` | Methodology + pumpscan repo + live pool balance |

## Prize-pool funding (three layers)

1. **Founder seed** — set aside 5-10% of $SOAG supply. Daily prize ≈
   0.05% of remaining pool; auto-decays so the pool lasts ~12 months.
2. **Community chip-in** — `CHIPIN_WALLET` in `.env`. Anyone sends SOAG
   or SOL. Auto-detected, credited on the next puzzle card.
3. **Sponsored puzzles** — once you have >500 DAU, other Solana projects
   pay to be featured. Not built; design hook in `puzzles.py` makes it
   easy to add later.

## Safety

- Payouts default to dry-run. Set `AIRDROP_EXECUTE=1` only after testing
  with sol-agent-wallet on devnet.
- The bot never holds a private key. Execution is shelled out to
  sol-agent-wallet, which manages keys separately.
- All puzzle data comes from pumpscan API responses — if pumpscan is
  down, no puzzle drops (cron is idempotent so it'll catch up on next
  run).
- Wallets are anonymized in puzzle cards; only the reveal card shows the
  real address with a Solscan link.

## License

MIT
