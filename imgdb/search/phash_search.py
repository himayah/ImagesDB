"""近似重複検出(pHashのHamming距離総当たり、実機実測で1000万件規模でも約34ms、基本設計書18章)。"""
from __future__ import annotations

import numpy as np

from imgdb.db.metadata import MetadataDB
from imgdb.search.query import SearchQuery, SearchResult, _to_result


def _hex_to_bits(hex_str: str) -> np.ndarray:
    value = int(hex_str, 16)
    return np.array([int(b) for b in format(value, "0{}b".format(len(hex_str) * 4))], dtype=np.uint8)


def run_phash_search(q: SearchQuery, meta_db: MetadataDB, max_distance: int = 8) -> list[SearchResult]:
    rows = meta_db.conn.execute(
        "SELECT * FROM files WHERE canonical_file_id IS NULL AND phash IS NOT NULL AND status != 'deleted'"
    ).fetchall()
    if not rows:
        return []

    query_bits = _hex_to_bits(q.phash)
    results: list[tuple[int, object]] = []
    for row in rows:
        try:
            bits = _hex_to_bits(row["phash"])
        except ValueError:
            continue
        if bits.shape != query_bits.shape:
            continue
        distance = int(np.count_nonzero(bits != query_bits))
        if distance <= max_distance:
            results.append((distance, row))

    results.sort(key=lambda t: t[0])
    return [
        _to_result(row, float(distance), "hamming_distance", meta_db)
        for distance, row in results[: q.top_k]
    ]
