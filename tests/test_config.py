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


def test_vlm_config_default_is_valid(tmp_path):
    """Phase6。model.vlmを省略した場合、VlmConfig()の既定値(Qwen3-VL-8B-Instruct・
    quantization=int8)がそのまま使われる。"""
    path = _write_config(tmp_path)
    cfg = load_config(path)
    assert cfg.vlm.name == "Qwen/Qwen3-VL-8B-Instruct"
    assert cfg.vlm.quantization == "int8"


def _write_config_with_vlm(tmp_path, vlm_yaml: str) -> Path:
    """_write_configはmodel.clipを含む固定のmodel:ブロックを既に書くため、extraに
    別のmodel:トップレベルキーを追加すると(YAMLの重複キーで)上書きされてしまう。
    model.vlmだけを検証したいテストはこちらでclipと同じmodel:ブロックに同居させる。"""
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir(exist_ok=True)
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"paths:\n  ssd_root: {ssd_root}\n"
        "model:\n"
        "  clip: { name: ViT-B-32, pretrained: laion2b_s34b_b79k, device: cpu }\n"
        f"  vlm: {vlm_yaml}\n",
        encoding="utf-8",
    )
    return config_path


def test_vlm_device_invalid_is_rejected(tmp_path):
    path = _write_config_with_vlm(tmp_path, "{ device: tpu }")
    with pytest.raises(ConfigError, match="model.vlm.device"):
        load_config(path)


def test_vlm_quantization_invalid_is_rejected(tmp_path):
    path = _write_config_with_vlm(tmp_path, "{ quantization: int2 }")
    with pytest.raises(ConfigError, match="model.vlm.quantization"):
        load_config(path)
