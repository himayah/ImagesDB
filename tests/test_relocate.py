"""relocate-ssdの移行先検証の回帰テスト(コードレビューで見つかった、移行先が
移行元と同じ場合に分かりにくいエラーになる問題の確認)。"""
from __future__ import annotations

import pytest

from imgdb.config import AppConfig
from imgdb.ops.relocate import RelocationError, _validate_dest


def _make_cfg(tmp_path):
    ssd_root = tmp_path / "ssd"
    (ssd_root / "db").mkdir(parents=True)
    (ssd_root / "index").mkdir(parents=True)
    return AppConfig(ssd_root=ssd_root)


def test_validate_dest_rejects_same_path_as_source(tmp_path):
    cfg = _make_cfg(tmp_path)
    with pytest.raises(RelocationError, match="same as the current DB storage location"):
        _validate_dest(cfg, cfg.ssd_root)


def test_validate_dest_accepts_empty_different_folder(tmp_path):
    cfg = _make_cfg(tmp_path)
    dest = tmp_path / "new_ssd"
    _validate_dest(cfg, dest)  # 例外が起きなければOK
