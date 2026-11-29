"""imgdb CLIとの連携(GUIラッパー設計書6章)。
参照系コマンドはsubprocess + --format jsonで起動し、標準出力のJSONをそのまま返す
(標準出力のテキストをパースしない)。"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000


def run_cli_json(args: list[str], config_path: Path) -> tuple[int, dict | None, str]:
    """戻り値: (終了コード, JSON(あれば), 標準エラー出力)。"""
    command = [sys.executable, "-m", "imgdb.cli", "--config", str(config_path), *args]
    proc = subprocess.run(
        command, capture_output=True, text=True, creationflags=CREATE_NO_WINDOW
    )
    data = None
    if proc.stdout.strip():
        try:
            data = json.loads(proc.stdout.strip().splitlines()[-1])
        except (json.JSONDecodeError, IndexError):
            data = None
    return proc.returncode, data, proc.stderr
