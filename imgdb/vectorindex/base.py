"""VectorIndexBackend Protocol(詳細設計書8.5章)。"""
from __future__ import annotations

import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Iterator, Protocol

import numpy as np


class VectorIndexBackend(Protocol):
    def add(self, ids: np.ndarray, vectors: np.ndarray) -> None: ...
    def search(self, query: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]: ...  # (ids, scores)
    def remove(self, ids: np.ndarray) -> None: ...
    def iter_reconstruct(self, batch_size: int) -> Iterator[tuple[np.ndarray, np.ndarray]]: ...
    def save(self, path: Path) -> None: ...
    def load(self, path: Path) -> None: ...
    @property
    def count(self) -> int: ...


def atomic_write_index(path: Path, writer) -> None:
    """tmpに書いてos.replaceでアトミック置換する共通ヘルパー。writer(tmp_path)が
    実際の書込みを行う(faiss.write_indexなど)。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=".idx_", suffix=".tmp")
    os.close(fd)
    try:
        writer(Path(tmp_name))
        os.replace(tmp_name, path)
    except BaseException:
        with suppress(OSError):
            os.remove(tmp_name)
        raise
