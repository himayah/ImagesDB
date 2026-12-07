"""近似重複検出(pHashのHamming距離総当たり、実機実測で1000万件規模でも約34ms、基本設計書18章)。"""
from __future__ import annotations

import numpy as np

from imgdb.db.metadata import MetadataDB
from imgdb.search.query import SearchQuery, SearchResult, _to_result


def _hex_to_bits(hex_str: str) -> np.ndarray:
    # 元はint(hex_str, 16)->format(...,"b")->1文字ずつPythonのリスト内包表記で
    # 変換していたが、これだと総当たり対象の行数分だけ純Pythonのループが走る
    # (基本設計書18章が「1000万件規模でも約34ms」と記載するのは、この後のHamming距離
    # 計算をベクトル化した場合の実測値であり、変換自体がPythonループのままではその
    # 前提が成立しない。コードレビューで発覚)。bytes.fromhex+np.unpackbitsで
    # ベクトル化する(有効なphash文字列(偶数桁)に対しては同じビット列になる)
    return np.unpackbits(np.frombuffer(bytes.fromhex(hex_str), dtype=np.uint8))


def run_phash_search(q: SearchQuery, meta_db: MetadataDB, max_distance: int = 8) -> list[SearchResult]:
    rows = meta_db.conn.execute(
        "SELECT * FROM files WHERE canonical_file_id IS NULL AND phash IS NOT NULL AND status != 'deleted'"
    ).fetchall()
    if not rows:
        return []

    query_bits = _hex_to_bits(q.phash)
    valid_rows = []
    bit_rows = []
    for row in rows:
        try:
            bits = _hex_to_bits(row["phash"])
        except ValueError:
            continue
        if bits.shape != query_bits.shape:
            continue
        valid_rows.append(row)
        bit_rows.append(bits)
    if not valid_rows:
        return []

    # 1行ずつではなく全行まとめてXOR+popcountするので、行数が増えてもPython側の
    # ループは発生しない
    distances = np.count_nonzero(np.array(bit_rows) != query_bits, axis=1)
    matches = [(int(d), row) for d, row in zip(distances, valid_rows) if d <= max_distance]
    matches.sort(key=lambda t: t[0])

    drive_label_cache: dict[int, str] = {}
    dup_count_cache: dict[int, int] = {}
    full_path_cache: dict[int, str | None] = {}
    return [
        _to_result(row, float(distance), "hamming_distance", meta_db,
                   drive_label_cache=drive_label_cache, dup_count_cache=dup_count_cache,
                   full_path_cache=full_path_cache)
        for distance, row in matches[: q.top_k]
    ]
