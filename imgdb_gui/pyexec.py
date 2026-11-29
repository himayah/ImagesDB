"""imgdbサブプロセスを起動する際の実体Pythonインタプリタの解決(GUIラッパー設計書3章・6章)。

Python 3.12のvenvは`.venv\\Scripts\\python.exe`を、実インタプリタ本体のコピーではなく
極小の中継バイナリ(venvlauncher)として配置する。これを`subprocess.Popen([sys.executable, ...])`
で起動すると、venvlauncherは即座に実体インタプリタをさらに子プロセスとして起動して
処理を委ね、自身は待機するだけの中継役になる。つまり子プロセスがもう1段深くなる。

この中継段がscanなどの「中断」機能を壊す。job_manager.start()はWindowsの
CREATE_NEW_PROCESS_GROUPで子プロセス(venvlauncher)を起動し、CTRL_BREAK_EVENTを
その子プロセスグループへ送ることで中断を実現する(9.2章)。しかし実際にimgdb.cliを
実行し、SIGBREAKハンドラ(9章)を登録しているのはvenvlauncherが起動した「孫」
プロセスの方であり、孫プロセスはCREATE_NEW_PROCESS_GROUPの対象ではないため、
CTRL_BREAK_EVENTが届かない(実機検証により、中継プロセス・孫プロセスのいずれも
反応せず、スキャンが止まらないことを確認した)。

`sys._base_executable`(venvlauncherを介さない実体のpython.exe。Python 3.11以降で
常に利用可能)を直接起動し、`__PYVENV_LAUNCHER__`環境変数(venvlauncher自身が内部で
使っているのと同じ、venvのsite-packagesを有効化させる仕組み)を渡すことで、中継無しの
直接起動にし、「中断」が本当に実行中のプロセスへ届くようにする。
"""
from __future__ import annotations

import os
import sys


def python_executable() -> str:
    """venvlauncherを介さない、実体のpython.exeパスを返す。"""
    return getattr(sys, "_base_executable", sys.executable)


def python_env() -> dict[str, str]:
    """python_executable()で起動してもvenvのsite-packagesが有効になる環境変数を返す。"""
    env = os.environ.copy()
    base = getattr(sys, "_base_executable", sys.executable)
    if base != sys.executable:
        env["__PYVENV_LAUNCHER__"] = sys.executable
    return env
