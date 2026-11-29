import numpy as np
import pytest

from imgdb.vectorindex.flat_backend import FlatBackend
from imgdb.vectorindex.hnsw_backend import HNSWBackend
from imgdb.vectorindex.ivfpq_backend import IVFPQBackend


def _random_unit_vectors(n, dim, seed=0):
    rng = np.random.default_rng(seed)
    v = rng.normal(size=(n, dim)).astype("float32")
    v /= np.linalg.norm(v, axis=1, keepdims=True)
    return v


def test_flat_backend_add_search_save_load(tmp_path):
    dim = 16
    backend = FlatBackend(dim)
    ids = np.arange(100, 110, dtype="int64")
    vectors = _random_unit_vectors(10, dim)
    backend.add(ids, vectors)
    assert backend.count == 10

    found_ids, scores = backend.search(vectors[0], k=1)
    assert found_ids[0] == 100

    path = tmp_path / "idx.faiss"
    backend.save(path)
    assert path.exists()

    reloaded = FlatBackend(dim)
    reloaded.load(path)
    assert reloaded.count == 10
    found_ids2, _ = reloaded.search(vectors[0], k=1)
    assert found_ids2[0] == 100


def test_flat_backend_remove(tmp_path):
    dim = 8
    backend = FlatBackend(dim)
    ids = np.array([1, 2, 3], dtype="int64")
    vectors = _random_unit_vectors(3, dim)
    backend.add(ids, vectors)
    backend.remove(np.array([2], dtype="int64"))
    assert backend.count == 2


def test_flat_backend_iter_reconstruct_roundtrip(tmp_path):
    dim = 8
    backend = FlatBackend(dim)
    ids = np.arange(5, dtype="int64")
    vectors = _random_unit_vectors(5, dim)
    backend.add(ids, vectors)

    seen_ids = []
    for batch_ids, batch_vecs in backend.iter_reconstruct(batch_size=2):
        seen_ids.extend(batch_ids.tolist())
        assert batch_vecs.shape[1] == dim
    assert sorted(seen_ids) == list(range(5))


def test_hnsw_backend_add_search(tmp_path):
    dim = 16
    backend = HNSWBackend(dim)
    ids = np.arange(50, dtype="int64")
    vectors = _random_unit_vectors(50, dim)
    backend.add(ids, vectors)
    assert backend.count == 50
    found_ids, _ = backend.search(vectors[10], k=1)
    assert found_ids[0] == 10


def test_hnsw_backend_save_load(tmp_path):
    dim = 16
    backend = HNSWBackend(dim)
    ids = np.arange(30, dtype="int64")
    vectors = _random_unit_vectors(30, dim)
    backend.add(ids, vectors)
    path = tmp_path / "hnsw.faiss"
    backend.save(path)
    reloaded = HNSWBackend(dim)
    reloaded.load(path)
    assert reloaded.count == 30


def test_ivfpq_backend_train_add_reconstruct(tmp_path):
    dim = 32
    backend = IVFPQBackend(dim, nlist=4, m=4, nbits=4)
    train_vectors = _random_unit_vectors(200, dim, seed=1)
    backend.train(train_vectors)
    ids = np.arange(1000, 1050, dtype="int64")
    vectors = _random_unit_vectors(50, dim, seed=2)
    backend.add(ids, vectors)
    assert backend.count == 50

    seen_ids = set()
    for batch_ids, batch_vecs in backend.iter_reconstruct(batch_size=10):
        seen_ids.update(batch_ids.tolist())
        assert batch_vecs.shape[1] == dim
    assert seen_ids == set(ids.tolist())

    path = tmp_path / "ivfpq.faiss"
    backend.save(path)
    reloaded = IVFPQBackend(dim, nlist=4, m=4, nbits=4)
    reloaded.load(path)
    assert reloaded.count == 50
    # reconstruct after reload should also work via Hashtable direct map
    vec = reloaded._index.reconstruct(int(ids[0]))
    assert vec.shape[0] == dim
