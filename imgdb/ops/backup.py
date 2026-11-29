"""run_backup(VACUUM INTOによるオンラインバックアップ、詳細設計書8.7章Rev.8)。"""
from __future__ import annotations

import datetime as dt
import os
import shutil
import sqlite3
from contextlib import suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from imgdb.config import AppConfig


@dataclass
class BackupResult:
    dest: Path
    tier: str
    finished_at: str
    files: list[str]


def _vacuum_into_atomic(src_db: Path, dest_final: Path) -> None:
    """VACUUM INTOは出力先が既に存在するとエラーになる仕様のため、tmp名へ
    VACUUM INTOしてから os.replace で正式名へ置き換える(Rev.8)。前回の中断で
    残ったtmpファイルがあれば無条件に削除してからやり直す。"""
    tmp_path = dest_final.with_suffix(dest_final.suffix + ".tmp")
    with suppress(OSError):
        os.remove(tmp_path)
    conn = sqlite3.connect(str(src_db))
    try:
        # f-stringでパスをSQLリテラルに埋め込むと、パスにシングルクオートが含まれる
        # (例: "O'Brien"のようなフォルダ名)だけでSQL構文エラーになる(コードレビューで
        # 発覚・実機で再現確認済み)。バインドパラメータを使えばこの問題が無い
        conn.execute("VACUUM INTO ?", (str(tmp_path),))
    finally:
        conn.close()
    os.replace(tmp_path, dest_final)


def _copy_atomic(src: Path, dest_final: Path) -> None:
    tmp_path = dest_final.with_suffix(dest_final.suffix + ".tmp")
    with suppress(OSError):
        os.remove(tmp_path)
    shutil.copy2(src, tmp_path)
    os.replace(tmp_path, dest_final)


def run_backup(cfg: AppConfig, dest: Path, tier: Literal[1, 2, "all"] = 1) -> BackupResult:
    """Tier1: metadata.db(VACUUM INTO)+index/のスナップショット・vectors.wal(コピー)。
    Tier2/all: thumbnails.dbも同様にVACUUM INTOでコピーする。"""
    dest.mkdir(parents=True, exist_ok=True)
    files: list[str] = []

    _vacuum_into_atomic(cfg.metadata_db_path, dest / "metadata.db")
    files.append("metadata.db")

    dest_index = dest / "index"
    dest_index.mkdir(parents=True, exist_ok=True)
    if cfg.index_dir.exists():
        for item in cfg.index_dir.iterdir():
            if item.is_file() and item.name != "imgdb.lock":
                _copy_atomic(item, dest_index / item.name)
                files.append(f"index/{item.name}")

    if tier in (2, "all"):
        _vacuum_into_atomic(cfg.thumbnails_db_path, dest / "thumbnails.db")
        files.append("thumbnails.db")

    return BackupResult(
        dest=dest, tier=str(tier),
        finished_at=dt.datetime.now(dt.timezone.utc).isoformat(), files=files,
    )
