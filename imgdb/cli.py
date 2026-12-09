"""imgdb CLIエントリポイント(詳細設計書10章)。対話的なプロンプトは一切使わない。"""
from __future__ import annotations

import argparse
import json
import logging
import re
import sys
from pathlib import Path

from imgdb.config import AppConfig, ConfigError, GpuNotAvailableError, load_config, resolve_config_path
from imgdb.db.metadata import MetadataDB
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.i18n import set_lang, t
from imgdb.ops.lock import AlreadyRunningError, acquire_exclusive_lock


class ReadOnlyModeError(Exception):
    """sharing.mode=="readonly"のconfig.yamlに対して書込み系サブコマンドが指定された
    (基本設計書21章・詳細設計書9章・計画)。main()が処理開始前に一元的に判定する。"""


# 詳細設計書10.1章の表のとおり。share checkout・drives list等の読み取り系は対象外。
_WRITE_SUBCOMMANDS = {
    ("drives", "register"), ("drives", "rename"), ("drives", "delete"),
    ("maintenance", "confirm-delete"), ("maintenance", "gc-thumbnails"), ("maintenance", "migrate-ids"),
    ("index", "migrate"),
    ("config", "relocate-ssd"),
    ("share", "publish"),
}


def _is_write_command(args) -> bool:
    if args.command == "scan":
        return True
    if args.command == "describe":
        # --write-db無しは生成結果を表示するだけで、DBは変更しない(読み取り専用)
        return bool(getattr(args, "write_db", False))
    return (args.command, getattr(args, "subcommand", None)) in _WRITE_SUBCOMMANDS


def _print(obj, fmt: str) -> None:
    if fmt == "json":
        print(json.dumps(obj, ensure_ascii=False))
    else:
        if isinstance(obj, list):
            for row in obj:
                print(row)
        else:
            print(obj)


# search metaの--width/--height/--sizeが受け取る範囲式(基本設計書未記載、GUIラッパー設計書
# 12章相当のメタデータ検索条件ビルダーに対応)。例: ">=72"、">=72 and <=144"、"<=72 or >=144"。
# andは両条件を満たす行、orはいずれかを満たす行(範囲の「外側」を指定する場合に使う)。
_RANGE_EXPR_RE = re.compile(
    r"^\s*(>=|<=)\s*(\d+(?:\.\d+)?)\s*(?:(and|or)\s+(>=|<=)\s*(\d+(?:\.\d+)?))?\s*$", re.IGNORECASE
)


def _parse_range_expr(value: str) -> dict:
    """argparseのtype=として使う。戻り値は{"op1","val1","logic","op2","val2"}
    (logic/op2/val2は2つ目の条件が無い場合None)。search/meta_search.pyの
    _range_conditionがそのままSQLへ変換する。"""
    m = _RANGE_EXPR_RE.match(value)
    if not m:
        raise argparse.ArgumentTypeError(
            f"invalid range expression: {value!r} (expected e.g. '>=72', '>=72 and <=144', '<=72 or >=144')"
        )
    op1, val1, logic, op2, val2 = m.groups()
    return {
        "op1": op1, "val1": float(val1),
        "logic": logic.lower() if logic else None,
        "op2": op2, "val2": float(val2) if val2 is not None else None,
    }


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="imgdb")
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--verbose", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.add_argument("--version", action="store_true")
    p.add_argument("--lang", choices=["en", "ja"], default="en",
                    help="Message language (default: en)")
    sub = p.add_subparsers(dest="command")

    drives = sub.add_parser("drives").add_subparsers(dest="subcommand")
    r = drives.add_parser("register")
    r.add_argument("--path", required=True, type=Path)
    r.add_argument("--label", required=True)
    lst = drives.add_parser("list")
    lst.add_argument("--format", choices=["table", "json"], default="table")
    rn = drives.add_parser("rename")
    rn.add_argument("--drive-id", required=True, type=int)
    rn.add_argument("--label", required=True)
    dl = drives.add_parser("delete")
    dl.add_argument("--drive-id", required=True, type=int)
    dl.add_argument("--yes", action="store_true")
    dl.add_argument("--format", choices=["table", "json"], default="table")

    scan = sub.add_parser("scan")
    scan_target = scan.add_mutually_exclusive_group(required=True)
    scan_target.add_argument("--drive")
    scan_target.add_argument("--drive-id", type=int)
    scan.add_argument("--full", action="store_true")

    search = sub.add_parser("search").add_subparsers(dest="subcommand")
    s_text = search.add_parser("text")
    s_text.add_argument("query")
    s_text.add_argument("--top-k", type=int, default=30)
    s_text.add_argument("--after", default=None)
    s_text.add_argument("--camera", default=None)
    s_text.add_argument("--format", choices=["table", "json"], default="table")
    s_image = search.add_parser("image")
    s_image.add_argument("path", type=Path)
    s_image.add_argument("--top-k", type=int, default=30)
    s_image.add_argument("--format", choices=["table", "json"], default="table")
    s_similar = search.add_parser("similar")
    s_similar.add_argument("--file-id", type=int, required=True)
    s_similar.add_argument("--top-k", type=int, default=30)
    s_similar.add_argument("--format", choices=["table", "json"], default="table")
    s_dup = search.add_parser("dup")
    s_dup.add_argument("--file-id", type=int, default=None)
    s_dup.add_argument("--phash-threshold", type=int, default=6)
    s_dup.add_argument("--top-k", type=int, default=30)
    s_dup.add_argument("--format", choices=["table", "json"], default="table")
    s_meta = search.add_parser("meta")
    s_meta.add_argument("--name", default=None)
    s_meta.add_argument("--caption", default=None, help="VLMが生成した日本語説明文に対する全文検索")
    s_meta.add_argument("--camera", default=None)
    s_meta.add_argument("--after", default=None)
    s_meta.add_argument("--before", default=None)
    s_meta.add_argument("--drive-label", default=None)
    s_meta.add_argument("--width", type=_parse_range_expr, default=None,
                         help="e.g. '>=72', '>=72 and <=144', '<=72 or >=144' (pixels)")
    s_meta.add_argument("--height", type=_parse_range_expr, default=None, help="same syntax as --width (pixels)")
    s_meta.add_argument("--size", type=_parse_range_expr, default=None, help="same syntax as --width (bytes)")
    s_meta.add_argument("--top-k", type=int, default=30)
    s_meta.add_argument("--format", choices=["table", "json"], default="table")

    describe = sub.add_parser("describe")
    describe.add_argument("--file-id", type=int, required=True)
    describe.add_argument("--write-db", action="store_true")
    describe.add_argument("--format", choices=["table", "json"], default="table")

    export = sub.add_parser("export")
    export.add_argument("--query-id", required=True)
    export.add_argument("--out", required=True, type=Path)

    maint = sub.add_parser("maintenance").add_subparsers(dest="subcommand")
    maint.add_parser("check-consistency").add_argument("--format", choices=["table", "json"], default="table")
    rm = maint.add_parser("review-missing")
    rm.add_argument("--retention-days", type=int, default=None)
    rm.add_argument("--format", choices=["table", "json"], default="table")
    cd = maint.add_parser("confirm-delete")
    cd.add_argument("--file-id", type=int, action="append", default=None)
    cd.add_argument("--all-reviewed", action="store_true")
    cd.add_argument("--yes", action="store_true")
    maint.add_parser("gc-thumbnails")
    maint.add_parser("migrate-ids")

    backup = sub.add_parser("backup").add_subparsers(dest="subcommand")
    br = backup.add_parser("run")
    br.add_argument("--dest", type=Path, default=None)
    br.add_argument("--tier", default="1")

    index = sub.add_parser("index").add_subparsers(dest="subcommand")
    index.add_parser("status").add_argument("--format", choices=["table", "json"], default="table")
    im = index.add_parser("migrate")
    im.add_argument("--to", required=True, choices=["hnsw", "ivf_pq"])

    share = sub.add_parser("share").add_subparsers(dest="subcommand")
    shc = share.add_parser("checkout")
    shc.add_argument("--dest", required=True, type=Path)
    shc.add_argument("--format", choices=["table", "json"], default="table")
    shp = share.add_parser("publish")
    shp.add_argument("--dest", type=Path, default=None)
    shp.add_argument("--format", choices=["table", "json"], default="table")

    sub.add_parser("status").add_argument("--format", choices=["table", "json"], default="table")

    lic = sub.add_parser("licenses")
    lic.add_argument("--format", choices=["table", "json"], default="table")

    config_sub = sub.add_parser("config").add_subparsers(dest="subcommand")
    cv = config_sub.add_parser("validate")
    cv.add_argument("--format", choices=["table", "json"], default="table")
    rs = config_sub.add_parser("relocate-ssd")
    rs.add_argument("--dest", required=True, type=Path)

    # VLM(説明文生成)モデルは数GB〜十数GBと巨大で常用しないこともあるため、
    # describe実行時の自動ダウンロードとは別に、使う時だけ取得・不要になったら
    # 削除できるようにする(GUI設定画面の「ダウンロード」「削除」ボタンもこれを呼ぶ)。
    # --nameを省略した場合はconfig.yamlのmodel.vlm.name(現在使用中のモデル)が対象。
    model = sub.add_parser("model").add_subparsers(dest="subcommand")
    ml = model.add_parser("list")
    ml.add_argument("--format", choices=["table", "json"], default="table")
    ms = model.add_parser("status")
    ms.add_argument("--name", default=None)
    ms.add_argument("--format", choices=["table", "json"], default="table")
    md = model.add_parser("download")
    md.add_argument("--name", default=None)
    md.add_argument("--format", choices=["table", "json"], default="table")
    mr = model.add_parser("remove")
    mr.add_argument("--name", default=None)
    mr.add_argument("--format", choices=["table", "json"], default="table")
    mu = model.add_parser("use")
    mu.add_argument("--name", required=True)
    mu.add_argument("--format", choices=["table", "json"], default="table")

    return p


def main(argv: list[str] | None = None) -> int:
    # 標準出力/標準エラー出力の文字コードを常にUTF-8にする。標準出力が実際の
    # コンソールではなくパイプ/キャプチャに繋がれている場合(GUIラッパーが
    # subprocess.run(capture_output=True)で起動する場合は常にこれに該当する)、
    # Pythonは既定でOSのANSIコードページ(日本語環境ではcp932)を使おうとするため、
    # ファイル名にcp932で表現できない文字(ドイツ語のウムラウト、キリル文字等)が
    # 含まれているだけでUnicodeEncodeErrorが発生し、--format jsonの出力全体が
    # 壊れてGUI側に「検索に失敗しました」として表示されてしまう(実際にはGUI・CLI
    # どちらのバグでもなく、検索結果自体は正しく得られていた)。
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    parser = build_parser()
    args = parser.parse_args(argv)
    set_lang(args.lang)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                         format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.version:
        print("imgdb 0.1.0")
        return 0

    if args.command == "licenses":
        from imgdb.ops.licenses import list_third_party_packages_as_dicts

        packages = list_third_party_packages_as_dicts()
        if args.format == "json":
            _print({"packages": packages, "count": len(packages)}, "json")
        else:
            for p in packages:
                note = t("license_estimated_suffix") if p["license_source"] == "license-field-first-line" else ""
                print(f"{p['name']}\t{p['version']}\t{p['license']}{note}")
        return 0

    if args.command == "config" and args.subcommand == "validate":
        try:
            config_path = resolve_config_path(args.config)
            load_config(config_path)
        except ConfigError as e:
            print(str(e), file=sys.stderr)
            if args.format == "json":
                print(json.dumps({"valid": False, "error": str(e)}, ensure_ascii=False))
            return 2
        _print({"valid": True} if args.format == "json" else "valid", args.format)
        return 0

    try:
        config_path = resolve_config_path(args.config)
        cfg = load_config(config_path)
    except ConfigError as e:
        print(str(e), file=sys.stderr)
        return 2

    try:
        if cfg.sharing.mode == "readonly" and _is_write_command(args):
            # 処理を何も開始する前に一元的に判定する(基本設計書21章・詳細設計書9章・
            # 10.1章・計画)。個々のops/*.pyやハンドラ側では判定しないため、DB・faiss
            # インデックス・config.yamlへの書込みは一切発生しない。
            raise ReadOnlyModeError(t("readonly_mode_blocked"))
        return dispatch(args, cfg, config_path)
    except ConfigError as e:
        print(str(e), file=sys.stderr)
        return 2
    except GpuNotAvailableError as e:
        print(str(e), file=sys.stderr)
        return 5
    except AlreadyRunningError as e:
        print(str(e), file=sys.stderr)
        return 6
    except ReadOnlyModeError as e:
        print(str(e), file=sys.stderr)
        return 7


def dispatch(args, cfg: AppConfig, config_path: Path) -> int:
    if args.command == "drives":
        return _cmd_drives(args, cfg)
    if args.command == "scan":
        from imgdb.scan.runner import run_scan

        return run_scan(cfg, args.drive, args.drive_id, args.full, args.quiet)
    if args.command == "search":
        return _cmd_search(args, cfg)
    if args.command == "describe":
        return _cmd_describe(args, cfg)
    if args.command == "export":
        return _cmd_export(args, cfg)
    if args.command == "maintenance":
        return _cmd_maintenance(args, cfg)
    if args.command == "backup":
        return _cmd_backup(args, cfg)
    if args.command == "index":
        return _cmd_index(args, cfg)
    if args.command == "status":
        return _cmd_status(args, cfg)
    if args.command == "config" and args.subcommand == "relocate-ssd":
        return _cmd_relocate(args, cfg, config_path)
    if args.command == "share":
        return _cmd_share(args, cfg, config_path)
    if args.command == "model":
        return _cmd_model(args, cfg, config_path)

    print(t("usage_hint"), file=sys.stderr)
    return 1


def _cmd_drives(args, cfg: AppConfig) -> int:
    with MetadataDB(cfg.metadata_db_path) as db:
        if args.subcommand == "register":
            return _cmd_drives_register(args, db)
        if args.subcommand == "list":
            rows = db.list_drives()
            if args.format == "json":
                _print({"drives": [r.__dict__ for r in rows]}, "json")
            else:
                for r in rows:
                    target = r.subpath or t("drives_target_whole")
                    print(f"{r.drive_id}\t{r.label}\t{target}\t{r.volume_guid}\t{r.last_seen_at}")
            return 0
        if args.subcommand == "rename":
            try:
                db.rename_drive(args.drive_id, args.label)
            except ValueError as e:
                print(str(e), file=sys.stderr)
                return 2
            return 0
        if args.subcommand == "delete":
            return _cmd_drives_delete(args, cfg, db)
    return 1


def _cmd_drives_register(args, db: MetadataDB) -> int:
    """--pathはドライブのルート(例: D:\\)でも、その配下の任意のフォルダでもよい。
    ルートでない場合は、そのフォルダが属するドライブのvolume_guidと、ルートからの
    相対パス(subpath、rel_pathと同じ'/'正規化)を求めて保存する(詳細設計書Rev.13)。"""
    import shutil

    from imgdb.ops.volume import get_volume_guid

    path: Path = args.path
    if not path.is_dir():
        print(t("folder_not_found", path=path), file=sys.stderr)
        return 2

    guid = get_volume_guid(str(path))
    subpath = ""
    if guid is None:
        drive_letter = path.drive
        if not drive_letter:
            print(t("drive_not_found", path=path), file=sys.stderr)
            return 2
        guid = get_volume_guid(drive_letter + "\\")
        if guid is None:
            print(t("drive_not_found", path=path), file=sys.stderr)
            return 2
        root = Path(drive_letter + "\\").resolve()
        try:
            subpath = path.resolve().relative_to(root).as_posix()
        except ValueError:
            print(t("folder_not_under_drive", path=path), file=sys.stderr)
            return 2

    capacity = shutil.disk_usage(path).total
    db.register_drive(guid, args.label, capacity, subpath=subpath)
    return 0


def _cmd_drives_delete(args, cfg: AppConfig, db: MetadataDB) -> int:
    """--yes無し(既定)はdry-run。既存のmaintenance confirm-deleteと同じ方針
    (詳細設計書Rev.13)。個々のファイルの削除は既存のops/maintenance.pyの
    _delete_file()にそのまま委譲し、他ドライブの重複ファイルが参照していた
    canonical行は資産ロスト防止のため自動的に昇格される。"""
    from imgdb.ops.maintenance import delete_drive

    if db.get_drive_by_id(args.drive_id) is None:
        print(t("drive_id_not_registered", drive_id=args.drive_id), file=sys.stderr)
        return 2

    with ThumbnailDB(cfg.thumbnails_db_path) as thumb_db:
        index, _dim = _load_index(cfg, db)
        if args.yes:
            try:
                with acquire_exclusive_lock(cfg.ssd_root):
                    result = delete_drive(db, thumb_db, index, args.drive_id, execute=True)
                    if index is not None:
                        index.save(Path(db.get_vector_index_state("main")["index_file_path"]))
            except AlreadyRunningError as e:
                print(str(e), file=sys.stderr)
                return 6
        else:
            result = delete_drive(db, thumb_db, index, args.drive_id, execute=False)
    if args.format == "json":
        _print({"file_count": result["file_count"], "executed": args.yes}, "json")
    else:
        key = "delete_result_done" if args.yes else "delete_result_dryrun"
        print(t(key, n=result["file_count"]))
    return 0


def _load_index(cfg: AppConfig, db: MetadataDB):
    from imgdb.vectorindex.loader import load_backend_from_state

    state = db.get_vector_index_state("main")
    if state is None:
        return None, 0
    backend, dim = load_backend_from_state(cfg, state)
    return backend, dim


def _cmd_search(args, cfg: AppConfig) -> int:
    from imgdb.search.meta_search import run_meta_search
    from imgdb.search.phash_search import run_phash_search
    from imgdb.search.query import SearchQuery
    from imgdb.search.vector_search import embed_query_image, embed_query_text, run_vector_search
    from imgdb.ui.html_export import save_query_cache

    with MetadataDB(cfg.metadata_db_path) as db:
        if args.subcommand == "meta":
            filters = {"camera": args.camera, "date_from": args.after, "date_to": args.before,
                       "drive_label": args.drive_label, "name_like": args.name,
                       "caption_like": args.caption,
                       "width": args.width, "height": args.height, "size": args.size}
            q = SearchQuery(meta_filters=filters, top_k=args.top_k)
            results = run_meta_search(q, db)
        elif args.subcommand == "dup":
            if args.file_id is not None:
                # 利用者が起点ファイルを明示した場合(GUIマニュアル確認時の要望:
                # 重複検索の起点が毎回DB内の任意の1件になり指定できないのは分かりにくい)。
                base_row = db.get_file(args.file_id)
                if base_row is None:
                    print(t("file_id_not_found"), file=sys.stderr)
                    return 1
                if base_row.phash is None:
                    print(t("file_has_no_phash"), file=sys.stderr)
                    return 1
                base_phash = base_row.phash
            else:
                # 起点を指定しない場合は従来どおりDB内から任意の1件を選ぶ(手早く試す用)
                canonical_rows = db.conn.execute(
                    "SELECT phash FROM files WHERE canonical_file_id IS NULL AND phash IS NOT NULL LIMIT 1"
                ).fetchall()
                base_phash = canonical_rows[0]["phash"] if canonical_rows else None
            if base_phash is None:
                results = []
            else:
                q = SearchQuery(phash=base_phash, top_k=args.top_k)
                results = run_phash_search(q, db, max_distance=args.phash_threshold)
        else:
            try:
                if args.subcommand == "text":
                    vec = embed_query_text(args.query, cfg.clip)
                    filters = {"date_from": args.after, "camera": args.camera}
                elif args.subcommand == "image":
                    try:
                        vec = embed_query_image(args.path, cfg.clip)
                    except OSError as e:
                        # 画像が見つからない(FileNotFoundError)・画像として読み込めない
                        # (PIL.UnidentifiedImageError、いずれもOSErrorのサブクラス)場合、
                        # 未処理のトレースバックではなく分かりやすいメッセージを出す。
                        # このtry/exceptは意図的にembed_query_image呼び出しだけを囲む:
                        # 外側のtryブロック全体を囲むと、"similar"が読み込むインデックス
                        # ファイルが欠損/破損した場合のOSErrorまで誤って「画像を読み込め
                        # ません」と表示してしまう
                        print(t("image_read_failed", error=e), file=sys.stderr)
                        return 2
                    filters = None
                elif args.subcommand == "similar":
                    row = db.get_file(args.file_id)
                    if row is None:
                        print(t("file_id_not_found"), file=sys.stderr)
                        return 1
                    index, _dim = _load_index(cfg, db)
                    recon = None
                    for ids, vectors in index.iter_reconstruct(index.count or 1):
                        pos = list(ids).index(row.canonical_file_id or row.file_id)
                        recon = vectors[pos]
                        break
                    vec = recon
                    filters = None
                else:
                    print(t("unknown_search_subcommand"), file=sys.stderr)
                    return 1
            except GpuNotAvailableError:
                raise

            index, _dim = _load_index(cfg, db)
            if index is None:
                results = []
            else:
                q = SearchQuery(vector=vec, meta_filters=filters, top_k=args.top_k)
                results = run_vector_search(q, index, db)

        if args.format == "json":
            query_id = save_query_cache(cfg, results)
            _print({"results": [r.to_json() for r in results], "count": len(results), "query_id": query_id}, "json")
        else:
            query_id = save_query_cache(cfg, results)
            print(f"query_id={query_id}")
            for r in results:
                print(f"{r.file_id}\t{r.score}\t{r.rel_path}\t{r.drive_label}\t{r.full_path or ''}")
    return 0


def _cmd_describe(args, cfg: AppConfig) -> int:
    """`imgdb describe --file-id <id>`(詳細設計書8.8章・計画、Phase6)。VLMで日本語の
    説明文を生成する。モデルは呼び出しごとにロードする(search text/image と同じ流儀)。
    実体ファイルの解決はMetadataDB.resolve_original_file(GUIの「フルサイズを開く」等と
    共通)に任せる。"""
    from imgdb.caption.describe import generate_caption

    with MetadataDB(cfg.metadata_db_path) as db:
        resolved = db.resolve_original_file(args.file_id)
        if resolved.error == "not_found":
            print(t("file_id_not_found"), file=sys.stderr)
            return 1
        if resolved.error == "drive_not_connected":
            print(t("describe_drive_not_connected", label=resolved.drive_label), file=sys.stderr)
            return 1
        if resolved.error == "missing":
            print(t("describe_file_missing", path=resolved.full_path), file=sys.stderr)
            return 1

        caption = generate_caption(resolved.full_path, cfg.vlm)

        if args.write_db:
            db.update_caption(args.file_id, caption, cfg.vlm.name)

    if args.format == "json":
        _print({"file_id": args.file_id, "caption_ja": caption, "model": cfg.vlm.name,
                "written": bool(args.write_db)}, "json")
    else:
        print(t("describe_done", file_id=args.file_id))
        print(caption)
    return 0


def _cmd_model(args, cfg: AppConfig, config_path: Path) -> int:
    """`imgdb model list|status|download|remove|use`。VLM(説明文生成)モデルは
    数GB〜十数GBと巨大で常用しないこともあるため、describe実行時の自動ダウンロード
    とは別に、CLIPと相性の良い(CLIP/SigLIP系ビジョンエンコーダを採用した)候補も
    含むVLM_MODEL_PRESETSから使う時だけ任意に選んで取得・不要になったら削除・既定
    モデルとして採用できるようにする(GUIの「ダウンロード」「削除」「使用する」
    ボタンも同じconfig.vlm_cache_info/download_vlm_model/remove_vlm_model/
    set_vlm_modelを呼ぶ)。status/download/removeのモデルロード(GPU使用)は
    行わないため、GPU無し環境でも実行できる。"""
    from imgdb.config import (
        VLM_MODEL_PRESETS, download_vlm_model, find_vlm_preset, remove_vlm_model,
        set_vlm_model, vlm_cache_info,
    )

    if args.subcommand == "list":
        rows = []
        for preset in VLM_MODEL_PRESETS:
            info = vlm_cache_info(preset.repo_id)
            rows.append({
                "name": preset.repo_id, "label": preset.label,
                "current": preset.repo_id == cfg.vlm.name,
                "downloaded": info["downloaded"],
                "disk_gb_estimate": preset.disk_gb,
                "vram_gb_estimate": dict(preset.vram_gb),
                "vision_encoder": preset.vision_encoder,
                "note": preset.note,
            })
        if args.format == "json":
            _print(rows, "json")
        else:
            print(t("model_list_header"))
            for row in rows:
                state = t("model_downloaded") if row["downloaded"] else t("model_not_downloaded")
                mark = "*" if row["current"] else " "
                v = row["vram_gb_estimate"]
                print(f"{mark}{row['name']}\t{state}\t~{row['disk_gb_estimate']:.1f}GB\t"
                      f"~{v['none']:.1f}/{v['int8']:.1f}/{v['int4']:.1f}GB\t{row['vision_encoder']}")
        return 0

    name = args.name or cfg.vlm.name

    if args.subcommand == "status":
        info = vlm_cache_info(name)
        size_gb = info["size_bytes"] / (1024 ** 3)
        if args.format == "json":
            _print({"name": name, "downloaded": info["downloaded"],
                    "size_bytes": info["size_bytes"]}, "json")
        else:
            state = t("model_downloaded") if info["downloaded"] else t("model_not_downloaded")
            print(f"{name}\t{state}\t{size_gb:.1f}GB")
        return 0
    if args.subcommand == "download":
        preset = find_vlm_preset(name)
        if preset is not None and args.format != "json":
            print(t("model_download_estimate", disk_gb=preset.disk_gb,
                     quantization=cfg.vlm.quantization,
                     vram_gb=preset.vram_gb.get(cfg.vlm.quantization, preset.vram_gb["none"])))
        print(t("model_downloading", name=name))
        download_vlm_model(name)
        if args.format == "json":
            info = vlm_cache_info(name)
            _print({"name": name, "downloaded": info["downloaded"],
                    "size_bytes": info["size_bytes"]}, "json")
        else:
            print(t("model_download_done", name=name))
        return 0
    if args.subcommand == "remove":
        result = remove_vlm_model(name)
        size_gb = result["size_bytes"] / (1024 ** 3)
        if args.format == "json":
            _print({"name": name, "removed": result["removed"],
                    "size_bytes": result["size_bytes"]}, "json")
        elif result["removed"]:
            print(t("model_remove_done", name=name, size_gb=size_gb))
        else:
            print(t("model_remove_not_downloaded", name=name))
        return 0
    if args.subcommand == "use":
        set_vlm_model(config_path, cfg, name)
        info = vlm_cache_info(name)
        if args.format == "json":
            _print({"name": name, "downloaded": info["downloaded"]}, "json")
        else:
            print(t("model_use_done", name=name))
            if not info["downloaded"]:
                print(t("model_use_not_downloaded_note", name=name))
        return 0
    return 1


def _cmd_export(args, cfg: AppConfig) -> int:
    from imgdb.ui.html_export import QueryNotFoundError, export_html

    try:
        count = export_html(cfg, args.query_id, args.out)
    except QueryNotFoundError as e:
        print(str(e), file=sys.stderr)
        return 1
    print(t("export_done", count=count, out=args.out))
    return 0


def _cmd_maintenance(args, cfg: AppConfig) -> int:
    from imgdb.ops.maintenance import check_consistency, confirm_delete, gc_thumbnails, review_missing

    if args.subcommand == "migrate-ids":
        # migrate_ids()は末尾でmetadata.dbファイル自体をos.replaceで入れ替えるため、
        # 下のwith MetadataDB(...)と同じ接続を共有させない(別の接続を開いたまま
        # 入れ替えるとWindows上でファイル置換が失敗しうる)。thumbnails.dbも使わない。
        from imgdb.ops.idmigrate import IdMigrationError, migrate_ids

        try:
            with acquire_exclusive_lock(cfg.ssd_root):
                result = migrate_ids(cfg)
        except IdMigrationError as e:
            print(str(e), file=sys.stderr)
            return 1
        if result.already_migrated:
            print(t("migrate_ids_already_done"))
        else:
            print(t("migrate_ids_done", drives=result.drives_migrated,
                    files=result.files_migrated, vectors=result.vectors_migrated))
        return 0

    with MetadataDB(cfg.metadata_db_path) as db, ThumbnailDB(cfg.thumbnails_db_path) as thumb_db:
        if args.subcommand == "check-consistency":
            result = check_consistency(db, thumb_db)
            _print(result if args.format == "json" else str(result), args.format)
            return 3 if result["orphaned_thumbnails"] or result["orphaned_metadata"] else 0

        if args.subcommand == "review-missing":
            retention = args.retention_days or cfg.lifecycle.missing_retention_days
            rows = review_missing(db, retention)
            if args.format == "json":
                _print({"files": [r.__dict__ for r in rows]}, "json")
            else:
                for r in rows:
                    print(f"{r.file_id}\t{r.rel_path}\t{r.missing_since}")
            return 0

        if args.subcommand == "confirm-delete":
            if not args.file_id and not args.all_reviewed:
                print(t("confirm_delete_need_arg"), file=sys.stderr)
                return 2
            index, _dim = _load_index(cfg, db)
            if args.yes:
                with acquire_exclusive_lock(cfg.ssd_root):
                    targets = confirm_delete(
                        db, thumb_db, index, file_ids=args.file_id, all_reviewed=args.all_reviewed,
                        retention_days=cfg.lifecycle.missing_retention_days, execute=True,
                    )
                    if index is not None:
                        index.save(Path(db.get_vector_index_state("main")["index_file_path"]))
            else:
                targets = confirm_delete(
                    db, thumb_db, index, file_ids=args.file_id, all_reviewed=args.all_reviewed,
                    retention_days=cfg.lifecycle.missing_retention_days, execute=False,
                )
            if not targets:
                return 1
            key = "delete_result_done" if args.yes else "delete_result_dryrun"
            print(t(key, n=len(targets)))
            return 0

        if args.subcommand == "gc-thumbnails":
            n = gc_thumbnails(db, thumb_db)
            print(t("gc_thumbnails_done", n=n))
            return 0
    return 1


def _cmd_backup(args, cfg: AppConfig) -> int:
    from imgdb.ops.backup import run_backup

    dest = args.dest or cfg.backup.dest
    if dest is None:
        print(t("backup_dest_missing"), file=sys.stderr)
        return 2
    tier = int(args.tier) if args.tier in ("1", "2") else "all"
    try:
        result = run_backup(cfg, dest, tier)
    except Exception as e:
        print(t("backup_failed", error=e), file=sys.stderr)
        return 1
    print(t("backup_done", dest=result.dest, files=", ".join(result.files)))
    return 0


def _cmd_index(args, cfg: AppConfig) -> int:
    with MetadataDB(cfg.metadata_db_path) as db:
        if args.subcommand == "status":
            state = db.get_vector_index_state("main")
            if state is None:
                _print({"index_type": None, "vector_count": 0}, args.format)
                return 0
            obj = {"index_type": state["index_type"], "vector_count": state["vector_count"],
                   "dim": state["dim"],
                   "thresholds": {"flat_max_vectors": cfg.vector_index.thresholds.flat_max_vectors,
                                  "hnsw_max_vectors": cfg.vector_index.thresholds.hnsw_max_vectors}}
            _print(obj if args.format == "json" else str(obj), args.format)
            return 0
        if args.subcommand == "migrate":
            from imgdb.vectorindex.migrate import IndexMigrationError, migrate

            try:
                with acquire_exclusive_lock(cfg.ssd_root):
                    migrate(cfg, db, args.to)
            except IndexMigrationError as e:
                print(str(e), file=sys.stderr)
                return 1
            print(t("index_migrate_done", to=args.to))
            return 0
    return 1


def _cmd_status(args, cfg: AppConfig) -> int:
    with MetadataDB(cfg.metadata_db_path) as db:
        running = db.get_running_session()
        state = db.get_vector_index_state("main")
        obj = {
            "drives_count": len(db.list_drives()),
            "files_count": db.count_files(),
            "index": {"type": state["index_type"] if state else None,
                      "vector_count": state["vector_count"] if state else 0},
            "running_session": dict(running) if running else None,
        }
        _print(obj if args.format == "json" else str(obj), args.format)
    return 0


def _cmd_relocate(args, cfg: AppConfig, config_path: Path) -> int:
    from imgdb.ops.relocate import RelocationAborted, RelocationError, RelocationFailedError, relocate_ssd_root

    try:
        with acquire_exclusive_lock(cfg.ssd_root):
            relocate_ssd_root(cfg, config_path, args.dest)
    except RelocationError as e:
        print(str(e), file=sys.stderr)
        return 2
    except RelocationFailedError as e:
        print(str(e), file=sys.stderr)
        return 1
    except RelocationAborted as e:
        print(str(e), file=sys.stderr)
        return 3
    print(t("relocate_done", dest=args.dest))
    return 0


def _cmd_share(args, cfg: AppConfig, config_path: Path) -> int:
    # --format jsonはimgdb_gui/jobs.pyがsubprocessの標準出力から結果(競合ファイルの
    # content_hash一覧等)を取得するために追加した(GUIラッパー設計書12.5章)。
    # 既存のtable向け出力・終了コードは変えない(後方互換)。
    fmt = getattr(args, "format", "table")

    if args.subcommand == "checkout":
        from imgdb.ops.share import checkout_share

        with acquire_exclusive_lock(cfg.ssd_root):
            result = checkout_share(cfg, config_path, args.dest)
        print(t("share_checkout_done", dest=result.dest, seq=result.seq))
        if fmt == "json":
            print(json.dumps({"dest": str(result.dest), "seq": result.seq}, ensure_ascii=False))
        return 0

    if args.subcommand == "publish":
        from imgdb.ops.share import publish_share

        dest = args.dest or (Path(cfg.sharing.shared_dest) if cfg.sharing.shared_dest else None)
        if dest is None:
            print(t("share_publish_dest_missing"), file=sys.stderr)
            if fmt == "json":
                print(json.dumps({"error": t("share_publish_dest_missing")}, ensure_ascii=False))
            return 2
        try:
            result = publish_share(cfg, dest)
        except Exception as e:
            print(t("share_publish_failed", error=e), file=sys.stderr)
            if fmt == "json":
                print(json.dumps({"error": str(e)}, ensure_ascii=False))
            return 1

        if result.invalidated:
            print(t("share_publish_invalidated"), file=sys.stderr)
            if fmt == "json":
                print(json.dumps({"dest": str(result.dest), "invalidated": True,
                                   "nothing_published": False, "conflicting_hashes": [],
                                   "published": False}, ensure_ascii=False))
            return 1
        conflicts = ", ".join(result.conflicting_hashes)
        if result.nothing_published:
            print(t("share_publish_nothing", conflicts=conflicts))
            if fmt == "json":
                print(json.dumps({"dest": str(result.dest), "invalidated": False,
                                   "nothing_published": True,
                                   "conflicting_hashes": result.conflicting_hashes,
                                   "published": False}, ensure_ascii=False))
            return 3
        if result.conflicting_hashes:
            print(t("share_publish_partial", conflicts=conflicts))
            if fmt == "json":
                print(json.dumps({"dest": str(result.dest), "invalidated": False,
                                   "nothing_published": False,
                                   "conflicting_hashes": result.conflicting_hashes,
                                   "published": True}, ensure_ascii=False))
            return 3
        print(t("share_publish_done", dest=result.dest))
        if fmt == "json":
            print(json.dumps({"dest": str(result.dest), "invalidated": False,
                               "nothing_published": False, "conflicting_hashes": [],
                               "published": True}, ensure_ascii=False))
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
