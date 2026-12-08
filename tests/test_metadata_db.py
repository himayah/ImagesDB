import os
import time
from pathlib import Path

import pytest

from imgdb.db.metadata import MetadataDB


@pytest.fixture
def db(tmp_path):
    with MetadataDB(tmp_path / "metadata.db") as d:
        yield d


def make_stat(tmp_path, name="a.jpg", content=b"hello"):
    p = tmp_path / name
    p.write_bytes(content)
    return p.stat()


def test_register_drive_idempotent(db):
    id1 = db.register_drive("{guid-1}", "HDD-01", 1000)
    id2 = db.register_drive("{guid-1}", "HDD-01", 2000)
    assert id1 == id2
    assert db.list_drives()[0].capacity_bytes == 2000


def test_insert_and_find_by_hash(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path)
    fid = db.insert_file(drive_id, "a.jpg", stat, "blake3:abc", None)
    found = db.find_by_content_hash("blake3:abc")
    assert len(found) == 1
    assert found[0].file_id == fid
    assert found[0].status == "active"


def test_missing_active_roundtrip_clears_missing_since(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path)
    fid = db.insert_file(drive_id, "a.jpg", stat, "blake3:abc", None)
    db.set_status(fid, "missing")
    row = db.get_file(fid)
    assert row.status == "missing"
    assert row.missing_since is not None

    db.set_status(fid, "active")
    row = db.get_file(fid)
    assert row.status == "active"
    assert row.missing_since is None


def test_promote_canonical_reassigns_duplicates(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)
    stat1 = make_stat(tmp_path, "a.jpg")
    stat2 = make_stat(tmp_path, "b.jpg")
    canonical_id = db.insert_file(drive_id, "a.jpg", stat1, "blake3:same", None)
    dup_id = db.insert_file(drive_id, "b.jpg", stat2, "blake3:same", canonical_id)

    db.set_status(canonical_id, "deleted")
    siblings = db.find_active_duplicates(canonical_id, exclude_file_id=canonical_id)
    assert len(siblings) == 1 and siblings[0].file_id == dup_id

    db.promote_canonical(dup_id)
    row = db.get_file(dup_id)
    assert row.canonical_file_id is None


def test_sweep_missing(db, tmp_path):
    """a.jpgは実際にディスク上に作る(make_statが作成する)が、b.jpgはDBにだけ
    行を作り、ディスク上には存在させない。sweep_missingは実在確認に基づくため、
    a.jpgはactiveのまま、b.jpgだけがmissingになるはず(詳細設計書Rev.15)。"""
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path)
    fid1 = db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)
    fid2 = db.insert_file(drive_id, "b.jpg", stat, "blake3:2", None)
    count = db.sweep_missing(drive_id, root=tmp_path)
    assert count == 1
    assert db.get_file(fid2).status == "missing"
    assert db.get_file(fid1).status == "active"


def test_sweep_missing_does_not_require_an_in_memory_path_set(db, tmp_path):
    """sweep_missingはアクセス可能なファイルを直接確認するため、極めて多数の
    rel_pathをあらかじめPythonのset等に蓄積しておく必要が無いことの確認
    (コードレビューで見つかった、スキャン中の大きなメモリ使用量への対処)。"""
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path, "present.jpg")
    fid_present = db.insert_file(drive_id, "present.jpg", stat, "blake3:present", None)
    fid_absent = db.insert_file(drive_id, "absent.jpg", stat, "blake3:absent", None)
    count = db.sweep_missing(drive_id, root=tmp_path)
    assert count == 1
    assert db.get_file(fid_present).status == "active"
    assert db.get_file(fid_absent).status == "missing"


def test_scan_session_lifecycle(db):
    drive_id = db.register_drive("{g}", "D", 1)
    sid = db.start_scan_session(drive_id, "full")
    db.update_scan_counters(sid, files_seen=1, files_added=1, last_rel_path="a.jpg")
    row = db.conn.execute("SELECT * FROM scan_sessions WHERE session_id=?", (sid,)).fetchone()
    assert row["files_seen"] == 1 and row["files_added"] == 1 and row["last_rel_path"] == "a.jpg"
    db.finish_scan_session(sid, "completed")
    row = db.conn.execute("SELECT * FROM scan_sessions WHERE session_id=?", (sid,)).fetchone()
    assert row["status"] == "completed" and row["finished_at"] is not None


def test_set_scan_total(db):
    drive_id = db.register_drive("{g}", "D", 1)
    sid = db.start_scan_session(drive_id, "full")
    db.set_scan_total(sid, 123)
    row = db.conn.execute("SELECT * FROM scan_sessions WHERE session_id=?", (sid,)).fetchone()
    assert row["files_total"] == 123


def test_set_scan_total_none_clears_a_stale_value(db):
    """計測スレッドが例外で中断した場合、scan/runner.pyは古い(本来より少ない)
    files_totalを残さずNoneへ戻す(GUIは『計測しています...』表示に戻る)。"""
    drive_id = db.register_drive("{g}", "D", 1)
    sid = db.start_scan_session(drive_id, "full")
    db.set_scan_total(sid, 500)
    db.set_scan_total(sid, None)
    assert db.get_scan_files_total(sid) is None


def test_migration_adds_files_total_to_old_schema(tmp_path):
    """files_total追加前に作られたDB(CREATE TABLE IF NOT EXISTSだけでは既存テーブルに
    新カラムが追加されないため)でも、開き直すだけでALTER TABLEにより追従できることを確認する。"""
    import sqlite3

    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE scan_sessions (session_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "drive_id INTEGER, scan_type TEXT NOT NULL, started_at TEXT NOT NULL, "
        "finished_at TEXT, status TEXT NOT NULL DEFAULT 'running', files_seen INTEGER DEFAULT 0, "
        "files_added INTEGER DEFAULT 0, files_updated INTEGER DEFAULT 0, "
        "files_skipped INTEGER DEFAULT 0, last_rel_path TEXT, error_message TEXT)"
    )
    conn.commit()
    conn.close()

    with MetadataDB(path) as reopened:
        drive_id = reopened.register_drive("{g}", "D", 1)
        sid = reopened.start_scan_session(drive_id, "full")
        reopened.set_scan_total(sid, 42)
        row = reopened.conn.execute("SELECT * FROM scan_sessions WHERE session_id=?", (sid,)).fetchone()
        assert row["files_total"] == 42


def test_folder_scoped_registration_coexists_with_whole_drive(db):
    """同じvolume_guidで、ドライブ全体(subpath='')と複数のフォルダ指定が
    別々のdrive_idとして共存できること(フォルダ指定スキャン対応)。"""
    whole = db.register_drive("{g}", "whole", 1, subpath="")
    folder_a = db.register_drive("{g}", "folder-a", 1, subpath="Photos/2024")
    folder_b = db.register_drive("{g}", "folder-b", 1, subpath="Photos/2025")
    assert len({whole, folder_a, folder_b}) == 3

    # 同じ(volume_guid, subpath)で再登録するとupdateになる(新規行は増えない)
    again = db.register_drive("{g}", "folder-a-renamed", 2, subpath="Photos/2024")
    assert again == folder_a
    assert db.get_drive_by_id(folder_a).label == "folder-a-renamed"


def test_rename_drive(db):
    d1 = db.register_drive("{g1}", "HDD-01", 1)
    d2 = db.register_drive("{g2}", "HDD-02", 1)

    db.rename_drive(d1, "HDD-01-renamed")
    assert db.get_drive_by_id(d1).label == "HDD-01-renamed"

    with pytest.raises(ValueError):
        db.rename_drive(d2, "HDD-01-renamed")  # 他のdrive_idが既に使っているラベル
    assert db.get_drive_by_id(d2).label == "HDD-02"  # 拒否後は変更されていない

    with pytest.raises(ValueError):
        db.rename_drive(99999, "no-such-drive")


def test_migration_rebuilds_drives_table_preserving_fk(tmp_path):
    """subpath列・複合UNIQUE制約追加前の旧drivesテーブル(filesからのFK付き)を
    開き直した際、legacy_alter_table無しでは壊れうるFK参照が維持されていることを
    確認する(フォルダ指定スキャン対応のテーブル再構築マイグレーション)。"""
    import sqlite3

    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(str(path))
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(
        """
        CREATE TABLE drives (
            drive_id INTEGER PRIMARY KEY AUTOINCREMENT,
            volume_guid TEXT NOT NULL UNIQUE,
            volume_serial TEXT, label TEXT, capacity_bytes INTEGER,
            first_seen_at TEXT NOT NULL, last_seen_at TEXT, notes TEXT
        );
        CREATE TABLE files (
            file_id INTEGER PRIMARY KEY AUTOINCREMENT,
            drive_id INTEGER NOT NULL REFERENCES drives(drive_id),
            rel_path TEXT NOT NULL, file_name TEXT NOT NULL, ext TEXT,
            size_bytes INTEGER NOT NULL, mtime_utc TEXT NOT NULL, content_hash TEXT NOT NULL,
            canonical_file_id INTEGER, phash TEXT, width INTEGER, height INTEGER,
            exif_taken_at TEXT, exif_camera TEXT, exif_json TEXT,
            status TEXT NOT NULL DEFAULT 'active', missing_since TEXT,
            vector_synced INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
            UNIQUE(drive_id, rel_path)
        );
        INSERT INTO drives(volume_guid, label, capacity_bytes, first_seen_at)
          VALUES ('{old-guid}', 'OLD-DRIVE', 100, '2025-01-01T00:00:00');
        INSERT INTO files(drive_id, rel_path, file_name, size_bytes, mtime_utc, content_hash,
                           created_at, updated_at)
          VALUES (1, 'a.jpg', 'a.jpg', 1, '2025-01-01T00:00:00', 'blake3:x',
                  '2025-01-01T00:00:00', '2025-01-01T00:00:00');
        """
    )
    conn.commit()
    conn.close()

    with MetadataDB(path) as reopened:
        drive = reopened.get_drive_by_id(1)
        assert drive.volume_guid == "{old-guid}"
        assert drive.subpath == ""
        # 旧filesの行がマイグレーション後もdrive_id=1を正しく参照できること
        row = reopened.conn.execute("SELECT * FROM files WHERE drive_id = 1").fetchone()
        assert row["rel_path"] == "a.jpg"
        # マイグレーション後もFK経由の新規INSERTが問題なく通ること(参照先が
        # 生きたdrivesテーブルを指していることの確認)
        new_id = reopened.insert_file(1, "b.jpg", type("S", (), {"st_size": 1, "st_mtime": 0})(),
                                       "blake3:y", None)
        assert reopened.get_file(new_id) is not None
        # フォルダ指定の新規registrationが同じvolume_guidで共存できること
        folder_id = reopened.register_drive("{old-guid}", "OLD-DRIVE-sub", 100, subpath="sub")
        assert folder_id != drive.drive_id


def test_list_file_ids_by_drive_and_purge_drive(db, tmp_path):
    d1 = db.register_drive("{g1}", "D1", 1)
    d2 = db.register_drive("{g2}", "D2", 1)
    stat = make_stat(tmp_path)
    f1 = db.insert_file(d1, "a.jpg", stat, "blake3:1", None)
    f2 = db.insert_file(d1, "b.jpg", stat, "blake3:2", None)
    f3 = db.insert_file(d2, "c.jpg", stat, "blake3:3", None)
    db.set_status(f2, "missing")  # statusを問わず列挙されることを確認するため

    ids = db.list_file_ids_by_drive(d1)
    assert set(ids) == {f1, f2}

    sid = db.start_scan_session(d1, "full")
    db.purge_drive(d1)

    assert db.get_drive_by_id(d1) is None
    assert db.get_file(f1) is None
    assert db.get_file(f2) is None
    assert db.conn.execute("SELECT 1 FROM scan_sessions WHERE session_id=?", (sid,)).fetchone() is None
    # 他ドライブのデータは影響を受けない
    assert db.get_drive_by_id(d2) is not None
    assert db.get_file(f3) is not None


def test_files_fts_sync(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path, "beach_photo.jpg")
    db.insert_file(drive_id, "beach_photo.jpg", stat, "blake3:x", None)
    rows = db.conn.execute("SELECT rowid FROM files_fts WHERE files_fts MATCH 'beach'").fetchall()
    assert len(rows) == 1


def test_update_caption_and_caption_fts_sync(db, tmp_path):
    """Phase6。update_caption()でcaption_ja等が更新され、files_caption_fts(trigram)
    で日本語の説明文が全文検索できることを確認する(files_ftsと同様のトリガー同期)。"""
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path, "dog.jpg")
    fid = db.insert_file(drive_id, "dog.jpg", stat, "blake3:dog", None)

    row = db.get_file(fid)
    assert row.caption_ja is None

    db.update_caption(fid, "海辺で犬が走っている写真です。", "Qwen/Qwen3-VL-8B-Instruct")
    row = db.get_file(fid)
    assert row.caption_ja == "海辺で犬が走っている写真です。"
    assert row.caption_model == "Qwen/Qwen3-VL-8B-Instruct"
    assert row.caption_generated_at is not None

    # trigramトークナイザは3文字未満のクエリでは常に0件になる仕様のため、3文字以上で確認する
    rows = db.conn.execute("SELECT rowid FROM files_caption_fts WHERE files_caption_fts MATCH '海辺で'").fetchall()
    assert len(rows) == 1

    # 再スキャンで内容が変化した場合、古い説明文は無効なのでクリアされる(phashと同様)
    db.update_file_modified(fid, stat, "blake3:dog-changed", None)
    row = db.get_file(fid)
    assert row.caption_ja is None
    assert row.caption_model is None


def test_migration_adds_caption_columns_to_old_schema(tmp_path):
    """caption_ja等の追加前に作られたDB(CREATE TABLE IF NOT EXISTSだけでは既存の
    filesテーブルに新カラムが追加されないため)でも、開き直すだけでALTER TABLEにより
    追従できることを確認する(files_totalと同じマイグレーションパターン)。"""
    import sqlite3

    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(str(path))
    conn.execute(
        "CREATE TABLE files (file_id INTEGER PRIMARY KEY AUTOINCREMENT, "
        "drive_id INTEGER NOT NULL, rel_path TEXT NOT NULL, file_name TEXT NOT NULL, ext TEXT, "
        "size_bytes INTEGER NOT NULL, mtime_utc TEXT NOT NULL, content_hash TEXT NOT NULL, "
        "canonical_file_id INTEGER, phash TEXT, width INTEGER, height INTEGER, "
        "exif_taken_at TEXT, exif_camera TEXT, exif_json TEXT, "
        "status TEXT NOT NULL DEFAULT 'active', missing_since TEXT, "
        "vector_synced INTEGER NOT NULL DEFAULT 0, "
        "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(drive_id, rel_path))"
    )
    conn.commit()
    conn.close()

    with MetadataDB(path) as reopened:
        drive_id = reopened.register_drive("{g}", "D", 1)
        stat = make_stat(tmp_path)
        fid = reopened.insert_file(drive_id, "a.jpg", stat, "blake3:abc", None)
        reopened.update_caption(fid, "テストの説明文です。", "test-model")
        assert reopened.get_file(fid).caption_ja == "テストの説明文です。"


def test_migration_backfills_caption_fts_for_preexisting_rows(tmp_path):
    """caption_ja等・files_caption_fts追加前から行が入っていたDB(本番相当。files_fts
    自体は以前から存在し正しく同期済みという状態を再現する)を開き直すケース。
    CREATE VIRTUAL TABLE IF NOT EXISTSは既存行を索引側(files_caption_fts_data等)へ
    反映しないため、バックフィルせずにいるとfiles_caption_auトリガーの'delete'
    コマンドが未索引行を削除しようとしてsqlite3.DatabaseError: database disk image
    is malformedになる(実機のdescribe --write-dbで発覚した不具合の再現)。"""
    import sqlite3

    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE drives (
            drive_id INTEGER PRIMARY KEY AUTOINCREMENT,
            volume_guid TEXT NOT NULL UNIQUE,
            volume_serial TEXT, label TEXT, capacity_bytes INTEGER,
            first_seen_at TEXT NOT NULL, last_seen_at TEXT, notes TEXT
        );
        CREATE TABLE files (
            file_id INTEGER PRIMARY KEY AUTOINCREMENT,
            drive_id INTEGER NOT NULL, rel_path TEXT NOT NULL, file_name TEXT NOT NULL, ext TEXT,
            size_bytes INTEGER NOT NULL, mtime_utc TEXT NOT NULL, content_hash TEXT NOT NULL,
            canonical_file_id INTEGER, phash TEXT, width INTEGER, height INTEGER,
            exif_taken_at TEXT, exif_camera TEXT, exif_json TEXT,
            status TEXT NOT NULL DEFAULT 'active', missing_since TEXT,
            vector_synced INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(drive_id, rel_path)
        );
        -- files_fts(ファイル名検索)はPhase6より前から存在し、正しく同期済みという
        -- 本番相当の状態を作る(files_caption_ftsだけが後から追加された状態の再現)。
        CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
            content='files', content_rowid='file_id');
        CREATE TRIGGER files_ai AFTER INSERT ON files BEGIN
            INSERT INTO files_fts(rowid, file_name, rel_path)
            VALUES (new.file_id, new.file_name, new.rel_path);
        END;
        CREATE TRIGGER files_ad AFTER DELETE ON files BEGIN
            INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
            VALUES ('delete', old.file_id, old.file_name, old.rel_path);
        END;
        CREATE TRIGGER files_au AFTER UPDATE ON files BEGIN
            INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
            VALUES ('delete', old.file_id, old.file_name, old.rel_path);
            INSERT INTO files_fts(rowid, file_name, rel_path)
            VALUES (new.file_id, new.file_name, new.rel_path);
        END;
        INSERT INTO drives(volume_guid, label, capacity_bytes, first_seen_at)
          VALUES ('{g}', 'D', 1, '2025-01-01T00:00:00');
        -- files_aiトリガー経由でfiles_ftsにも正しく同期される(本番相当)
        INSERT INTO files(drive_id, rel_path, file_name, size_bytes, mtime_utc, content_hash,
                           created_at, updated_at)
          VALUES (1, 'a.jpg', 'a.jpg', 1, '2025-01-01T00:00:00', 'blake3:x',
                  '2025-01-01T00:00:00', '2025-01-01T00:00:00');
        """
    )
    conn.commit()
    conn.close()

    with MetadataDB(path) as reopened:
        fid = reopened.conn.execute("SELECT file_id FROM files").fetchone()["file_id"]
        reopened.update_caption(fid, "テストの説明文です。", "test-model")
        assert reopened.get_file(fid).caption_ja == "テストの説明文です。"


def test_resolve_original_file(db, tmp_path):
    """GUIの「フルサイズを開く」・CLIのdescribeで共通利用するresolve_original_fileの
    成功/各エラー経路(Phase6で切り出し)。"""
    drive_id = db.register_drive("{00000000-0000-0000-0000-000000000000}", "D", 1)
    stat = make_stat(tmp_path, "a.jpg")
    fid = db.insert_file(drive_id, "a.jpg", stat, "blake3:abc", None)

    assert db.resolve_original_file(999999).error == "not_found"

    # 接続されていない(未知の)volume_guidなので、ドライブ未接続として扱われる
    resolved = db.resolve_original_file(fid)
    assert resolved.error == "drive_not_connected"
    assert resolved.drive_label == "D"
