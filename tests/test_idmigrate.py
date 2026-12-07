"""imgdb maintenance migrate-idsの実体(imgdb/ops/idmigrate.py)のテスト
(基本設計書21.3章・詳細設計書8.7章、Phase5、計画)。"""
from __future__ import annotations

import numpy as np
import pytest

from imgdb.config import AppConfig
from imgdb.db.metadata import MetadataDB, compute_drive_id, compute_file_id
from imgdb.ops.idmigrate import IdMigrationError, migrate_ids
from imgdb.vectorindex import wal as vwal
from imgdb.vectorindex.flat_backend import FlatBackend
from imgdb.vectorindex.loader import load_backend_from_state


def make_stat(tmp_path, name, content=b"hello"):
    p = tmp_path / name
    p.write_bytes(content)
    return p.stat()


def _make_cfg(tmp_path, name="ssd") -> AppConfig:
    ssd_root = tmp_path / name
    (ssd_root / "db").mkdir(parents=True)
    (ssd_root / "index").mkdir(parents=True)
    return AppConfig(ssd_root=ssd_root)


def _populate(cfg, tmp_path):
    """移行前データを構築する: drive1件、canonical2件(片方が重複を持つ)+canonical1件
    (重複無し)、ベクトルは両canonicalにのみ付く。"""
    with MetadataDB(cfg.metadata_db_path) as db:
        drive_id = db.register_drive("{guid}", "D", 1)
        stat1 = make_stat(tmp_path, "a.jpg", b"AAA")
        stat2 = make_stat(tmp_path, "b.jpg", b"AAA")
        stat3 = make_stat(tmp_path, "c.jpg", b"BBB")
        canonical1 = db.insert_file(drive_id, "a.jpg", stat1, "hash:AAA", None)
        dup1 = db.insert_file(drive_id, "b.jpg", stat2, "hash:AAA", canonical1)
        canonical2 = db.insert_file(drive_id, "c.jpg", stat3, "hash:BBB", None)
        db.update_feature_result(canonical1, "phashA", 10, 10, {})
        db.update_feature_result(canonical2, "phashB", 10, 10, {})

        backend = FlatBackend(4)
        backend.add(
            np.array([canonical1, canonical2], dtype="int64"),
            np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]], dtype="float32"),
        )
        index_path = cfg.index_dir / "main.flat.faiss"
        backend.save(index_path)
        db.upsert_vector_index_state("main", "flat", 2, 4, 2, str(index_path))
    return drive_id, canonical1, dup1, canonical2


def test_migrate_ids_basic(tmp_path):
    cfg = _make_cfg(tmp_path)
    drive_id, canonical1, dup1, canonical2 = _populate(cfg, tmp_path)

    result = migrate_ids(cfg)
    assert result.already_migrated is False
    assert result.drives_migrated == 1
    assert result.files_migrated == 3
    assert result.vectors_migrated == 2

    with MetadataDB(cfg.metadata_db_path) as db:
        assert db.is_global_id_migrated() is True

        drive = db.list_drives()[0]
        assert drive.drive_id == compute_drive_id("{guid}", "")

        by_hash_aaa = db.find_by_content_hash("hash:AAA")
        assert len(by_hash_aaa) == 2
        canonical_rows = [r for r in by_hash_aaa if r.canonical_file_id is None]
        dup_rows = [r for r in by_hash_aaa if r.canonical_file_id is not None]
        assert len(canonical_rows) == 1 and len(dup_rows) == 1
        new_canonical_aaa = canonical_rows[0].file_id
        assert new_canonical_aaa == min(r.file_id for r in by_hash_aaa)
        assert dup_rows[0].canonical_file_id == new_canonical_aaa

        by_hash_bbb = db.find_by_content_hash("hash:BBB")
        assert len(by_hash_bbb) == 1
        new_canonical_bbb = by_hash_bbb[0].file_id
        assert new_canonical_bbb == compute_file_id("{guid}", "", "c.jpg")

        state = db.get_vector_index_state("main")
        assert state is not None
        backend, _dim = load_backend_from_state(cfg, state)
        assert backend.count == 2
        found_ids = {int(i) for ids, _v in backend.iter_reconstruct(10) for i in ids}
        assert found_ids == {new_canonical_aaa, new_canonical_bbb}


def test_migrate_ids_replays_pending_vectors_wal(tmp_path):
    """直前のscanがcheckpoint前に中断していた場合、vectors.walに残った未反映
    ベクトルも移行対象へ含め、移行後はvectors.walを空にすること(次回scan起動時の
    WAL再生で古いIDのベクトルが誤って追加されるのを防ぐ)。"""
    cfg = _make_cfg(tmp_path)
    drive_id, canonical1, dup1, canonical2 = _populate(cfg, tmp_path)

    with MetadataDB(cfg.metadata_db_path) as db:
        stat4 = make_stat(tmp_path, "d.jpg", b"CCC")
        canonical3 = db.insert_file(drive_id, "d.jpg", stat4, "hash:CCC", None)
        db.update_feature_result(canonical3, "phashC", 10, 10, {})

    # main.flat.faissへcheckpointされる前に中断したscanを模す: vectors.walにのみ
    # canonical3のベクトルを追記する(index/vector_index_state側はcanonical1/2までの状態)
    vwal.append(cfg.index_dir / "vectors.wal", canonical3, np.array([0.0, 0.0, 1.0, 0.0], dtype="float32"))

    result = migrate_ids(cfg)
    assert result.vectors_migrated == 3

    with MetadataDB(cfg.metadata_db_path) as db:
        new_canonical3 = db.find_by_content_hash("hash:CCC")[0].file_id
        state = db.get_vector_index_state("main")
        backend, _dim = load_backend_from_state(cfg, state)
        assert backend.count == 3
        found_ids = {int(i) for ids, _v in backend.iter_reconstruct(10) for i in ids}
        assert new_canonical3 in found_ids

    assert (cfg.index_dir / "vectors.wal").stat().st_size == 0


def test_migrate_ids_already_migrated_is_idempotent(tmp_path):
    cfg = _make_cfg(tmp_path)
    _populate(cfg, tmp_path)
    migrate_ids(cfg)

    result2 = migrate_ids(cfg)
    assert result2.already_migrated is True


def test_migrate_ids_failure_leaves_original_db_untouched(tmp_path, monkeypatch):
    cfg = _make_cfg(tmp_path)
    drive_id, canonical1, dup1, canonical2 = _populate(cfg, tmp_path)

    import imgdb.ops.idmigrate as idmigrate_mod

    def boom(*args, **kwargs):
        raise IdMigrationError("boom")

    monkeypatch.setattr(idmigrate_mod, "_migrate_vectors", boom)

    with pytest.raises(IdMigrationError):
        migrate_ids(cfg)

    assert not (cfg.db_dir / "metadata.db.migrating").exists()
    with MetadataDB(cfg.metadata_db_path) as db:
        assert db.is_global_id_migrated() is False
        assert db.get_file(canonical1) is not None
        assert db.get_file(canonical1).content_hash == "hash:AAA"
        assert len(db.list_drives()) == 1
