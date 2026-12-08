"""search/*.pyの回帰テスト(コードレビューで見つかったphash距離計算のベクトル化・
drive_label/重複件数キャッシュの導入が、元の挙動を変えていないことの確認)。"""
from __future__ import annotations

from pathlib import Path

import pytest

from imgdb.cli import _parse_range_expr
from imgdb.db.metadata import MetadataDB
from imgdb.search.meta_search import run_meta_search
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


def make_stat(tmp_path, name, size=1):
    p = tmp_path / name
    p.write_bytes(b"x" * size)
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


@pytest.mark.parametrize(
    "expr, expected",
    [
        (">=72", {"op1": ">=", "val1": 72.0, "logic": None, "op2": None, "val2": None}),
        ("<=72", {"op1": "<=", "val1": 72.0, "logic": None, "op2": None, "val2": None}),
        (">=72 and <=144", {"op1": ">=", "val1": 72.0, "logic": "and", "op2": "<=", "val2": 144.0}),
        ("<=72 or >=144", {"op1": "<=", "val1": 72.0, "logic": "or", "op2": ">=", "val2": 144.0}),
        (" >= 72.5 AND <= 144 ", {"op1": ">=", "val1": 72.5, "logic": "and", "op2": "<=", "val2": 144.0}),
    ],
)
def test_parse_range_expr_accepts_valid_expressions(expr, expected):
    assert _parse_range_expr(expr) == expected


@pytest.mark.parametrize("expr", ["", "72", ">72", ">=72 xor <=144", ">=72 and", ">= and <=144"])
def test_parse_range_expr_rejects_invalid_expressions(expr):
    import argparse

    with pytest.raises(argparse.ArgumentTypeError):
        _parse_range_expr(expr)


def test_run_meta_search_filters_by_width_height_and_size(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)

    small = make_stat(tmp_path, "small.jpg", size=10)
    small_id = db.insert_file(drive_id, "small.jpg", small, "blake3:small", None)
    db.update_feature_result(small_id, None, 100, 200, {})

    big = make_stat(tmp_path, "big.jpg", size=10_000)
    big_id = db.insert_file(drive_id, "big.jpg", big, "blake3:big", None)
    db.update_feature_result(big_id, None, 4000, 3000, {})

    # 横(width)のみの下限(以上)
    q = SearchQuery(meta_filters={"width": _parse_range_expr(">=1000")}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["big.jpg"]

    # 縦(height)の上限(以下)
    q = SearchQuery(meta_filters={"height": _parse_range_expr("<=1000")}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["small.jpg"]

    # ファイルサイズの下限(以上)
    q = SearchQuery(meta_filters={"size": _parse_range_expr(">=1000")}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["big.jpg"]

    # 複数の次元を組み合わせたAND(どちらにも一致しない範囲)
    q = SearchQuery(
        meta_filters={"width": _parse_range_expr(">=1000"), "height": _parse_range_expr("<=1000")}, top_k=10
    )
    assert run_meta_search(q, db) == []

    # 同じ次元内でのAND(範囲の内側): 幅50〜200の範囲に入るのはsmall.jpg(100)のみ、big.jpg(4000)は入らない
    q = SearchQuery(meta_filters={"width": _parse_range_expr(">=50 and <=200")}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["small.jpg"]

    # 同じ次元内でのOR(範囲の外側): 幅50〜200の範囲の外に出るのはbig.jpg(4000)のみ、small.jpg(100)は範囲内なので外れる
    q = SearchQuery(meta_filters={"width": _parse_range_expr("<=50 or >=201")}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["big.jpg"]


def test_run_meta_search_combines_name_like_with_other_filters(db, tmp_path):
    """以前はname_like指定時に他の条件(camera等)が無視されていた(利用者向け説明文は
    「組み合わせられる」としていたため、実装側の不備として修正)。"""
    drive_id = db.register_drive("{g}", "D", 1)

    canon_id = db.insert_file(drive_id, "photo_canon.jpg", make_stat(tmp_path, "photo_canon.jpg"),
                               "blake3:canon", None)
    db.update_feature_result(canon_id, None, None, None, {"camera": "Canon"})
    sony_id = db.insert_file(drive_id, "photo_sony.jpg", make_stat(tmp_path, "photo_sony.jpg"),
                              "blake3:sony", None)
    db.update_feature_result(sony_id, None, None, None, {"camera": "Sony"})

    q = SearchQuery(meta_filters={"name_like": "photo", "camera": "Canon"}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["photo_canon.jpg"]


def test_run_meta_search_filters_by_caption_like(db, tmp_path):
    """Phase6。VLMが生成した日本語説明文(caption_ja)に対するtrigram全文検索
    (3文字以上のクエリ)。"""
    drive_id = db.register_drive("{g}", "D", 1)

    dog_id = db.insert_file(drive_id, "a.jpg", make_stat(tmp_path, "a.jpg"), "blake3:dog", None)
    db.update_caption(dog_id, "海辺で犬が走っている写真です。", "test-model")
    cat_id = db.insert_file(drive_id, "b.jpg", make_stat(tmp_path, "b.jpg"), "blake3:cat", None)
    db.update_caption(cat_id, "部屋の中で猫が眠っている写真です。", "test-model")

    q = SearchQuery(meta_filters={"caption_like": "海辺で"}, top_k=10)
    results = run_meta_search(q, db)
    assert [r.rel_path for r in results] == ["a.jpg"]
    assert results[0].caption_ja == "海辺で犬が走っている写真です。"


def test_run_meta_search_caption_like_falls_back_to_like_for_short_queries(db, tmp_path):
    """trigramトークナイザは3文字未満のMATCH問い合わせで常に0件を返す仕様のため、
    1〜2文字の検索語(日本語では珍しくない)はLIKEへフォールバックする(meta_search.py)。"""
    drive_id = db.register_drive("{g}", "D", 1)

    dog_id = db.insert_file(drive_id, "a.jpg", make_stat(tmp_path, "a.jpg"), "blake3:dog", None)
    db.update_caption(dog_id, "海辺で犬が走っている写真です。", "test-model")
    cat_id = db.insert_file(drive_id, "b.jpg", make_stat(tmp_path, "b.jpg"), "blake3:cat", None)
    db.update_caption(cat_id, "部屋の中で猫が眠っている写真です。", "test-model")

    q = SearchQuery(meta_filters={"caption_like": "犬"}, top_k=10)
    assert [r.rel_path for r in run_meta_search(q, db)] == ["a.jpg"]
