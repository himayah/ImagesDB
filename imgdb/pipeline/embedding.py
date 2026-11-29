"""EmbeddingWorker(GPU、バッチ推論、詳細設計書8.4章)。"""
from __future__ import annotations

import logging
import queue
import time

import numpy as np

from imgdb.config import ClipConfig, load_clip_model
from imgdb.pipeline.items import PipelineItem
from imgdb.pipeline.queues import SENTINEL

logger = logging.getLogger("imgdb.pipeline.embedding")


def _normalize(vectors: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vectors / norms


def load_and_warmup(cfg: ClipConfig):
    """load_clip_model(cfg)を呼ぶ(GPU不可時はここでGpuNotAvailableErrorが発生し、
    パイプライン起動前・HDD読込開始前に処理全体を中止できる)。呼び出し側(scan/runner.py)
    がパイプラインスレッドを起動する前に同期的に呼ぶことで、致命的なGPUエラーを
    早期検出する(詳細設計書8.1章・9章)。cfg.warmup_batches回のダミー推論で
    ウォームアップする(基本設計書18章)。"""
    import torch

    model, preprocess, tokenizer = load_clip_model(cfg)
    dummy = torch.zeros(1, 3, 224, 224, device=cfg.device)
    with torch.no_grad():
        for _ in range(cfg.warmup_batches):
            model.encode_image(dummy)
    return model, preprocess, tokenizer


def embedding_worker(q_in: "queue.Queue[PipelineItem | object]",
                      q_out: "queue.Queue[PipelineItem | object]", cfg: ClipConfig, model, preprocess) -> None:
    """バッチ(cfg.batch_size件 or cfg.max_wait_ms、いずれか早い方)でGPU推論する。
    モデルは呼び出し側がload_and_warmup()で事前にロードしたものを渡す。"""
    import torch

    batch: list[PipelineItem] = []
    deadline: float | None = None

    def flush():
        nonlocal batch, deadline
        if not batch:
            return
        tensors = torch.stack([preprocess(it.clip_input) for it in batch]).to(cfg.device)
        with torch.no_grad():
            features = model.encode_image(tensors).cpu().numpy().astype("float32")
        features = _normalize(features)
        for it, vec in zip(batch, features):
            it.vector = vec
            it.clip_input = None
            q_out.put(it)
        batch = []
        deadline = None

    while True:
        timeout = None
        if deadline is not None:
            timeout = max(0.0, deadline - time.monotonic())
        try:
            item = q_in.get(timeout=timeout)
        except queue.Empty:
            flush()
            continue

        if item is SENTINEL:
            flush()
            q_out.put(SENTINEL)
            return

        batch.append(item)
        if deadline is None:
            deadline = time.monotonic() + cfg.max_wait_ms / 1000.0
        if len(batch) >= cfg.batch_size:
            flush()
