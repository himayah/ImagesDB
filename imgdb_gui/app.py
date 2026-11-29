"""imgdb-gui エントリポイント(GUIラッパー設計書3章・10章)。

ローカルのWebサーバー(127.0.0.1の空きポート)を内部で起動し、pywebviewの
ネイティブウィンドウでそれを表示する。ブラウザのアドレスバー等は出ない。
"""
from __future__ import annotations

import argparse
import socket
import sys
import threading
from pathlib import Path

import uvicorn


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _default_config_path() -> Path:
    return Path.home() / ".imgdb" / "config.yaml"


def main() -> None:
    parser = argparse.ArgumentParser(prog="imgdb-gui")
    parser.add_argument("--config", type=Path, default=None)
    args = parser.parse_args()

    config_path = args.config or _default_config_path()

    from imgdb_gui.state import init_state

    init_state(config_path)

    from imgdb_gui.server import app

    port = _find_free_port()
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)

    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    import time

    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)

    if not server.started:
        # ポート選択からuvicornの実際のbindまでの間に他プロセスへ奪われた場合など、
        # 起動に失敗してもこれまでは何も確認せずwebviewウィンドウを開いてしまい、
        # 真っ白な(サーバーに繋がらない)ウィンドウだけが表示されていた
        # (コードレビューで発覚)。ここで明確に失敗を伝えて終了する。
        print(
            f"[imgdb-gui] ローカルサーバーの起動に失敗しました(port={port})。"
            "他のアプリがそのポートを使っている可能性があります。",
            file=sys.stderr,
        )
        input("[imgdb-gui] Press Enter to exit...")
        return

    import webview

    from imgdb_gui.jobs import job_manager

    _allow_close = {"value": False}

    class Api:
        def pick_folder(self) -> str | None:
            result = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
            return result[0] if result else None

        def confirm_and_exit(self) -> None:
            """サイドバーの「終了」ボタン、またはX([中断して終了]確認後)から呼ばれる。
            jobが実行中かどうかの確認はJS側で既に済んでいる前提で、ここでは
            ウィンドウを閉じる。GUIラッパー設計書7章。"""
            _allow_close["value"] = True
            webview.windows[0].destroy()

    window = webview.create_window(
        "imgdb", f"http://127.0.0.1:{port}/", width=1200, height=800, js_api=Api()
    )

    def on_closing():
        """ウィンドウ右上のXが押された時の処理。実行中ジョブがあれば一旦閉じるのを
        やめ、JS側の確認ダイアログ(他の操作と統一されたUI)を出す。確認後は
        confirm_and_exit()経由で閉じるため、ここは常に素通りする。"""
        if _allow_close["value"] or not job_manager.has_running_job():
            return True
        window.evaluate_js("window.confirmExitFromNative && window.confirmExitFromNative()")
        return False

    window.events.closing += on_closing

    import os

    try:
        webview.start(debug=bool(os.environ.get("IMGDB_GUI_DEBUG")))
    except BaseException:
        import traceback

        traceback.print_exc()
        input("[imgdb-gui] webview crashed (see traceback above). Press Enter to exit...")
        raise

    server.should_exit = True


if __name__ == "__main__":
    main()
