"""Environment-driven config. All settings come from .env / env vars."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


def _bool(v: str | None, default: bool = False) -> bool:
    if v is None:
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(v: str | None, default: int) -> int:
    if v is None or v.strip() == "":
        return default
    try:
        return int(v.strip())
    except ValueError:
        return default


@dataclass(frozen=True)
class Config:
    telegram_bot_token: str
    telegram_group_chat_id: int
    pumpscan_api_base: str
    soag_mint: str
    chipin_wallet: str
    daily_prize_total: int
    easy_puzzle_hour_utc: int
    hard_puzzle_hour_utc: int
    airdrop_execute: bool
    sol_agent_wallet_bin: str
    db_path: Path
    helius_api_key: str
    vault_api_url: str

    @classmethod
    def from_env(cls) -> "Config":
        db_raw = os.getenv("HOLDER_HUNT_DB", "~/.holder-hunt/state.db")
        db_path = Path(db_raw).expanduser()
        db_path.parent.mkdir(parents=True, exist_ok=True)

        return cls(
            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN", ""),
            telegram_group_chat_id=_int(os.getenv("TELEGRAM_GROUP_CHAT_ID"), 0),
            pumpscan_api_base=os.getenv("PUMPSCAN_API_BASE", "http://localhost:3000").rstrip("/"),
            soag_mint=os.getenv("SOAG_MINT", ""),
            chipin_wallet=os.getenv("CHIPIN_WALLET", ""),
            daily_prize_total=_int(os.getenv("DAILY_PRIZE_TOTAL"), 50),
            easy_puzzle_hour_utc=_int(os.getenv("EASY_PUZZLE_HOUR_UTC"), 0),
            hard_puzzle_hour_utc=_int(os.getenv("HARD_PUZZLE_HOUR_UTC"), 12),
            airdrop_execute=_bool(os.getenv("AIRDROP_EXECUTE"), False),
            sol_agent_wallet_bin=os.getenv("SOL_AGENT_WALLET_BIN", "sol-agent-wallet"),
            db_path=db_path,
            helius_api_key=os.getenv("HELIUS_API_KEY", ""),
            vault_api_url=os.getenv(
                "BARUTAN_VAULT_API_URL",
                "https://vault.musicailab.com/api/badge",
            ),
        )

    def require(self, *keys: str) -> None:
        """Raise a friendly error if a required setting is missing."""
        for k in keys:
            value = getattr(self, k, None)
            if not value:
                raise SystemExit(
                    f"Missing config: {k.upper()}. "
                    f"Add it to your .env (see .env.example)."
                )
