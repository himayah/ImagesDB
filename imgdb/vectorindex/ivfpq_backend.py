"""Phase4: faiss.IndexIVFPQ(500万件〜、量化圧縮、基本設計書13章)。"""
from __future__ import annotations

from pathlib import Path
from typing import Iterator

import faiss
import numpy as np

from imgdb.vectorindex.base import atomic_write_index


class IVFPQBackend:
    index_type = "ivf_pq"

    def __init__(self, dim: int, nlist: int = 4096, m: int = 64, nbits: int = 8):
        self.dim = dim
        quantizer = faiss.IndexFlatIP(dim)
        self._index = faiss.IndexIVFPQ(quantizer, dim, nlist, m, nbits, faiss.METRIC_INNER_PRODUCT)
        # canonical_file_idは0..ntotal-1の連番ではないため、Hashtable方式のdirect map
        # (任意のidでreconstruct()できるようにする)を使う(デフォルトのArray方式は不可)。
        self._index.set_direct_map_type(faiss.DirectMap.Hashtable)

    def train(self, sample_vectors: np.ndarray) -> None:
        self._index.train(sample_vectors.astype("float32"))

    def add(self, ids: np.ndarray, vectors: np.ndarray) -> None:
        self._index.add_with_ids(vectors.astype("float32"), ids.astype("int64"))

    def search(self, query: np.ndarray, k: int) -> tuple[np.ndarray, np.ndarray]:
        scores, ids = self._index.search(query.astype("float32").reshape(1, -1), k)
        return ids[0], scores[0]

    def remove(self, ids: np.ndarray) -> None:
        self._index.remove_ids(ids.astype("int64"))

    def _all_ids(self) -> np.ndarray:
        invlists = self._index.invlists
        chunks = []
        for list_no in range(invlists.nlist):
            size = invlists.list_size(list_no)
            if size == 0:
                continue
            ptr = invlists.get_ids(list_no)
            chunks.append(faiss.rev_swig_ptr(ptr, size).copy())
            invlists.release_ids(list_no, ptr)
        return np.concatenate(chunks) if chunks else np.array([], dtype="int64")

    def iter_reconstruct(self, batch_size: int) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        all_ids = self._all_ids()
        for start in range(0, len(all_ids), batch_size):
            batch_ids = all_ids[start:start + batch_size]
            # reconstruct()をid1件ごとにPythonループで呼ぶ代わりに、faissが提供する
            # バッチ版reconstruct_batch()でまとめて行う(コードレビューで発覚。
            # DirectMap.Hashtable設定済みのIVF-PQでも正しく動くことを実機で確認済み)
            vectors = self._index.reconstruct_batch(batch_ids)
            yield batch_ids, vectors

    def save(self, path: Path) -> None:
        atomic_write_index(path, lambda tmp: faiss.write_index(self._index, str(tmp)))

    def load(self, path: Path) -> None:
        self._index = faiss.read_index(str(path))
        self._index.set_direct_map_type(faiss.DirectMap.Hashtable)

    @property
    def count(self) -> int:
        return self._index.ntotal
