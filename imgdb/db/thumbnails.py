"""thumbnails.db CRUD(詳細設計書3章・6章)。キーはcontent_hash。"""
from __future__ import annotations

import sqlite3
from importlib import resources
from pathlib import Path


class ThumbnailDB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        schema = resources.files("imgdb.db").joinpath("schema_thumbnails.sql").read_text(encoding="utf-8")
        self.conn.executescript(schema)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "ThumbnailDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def put(self, content_hash: str, data: bytes, format: str = "jpeg", long_edge: int = 256) -> None:
        """INSERT OR IGNORE(冪等。再試行時に同一content_hashが来ても安全、詳細設計書6章)。"""
        self.conn.execute(
            "INSERT OR IGNORE INTO thumbnails(content_hash, format, long_edge, data) VALUES (?, ?, ?, ?)",
            (content_hash, format, long_edge, data),
        )

    def get(self, content_hash: str) -> bytes | None:
        row = self.conn.execute("SELECT data FROM thumbnails WHERE content_hash = ?", (content_hash,)).fetchone()
        return row["data"] if row else None

    def exists(self, content_hash: str) -> bool:
        row = self.conn.execute("SELECT 1 FROM thumbnails WHERE content_hash = ?", (content_hash,)).fetchone()
        return row is not None

    def delete(self, content_hash: str) -> None:
        self.conn.execute("DELETE FROM thumbnails WHERE content_hash = ?", (content_hash,))

    def all_content_hashes(self) -> set[str]:
        rows = self.conn.execute("SELECT content_hash FROM thumbnails").fetchall()
        return {r["content_hash"] for r in rows}

    def incremental_vacuum(self) -> None:
        self.conn.execute("PRAGMA incremental_vacuum")
