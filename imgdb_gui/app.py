"""imgdb-gui エントリポイント(GUIラッパー設計書3章・10章)。

ローカルのWebサーバー(127.0.0.1の空きポート)を内部で起動し、pywebviewの
ネイティブウィンドウでそれを表示する。ブラウザのアドレスバー等は出ない。
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sys
import threading
from pathlib import Path

import uvicorn

from imgdb.i18n import set_lang, t

# imgdb-guiはGUIサブシステムのexe(コンソール無し)として起動されるため、
# sys.stdout/sys.stderrはNoneになる(通常のpythonw.exe起動と同じ)。uvicornの
# ロギング初期化が内部でsys.stdout.isatty()を呼ぶなど、標準出力が存在する前提の
# コードが随所にあるため、起動の最初にos.devnull相当のダミーストリームへ差し
# 替えておく(モジュールのimport・uvicorn.Config()より前に行う必要がある)。
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w", encoding="utf-8")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _default_config_path() -> Path:
    return Path.home() / ".imgdb" / "config.yaml"


def _show_fatal_error(message: str) -> None:
    """imgdb-guiはコンソールを持たないGUIサブシステムのexeとして起動されるため
    (pyproject.tomlのgui-scripts、黒いコマンドプロンプトウィンドウを出さないための
    設計)、print()/input()によるエラー表示は使えない(sys.stdout/sys.stderrが
    何にも繋がっておらず、書込みが単に失われるか例外になる)。Win32の
    MessageBoxWは単独のプロセスからでも確実に表示できるため、これを使う。"""
    import ctypes

    try:
        ctypes.windll.user32.MessageBoxW(None, message, "imgdb-gui", 0x10)  # MB_ICONERROR
    except Exception:
        pass


def _write_crash_log(detail: str) -> Path:
    """config.yamlの場所(_default_config_path())と同じ~/.imgdb/配下に書く。
    致命的エラーはconfig読込より前に起きることもあるため、config解決の成否に
    依存しない固定の場所にする。"""
    import datetime

    log_dir = Path.home() / ".imgdb"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "gui_crash.log"
    with open(log_path, "a", encoding="utf-8") as f:
        f.write(f"\n--- {datetime.datetime.now().isoformat()} ---\n{detail}\n")
    return log_path


def main() -> None:
    """_main()を丸ごと囲み、どこで何が起きても(コンソールが無くても)利用者に
    必ず気づかせる(ロバスト性の方針、詳細設計書9章)。GUIラッパー設計書で
    「コンソール窓を出さない」設計へ変更したことに伴い新設した。"""
    try:
        _main()
    except SystemExit:
        raise
    except BaseException:
        import traceback

        tb = traceback.format_exc()
        try:
            log_path = _write_crash_log(tb)
            detail = t("gui_see_log_for_details", log_path=log_path)
        except Exception:
            detail = t("gui_crash_log_write_failed")
        _show_fatal_error(t("gui_unexpected_error", detail=detail))
        raise


def _main() -> None:
    parser = argparse.ArgumentParser(prog="imgdb-gui")
    parser.add_argument("--config", type=Path, default=None)
    parser.add_argument("--lang", choices=["en", "ja"], default="en",
                         help="UI/message language (default: en)")
    args = parser.parse_args()
    set_lang(args.lang)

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
        _show_fatal_error(t("gui_server_start_failed", port=port))
        return

    import webview

    from imgdb_gui.jobs import job_manager

    _allow_close = {"value": False}

    class Api:
        def pick_folder(self) -> str | None:
            result = webview.windows[0].create_file_dialog(webview.FOLDER_DIALOG)
            return result[0] if result else None

        def pick_file(self) -> str | None:
            """画像検索タブの「ファイルを選択」ボタン(5.4章)用。"""
            result = webview.windows[0].create_file_dialog(
                webview.OPEN_DIALOG,
                file_types=("Image Files (*.jpg;*.jpeg;*.png;*.bmp;*.gif;*.webp;*.tiff)", "All files (*.*)"),
            )
            return result[0] if result else None

        def pick_config_file(self) -> str | None:
            """プロファイル追加ウィザードの「既存のconfig.yamlを登録」タブ用。"""
            result = webview.windows[0].create_file_dialog(
                webview.OPEN_DIALOG,
                file_types=("YAML files (*.yaml;*.yml)", "All files (*.*)"),
            )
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

    def _on_image_dropped(event) -> None:
        """画像検索タブのドロップゾーン(5.4章)へのファイルドロップを処理する。
        通常のHTML5 File APIではブラウザのセキュリティ上絶対パスが取得できないため、
        pywebviewのDOM API(webview.dom、OSごとのネイティブドラッグ監視と連携して
        ドロップされたFileオブジェクトに`pywebviewFullPath`を補う仕組み)を使う。
        ここはPython側のイベントスレッドで実行されるため、取得したパスをフロントの
        JSへ渡すにはevaluate_jsでCustomEventを発火するほかない(JSから直接は読めない)。"""
        files = (event.get("dataTransfer") or {}).get("files") or []
        paths = [f["pywebviewFullPath"] for f in files if f.get("pywebviewFullPath")]
        if not paths:
            window.evaluate_js("window.dispatchEvent(new CustomEvent('imgdb-image-drop-empty'))")
            return
        window.evaluate_js(
            "window.dispatchEvent(new CustomEvent('imgdb-image-dropped', "
            f"{{detail: {{path: {json.dumps(paths[0])}, multiple: {json.dumps(len(paths) > 1)} }} }}))"
        )

    def _setup_drag_and_drop() -> None:
        from webview.dom import DOMEventHandler

        window.dom.body.on("dragover", DOMEventHandler(lambda e: None, prevent_default=True))
        window.dom.body.on("drop", DOMEventHandler(_on_image_dropped, prevent_default=True))

    window.events.loaded += _setup_drag_and_drop

    def on_closing():
        """ウィンドウ右上のXが押された時の処理。実行中ジョブがあれば一旦閉じるのを
        やめ、JS側の確認ダイアログ(他の操作と統一されたUI)を出す。確認後は
        confirm_and_exit()経由で閉じるため、ここは常に素通りする。"""
        if _allow_close["value"] or not job_manager.has_running_job():
            return True
        window.evaluate_js("window.confirmExitFromNative && window.confirmExitFromNative()")
        return False

    window.events.closing += on_closing

    # webview.start()が例外で終わった場合も、main()の外側のtry/exceptが
    # クラッシュログ書き出し+MessageBoxWでの通知をまとめて行う(ここでの
    # 個別のprint/inputは不要。コンソールが無いため元々機能しない)。
    webview.start(debug=bool(os.environ.get("IMGDB_GUI_DEBUG")))

    server.should_exit = True


if __name__ == "__main__":
    main()
