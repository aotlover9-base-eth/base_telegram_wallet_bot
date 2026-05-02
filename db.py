import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Optional


DB_PATH = Path(__file__).resolve().parent / "wallets.sqlite3"


@contextmanager
def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with get_conn() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS wallets (
                user_id INTEGER PRIMARY KEY,
                address TEXT NOT NULL,
                encrypted_privkey TEXT NOT NULL,
                encrypted_mnemonic TEXT NOT NULL,
                created_at DATETIME DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS user_settings (
                user_id INTEGER PRIMARY KEY,
                passphrase_hash TEXT,
                slippage_bps INTEGER NOT NULL DEFAULT 50,
                gas_priority TEXT NOT NULL DEFAULT 'normal',
                FOREIGN KEY(user_id) REFERENCES wallets(user_id)
            )
            """
        )


def get_wallet(user_id: int) -> Optional[sqlite3.Row]:
    with get_conn() as conn:
        return conn.execute(
            "SELECT user_id, address, encrypted_privkey, encrypted_mnemonic, created_at FROM wallets WHERE user_id = ?",
            (user_id,),
        ).fetchone()


def upsert_wallet(user_id: int, address: str, encrypted_privkey: str, encrypted_mnemonic: str) -> None:
    with get_conn() as conn:
        conn.execute(
            """
            INSERT INTO wallets (user_id, address, encrypted_privkey, encrypted_mnemonic)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                address = excluded.address,
                encrypted_privkey = excluded.encrypted_privkey,
                encrypted_mnemonic = excluded.encrypted_mnemonic,
                created_at = CURRENT_TIMESTAMP
            """,
            (user_id, address, encrypted_privkey, encrypted_mnemonic),
        )
        conn.execute(
            """
            INSERT INTO user_settings (user_id)
            VALUES (?)
            ON CONFLICT(user_id) DO NOTHING
            """,
            (user_id,),
        )


def get_settings(user_id: int) -> sqlite3.Row:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT user_id, passphrase_hash, slippage_bps, gas_priority FROM user_settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        if row:
            return row
        conn.execute("INSERT INTO user_settings (user_id) VALUES (?)", (user_id,))
        return conn.execute(
            "SELECT user_id, passphrase_hash, slippage_bps, gas_priority FROM user_settings WHERE user_id = ?",
            (user_id,),
        ).fetchone()


def update_setting(user_id: int, field: str, value: Any) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO user_settings (user_id) VALUES (?) ON CONFLICT(user_id) DO NOTHING",
            (user_id,),
        )
        if field == "passphrase_hash":
            conn.execute("UPDATE user_settings SET passphrase_hash = ? WHERE user_id = ?", (value, user_id))
        elif field == "slippage_bps":
            conn.execute("UPDATE user_settings SET slippage_bps = ? WHERE user_id = ?", (value, user_id))
        elif field == "gas_priority":
            conn.execute("UPDATE user_settings SET gas_priority = ? WHERE user_id = ?", (value, user_id))
        else:
            raise ValueError("Unsupported settings field")


def get_encrypted_mnemonic(user_id: int) -> Optional[str]:
    with get_conn() as conn:
        row = conn.execute(
            "SELECT encrypted_mnemonic FROM wallets WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        return row["encrypted_mnemonic"] if row else None
