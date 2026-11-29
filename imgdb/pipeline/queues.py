"""パイプライン段間のキュー(基本設計書4章)。全キューにmaxsizeを設定し
バックプレッシャーでメモリ膨張を防止する。"""
from __future__ import annotations

import queue

from imgdb.config import PipelineConfig


class PipelineQueues:
    def __init__(self, cfg: PipelineConfig):
        sizes = cfg.queue_sizes
        self.q_raw: queue.Queue = queue.Queue(maxsize=sizes.get("raw_bytes", 50))
        self.q_feature: queue.Queue = queue.Queue(maxsize=sizes.get("feature", 256))
        self.q_embedding: queue.Queue = queue.Queue(maxsize=sizes.get("embedding", 1000))


SENTINEL = object()  # 各段のワーカーに終了を伝える番兵
