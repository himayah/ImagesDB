"""ドライブ走査(詳細設計書8.3章)。"""
from __future__ import annotations

import os
import threading
import time
from pathlib import Path
from typing import Callable, Iterator

# 対象とする画像拡張子(基本設計書1章「画像ファイル」が対象)。
# これが無いと、OSの巨大なシステムファイル(pagefile.sys等)まで読み込もうとしてしまう。
IMAGE_EXTENSIONS = {
    ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".tif", ".tiff", ".webp", ".heic", ".heif",
}


def walk_drive(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """rel_path('/'正規化)とstatを返す。シンボリックリンク・ジャンクションは辿らない。
    IMAGE_EXTENSIONS以外の拡張子は対象外とする。"""
    root = Path(root)
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = [d for d in dirnames if not os.path.islink(os.path.join(dirpath, d))]
        for name in filenames:
            if Path(name).suffix.lower() not in IMAGE_EXTENSIONS:
                continue
            full = Path(dirpath) / name
            if full.is_symlink():
                continue
            try:
                st = full.stat()
            except OSError:
                continue
            rel = full.relative_to(root).as_posix()
            yield rel, st


def count_files_background(root: Path, stop: threading.Event, on_count: Callable[[int], None],
                            interval: float = 1.0) -> int:
    """進捗バー表示用に対象ファイル数を数える(詳細設計書10.2章【Rev.12】)。
    スキャン本体をブロックしないよう、呼び出し側が別スレッドで実行することを想定する。
    on_countはおよそinterval秒ごと(数え終わった時は必ず)に、その時点での件数で呼ばれる。
    stopがセットされたら、最後に数えた件数を返してすぐに中断する(未確定のまま終わる)。"""
    counted = 0
    last = time.monotonic()
    for _ in walk_drive(root):
        counted += 1
        if stop.is_set():
            break
        now = time.monotonic()
        if now - last >= interval:
            on_count(counted)
            last = now
    # stopによる中断・ループの正常終了のいずれであっても、最後に数えた時点の件数を
    # 必ず1回報告する。以前はstop.is_set()時に即returnしており、ここを素通りして
    # いた結果、呼び出し側(scan/runner.py)のcount_stop.set()(スキャン完了直後)が
    # 計測スレッドの完了よりわずかに早いだけで、本来の最終件数より少ない、約1秒前の
    # 古い値がfiles_totalに残ったまま更新されなくなる欠陥があった
    on_count(counted)
    return counted
