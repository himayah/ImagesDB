"""`~/.imgdb/profiles.yaml`の読み書き(GUIラッパー設計書12.1章)。

プロファイル(名前+config.yamlパスの組)はGUI専用の概念で、imgdb CLI・config.yaml
自体には存在しない。ここはファイルの素直な読み書きのみを担当し、「profiles.yamlが
無い場合の暗黙の単一プロファイル」のような表示用ロジックは呼び出し元(server.py)が持つ。
"""
from __future__ import annotations

from pathlib import Path

import yaml


def profiles_path() -> Path:
    return Path.home() / ".imgdb" / "profiles.yaml"


def load_profiles_file() -> dict:
    """{"profiles": [{"name": str, "config_path": str}], "active": str | None}。
    ファイルが無い場合は空(profiles=[], active=None)を返す(後方互換、12.1章)。"""
    path = profiles_path()
    if not path.exists():
        return {"profiles": [], "active": None}
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    return {"profiles": data.get("profiles") or [], "active": data.get("active")}


def save_profiles_file(profiles: list[dict], active: str | None) -> None:
    path = profiles_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump({"profiles": profiles, "active": active}, f, allow_unicode=True, sort_keys=False)
