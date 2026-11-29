"""review_missing / confirm_delete / check_consistency / gc_thumbnails(詳細設計書8.7章・6章・7章)。
対話的な確認プロンプトは一切使わない。"""
from __future__ import annotations

import numpy as np

from imgdb.db.metadata import FileRecord, MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.vectorindex.base import VectorIndexBackend


def review_missing(db: MetadataDB, retention_days: int) -> list[FileRecord]:
    """status='missing' かつ 保持期間超過の行を列挙するだけ。読み取りのみ。"""
    return db.list_missing(retention_days)


def _delete_file(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend, file_id: int) -> None:
    """詳細設計書7章のdelete_file()。canonical行をdeletedにする前に、同一content_hashを
    持つactiveな行が他に残っていないか必ず確認する(資産ロスト防止、Rev.2 Critical-2対応)。"""
    row = db.get_file(file_id)
    if row is None:
        return
    canonical_id = row.canonical_file_id or row.file_id
    if row.file_id == canonical_id:
        siblings = db.find_active_duplicates(canonical_id, exclude_file_id=file_id)
        if siblings:
            new_canonical = min(siblings, key=lambda r: r.created_at)
            db.promote_canonical(new_canonical.file_id)
        else:
            thumb_db.delete(row.content_hash)
            index.remove(np.array([canonical_id], dtype="int64"))
    db.set_status(file_id, "deleted")


def delete_drive(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend, drive_id: int,
                  execute: bool) -> dict:
    """ドライブ/フォルダの登録を取り消し、そのドライブからスキャンされたデータを
    DBから完全に削除する(詳細設計書Rev.13)。execute=False(既定)はdry-runで
    対象件数だけを返す。個々のファイルの削除は_delete_file()にそのまま委譲する:
    他ドライブの重複ファイルがこのドライブのcanonical行を参照していた場合、
    _delete_file()が資産ロスト防止のため自動的にcanonicalを昇格させる
    (Rev.2 Critical-2と同じ経路をそのまま再利用する)。"""
    file_ids = db.list_file_ids_by_drive(drive_id)
    if not execute:
        return {"file_count": len(file_ids)}
    for file_id in file_ids:
        _delete_file(db, thumb_db, index, file_id)
    db.purge_drive(drive_id)
    return {"file_count": len(file_ids)}


def confirm_delete(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend, *,
                    file_ids: list[int] | None, all_reviewed: bool, retention_days: int,
                    execute: bool) -> list[int]:
    """execute=False(既定)は対象になる行の一覧を返すだけで何も変更しない(dry-run)。
    execute=Trueの時のみ実際にdeletedへ遷移させる。"""
    if all_reviewed:
        targets = [r.file_id for r in db.list_missing(retention_days)]
    else:
        targets = list(file_ids or [])

    if not execute:
        return targets

    for fid in targets:
        _delete_file(db, thumb_db, index, fid)
    return targets


def check_consistency(db: MetadataDB, thumb_db: ThumbnailDB) -> dict:
    """孤立サムネイル・孤立メタデータの検出のみ(自動削除・自動修復はしない)。"""
    thumb_hashes = thumb_db.all_content_hashes()
    rows = db.conn.execute("SELECT content_hash FROM files WHERE canonical_file_id IS NULL "
                            "AND status != 'deleted'").fetchall()
    meta_hashes = {r["content_hash"] for r in rows}

    orphaned_thumbnails = sorted(thumb_hashes - meta_hashes)

    orphaned_metadata_rows = db.conn.execute(
        "SELECT file_id, content_hash FROM files WHERE canonical_file_id IS NULL "
        "AND vector_synced = 1 AND status != 'deleted'"
    ).fetchall()
    orphaned_metadata = [r["file_id"] for r in orphaned_metadata_rows if r["content_hash"] not in thumb_hashes]

    return {"orphaned_thumbnails": orphaned_thumbnails, "orphaned_metadata": orphaned_metadata}


def gc_thumbnails(db: MetadataDB, thumb_db: ThumbnailDB) -> int:
    """check_consistencyで検出される孤立サムネイルを明示的に削除する。削除件数を返す。"""
    result = check_consistency(db, thumb_db)
    for content_hash in result["orphaned_thumbnails"]:
        thumb_db.delete(content_hash)
    thumb_db.incremental_vacuum()
    return len(result["orphaned_thumbnails"])
