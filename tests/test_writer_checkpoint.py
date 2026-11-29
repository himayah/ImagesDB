"""Writer.maybe_checkpoint()のcheckpoint間隔スケーリングの回帰テスト(コードレビューで
見つかった、件数が増えるほど累積の書込み量がO(件数^2)になる問題への対処の確認)。"""
from __future__ import annotations

from pathlib import Path

from imgdb.config import AppConfig, VectorIndexCheckpoint, VectorIndexConfig
from imgdb.db.metadata import MetadataDB
from imgdb.pipeline.writer import Writer


class _FakeIndex:
    """VectorIndexBackendの最小限のスタブ(save()が呼ばれた回数だけ数える)。"""

    def __init__(self, count: int):
        self.count = count
        self.dim = 4
        self.index_type = "flat"
        self.save_calls = 0

    def save(self, path: Path) -> None:
        self.save_calls += 1


def _make_cfg(tmp_path, growth_ratio=0.1, every_n_vectors=100):
    ssd_root = tmp_path / "ssd"
    (ssd_root / "db").mkdir(parents=True)
    (ssd_root / "index").mkdir(parents=True)
    return AppConfig(
        ssd_root=ssd_root,
        vector_index=VectorIndexConfig(
            checkpoint=VectorIndexCheckpoint(
                every_n_vectors=every_n_vectors, every_seconds=10_000, growth_ratio=growth_ratio
            )
        ),
    )


def test_checkpoint_threshold_scales_with_index_size(tmp_path):
    cfg = _make_cfg(tmp_path, growth_ratio=0.1, every_n_vectors=100)
    with MetadataDB(cfg.metadata_db_path) as db:
        drive_id = db.register_drive("{g}", "D", 1)
        session_id = db.start_scan_session(drive_id, "full")
        index = _FakeIndex(count=10_000)  # 10%のgrowth_ratioなら閾値は1000(>every_n_vectors=100)
        writer = Writer(cfg, db, None, index, cfg.index_dir / "main.flat.faiss", session_id)

        writer._vectors_since_checkpoint = 999
        writer.maybe_checkpoint()
        assert index.save_calls == 0, "件数ベースの閾値(1000)に達していないのでcheckpointされないはず"

        writer._vectors_since_checkpoint = 1000
        writer.maybe_checkpoint()
        assert index.save_calls == 1, "閾値(1000)に達したのでcheckpointされるはず"


def test_checkpoint_threshold_has_floor_at_every_n_vectors(tmp_path):
    """インデックスが小さいうち(growth_ratio分がevery_n_vectors未満)は、
    every_n_vectorsが下限として働くことの確認。"""
    cfg = _make_cfg(tmp_path, growth_ratio=0.1, every_n_vectors=100)
    with MetadataDB(cfg.metadata_db_path) as db:
        drive_id = db.register_drive("{g}", "D", 1)
        session_id = db.start_scan_session(drive_id, "full")
        index = _FakeIndex(count=50)  # 10% = 5 < every_n_vectors=100 なので下限100が使われる
        writer = Writer(cfg, db, None, index, cfg.index_dir / "main.flat.faiss", session_id)

        writer._vectors_since_checkpoint = 99
        writer.maybe_checkpoint()
        assert index.save_calls == 0

        writer._vectors_since_checkpoint = 100
        writer.maybe_checkpoint()
        assert index.save_calls == 1
