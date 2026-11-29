"""FastAPIバックエンド(GUIラッパー設計書3章・6章・8章・9章)。

- 書込み/操作系コマンド(scan、drives register、maintenance confirm-delete、
  backup run、index migrate、config relocate-ssd)はsubprocess(Job Object付き、
  jobs.py)で起動し、終了コードのみで成否を判断する。
- 参照系コマンド(search、drives list、status等)は--format jsonでサブプロセス
  起動し、標準出力のJSONをそのまま描画データとして使う。
- 進捗とサムネイル画像は、CLIを経由せずmetadata.db/thumbnails.dbを直接(読み取り専用で)
  参照する。
"""
from __future__ import annotations

import shutil
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb_gui.cli_bridge import run_cli_json
from imgdb_gui.jobs import job_manager
from imgdb_gui.state import get_state

app = FastAPI(title="imgdb-gui")


def _config_path() -> Path:
    return get_state().config_path


def _require_cfg():
    st = get_state()
    if st.cfg is None:
        raise HTTPException(status_code=409, detail=st.config_error or "設定が未完了です")
    return st.cfg


# --- 設定・ブートストラップ ---

@app.get("/api/bootstrap")
def bootstrap():
    st = get_state()
    return {"has_config": st.cfg is not None, "config_error": st.config_error,
            "config_path": str(st.config_path)}


@app.get("/api/config")
def get_config():
    import yaml

    path = _config_path()
    if not path.exists():
        return {"exists": False, "raw": {}}
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return {"exists": True, "raw": raw}


class SaveConfigBody(BaseModel):
    raw: dict


@app.post("/api/config")
def save_config(body: SaveConfigBody):
    import yaml

    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(body.raw, f, allow_unicode=True, sort_keys=False)

    rc, data, err = run_cli_json(["config", "validate", "--format", "json"], path)
    get_state().reload()
    return {"valid": rc == 0, "detail": data, "stderr": err}


@app.get("/api/config/ssd-size")
def ssd_size():
    cfg = _require_cfg()

    def dir_size(p: Path) -> int:
        return sum(f.stat().st_size for f in p.rglob("*") if f.is_file()) if p.exists() else 0

    total = dir_size(cfg.ssd_root / "db") + dir_size(cfg.ssd_root / "index")
    return {"ssd_root": str(cfg.ssd_root), "size_bytes": total}


@app.get("/api/fs/free-space")
def free_space(path: str):
    try:
        usage = shutil.disk_usage(path)
    except OSError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return {"free_bytes": usage.free, "total_bytes": usage.total}


# --- ドライブ管理 ---

@app.get("/api/drives")
def list_drives():
    cfg = _require_cfg()
    rc, data, err = run_cli_json(["drives", "list", "--format", "json"], _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


class RegisterDriveBody(BaseModel):
    path: str
    label: str


@app.post("/api/drives/register")
def register_drive(body: RegisterDriveBody):
    _require_cfg()
    rc, _data, err = run_cli_json(
        ["drives", "register", "--path", body.path, "--label", body.label], _config_path()
    )
    if rc != 0:
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True}


class RenameDriveBody(BaseModel):
    drive_id: int
    label: str


@app.post("/api/drives/rename")
def rename_drive(body: RenameDriveBody):
    _require_cfg()
    rc, _data, err = run_cli_json(
        ["drives", "rename", "--drive-id", str(body.drive_id), "--label", body.label], _config_path()
    )
    if rc != 0:
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True}


@app.get("/api/drives/{drive_id}/delete-preview")
def drive_delete_preview(drive_id: int):
    """削除確認ダイアログに表示する件数だけを返す(dry-run。何も変更しない)。"""
    _require_cfg()
    rc, data, err = run_cli_json(
        ["drives", "delete", "--drive-id", str(drive_id), "--format", "json"], _config_path()
    )
    if rc != 0:
        raise HTTPException(status_code=400, detail=err)
    return data


class DeleteDriveBody(BaseModel):
    drive_id: int


@app.post("/api/drives/delete")
def delete_drive_route(body: DeleteDriveBody):
    """件数がさほど多くないdry-runと同じ処理の延長であり、長時間ジョブではないため、
    scan等とは異なりjob_manager(非同期ジョブ)は使わずrun_cli_jsonで同期的に呼ぶ。"""
    _require_cfg()
    rc, _data, err = run_cli_json(
        ["drives", "delete", "--drive-id", str(body.drive_id), "--yes"], _config_path()
    )
    if rc != 0:
        raise HTTPException(status_code=400, detail=err)
    return {"ok": True}


# --- スキャン ---

class ScanBody(BaseModel):
    drive_id: int
    full: bool = False


_last_scan_job_id: str | None = None


@app.post("/api/scan")
def start_scan(body: ScanBody):
    global _last_scan_job_id
    _require_cfg()
    args = ["scan", "--drive-id", str(body.drive_id)]
    if body.full:
        args.append("--full")
    job_id = job_manager.start(args, _config_path())
    _last_scan_job_id = job_id
    return {"job_id": job_id}


@app.get("/api/scan/current")
def scan_current():
    """画面を切り替えて「スキャン」に戻ってきた際、実行中のスキャンがあれば
    中断ボタン等のUIを復元できるようにする(job_idはブラウザ側のJS変数が
    画面再描画でリセットされるため、サーバ側でも最後のjob_idを覚えておく必要がある)。"""
    if _last_scan_job_id is None:
        return {"job_id": None}
    status = job_manager.poll(_last_scan_job_id)
    if not status.get("found") or not status.get("running"):
        return {"job_id": None}
    return {"job_id": _last_scan_job_id}


@app.get("/api/scan/{job_id}/progress")
def scan_progress(job_id: str):
    cfg = _require_cfg()
    status = job_manager.poll(job_id)
    with MetadataDB(cfg.metadata_db_path) as db:
        session = db.get_running_session() or db.get_last_scan_session()
        session_dict = dict(session) if session else None
    return {"job": status, "session": session_dict}


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    ok = job_manager.cancel(job_id)
    if not ok:
        raise HTTPException(status_code=404, detail="ジョブが見つからないか既に終了しています")
    return {"ok": True}


# --- 検索 ---

class SearchBody(BaseModel):
    type: Literal["text", "image", "similar", "dup", "meta"]
    query: str | None = None
    file_id: int | None = None
    top_k: int = 30
    camera: str | None = None
    after: str | None = None
    phash_threshold: int = 6


@app.post("/api/search")
def search(body: SearchBody):
    _require_cfg()
    args = ["search", body.type, "--top-k", str(body.top_k), "--format", "json"]
    if body.type == "text":
        args.insert(2, body.query or "")
    elif body.type == "image":
        args.insert(2, body.query or "")
    elif body.type == "similar":
        args += ["--file-id", str(body.file_id)]
    elif body.type == "dup":
        args += ["--phash-threshold", str(body.phash_threshold)]
    if body.camera:
        args += ["--camera", body.camera]
    if body.after:
        args += ["--after", body.after]

    rc, data, err = run_cli_json(args, _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


@app.get("/api/thumbnail/{content_hash}")
def thumbnail(content_hash: str):
    cfg = _require_cfg()
    with ThumbnailDB(cfg.thumbnails_db_path) as thumb_db:
        data = thumb_db.get(content_hash)
    if data is None:
        raise HTTPException(status_code=404)
    return Response(content=data, media_type="image/jpeg")


# --- メンテナンス ---

@app.get("/api/maintenance/review-missing")
def review_missing(retention_days: int | None = None):
    _require_cfg()
    args = ["maintenance", "review-missing", "--format", "json"]
    if retention_days is not None:
        args += ["--retention-days", str(retention_days)]
    rc, data, err = run_cli_json(args, _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


@app.post("/api/maintenance/check-consistency")
def check_consistency():
    _require_cfg()
    rc, data, err = run_cli_json(["maintenance", "check-consistency", "--format", "json"], _config_path())
    return {"has_issues": rc == 3, "result": data, "stderr": err}


class ConfirmDeleteBody(BaseModel):
    file_ids: list[int] | None = None
    all_reviewed: bool = False
    yes: bool = False


@app.post("/api/maintenance/confirm-delete")
def confirm_delete(body: ConfirmDeleteBody):
    _require_cfg()
    args = ["maintenance", "confirm-delete"]
    if body.all_reviewed:
        args.append("--all-reviewed")
    for fid in body.file_ids or []:
        args += ["--file-id", str(fid)]
    if body.yes:
        args.append("--yes")
    rc, _data, err = run_cli_json(args, _config_path())
    return {"returncode": rc, "stderr": err}


@app.post("/api/maintenance/gc-thumbnails")
def gc_thumbnails():
    _require_cfg()
    rc, _data, err = run_cli_json(["maintenance", "gc-thumbnails"], _config_path())
    return {"returncode": rc, "stderr": err}


# --- バックアップ ---

class BackupBody(BaseModel):
    dest: str
    tier: Literal["1", "2", "all"] = "1"


@app.post("/api/backup/run")
def backup_run(body: BackupBody):
    _require_cfg()
    job_id = job_manager.start(["backup", "run", "--dest", body.dest, "--tier", body.tier], _config_path())
    return {"job_id": job_id}


@app.get("/api/jobs/{job_id}/status")
def job_status(job_id: str):
    status = job_manager.poll(job_id)
    if not status["found"]:
        raise HTTPException(status_code=404)
    return status


@app.get("/api/jobs/running")
def jobs_running():
    """終了確認(X/サイドバーの「終了」ボタン共通、GUIラッパー設計書7章)用。"""
    return {"running": job_manager.has_running_job()}


# --- インデックス ---

@app.get("/api/index/status")
def index_status():
    _require_cfg()
    rc, data, err = run_cli_json(["index", "status", "--format", "json"], _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


class MigrateBody(BaseModel):
    to: Literal["hnsw", "ivf_pq"]


@app.post("/api/index/migrate")
def index_migrate(body: MigrateBody):
    _require_cfg()
    job_id = job_manager.start(["index", "migrate", "--to", body.to], _config_path())
    return {"job_id": job_id}


# --- ダッシュボード ---

@app.get("/api/status")
def status():
    _require_cfg()
    rc, data, err = run_cli_json(["status", "--format", "json"], _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


# --- SSD移行(詳細設計書8.7章・GUIラッパー設計書9.2章) ---

class RelocateBody(BaseModel):
    dest: str


@app.post("/api/config/relocate-ssd")
def relocate_ssd(body: RelocateBody):
    _require_cfg()
    job_id = job_manager.start(["config", "relocate-ssd", "--dest", body.dest], _config_path())
    return {"job_id": job_id}


@app.get("/api/config/relocate-ssd/{job_id}/progress")
def relocate_progress(job_id: str):
    import json as json_mod

    status = job_manager.poll(job_id)
    job = job_manager.get(job_id)
    progress = None
    if job is not None:
        try:
            dest_arg = job.command[job.command.index("--dest") + 1]
            progress_path = Path(dest_arg) / ".imgdb_relocating_progress.json"
            if progress_path.exists():
                progress = json_mod.loads(progress_path.read_text(encoding="utf-8"))
        except (ValueError, OSError, json_mod.JSONDecodeError):
            progress = None
    return {"job": status, "progress": progress}


@app.post("/api/config/relocate-ssd/{job_id}/cancel")
def relocate_cancel(job_id: str):
    """二段階Ctrl+Cガードの代わりに、GUI側は確認ダイアログを一度表示済みの前提で
    即座に中断信号を送る(ops/relocate.pyのSIGBREAKハンドラが即時中断する)。"""
    ok = job_manager.cancel(job_id)
    if not ok:
        raise HTTPException(status_code=404)
    return {"ok": True}


# --- 静的フロントエンド(HTML/CSS/素のJS、ビルド工程なし。GUIラッパー設計書4章) ---
# 全API定義より後にmountすることで、/api/*が先に一致し優先される。
_static_dir = Path(__file__).parent / "static"
if _static_dir.exists():
    from fastapi.staticfiles import StaticFiles

    app.mount("/", StaticFiles(directory=str(_static_dir), html=True), name="static")
