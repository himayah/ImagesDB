"""グローバルID化(基本設計書21.3章・詳細設計書8.2章、Phase5、計画)の単体テスト。"""
from __future__ import annotations

import imgdb.db.metadata as metadata_mod
from imgdb.db.metadata import MetadataDB, compute_drive_id, compute_file_id
from imgdb.ops.maintenance import _delete_file


def make_stat(tmp_path, name="a.jpg", content=b"hello"):
    p = tmp_path / name
    p.write_bytes(content)
    return p.stat()


def test_compute_drive_id_deterministic_and_non_negative():
    a = compute_drive_id("{guid-1}", "sub")
    b = compute_drive_id("{guid-1}", "sub")
    c = compute_drive_id("{guid-1}", "other-sub")
    assert a == b
    assert a != c
    assert a >= 0 and c >= 0


def test_compute_file_id_deterministic_and_non_negative():
    a = compute_file_id("{guid-1}", "", "a.jpg")
    b = compute_file_id("{guid-1}", "", "a.jpg")
    c = compute_file_id("{guid-1}", "", "b.jpg")
    assert a == b
    assert a != c
    assert a >= 0 and c >= 0


def test_compute_file_id_salt_changes_result():
    a = compute_file_id("{guid-1}", "", "a.jpg", salt=0)
    b = compute_file_id("{guid-1}", "", "a.jpg", salt=1)
    assert a != b


def test_insert_file_uses_autoincrement_before_migration(tmp_path):
    with MetadataDB(tmp_path / "metadata.db") as db:
        drive_id = db.register_drive("{g}", "D", 1)
        stat = make_stat(tmp_path)
        f1 = db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)
        f2 = db.insert_file(drive_id, "b.jpg", stat, "blake3:2", None)
        assert (f1, f2) == (1, 2)
        assert drive_id == 1


def test_insert_file_uses_global_id_after_migration(tmp_path):
    with MetadataDB(tmp_path / "metadata.db") as db:
        db.mark_global_id_migrated()
        drive_id = db.register_drive("{g}", "D", 1, subpath="sub")
        assert drive_id == compute_drive_id("{g}", "sub")
        stat = make_stat(tmp_path)
        fid = db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)
        assert fid == compute_file_id("{g}", "sub", "a.jpg")


def test_insert_file_salt_retry_on_collision(tmp_path, monkeypatch):
    """salt=0の結果が既存の別ファイルの行とたまたま衝突した場合、saltを1つ増やして
    再計算すること(基本設計書21.3章・21.5章)。"""
    with MetadataDB(tmp_path / "metadata.db") as db:
        db.mark_global_id_migrated()
        drive_id = db.register_drive("{g}", "D", 1)
        stat = make_stat(tmp_path, "a.jpg")
        first_id = db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)

        real_compute = metadata_mod.compute_file_id

        def fake_compute(volume_guid, subpath, rel_path, salt=0):
            if salt == 0:
                return first_id  # 常に既存行と衝突させる
            return real_compute(volume_guid, subpath, rel_path, salt)

        monkeypatch.setattr(metadata_mod, "compute_file_id", fake_compute)
        second_id = db.insert_file(drive_id, "b.jpg", stat, "blake3:2", None)
        assert second_id != first_id
        assert second_id == real_compute("{g}", "", "b.jpg", salt=1)


def test_canonical_promotion_uses_min_file_id_not_created_at(tmp_path):
    """削除時のcanonical再選定は、作成時刻ではなくfile_id最小という決定的な基準に
    従うこと(基本設計書21.3章: 複数人が独立に同じ結論へ達する必要があるため)。"""
    with MetadataDB(tmp_path / "metadata.db") as db:
        drive_id = db.register_drive("{g}", "D", 1)
        stat1 = make_stat(tmp_path, "a.jpg")
        stat2 = make_stat(tmp_path, "b.jpg")
        stat3 = make_stat(tmp_path, "c.jpg")
        canonical_id = db.insert_file(drive_id, "a.jpg", stat1, "blake3:same", None)
        dup1 = db.insert_file(drive_id, "b.jpg", stat2, "blake3:same", canonical_id)
        dup2 = db.insert_file(drive_id, "c.jpg", stat3, "blake3:same", canonical_id)
        assert (canonical_id, dup1, dup2) == (1, 2, 3)

        # created_atの新旧をfile_idの大小と逆転させる(本来の作成順と無関係であることの確認)
        db.conn.execute("UPDATE files SET created_at = '2020-01-01T00:00:00' WHERE file_id = ?", (dup2,))
        db.conn.execute("UPDATE files SET created_at = '2025-01-01T00:00:00' WHERE file_id = ?", (dup1,))

        class _DummyThumbDB:
            def delete(self, content_hash):
                pass

        class _DummyIndex:
            def remove(self, ids):
                pass

        _delete_file(db, _DummyThumbDB(), _DummyIndex(), canonical_id)

        # created_atではdup2の方が古いが、file_id最小のdup1が新canonicalになるはず
        assert db.get_file(dup1).canonical_file_id is None
        assert db.get_file(dup2).canonical_file_id == dup1
