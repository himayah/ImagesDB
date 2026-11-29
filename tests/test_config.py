"""config.pyの検証ロジックの回帰テスト(コードレビューで見つかった、thumbnail.format・
checkpoint.growth_ratio・CLIPモデル名の各妥当性チェックの確認)。"""
from __future__ import annotations

from pathlib import Path

import pytest

from imgdb.config import ClipConfig, ConfigError, load_config


def _write_config(tmp_path, extra: str = "") -> Path:
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir(exist_ok=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"paths:\n  ssd_root: {ssd_root}\n"
        "model:\n  clip: { name: ViT-B-32, pretrained: laion2b_s34b_b79k, device: cpu }\n"
        f"{extra}",
        encoding="utf-8",
    )
    return config_path


def test_thumbnail_format_other_than_jpeg_is_rejected(tmp_path):
    path = _write_config(tmp_path, "thumbnail:\n  format: png\n")
    with pytest.raises(ConfigError, match="thumbnail.format"):
        load_config(path)


def test_checkpoint_growth_ratio_out_of_range_is_rejected(tmp_path):
    path = _write_config(tmp_path, "vector_index:\n  checkpoint: { growth_ratio: 0 }\n")
    with pytest.raises(ConfigError, match="growth_ratio"):
        load_config(path)

    path2 = _write_config(tmp_path, "vector_index:\n  checkpoint: { growth_ratio: 1.5 }\n")
    with pytest.raises(ConfigError, match="growth_ratio"):
        load_config(path2)


def test_checkpoint_growth_ratio_default_is_valid(tmp_path):
    path = _write_config(tmp_path)
    cfg = load_config(path)
    assert cfg.vector_index.checkpoint.growth_ratio == 0.02


def test_load_clip_model_rejects_unknown_model_name_without_downloading():
    from imgdb.config import load_clip_model

    bad = ClipConfig(name="totally-not-a-real-model", pretrained="also-not-real", device="cpu")
    with pytest.raises(ConfigError, match="model.clip.name/pretrained"):
        load_clip_model(bad)
