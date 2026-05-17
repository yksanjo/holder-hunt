"""SQLite state layer. Local-first, no migrations — schema is created on init."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

SCHEMA = """
CREATE TABLE IF NOT EXISTS players (
    user_id        INTEGER PRIMARY KEY,
    handle         TEXT,
    payout_wallet  TEXT,
    streak         INTEGER NOT NULL DEFAULT 0,
    correct_count  INTEGER NOT NULL DEFAULT 0,
    played_count   INTEGER NOT NULL DEFAULT 0,
    points         INTEGER NOT NULL DEFAULT 0,
    joined_at      INTEGER NOT NULL,
    last_played_at INTEGER
);

CREATE TABLE IF NOT EXISTS puzzles (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    slot          TEXT NOT NULL,           -- "easy" or "hard"
    day           INTEGER NOT NULL,        -- day number (#47 in UX)
    question      TEXT NOT NULL,           -- short text shown on card
    payload_json  TEXT NOT NULL,           -- masked wallet stats shown to player
    answer        TEXT NOT NULL,           -- "real_collector" | "rotating" | ...
    source_wallet TEXT NOT NULL,           -- the real wallet (revealed)
    source_mint   TEXT,                    -- mint the wallet was sampled from
    drop_ts       INTEGER NOT NULL,
    reveal_ts     INTEGER NOT NULL,
    group_msg_id  INTEGER,                 -- TG message id for editing
    revealed      INTEGER NOT NULL DEFAULT 0,
    paid_out      INTEGER NOT NULL DEFAULT 0,
    play_enabled  INTEGER NOT NULL DEFAULT 1,  -- /play returns this puzzle only when 1
    UNIQUE(slot, day)
);

CREATE TABLE IF NOT EXISTS guesses (
    puzzle_id     INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    guess         TEXT NOT NULL,
    guessed_at    INTEGER NOT NULL,
    PRIMARY KEY (puzzle_id, user_id),
    FOREIGN KEY (puzzle_id) REFERENCES puzzles(id)
);

CREATE TABLE IF NOT EXISTS payouts (
    puzzle_id     INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    amount        REAL NOT NULL,
    wallet        TEXT,
    tx_signature  TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',   -- pending|sent|failed|unclaimed
    created_at    INTEGER NOT NULL,
    PRIMARY KEY (puzzle_id, user_id),
    FOREIGN KEY (puzzle_id) REFERENCES puzzles(id)
);

CREATE TABLE IF NOT EXISTS chipins (
    tx_signature  TEXT PRIMARY KEY,
    from_wallet   TEXT NOT NULL,
    handle        TEXT,
    amount        REAL NOT NULL,
    received_at   INTEGER NOT NULL,
    credited_to_puzzle_id INTEGER,
    FOREIGN KEY (credited_to_puzzle_id) REFERENCES puzzles(id)
);

CREATE INDEX IF NOT EXISTS idx_guesses_puzzle ON guesses(puzzle_id);
CREATE INDEX IF NOT EXISTS idx_payouts_status ON payouts(status);
CREATE INDEX IF NOT EXISTS idx_players_points ON players(points DESC);
"""


def init_db(path: Path) -> None:
    with connect(path) as conn:
        conn.executescript(SCHEMA)
        conn.commit()


@contextmanager
def connect(path: Path) -> Iterator[sqlite3.Connection]:
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


# ---------- player ops ----------


def upsert_player(conn: sqlite3.Connection, user_id: int, handle: str, now_ts: int) -> None:
    conn.execute(
        """
        INSERT INTO players (user_id, handle, joined_at)
        VALUES (?, ?, ?)
        ON CONFLICT(user_id) DO UPDATE SET handle = excluded.handle
        """,
        (user_id, handle, now_ts),
    )


def set_payout_wallet(conn: sqlite3.Connection, user_id: int, wallet: str) -> None:
    conn.execute(
        "UPDATE players SET payout_wallet = ? WHERE user_id = ?",
        (wallet, user_id),
    )


def get_player(conn: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return conn.execute(
        "SELECT * FROM players WHERE user_id = ?", (user_id,)
    ).fetchone()


def leaderboard(conn: sqlite3.Connection, limit: int = 25) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT user_id, handle, streak, correct_count, played_count, points
        FROM players
        ORDER BY points DESC, correct_count DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


# ---------- puzzle ops ----------


def insert_puzzle(
    conn: sqlite3.Connection,
    slot: str,
    day: int,
    question: str,
    payload: dict[str, Any],
    answer: str,
    source_wallet: str,
    source_mint: str | None,
    drop_ts: int,
    reveal_ts: int,
) -> int:
    cur = conn.execute(
        """
        INSERT INTO puzzles (slot, day, question, payload_json, answer,
                             source_wallet, source_mint, drop_ts, reveal_ts)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (slot, day, question, json.dumps(payload), answer,
         source_wallet, source_mint, drop_ts, reveal_ts),
    )
    return int(cur.lastrowid or 0)


def attach_group_msg(conn: sqlite3.Connection, puzzle_id: int, msg_id: int) -> None:
    conn.execute(
        "UPDATE puzzles SET group_msg_id = ? WHERE id = ?",
        (msg_id, puzzle_id),
    )


def get_puzzle(conn: sqlite3.Connection, puzzle_id: int) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM puzzles WHERE id = ?", (puzzle_id,)).fetchone()


def latest_unrevealed_puzzles(conn: sqlite3.Connection, before_ts: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM puzzles
        WHERE revealed = 0 AND reveal_ts <= ?
        ORDER BY reveal_ts ASC
        """,
        (before_ts,),
    ).fetchall()


def latest_open_puzzle(conn: sqlite3.Connection, now_ts: int) -> sqlite3.Row | None:
    """The currently-open puzzle that /play should surface. Respects play_enabled."""
    return conn.execute(
        """
        SELECT * FROM puzzles
        WHERE revealed = 0 AND drop_ts <= ? AND reveal_ts > ? AND play_enabled = 1
        ORDER BY drop_ts DESC
        LIMIT 1
        """,
        (now_ts, now_ts),
    ).fetchone()


def set_play_enabled(conn: sqlite3.Connection, puzzle_id: int, enabled: bool) -> int:
    cur = conn.execute(
        "UPDATE puzzles SET play_enabled = ? WHERE id = ?",
        (1 if enabled else 0, puzzle_id),
    )
    return cur.rowcount


def next_day_number(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT MAX(day) AS d FROM puzzles").fetchone()
    return (row["d"] or 0) + 1


def mark_revealed(conn: sqlite3.Connection, puzzle_id: int) -> None:
    conn.execute("UPDATE puzzles SET revealed = 1 WHERE id = ?", (puzzle_id,))


def mark_paid_out(conn: sqlite3.Connection, puzzle_id: int) -> None:
    conn.execute("UPDATE puzzles SET paid_out = 1 WHERE id = ?", (puzzle_id,))


# ---------- guess ops ----------


def record_guess(
    conn: sqlite3.Connection, puzzle_id: int, user_id: int, guess: str, ts: int
) -> bool:
    """Returns True if a new guess was inserted (one per user per puzzle)."""
    try:
        conn.execute(
            """
            INSERT INTO guesses (puzzle_id, user_id, guess, guessed_at)
            VALUES (?, ?, ?, ?)
            """,
            (puzzle_id, user_id, guess, ts),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def correct_guessers(conn: sqlite3.Connection, puzzle_id: int, answer: str) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT g.user_id, g.guessed_at, p.handle, p.payout_wallet
        FROM guesses g
        JOIN players p USING (user_id)
        WHERE g.puzzle_id = ? AND g.guess = ?
        ORDER BY g.guessed_at ASC
        """,
        (puzzle_id, answer),
    ).fetchall()


def apply_scoring(
    conn: sqlite3.Connection, puzzle_id: int, correct_user_ids: set[int], all_user_ids: set[int], ts: int
) -> None:
    # Bump played_count for everyone who guessed, and adjust streak.
    for uid in all_user_ids:
        was_correct = uid in correct_user_ids
        if was_correct:
            conn.execute(
                """
                UPDATE players
                SET played_count  = played_count + 1,
                    correct_count = correct_count + 1,
                    streak        = streak + 1,
                    points        = points + 10,
                    last_played_at = ?
                WHERE user_id = ?
                """,
                (ts, uid),
            )
        else:
            conn.execute(
                """
                UPDATE players
                SET played_count  = played_count + 1,
                    streak        = 0,
                    last_played_at = ?
                WHERE user_id = ?
                """,
                (ts, uid),
            )


# ---------- payout ops ----------


def insert_payout(
    conn: sqlite3.Connection,
    puzzle_id: int,
    user_id: int,
    amount: float,
    wallet: str | None,
    now_ts: int,
) -> None:
    status = "pending" if wallet else "unclaimed"
    conn.execute(
        """
        INSERT OR REPLACE INTO payouts (puzzle_id, user_id, amount, wallet, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (puzzle_id, user_id, amount, wallet, status, now_ts),
    )


def pending_payouts(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT * FROM payouts WHERE status = 'pending' ORDER BY created_at ASC"
    ).fetchall()


def mark_payout_sent(conn: sqlite3.Connection, puzzle_id: int, user_id: int, sig: str) -> None:
    conn.execute(
        """
        UPDATE payouts
        SET tx_signature = ?, status = 'sent'
        WHERE puzzle_id = ? AND user_id = ?
        """,
        (sig, puzzle_id, user_id),
    )


# ---------- chipin ops ----------


def insert_chipin(
    conn: sqlite3.Connection,
    tx_sig: str,
    from_wallet: str,
    handle: str | None,
    amount: float,
    ts: int,
) -> bool:
    try:
        conn.execute(
            """
            INSERT INTO chipins (tx_signature, from_wallet, handle, amount, received_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (tx_sig, from_wallet, handle, amount, ts),
        )
        return True
    except sqlite3.IntegrityError:
        return False


def top_chipins(conn: sqlite3.Connection, since_ts: int, limit: int = 10) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT from_wallet, COALESCE(handle, '') AS handle, SUM(amount) AS total
        FROM chipins
        WHERE received_at >= ?
        GROUP BY from_wallet
        ORDER BY total DESC
        LIMIT ?
        """,
        (since_ts, limit),
    ).fetchall()


def pool_balance(conn: sqlite3.Connection) -> float:
    """Sum of chip-ins minus sum of sent payouts (off-chain estimate)."""
    chipin_total = conn.execute("SELECT COALESCE(SUM(amount), 0) AS s FROM chipins").fetchone()["s"]
    paid_total = conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS s FROM payouts WHERE status = 'sent'"
    ).fetchone()["s"]
    return float(chipin_total) - float(paid_total)
