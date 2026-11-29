"""メタデータ検索(ファイル名/パスはFTS5、日付・カメラ・ドライブ等はSQL、基本設計書9章)。"""
from __future__ import annotations

from imgdb.db.metadata import MetadataDB
from imgdb.search.query import SearchQuery, SearchResult, _to_result


def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]:
    filters = q.meta_filters or {}
    conditions = ["f.status != 'deleted'"]
    params: list = []

    name_like = filters.get("name_like")
    if name_like:
        rows = meta_db.conn.execute(
            "SELECT f.* FROM files f JOIN files_fts ON files_fts.rowid = f.file_id "
            "WHERE files_fts MATCH ? AND f.status != 'deleted'", (name_like,)
        ).fetchall()
    else:
        if filters.get("date_from"):
            conditions.append("f.exif_taken_at >= ?")
            params.append(filters["date_from"])
        if filters.get("date_to"):
            conditions.append("f.exif_taken_at <= ?")
            params.append(filters["date_to"])
        if filters.get("camera"):
            conditions.append("f.exif_camera LIKE ?")
            params.append(f"%{filters['camera']}%")
        if filters.get("drive_label"):
            conditions.append("d.label = ?")
            params.append(filters["drive_label"])
        sql = (
            "SELECT f.* FROM files f JOIN drives d ON d.drive_id = f.drive_id "
            f"WHERE {' AND '.join(conditions)} ORDER BY f.exif_taken_at DESC LIMIT ?"
        )
        rows = meta_db.conn.execute(sql, (*params, q.top_k)).fetchall()

    results = [_to_result(row, None, "none", meta_db) for row in rows[: q.top_k]]
    return results
