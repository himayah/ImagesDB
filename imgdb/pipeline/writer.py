"""Writer(単一スレッド、SQLite+faiss+WAL、詳細設計書6章・8.4章)。
書込順序: ①thumbnails.db(content_hashキー、INSERT OR IGNORE) -> ②metadata.db
-> ③faiss.add_with_ids + vectors.wal追記。②や③で失敗・中断しても孤立サムネイル
が残るだけで実害は小さい(6章)。"""
from __future__ import annotations

import logging
import time
from pathlib import Path

import numpy as np

from imgdb.config import AppConfig
from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.pipeline.items import PipelineItem
from imgdb.vectorindex import wal as vwal
from imgdb.vectorindex.base import VectorIndexBackend

logger = logging.getLogger("imgdb.pipeline.writer")


class Writer:
    def __init__(self, cfg: AppConfig, meta_db: MetadataDB, thumb_db: ThumbnailDB,
                 index: VectorIndexBackend, index_path: Path, session_id: int):
        self.cfg = cfg
        self.meta_db = meta_db
        self.thumb_db = thumb_db
        self.index = index
        self.index_path = index_path
        self.session_id = session_id
        self.wal_path = cfg.index_dir / "vectors.wal"
        self._vectors_since_checkpoint = 0
        self._last_checkpoint = time.monotonic()

    def handle(self, item: PipelineItem) -> None:
        if item.existing_file_id is not None:
            # TOUCHED->MODIFIED: 既存行を更新
            self.meta_db.update_file_modified(
                item.existing_file_id, item.raw.stat, item.content_hash, item.canonical_file_id
            )
            file_id = item.existing_file_id
            is_new = False
        else:
            # 権威的な重複チェック(Writerは全INSERTを単一スレッドで直列実行するため、
            # 同一スキャン内でほぼ同時に処理された重複ファイルも、ここで確実に検出できる。
            # reader.read_and_hash()の事前チェックは他プロセス/前回スキャン分のみを
            # 保証するファストパスであり、同一スキャン内の競合までは保証しない)
            if not item.skip_feature_extraction:
                dup = self.meta_db.find_by_content_hash(item.content_hash)
                if dup:
                    item.canonical_file_id = dup[0].canonical_file_id or dup[0].file_id
                    item.skip_feature_extraction = True
            # ① thumbnails.db
            if not item.skip_feature_extraction:
                self.thumb_db.put(item.content_hash, item.thumbnail)
            # ② metadata.db
            file_id = self.meta_db.insert_file(
                item.raw.drive_id, item.raw.rel_path, item.raw.stat, item.content_hash,
                item.canonical_file_id,
            )
            is_new = True

        if not item.skip_feature_extraction:
            if not is_new:
                self.thumb_db.put(item.content_hash, item.thumbnail)
            self.meta_db.update_feature_result(file_id, item.phash, item.width, item.height, item.exif)
            canonical_id = file_id
            # ③ faiss + WAL
            self.index.add(np.array([canonical_id], dtype="int64"), item.vector.reshape(1, -1))
            vwal.append(self.wal_path, canonical_id, item.vector)
            self._vectors_since_checkpoint += 1

        self.meta_db.update_scan_counters(
            self.session_id, files_seen=1,
            files_added=1 if is_new else 0,
            files_updated=0 if is_new else 1,
            last_rel_path=item.raw.rel_path,
        )
        self.maybe_checkpoint()

    def maybe_checkpoint(self, force: bool = False) -> None:
        ckpt = self.cfg.vector_index.checkpoint
        elapsed = time.monotonic() - self._last_checkpoint
        # checkpointは毎回インデックス全体を書き直すため、間隔を常にevery_n_vectors
        # 固定のまま増やし続けると、インデックスが大きくなるほど累積の書込み量が
        # O(件数^2)で増大する(コードレビューで発覚。160万件規模では数百GBに達する
        # 計算になり、スキャンが現実的な時間で終わらなくなりうる=ロバスト性に反する)。
        # インデックスが大きくなるにつれて、次のcheckpointまでの間隔を現在件数の
        # growth_ratio倍まで広げ、累積コストをO(件数)に抑える。下限はevery_n_vectors
        # のまま(小規模なうちはクラッシュ時の再処理範囲を狭く保つ、こちらもロバスト性)。
        threshold = max(ckpt.every_n_vectors, int(self.index.count * ckpt.growth_ratio))
        if not force and self._vectors_since_checkpoint < threshold and elapsed < ckpt.every_seconds:
            return
        if self._vectors_since_checkpoint == 0 and not force:
            return
        self.checkpoint()

    def checkpoint(self) -> None:
        self.index.save(self.index_path)
        vwal.truncate(self.wal_path)
        self.meta_db.upsert_vector_index_state(
            "main", self.index.index_type, self.index.count, self.index.dim,
            self.index.count, str(self.index_path),
        )
        self._vectors_since_checkpoint = 0
        self._last_checkpoint = time.monotonic()
