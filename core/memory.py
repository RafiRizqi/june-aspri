"""Manajemen memori percakapan June menggunakan SQLite dan log Markdown harian."""

from __future__ import annotations

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

from core.config import DB_PATH, HISTORY_LIMIT, LOGS_DIR

logger = logging.getLogger(__name__)

VALID_ROLES = ("user", "model")


class Memory:
    """Menyimpan riwayat percakapan di SQLite dan mencatat log harian Markdown."""

    def __init__(self, db_path: Path = DB_PATH, logs_dir: Path = LOGS_DIR) -> None:
        self.db_path = Path(db_path)
        self.logs_dir = Path(logs_dir)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self.db_path, timeout=10.0)

    def _init_db(self) -> None:
        with closing(self._connect()) as conn, conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS conversations (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    role TEXT NOT NULL CHECK(role IN ('user', 'model')),
                    content TEXT NOT NULL,
                    created_at TEXT NOT NULL
                )
                """
            )
        logger.debug("Database memori siap di %s", self.db_path)

    def add_message(self, role: str, content: str) -> int:
        """Simpan satu pesan ke SQLite dan catat ke file Markdown harian."""
        if role not in VALID_ROLES:
            raise ValueError(f"Role tidak valid: {role!r}. Harus salah satu dari {VALID_ROLES}.")

        cleaned = content.strip()
        if not cleaned:
            raise ValueError("Konten pesan tidak boleh kosong.")

        now = datetime.now()
        created_at = now.isoformat(timespec="seconds")

        with closing(self._connect()) as conn, conn:
            cursor = conn.execute(
                "INSERT INTO conversations (role, content, created_at) VALUES (?, ?, ?)",
                (role, cleaned, created_at),
            )
            row_id = int(cursor.lastrowid)

        self._append_to_daily_log(role=role, content=cleaned, timestamp=now)
        return row_id

    def _append_to_daily_log(self, role: str, content: str, timestamp: datetime) -> None:
        """Tambahkan entri percakapan ke logs/YYYY-MM-DD.md."""
        date_str = timestamp.strftime("%Y-%m-%d")
        time_str = timestamp.strftime("%H:%M:%S")
        log_file = self.logs_dir / f"{date_str}.md"
        speaker = "User" if role == "user" else "June"

        is_new = not log_file.exists() or log_file.stat().st_size == 0
        with log_file.open("a", encoding="utf-8") as handle:
            if is_new:
                handle.write(f"# Log Percakapan June - {date_str}\n\n")
            handle.write(f"**[{time_str}] {speaker}:** {content}\n\n")

    def get_recent_history(self, limit: int = HISTORY_LIMIT) -> list[dict[str, str]]:
        """Ambil riwayat percakapan terbaru secara kronologis (lama ke baru)."""
        if limit <= 0:
            return []

        with closing(self._connect()) as conn, conn:
            rows = conn.execute(
                """
                SELECT role, content
                FROM conversations
                ORDER BY id DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()

        rows.reverse()
        return [{"role": str(role), "content": str(content)} for role, content in rows]

    def clear_history(self) -> None:
        """Hapus riwayat percakapan aktif di SQLite tanpa menghapus file log harian."""
        with closing(self._connect()) as conn, conn:
            conn.execute("DELETE FROM conversations")
        logger.info("Riwayat percakapan di SQLite telah dibersihkan.")
