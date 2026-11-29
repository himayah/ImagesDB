"""vectors.wal 追記/再生/切り詰め(基本設計書6章・詳細設計書8.3章)。

バイナリ形式の固定長レコード: int64(canonical_file_id) + float32[dim]。
faissインデックスの最新スナップショットに対し、未反映ベクトルを逐次追記する
クラッシュ耐性ログ。チェックポイント時にスナップショットへ反映しWALを切り詰める。
"""
from __future__ import annotations

import struct
from pathlib import Path
from typing import Iterator

import numpy as np


def record_size(dim: int) -> int:
    return 8 + dim * 4


def append(path: Path, file_id: int, vector: np.ndarray) -> None:
    dim = vector.shape[0]
    with open(path, "ab") as f:
        f.write(struct.pack("<q", file_id))
        f.write(vector.astype("<f4").tobytes())
        f.flush()


def read_all(path: Path, dim: int) -> Iterator[tuple[int, np.ndarray]]:
    """壊れた(サイズが半端な)末尾レコードは無視して、それまでの完全なレコードのみ返す
    (クラッシュ時に書込み途中だったレコードは次回再度計算されるだけで実害は無い)。"""
    if not path.exists():
        return
    rec_size = record_size(dim)
    data = path.read_bytes()
    n_complete = len(data) // rec_size
    for i in range(n_complete):
        chunk = data[i * rec_size:(i + 1) * rec_size]
        file_id = struct.unpack("<q", chunk[:8])[0]
        vector = np.frombuffer(chunk[8:], dtype="<f4")
        yield file_id, vector


def truncate(path: Path) -> None:
    with open(path, "wb"):
        pass
