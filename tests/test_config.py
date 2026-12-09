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


def test_vlm_model_presets_are_well_formed():
    """CLI `model list`・GUI設定画面のVLM選択UI向け候補一覧(CLIPと相性の良い
    モデルを含む)の構造チェック。repo_idの重複が無いこと、disk_gb/vram_gbが
    正の値であること、vram_gbがquantizationの3キー全てを持つことを確認する。"""
    from imgdb.config import VLM_MODEL_PRESETS

    assert len(VLM_MODEL_PRESETS) >= 2
    repo_ids = [p.repo_id for p in VLM_MODEL_PRESETS]
    assert len(repo_ids) == len(set(repo_ids))
    for preset in VLM_MODEL_PRESETS:
        assert preset.disk_gb > 0
        assert set(preset.vram_gb.keys()) == {"none", "int8", "int4"}
        assert all(v > 0 for v in preset.vram_gb.values())
        # quantizationが軽いほどVRAM使用量が少ないという前提が崩れていないか
        assert preset.vram_gb["int4"] <= preset.vram_gb["int8"] <= preset.vram_gb["none"]


def test_find_vlm_preset_known_and_unknown():
    from imgdb.config import VLM_MODEL_PRESETS, find_vlm_preset

    known = VLM_MODEL_PRESETS[0]
    assert find_vlm_preset(known.repo_id) is known
    assert find_vlm_preset("not-a-real-org/not-a-real-model") is None


def test_set_vlm_model_persists_to_config_yaml(tmp_path):
    """CLI `model use`・GUI設定画面の「このモデルを使用する」が、config.yamlの
    model.vlm.nameだけを書き換え、他の設定(deviceやquantization等)はそのまま
    保つことを確認する。"""
    from imgdb.config import set_vlm_model

    path = _write_config(tmp_path)
    cfg = load_config(path)
    original_quantization = cfg.vlm.quantization

    new_cfg = set_vlm_model(path, cfg, "llava-hf/llava-1.5-7b-hf")
    assert new_cfg.vlm.name == "llava-hf/llava-1.5-7b-hf"
    assert new_cfg.vlm.quantization == original_quantization

    reloaded = load_config(path)
    assert reloaded.vlm.name == "llava-hf/llava-1.5-7b-hf"
    assert reloaded.vlm.quantization == original_quantization


def test_vlm_cache_info_without_any_cache_reports_not_downloaded(tmp_path, monkeypatch):
    """HF_HOMEは作成済みでも、一度もダウンロードしていない環境ではhuggingface_hubの
    scan_cache_dir()がCacheNotFoundを出す(詳細設計書未記載、GUI初回セットアップ直後
    に`model list`を開いた際に再現する実環境の挙動)。例外にせず未ダウンロード扱いに
    なることを確認する。"""
    from imgdb.config import vlm_cache_info

    empty_hf_home = tmp_path / "empty_hf_home"
    empty_hf_home.mkdir()
    monkeypatch.setenv("HF_HOME", str(empty_hf_home))
    info = vlm_cache_info("Qwen/Qwen3-VL-8B-Instruct")
    assert info == {"downloaded": False, "size_bytes": 0}
