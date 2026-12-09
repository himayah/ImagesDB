"""User-facing message translation (English default, Japanese via --lang ja).

Only strings a user actually sees (CLI stdout/stderr, exception messages
surfaced to the user, GUI dialogs) go through this catalog. Internal
comments/docstrings stay Japanese, matching the rest of this codebase's
internal documentation language; they are never shown to a user.

The active language is a single process-wide value set once, right after
argument parsing, via set_lang(). Both the CLI (imgdb/cli.py) and the GUI
backend (imgdb_gui/app.py) call set_lang() at startup; everything else
(including imgdb_gui/server.py's request handlers) just calls t() and picks
up whatever was set, with no extra plumbing.
"""
from __future__ import annotations

SUPPORTED_LANGS = ("en", "ja")

_LANG = "en"


def set_lang(lang: str | None) -> None:
    global _LANG
    _LANG = lang if lang in SUPPORTED_LANGS else "en"


def get_lang() -> str:
    return _LANG


_MESSAGES: dict[str, dict[str, str]] = {
    # --- cli.py ---
    "usage_hint": {
        "en": "Usage: imgdb --help",
        "ja": "使い方: imgdb --help",
    },
    "drives_target_whole": {
        "en": "(entire drive)",
        "ja": "(ドライブ全体)",
    },
    "folder_not_found": {
        "en": "Folder not found: {path}",
        "ja": "フォルダが見つかりません: {path}",
    },
    "drive_not_found": {
        "en": "Drive not found: {path}",
        "ja": "ドライブが見つかりません: {path}",
    },
    "folder_not_under_drive": {
        "en": "Folder is not under the drive: {path}",
        "ja": "フォルダがドライブの配下にありません: {path}",
    },
    "drive_id_not_registered": {
        "en": "Drive ID {drive_id} is not registered",
        "ja": "ドライブID {drive_id} は登録されていません",
    },
    "delete_result_done": {
        "en": "{n} item(s) deleted",
        "ja": "{n}件 削除しました",
    },
    "delete_result_dryrun": {
        "en": "{n} item(s) (dry-run; use --yes to execute)",
        "ja": "{n}件 (dry-run、--yesで実行)",
    },
    "image_read_failed": {
        "en": "Cannot read image: {error}",
        "ja": "画像を読み込めません: {error}",
    },
    "file_id_not_found": {
        "en": "file_id not found",
        "ja": "file_idが見つかりません",
    },
    "file_has_no_phash": {
        "en": "This file has no perceptual hash (pHash) yet; run a scan first",
        "ja": "このファイルには知覚ハッシュ(pHash)がありません(先にスキャンを実行してください)",
    },
    "unknown_search_subcommand": {
        "en": "Unknown search subcommand",
        "ja": "不明なsearchサブコマンド",
    },
    "describe_drive_not_connected": {
        "en": 'Please connect "{label}"',
        "ja": "「{label}」を接続してください",
    },
    "describe_file_missing": {
        "en": "File not found: {path}",
        "ja": "ファイルが見つかりません: {path}",
    },
    "describe_done": {
        "en": "Generated a caption for file_id={file_id}",
        "ja": "file_id={file_id} の説明文を生成しました",
    },
    "model_downloaded": {
        "en": "downloaded",
        "ja": "ダウンロード済み",
    },
    "model_not_downloaded": {
        "en": "not downloaded",
        "ja": "未ダウンロード",
    },
    "model_downloading": {
        "en": "Downloading {name}...",
        "ja": "{name} をダウンロードしています...",
    },
    "model_download_done": {
        "en": "Downloaded {name}",
        "ja": "{name} のダウンロードが完了しました",
    },
    "model_remove_not_downloaded": {
        "en": "{name} is not downloaded; nothing to remove",
        "ja": "{name} はダウンロードされていないため、削除は不要です",
    },
    "model_remove_done": {
        "en": "Removed {name} ({size_gb:.1f} GB freed)",
        "ja": "{name} を削除しました({size_gb:.1f}GB解放)",
    },
    "model_list_header": {
        "en": "name\tstate\tdisk(est.)\tVRAM none/int8/int4(est.)\tvision encoder",
        "ja": "モデル名\t状態\tディスク(目安)\tVRAM none/int8/int4(目安)\tビジョンエンコーダ",
    },
    "model_download_estimate": {
        "en": "Estimated disk usage: ~{disk_gb:.1f} GB. Estimated VRAM"
              " (quantization={quantization}): ~{vram_gb:.1f} GB.",
        "ja": "推定ディスク使用量: 約{disk_gb:.1f}GB。推定VRAM使用量"
              "(quantization={quantization}): 約{vram_gb:.1f}GB。",
    },
    "model_use_done": {
        "en": "Set {name} as the model used for captioning (saved to config.yaml).",
        "ja": "{name} を説明文生成に使用するモデルに設定しました(config.yamlへ保存)。",
    },
    "model_use_not_downloaded_note": {
        "en": "Note: {name} is not downloaded yet. It will be downloaded automatically"
              " on the first 'describe' run, or you can fetch it now with 'model download'.",
        "ja": "注意: {name} はまだダウンロードされていません。初回の describe 実行時に"
              "自動的にダウンロードされますが、先に model download で取得することもできます。",
    },
    "export_done": {
        "en": "Exported {count} item(s) to {out}",
        "ja": "{count}件を{out}へ出力しました",
    },
    "confirm_delete_need_arg": {
        "en": "Either --file-id or --all-reviewed is required",
        "ja": "--file-id または --all-reviewed のいずれかが必要です",
    },
    "gc_thumbnails_done": {
        "en": "Deleted {n} orphaned thumbnail(s)",
        "ja": "{n}件の孤立サムネイルを削除しました",
    },
    "backup_dest_missing": {
        "en": "--dest was not given, and config.yaml's backup.dest is not set either",
        "ja": "--dest が未指定で、config.yamlのbackup.destも設定されていません",
    },
    "backup_failed": {
        "en": "Backup failed: {error}",
        "ja": "バックアップに失敗しました: {error}",
    },
    "backup_done": {
        "en": "Backup complete: {dest} ({files})",
        "ja": "バックアップ完了: {dest} ({files})",
    },
    "index_migrate_done": {
        "en": "Migrated index to {to}",
        "ja": "インデックスを{to}へ移行しました",
    },
    "relocate_done": {
        "en": "Changed the DB storage location to {dest}",
        "ja": "SSDの保存先を {dest} へ変更しました",
    },
    "license_estimated_suffix": {
        "en": " (estimated)",
        "ja": "(推定)",
    },
    "readonly_mode_blocked": {
        "en": "This profile is read-only (sharing.mode: \"readonly\"); write commands are disabled.",
        "ja": "このプロファイルは読み取り専用です(sharing.mode: \"readonly\")。"
              "書込み系コマンドは実行できません。",
    },
    "migrate_ids_already_done": {
        "en": "Already migrated to global IDs; nothing to do.",
        "ja": "既にグローバルIDへ移行済みです(変更はありません)。",
    },
    "migrate_ids_done": {
        "en": "Migrated to global IDs: {drives} drive(s), {files} file(s), {vectors} vector(s).",
        "ja": "グローバルIDへ移行しました: ドライブ{drives}件、ファイル{files}件、"
              "ベクトル{vectors}件。",
    },
    "share_checkout_done": {
        "en": "Checked out from {dest} (seq {seq}); this profile is now collaborative.",
        "ja": "{dest} からチェックアウトしました(版番号{seq})。このプロファイルは"
              "共同編集モードになりました。",
    },
    "share_publish_dest_missing": {
        "en": "--dest was not given, and sharing.shared_dest is not set either",
        "ja": "--dest が未指定で、sharing.shared_destも設定されていません",
    },
    "share_publish_failed": {
        "en": "Publish failed: {error}",
        "ja": "公開に失敗しました: {error}",
    },
    "share_publish_invalidated": {
        "en": "Publish was superseded by a concurrent update at the destination (cloud-sync"
              " divergent copy). Nothing was lost locally; run 'share publish' again.",
        "ja": "共有先での同時更新により、この公開は無効化されました(クラウド同期の"
              "分岐コピー)。ローカルの変更は失われていません。再度 share publish を"
              "実行してください。",
    },
    "share_publish_nothing": {
        "en": "Nothing was published: all of your changes conflicted with a newer update"
              " ({conflicts}).",
        "ja": "何も公開されませんでした: 変更の全てが他の人の更新と競合しました"
              "({conflicts})。",
    },
    "share_publish_partial": {
        "en": "Published, but these files conflicted with a newer update and were excluded:"
              " {conflicts}",
        "ja": "公開しましたが、以下のファイルは他の人の更新と競合したため除外されました:"
              " {conflicts}",
    },
    "share_publish_done": {
        "en": "Published to {dest}",
        "ja": "{dest} へ公開しました",
    },

    # --- scan/runner.py ---
    "scan_drive_not_registered": {
        "en": "Drive/folder not registered: {display}",
        "ja": "ドライブ/フォルダが登録されていません: {display}",
    },
    "scan_drive_not_found": {
        "en": "Drive/folder not found: {label} (check that it is connected and the folder exists)",
        "ja": "ドライブ/フォルダが見つかりません: {label}(接続・フォルダの存在を確認してください)",
    },
    "scan_aborted": {
        "en": "Aborted. The next scan will automatically resume from the diff.",
        "ja": "中断しました。次回scanで差分から自動的に再開できます。",
    },
    "scan_done_summary": {
        "en": "Done: {n} processed (added {added} / updated {updated} / skipped {skipped}"
              " / missing {missing})",
        "ja": "完了: {n}件処理(追加{added}/更新{updated}/スキップ{skipped}"
              "/見つからなくなった{missing}件)",
    },
    "scan_progress_counting": {
        "en": "{n} processed (counting total files...)",
        "ja": "{n} 件処理(対象ファイル数を計測しています...)",
    },

    # --- ops/relocate.py ---
    "relocate_dest_same_as_source": {
        "en": "The destination is the same as the current DB storage location."
              " Specify a different folder.",
        "ja": "移行先が現在のDB保存先と同じです。別のフォルダを指定してください。",
    },
    "relocate_dest_not_empty": {
        "en": "The destination folder is not empty: {dest}. Specify an empty folder.",
        "ja": "移行先フォルダが空ではありません: {dest}。空のフォルダを指定してください。",
    },
    "relocate_insufficient_space": {
        "en": "Not enough free space at the destination (needed: {need} bytes, free: {free} bytes).",
        "ja": "移行先の空き容量が不足しています(必要: {need}バイト、空き: {free}バイト)。",
    },
    "relocate_interrupt_warning": {
        "en": "Aborting now means the copy will start over from scratch next time."
              " If you really want to abort, press Ctrl+C again within 10 seconds.",
        "ja": "中断すると次回は最初からコピーをやり直すことになります。"
              "本当に中断する場合は10秒以内にもう一度Ctrl+Cを押してください。",
    },
    "relocate_user_aborted": {
        "en": "Aborted by user",
        "ja": "利用者による中断",
    },
    "relocate_integrity_check_failed": {
        "en": "{name} failed integrity verification: {result}",
        "ja": "{name} の整合性検証に失敗しました: {result}",
    },
    "relocate_vector_count_mismatch": {
        "en": "Vector counts do not match (source: {expected}, destination: {actual})",
        "ja": "ベクトル件数が一致しません(移行元: {expected}, 移行先: {actual})",
    },

    # --- ops/licenses.py ---
    "license_unknown": {
        "en": "Unknown (no machine-readable license info in package metadata)",
        "ja": "不明(パッケージのメタデータに機械可読なライセンス表記なし)",
    },

    # --- ops/lock.py ---
    "already_running": {
        "en": "Another imgdb process is already running against the same ssd_root ({ssd_root}).",
        "ja": "既に他のimgdbプロセスが同じssd_root({ssd_root})に対して実行中です。",
    },

    # --- vectorindex/migrate.py ---
    "migrate_no_index": {
        "en": "There is no index to migrate (run scan first)",
        "ja": "移行対象のインデックスがありません(先にscanを実行してください)",
    },
    "migrate_unsupported_target": {
        "en": "Unsupported migration target: {to_type}",
        "ja": "未対応の移行先です: {to_type}",
    },
    "migrate_count_mismatch": {
        "en": "Post-migration count does not match (before: {old}, after: {new})."
              " The old index was not modified.",
        "ja": "移行後の件数が一致しません(移行前: {old}, 移行後: {new})。"
              "旧インデックスは変更していません。",
    },

    # --- db/metadata.py ---
    "drive_label_already_used": {
        "en": 'Label "{label}" is already used by drive ID {drive_id}',
        "ja": "ラベル「{label}」は既にドライブID {drive_id} で使われています",
    },

    # --- config.py ---
    "config_path_undetermined": {
        "en": "Cannot determine the location of config.yaml. Specify --config, set the"
              " IMGDB_CONFIG environment variable, or run from the directory containing config.yaml.",
        "ja": "config.yamlの場所が決定できません。--configを指定するか、IMGDB_CONFIG環境変数を"
              "設定するか、config.yamlのあるディレクトリで実行してください。",
    },
    "config_missing_required": {
        "en": "config.yaml is missing the required item '{path}'",
        "ja": "config.yamlに必須項目 '{path}' がありません",
    },
    "config_yaml_not_found": {
        "en": "config.yaml not found: {path}",
        "ja": "config.yamlが見つかりません: {path}",
    },
    "config_ssd_root_missing": {
        "en": "paths.ssd_root does not exist: {path}. Create the folder and try again.",
        "ja": "paths.ssd_root が存在しません: {path}。フォルダを作成してから再実行してください。",
    },
    "config_clip_device_invalid": {
        "en": "model.clip.device must be 'cuda' or 'cpu': {device}",
        "ja": "model.clip.device は 'cuda' か 'cpu' である必要があります: {device}",
    },
    "config_vlm_device_invalid": {
        "en": "model.vlm.device must be 'cuda' or 'cpu': {device}",
        "ja": "model.vlm.device は 'cuda' か 'cpu' である必要があります: {device}",
    },
    "config_vlm_quantization_invalid": {
        "en": "model.vlm.quantization must be 'none', 'int8' or 'int4': {quantization}",
        "ja": "model.vlm.quantization は 'none'・'int8'・'int4' のいずれかである"
              "必要があります: {quantization}",
    },
    "config_thumbnail_format_invalid": {
        "en": "thumbnail.format currently only supports 'jpeg': {format}",
        "ja": "thumbnail.format は現在 'jpeg' のみ対応しています: {format}",
    },
    "config_thresholds_order": {
        "en": "vector_index.thresholds.flat_max_vectors must be smaller than hnsw_max_vectors",
        "ja": "vector_index.thresholds.flat_max_vectors は hnsw_max_vectors より小さい必要があります",
    },
    "config_migrate_chunk_size_invalid": {
        "en": "vector_index.migrate_chunk_size must be a positive integer",
        "ja": "vector_index.migrate_chunk_size は正の整数である必要があります",
    },
    "config_growth_ratio_invalid": {
        "en": "vector_index.checkpoint.growth_ratio must be greater than 0 and at most 1",
        "ja": "vector_index.checkpoint.growth_ratio は0より大きく1以下である必要があります",
    },
    "config_retention_days_invalid": {
        "en": "lifecycle.missing_retention_days must be a positive integer",
        "ja": "lifecycle.missing_retention_days は正の整数である必要があります",
    },
    "config_queue_size_invalid": {
        "en": "pipeline.queue_sizes.{qname} must be a positive integer",
        "ja": "pipeline.queue_sizes.{qname} は正の整数である必要があります",
    },
    "gpu_not_available": {
        "en": "device='cuda' is specified, but CUDA is not available. Check with"
              ' \'python -c "import torch; print(torch.cuda.is_available())"\'.',
        "ja": "device='cuda' が指定されていますが、CUDAが利用できません。"
              "'python -c \"import torch; print(torch.cuda.is_available())\"' で確認してください。",
    },
    "cpu_device_warning": {
        "en": "model.clip.device='cpu' is specified. Processing will be significantly"
              " slower without a GPU.",
        "ja": "model.clip.device='cpu' が指定されています。GPUを使わないため処理が著しく遅くなります。",
    },
    "clip_model_invalid": {
        "en": "Invalid model.clip.name/pretrained combination: {name!r}, {pretrained!r}."
              " Specify a combination listed in open_clip.list_pretrained().",
        "ja": "model.clip.name/pretrained の組み合わせが無効です: {name!r}, {pretrained!r}。"
              "open_clip.list_pretrained() に含まれる組み合わせを指定してください。",
    },
    "config_sharing_mode_invalid": {
        "en": "sharing.mode must be 'owner', 'readonly' or 'collaborative': {mode}",
        "ja": "sharing.mode は 'owner'・'readonly'・'collaborative' のいずれかである"
              "必要があります: {mode}",
    },
    "config_sharing_recheck_delay_invalid": {
        "en": "sharing.publish_recheck_delay_seconds must be greater than 0",
        "ja": "sharing.publish_recheck_delay_seconds は0より大きい必要があります",
    },
    "config_sharing_collaborative_missing_dest": {
        "en": "sharing.mode is 'collaborative', but sharing.shared_dest is not set",
        "ja": "sharing.mode が 'collaborative' ですが、sharing.shared_dest が"
              "設定されていません",
    },
    "config_sharing_collaborative_not_migrated": {
        "en": "sharing.mode is 'collaborative', but this DB has not been migrated to global"
              " IDs yet. Run 'imgdb maintenance migrate-ids' first.",
        "ja": "sharing.mode が 'collaborative' ですが、このDBはまだグローバルIDへ"
              "移行されていません。先に 'imgdb maintenance migrate-ids' を実行してください。",
    },

    # --- ops/share.py ---
    "share_not_checked_out": {
        "en": "This profile has not been checked out for sharing yet (run 'imgdb share"
              " checkout' first).",
        "ja": "このプロファイルはまだ共有のためのチェックアウトを行っていません"
              "(先に 'imgdb share checkout' を実行してください)。",
    },
    "share_checkout_requires_migration": {
        "en": "This DB has not been migrated to global IDs yet. Run"
              " 'imgdb maintenance migrate-ids' first.",
        "ja": "このDBはまだグローバルIDへ移行されていません。"
              "先に 'imgdb maintenance migrate-ids' を実行してください。",
    },

    # --- ops/idmigrate.py ---
    "migrate_ids_row_count_mismatch": {
        "en": "Row count mismatch after migration (drives: {old_drives}->{new_drives},"
              " files: {old_files}->{new_files}). The original DB was not modified.",
        "ja": "移行後の件数が一致しません(ドライブ: {old_drives}->{new_drives}、"
              "ファイル: {old_files}->{new_files})。元のDBは変更していません。",
    },
    "migrate_ids_vector_count_mismatch": {
        "en": "Vector count mismatch after id remap (before: {old}, after: {new})."
              " The original index was not modified.",
        "ja": "ID付け替え後のベクトル件数が一致しません(移行前: {old}, 移行後: {new})。"
              "元のインデックスは変更していません。",
    },

    # --- ui/html_export.py ---
    "query_id_not_found": {
        "en": "query_id not found: {query_id}",
        "ja": "query_id が見つかりません: {query_id}",
    },

    # --- imgdb_gui/app.py ---
    "gui_see_log_for_details": {
        "en": "See the log for details: {log_path}",
        "ja": "詳細はログを参照してください: {log_path}",
    },
    "gui_crash_log_write_failed": {
        "en": "Also failed to write the crash log.",
        "ja": "詳細のログ書き出しにも失敗しました。",
    },
    "gui_unexpected_error": {
        "en": "imgdb-gui encountered an unexpected error and exited.\n{detail}",
        "ja": "imgdb-guiで予期しないエラーが発生し、終了しました。\n{detail}",
    },
    "gui_server_start_failed": {
        "en": "Failed to start the local server (port={port}).\n"
              "Another application may be using that port.",
        "ja": "ローカルサーバーの起動に失敗しました(port={port})。\n"
              "他のアプリがそのポートを使っている可能性があります。",
    },

    # --- imgdb_gui/server.py ---
    "gui_setup_incomplete": {
        "en": "Setup is not complete",
        "ja": "設定が未完了です",
    },
    "gui_job_not_found": {
        "en": "Job not found or already finished",
        "ja": "ジョブが見つからないか既に終了しています",
    },
    "gui_file_not_found": {
        "en": "File not found",
        "ja": "ファイルが見つかりません",
    },
    "gui_target_drive_default": {
        "en": "the target drive",
        "ja": "対象のドライブ",
    },
    "gui_connect_drive": {
        "en": 'Please connect "{label}"',
        "ja": "「{label}」を接続してください",
    },
    "gui_file_not_found_path": {
        "en": "File not found: {path}",
        "ja": "ファイルが見つかりません: {path}",
    },
    "gui_open_failed": {
        "en": "Could not open: {error}",
        "ja": "開けませんでした: {error}",
    },
    "gui_profile_default_name": {
        "en": "Default",
        "ja": "既定",
    },
    "gui_profile_not_found": {
        "en": "Profile not found",
        "ja": "プロファイルが見つかりません",
    },
    "gui_profile_name_duplicate": {
        "en": "A profile with this name already exists",
        "ja": "同じ名前のプロファイルが既に存在します",
    },
    "gui_profile_cannot_delete_active": {
        "en": "Switch to another profile before deleting the active one",
        "ja": "削除する前に別のプロファイルへ切り替えてください",
    },
    "gui_profile_cannot_delete_last": {
        "en": "At least one profile must remain",
        "ja": "プロファイルは最低1件残す必要があります",
    },
    "gui_profile_config_not_found": {
        "en": "config.yaml was not found at the given path",
        "ja": "指定されたパスにconfig.yamlが見つかりません",
    },
    "gui_share_dest_required": {
        "en": "A shared destination folder is required",
        "ja": "共有先フォルダを指定してください",
    },
    "gui_profile_switch_job_running": {
        "en": "Please wait for the running job to finish before switching profiles",
        "ja": "実行中の処理が完了してから切り替えてください",
    },
    "gui_model_name_required": {
        "en": "Select a model first",
        "ja": "モデルを選択してください",
    },
}


def t(key: str, **kwargs) -> str:
    entry = _MESSAGES[key]
    template = entry.get(_LANG) or entry["en"]
    return template.format(**kwargs) if kwargs else template
