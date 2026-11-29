import numpy as np
import pytest

from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.ops.maintenance import delete_drive
from imgdb.vectorindex.flat_backend import FlatBackend


@pytest.fixture
def dbs(tmp_path):
    with MetadataDB(tmp_path / "metadata.db") as db, ThumbnailDB(tmp_path / "thumbnails.db") as thumb_db:
        yield db, thumb_db


def make_stat(tmp_path, name, content=b"x"):
    p = tmp_path / name
    p.write_bytes(content)
    return p.stat()


def test_delete_drive_dry_run_makes_no_changes(dbs, tmp_path):
    db, thumb_db = dbs
    drive_id = db.register_drive("{g}", "D1", 1)
    stat = make_stat(tmp_path, "a.jpg")
    db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)

    result = delete_drive(db, thumb_db, index=None, drive_id=drive_id, execute=False)
    assert result["file_count"] == 1
    assert db.get_drive_by_id(drive_id) is not None  # 何も変わっていない
    assert len(db.list_file_ids_by_drive(drive_id)) == 1


def test_delete_drive_preserves_cross_drive_duplicate_asset(dbs, tmp_path):
    """ドライブAのcanonicalファイルを、ドライブBの重複ファイルが参照している状態で
    ドライブAを削除すると、Bの行が新しいcanonicalに正しく昇格し、サムネイル・
    ベクトル(資産)が失われないこと(既存の_delete_file()の資産ロスト防止ロジックが、
    ドライブ単位の一括削除からでも正しく働くことの確認)。"""
    db, thumb_db = dbs
    drive_a = db.register_drive("{ga}", "A", 1)
    drive_b = db.register_drive("{gb}", "B", 1)

    stat_a = make_stat(tmp_path, "a.jpg")
    stat_b = make_stat(tmp_path, "b.jpg")
    content_hash = "blake3:shared"
    file_a = db.insert_file(drive_a, "a.jpg", stat_a, content_hash, canonical_file_id=None)
    file_b = db.insert_file(drive_b, "b.jpg", stat_b, content_hash, canonical_file_id=file_a)

    thumb_db.put(content_hash, b"thumbnail-bytes")

    backend = FlatBackend(dim=4)
    vector = np.array([[1.0, 0.0, 0.0, 0.0]], dtype="float32")
    backend.add(np.array([file_a], dtype="int64"), vector)
    assert backend.count == 1

    result = delete_drive(db, thumb_db, backend, drive_id=drive_a, execute=True)
    assert result["file_count"] == 1

    # ドライブAは完全に消える
    assert db.get_drive_by_id(drive_a) is None
    assert db.get_file(file_a) is None
    assert db.list_file_ids_by_drive(drive_a) == []

    # ドライブBは無傷で、file_bが新しいcanonicalに昇格している
    row_b = db.get_file(file_b)
    assert row_b is not None
    assert row_b.status == "active"
    assert row_b.canonical_file_id is None  # 自分自身がcanonicalになった

    # 共有していたサムネイルは削除されない(Bがまだ必要としているため)
    assert thumb_db.get(content_hash) is not None

    # ベクトルも(index.remove()が呼ばれていないため)削除されていない
    assert backend.count == 1


def test_delete_drive_removes_asset_when_no_other_duplicate(dbs, tmp_path):
    """重複が無いcanonicalファイルを含むドライブを削除すると、サムネイル・ベクトルも
    一緒に削除されること(既存の_delete_file()の通常経路)。"""
    db, thumb_db = dbs
    drive_id = db.register_drive("{g}", "D1", 1)
    stat = make_stat(tmp_path, "a.jpg")
    content_hash = "blake3:solo"
    file_id = db.insert_file(drive_id, "a.jpg", stat, content_hash, canonical_file_id=None)
    thumb_db.put(content_hash, b"thumbnail-bytes")

    backend = FlatBackend(dim=4)
    backend.add(np.array([file_id], dtype="int64"), np.array([[1.0, 0.0, 0.0, 0.0]], dtype="float32"))

    delete_drive(db, thumb_db, backend, drive_id=drive_id, execute=True)

    assert db.get_drive_by_id(drive_id) is None
    assert thumb_db.get(content_hash) is None
    assert backend.count == 0


def test_delete_drive_does_not_affect_other_drives(dbs, tmp_path):
    db, thumb_db = dbs
    drive_a = db.register_drive("{ga}", "A", 1)
    drive_b = db.register_drive("{gb}", "B", 1)
    stat = make_stat(tmp_path, "a.jpg")
    # drive_bのfile_bを先にcanonicalとして作り、drive_aのfile_aはそれを指す
    # 重複行にする(canonicalではない行の削除はindexに触らないため、index=Noneでも安全)
    file_b = db.insert_file(drive_b, "b.jpg", stat, "blake3:shared", None)
    db.insert_file(drive_a, "a.jpg", stat, "blake3:shared", canonical_file_id=file_b)

    delete_drive(db, thumb_db, index=None, drive_id=drive_a, execute=True)

    assert db.get_drive_by_id(drive_b) is not None
    assert db.get_file(file_b) is not None
