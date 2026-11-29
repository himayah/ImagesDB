"""imgdb.cliがsubprocessとしてキャプチャされた場合でも、cp932で表現できない文字
(ウムラウト・キリル文字等)を含む出力でクラッシュしないことの確認(詳細設計書Rev.14)。
GUIラッパー(imgdb_gui)は常にsubprocess.run(capture_output=True)で起動するため、
実際のコンソールに繋がれた対話実行とは異なり、Pythonは既定でOSのANSIコードページ
(日本語環境ではcp932)を使おうとしてUnicodeEncodeError/UnicodeDecodeErrorになりうる。"""
from __future__ import annotations

import sys
from pathlib import Path

from imgdb_gui.cli_bridge import run_cli_json

NON_ASCII_LABEL = "Müller-drive"


def _make_config(tmp_path: Path) -> Path:
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"paths:\n  ssd_root: {ssd_root}\n"
        "model:\n  clip: { name: ViT-B-32, pretrained: laion2b_s34b_b79k, device: cpu }\n",
        encoding="utf-8",
    )
    return config_path


def test_drives_register_and_list_roundtrip_non_ascii_label(tmp_path):
    config_path = _make_config(tmp_path)
    drive_path = tmp_path / "photos"
    drive_path.mkdir()

    rc, _data, err = run_cli_json(
        ["drives", "register", "--path", str(drive_path), "--label", NON_ASCII_LABEL], config_path
    )
    assert rc == 0, err

    rc, data, err = run_cli_json(["drives", "list", "--format", "json"], config_path)
    assert rc == 0, err
    assert data is not None
    assert data["drives"][0]["label"] == NON_ASCII_LABEL


def test_cli_main_writes_non_ascii_to_captured_stdout_without_crashing(tmp_path):
    """実際にsubprocessとして起動し(imgdb_gui/cli_bridge.pyと同じ条件)、標準出力が
    実コンソールではなくパイプにキャプチャされる状況を忠実に再現する。"""
    import subprocess

    config_path = _make_config(tmp_path)
    drive_path = tmp_path / "photos"
    drive_path.mkdir()

    subprocess.run(
        [sys.executable, "-m", "imgdb.cli", "--config", str(config_path),
         "drives", "register", "--path", str(drive_path), "--label", NON_ASCII_LABEL],
        capture_output=True, text=True, encoding="utf-8", check=True,
    )
    proc = subprocess.run(
        [sys.executable, "-m", "imgdb.cli", "--config", str(config_path),
         "drives", "list", "--format", "json"],
        capture_output=True, text=True, encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    assert NON_ASCII_LABEL in proc.stdout
