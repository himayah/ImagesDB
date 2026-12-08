"""imgdb CLIのPhase5(マルチプロファイル共有)サブコマンドのテスト。
tests/test_encoding.pyと同じく、GUIラッパーと同じ条件(subprocess経由)で実行する。
CLIP/GPUに依存しないコマンドのみを使う(drives register・maintenance migrate-ids・
share checkout/publish・status)。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path


def _write_config(tmp_path: Path, name: str, ssd_root: Path, extra: str = "") -> Path:
    config_path = tmp_path / f"{name}_config.yaml"
    config_path.write_text(
        f"paths:\n  ssd_root: {ssd_root}\n"
        "model:\n  clip: { name: ViT-B-32, pretrained: laion2b_s34b_b79k, device: cpu }\n"
        f"{extra}",
        encoding="utf-8",
    )
    return config_path


def _run(config_path: Path, *args: str):
    proc = subprocess.run(
        [sys.executable, "-m", "imgdb.cli", "--config", str(config_path), *args],
        capture_output=True, text=True, encoding="utf-8",
    )
    return proc.returncode, proc.stdout, proc.stderr


def _drives_count(config_path: Path) -> int:
    rc, out, err = _run(config_path, "drives", "list", "--format", "json")
    assert rc == 0, err
    return len(json.loads(out)["drives"])


def test_readonly_mode_blocks_write_but_not_read_commands(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, "ro", ssd_root, "sharing:\n  mode: readonly\n")
    drive_path = tmp_path / "photos"
    drive_path.mkdir()

    rc, out, err = _run(config_path, "drives", "register", "--path", str(drive_path), "--label", "A")
    assert rc == 7, (out, err)

    rc, out, err = _run(config_path, "drives", "list", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["drives"] == []


def test_readonly_mode_blocks_describe_write_db_but_allows_plain_describe(tmp_path):
    """Phase6。describe --write-dbはDBを書き換えるため通常の書込み系コマンドと同様に
    readonlyでブロックされるが、--write-db無し(表示のみ)はブロックされない。
    file_id=1は存在しないため、ブロックされない場合はfile_id_not_found(rc=1)で
    終わる(VLM/モデルの読込みは一切発生しない)。"""
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, "ro", ssd_root, "sharing:\n  mode: readonly\n")

    rc, out, err = _run(config_path, "describe", "--file-id", "1", "--write-db")
    assert rc == 7, (out, err)

    rc, out, err = _run(config_path, "describe", "--file-id", "1")
    assert rc != 7, (out, err)


def test_migrate_ids_is_idempotent_via_cli(tmp_path):
    ssd_root = tmp_path / "ssd"
    ssd_root.mkdir()
    config_path = _write_config(tmp_path, "a", ssd_root)
    drive_path = tmp_path / "photos"
    drive_path.mkdir()

    rc, out, err = _run(config_path, "drives", "register", "--path", str(drive_path), "--label", "A")
    assert rc == 0, err

    rc, out, err = _run(config_path, "maintenance", "migrate-ids")
    assert rc == 0, err

    rc, out2, err = _run(config_path, "maintenance", "migrate-ids")
    assert rc == 0, err
    assert out2 != out  # 2回目は「既に移行済み」の文言になる


def test_checkout_publish_and_readonly_view_round_trip(tmp_path):
    ssd_a = tmp_path / "ssd_a"
    ssd_a.mkdir()
    config_a = _write_config(tmp_path, "a", ssd_a)
    drive_a_path = tmp_path / "photos_a"
    drive_a_path.mkdir()
    drive_b_path = tmp_path / "photos_b"
    drive_b_path.mkdir()

    dest = tmp_path / "shared_dest"

    rc, out, err = _run(config_a, "drives", "register", "--path", str(drive_a_path), "--label", "A")
    assert rc == 0, err
    rc, out, err = _run(config_a, "maintenance", "migrate-ids")
    assert rc == 0, err
    rc, out, err = _run(config_a, "share", "checkout", "--dest", str(dest))
    assert rc == 0, err

    # チェックアウト後も(readonlyではなくcollaborativeなので)書込み系コマンドは
    # そのまま使える
    rc, out, err = _run(config_a, "drives", "register", "--path", str(drive_b_path), "--label", "B")
    assert rc == 0, err

    rc, out, err = _run(config_a, "share", "publish")
    assert rc == 0, err

    rc, out, err = _run(config_a, "status", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["drives_count"] == 2

    # readonlyの閲覧者はssd_rootを共有先そのものに向ける(基本設計書21章)
    config_ro = _write_config(tmp_path, "ro", dest, "sharing:\n  mode: readonly\n")

    rc, out, err = _run(config_ro, "status", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["drives_count"] == 2

    rc, out, err = _run(config_ro, "drives", "register", "--path", str(drive_a_path), "--label", "C")
    assert rc == 7, (out, err)

    rc, out, err = _run(config_ro, "status", "--format", "json")
    assert rc == 0, err
    assert json.loads(out)["drives_count"] == 2  # readonlyから書込みが漏れていない
