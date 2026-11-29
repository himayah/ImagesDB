"""metadata.db CRUD(詳細設計書8.2章)。"""
from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

from imgdb.i18n import t


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


@dataclass
class FileRecord:
    file_id: int
    drive_id: int
    rel_path: str
    file_name: str
    ext: str | None
    size_bytes: int
    mtime_utc: str
    content_hash: str
    canonical_file_id: int | None
    phash: str | None
    width: int | None
    height: int | None
    exif_taken_at: str | None
    exif_camera: str | None
    exif_json: str | None
    status: str
    missing_since: str | None
    vector_synced: int
    created_at: str
    updated_at: str

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> "FileRecord":
        return cls(**{k: row[k] for k in row.keys()})


@dataclass
class DriveRecord:
    drive_id: int
    volume_guid: str
    subpath: str
    volume_serial: str | None
    label: str | None
    capacity_bytes: int | None
    first_seen_at: str
    last_seen_at: str | None
    notes: str | None


class MetadataDB:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.execute("PRAGMA busy_timeout = 5000")
        schema = resources.files("imgdb.db").joinpath("schema_metadata.sql").read_text(encoding="utf-8")
        self.conn.executescript(schema)
        # 【進捗バー表示用に追加したカラム】CREATE TABLE IF NOT EXISTSは既存テーブルには
        # 効かないため、試運転で既に作られたscan_sessionsテーブルにも反映されるようにする。
        try:
            self.conn.execute("ALTER TABLE scan_sessions ADD COLUMN files_total INTEGER")
        except sqlite3.OperationalError:
            pass  # 既に存在する(新規作成したDBではCREATE TABLE側で既に定義済み)
        self._migrate_drives_subpath()

    def _migrate_drives_subpath(self) -> None:
        """【フォルダ指定スキャン対応で追加】drives.subpathが無い旧スキーマのDB(試運転中に
        既に作られたもの)を、volume_guid単体のUNIQUE制約からUNIQUE(volume_guid, subpath)へ
        作り直す。SQLiteはUNIQUE制約の変更をALTER TABLEでサポートしないためテーブル再構築
        が必要。単純に`drives`をRENAMEすると、SQLiteが`files.drive_id`等のREFERENCES先の
        テーブル名まで自動で「drives_old_migration」へ書き換えてしまい、そのテーブルを
        DROPした時点でFOREIGN KEY制約違反になる(旧名で動作確認済みの既知の挙動)。
        これを避けるため、先に新スキーマのテーブルを別名(drives_v2)で作ってデータを
        コピーし、`drives`(旧テーブル。一度もRENAMEしていないので他テーブルのREFERENCES
        テキストは常に素の"drives"のまま)をDROPしてから、drives_v2をdrivesへRENAMEする
        (このRENAMEは「drives_v2を参照する他テーブル」を探すが、そもそも存在しないため
        files側のREFERENCESテキストは最初から最後まで一切書き換わらない)。"""
        cols = [r["name"] for r in self.conn.execute("PRAGMA table_info(drives)").fetchall()]
        if "subpath" in cols:
            return
        self.conn.execute("PRAGMA foreign_keys = OFF")
        try:
            self.conn.executescript(
                """
                CREATE TABLE drives_v2 (
                    drive_id        INTEGER PRIMARY KEY AUTOINCREMENT,
                    volume_guid     TEXT NOT NULL,
                    subpath         TEXT NOT NULL DEFAULT '',
                    volume_serial   TEXT,
                    label           TEXT,
                    capacity_bytes  INTEGER,
                    first_seen_at   TEXT NOT NULL,
                    last_seen_at    TEXT,
                    notes           TEXT,
                    UNIQUE(volume_guid, subpath)
                );
                INSERT INTO drives_v2 (drive_id, volume_guid, subpath, volume_serial, label,
                                        capacity_bytes, first_seen_at, last_seen_at, notes)
                  SELECT drive_id, volume_guid, '', volume_serial, label,
                         capacity_bytes, first_seen_at, last_seen_at, notes FROM drives;
                DROP TABLE drives;
                ALTER TABLE drives_v2 RENAME TO drives;
                """
            )
        finally:
            self.conn.execute("PRAGMA foreign_keys = ON")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "MetadataDB":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- drives ---
    def register_drive(self, volume_guid: str, label: str, capacity_bytes: int, subpath: str = "") -> int:
        """subpath=''はドライブ全体、それ以外はボリュームルートからの相対パス
        (rel_pathと同じ'/'正規化)。同じ(volume_guid, subpath)の組で再登録した場合は
        既存行をupdateする(フォルダ対応前からの既存の挙動をそのまま拡張)。"""
        now = _now()
        self.conn.execute(
            "INSERT INTO drives(volume_guid, subpath, label, capacity_bytes, first_seen_at, last_seen_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(volume_guid, subpath) DO UPDATE SET label=excluded.label, "
            "capacity_bytes=excluded.capacity_bytes, last_seen_at=excluded.last_seen_at",
            (volume_guid, subpath, label, capacity_bytes, now, now),
        )
        row = self.conn.execute(
            "SELECT drive_id FROM drives WHERE volume_guid = ? AND subpath = ?", (volume_guid, subpath)
        ).fetchone()
        return row["drive_id"]

    def touch_drive(self, drive_id: int) -> None:
        self.conn.execute("UPDATE drives SET last_seen_at = ? WHERE drive_id = ?", (_now(), drive_id))

    def resolve_drive_root(self, volume_guid: str, subpath: str = "") -> Path | None:
        from imgdb.ops.volume import list_mounted_drives

        for letter, guid in list_mounted_drives().items():
            if guid == volume_guid:
                root = Path(letter + "\\")
                if not subpath:
                    return root
                target = root / subpath
                return target if target.is_dir() else None
        return None

    def list_drives(self) -> list[DriveRecord]:
        rows = self.conn.execute("SELECT * FROM drives ORDER BY drive_id").fetchall()
        return [DriveRecord(**{k: r[k] for k in r.keys()}) for r in rows]

    def get_drive_by_label(self, label: str) -> DriveRecord | None:
        row = self.conn.execute("SELECT * FROM drives WHERE label = ?", (label,)).fetchone()
        return DriveRecord(**{k: row[k] for k in row.keys()}) if row else None

    def get_drive_by_id(self, drive_id: int) -> DriveRecord | None:
        row = self.conn.execute("SELECT * FROM drives WHERE drive_id = ?", (drive_id,)).fetchone()
        return DriveRecord(**{k: row[k] for k in row.keys()}) if row else None

    def rename_drive(self, drive_id: int, new_label: str) -> None:
        """new_labelが他のdrive_idで既に使われていれば拒否する(DBレベルのUNIQUE制約は
        張らず、アプリ層でチェックする。既存DBへのALTER TABLEが不要で済み、分かりやすい
        エラーメッセージも出せるため)。"""
        existing = self.get_drive_by_label(new_label)
        if existing is not None and existing.drive_id != drive_id:
            raise ValueError(t("drive_label_already_used", label=new_label, drive_id=existing.drive_id))
        if self.get_drive_by_id(drive_id) is None:
            raise ValueError(t("drive_id_not_registered", drive_id=drive_id))
        self.conn.execute("UPDATE drives SET label = ? WHERE drive_id = ?", (new_label, drive_id))

    def list_file_ids_by_drive(self, drive_id: int) -> list[int]:
        """statusを問わず、そのドライブに属する全file_idを返す(ドライブ削除用)。"""
        rows = self.conn.execute("SELECT file_id FROM files WHERE drive_id = ?", (drive_id,)).fetchall()
        return [r["file_id"] for r in rows]

    def purge_drive(self, drive_id: int) -> None:
        """ドライブ登録そのものを削除する。呼び出し前にfiles側の個々の行は
        (サムネイル・ベクトル削除やcanonical昇格を伴うため)_delete_file()で
        処理済みであることを前提とし、ここでは残った行・参照を物理的に削除するだけ。"""
        self.conn.execute("DELETE FROM files WHERE drive_id = ?", (drive_id,))
        self.conn.execute("DELETE FROM scan_sessions WHERE drive_id = ?", (drive_id,))
        self.conn.execute("DELETE FROM drives WHERE drive_id = ?", (drive_id,))

    # --- files ---
    def find_by_content_hash(self, content_hash: str) -> list[FileRecord]:
        rows = self.conn.execute("SELECT * FROM files WHERE content_hash = ?", (content_hash,)).fetchall()
        return [FileRecord.from_row(r) for r in rows]

    def find_active_duplicates(self, canonical_file_id: int, exclude_file_id: int) -> list[FileRecord]:
        rows = self.conn.execute(
            "SELECT * FROM files WHERE (canonical_file_id = ? OR file_id = ?) "
            "AND file_id != ? AND status = 'active'",
            (canonical_file_id, canonical_file_id, exclude_file_id),
        ).fetchall()
        return [FileRecord.from_row(r) for r in rows]

    def promote_canonical(self, new_canonical_file_id: int) -> None:
        row = self.conn.execute(
            "SELECT canonical_file_id FROM files WHERE file_id = ?", (new_canonical_file_id,)
        ).fetchone()
        old_canonical = row["canonical_file_id"] or new_canonical_file_id
        self.conn.execute(
            "UPDATE files SET canonical_file_id = NULL, updated_at = ? WHERE file_id = ?",
            (_now(), new_canonical_file_id),
        )
        self.conn.execute(
            "UPDATE files SET canonical_file_id = ?, updated_at = ? "
            "WHERE (canonical_file_id = ? OR file_id = ?) AND file_id != ?",
            (new_canonical_file_id, _now(), old_canonical, old_canonical, new_canonical_file_id),
        )

    def get_file(self, file_id: int) -> FileRecord | None:
        row = self.conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
        return FileRecord.from_row(row) if row else None

    def get_files_by_ids(self, file_ids: list[int]) -> dict[int, FileRecord]:
        if not file_ids:
            return {}
        qmarks = ",".join("?" * len(file_ids))
        rows = self.conn.execute(f"SELECT * FROM files WHERE file_id IN ({qmarks})", file_ids).fetchall()
        return {r["file_id"]: FileRecord.from_row(r) for r in rows}

    def find_by_drive_and_path(self, drive_id: int, rel_path: str) -> FileRecord | None:
        row = self.conn.execute(
            "SELECT * FROM files WHERE drive_id = ? AND rel_path = ?", (drive_id, rel_path)
        ).fetchone()
        return FileRecord.from_row(row) if row else None

    def insert_file(self, drive_id: int, rel_path: str, stat, content_hash: str,
                     canonical_file_id: int | None) -> int:
        now = _now()
        path = Path(rel_path)
        cur = self.conn.execute(
            "INSERT INTO files(drive_id, rel_path, file_name, ext, size_bytes, mtime_utc, "
            "content_hash, canonical_file_id, status, vector_synced, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?)",
            (drive_id, rel_path, path.name, path.suffix.lstrip("."), stat.st_size,
             dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc).isoformat(),
             content_hash, canonical_file_id, now, now),
        )
        return cur.lastrowid

    def update_mtime_only(self, file_id: int, stat) -> None:
        """TOUCHED->UNCHANGED(mtimeのみ変化、内容は同一)の場合に使う。"""
        self.conn.execute(
            "UPDATE files SET mtime_utc = ?, updated_at = ? WHERE file_id = ?",
            (dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc).isoformat(), _now(), file_id),
        )

    def update_file_modified(self, file_id: int, stat, content_hash: str,
                              canonical_file_id: int | None) -> None:
        """MODIFIED(内容が変化)の場合に使う。既存行のサイズ/mtime/content_hashを更新し、
        以前の特徴量(phash/vector_synced)はいったんクリアする(再計算が必要なため)。"""
        self.conn.execute(
            "UPDATE files SET size_bytes = ?, mtime_utc = ?, content_hash = ?, "
            "canonical_file_id = ?, phash = NULL, vector_synced = 0, updated_at = ? WHERE file_id = ?",
            (stat.st_size, dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc).isoformat(),
             content_hash, canonical_file_id, _now(), file_id),
        )

    def update_feature_result(self, file_id: int, phash: str | None, width: int | None,
                               height: int | None, exif: dict) -> None:
        import json
        self.conn.execute(
            "UPDATE files SET phash = ?, width = ?, height = ?, exif_taken_at = ?, "
            "exif_camera = ?, exif_json = ?, vector_synced = 1, updated_at = ? WHERE file_id = ?",
            (phash, width, height, exif.get("taken_at"), exif.get("camera"),
             json.dumps(exif, ensure_ascii=False), _now(), file_id),
        )

    def set_status(self, file_id: int, status: str) -> None:
        """active復帰時はmissing_sinceをNULLへ。missingへの遷移時は現在時刻で上書きする(Rev.2)。"""
        if status == "active":
            self.conn.execute(
                "UPDATE files SET status = 'active', missing_since = NULL, updated_at = ? WHERE file_id = ?",
                (_now(), file_id),
            )
        elif status == "missing":
            now = _now()
            self.conn.execute(
                "UPDATE files SET status = 'missing', missing_since = ?, updated_at = ? WHERE file_id = ?",
                (now, now, file_id),
            )
        else:
            self.conn.execute(
                "UPDATE files SET status = ?, updated_at = ? WHERE file_id = ?", (status, _now(), file_id)
            )

    def sweep_missing(self, drive_id: int, root: Path) -> int:
        """activeな行のうち、ディスク上にもう存在しないものをmissingへ遷移させる。
        件数を返す。

        【Rev.15で変更】以前はスキャン中に歩いた全rel_pathをPythonのset[str]として
        メモリ上に蓄積し、ここでそれとの集合差分を取っていた。160万件規模では
        そのsetだけで数百MBに達し、スキャン実行中ずっと保持され続ける
        (コードレビューで発覚)。ここでは代わりに、以前activeだった各行について
        ディスク上の実在を直接確認する。これは「今回のwalkで見つからなかった」という
        間接的な判定より、「missing」が本来意味する「HDD上から無くなった」という
        ことを直接確認する分、意味的にもより正確(例: 拡張子フィルタの変更等で
        walk対象から外れただけのファイルを誤ってmissingにしない)。
        メモリは使わない代わりに、以前activeだった件数分のファイル存在確認
        (os.stat相当)をこの呼び出し内でまとめて行う。"""
        rows = self.conn.execute(
            "SELECT file_id, rel_path FROM files WHERE drive_id = ? AND status = 'active'", (drive_id,)
        ).fetchall()
        count = 0
        for r in rows:
            if not (root / r["rel_path"]).exists():
                self.set_status(r["file_id"], "missing")
                count += 1
        return count

    def list_missing(self, retention_days: int) -> list[FileRecord]:
        cutoff = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=retention_days)).isoformat()
        rows = self.conn.execute(
            "SELECT * FROM files WHERE status = 'missing' AND missing_since <= ?", (cutoff,)
        ).fetchall()
        return [FileRecord.from_row(r) for r in rows]

    # --- scan_sessions ---
    def start_scan_session(self, drive_id: int, scan_type: str) -> int:
        cur = self.conn.execute(
            "INSERT INTO scan_sessions(drive_id, scan_type, started_at, status) VALUES (?, ?, ?, 'running')",
            (drive_id, scan_type, _now()),
        )
        return cur.lastrowid

    def set_scan_total(self, session_id: int, files_total: int | None) -> None:
        """files_total=Noneは「計測不能・未計測」を表す(GUIは『計測しています...』表示に戻る)。
        計測スレッドが中断・例外で止まった際に、古い(本来より少ない)値のまま
        残り続けて進捗率を誤解させないよう、runner.pyが明示的にNoneへ戻すために使う。"""
        self.conn.execute(
            "UPDATE scan_sessions SET files_total = ? WHERE session_id = ?", (files_total, session_id)
        )

    def get_scan_files_total(self, session_id: int) -> int | None:
        row = self.conn.execute(
            "SELECT files_total FROM scan_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return row["files_total"] if row else None

    def update_scan_counters(self, session_id: int, **deltas: int) -> None:
        if not deltas:
            return
        last_path = deltas.pop("last_rel_path", None)
        clauses = [f"{k} = {k} + ?" for k in deltas]
        params = list(deltas.values())
        if last_path is not None:
            clauses.append("last_rel_path = ?")
            params.append(last_path)
        if not clauses:
            return
        self.conn.execute(
            f"UPDATE scan_sessions SET {', '.join(clauses)} WHERE session_id = ?",
            (*params, session_id),
        )

    def finish_scan_session(self, session_id: int, status: str, error_message: str | None = None) -> None:
        self.conn.execute(
            "UPDATE scan_sessions SET status = ?, finished_at = ?, error_message = ? WHERE session_id = ?",
            (status, _now(), error_message, session_id),
        )

    def get_running_session(self) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM scan_sessions WHERE status = 'running' ORDER BY session_id DESC LIMIT 1"
        ).fetchone()

    def get_last_scan_session(self, drive_id: int | None = None) -> sqlite3.Row | None:
        if drive_id is not None:
            return self.conn.execute(
                "SELECT * FROM scan_sessions WHERE drive_id = ? ORDER BY session_id DESC LIMIT 1", (drive_id,)
            ).fetchone()
        return self.conn.execute("SELECT * FROM scan_sessions ORDER BY session_id DESC LIMIT 1").fetchone()

    # --- vector_index_state ---
    def get_vector_index_state(self, index_name: str = "main") -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM vector_index_state WHERE index_name = ?", (index_name,)
        ).fetchone()

    def upsert_vector_index_state(self, index_name: str, index_type: str, vector_count: int,
                                   dim: int, last_synced_vector_id: int, index_file_path: str) -> None:
        self.conn.execute(
            "INSERT INTO vector_index_state(index_name, index_type, vector_count, dim, "
            "last_synced_vector_id, index_file_path, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(index_name) DO UPDATE SET index_type=excluded.index_type, "
            "vector_count=excluded.vector_count, dim=excluded.dim, "
            "last_synced_vector_id=excluded.last_synced_vector_id, "
            "index_file_path=excluded.index_file_path, updated_at=excluded.updated_at",
            (index_name, index_type, vector_count, dim, last_synced_vector_id, index_file_path, _now()),
        )

    # --- counts ---
    def count_files(self) -> int:
        return self.conn.execute("SELECT COUNT(*) AS c FROM files WHERE status != 'deleted'").fetchone()["c"]
