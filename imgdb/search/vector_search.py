"""CLIP embeddingによるベクトル検索(詳細設計書8.6章)。"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from imgdb.config import ClipConfig, load_clip_model
from imgdb.db.metadata import MetadataDB
from imgdb.search.query import SearchQuery, SearchResult, _to_result
from imgdb.vectorindex.base import VectorIndexBackend


def run_vector_search(q: SearchQuery, index: VectorIndexBackend, meta_db: MetadataDB) -> list[SearchResult]:
    """k_over = max(top_k*16, 500) で検索し、meta_filtersでpost-filterしてスコア順にtop_k件。
    q.vectorは検索前に必ずL2正規化済みであること(embed_query_*が正規化する)。"""
    k_over = max(q.top_k * 16, 500)
    k_over = min(k_over, index.count) if index.count > 0 else 0
    if k_over == 0:
        return []
    ids, scores = index.search(q.vector, k_over)

    results: list[SearchResult] = []
    drive_label_cache: dict[int, str] = {}
    dup_count_cache: dict[int, int] = {}
    full_path_cache: dict[int, str | None] = {}
    for file_id, score in zip(ids, scores):
        if file_id < 0:
            continue
        row = meta_db.conn.execute("SELECT * FROM files WHERE file_id = ?", (int(file_id),)).fetchone()
        if row is None or row["status"] == "deleted":
            continue
        if not _passes_filters(row, q.meta_filters):
            continue
        results.append(_to_result(row, float(score), "cosine_similarity", meta_db,
                                   drive_label_cache=drive_label_cache, dup_count_cache=dup_count_cache,
                                   full_path_cache=full_path_cache))
        if len(results) >= q.top_k:
            break
    results.sort(key=lambda r: r.score, reverse=True)
    return results[: q.top_k]


def _passes_filters(row, filters: dict | None) -> bool:
    if not filters:
        return True
    if filters.get("date_from") and (row["exif_taken_at"] or "") < filters["date_from"]:
        return False
    if filters.get("date_to") and (row["exif_taken_at"] or "") > filters["date_to"]:
        return False
    if filters.get("camera") and filters["camera"] not in (row["exif_camera"] or ""):
        return False
    return True


def embed_query_text(text: str, cfg: ClipConfig) -> np.ndarray:
    import torch

    model, _preprocess, tokenizer = load_clip_model(cfg)
    with torch.no_grad():
        tokens = tokenizer([text]).to(cfg.device)
        vec = model.encode_text(tokens).cpu().numpy().astype("float32")[0]
    return vec / max(np.linalg.norm(vec), 1e-12)


def embed_query_image(path: Path, cfg: ClipConfig) -> np.ndarray:
    import torch
    from PIL import Image

    model, preprocess, _tokenizer = load_clip_model(cfg)
    img = Image.open(path).convert("RGB")
    with torch.no_grad():
        tensor = preprocess(img).unsqueeze(0).to(cfg.device)
        vec = model.encode_image(tensor).cpu().numpy().astype("float32")[0]
    return vec / max(np.linalg.norm(vec), 1e-12)
