"""config relocate-ssd の実体(詳細設計書8.7章Rev.7・Rev.8)。"""
from __future__ import annotations

import json
import os
import shutil
import signal
import sqlite3
import sys
import time
from pathlib import Path

from imgdb.config import AppConfig, write_config

MARKER_IN_PROGRESS = ".imgdb_relocating"
MARKER_VERIFIED = ".imgdb_relocated_ok"
PROGRESS_FILE = ".imgdb_relocating_progress.json"
_DATA_SUBDIRS = ("db", "index")


class RelocationError(Exception):
    """移行先が不正(空でない/空き容量不足)。終了コード2。"""


class RelocationFailedError(Exception):
    """コピーまたは整合性検証に失敗。終了コード1。"""


class RelocationAborted(Exception):
    """二段階Ctrl+Cガードで利用者が中断。終了コード3。"""


def _dir_size(path: Path) -> int:
    total = 0
    if not path.exists():
        return 0
    for p in path.rglob("*"):
        if p.is_file():
            total += p.stat().st_size
    return total


def _validate_dest(cfg: AppConfig, dest: Path) -> None:
    # 移行先が移行元(ssd_root)そのものだった場合、models/・logs/が常に存在するため
    # 下の「空でない」チェックには最終的に引っかかるが、エラーメッセージが「空の
    # フォルダを指定してください」では誤解を招く(移行先と移行元が同じこと自体が
    # 問題だと伝わらない、コードレビューで発覚)。先に明示的にチェックして分かりやすい
    # メッセージを出す
    if dest.resolve() == cfg.ssd_root.resolve():
        raise RelocationError("移行先が現在のDB保存先と同じです。別のフォルダを指定してください。")
    dest.mkdir(parents=True, exist_ok=True)
    existing = {p.name for p in dest.iterdir()}
    allowed = {MARKER_IN_PROGRESS, MARKER_VERIFIED, PROGRESS_FILE, *_DATA_SUBDIRS}
    if existing and not existing.issubset(allowed):
        raise RelocationError(
            f"移行先フォルダが空ではありません: {dest}。空のフォルダを指定してください。"
        )
    source_size = sum(_dir_size(cfg.ssd_root / d) for d in _DATA_SUBDIRS)
    free_space = shutil.disk_usage(dest).free
    if free_space < source_size:
        raise RelocationError(
            f"移行先の空き容量が不足しています(必要: {source_size}バイト、空き: {free_space}バイト)。"
        )


class _InterruptGuard:
    """1回目のCtrl+Cは警告のみ、10秒以内の2回目で実際に中断する(詳細設計書8.7章)。"""

    def __init__(self, window_seconds: float = 10.0):
        self.window_seconds = window_seconds
        self._first_press_at: float | None = None
        self.aborted = False
        self._prev_handler = None

    def __enter__(self) -> "_InterruptGuard":
        self._prev_handler = signal.signal(signal.SIGINT, self._handle)
        self._prev_break_handler = None
        if hasattr(signal, "SIGBREAK"):
            # GUIラッパー(ImageDB_GUI_Design.md 9.2章)はCTRL_BREAK_EVENTで中断を伝える。
            # GUI側で既に確認ダイアログを一度表示済みのため、ここでは二段階ガードを経ず
            # 即座に中断する(CLI取扱説明書5.9章)。
            self._prev_break_handler = signal.signal(signal.SIGBREAK, self._handle_immediate)
        return self

    def __exit__(self, *exc) -> None:
        signal.signal(signal.SIGINT, self._prev_handler)
        if self._prev_break_handler is not None:
            signal.signal(signal.SIGBREAK, self._prev_break_handler)

    def _handle_immediate(self, signum, frame) -> None:
        self.aborted = True

    def _handle(self, signum, frame) -> None:
        now = time.monotonic()
        if self._first_press_at is not None and (now - self._first_press_at) <= self.window_seconds:
            self.aborted = True
            return
        self._first_press_at = now
        print(
            "\n中断すると次回は最初からコピーをやり直すことになります。"
            "本当に中断する場合は10秒以内にもう一度Ctrl+Cを押してください。",
            file=sys.stderr,
        )


def _copy_tree_with_progress(cfg: AppConfig, dest: Path, guard: _InterruptGuard) -> None:
    files = []
    total_bytes = 0
    for d in _DATA_SUBDIRS:
        src_dir = cfg.ssd_root / d
        if not src_dir.exists():
            continue
        for p in src_dir.rglob("*"):
            if p.is_file() and p.name != "imgdb.lock":
                files.append(p)
                total_bytes += p.stat().st_size

    copied_bytes = 0
    last_write = 0.0
    for src_file in files:
        if guard.aborted:
            raise RelocationAborted("利用者による中断")
        rel = src_file.relative_to(cfg.ssd_root)
        dest_file = dest / rel
        dest_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src_file, dest_file)
        copied_bytes += src_file.stat().st_size

        now = time.monotonic()
        if now - last_write >= 1.0 or copied_bytes == total_bytes:
            progress = {"copied_bytes": copied_bytes, "total_bytes": total_bytes}
            (dest / PROGRESS_FILE).write_text(json.dumps(progress), encoding="utf-8")
            print(
                f"[relocate-ssd] {copied_bytes}/{total_bytes} bytes copied", end="\r", file=sys.stderr
            )
            last_write = now


def _verify(cfg: AppConfig, dest: Path) -> None:
    for name in ("db/metadata.db", "db/thumbnails.db"):
        db_path = dest / name
        if not db_path.exists():
            continue
        conn = sqlite3.connect(str(db_path))
        try:
            row = conn.execute("PRAGMA integrity_check").fetchone()
            if row[0] != "ok":
                raise RelocationFailedError(f"{name} の整合性検証に失敗しました: {row[0]}")
        finally:
            conn.close()

    meta_conn = sqlite3.connect(str(cfg.metadata_db_path))
    try:
        row = meta_conn.execute(
            "SELECT vector_count FROM vector_index_state WHERE index_name = 'main'"
        ).fetchone()
        expected = row[0] if row else 0
    finally:
        meta_conn.close()

    dest_meta_conn = sqlite3.connect(str(dest / "db" / "metadata.db"))
    try:
        row = dest_meta_conn.execute(
            "SELECT vector_count FROM vector_index_state WHERE index_name = 'main'"
        ).fetchone()
        actual = row[0] if row else 0
    finally:
        dest_meta_conn.close()

    if expected != actual:
        raise RelocationFailedError(
            f"ベクトル件数が一致しません(移行元: {expected}, 移行先: {actual})"
        )


def relocate_ssd_root(cfg: AppConfig, config_path: Path, dest: Path) -> None:
    """`imgdb config relocate-ssd --dest <dest>`の実体(詳細設計書8.7章)。"""
    _validate_dest(cfg, dest)

    marker_progress = dest / MARKER_IN_PROGRESS
    marker_verified = dest / MARKER_VERIFIED

    if not marker_verified.exists():
        # 前回の中断の痕跡(不完全なコピー)が残っていれば消してからやり直す
        if marker_progress.exists():
            for d in _DATA_SUBDIRS:
                shutil.rmtree(dest / d, ignore_errors=True)
            with open(marker_progress, "w"):
                pass
        else:
            marker_progress.touch()

        guard = _InterruptGuard()
        with guard:
            _copy_tree_with_progress(cfg, dest, guard)

        _verify(cfg, dest)
        marker_progress.rename(marker_verified)

    import dataclasses

    new_cfg = dataclasses.replace(cfg, ssd_root=dest)
    write_config(config_path, new_cfg)

    progress_file = dest / PROGRESS_FILE
    if progress_file.exists():
        os.remove(progress_file)
    if marker_verified.exists():
        os.remove(marker_verified)
