"""scanサブコマンドの実体(基本設計書4章・8章、詳細設計書8.3章・8.4章・10.2章)。"""
from __future__ import annotations

import logging
import queue
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from imgdb.config import AppConfig, GpuNotAvailableError
from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.i18n import t
from imgdb.ops.lock import AlreadyRunningError, acquire_exclusive_lock
from imgdb.pipeline import embedding, features
from imgdb.pipeline.items import PipelineItem, RawItem
from imgdb.pipeline.queues import SENTINEL, PipelineQueues
from imgdb.pipeline.reader import read_and_hash
from imgdb.pipeline.writer import Writer
from imgdb.scan.diff import DiffResult, classify_after_hash, handle_diff
from imgdb.scan.session import determine_scan_type
from imgdb.scan.walker import count_files_background, walk_drive
from imgdb.vectorindex import wal as vwal
from imgdb.vectorindex.loader import load_active_backend

logger = logging.getLogger("imgdb.scan")


class DriveNotFoundError(Exception):
    pass


class ScanResult:
    def __init__(self):
        self.files_seen = 0
        self.files_added = 0
        self.files_updated = 0
        self.files_skipped = 0
        self.errors = 0


def run_scan(cfg: AppConfig, drive_label: str | None, drive_id: int | None, full: bool, quiet: bool) -> int:
    """戻り値はCLI終了コード(0/3/4/5/6)。drive_label/drive_idのどちらか一方を指定する
    (GUIラッパー設計書Rev.7: GUIは表示名の変更に影響されないdrive_idを使う)。"""
    import signal

    if hasattr(signal, "SIGBREAK"):
        # GUIラッパー(ImageDB_GUI_Design.md 6章)がCREATE_NEW_PROCESS_GROUPで起動した
        # コンソール無しの子プロセスに対し、CTRL_BREAK_EVENTで「中断」を伝える手段。
        # SIGINTと同じdefault_int_handler(KeyboardInterrupt)に割り当てることで、
        # 対話シェルのCtrl+Cと完全に同じ安全な中断経路を使う。
        signal.signal(signal.SIGBREAK, signal.default_int_handler)

    db = MetadataDB(cfg.metadata_db_path)
    try:
        drive = db.get_drive_by_id(drive_id) if drive_id is not None else db.get_drive_by_label(drive_label)
        display = drive_label if drive_id is None else f"id={drive_id}"
        if drive is None:
            print(t("scan_drive_not_registered", display=display), file=sys.stderr)
            return 2
        root = db.resolve_drive_root(drive.volume_guid, drive.subpath)
        if root is None:
            print(t("scan_drive_not_found", label=drive.label), file=sys.stderr)
            return 4
        db.touch_drive(drive.drive_id)

        try:
            with acquire_exclusive_lock(cfg.ssd_root):
                return _run_scan_locked(cfg, db, drive.drive_id, root, full, quiet)
        except AlreadyRunningError as e:
            print(str(e), file=sys.stderr)
            return 6
    finally:
        db.close()


def _run_scan_locked(cfg: AppConfig, db: MetadataDB, drive_id: int, root: Path,
                      full: bool, quiet: bool) -> int:
    try:
        model, preprocess, _tok, dim = embedding.load_and_warmup(cfg.clip)
    except GpuNotAvailableError as e:
        print(str(e), file=sys.stderr)
        return 5

    # 現在アクティブなインデックス種別(flat/hnsw/ivf_pq)をそのまま使う。
    # index migrate後のscanが誤って別のflatインデックスを作ってしまわないようにするため。
    index, index_path = load_active_backend(cfg, db, dim)
    import numpy as np

    for file_id, vector in vwal.read_all(cfg.index_dir / "vectors.wal", dim):
        index.add(np.array([file_id], dtype="int64"), vector.reshape(1, -1))

    scan_type = determine_scan_type(db, drive_id, full)
    session_id = db.start_scan_session(drive_id, scan_type)

    # WAL再生分を即座に反映し、WALとスナップショットを同期させる
    # (index自体はfaissオブジェクトでスレッド親和性を持たないため、ここで一度だけcheckpointする)
    bootstrap_db = MetadataDB(cfg.metadata_db_path)
    try:
        Writer(cfg, bootstrap_db, None, index, index_path, session_id).checkpoint()
    finally:
        bootstrap_db.close()

    queues = PipelineQueues(cfg.pipeline)
    result = ScanResult()
    error_lock = threading.Lock()

    def on_feature_done(fut):
        try:
            item = fut.result()
        except features.CorruptImageError as e:
            logger.warning("corrupt image skipped: %s", e)
            with error_lock:
                result.errors += 1
            return
        except Exception:
            logger.exception("feature extraction failed")
            with error_lock:
                result.errors += 1
            return
        queues.q_feature.put(item)

    pool = ThreadPoolExecutor(max_workers=cfg.pipeline.feature_workers)

    emb_thread = threading.Thread(
        target=embedding.embedding_worker,
        args=(queues.q_feature, queues.q_embedding, cfg.clip, model, preprocess),
        daemon=True,
    )
    emb_thread.start()

    writer_stop = threading.Event()
    writer_abort = threading.Event()
    writer_error: list[BaseException] = []

    def writer_loop():
        # DB接続はこのスレッド内で作る(sqlite3接続はスレッド間で共有できないため)
        thumb_db = ThumbnailDB(cfg.thumbnails_db_path)
        writer_db = MetadataDB(cfg.metadata_db_path)
        writer = Writer(cfg, writer_db, thumb_db, index, index_path, session_id)
        try:
            while True:
                try:
                    item = queues.q_embedding.get(timeout=0.5)
                except queue.Empty:
                    if writer_abort.is_set() or writer_stop.is_set():
                        return
                    continue
                if item is SENTINEL:
                    return
                try:
                    writer.handle(item)
                except BaseException as e:  # noqa: BLE001
                    writer_error.append(e)
                    return
        finally:
            try:
                writer.checkpoint()  # 途中終了でも、それまでの進捗を必ず反映する
            except BaseException:  # noqa: BLE001
                logger.exception("final checkpoint failed")
            thumb_db.close()
            writer_db.close()

    writer_thread = threading.Thread(target=writer_loop, daemon=True)
    writer_thread.start()

    # 進捗バー表示用の対象ファイル数は、スキャン本体をブロックせずバックグラウンドで
    # 数える(詳細設計書10.2章【Rev.12】)。開始直後は分母が無いため「計測しています...」
    # と表示され、数え終わるまでの間に分母(files_total)が何度か更新されて進捗率が
    # 前より下がって見えることがあるが、スキャン開始を待たせないことを優先する。
    count_stop = threading.Event()

    def count_loop():
        count_db = MetadataDB(cfg.metadata_db_path)
        try:
            count_files_background(root, count_stop, lambda n: count_db.set_scan_total(session_id, n))
        except BaseException:  # noqa: BLE001
            logger.exception("file count failed (progress percentage will be unavailable)")
            # 計測スレッドが例外で死ぬと、以前はfiles_totalがその時点の(古い・
            # 本来より少ない)値のまま更新されなくなり、スキャンが実際には
            # 継続しているのに進捗率が100%に貼り付いたまま動かなくなる欠陥があった
            # (中断・再開を繰り返した後に発生しやすい、SQLiteの一時的なロック競合等)。
            # 中途半端に古い値を残すより、いっそ「計測不能」(NULL)にして
            # GUI側の「計測しています...」表示に戻す方が、利用者を誤解させない。
            try:
                count_db.set_scan_total(session_id, None)
            except BaseException:  # noqa: BLE001
                logger.exception("failed to clear files_total after count failure")
        finally:
            count_db.close()

    count_thread = threading.Thread(target=count_loop, daemon=True)
    count_thread.start()

    last_progress = time.monotonic()
    aborted = False
    try:
        for rel_path, stat in walk_drive(root):
            existing = db.find_by_drive_and_path(drive_id, rel_path)
            diff = handle_diff(existing, stat, db)  # missing->active復帰もここで処理される

            if diff == DiffResult.UNCHANGED:
                db.update_scan_counters(session_id, files_seen=1, files_skipped=1, last_rel_path=rel_path)
                result.files_seen += 1
                result.files_skipped += 1
                last_progress = _maybe_print_progress(quiet, last_progress, db, session_id, result.files_seen)
                continue

            raw = RawItem(path=root / rel_path, drive_id=drive_id, rel_path=rel_path, stat=stat)
            try:
                item = read_and_hash(raw, db)
            except OSError as e:
                logger.warning("read failed, skipped: %s", e)
                result.errors += 1
                continue

            if diff == DiffResult.TOUCHED:
                item.existing_file_id = existing.file_id
                resolved = classify_after_hash(existing, item.content_hash)
                if resolved == DiffResult.UNCHANGED:
                    db.update_mtime_only(existing.file_id, stat)
                    db.update_scan_counters(session_id, files_seen=1, files_skipped=1, last_rel_path=rel_path)
                    result.files_seen += 1
                    result.files_skipped += 1
                    continue
                # MODIFIED: canonical/skip_feature_extractionはread_and_hashが新content_hashで
                # 既に正しく判定済み(重複チェックをやり直した結果)なのでそのまま使う

            if item.skip_feature_extraction:
                queues.q_embedding.put(item)
                result.files_seen += 1
                result.files_added += 1 if item.existing_file_id is None else 0
                result.files_updated += 1 if item.existing_file_id is not None else 0
                continue

            fut = pool.submit(features.process, item, cfg.thumbnail)
            fut.add_done_callback(on_feature_done)
            result.files_seen += 1

            last_progress = _maybe_print_progress(quiet, last_progress, db, session_id, result.files_seen)

        pool.shutdown(wait=True)
        queues.q_feature.put(SENTINEL)
        emb_thread.join()
        writer_stop.set()
        writer_thread.join()

        if writer_error:
            raise writer_error[0]

        count_stop.set()
        missing_count = db.sweep_missing(drive_id, root)
        db.finish_scan_session(session_id, "completed")
        if not quiet:
            # missing_countを使わずに捨てるのは不自然なので、完了時の要約として
            # 表示する(コードレビューで見つかった未使用変数の指摘を兼ねて解消)
            print(
                "\n[scan] " + t(
                    "scan_done_summary", n=result.files_seen, added=result.files_added,
                    updated=result.files_updated, skipped=result.files_skipped, missing=missing_count,
                ),
                file=sys.stderr,
            )
    except KeyboardInterrupt:
        aborted = True
        count_stop.set()
        writer_abort.set()
        pool.shutdown(wait=False, cancel_futures=True)
        queues.q_feature.put(SENTINEL)
        writer_thread.join(timeout=30)
        db.finish_scan_session(session_id, "aborted")
        print("\n" + t("scan_aborted"), file=sys.stderr)
    except BaseException as e:
        count_stop.set()
        writer_stop.set()
        writer_thread.join(timeout=30)
        db.finish_scan_session(session_id, "failed", error_message=str(e))
        raise

    if aborted:
        return 1
    if result.errors > 0:
        return 3
    return 0


def _maybe_print_progress(quiet: bool, last_progress: float, db: MetadataDB, session_id: int,
                           files_seen: int) -> float:
    if quiet:
        return last_progress
    now = time.monotonic()
    if now - last_progress < 2.0:
        return last_progress
    files_total = db.get_scan_files_total(session_id)
    if files_total:
        pct = f"{min(100.0, 100.0 * files_seen / files_total):.1f}%"
        print(f"[scan] {files_seen}/{files_total} ({pct})", end="\r", file=sys.stderr)
    else:
        print(f"[scan] {t('scan_progress_counting', n=files_seen)}", end="\r", file=sys.stderr)
    return now
