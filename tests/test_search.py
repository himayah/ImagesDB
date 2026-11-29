"""search/*.pyの回帰テスト(コードレビューで見つかったphash距離計算のベクトル化・
drive_label/重複件数キャッシュの導入が、元の挙動を変えていないことの確認)。"""
from __future__ import annotations

from pathlib import Path

import pytest

from imgdb.db.metadata import MetadataDB
from imgdb.search.phash_search import _hex_to_bits, run_phash_search
from imgdb.search.query import SearchQuery


def _old_hex_to_bits(hex_str: str):
    import numpy as np

    value = int(hex_str, 16)
    return np.array([int(b) for b in format(value, "0{}b".format(len(hex_str) * 4))], dtype=np.uint8)


@pytest.mark.parametrize("hex_str", ["0000000000000000", "ffffffffffffffff", "a1b2c3d4e5f60718", "0102030405060708"])
def test_hex_to_bits_matches_old_implementation(hex_str):
    import numpy as np

    assert np.array_equal(_hex_to_bits(hex_str), _old_hex_to_bits(hex_str))


@pytest.fixture
def db(tmp_path):
    with MetadataDB(tmp_path / "metadata.db") as d:
        yield d


def make_stat(tmp_path, name):
    p = tmp_path / name
    p.write_bytes(b"x")
    return p.stat()


def test_run_phash_search_orders_by_distance_and_respects_max_distance(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)

    # query = all zeros; distance from each candidate = popcount of its hex value
    query_hex = "0000000000000000"
    near_hex = "0000000000000001"  # distance 1
    far_hex = "00000000000000ff"  # distance 8
    too_far_hex = "ffffffffffffffff"  # distance 64

    for name, phash in [("near.jpg", near_hex), ("far.jpg", far_hex), ("toofar.jpg", too_far_hex)]:
        stat = make_stat(tmp_path, name)
        fid = db.insert_file(drive_id, name, stat, f"blake3:{name}", None)
        db.update_feature_result(fid, phash, 100, 100, {})

    q = SearchQuery(phash=query_hex, top_k=10)
    results = run_phash_search(q, db, max_distance=8)

    assert [r.rel_path for r in results] == ["near.jpg", "far.jpg"]
    assert results[0].score == 1.0
    assert results[1].score == 8.0


def test_run_phash_search_empty_when_no_canonical_rows(db):
    q = SearchQuery(phash="0000000000000000", top_k=10)
    assert run_phash_search(q, db, max_distance=8) == []
