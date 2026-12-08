"""SearchQuery/SearchResult(詳細設計書8.6章・Rev.5)。"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass
class SearchQuery:
    vector: np.ndarray | None = None
    phash: str | None = None
    meta_filters: dict | None = None
    top_k: int = 30


@dataclass
class SearchResult:
    file_id: int
    canonical_file_id: int
    content_hash: str
    score: float | None
    metric: str  # "cosine_similarity" | "hamming_distance" | "none"
    rel_path: str
    drive_label: str
    drive_id: int
    exif_taken_at: str | None
    width: int | None
    height: int | None
    size_bytes: int
    duplicate_count: int
    full_path: str | None  # 該当ドライブ/フォルダが接続中でなければNone(rel_path+drive_labelで代替表示する)
    caption_ja: str | None  # Phase6。VLMで生成済みの日本語説明文(未生成ならNone)

    def to_json(self) -> dict:
        return {
            "file_id": self.file_id, "canonical_file_id": self.canonical_file_id,
            "content_hash": self.content_hash, "score": self.score, "metric": self.metric,
            "rel_path": self.rel_path, "drive_label": self.drive_label, "drive_id": self.drive_id,
            "exif_taken_at": self.exif_taken_at, "width": self.width, "height": self.height,
            "size_bytes": self.size_bytes, "duplicate_count": self.duplicate_count,
            "full_path": self.full_path, "caption_ja": self.caption_ja,
        }


def _to_result(row, score: float | None, metric: str, db, *,
                drive_label_cache: dict[int, str] | None = None,
                dup_count_cache: dict[int, int] | None = None,
                full_path_cache: dict[int, str | None] | None = None) -> SearchResult:
    """drive_label_cache/dup_count_cacheは、1回の検索で複数件の結果を処理する間、
    同じdrive_id・canonical_file_idに対する問い合わせを再利用するための任意のキャッシュ
    (呼び出し側が検索1回につき1つの辞書を用意して渡す。コードレビューで見つかったN+1の
    緩和。結果が同じドライブ・同じ重複グループに集中するケースで特に効く)。"""
    canonical_id = row["canonical_file_id"] or row["file_id"]
    if dup_count_cache is not None and canonical_id in dup_count_cache:
        duplicate_count = dup_count_cache[canonical_id]
    else:
        dup_row = db.conn.execute(
            "SELECT COUNT(*) AS c FROM files WHERE (canonical_file_id = ? OR file_id = ?) "
            "AND file_id != ? AND status != 'deleted'",
            (canonical_id, canonical_id, row["file_id"]),
        ).fetchone()
        duplicate_count = dup_row["c"]
        if dup_count_cache is not None:
            dup_count_cache[canonical_id] = duplicate_count

    drive_id = row["drive_id"]
    if drive_label_cache is not None and drive_id in drive_label_cache:
        drive_label = drive_label_cache[drive_id]
    else:
        drive_row = db.conn.execute("SELECT label FROM drives WHERE drive_id = ?", (drive_id,)).fetchone()
        drive_label = drive_row["label"] if drive_row else ""
        if drive_label_cache is not None:
            drive_label_cache[drive_id] = drive_label

    full_path = db.resolve_full_path(drive_id, row["rel_path"], full_path_cache)

    return SearchResult(
        file_id=row["file_id"], canonical_file_id=canonical_id,
        content_hash=row["content_hash"], score=score, metric=metric,
        rel_path=row["rel_path"], drive_label=drive_label,
        drive_id=drive_id, exif_taken_at=row["exif_taken_at"],
        width=row["width"], height=row["height"], size_bytes=row["size_bytes"],
        duplicate_count=duplicate_count, full_path=full_path, caption_ja=row["caption_ja"],
    )
