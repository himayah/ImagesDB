"""検索結果サムネ一覧をHTML出力(基本設計書9章・5章、CLI取扱説明書5.4章)。

CLI単体のMVPでは常駐サーバを置かないため、searchコマンド実行時にクエリ結果を
<ssd_root>\\tmp\\query_<id>.json へキャッシュし(query_idを標準出力に表示)、
exportコマンドはそのキャッシュを読んでサムネイル付き単一HTMLファイルを生成する。
"""
from __future__ import annotations

import base64
import html
import json
import time
import uuid
from pathlib import Path

from imgdb.config import AppConfig
from imgdb.db.thumbnails import ThumbnailDB
from imgdb.i18n import t
from imgdb.search.query import SearchResult


def save_query_cache(cfg: AppConfig, results: list[SearchResult]) -> str:
    query_id = uuid.uuid4().hex[:12]
    cache_dir = cfg.ssd_root / "tmp"
    cache_dir.mkdir(parents=True, exist_ok=True)
    payload = {"created_at": time.time(), "results": [r.to_json() for r in results]}
    (cache_dir / f"query_{query_id}.json").write_text(json.dumps(payload), encoding="utf-8")
    return query_id


class QueryNotFoundError(Exception):
    pass


def export_html(cfg: AppConfig, query_id: str, out_path: Path) -> int:
    """キャッシュされた検索結果をサムネイル付きHTMLとして書き出す。書き出した件数を返す。"""
    cache_path = cfg.ssd_root / "tmp" / f"query_{query_id}.json"
    if not cache_path.exists():
        raise QueryNotFoundError(t("query_id_not_found", query_id=query_id))
    payload = json.loads(cache_path.read_text(encoding="utf-8"))
    results = payload["results"]

    cells = []
    with ThumbnailDB(cfg.thumbnails_db_path) as thumb_db:
        for r in results:
            data = thumb_db.get(r["content_hash"])
            img_src = (
                "data:image/jpeg;base64," + base64.b64encode(data).decode("ascii")
                if data else ""
            )
            score_text = f"{r['score']:.4f}" if r["score"] is not None else ""
            cells.append(
                "<div class='cell'>"
                f"<img src='{img_src}' alt=''>"
                f"<div class='meta'>{html.escape(r['rel_path'])}<br>{html.escape(r['drive_label'])} {score_text}</div>"
                "</div>"
            )

    out_html = (
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<style>body{font-family:sans-serif} .grid{display:flex;flex-wrap:wrap;gap:8px}"
        ".cell{width:200px} img{max-width:200px;max-height:200px} .meta{font-size:12px;word-break:break-all}</style>"
        "</head><body><div class='grid'>" + "".join(cells) + "</div></body></html>"
    )
    out_path.write_text(out_html, encoding="utf-8")
    return len(results)
