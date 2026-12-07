"""imgdb CLIサブプロセスの起動・進捗追跡・中断(GUIラッパー設計書3章・6章・7章)。

書込み/操作系コマンドはWindowsのJob Object(JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)に
紐づけて起動する。GUIプロセスが強制終了された場合もOSがJob Objectを閉じる際に
子プロセスを連動して終了させるため、孤立プロセスが残らない。

job_id→{pid, started_at, command}はメモリ上のみで保持し、永続化しない
(GUIラッパー設計書7章。多重実行防止の正しさの根拠はCLI側のOSレベル排他ロックに
あるため、このメモリ上の記録が失われてもCLIの安全性は損なわれない)。
"""
from __future__ import annotations

import ctypes
import datetime as dt
import subprocess
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from imgdb.i18n import get_lang
from imgdb_gui.pyexec import python_env, python_executable

CREATE_NEW_PROCESS_GROUP = 0x00000200
CREATE_NO_WINDOW = 0x08000000
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectExtendedLimitInformation = 9


def _create_job_object() -> int:
    """新しいWindows Job Objectを作成し、KILL_ON_JOB_CLOSEを設定したハンドルを返す。"""
    handle = ctypes.windll.kernel32.CreateJobObjectW(None, None)
    if not handle:
        raise OSError("CreateJobObjectWに失敗しました")

    class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("PerProcessUserTimeLimit", ctypes.c_int64),
            ("PerJobUserTimeLimit", ctypes.c_int64),
            ("LimitFlags", ctypes.c_uint32),
            ("MinimumWorkingSetSize", ctypes.c_size_t),
            ("MaximumWorkingSetSize", ctypes.c_size_t),
            ("ActiveProcessLimit", ctypes.c_uint32),
            ("Affinity", ctypes.c_size_t),
            ("PriorityClass", ctypes.c_uint32),
            ("SchedulingClass", ctypes.c_uint32),
        ]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(f, ctypes.c_uint64) for f in
                    ("ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                     "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
        _fields_ = [
            ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
            ("IoInfo", IO_COUNTERS),
            ("ProcessMemoryLimit", ctypes.c_size_t),
            ("JobMemoryLimit", ctypes.c_size_t),
            ("PeakProcessMemoryUsed", ctypes.c_size_t),
            ("PeakJobMemoryUsed", ctypes.c_size_t),
        ]

    info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
    info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = ctypes.windll.kernel32.SetInformationJobObject(
        handle, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)
    )
    if not ok:
        raise OSError("SetInformationJobObjectに失敗しました")
    return handle


@dataclass
class Job:
    job_id: str
    command: list[str]
    started_at: str
    process: subprocess.Popen
    job_handle: int
    returncode: int | None = None
    stderr_tail: list[str] = field(default_factory=list)
    stdout_tail: list[str] = field(default_factory=list)
    _stderr_lock: threading.Lock = field(default_factory=threading.Lock)
    _stdout_lock: threading.Lock = field(default_factory=threading.Lock)


class JobManager:
    def __init__(self):
        self._jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    def _cleanup_finished(self) -> None:
        """既に終了したジョブのWindows Job Objectハンドルを解放し、エントリを捨てる。
        これを呼ばないと、GUIを1回起動している間に何度scan/backup/migrate等を実行しても
        ハンドルとJobエントリが無制限に積み重なる(コードレビューで発覚)。次にstart()が
        呼ばれるタイミングでまとめて行えば十分で、ポーリング中のジョブに影響しない
        (フロントエンドはjob.running=falseを一度確認した時点でポーリングを止めるため)。"""
        with self._lock:
            finished_ids = [jid for jid, j in self._jobs.items() if j.process.poll() is not None]
            for jid in finished_ids:
                job = self._jobs.pop(jid)
                ctypes.windll.kernel32.CloseHandle(job.job_handle)

    def start(self, imgdb_args: list[str], config_path: Path, *, capture_stdout: bool = False) -> str:
        """capture_stdout=True(share checkout/publish専用、GUIラッパー設計書12.5章)の場合、
        標準出力をDEVNULLへ捨てずに溜め込み、完了後にjob.stdout_tailから結果JSON
        (--format jsonの1行)を取得できるようにする。他のジョブ(scan/backup等)は
        進捗をDB直接参照で取るため、既定のDEVNULLのままで変わらない。"""
        self._cleanup_finished()
        command = [python_executable(), "-m", "imgdb.cli", "--config", str(config_path),
                   "--lang", get_lang(), *imgdb_args]
        job_id = uuid.uuid4().hex[:12]
        proc = subprocess.Popen(
            command,
            creationflags=CREATE_NEW_PROCESS_GROUP | CREATE_NO_WINDOW,
            stdout=subprocess.PIPE if capture_stdout else subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",  # imgdb.cli側は常にUTF-8で書き込む(cli.py main()参照)
            env=python_env(),
        )
        job_handle = _create_job_object()
        # 【実装上の注意】CREATE_SUSPENDED+AssignProcessToJobObject+ResumeThreadによる
        # 生成直後の割り当て(GUIラッパー設計書3章の実装上の注意)はこの版では実装しておらず、
        # Popen直後にAssignProcessToJobObjectするごく短い時間差が残る。この間にGUIが
        # 強制終了されると当該子プロセスだけJob Objectの保護対象から漏れる可能性があるが、
        # 詳細設計書Rev.6のOSレベル排他ロックが最終防御として働くため、データ破損には
        # つながらない(同設計書3章に明記された許容範囲の簡略化)。
        ok = ctypes.windll.kernel32.AssignProcessToJobObject(job_handle, int(proc._handle))
        if not ok:
            pass  # 既にプロセスが終了している等。排他ロックが最終防御のため致命的ではない

        job = Job(job_id=job_id, command=command, started_at=dt.datetime.now().isoformat(),
                  process=proc, job_handle=job_handle)
        with self._lock:
            self._jobs[job_id] = job

        def _drain_stderr():
            for line in proc.stderr:
                with job._stderr_lock:
                    job.stderr_tail.append(line.rstrip())
                    del job.stderr_tail[:-50]

        threading.Thread(target=_drain_stderr, daemon=True).start()

        if capture_stdout:
            def _drain_stdout():
                for line in proc.stdout:
                    with job._stdout_lock:
                        job.stdout_tail.append(line.rstrip())
                        del job.stdout_tail[:-50]

            threading.Thread(target=_drain_stdout, daemon=True).start()

        return job_id

    def get(self, job_id: str) -> Job | None:
        with self._lock:
            return self._jobs.get(job_id)

    def has_running_job(self) -> bool:
        """GUI終了時の確認ダイアログ判定用(GUIラッパー設計書7章)。
        実行中の書込み系ジョブ(scan/backup run/index migrate/relocate-ssd等)が
        1つでもあればTrue。"""
        with self._lock:
            jobs = list(self._jobs.values())
        return any(j.process.poll() is None for j in jobs)

    def poll(self, job_id: str) -> dict:
        job = self.get(job_id)
        if job is None:
            return {"found": False}
        rc = job.process.poll()
        with job._stderr_lock:
            tail = list(job.stderr_tail)
        with job._stdout_lock:
            stdout_tail = list(job.stdout_tail)
        return {"found": True, "running": rc is None, "returncode": rc, "log_tail": tail,
                "stdout_tail": stdout_tail}

    def cancel(self, job_id: str) -> bool:
        """CLIのCtrl+Cと同義の中断信号を送る(GUIラッパー設計書5.3章・9.2章)。
        CREATE_NEW_PROCESS_GROUPで起動した子プロセスへCTRL_BREAK_EVENTを送ると、
        CLI側で登録したSIGBREAKハンドラ(scan/runner.py・ops/relocate.py)が
        KeyboardInterruptと同じ安全な中断経路を実行する。"""
        job = self.get(job_id)
        if job is None or job.process.poll() is not None:
            return False
        import signal

        job.process.send_signal(signal.CTRL_BREAK_EVENT)
        return True


job_manager = JobManager()
