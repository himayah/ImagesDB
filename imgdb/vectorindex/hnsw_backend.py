"""Phase3: faiss.IndexHNSWFlat(100万〜500万件、基本設計書13章)。"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import faiss
import numpy as np

from imgdb.vectorindex.base import atomic_write_index


class HNSWBackend:
    index_type = "hnsw"

    def __init__(self, dim: int, M: int = 32, ef_construction: int = 200, ef_search: int = 64):
        self.dim = dim
        base = faiss.IndexHNSWFlat(dim, M, faiss.METRIC_INNER_PRODUCT)
        base.hnsw.efConstruction = ef_construction
        base.hnsw.efSearch = ef_search
        self._index = faiss.IndexIDMap2(base)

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
            # バッチ版reconstruct_batch()でまとめて行う(コードレビューで発覚)
            vectors = self._index.reconstruct_batch(batch_ids)
            yield batch_ids, vectors

    def save(self, path: Path) -> None:
        atomic_write_index(path, lambda tmp: faiss.write_index(self._index, str(tmp)))

    def load(self, path: Path) -> None:
        self._index = faiss.read_index(str(path))

    @property
    def count(self) -> int:
        return self._index.ntotal
