"""グローバルID移行(基本設計書21.3章・詳細設計書8.7章、Phase5、計画)。
`imgdb maintenance migrate-ids`の実体。既存のローカル連番ID(AUTOINCREMENT)を、
volume_guid/subpath/rel_pathから決定的に計算した64bit値へ付け替える1回限りの
移行処理。再スキャンは行わない。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from imgdb.config import AppConfig
from imgdb.db.metadata import MetadataDB, compute_drive_id, compute_file_id
from imgdb.i18n import t
from imgdb.vectorindex.flat_backend import FlatBackend
from imgdb.vectorindex.hnsw_backend import HNSWBackend
from imgdb.vectorindex.ivfpq_backend import IVFPQBackend
from imgdb.vectorindex.loader import load_backend_from_state
from imgdb.vectorindex import wal as vwal

_BACKENDS = {"flat": FlatBackend, "hnsw": HNSWBackend, "ivf_pq": IVFPQBackend}


class IdMigrationError(Exception):
    pass


@dataclass
class IdMigrationResult:
    already_migrated: bool
    drives_migrated: int = 0
    files_migrated: int = 0
    vectors_migrated: int = 0


def _assign_new_drive_id(volume_guid: str, subpath: str, used_ids: set[int]) -> int:
    salt = 0
    while True:
        candidate = compute_drive_id(volume_guid, subpath, salt)
        if candidate not in used_ids:
            return candidate
        salt += 1
        if salt > 1000:
            raise IdMigrationError(f"drive id collision could not be resolved: {volume_guid}/{subpath}")


def _assign_new_file_id(volume_guid: str, subpath: str, rel_path: str, used_ids: set[int]) -> int:
    salt = 0
    while True:
        candidate = compute_file_id(volume_guid, subpath, rel_path, salt)
        if candidate not in used_ids:
            return candidate
        salt += 1
        if salt > 1000:
            raise IdMigrationError(f"file id collision could not be resolved: {volume_guid}/{subpath}/{rel_path}")


def _migrate_drives(old_db: MetadataDB, new_db: MetadataDB) -> dict[int, int]:
    old_drives = old_db.conn.execute("SELECT * FROM drives ORDER BY drive_id").fetchall()
    id_map: dict[int, int] = {}
    used_ids: set[int] = set()
    for row in old_drives:
        new_id = _assign_new_drive_id(row["volume_guid"], row["subpath"], used_ids)
        used_ids.add(new_id)
        id_map[row["drive_id"]] = new_id
        new_db.conn.execute(
            "INSERT INTO drives(drive_id, volume_guid, subpath, volume_serial, label, "
            "capacity_bytes, first_seen_at, last_seen_at, notes) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id, row["volume_guid"], row["subpath"], row["volume_serial"], row["label"],
             row["capacity_bytes"], row["first_seen_at"], row["last_seen_at"], row["notes"]),
        )
    return id_map


def _migrate_files(old_db: MetadataDB, new_db: MetadataDB,
                    drive_id_map: dict[int, int]) -> tuple[dict[int, int], dict[int, int]]:
    """戻り値は(旧file_id -> 新file_idの対応表, 旧file_id -> その行が属する
    content_hashグループの新canonical idの対応表)。後者は_migrate_vectorsが
    faissのベクトルidを付け替える際に使う(新IDの大小関係は旧DBでの発見順と
    無関係なため、旧canonical行が新IDでも最小とは限らず、グループ内で別の
    行が新canonicalに繰り上がることがある)。"""
    old_rows = old_db.conn.execute("SELECT * FROM files ORDER BY file_id").fetchall()
    drive_natural_keys = {
        r["drive_id"]: (r["volume_guid"], r["subpath"])
        for r in old_db.conn.execute("SELECT drive_id, volume_guid, subpath FROM drives").fetchall()
    }

    file_id_map: dict[int, int] = {}
    used_ids: set[int] = set()
    for row in old_rows:
        volume_guid, subpath = drive_natural_keys[row["drive_id"]]
        new_id = _assign_new_file_id(volume_guid, subpath, row["rel_path"], used_ids)
        used_ids.add(new_id)
        file_id_map[row["file_id"]] = new_id

    # content_hashでグループ化し、新file_id最小の行をcanonicalに再計算する
    # (基本設計書21.3章: 発見順ではなく、複数人が独立に発見しても同じ結論になる
    # 決定的な基準)。
    groups_by_hash: dict[str, list[int]] = {}
    for row in old_rows:
        groups_by_hash.setdefault(row["content_hash"], []).append(file_id_map[row["file_id"]])
    canonical_new_id_by_hash = {h: min(new_ids) for h, new_ids in groups_by_hash.items()}

    new_canonical_of: dict[int, int | None] = {}
    canonical_new_id_by_old_file_id: dict[int, int] = {}
    for row in old_rows:
        new_id = file_id_map[row["file_id"]]
        group_canonical = canonical_new_id_by_hash[row["content_hash"]]
        new_canonical_of[new_id] = None if new_id == group_canonical else group_canonical
        canonical_new_id_by_old_file_id[row["file_id"]] = group_canonical

    ordered = sorted(old_rows, key=lambda r: 0 if new_canonical_of[file_id_map[r["file_id"]]] is None else 1)
    for row in ordered:
        new_id = file_id_map[row["file_id"]]
        new_db.conn.execute(
            "INSERT INTO files(file_id, drive_id, rel_path, file_name, ext, size_bytes, mtime_utc, "
            "content_hash, canonical_file_id, phash, width, height, exif_taken_at, exif_camera, "
            "exif_json, status, missing_since, vector_synced, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_id, drive_id_map[row["drive_id"]], row["rel_path"], row["file_name"], row["ext"],
             row["size_bytes"], row["mtime_utc"], row["content_hash"], new_canonical_of[new_id],
             row["phash"], row["width"], row["height"], row["exif_taken_at"], row["exif_camera"],
             row["exif_json"], row["status"], row["missing_since"], row["vector_synced"],
             row["created_at"], row["updated_at"]),
        )
    return file_id_map, canonical_new_id_by_old_file_id


def _migrate_scan_sessions(old_db: MetadataDB, new_db: MetadataDB, drive_id_map: dict[int, int]) -> None:
    rows = old_db.conn.execute("SELECT * FROM scan_sessions ORDER BY session_id").fetchall()
    for row in rows:
        new_drive_id = drive_id_map.get(row["drive_id"]) if row["drive_id"] is not None else None
        new_db.conn.execute(
            "INSERT INTO scan_sessions(drive_id, scan_type, started_at, finished_at, status, "
            "files_total, files_seen, files_added, files_updated, files_skipped, last_rel_path, "
            "error_message) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (new_drive_id, row["scan_type"], row["started_at"], row["finished_at"], row["status"],
             row["files_total"], row["files_seen"], row["files_added"], row["files_updated"],
             row["files_skipped"], row["last_rel_path"], row["error_message"]),
        )


def _migrate_vectors(cfg: AppConfig, old_db: MetadataDB,
                      canonical_new_id_by_old_file_id: dict[int, int]) -> tuple[int, Path | None, str | None, int | None]:
    old_state = old_db.get_vector_index_state("main")
    if old_state is None:
        return 0, None, None, None
    old_backend, dim = load_backend_from_state(cfg, old_state)
    index_type = old_state["index_type"]

    # 直前のscanがcheckpoint前に中断・クラッシュしていた場合、vectors.walに
    # まだ.faissスナップショットへ反映されていないベクトルが残っている可能性がある
    # (scan/runner.pyは次回scan開始時にのみこれを再生するため、scanより前に
    # migrate-idsが実行されるとこれらを見逃してしまう)。old_backendへ先に再生して
    # からiter_reconstruct()で読み出すことで、これらも確実に移行対象へ含める。
    wal_path = cfg.index_dir / "vectors.wal"
    for old_file_id, vector in vwal.read_all(wal_path, dim):
        old_backend.add(np.array([old_file_id], dtype="int64"), vector.reshape(1, -1))

    cls = _BACKENDS[index_type]
    new_backend = cls(dim) if index_type != "ivf_pq" else cls(dim, **cfg.vector_index.ivf_pq)

    chunk_size = cfg.vector_index.migrate_chunk_size
    if index_type == "ivf_pq":
        sample_size = min(old_backend.count, 100_000)
        for _ids, vectors in old_backend.iter_reconstruct(sample_size):
            new_backend.train(vectors)
            break

    migrated = 0
    for ids, vectors in old_backend.iter_reconstruct(chunk_size):
        new_ids = np.array([canonical_new_id_by_old_file_id[int(i)] for i in ids], dtype="int64")
        new_backend.add(new_ids, vectors)
        migrated += len(new_ids)

    if new_backend.count != old_backend.count:
        raise IdMigrationError(
            t("migrate_ids_vector_count_mismatch", old=old_backend.count, new=new_backend.count)
        )

    building_path = cfg.index_dir / f"main.{index_type}.faiss.migrating"
    new_backend.save(building_path)
    return migrated, building_path, index_type, dim


def migrate_ids(cfg: AppConfig) -> IdMigrationResult:
    """`imgdb maintenance migrate-ids`の実体。既に移行済みなら何もせず
    IdMigrationResult(already_migrated=True)を返す(冪等)。ローカルのfaiss
    インデックスを書き換えるため、呼び出し側(cli.py)がacquire_exclusive_lock
    (cfg.ssd_root)で囲んで呼ぶこと(既存のrelocate_ssd_root/index migrate等と
    同じ、ロックの取得箇所をCLI層に揃える流儀)。"""
    with MetadataDB(cfg.metadata_db_path) as old_db:
        if old_db.is_global_id_migrated():
            return IdMigrationResult(already_migrated=True)

        new_db_path = cfg.db_dir / "metadata.db.migrating"
        new_wal = Path(str(new_db_path) + "-wal")
        new_shm = Path(str(new_db_path) + "-shm")
        for p in (new_db_path, new_wal, new_shm):
            if p.exists():
                os.remove(p)

        new_index_path: Path | None = None
        index_type: str | None = None
        try:
            new_db = MetadataDB(new_db_path)
            try:
                drive_id_map = _migrate_drives(old_db, new_db)
                file_id_map, canonical_new_id_by_old_file_id = _migrate_files(old_db, new_db, drive_id_map)
                _migrate_scan_sessions(old_db, new_db, drive_id_map)

                old_drive_count = len(old_db.list_drives())
                new_drive_count = len(new_db.list_drives())
                old_file_count = old_db.conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
                new_file_count = new_db.conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
                if old_drive_count != new_drive_count or old_file_count != new_file_count:
                    raise IdMigrationError(t(
                        "migrate_ids_row_count_mismatch",
                        old_drives=old_drive_count, new_drives=new_drive_count,
                        old_files=old_file_count, new_files=new_file_count,
                    ))

                vectors_migrated, new_index_path, index_type, dim = _migrate_vectors(
                    cfg, old_db, canonical_new_id_by_old_file_id
                )
                if new_index_path is not None:
                    # new_dbには最終的な(.migratingではない)配置先パスを記録する:
                    # このすぐ後でos.replaceにより実際にそこへ配置されるため、
                    # metadata.db側の記録とディスク上の実体を一致させる。
                    final_index_path = cfg.index_dir / f"main.{index_type}.faiss"
                    new_db.upsert_vector_index_state(
                        "main", index_type, vectors_migrated, dim, vectors_migrated, str(final_index_path)
                    )

                new_db.mark_global_id_migrated()
            finally:
                new_db.close()
        except BaseException:
            for p in (new_db_path, new_wal, new_shm, new_index_path):
                if p is not None and Path(p).exists():
                    os.remove(p)
            raise

    # 検証成功。index→metadata.dbの順で本番へ切替える: metadata.db側の移行済み
    # フラグ切替を最後にすることで、途中クラッシュ時も「未移行」判定が保たれ、
    # 再実行で(index再構築を含め)自然に収束する。
    if new_index_path is not None:
        final_index_path = cfg.index_dir / f"main.{index_type}.faiss"
        bak_path = Path(str(final_index_path) + ".bak")
        if final_index_path.exists():
            os.replace(final_index_path, bak_path)
        os.replace(new_index_path, final_index_path)
        # vectors.walの内容(あれば)は_migrate_vectors内で既にold_backend経由で
        # 新インデックスへ取り込み済みなので、旧IDのまま残しておくと次回scan起動時
        # (scan/runner.pyのWAL再生)に古いIDのベクトルを誤って追加してしまう。
        vwal.truncate(cfg.index_dir / "vectors.wal")

    os.replace(new_db_path, cfg.metadata_db_path)
    for p in (new_wal, new_shm):
        if p.exists():
            os.remove(p)

    return IdMigrationResult(
        already_migrated=False, drives_migrated=len(drive_id_map),
        files_migrated=len(file_id_map), vectors_migrated=vectors_migrated,
    )
