"""GUIプロセス内で共有する状態(config.yamlのパス・AppConfig)。
GUIラッパー設計書6章: GUI自身はDB操作・検索ロジックを一切持たず、CLIの起動と
結果表示に専念する。ここで持つのはconfig.yamlの場所と、direct DB読み取りに
必要なパス情報のみ。"""
from __future__ import annotations

from pathlib import Path

from imgdb.config import AppConfig, ConfigError, load_config


class AppState:
    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.cfg: AppConfig | None = None
        self.config_error: str | None = None
        self.reload()

    def reload(self) -> None:
        try:
            self.cfg = load_config(self.config_path)
            self.config_error = None
        except ConfigError as e:
            self.cfg = None
            self.config_error = str(e)


state: AppState | None = None


def init_state(config_path: Path) -> AppState:
    global state
    state = AppState(config_path)
    return state


def get_state() -> AppState:
    assert state is not None
    return state
