"""メタデータ検索(ファイル名/パスはFTS5、日付・カメラ・ドライブ等はSQL、基本設計書9章)。"""
from __future__ import annotations

from imgdb.db.metadata import MetadataDB
from imgdb.search.query import SearchQuery, SearchResult, _to_result


def _range_condition(column: str, cond: dict | None) -> tuple[str | None, list]:
    """幅・高さ・ファイルサイズの範囲条件をSQLへ変換する(cli.py _parse_range_exprが
    組み立てた{"op1","val1","logic","op2","val2"}を受け取る)。op1/op2は">="|"<="の
    いずれかに限定済み(_parse_range_exprの正規表現で検証済み)なのでそのままSQLへ
    埋め込んでよい(SQLインジェクションの懸念なし)。logicが無ければop1/val1のみの
    単一条件、"and"なら両方を満たす行(範囲の内側)、"or"ならいずれかを満たす行
    (範囲の外側、ANDでは表現できない)。"""
    if not cond:
        return None, []
    sql1 = f"{column} {cond['op1']} ?"
    if not cond.get("logic"):
        return sql1, [cond["val1"]]
    sql2 = f"{column} {cond['op2']} ?"
    combinator = "AND" if cond["logic"] == "and" else "OR"
    return f"({sql1} {combinator} {sql2})", [cond["val1"], cond["val2"]]


def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]:
    filters = q.meta_filters or {}
    # name_likeも含め、指定された項目はすべてANDで組み合わせられる(以前はname_like指定時
    # 他の項目が無視されていたが、GUI/CLIの利用者向け説明文が「いくつでも組み合わせられる」
    # と謳っていたため実装側の不備として修正、基本設計書21章とは無関係の通常の不具合修正)。
    conditions = ["f.status != 'deleted'"]
    params: list = []
    joins = "FROM files f JOIN drives d ON d.drive_id = f.drive_id"

    name_like = filters.get("name_like")
    if name_like:
        joins += " JOIN files_fts ON files_fts.rowid = f.file_id"
        conditions.append("files_fts MATCH ?")
        params.append(name_like)
    caption_like = filters.get("caption_like")
    caption_uses_fts = False
    if caption_like:
        # files_caption_ftsのtrigramトークナイザは3文字未満のMATCH問い合わせに対して
        # 常に0件を返す仕様(トライグラムが1つも作れないため)。1〜2文字の検索語も
        # 日本語では珍しくないため、その場合だけLIKEへフォールバックする
        # (captionはfiles本体の列なのでJOIN無しでそのまま絞り込める)。
        if len(caption_like) >= 3:
            joins += " JOIN files_caption_fts ON files_caption_fts.rowid = f.file_id"
            conditions.append("files_caption_fts MATCH ?")
            params.append(caption_like)
            caption_uses_fts = True
        else:
            conditions.append("f.caption_ja LIKE ?")
            params.append(f"%{caption_like}%")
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
    for column, key in [("f.width", "width"), ("f.height", "height"), ("f.size_bytes", "size")]:
        sql_cond, cond_params = _range_condition(column, filters.get(key))
        if sql_cond:
            conditions.append(sql_cond)
            params.extend(cond_params)

    # name_like/caption_like(FTS利用時)指定時はFTSのマッチ順、未指定時は撮影日時の新しい順
    # (従来の挙動を維持。caption_likeがLIKEフォールバックの場合はFTSのrowid順ではないため対象外)
    order = "" if (name_like or caption_uses_fts) else " ORDER BY f.exif_taken_at DESC"
    # LIMITが無いと、多くのファイルにマッチする条件(例: よくある単語)で検索した際、
    # 一致する行を全件メモリに読み込んでからPython側でtop_k件に切り詰めることになる
    # (コードレビューで発覚)。SQL側でLIMITし、不要な行を読み込まないようにする
    sql = f"SELECT f.* {joins} WHERE {' AND '.join(conditions)}{order} LIMIT ?"
    rows = meta_db.conn.execute(sql, (*params, q.top_k)).fetchall()

    drive_label_cache: dict[int, str] = {}
    dup_count_cache: dict[int, int] = {}
    full_path_cache: dict[int, str | None] = {}
    results = [
        _to_result(row, None, "none", meta_db,
                   drive_label_cache=drive_label_cache, dup_count_cache=dup_count_cache,
                   full_path_cache=full_path_cache)
        for row in rows[: q.top_k]
    ]
    return results
