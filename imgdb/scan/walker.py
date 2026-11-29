"""ドライブ走査(詳細設計書8.3章)。"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Iterator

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
