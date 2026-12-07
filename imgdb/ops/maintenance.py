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


def _delete_file(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend, file_id: int,
                  pending_removals: list[int] | None = None) -> None:
    """詳細設計書7章のdelete_file()。canonical行をdeletedにする前に、同一content_hashを
    持つactiveな行が他に残っていないか必ず確認する(資産ロスト防止、Rev.2 Critical-2対応)。

    pending_removalsを渡すと、ベクトル削除を即座にindex.remove()するのではなく
    canonical_idをこのリストに積むだけにする(呼び出し側がまとめてバッチ削除する、
    詳細設計書Rev.15。faissのremove_idsは1件ずつ呼ぶより配列をまとめて渡す方が
    大幅に効率が良い)。

    すでにstatus='deleted'の行に対しても安全に(無害に)再実行できる: 既にcanonicalが
    昇格済みならcanonical_file_idがそちらを指しているため、このファイルをcanonicalとして
    扱う分岐には二度と入らない。"""
    row = db.get_file(file_id)
    if row is None:
        return
    canonical_id = row.canonical_file_id or row.file_id
    if row.file_id == canonical_id:
        siblings = db.find_active_duplicates(canonical_id, exclude_file_id=file_id)
        if siblings:
            # file_id最小を新canonicalにする(作成時刻ではなく決定的な基準。基本設計書
            # 21.3章: 複数人が独立に同じ結論に達せるようにするため。AUTOINCREMENT下でも
            # file_idは挿入順の連番なのでcreated_at基準と同じ結果になり、既存動作は変わらない)。
            new_canonical = min(siblings, key=lambda r: r.file_id)
            db.promote_canonical(new_canonical.file_id)
        else:
            thumb_db.delete(row.content_hash)
            if pending_removals is not None:
                pending_removals.append(canonical_id)
            else:
                index.remove(np.array([canonical_id], dtype="int64"))
    db.set_status(file_id, "deleted")


# 1件ずつ個別にコミット+ベクトル削除すると、大量のファイルを持つドライブの削除が
# 非常に遅くなる(コードレビューで発覚)。チャンクへまとめてコミット・ベクトル削除の
# 回数を大きく減らす一方、チャンクサイズを適度に小さく保つことで、途中で強制終了
# されても再処理範囲を最大この件数に限定する(ロバスト性との両立)。_delete_file()は
# 既に削除済みの行に対しても安全に再実行できるため、delete_drive/confirm_deleteを
# 中断後に同じ対象へ再実行するだけで安全に完了できる。
_DELETE_CHUNK_SIZE = 500


def _delete_files_in_chunks(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend,
                             file_ids: list[int]) -> None:
    for i in range(0, len(file_ids), _DELETE_CHUNK_SIZE):
        chunk = file_ids[i:i + _DELETE_CHUNK_SIZE]
        pending_removals: list[int] = []
        db.conn.execute("BEGIN")
        try:
            for file_id in chunk:
                _delete_file(db, thumb_db, index, file_id, pending_removals)
        except BaseException:
            db.conn.execute("ROLLBACK")
            raise
        else:
            db.conn.execute("COMMIT")
        if pending_removals:
            index.remove(np.array(pending_removals, dtype="int64"))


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
    _delete_files_in_chunks(db, thumb_db, index, file_ids)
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

    _delete_files_in_chunks(db, thumb_db, index, targets)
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
