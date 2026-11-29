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
    duplicate_count: int

    def to_json(self) -> dict:
        return {
            "file_id": self.file_id, "canonical_file_id": self.canonical_file_id,
            "content_hash": self.content_hash, "score": self.score, "metric": self.metric,
            "rel_path": self.rel_path, "drive_label": self.drive_label, "drive_id": self.drive_id,
            "exif_taken_at": self.exif_taken_at, "width": self.width, "height": self.height,
            "duplicate_count": self.duplicate_count,
        }


def _to_result(row, score: float | None, metric: str, db) -> SearchResult:
    dup_row = db.conn.execute(
        "SELECT COUNT(*) AS c FROM files WHERE (canonical_file_id = ? OR file_id = ?) "
        "AND file_id != ? AND status != 'deleted'",
        (row["canonical_file_id"] or row["file_id"], row["canonical_file_id"] or row["file_id"], row["file_id"]),
    ).fetchone()
    drive_row = db.conn.execute("SELECT label FROM drives WHERE drive_id = ?", (row["drive_id"],)).fetchone()
    return SearchResult(
        file_id=row["file_id"],
        canonical_file_id=row["canonical_file_id"] or row["file_id"],
        content_hash=row["content_hash"], score=score, metric=metric,
        rel_path=row["rel_path"], drive_label=drive_row["label"] if drive_row else "",
        drive_id=row["drive_id"], exif_taken_at=row["exif_taken_at"],
        width=row["width"], height=row["height"], duplicate_count=dup_row["c"],
    )
