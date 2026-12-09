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

import json
import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel

from imgdb.config import AppConfig, SharingConfig, write_config
from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.i18n import get_lang, t
from imgdb_gui.cli_bridge import run_cli_json
from imgdb_gui.jobs import job_manager
from imgdb_gui.profiles import load_profiles_file, save_profiles_file
from imgdb_gui.state import get_state

app = FastAPI(title="imgdb-gui")


def _config_path() -> Path:
    return get_state().config_path


def _require_cfg():
    st = get_state()
    if st.cfg is None:
        raise HTTPException(status_code=409, detail=st.config_error or t("gui_setup_incomplete"))
    return st.cfg


# --- プロファイル管理(GUIラッパー設計書12章) ---
# 「プロファイル」はGUI専用の概念で、~/.imgdb/profiles.yamlに保存する(imgdb.cli自体は
# 関与しない)。profiles.yamlが存在しない場合、現在のconfig_pathを指す単一の暗黙
# プロファイルとして振る舞う(既存利用者の挙動を変えないための後方互換、12.1章)。

def _effective_profiles() -> tuple[list[dict], str, bool]:
    """戻り値: (プロファイル一覧, アクティブな名前, 暗黙モードかどうか)。"""
    data = load_profiles_file()
    entries = data["profiles"]
    if not entries:
        name = t("gui_profile_default_name")
        return [{"name": name, "config_path": str(get_state().config_path)}], name, True
    names = {p["name"] for p in entries}
    active = data["active"] if data["active"] in names else entries[0]["name"]
    return entries, active, False


def _profile_config_path(name: str) -> Path:
    entries, _active, _implicit = _effective_profiles()
    for p in entries:
        if p["name"] == name:
            return Path(p["config_path"])
    raise HTTPException(status_code=404, detail=t("gui_profile_not_found"))


def _slugify(name: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_")
    return slug or "profile"


@app.get("/api/profiles")
def list_profiles():
    entries, active, implicit = _effective_profiles()
    return {"profiles": entries, "active": active, "implicit": implicit}


class RegisterProfileBody(BaseModel):
    name: str
    config_path: str


@app.post("/api/profiles")
def register_profile(body: RegisterProfileBody):
    """既存のconfig.yamlファイルをプロファイルとして登録する(12.2章「既存のconfig.yamlを
    後から登録する手段」)。"""
    config_path = Path(body.config_path)
    if not config_path.exists():
        raise HTTPException(status_code=400, detail=t("gui_profile_config_not_found"))
    rc, data, err = run_cli_json(["config", "validate", "--format", "json"], config_path)
    if rc != 0:
        raise HTTPException(status_code=400, detail=(data or {}).get("error") if data else err)

    entries, active, _implicit = _effective_profiles()
    if any(p["name"] == body.name for p in entries):
        raise HTTPException(status_code=400, detail=t("gui_profile_name_duplicate"))
    entries.append({"name": body.name, "config_path": str(config_path)})
    save_profiles_file(entries, active)
    return {"ok": True}


class NewProfileBody(BaseModel):
    name: str
    folder: str
    mode: Literal["owner", "readonly", "collaborative"] = "owner"
    shared_dest: str | None = None


@app.post("/api/profiles/new")
def new_profile(body: NewProfileBody):
    """新規config.yamlを生成してプロファイルとして登録する(12.2章)。
    "collaborative"の場合、新プロファイルのconfig_pathに対して`share checkout`を
    バックグラウンドジョブとして起動する(現在アクティブなプロファイルは切り替えない)。"""
    entries, active, _implicit = _effective_profiles()
    if any(p["name"] == body.name for p in entries):
        raise HTTPException(status_code=400, detail=t("gui_profile_name_duplicate"))

    slug = _slugify(body.name)
    config_dir = Path.home() / ".imgdb" / "profiles" / slug
    if config_dir.exists():
        config_dir = Path.home() / ".imgdb" / "profiles" / f"{slug}_{uuid.uuid4().hex[:8]}"
    new_config_path = config_dir / "config.yaml"

    sharing = SharingConfig(mode="readonly") if body.mode == "readonly" else SharingConfig()
    write_config(new_config_path, AppConfig(ssd_root=Path(body.folder), sharing=sharing))

    entries.append({"name": body.name, "config_path": str(new_config_path)})
    save_profiles_file(entries, active)

    if body.mode == "collaborative":
        if not body.shared_dest:
            raise HTTPException(status_code=400, detail=t("gui_share_dest_required"))
        job_id = job_manager.start(
            ["share", "checkout", "--dest", body.shared_dest, "--format", "json"],
            new_config_path, capture_stdout=True,
        )
        return {"job_id": job_id, "profile": {"name": body.name, "config_path": str(new_config_path)}}
    return {"ok": True}


class SwitchProfileBody(BaseModel):
    name: str


@app.post("/api/profiles/switch")
def switch_profile(body: SwitchProfileBody):
    if job_manager.has_running_job():
        raise HTTPException(status_code=409, detail=t("gui_profile_switch_job_running"))
    config_path = _profile_config_path(body.name)
    get_state().switch_profile(config_path)

    data = load_profiles_file()
    if data["profiles"]:
        save_profiles_file(data["profiles"], body.name)
    return {"ok": True, "access_mode": get_state().access_mode}


class DeleteProfileBody(BaseModel):
    name: str


@app.post("/api/profiles/delete")
def delete_profile(body: DeleteProfileBody):
    """登録解除のみ(config.yaml本体・ssd_root配下のデータは一切削除しない、12.1章)。"""
    entries, active, implicit = _effective_profiles()
    if implicit:
        raise HTTPException(status_code=400, detail=t("gui_profile_not_found"))
    if body.name == active:
        raise HTTPException(status_code=400, detail=t("gui_profile_cannot_delete_active"))
    if len(entries) <= 1:
        raise HTTPException(status_code=400, detail=t("gui_profile_cannot_delete_last"))
    remaining = [p for p in entries if p["name"] != body.name]
    if len(remaining) == len(entries):
        raise HTTPException(status_code=404, detail=t("gui_profile_not_found"))
    save_profiles_file(remaining, active)
    return {"ok": True}


# --- 共有(share checkout/publish、GUIラッパー設計書12.2章・12.5章) ---

class ShareCheckoutBody(BaseModel):
    dest: str


@app.post("/api/share/checkout")
def share_checkout(body: ShareCheckoutBody):
    """現在アクティブなプロファイルに対する`share checkout`(設定画面からの単独実行、
    12.2章のウィザード失敗後の再試行導線)。"""
    _require_cfg()
    job_id = job_manager.start(
        ["share", "checkout", "--dest", body.dest, "--format", "json"],
        _config_path(), capture_stdout=True,
    )
    return {"job_id": job_id}


def _parse_job_result(job_id: str) -> dict:
    status = job_manager.poll(job_id)
    result = None
    if status.get("found") and not status.get("running") and status.get("stdout_tail"):
        try:
            result = json.loads(status["stdout_tail"][-1])
        except (json.JSONDecodeError, IndexError):
            result = None
    return {"job": status, "result": result}


@app.get("/api/share/checkout/{job_id}/status")
def share_checkout_status(job_id: str):
    """`share checkout`はconfig.yamlのsharing.modeをcollaborativeへ書き換える
    (ops/share.py)。このジョブが現在アクティブなプロファイルに対して実行されていた
    場合(設定画面からの単独実行、12.2章のウィザードは未アクティブな新プロファイルに
    対して実行するため該当しない)、ジョブ完了を確認した時点でAppStateのキャッシュを
    再読込しないと、画面を再描画してもaccess_modeが古い"owner"のまま残ってしまう。"""
    out = _parse_job_result(job_id)
    if out["result"] is not None:
        job = job_manager.get(job_id)
        if job is not None:
            try:
                job_config_path = job.command[job.command.index("--config") + 1]
            except ValueError:
                job_config_path = None
            if job_config_path == str(get_state().config_path):
                get_state().reload()
    return out


class SharePublishBody(BaseModel):
    dest: str | None = None


@app.post("/api/share/publish")
def share_publish(body: SharePublishBody):
    """access_mode=="owner"の場合はdest必須(「共有フォルダへ公開」)、
    "collaborative"の場合は省略(config.yamlのsharing.shared_destを使う、「共有先と同期」、
    12.5章)。"""
    _require_cfg()
    args = ["share", "publish", "--format", "json"]
    if body.dest:
        args += ["--dest", body.dest]
    job_id = job_manager.start(args, _config_path(), capture_stdout=True)
    return {"job_id": job_id}


@app.get("/api/share/publish/{job_id}/status")
def share_publish_status(job_id: str):
    out = _parse_job_result(job_id)
    result = out["result"]
    if result and result.get("conflicting_hashes"):
        cfg = _require_cfg()
        drive_labels = {}
        conflicting_files = []
        with MetadataDB(cfg.metadata_db_path) as db:
            for h in result["conflicting_hashes"]:
                for rec in db.find_by_content_hash(h):
                    if not drive_labels:
                        drive_labels.update({d.drive_id: d.label for d in db.list_drives()})
                    conflicting_files.append(
                        {"rel_path": rec.rel_path, "drive_label": drive_labels.get(rec.drive_id, "")}
                    )
        result["conflicting_files"] = conflicting_files
    return out


# --- メンテナンス: グローバルID移行(12.2章・12.4章) ---

@app.get("/api/maintenance/migrate-ids-status")
def migrate_ids_status():
    cfg = _require_cfg()
    with MetadataDB(cfg.metadata_db_path) as db:
        migrated = db.is_global_id_migrated()
    return {"migrated": migrated}


@app.post("/api/maintenance/migrate-ids")
def run_migrate_ids():
    _require_cfg()
    job_id = job_manager.start(["maintenance", "migrate-ids"], _config_path())
    return {"job_id": job_id}


# --- 設定・ブートストラップ ---

@app.get("/api/bootstrap")
def bootstrap():
    st = get_state()
    _profiles, active_name, _implicit = _effective_profiles()
    return {"has_config": st.cfg is not None, "config_error": st.config_error,
            "config_path": str(st.config_path), "lang": get_lang(),
            "access_mode": st.access_mode, "active_profile": active_name}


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
        raise HTTPException(status_code=404, detail=t("gui_job_not_found"))
    return {"ok": True}


# --- 検索 ---

class SearchBody(BaseModel):
    type: Literal["text", "image", "similar", "dup", "meta"]
    query: str | None = None
    file_id: int | None = None
    top_k: int = 30
    camera: str | None = None
    after: str | None = None
    before: str | None = None
    name: str | None = None
    caption: str | None = None
    drive_label: str | None = None
    width: str | None = None   # cli.py _parse_range_exprの式そのまま(例: ">=72 and <=144")
    height: str | None = None  # 同上
    size: str | None = None    # 同上(バイト単位。GUIはMB入力をここで変換してから送る)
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
        if body.file_id is not None:
            args += ["--file-id", str(body.file_id)]
    elif body.type == "meta":
        if body.name:
            args += ["--name", body.name]
        if body.caption:
            args += ["--caption", body.caption]
        if body.before:
            args += ["--before", body.before]
        if body.drive_label:
            args += ["--drive-label", body.drive_label]
        if body.width:
            args += ["--width", body.width]
        if body.height:
            args += ["--height", body.height]
        if body.size:
            args += ["--size", body.size]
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


@app.get("/api/files/{file_id}/detail")
def file_detail(file_id: int):
    """検索結果の詳細パネル用(GUIマニュアル4.4章)。進捗・サムネイルと同様、
    読み取り専用のためCLIを経由せずmetadata.dbを直接参照する。"""
    cfg = _require_cfg()
    with MetadataDB(cfg.metadata_db_path) as db:
        row = db.get_file(file_id)
        if row is None:
            raise HTTPException(status_code=404, detail=t("gui_file_not_found"))
        canonical_id = row.canonical_file_id or row.file_id
        siblings = db.find_active_duplicates(canonical_id, exclude_file_id=file_id)
        drive_labels = {d.drive_id: d.label for d in db.list_drives()}
        full_path_cache: dict[int, str | None] = {}
        return {
            "file_id": row.file_id,
            "rel_path": row.rel_path,
            "drive_id": row.drive_id,
            "drive_label": drive_labels.get(row.drive_id, ""),
            "full_path": db.resolve_full_path(row.drive_id, row.rel_path, full_path_cache),
            "size_bytes": row.size_bytes,
            "width": row.width,
            "height": row.height,
            "exif_taken_at": row.exif_taken_at,
            "exif_camera": row.exif_camera,
            "status": row.status,
            "caption_ja": row.caption_ja,
            "caption_model": row.caption_model,
            "caption_generated_at": row.caption_generated_at,
            "duplicates": [
                {
                    "file_id": s.file_id, "rel_path": s.rel_path,
                    "drive_label": drive_labels.get(s.drive_id, ""),
                    "full_path": db.resolve_full_path(s.drive_id, s.rel_path, full_path_cache),
                }
                for s in siblings
            ],
        }


@app.post("/api/files/{file_id}/describe")
def describe_file(file_id: int):
    """「説明文を生成」(Phase6)。VLMのロードと推論に時間がかかるため、他の書込み系
    操作(scan等)と同じくCLIサブプロセス(Job Object付き)で起動し、GUI側は既存の
    /api/jobs/{job_id}/statusポーリングで完了を検知する。"""
    _require_cfg()
    job_id = job_manager.start(["describe", "--file-id", str(file_id), "--write-db"], _config_path())
    return {"job_id": job_id}


def _resolve_original_file(cfg, file_id: int) -> tuple[Path, str]:
    """file_idから元ファイルの実パスを解決する(「フルサイズを開く」「ダウンロード」・
    「説明文を生成」の共通ロジックはMetadataDB.resolve_original_file(Phase6で切り出し)。
    該当ドライブ/フォルダが接続されていない場合・ファイルが実際には見つからない場合は、
    理由が分かるHTTPExceptionを発生させる。戻り値はファイルの実パスとファイル名
    (保存時のダウンロード名に使う)。"""
    with MetadataDB(cfg.metadata_db_path) as db:
        resolved = db.resolve_original_file(file_id)
    if resolved.error == "not_found":
        raise HTTPException(status_code=404, detail=t("gui_file_not_found"))
    if resolved.error == "drive_not_connected":
        label = resolved.drive_label or t("gui_target_drive_default")
        raise HTTPException(status_code=400, detail=t("gui_connect_drive", label=label))
    if resolved.error == "missing":
        raise HTTPException(status_code=404, detail=t("gui_file_not_found_path", path=resolved.full_path))
    return resolved.full_path, resolved.file_name


@app.post("/api/files/{file_id}/open")
def open_file(file_id: int):
    """「フルサイズを開く」(GUIマニュアル4.4章)。該当ドライブ/フォルダが接続されて
    いる場合のみ、OS既定の画像ビューアで元ファイルを開く。元ファイルの変更・移動・
    削除は一切行わない(読み取りのみ)。"""
    cfg = _require_cfg()
    full_path, _name = _resolve_original_file(cfg, file_id)
    try:
        os.startfile(str(full_path))  # noqa: S606 (Windows専用。既定の画像ビューアで開くだけ)
    except OSError as e:
        # 拡張子に対応する既定のアプリが無い等(例: WinError 1155)。未処理の500では
        # なく、理由が分かるメッセージを返す
        raise HTTPException(status_code=500, detail=t("gui_open_failed", error=e))
    return {"ok": True}


@app.get("/api/files/{file_id}/download")
def download_file(file_id: int):
    """「ダウンロード」(GUIマニュアル4.4章)。「フルサイズを開く」と同じ経路で
    元ファイルを解決し、ブラウザ(WebView2)のダウンロード機構でそのまま保存できる
    ようContent-Dispositionを付けて返す。読み取りのみで、元ファイルの変更・移動・
    削除は一切行わない。"""
    cfg = _require_cfg()
    full_path, name = _resolve_original_file(cfg, file_id)
    return FileResponse(full_path, filename=name, media_type="application/octet-stream")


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


@app.get("/api/model/vlm/presets")
def model_vlm_presets():
    """CLIPと相性の良い(CLIP/SigLIP系ビジョンエンコーダを採用した)候補を含む、
    選択可能なVLMの一覧を返す。各候補の推定ディスク使用量・推定VRAM使用量
    (quantization別)・現在ダウンロード済みかどうか・現在使用中かどうかを含む
    (設定画面でダウンロード前にサイズ・VRAM要件を提示するため)。"""
    _require_cfg()
    rc, data, err = run_cli_json(["model", "list", "--format", "json"], _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


class VlmModelBody(BaseModel):
    name: str | None = None


@app.get("/api/model/vlm/status")
def model_vlm_status(name: str | None = None):
    """説明文生成(VLM)モデルは数GB〜十数GBと巨大で常用しないこともあるため、
    設定画面にローカルへダウンロード済みかどうか・使用容量を表示する(Phase6)。
    nameを省略した場合は現在config.yamlで使用中のモデルが対象。"""
    _require_cfg()
    args = ["model", "status", "--format", "json"]
    if name:
        args += ["--name", name]
    rc, data, err = run_cli_json(args, _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


@app.post("/api/model/vlm/download")
def model_vlm_download(body: VlmModelBody):
    """ダウンロードは数GB〜十数GBかかりうるため、他の書込み系操作と同じく
    CLIサブプロセスのジョブとして起動し、既存の/api/jobs/{job_id}/statusポーリングで
    完了を検知する(describe実行時の初回ダウンロードと同じキャッシュ先を使う)。
    body.nameを省略した場合は現在config.yamlで使用中のモデルが対象。"""
    _require_cfg()
    args = ["model", "download"]
    if body.name:
        args += ["--name", body.name]
    job_id = job_manager.start(args, _config_path())
    return {"job_id": job_id}


@app.post("/api/model/vlm/remove")
def model_vlm_remove(body: VlmModelBody):
    """ローカルの削除のみでGPU/ネットワークを使わないため、ジョブ化せず同期的に返す。
    body.nameを省略した場合は現在config.yamlで使用中のモデルが対象。"""
    _require_cfg()
    args = ["model", "remove", "--format", "json"]
    if body.name:
        args += ["--name", body.name]
    rc, data, err = run_cli_json(args, _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    return data


@app.post("/api/model/vlm/use")
def model_vlm_use(body: VlmModelBody):
    """選んだモデルをconfig.yamlのmodel.vlm.nameへ保存する(ダウンロードは行わない。
    未ダウンロードならdescribe実行時に自動的にダウンロードされる)。"""
    _require_cfg()
    if not body.name:
        raise HTTPException(status_code=400, detail=t("gui_model_name_required"))
    rc, data, err = run_cli_json(["model", "use", "--name", body.name, "--format", "json"], _config_path())
    if rc != 0:
        raise HTTPException(status_code=500, detail=err)
    get_state().reload()
    return data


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


# --- 情報(使用している外部ツールのライセンス一覧) ---

@app.get("/api/licenses")
def licenses():
    """config.yamlの有無・妥当性に関わらず表示できる(imgdb licensesコマンド自体が
    設定読み込み前に処理されるため、_require_cfg()はここでは呼ばない)。"""
    rc, data, err = run_cli_json(["licenses", "--format", "json"], _config_path())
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
