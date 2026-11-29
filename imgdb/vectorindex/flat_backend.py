"""Phase1: faiss.IndexFlatIP(厳密検索、〜100万件、基本設計書13章)。"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import faiss
import numpy as np

from imgdb.vectorindex.base import atomic_write_index


class FlatBackend:
    index_type = "flat"

    def __init__(self, dim: int):
        self.dim = dim
        self._index = faiss.IndexIDMap2(faiss.IndexFlatIP(dim))

    def add(self, ids: np.ndarray, vectors: np.ndarray) -> None:
        self._index.add_with_ids(vectors.astype("float32"), ids.astype("int64"))

    def search(self, query: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        scores, ids = self._index.search(query.astype("float32").reshape(1, -1), k)
        return ids[0], scores[0]

    def remove(self, ids: np.ndarray) -> None:
        self._index.remove_ids(ids.astype("int64"))

    def iter_reconstruct(self, batch_size: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        all_ids = faiss.vector_to_array(self._index.id_map).astype("int64")
        for start in range(0, len(all_ids), batch_size):
            batch_ids = all_ids[start:start + batch_size]
            # reconstruct()をid1件ごとにPythonループで呼ぶ代わりに、faissが提供する
            # バッチ版reconstruct_batch()でまとめて行う(コードレビューで発覚。
            # index migrate時にバッチサイズ分(既定10万件)を1件ずつ呼んでいた)
            vectors = self._index.reconstruct_batch(batch_ids)
            yield batch_ids, vectors

    def save(self, path: Path) -> None:
        atomic_write_index(path, lambda tmp: faiss.write_index(self._index, str(tmp)))

    def load(self, path: Path) -> None:
        self._index = faiss.read_index(str(path))

    @property
    def count(self) -> int:
        return self._index.ntotal
