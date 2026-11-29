"""差分判定(詳細設計書8.3章)。"""
from __future__ import annotations

import os
from enum import Enum, auto

from imgdb.db.metadata import FileRecord, MetadataDB


class DiffResult(Enum):
    UNCHANGED = auto()  # size/mtime完全一致 -> HDD読込なしでスキップ
    NEW = auto()
    TOUCHED = auto()     # mtimeのみ変化、content_hash再確認が必要
    MODIFIED = auto()    # content_hashも変化、フル再処理


def classify(existing: FileRecord | None, stat: os.stat_result) -> DiffResult:
    if existing is None:
        return DiffResult.NEW
    size_matches = existing.size_bytes == stat.st_size
    import datetime as dt
    existing_mtime = dt.datetime.fromisoformat(existing.mtime_utc)
    stat_mtime = dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc)
    if size_matches and abs((existing_mtime - stat_mtime).total_seconds()) < 1:
        return DiffResult.UNCHANGED
    return DiffResult.TOUCHED


def classify_after_hash(existing: FileRecord, new_content_hash: str) -> DiffResult:
    """TOUCHED(mtimeのみ変化)と判定された後、実際にcontent_hashを再計算した結果の確定判定。"""
    if existing.content_hash == new_content_hash:
        return DiffResult.UNCHANGED  # 内容は同じ、mtimeのみ更新
    return DiffResult.MODIFIED


def handle_diff(existing: FileRecord | None, stat: os.stat_result, db: MetadataDB) -> DiffResult:
    """classify()の結果に応じた呼び出し側ロジック。これが抜けていると
    「一度missingになったファイルが再検出されても activeに戻らない」というバグになる。"""
    result = classify(existing, stat)
    if existing is not None and existing.status == "missing" and result != DiffResult.NEW:
        db.set_status(existing.file_id, "active")  # missing_sinceも自動クリア
    return result
