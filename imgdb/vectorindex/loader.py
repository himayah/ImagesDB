"""現在アクティブなベクトルインデックス(vector_index_stateに記録された種別)を
ロードする共通ヘルパー。scan/search/migrate/relocateのいずれも、現在のindex_typeが
flat/hnsw/ivf_pqのどれであっても正しく同じインデックスに読み書きできるようにするため、
バックエンド種別の分岐をここに一本化する。"""
from __future__ import annotations

from pathlib import Path

from imgdb.config import AppConfig
from imgdb.vectorindex.flat_backend import FlatBackend
from imgdb.vectorindex.hnsw_backend import HNSWBackend
from imgdb.vectorindex.ivfpq_backend import IVFPQBackend

_BACKENDS = {"flat": FlatBackend, "hnsw": HNSWBackend, "ivf_pq": IVFPQBackend}


def load_backend_from_state(cfg: AppConfig, state) -> tuple:
    """metadata.dbのvector_index_state行からバックエンドを復元する。"""
    index_type = state["index_type"]
    dim = state["dim"]
    cls = _BACKENDS[index_type]
    backend = cls(dim) if index_type != "ivf_pq" else cls(dim, **cfg.vector_index.ivf_pq)
    backend.load(Path(state["index_file_path"]))
    return backend, dim


def load_active_backend(cfg: AppConfig, meta_db, dim: int):
    """scanが使う: vector_index_stateが無ければ(初回scan)新規にFlatBackendを作る。
    既にあれば、その時点でアクティブな種別(flat/hnsw/ivf_pq)でロードする。"""
    state = meta_db.get_vector_index_state("main")
    if state is None:
        index_path = cfg.index_dir / "main.flat.faiss"
        return FlatBackend(dim), index_path
    backend, _dim = load_backend_from_state(cfg, state)
    return backend, Path(state["index_file_path"])
