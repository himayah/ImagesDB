"""多重起動防止のOSレベル排他ロック(詳細設計書8.7章)。"""
from __future__ import annotations

import msvcrt
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator


class AlreadyRunningError(Exception):
    pass


@contextmanager
def acquire_exclusive_lock(ssd_root: Path) -> Iterator[None]:
    """scan / index migrate / maintenance confirm-delete(execute=Trueの時のみ) /
    config relocate-ssdが処理開始前に呼ぶ。<ssd_root>\\imgdb.lock に対しOSレベルの
    排他ロック(msvcrt.locking)を無待機で取得する。既に他プロセスがロックを
    保持している場合は待たず即座にAlreadyRunningErrorを発生させる。
    with文を抜ける(正常終了・例外のいずれでも)とロックを解放する。
    プロセスが強制終了・クラッシュした場合もOSがプロセス終了時にファイルハンドルを
    回収してロックを解放するため、手動でのロック解除やimgdb.lockファイルの削除は
    不要(そのファイル自体は常に存在してよい無害な0バイトマーカー)。"""
    lock_path = ssd_root / "imgdb.lock"
    lock_path.touch(exist_ok=True)
    fd = os.open(str(lock_path), os.O_RDWR)
    try:
        try:
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError as e:
            raise AlreadyRunningError(
                f"既に他のimgdbプロセスが同じssd_root({ssd_root})に対して実行中です。"
            ) from e
        try:
            yield
        finally:
            with _suppress_unlock_error():
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    finally:
        os.close(fd)


@contextmanager
def _suppress_unlock_error():
    try:
        yield
    except OSError:
        pass
