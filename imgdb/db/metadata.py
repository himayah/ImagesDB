"""metadata.db CRUD(詳細設計書8.2章)。"""
from __future__ import annotations

import datetime as dt
import sqlite3
from dataclasses import dataclass
from importlib import resources
from pathlib import Path

import blake3

from imgdb.i18n import t


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


# 基本設計書21.3章・詳細設計書8.2章(Phase5、グローバルID化、計画)。
# 非負のint64に収める(faissのsearch「該当なし」センチネル-1と衝突させない)。
_INT64_MASK = 0x7FFF_FFFF_FFFF_FFFF


def compute_drive_id(volume_guid: str, subpath: str, salt: int = 0) -> int:
    """(volume_guid, subpath, salt)から決定的なハッシュ値を計算し、faissが要求する
    int64の範囲(非負)に収める。salt=0が既定、衝突時のみ呼び出し側がsaltを変えて
    再計算する(無衝突時は常にsalt=0の結果を使うため、同じ入力からは常に同じIDが
    決定的に得られる)。"""
    digest = blake3.blake3(f"drive\0{volume_guid}\0{subpath}\0{salt}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & _INT64_MASK


def compute_file_id(volume_guid: str, subpath: str, rel_path: str, salt: int = 0) -> int:
    """(volume_guid, subpath, rel_path, salt)から決定的なハッシュ値を計算する。
    ファイルの「置かれている場所」の識別子(同一content_hashの重複ファイルは別々の
    場所にあるため同一視してはいけない)。"""
    digest = blake3.blake3(f"file\0{volume_guid}\0{subpath}\0{rel_path}\0{salt}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big") & _INT64_MASK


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
    caption_ja: str | None
    caption_model: str | None
    caption_generated_at: str | None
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


@dataclass
class ResolvedFile:
    """resolve_original_fileの戻り値(GUI「フルサイズを開く」「ダウンロード」とCLI
    `describe`で共通、Phase6)。errorが設定されている場合、full_path/file_nameの
    どちらか・両方がNoneになることがある。"""
    full_path: Path | None
    file_name: str | None
    drive_label: str | None
    error: str | None  # None(成功) | "not_found" | "drive_not_connected" | "missing"


@dataclass
class SyncState:
    """基本設計書21.4章・詳細設計書8.1章(Phase5、計画)。1行限りで保持する。"""
    shared_dest: str | None
    base_seq: int
    publisher_id: str | None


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
        # 【VLM説明文生成(Phase6)で追加】同様にCREATE TABLE IF NOT EXISTSは既存のfiles
        # テーブルには効かないため、旧スキーマのDBにも列を反映する。
        for column_sql in (
            "ALTER TABLE files ADD COLUMN caption_ja TEXT",
            "ALTER TABLE files ADD COLUMN caption_model TEXT",
            "ALTER TABLE files ADD COLUMN caption_generated_at TEXT",
        ):
            try:
                self.conn.execute(column_sql)
            except sqlite3.OperationalError:
                pass  # 既に存在する(新規作成したDBではCREATE TABLE側で既に定義済み)
        self._backfill_caption_fts()
        self._migrate_drives_subpath()

    def _backfill_caption_fts(self) -> None:
        """【VLM説明文生成(Phase6)で追加】files_caption_ftsは既存DBに対してCREATE
        VIRTUAL TABLE IF NOT EXISTSで追加しただけでは、既存行が索引側
        (files_caption_fts_data等)へ反映されない。この状態でfiles_caption_auトリガーが
        未索引の行に対して'delete'コマンドを発行すると、FTS5が内部不整合を検出して
        sqlite3.DatabaseError: database disk image is malformedを返す(実ディスク破損
        ではないが、既存行が1件でも残っているとdescribe --write-dbが必ず失敗する)。
        schema_metaのフラグで一度だけ既存行を索引へ反映する。"""
        row = self.conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'caption_fts_backfilled'"
        ).fetchone()
        if row is not None and row["value"] == "1":
            return
        self.conn.execute(
            "INSERT INTO files_caption_fts(rowid, caption_ja) SELECT file_id, caption_ja FROM files"
        )
        self.conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('caption_fts_backfilled', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = '1'"
        )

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

    # --- global ID(基本設計書21.3章・計画) ---
    def is_global_id_migrated(self) -> bool:
        row = self.conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'global_id_migrated'"
        ).fetchone()
        return row is not None and row["value"] == "1"

    def mark_global_id_migrated(self) -> None:
        self.conn.execute(
            "INSERT INTO schema_meta(key, value) VALUES ('global_id_migrated', '1') "
            "ON CONFLICT(key) DO UPDATE SET value = '1'"
        )

    def _assign_drive_id(self, volume_guid: str, subpath: str) -> int:
        """compute_drive_id(salt=0)を試し、既存の別の(volume_guid, subpath)の行と
        衝突する場合のみsaltを変えて再計算する(基本設計書21.3章・21.5章)。"""
        salt = 0
        while True:
            candidate = compute_drive_id(volume_guid, subpath, salt)
            existing = self.conn.execute(
                "SELECT volume_guid, subpath FROM drives WHERE drive_id = ?", (candidate,)
            ).fetchone()
            if existing is None or (existing["volume_guid"] == volume_guid and existing["subpath"] == subpath):
                return candidate
            salt += 1
            if salt > 1000:
                raise RuntimeError(f"compute_drive_id collision could not be resolved: {volume_guid}/{subpath}")

    def _assign_file_id(self, volume_guid: str, subpath: str, rel_path: str) -> int:
        salt = 0
        while True:
            candidate = compute_file_id(volume_guid, subpath, rel_path, salt)
            existing = self.conn.execute("SELECT 1 FROM files WHERE file_id = ?", (candidate,)).fetchone()
            if existing is None:
                return candidate
            salt += 1
            if salt > 1000:
                raise RuntimeError(
                    f"compute_file_id collision could not be resolved: {volume_guid}/{subpath}/{rel_path}"
                )

    def _get_drive_natural_key(self, drive_id: int) -> tuple[str, str]:
        row = self.conn.execute(
            "SELECT volume_guid, subpath FROM drives WHERE drive_id = ?", (drive_id,)
        ).fetchone()
        return row["volume_guid"], row["subpath"]

    # --- drives ---
    def register_drive(self, volume_guid: str, label: str, capacity_bytes: int, subpath: str = "") -> int:
        """subpath=''はドライブ全体、それ以外はボリュームルートからの相対パス
        (rel_pathと同じ'/'正規化)。同じ(volume_guid, subpath)の組で再登録した場合は
        既存行をupdateする(フォルダ対応前からの既存の挙動をそのまま拡張)。

        グローバルID移行済みのDB(基本設計書21.3章・計画)ではdrive_idをAUTOINCREMENTに
        任せず、compute_drive_idで計算してから挿入する。既存のON CONFLICT(volume_guid,
        subpath)のUPSERTは、挿入時に指定したdrive_idの値に関わらずそのUNIQUE制約で
        正しく機能する(再登録時に別のsaltで計算し直した場合でも既存行のPKは変わらない)。"""
        now = _now()
        if self.is_global_id_migrated():
            drive_id = self._assign_drive_id(volume_guid, subpath)
            self.conn.execute(
                "INSERT INTO drives(drive_id, volume_guid, subpath, label, capacity_bytes, "
                "first_seen_at, last_seen_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(volume_guid, subpath) DO UPDATE SET label=excluded.label, "
                "capacity_bytes=excluded.capacity_bytes, last_seen_at=excluded.last_seen_at",
                (drive_id, volume_guid, subpath, label, capacity_bytes, now, now),
            )
        else:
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

    def resolve_full_path(self, drive_id: int, rel_path: str, cache: dict[int, Path | None] | None = None) -> str | None:
        """検索結果・ファイル詳細でフルパスを表示するためのヘルパー。該当ドライブ/
        フォルダが接続されていなければNone(その場合、呼び出し側はrel_path+drive_labelで
        代替表示する)。cacheはresolve_drive_root(内部でドライブ一覧を毎回走査する)を
        同一drive_idに対して呼び出し1回あたり1度だけで済ませるための任意の辞書
        (呼び出し側が検索1回につき1つの辞書を用意して渡す)。"""
        if cache is not None and drive_id in cache:
            root = cache[drive_id]
        else:
            drive = self.get_drive_by_id(drive_id)
            root = self.resolve_drive_root(drive.volume_guid, drive.subpath) if drive else None
            if cache is not None:
                cache[drive_id] = root
        return str(root / rel_path) if root is not None else None

    def resolve_original_file(self, file_id: int) -> ResolvedFile:
        """file_idから元ファイルの実パスを解決する(GUI「フルサイズを開く」「ダウンロード」
        ・CLI `describe`で共通のロジック、Phase6で切り出し)。該当ドライブ/フォルダが
        接続されていない場合・実体が見つからない場合は、呼び出し側がerrorを見て
        それぞれ分かりやすいメッセージを組み立てる。"""
        row = self.get_file(file_id)
        if row is None:
            return ResolvedFile(None, None, None, "not_found")
        drive = self.get_drive_by_id(row.drive_id)
        root = self.resolve_drive_root(drive.volume_guid, drive.subpath) if drive else None
        if root is None:
            return ResolvedFile(None, row.file_name, drive.label if drive else None, "drive_not_connected")
        full_path = root / row.rel_path
        if not full_path.exists():
            return ResolvedFile(full_path, row.file_name, drive.label, "missing")
        return ResolvedFile(full_path, row.file_name, drive.label, None)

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
        """グローバルID移行済みのDB(基本設計書21.3章・計画)ではfile_idをAUTOINCREMENTに
        任せず、compute_file_idで計算してから明示的に挿入する。未移行のDBでは従来どおり
        AUTOINCREMENTに任せる。"""
        now = _now()
        path = Path(rel_path)
        mtime_iso = dt.datetime.fromtimestamp(stat.st_mtime, dt.timezone.utc).isoformat()
        if self.is_global_id_migrated():
            volume_guid, subpath = self._get_drive_natural_key(drive_id)
            file_id = self._assign_file_id(volume_guid, subpath, rel_path)
            self.conn.execute(
                "INSERT INTO files(file_id, drive_id, rel_path, file_name, ext, size_bytes, mtime_utc, "
                "content_hash, canonical_file_id, status, vector_synced, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?)",
                (file_id, drive_id, rel_path, path.name, path.suffix.lstrip("."), stat.st_size,
                 mtime_iso, content_hash, canonical_file_id, now, now),
            )
            return file_id
        cur = self.conn.execute(
            "INSERT INTO files(drive_id, rel_path, file_name, ext, size_bytes, mtime_utc, "
            "content_hash, canonical_file_id, status, vector_synced, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'active', 0, ?, ?)",
            (drive_id, rel_path, path.name, path.suffix.lstrip("."), stat.st_size,
             mtime_iso, content_hash, canonical_file_id, now, now),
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
            "canonical_file_id = ?, phash = NULL, vector_synced = 0, "
            "caption_ja = NULL, caption_model = NULL, caption_generated_at = NULL, "
            "updated_at = ? WHERE file_id = ?",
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

    def update_caption(self, file_id: int, caption: str, model_name: str) -> None:
        """VLMが生成した日本語説明文を保存する(Phase6)。update_feature_resultと同様の
        パターン。files_caption_ftsへの反映はfiles_caption_auトリガーに任せる。"""
        self.conn.execute(
            "UPDATE files SET caption_ja = ?, caption_model = ?, caption_generated_at = ?, "
            "updated_at = ? WHERE file_id = ?",
            (caption, model_name, _now(), _now(), file_id),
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

    # --- sharing(基本設計書21.4章・詳細設計書8.1章・8.7章、計画) ---
    def get_sync_state(self) -> SyncState | None:
        row = self.conn.execute(
            "SELECT shared_dest, base_seq, publisher_id FROM sync_state LIMIT 1"
        ).fetchone()
        return SyncState(row["shared_dest"], row["base_seq"], row["publisher_id"]) if row else None

    def set_sync_state(self, shared_dest: str, base_seq: int, publisher_id: str) -> None:
        """1行限り(常に全行削除→挿入で置き換える)。"""
        self.conn.execute("DELETE FROM sync_state")
        self.conn.execute(
            "INSERT INTO sync_state(shared_dest, base_seq, publisher_id) VALUES (?, ?, ?)",
            (shared_dest, base_seq, publisher_id),
        )

    def snapshot_checkout_baseline(self) -> None:
        """現在のfiles/drivesの軽量な内容(diff_against_baselineが使う列のみ)を
        checkout_baseline_*へ丸ごと置き換える。チェックアウト/公開成功のたびに
        呼ぶ(1世代のみ保持、履歴として積み上げない)。"""
        self.conn.execute("DELETE FROM checkout_baseline_files")
        self.conn.execute(
            "INSERT INTO checkout_baseline_files(file_id, content_hash, status, canonical_file_id) "
            "SELECT file_id, content_hash, status, canonical_file_id FROM files"
        )
        self.conn.execute("DELETE FROM checkout_baseline_drives")
        self.conn.execute(
            "INSERT INTO checkout_baseline_drives(drive_id, volume_guid, subpath) "
            "SELECT drive_id, volume_guid, subpath FROM drives"
        )

    def diff_against_baseline(self) -> tuple[list[FileRecord], list[FileRecord], list[DriveRecord]]:
        """チェックアウト/前回公開成功時点の基準(checkout_baseline_*)と現在のfiles/
        drivesを比較する(基本設計書21.4章)。戻り値は(追加されたfile行, status/
        canonical_file_idが変化したfile行, 追加されたdrive行)。"""
        added_rows = self.conn.execute(
            "SELECT f.* FROM files f LEFT JOIN checkout_baseline_files b ON f.file_id = b.file_id "
            "WHERE b.file_id IS NULL"
        ).fetchall()
        changed_rows = self.conn.execute(
            "SELECT f.* FROM files f JOIN checkout_baseline_files b ON f.file_id = b.file_id "
            "WHERE f.status != b.status OR "
            "COALESCE(f.canonical_file_id, -1) != COALESCE(b.canonical_file_id, -1)"
        ).fetchall()
        added_drive_rows = self.conn.execute(
            "SELECT d.* FROM drives d LEFT JOIN checkout_baseline_drives b ON d.drive_id = b.drive_id "
            "WHERE b.drive_id IS NULL"
        ).fetchall()
        return (
            [FileRecord.from_row(r) for r in added_rows],
            [FileRecord.from_row(r) for r in changed_rows],
            [DriveRecord(**{k: r[k] for k in r.keys()}) for r in added_drive_rows],
        )
