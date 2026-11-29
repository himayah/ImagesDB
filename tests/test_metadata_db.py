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
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path)
    fid1 = db.insert_file(drive_id, "a.jpg", stat, "blake3:1", None)
    fid2 = db.insert_file(drive_id, "b.jpg", stat, "blake3:2", None)
    count = db.sweep_missing(drive_id, seen_rel_paths={"a.jpg"})
    assert count == 1
    assert db.get_file(fid2).status == "missing"
    assert db.get_file(fid1).status == "active"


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


def test_files_fts_sync(db, tmp_path):
    drive_id = db.register_drive("{g}", "D", 1)
    stat = make_stat(tmp_path, "beach_photo.jpg")
    db.insert_file(drive_id, "beach_photo.jpg", stat, "blake3:x", None)
    rows = db.conn.execute("SELECT rowid FROM files_fts WHERE files_fts MATCH 'beach'").fetchall()
    assert len(rows) == 1
