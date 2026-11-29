"""scan_sessions進捗・再開(詳細設計書8.3章・10.2章)。"""
from __future__ import annotations

from imgdb.db.metadata import MetadataDB


def determine_scan_type(db: MetadataDB, drive_id: int, full: bool) -> str:
    """--fullが明示されていればfull。未指定ならそのドライブで過去にcompletedな
    scan_sessionが無ければ自動的にfull、あれば増分(incremental)とする(基本設計書8章)。"""
    if full:
        return "full"
    row = db.conn.execute(
        "SELECT 1 FROM scan_sessions WHERE drive_id = ? AND status = 'completed' LIMIT 1", (drive_id,)
    ).fetchone()
    return "incremental" if row else "full"
