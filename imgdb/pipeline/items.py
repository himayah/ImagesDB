"""パイプラインを流れるアイテム(詳細設計書8.4章のRawItem/FeatureItem/EmbeddedItemを
1つのdataclassに統合した実装版。段を経るごとにフィールドが埋まっていく)。"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np


@dataclass
class RawItem:
    path: Path
    drive_id: int
    rel_path: str
    stat: os.stat_result


@dataclass
class PipelineItem:
    raw: RawItem
    content_hash: str
    canonical_file_id: int | None   # 既存のcanonical。Noneなら自分がcanonical
    skip_feature_extraction: bool
    existing_file_id: int | None = None  # MODIFIED(既存行の内容更新)の場合のfile_id。Noneなら新規INSERT
    raw_bytes: bytes | None = None
    thumbnail: bytes | None = None
    phash: str | None = None
    width: int | None = None
    height: int | None = None
    exif: dict = field(default_factory=dict)
    clip_input: "object | None" = None  # torch.Tensor(遅延import、CLIP前処理後のみ保持)
    vector: np.ndarray | None = None
