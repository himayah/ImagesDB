"""imgdb CLIの`model`サブコマンド(VLM選択・ダウンロード管理)のテスト。
tests/test_cli_sharing.pyと同じく、GUIラッパーと同じ条件(subprocess経由)で実行する。
実際のモデルダウンロードはネットワーク・ディスクを大きく使うため、ここでは
list/status/useのみを対象にする(downloadはimgdb/config.pyのdownload_vlm_model単体
では検証しない、huggingface_hubのsnapshot_download呼び出しをそのまま使う薄い処理)。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _write_config(tmp_path: Path, ssd_root: Path) -> Path:
    config_path = tmp_path / "config.yaml"
    config_path.write_text(
        f"paths:\n  ssd_root: {ssd_root}\n"
        "model:\n  clip: { name: ViT-B-32, pretrained: laion2b_s34b_b79k, device: cpu }\n",
        encoding="utf-8",
    )
    return config_path


def _run(config_path: Path, *args: str):
    proc = subprocess.run(
        [sys.executable, "-m", "imgdb.cli", "--config", str(config_path), *args],
        capture_output=True, text=True, encoding="utf-8",
    )
    return proc.returncode, proc.stdout, proc.stderr


def test_model_list_shows_presets_with_size_and_vram_estimates(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, ssd_root)

    rc, out, err = _run(config_path, "model", "list", "--format", "json")
    assert rc == 0, err
    rows = json.loads(out)
    assert len(rows) >= 2
    for row in rows:
        assert row["disk_gb_estimate"] > 0
        assert set(row["vram_gb_estimate"].keys()) == {"none", "int8", "int4"}
    # 既定のVLM(config.yamlにmodel.vlmを書かなかった場合のVlmConfig()の既定値)が
    # currentとして印付けられていること
    assert any(row["current"] for row in rows)


def test_model_use_switches_the_configured_vlm_and_status_reflects_it(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, ssd_root)

    rc, out, err = _run(config_path, "model", "use", "--name", "llava-hf/llava-1.5-7b-hf", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["name"] == "llava-hf/llava-1.5-7b-hf"

    rc, out, err = _run(config_path, "model", "status", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["name"] == "llava-hf/llava-1.5-7b-hf"

    # model listのcurrentマークも切り替わっていること
    rc, out, err = _run(config_path, "model", "list", "--format", "json")
    assert rc == 0, err
    rows = {row["name"]: row for row in json.loads(out)}
    assert rows["llava-hf/llava-1.5-7b-hf"]["current"] is True
    assert rows["Qwen/Qwen3-VL-8B-Instruct"]["current"] is False


def test_model_status_with_explicit_name_does_not_change_config(tmp_path):
    """--nameを指定したstatusは、config.yamlのmodel.vlm.nameを変更しない(あくまで
    問い合わせのみで、"使用するモデル"を切り替えるのはmodel useだけ)。"""
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, ssd_root)

    rc, out, err = _run(config_path, "model", "status", "--name", "llava-hf/llava-1.5-7b-hf", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["name"] == "llava-hf/llava-1.5-7b-hf"

    rc, out, err = _run(config_path, "model", "status", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["name"] == "Qwen/Qwen3-VL-8B-Instruct"
