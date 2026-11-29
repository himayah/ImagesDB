"""VACUUM INTOの宛先パスにシングルクオートが含まれるだけでSQL構文エラーになる
欠陥の回帰テスト(コードレビューで発覚)。"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from imgdb.config import AppConfig
from imgdb.ops.backup import run_backup


def _make_cfg(tmp_path: Path) -> AppConfig:
    ssd_root = tmp_path / "ssd"
    (ssd_root / "db").mkdir(parents=True)
    (ssd_root / "index").mkdir(parents=True)
    conn = sqlite3.connect(str(ssd_root / "db" / "metadata.db"))
    conn.execute("CREATE TABLE t (x INTEGER)")
    conn.execute("INSERT INTO t VALUES (1)")
    conn.commit()
    conn.close()
    return AppConfig(ssd_root=ssd_root)


def test_backup_to_destination_with_apostrophe(tmp_path):
    cfg = _make_cfg(tmp_path)
    dest = tmp_path / "O'Brien's Backup"

    result = run_backup(cfg, dest, tier=1)

    assert "metadata.db" in result.files
    assert (dest / "metadata.db").exists()
    conn = sqlite3.connect(str(dest / "metadata.db"))
    assert conn.execute("SELECT x FROM t").fetchone() == (1,)
    conn.close()
