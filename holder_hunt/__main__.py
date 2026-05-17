"""Holder Hunt CLI.

Commands:
    holder-hunt serve                          run the Telegram bot (long-running)
    holder-hunt drop <slot> <mint> [mint...]   drop a puzzle (slot=easy|hard)
    holder-hunt reveal                         reveal any due puzzles + score
    holder-hunt payout [--csv=PATH]            process pending payouts
    holder-hunt init-db                        create the SQLite schema
    holder-hunt doctor                         show config + connectivity status
"""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import click

from . import db
from .config import Config
from .pumpscan import PumpscanClient


def _load_env() -> None:
    """Lightweight .env loader so we don't add a runtime dep."""
    env_path = Path(".env")
    if not env_path.exists():
        return
    for line in env_path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in __import__("os").environ:
            __import__("os").environ[key] = value


@click.group()
def cli() -> None:
    """Daily on-chain prediction game powered by pumpscan."""
    _load_env()


@cli.command("init-db")
def cmd_init_db() -> None:
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    click.echo(f"✓ DB ready at {cfg.db_path}")


@cli.command("doctor")
def cmd_doctor() -> None:
    cfg = Config.from_env()
    click.echo("Config check:")
    for field in (
        "telegram_bot_token", "telegram_group_chat_id", "pumpscan_api_base",
        "soag_mint", "chipin_wallet", "daily_prize_total",
        "easy_puzzle_hour_utc", "hard_puzzle_hour_utc",
        "airdrop_execute", "sol_agent_wallet_bin", "db_path",
    ):
        v = getattr(cfg, field)
        # Treat 0 as a valid value for the puzzle-hour fields (00:00 UTC is fine).
        is_zero_ok = field.endswith("_utc") or field == "airdrop_execute"
        ok = "✓" if v not in (None, "") and (v != 0 or is_zero_ok) else "✗"
        shown = "(set)" if "token" in field and v else v
        click.echo(f"  {ok} {field:<28} {shown}")
    click.echo("")

    async def probe() -> None:
        client = PumpscanClient(cfg.pumpscan_api_base)
        try:
            r = await client.analyze("So11111111111111111111111111111111111111112")
            click.echo(f"  ✓ pumpscan reachable — got verdict={r.get('verdict')}")
        except Exception as e:  # noqa: BLE001
            click.echo(f"  ✗ pumpscan unreachable: {e}")

    asyncio.run(probe())


@cli.command("drop")
@click.argument("slot", type=click.Choice(["easy", "hard"]))
@click.argument("mints", nargs=-1, required=True)
def cmd_drop(slot: str, mints: tuple[str, ...]) -> None:
    from .scheduler import drop_puzzle
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    result = asyncio.run(drop_puzzle(cfg, slot, list(mints)))
    click.echo(json.dumps(result, indent=2, default=str))


@cli.command("reveal")
def cmd_reveal() -> None:
    from .scheduler import reveal_due
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    revealed = asyncio.run(reveal_due(cfg))
    click.echo(json.dumps(revealed, indent=2, default=str))


@cli.command("payout")
@click.option("--csv", "csv_out", default=None, help="Write recipient CSV here.")
def cmd_payout(csv_out: str | None) -> None:
    from .scheduler import run_payouts
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    result = run_payouts(cfg, csv_out=csv_out)
    click.echo(json.dumps({k: v for k, v in result.items() if k != "csv"}, indent=2, default=str))
    if result.get("csv"):
        click.echo("\nCSV:\n----")
        click.echo(result["csv"])


@cli.command("serve")
def cmd_serve() -> None:
    from .bot import build_application
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    app = build_application(cfg)
    click.echo("✓ Bot running. Ctrl+C to stop.")
    app.run_polling()


@cli.command("report")
@click.option("--date", "date_iso", default=None, help="Override report date (YYYY-MM-DD).")
@click.option("--dm", is_flag=True, help="Also DM the report to the configured Telegram chat.")
def cmd_report(date_iso: str | None, dm: bool) -> None:
    from . import report as rpt
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    data = rpt.build_report(cfg, date_iso=date_iso)
    csv_path = rpt.write_csv(cfg, data)
    click.echo(rpt.render_terminal(data))
    if dm:
        asyncio.run(rpt.send_to_telegram(cfg, rpt.render_telegram(data)))
        click.echo(f"\n✓ Report DM sent to chat {cfg.telegram_group_chat_id}.")
    if not data["puzzles"]:
        return
    click.echo(f"\nCSV written to: {csv_path}")


@cli.command("confirm-payout")
@click.argument("date_iso")
def cmd_confirm_payout(date_iso: str) -> None:
    from . import report as rpt
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    result = rpt.confirm_payout(cfg, date_iso)
    click.echo(json.dumps(result, indent=2))


@cli.command("set-play")
@click.argument("puzzle_id", type=int)
@click.argument("state", type=click.Choice(["on", "off"]))
def cmd_set_play(puzzle_id: int, state: str) -> None:
    """Enable/disable /play for a specific puzzle. /play points to the
    pinned group message when a puzzle is off. New puzzles default to on.
    """
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    enabled = state == "on"
    with db.connect(cfg.db_path) as conn:
        n = db.set_play_enabled(conn, puzzle_id, enabled)
        conn.commit()
    if n == 0:
        click.echo(f"✗ Puzzle {puzzle_id} not found.")
    else:
        click.echo(f"✓ Puzzle {puzzle_id} /play is now {state.upper()}.")


@cli.command("fast-forward-reveal")
@click.argument("puzzle_id", type=int)
def cmd_fast_forward(puzzle_id: int) -> None:
    """Set a puzzle's reveal_ts to now. Test-only convenience."""
    import time as _t
    cfg = Config.from_env()
    db.init_db(cfg.db_path)
    with db.connect(cfg.db_path) as conn:
        conn.execute("UPDATE puzzles SET reveal_ts = ? WHERE id = ?", (int(_t.time()), puzzle_id))
        conn.commit()
    click.echo(f"✓ Puzzle {puzzle_id} reveal_ts set to now. Run `holder-hunt reveal`.")


if __name__ == "__main__":
    cli()
