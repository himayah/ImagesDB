"""インデックス移行(Flat→HNSW→IVF-PQ、詳細設計書8.5章・基本設計書13章)。"""
from __future__ import annotations

import os
from pathlib import Path

from imgdb.config import AppConfig
from imgdb.db.metadata import MetadataDB
from imgdb.i18n import t
from imgdb.vectorindex.hnsw_backend import HNSWBackend
from imgdb.vectorindex.ivfpq_backend import IVFPQBackend
from imgdb.vectorindex.loader import load_backend_from_state


class IndexMigrationError(Exception):
    pass


def migrate(cfg: AppConfig, meta_db: MetadataDB, to_type: str) -> None:
    """①新バックエンド作成(IVF-PQならサンプルでtrain) ②iter_reconstructでチャンク取得
    ③新バックエンドへadd ④.buildingとして保存→検証(件数一致) ⑤os.replaceでアトミック切替
    (旧indexは.bakとして1世代保持)。検証に失敗した場合は旧インデックスを変更せずIndexMigrationErrorを
    発生させる(9章)。"""
    state = meta_db.get_vector_index_state("main")
    if state is None:
        raise IndexMigrationError(t("migrate_no_index"))
    old_backend, dim = load_backend_from_state(cfg, state)

    if to_type == "hnsw":
        new_backend = HNSWBackend(dim, **cfg.vector_index.hnsw)
    elif to_type == "ivf_pq":
        new_backend = IVFPQBackend(dim, **cfg.vector_index.ivf_pq)
        sample_size = min(old_backend.count, 100_000)
        for ids, vectors in old_backend.iter_reconstruct(sample_size):
            new_backend.train(vectors)
            break
    else:
        raise IndexMigrationError(t("migrate_unsupported_target", to_type=to_type))

    chunk_size = cfg.vector_index.migrate_chunk_size
    for ids, vectors in old_backend.iter_reconstruct(chunk_size):
        new_backend.add(ids, vectors)

    if new_backend.count != old_backend.count:
        raise IndexMigrationError(
            t("migrate_count_mismatch", old=old_backend.count, new=new_backend.count)
        )

    building_path = cfg.index_dir / f"main.{to_type}.faiss.building"
    new_backend.save(building_path)

    final_path = cfg.index_dir / f"main.{to_type}.faiss"
    bak_path = Path(str(final_path) + ".bak")
    if final_path.exists():
        os.replace(final_path, bak_path)
    os.replace(building_path, final_path)

    meta_db.upsert_vector_index_state(
        "main", to_type, new_backend.count, dim, new_backend.count, str(final_path)
    )
