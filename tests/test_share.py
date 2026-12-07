"""共有先への公開/チェックアウト(imgdb/ops/share.py)のテスト
(基本設計書21章・詳細設計書8.7章、Phase5、計画)。"""
from __future__ import annotations

from imgdb.config import AppConfig, SharingConfig
from imgdb.db.metadata import MetadataDB
from imgdb.ops.share import (
    ShareHistoryEntry,
    checkout_share,
    claim_seq,
    publish_share,
)


def make_stat(tmp_path, name, content=b"hello"):
    p = tmp_path / name
    p.write_bytes(content)
    return p.stat()


def _make_cfg(tmp_path, name) -> AppConfig:
    ssd_root = tmp_path / name
    (ssd_root / "db").mkdir(parents=True)
    (ssd_root / "index").mkdir(parents=True)
    # publish_share()はpublish_recheck_delay_seconds秒だけtime.sleep()するため、
    # テストを速く保つために既定の10秒より十分短い値にする。
    return AppConfig(ssd_root=ssd_root, sharing=SharingConfig(publish_recheck_delay_seconds=0.01))


def _entry(seq=1, base_seq=0, publisher_id="p") -> ShareHistoryEntry:
    return ShareHistoryEntry(seq=seq, base_seq=base_seq, publisher_id=publisher_id, published_at="2025-01-01T00:00:00")


def test_claim_seq_is_exclusive(tmp_path):
    dest = tmp_path / "dest"
    assert claim_seq(dest, 1, _entry(publisher_id="first")) is True
    assert claim_seq(dest, 1, _entry(publisher_id="second")) is False
    # 最初に書いた側の内容が保持されている(2回目の失敗した呼び出しで上書きされない)
    import json
    on_disk = json.loads((dest / "history" / "0000001.json").read_text(encoding="utf-8"))
    assert on_disk["publisher_id"] == "first"


def test_checkout_race_loser_adopts_winner_snapshot(tmp_path, monkeypatch):
    import imgdb.ops.share as share_mod

    cfg_a = _make_cfg(tmp_path, "a")
    config_a = tmp_path / "a_config.yaml"
    with MetadataDB(cfg_a.metadata_db_path) as db:
        db.mark_global_id_migrated()
        drive_id = db.register_drive("{guid-a}", "D", 1)
        db.insert_file(drive_id, "a1.jpg", make_stat(tmp_path, "a1.jpg"), "hash:A1", None)

    dest = tmp_path / "dest"
    checkout_share(cfg_a, config_a, dest)  # Aが空のdestへの初回チェックアウトに勝つ

    cfg_b = _make_cfg(tmp_path, "b")
    config_b = tmp_path / "b_config.yaml"
    with MetadataDB(cfg_b.metadata_db_path) as db:
        db.mark_global_id_migrated()

    # Bが_max_seqを見た時点ではまだ0だった(Aとほぼ同時にチェックアウトを試みた)状況を
    # 再現する: 最初の呼び出しだけ0を返し、以降は本物の値を返す。
    real_max_seq = share_mod._max_seq
    calls = {"n": 0}

    def fake_max_seq(d):
        calls["n"] += 1
        return 0 if calls["n"] == 1 else real_max_seq(d)

    monkeypatch.setattr(share_mod, "_max_seq", fake_max_seq)

    result_b = checkout_share(cfg_b, config_b, dest)
    assert result_b.seq == 1
    with MetadataDB(cfg_b.metadata_db_path) as db:
        # claim_seqに負けたため、destにある(Aの)スナップショットを採用できている
        assert len(db.find_by_content_hash("hash:A1")) == 1


def test_merge_scenarios_disjoint_partial_and_full_conflict(tmp_path):
    """複数プロファイルでのpublish: (1)非重複な追加は自動的にマージされる、
    (2)一部が競合する場合は競合分だけ除外して残りは公開される、(3)全てが競合する
    場合は何も公開されない。基本設計書21.4章のシナリオを一連の流れで確認する。"""
    from imgdb.config import load_config

    dest = tmp_path / "dest"

    # --- seed: 共有先を作る(1ファイルFを含む) ---
    cfg_seed = _make_cfg(tmp_path, "seed")
    config_seed = tmp_path / "seed_config.yaml"
    with MetadataDB(cfg_seed.metadata_db_path) as db:
        db.mark_global_id_migrated()
        drive_id = db.register_drive("{guid-seed}", "D", 1)
        f_id = db.insert_file(drive_id, "f.jpg", make_stat(tmp_path, "f.jpg"), "hash:F", None)
    checkout_share(cfg_seed, config_seed, dest)

    # --- AとBはそれぞれ同じ時点のdestをチェックアウトする ---
    cfg_a = _make_cfg(tmp_path, "a")
    config_a = tmp_path / "a_config.yaml"
    with MetadataDB(cfg_a.metadata_db_path) as db:
        db.mark_global_id_migrated()
    checkout_share(cfg_a, config_a, dest)
    cfg_a = load_config(config_a)

    cfg_b = _make_cfg(tmp_path, "b")
    config_b = tmp_path / "b_config.yaml"
    with MetadataDB(cfg_b.metadata_db_path) as db:
        db.mark_global_id_migrated()
    checkout_share(cfg_b, config_b, dest)
    cfg_b = load_config(config_b)

    # (1) Aは新しいファイルを追加してpublish -> 競合なく公開される
    with MetadataDB(cfg_a.metadata_db_path) as db:
        drive_a = db.register_drive("{guid-a}", "A", 1)
        db.insert_file(drive_a, "a1.jpg", make_stat(tmp_path, "a1.jpg"), "hash:A1", None)
    result = publish_share(cfg_a, dest)
    assert result.conflicting_hashes == [] and not result.nothing_published and not result.invalidated
    with MetadataDB(dest / "db" / "metadata.db") as db:
        assert len(db.find_by_content_hash("hash:A1")) == 1

    # (2) Bは既存ファイルFの状態を変える(Aがまだ触っていないためここでは競合しない)
    #     と同時に新しいファイルも追加してpublishする。
    with MetadataDB(cfg_b.metadata_db_path) as db:
        db.set_status(f_id, "missing")
        drive_b = db.register_drive("{guid-b}", "B", 1)
        db.insert_file(drive_b, "b1.jpg", make_stat(tmp_path, "b1.jpg"), "hash:B1", None)
    result = publish_share(cfg_b, dest)
    assert result.conflicting_hashes == [] and not result.nothing_published
    with MetadataDB(dest / "db" / "metadata.db") as db:
        assert db.get_file(f_id).status == "missing"
        assert len(db.find_by_content_hash("hash:B1")) == 1

    # --- AとBをdestの最新状態まで追従させ、再度ベースラインを揃える ---
    cfg_a2 = _make_cfg(tmp_path, "a2")
    config_a2 = tmp_path / "a2_config.yaml"
    with MetadataDB(cfg_a2.metadata_db_path) as db:
        db.mark_global_id_migrated()
    checkout_share(cfg_a2, config_a2, dest)
    cfg_a2 = load_config(config_a2)

    cfg_b2 = _make_cfg(tmp_path, "b2")
    config_b2 = tmp_path / "b2_config.yaml"
    with MetadataDB(cfg_b2.metadata_db_path) as db:
        db.mark_global_id_migrated()
    checkout_share(cfg_b2, config_b2, dest)
    cfg_b2 = load_config(config_b2)

    # Cもa2/b2と同じ時点のdestをチェックアウトする(a2/b2のpublishをまだ知らない)
    cfg_c = _make_cfg(tmp_path, "c")
    config_c = tmp_path / "c_config.yaml"
    with MetadataDB(cfg_c.metadata_db_path) as db:
        db.mark_global_id_migrated()
    checkout_share(cfg_c, config_c, dest)
    cfg_c = load_config(config_c)

    # (3) A2がFを削除状態にしてpublish -> 競合なく成功する
    with MetadataDB(cfg_a2.metadata_db_path) as db:
        db.set_status(f_id, "active")
    result = publish_share(cfg_a2, dest)
    assert result.conflicting_hashes == [] and not result.nothing_published
    with MetadataDB(dest / "db" / "metadata.db") as db:
        assert db.get_file(f_id).status == "active"

    # (4) B2は(A2のpublishを知らないまま)Fを別の状態へ変更し、かつ新しいファイルも
    #     追加してpublishする -> Fは競合として除外されるが、新しいファイルは公開される
    with MetadataDB(cfg_b2.metadata_db_path) as db:
        db.set_status(f_id, "deleted")
        drive_b2 = db.register_drive("{guid-b2}", "B2", 1)
        db.insert_file(drive_b2, "b2.jpg", make_stat(tmp_path, "b2.jpg"), "hash:B2", None)
    result = publish_share(cfg_b2, dest)
    assert result.conflicting_hashes == ["hash:F"]
    assert not result.nothing_published  # b2.jpgは公開されている
    with MetadataDB(dest / "db" / "metadata.db") as db:
        assert db.get_file(f_id).status == "active"  # A2の値が保たれ、B2のdeletedは反映されない
        assert len(db.find_by_content_hash("hash:B2")) == 1

    # (5) Cは(a2/b2のpublishをいずれも知らないまま)Fだけを別の状態へ変更してpublish
    #     する(新規追加は無い) -> 全てが競合するため何も公開されない
    with MetadataDB(cfg_c.metadata_db_path) as db:
        assert db.get_file(f_id).status == "missing"  # a2/b2と同じ時点のベースライン
        db.set_status(f_id, "deleted")  # ベースラインと異なる値へ変更(=「変化」として検出される)
    result = publish_share(cfg_c, dest)
    assert result.conflicting_hashes == ["hash:F"]
    assert result.nothing_published
    with MetadataDB(dest / "db" / "metadata.db") as db:
        assert db.get_file(f_id).status == "active"  # Cの変更は反映されていない
