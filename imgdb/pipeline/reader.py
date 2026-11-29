"""HDD読込(単一スレッド逐次実行、基本設計書4章)。重複検出もここで行い、
重複行はデコード以降の処理を完全にスキップする(詳細設計書5章)。"""
from __future__ import annotations

import blake3

from imgdb.db.metadata import MetadataDB
from imgdb.pipeline.items import PipelineItem, RawItem


def read_and_hash(raw: RawItem, db: MetadataDB) -> PipelineItem:
    data = raw.path.read_bytes()
    content_hash = "blake3:" + blake3.blake3(data).hexdigest()

    existing = db.find_by_content_hash(content_hash)
    if existing:
        canonical = existing[0].canonical_file_id or existing[0].file_id
        return PipelineItem(
            raw=raw, content_hash=content_hash, canonical_file_id=canonical,
            skip_feature_extraction=True,
        )
    return PipelineItem(
        raw=raw, content_hash=content_hash, canonical_file_id=None,
        skip_feature_extraction=False, raw_bytes=data,
    )
