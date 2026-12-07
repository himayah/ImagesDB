"""SharingConfigの検証ロジック・readonlyモードのキャッシュ先切替のテスト
(基本設計書21章・詳細設計書8.1章・9章、Phase5、計画)。"""
from __future__ import annotations

from pathlib import Path

import pytest

from imgdb.config import ConfigError, load_config
from imgdb.db.metadata import MetadataDB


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


def test_sharing_mode_invalid_is_rejected(tmp_path):
    path = _write_config(tmp_path, "sharing:\n  mode: bogus\n")
    with pytest.raises(ConfigError, match="sharing.mode"):
        load_config(path)


def test_sharing_recheck_delay_must_be_positive(tmp_path):
    path = _write_config(tmp_path, "sharing:\n  publish_recheck_delay_seconds: 0\n")
    with pytest.raises(ConfigError, match="publish_recheck_delay_seconds"):
        load_config(path)


def test_sharing_collaborative_requires_shared_dest(tmp_path):
    path = _write_config(tmp_path, "sharing:\n  mode: collaborative\n")
    with pytest.raises(ConfigError, match="shared_dest"):
        load_config(path)


def test_sharing_collaborative_requires_migrated_db(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir(exist_ok=True)
    with MetadataDB(ssd_root / "db" / "metadata.db"):
        pass  # 未移行のDBを作っておく

    path = _write_config(
        tmp_path, f"sharing:\n  mode: collaborative\n  shared_dest: {tmp_path / 'dest'}\n"
    )
    with pytest.raises(ConfigError, match="migrat"):
        load_config(path)


def test_sharing_collaborative_succeeds_when_migrated(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir(exist_ok=True)
    with MetadataDB(ssd_root / "db" / "metadata.db") as db:
        db.mark_global_id_migrated()

    dest = tmp_path / "dest"
    path = _write_config(tmp_path, f"sharing:\n  mode: collaborative\n  shared_dest: {dest}\n")
    cfg = load_config(path)
    assert cfg.sharing.mode == "collaborative"
    assert cfg.sharing.shared_dest == str(dest)


def test_sharing_default_mode_is_owner(tmp_path):
    path = _write_config(tmp_path)
    cfg = load_config(path)
    assert cfg.sharing.mode == "owner"


def test_readonly_mode_redirects_model_cache_away_from_ssd_root(tmp_path, monkeypatch):
    fake_home = tmp_path / "fakehome"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    path = _write_config(tmp_path, "sharing:\n  mode: readonly\n")
    cfg = load_config(path)

    assert not (cfg.models_dir / "huggingface").exists()
    assert not (cfg.models_dir / "torch").exists()
    assert (fake_home / ".imgdb" / "shared_cache" / "huggingface").exists()
    assert (fake_home / ".imgdb" / "shared_cache" / "torch").exists()
    import os
    assert os.environ["HF_HOME"] == str(fake_home / ".imgdb" / "shared_cache" / "huggingface")
