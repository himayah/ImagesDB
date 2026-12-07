"""共有先への公開/チェックアウト、楽観的並行性制御(基本設計書21章・詳細設計書8.7章、
Phase5、計画)。

共有先(dest)には、オーナー/共同編集いずれのモードでも`db/metadata.db`・
`db/thumbnails.db`・`index/`というssd_rootと同一のレイアウトでスナップショットを
置く。共同編集モード(collaborative)はこれに加えて`history/`配下に版番号ごとの
個別JSONファイル(claim_seq参照)を置き、公開直前の衝突検知に使う。
"""
from __future__ import annotations

import dataclasses
import datetime as dt
import json
import os
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import numpy as np

from imgdb.config import AppConfig, ConfigError, SharingConfig, write_config
from imgdb.db.metadata import DriveRecord, FileRecord, MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.i18n import t
from imgdb.ops.backup import _copy_atomic, _vacuum_into_atomic
from imgdb.vectorindex.flat_backend import FlatBackend
from imgdb.vectorindex.hnsw_backend import HNSWBackend
from imgdb.vectorindex.ivfpq_backend import IVFPQBackend
from imgdb.vectorindex.loader import load_backend_from_state

_BACKENDS = {"flat": FlatBackend, "hnsw": HNSWBackend, "ivf_pq": IVFPQBackend}


class ShareError(Exception):
    pass


@dataclass
class ShareHistoryEntry:
    seq: int
    base_seq: int
    publisher_id: str
    published_at: str
    added_content_hashes: list[str] = field(default_factory=list)
    changed_content_hashes: list[str] = field(default_factory=list)
    added_drive_guids: list[str] = field(default_factory=list)


@dataclass
class MergeDecision:
    action: Literal["publish", "merge", "partial_merge"]
    conflicting_hashes: list[str] = field(default_factory=list)
    remaining_empty: bool = False
    claimed_seq: int | None = None
    # claim_seq成功時のみ意味を持つ、実際に公開する対象(呼び出し元のpublish_shareが
    # 再度diffを取り直さずに済むようここへ乗せる)。
    publish_file_ids: list[int] = field(default_factory=list)
    publish_drive_ids: list[int] = field(default_factory=list)


@dataclass
class ShareResult:
    dest: Path
    conflicting_hashes: list[str]
    nothing_published: bool
    invalidated: bool


@dataclass
class CheckoutResult:
    dest: Path
    seq: int


def _now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat()


# --- 版番号(history/<seq>.json)の排他的新規作成 ---

def claim_seq(dest: Path, seq: int, entry: ShareHistoryEntry) -> bool:
    """`dest/history/<seq:07d>.json`を排他的に新規作成する(基本設計書21.4章)。
    os.O_CREAT|O_EXCLによる直接のファイル作成を使う(tmp書込み後にos.replaceする方式は
    「既に存在すれば失敗する」という排他性そのものをrenameが保証しないため、ここでは
    使わない)。既に同名のファイルが存在すればFalse、新規作成に成功すればTrueを返す。"""
    history_dir = dest / "history"
    history_dir.mkdir(parents=True, exist_ok=True)
    path = history_dir / f"{seq:07d}.json"
    payload = json.dumps(dataclasses.asdict(entry), ensure_ascii=False).encode("utf-8")
    try:
        fd = os.open(str(path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    try:
        os.write(fd, payload)
    finally:
        os.close(fd)
    return True


def _read_history(dest: Path) -> list[ShareHistoryEntry]:
    history_dir = dest / "history"
    if not history_dir.exists():
        return []
    entries = []
    for p in history_dir.glob("*.json"):
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            entries.append(ShareHistoryEntry(**raw))
        except (OSError, ValueError, TypeError):
            continue
    return sorted(entries, key=lambda e: e.seq)


def _max_seq(dest: Path) -> int:
    history_dir = dest / "history"
    if not history_dir.exists():
        return 0
    seqs = []
    for p in history_dir.glob("*.json"):
        try:
            seqs.append(int(p.stem))
        except ValueError:
            continue
    return max(seqs) if seqs else 0


# --- db/index配下のスナップショットコピー(owner公開・checkout両方向で共用) ---

def _rewrite_index_file_path(metadata_db_path: Path, new_index_dir: Path) -> None:
    """vector_index_state.index_file_pathは絶対パスで保存されており、元の
    マシン/ディレクトリ構成に依存する。スナップショットを別のssd_root配下へ
    コピーした後は、閲覧者/共同編集者が`paths.ssd_root`にその場所を指定するだけで
    開けるよう、ファイル名を保ったままnew_index_dir配下を指すよう書き換える。"""
    import sqlite3

    if not metadata_db_path.exists():
        return
    conn = sqlite3.connect(str(metadata_db_path))
    try:
        row = conn.execute(
            "SELECT index_file_path FROM vector_index_state WHERE index_name = 'main'"
        ).fetchone()
        if row is not None and row[0]:
            new_path = str(new_index_dir / Path(row[0]).name)
            conn.execute(
                "UPDATE vector_index_state SET index_file_path = ? WHERE index_name = 'main'", (new_path,)
            )
            conn.commit()
    finally:
        conn.close()


def _copy_snapshot_dir(src_db_dir: Path, src_index_dir: Path,
                        dst_db_dir: Path, dst_index_dir: Path) -> None:
    """metadata.db/thumbnails.dbはVACUUM INTOで一貫したスナップショットを取り、
    index配下は単純コピーする(ops/backup.pyのrun_backupと同じ考え方、8.7章)。
    コピー後、コピー先のvector_index_state.index_file_pathをコピー先のindex配下を
    指すよう書き換える。"""
    dst_db_dir.mkdir(parents=True, exist_ok=True)
    dst_index_dir.mkdir(parents=True, exist_ok=True)
    for name in ("metadata.db", "thumbnails.db"):
        src = src_db_dir / name
        if src.exists():
            _vacuum_into_atomic(src, dst_db_dir / name)
    if src_index_dir.exists():
        for item in src_index_dir.iterdir():
            if item.is_file() and item.name != "imgdb.lock":
                _copy_atomic(item, dst_index_dir / item.name)
    _rewrite_index_file_path(dst_db_dir / "metadata.db", dst_index_dir)


def _load_scratch_backend(index_dir: Path, state) -> object:
    cls = _BACKENDS[state["index_type"]]
    backend = cls(state["dim"])
    backend.load(index_dir / Path(state["index_file_path"]).name)
    return backend


def _extract_vectors(backend, wanted_ids: set[int], chunk_size: int) -> dict[int, np.ndarray]:
    """backend(iter_reconstruct)から、wanted_idsに含まれるidのベクトルだけを
    チャンク単位で取り出す(全件を一度にメモリへ載せない、vectorindex/migrate.pyと
    同じチャンク処理の考え方)。"""
    if not wanted_ids:
        return {}
    found: dict[int, np.ndarray] = {}
    for ids, vectors in backend.iter_reconstruct(max(chunk_size, 1)):
        for idx, vid in enumerate(ids):
            vid_int = int(vid)
            if vid_int in wanted_ids:
                found[vid_int] = vectors[idx]
        if len(found) == len(wanted_ids):
            break
    return found


_FILE_COLUMNS = (
    "file_id", "drive_id", "rel_path", "file_name", "ext", "size_bytes", "mtime_utc",
    "content_hash", "canonical_file_id", "phash", "width", "height", "exif_taken_at",
    "exif_camera", "exif_json", "status", "missing_since", "vector_synced", "created_at", "updated_at",
)

_DRIVE_COLUMNS = (
    "drive_id", "volume_guid", "subpath", "volume_serial", "label", "capacity_bytes",
    "first_seen_at", "last_seen_at", "notes",
)


def _upsert_file_row(conn, rec: FileRecord) -> None:
    cols = ", ".join(_FILE_COLUMNS)
    placeholders = ", ".join("?" * len(_FILE_COLUMNS))
    conn.execute(
        f"INSERT OR REPLACE INTO files({cols}) VALUES ({placeholders})",
        tuple(getattr(rec, c) for c in _FILE_COLUMNS),
    )


def _upsert_drive_row(conn, rec: DriveRecord) -> None:
    cols = ", ".join(_DRIVE_COLUMNS)
    placeholders = ", ".join("?" * len(_DRIVE_COLUMNS))
    conn.execute(
        f"INSERT OR REPLACE INTO drives({cols}) VALUES ({placeholders})",
        tuple(getattr(rec, c) for c in _DRIVE_COLUMNS),
    )


def _publisher_id(db: MetadataDB) -> str:
    state = db.get_sync_state()
    if state is None or not state.publisher_id:
        raise ShareError(t("share_not_checked_out"))
    return state.publisher_id


# --- 公開前の差分計算・衝突検知(collaborativeモードの核心、21.4章) ---

def check_and_merge(cfg: AppConfig, dest: Path) -> MergeDecision:
    with MetadataDB(cfg.metadata_db_path) as db:
        sync_state = db.get_sync_state()
        if sync_state is None:
            raise ShareError(t("share_not_checked_out"))
        cur_base = sync_state.base_seq
        publisher_id = _publisher_id(db)
        added_files, changed_files, added_drives = db.diff_against_baseline()

    for _attempt in range(10):
        history = _read_history(dest)
        newer = [e for e in history if e.seq > cur_base]
        their_hashes: set[str] = set()
        for e in newer:
            their_hashes |= set(e.added_content_hashes) | set(e.changed_content_hashes)
        tip_seq = max([cur_base] + [e.seq for e in newer])

        my_changed_hashes = {r.content_hash for r in changed_files}
        conflicting = sorted(my_changed_hashes & their_hashes)
        publish_changed = [r for r in changed_files if r.content_hash not in conflicting]

        if not added_files and not publish_changed and not added_drives:
            return MergeDecision(
                action="partial_merge" if conflicting else "publish",
                conflicting_hashes=conflicting, remaining_empty=True,
            )

        action = "publish" if not newer else ("partial_merge" if conflicting else "merge")
        entry = ShareHistoryEntry(
            seq=tip_seq + 1, base_seq=tip_seq, publisher_id=publisher_id, published_at=_now_iso(),
            added_content_hashes=sorted({r.content_hash for r in added_files}),
            changed_content_hashes=sorted({r.content_hash for r in publish_changed}),
            added_drive_guids=sorted({r.volume_guid for r in added_drives}),
        )
        if claim_seq(dest, entry.seq, entry):
            return MergeDecision(
                action=action, conflicting_hashes=conflicting, claimed_seq=entry.seq,
                publish_file_ids=[r.file_id for r in added_files] + [r.file_id for r in publish_changed],
                publish_drive_ids=[r.drive_id for r in added_drives],
            )
        cur_base = tip_seq  # 誰かが先に確保した。新しいtipを基準に取り直してリトライ

    raise ShareError(f"could not claim a sequence number for {dest} after 10 attempts")


def _write_merged_snapshot(cfg: AppConfig, dest: Path, decision: MergeDecision) -> None:
    """collaborativeモードのスクラッチマージ(21.4章)。destの現行スナップショットを
    一時ディレクトリへコピーし、自分の公開対象(decision.publish_file_ids/
    publish_drive_ids)だけをそこへ合成してからdestへ書き戻す。"""
    with tempfile.TemporaryDirectory(prefix="imgdb_share_scratch_") as scratch_dir:
        scratch = Path(scratch_dir)
        scratch_db_dir, scratch_index_dir = scratch / "db", scratch / "index"
        _copy_snapshot_dir(dest / "db", dest / "index", scratch_db_dir, scratch_index_dir)

        with MetadataDB(cfg.metadata_db_path) as local_db, \
                MetadataDB(scratch_db_dir / "metadata.db") as scratch_db:

            for drive_id in decision.publish_drive_ids:
                drive = local_db.get_drive_by_id(drive_id)
                if drive is not None:
                    _upsert_drive_row(scratch_db.conn, drive)

            file_rows = local_db.get_files_by_ids(decision.publish_file_ids)
            # canonical行(canonical_file_id IS NULL)を先に挿入する: 重複行の
            # canonical_file_idがFOREIGN KEYで参照するため、先に無いと挿入が失敗する。
            ordered = sorted(file_rows.values(), key=lambda r: 0 if r.canonical_file_id is None else 1)

            canonical_ids_needing_vector: set[int] = set()
            with ThumbnailDB(cfg.thumbnails_db_path) as local_thumb_db, \
                    ThumbnailDB(scratch_db_dir / "thumbnails.db") as scratch_thumb_db:
                for rec in ordered:
                    _upsert_file_row(scratch_db.conn, rec)
                    raw_row = local_thumb_db.conn.execute(
                        "SELECT format, long_edge, data FROM thumbnails WHERE content_hash = ?",
                        (rec.content_hash,),
                    ).fetchone()
                    if raw_row is not None:
                        scratch_thumb_db.put(rec.content_hash, raw_row["data"],
                                              raw_row["format"], raw_row["long_edge"])
                    if rec.canonical_file_id is None and rec.vector_synced:
                        canonical_ids_needing_vector.add(rec.file_id)

            if canonical_ids_needing_vector:
                local_state = local_db.get_vector_index_state("main")
                scratch_state = scratch_db.get_vector_index_state("main")
                if local_state is not None:
                    local_backend, dim = load_backend_from_state(cfg, local_state)
                    vectors_by_id = _extract_vectors(
                        local_backend, canonical_ids_needing_vector, cfg.vector_index.migrate_chunk_size
                    )
                    if vectors_by_id:
                        if scratch_state is not None:
                            scratch_backend = _load_scratch_backend(scratch_index_dir, scratch_state)
                            index_type = scratch_state["index_type"]
                            index_file_name = f"main.{index_type}.faiss"
                        else:
                            scratch_backend = FlatBackend(dim)
                            index_type = "flat"
                            index_file_name = "main.flat.faiss"

                        ids_arr = np.array(list(vectors_by_id.keys()), dtype="int64")
                        vecs_arr = np.stack([vectors_by_id[i] for i in ids_arr.tolist()])
                        scratch_backend.remove(ids_arr)  # 冪等化(既存idがあれば先に消す)
                        scratch_backend.add(ids_arr, vecs_arr)

                        scratch_index_path = scratch_index_dir / index_file_name
                        scratch_backend.save(scratch_index_path)
                        scratch_db.upsert_vector_index_state(
                            "main", index_type, scratch_backend.count, dim,
                            scratch_backend.count, str(scratch_index_path),
                        )

        _copy_snapshot_dir(scratch_db_dir, scratch_index_dir, dest / "db", dest / "index")


def publish_share(cfg: AppConfig, dest: Path) -> ShareResult:
    """`imgdb share publish --dest <dest>`の実体(基本設計書21章・詳細設計書8.7章)。"""
    if cfg.sharing.mode == "owner":
        _copy_snapshot_dir(cfg.db_dir, cfg.index_dir, dest / "db", dest / "index")
        return ShareResult(dest=dest, conflicting_hashes=[], nothing_published=False, invalidated=False)

    decision = check_and_merge(cfg, dest)
    if decision.remaining_empty:
        return ShareResult(dest=dest, conflicting_hashes=decision.conflicting_hashes,
                            nothing_published=True, invalidated=False)

    _write_merged_snapshot(cfg, dest, decision)

    with MetadataDB(cfg.metadata_db_path) as db:
        my_publisher_id = _publisher_id(db)

    time.sleep(cfg.sharing.publish_recheck_delay_seconds)
    history_path = dest / "history" / f"{decision.claimed_seq:07d}.json"
    won = True
    try:
        on_disk = json.loads(history_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        on_disk = None
    if on_disk is not None and on_disk.get("publisher_id") != my_publisher_id:
        # クラウド同期フォルダの分岐コピー残存リスク(基本設計書21.4章3項・21.5章)。
        # ウォールクロックに依存しない決定的な基準(publisher_idの文字列比較)で
        # どちらを有効とするか機械的に決める。どちらが勝つかの基準自体はどちらでもよいが、
        # 両者が同じ基準で同じ結論に達することが重要。
        won = my_publisher_id < on_disk.get("publisher_id", "")

    if not won:
        return ShareResult(dest=dest, conflicting_hashes=decision.conflicting_hashes,
                            nothing_published=False, invalidated=True)

    with MetadataDB(cfg.metadata_db_path) as db:
        db.set_sync_state(str(dest), decision.claimed_seq, my_publisher_id)
        db.snapshot_checkout_baseline()

    return ShareResult(dest=dest, conflicting_hashes=decision.conflicting_hashes,
                        nothing_published=False, invalidated=False)


def checkout_share(cfg: AppConfig, config_path: Path, dest: Path) -> CheckoutResult:
    """`imgdb share checkout --dest <dest>`の実体(基本設計書21.4章・詳細設計書8.7章)。
    事前条件: ローカルDBがグローバルID(基本設計書21.3章)へ既に移行済みであること。
    ローカルのfaissインデックスを書き換えるため、呼び出し側(cli.py)が
    acquire_exclusive_lock(cfg.ssd_root)で囲んで呼ぶこと(ops/lock.py・既存の
    relocate_ssd_root/migrate等と同じ、ロックの取得箇所をCLI層に揃える流儀)。"""
    with MetadataDB(cfg.metadata_db_path) as check_db:
        if not check_db.is_global_id_migrated():
            raise ConfigError(t("share_checkout_requires_migration"))

    publisher_id = uuid.uuid4().hex
    max_seq = _max_seq(dest)

    if max_seq == 0:
        with MetadataDB(cfg.metadata_db_path) as db:
            # baselineが未保存(初回)の場合、diff_against_baselineは現在の
            # 全files/drives行を「追加」として返す(=自分の現ローカル全体)。
            added_files, _changed, added_drives = db.diff_against_baseline()
            entry = ShareHistoryEntry(
                seq=1, base_seq=0, publisher_id=publisher_id, published_at=_now_iso(),
                added_content_hashes=sorted({r.content_hash for r in added_files}),
                changed_content_hashes=[],
                added_drive_guids=sorted({r.volume_guid for r in added_drives}),
            )
        if claim_seq(dest, 1, entry):
            _copy_snapshot_dir(cfg.db_dir, cfg.index_dir, dest / "db", dest / "index")
            seq = 1
        else:
            # 他の参加者が先に版番号1を確保した。成功した側のスナップショットを
            # 土台としてコピーをやり直す。
            _copy_snapshot_dir(dest / "db", dest / "index", cfg.db_dir, cfg.index_dir)
            seq = _max_seq(dest)
    else:
        _copy_snapshot_dir(dest / "db", dest / "index", cfg.db_dir, cfg.index_dir)
        seq = max_seq

    with MetadataDB(cfg.metadata_db_path) as db:
        db.set_sync_state(str(dest), seq, publisher_id)
        db.snapshot_checkout_baseline()

    new_cfg = dataclasses.replace(
        cfg, sharing=SharingConfig(mode="collaborative", shared_dest=str(dest),
                                    publish_recheck_delay_seconds=cfg.sharing.publish_recheck_delay_seconds),
    )
    write_config(config_path, new_cfg)

    return CheckoutResult(dest=dest, seq=seq)
