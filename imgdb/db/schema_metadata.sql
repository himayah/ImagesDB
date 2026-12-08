-- metadata.db (詳細設計書 3章の確定DDL)
PRAGMA journal_mode = WAL;

CREATE TABLE IF NOT EXISTS drives (
    drive_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    volume_guid     TEXT NOT NULL,
    subpath         TEXT NOT NULL DEFAULT '',
    volume_serial   TEXT,
    label           TEXT,
    capacity_bytes  INTEGER,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT,
    notes           TEXT,
    UNIQUE(volume_guid, subpath)
);

CREATE TABLE IF NOT EXISTS files (
    file_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id         INTEGER NOT NULL REFERENCES drives(drive_id),
    rel_path         TEXT NOT NULL,
    file_name        TEXT NOT NULL,
    ext              TEXT,
    size_bytes       INTEGER NOT NULL,
    mtime_utc        TEXT NOT NULL,
    content_hash     TEXT NOT NULL,
    canonical_file_id INTEGER REFERENCES files(file_id),
    phash            TEXT,
    width            INTEGER,
    height           INTEGER,
    exif_taken_at    TEXT,
    exif_camera      TEXT,
    exif_json        TEXT,
    status           TEXT NOT NULL DEFAULT 'active',
    missing_since    TEXT,
    vector_synced    INTEGER NOT NULL DEFAULT 0,
    caption_ja           TEXT,
    caption_model        TEXT,
    caption_generated_at TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX IF NOT EXISTS idx_files_content_hash  ON files(content_hash);
CREATE INDEX IF NOT EXISTS idx_files_canonical     ON files(canonical_file_id);
CREATE INDEX IF NOT EXISTS idx_files_mtime         ON files(mtime_utc);
CREATE INDEX IF NOT EXISTS idx_files_exif_taken    ON files(exif_taken_at);
CREATE INDEX IF NOT EXISTS idx_files_status        ON files(status);
CREATE INDEX IF NOT EXISTS idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;

CREATE VIRTUAL TABLE IF NOT EXISTS files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');

CREATE TRIGGER IF NOT EXISTS files_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, file_name, rel_path)
    VALUES (new.file_id, new.file_name, new.rel_path);
END;
CREATE TRIGGER IF NOT EXISTS files_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
    VALUES ('delete', old.file_id, old.file_name, old.rel_path);
END;
CREATE TRIGGER IF NOT EXISTS files_au AFTER UPDATE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
    VALUES ('delete', old.file_id, old.file_name, old.rel_path);
    INSERT INTO files_fts(rowid, file_name, rel_path)
    VALUES (new.file_id, new.file_name, new.rel_path);
END;

-- VLMが生成した日本語説明文の全文検索用(Phase6)。files_ftsの既定unicode61
-- トークナイザは日本語の分かち書きができないため、CJK向けにビルトインの
-- trigramトークナイザを使う(MeCab等の追加依存は不要)。
CREATE VIRTUAL TABLE IF NOT EXISTS files_caption_fts USING fts5(caption_ja,
    content='files', content_rowid='file_id', tokenize='trigram');

CREATE TRIGGER IF NOT EXISTS files_caption_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_caption_fts(rowid, caption_ja)
    VALUES (new.file_id, new.caption_ja);
END;
CREATE TRIGGER IF NOT EXISTS files_caption_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_caption_fts(files_caption_fts, rowid, caption_ja)
    VALUES ('delete', old.file_id, old.caption_ja);
END;
CREATE TRIGGER IF NOT EXISTS files_caption_au AFTER UPDATE ON files BEGIN
    INSERT INTO files_caption_fts(files_caption_fts, rowid, caption_ja)
    VALUES ('delete', old.file_id, old.caption_ja);
    INSERT INTO files_caption_fts(rowid, caption_ja)
    VALUES (new.file_id, new.caption_ja);
END;

CREATE TABLE IF NOT EXISTS scan_sessions (
    session_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id      INTEGER REFERENCES drives(drive_id),
    scan_type     TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'running',
    files_total   INTEGER,
    files_seen    INTEGER DEFAULT 0,
    files_added   INTEGER DEFAULT 0,
    files_updated INTEGER DEFAULT 0,
    files_skipped INTEGER DEFAULT 0,
    last_rel_path TEXT,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS vector_index_state (
    index_name             TEXT PRIMARY KEY,
    index_type             TEXT NOT NULL,
    vector_count            INTEGER NOT NULL DEFAULT 0,
    dim                    INTEGER NOT NULL,
    last_synced_vector_id  INTEGER NOT NULL DEFAULT 0,
    index_file_path        TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

-- 基本設計書21章・詳細設計書8.1/8.2/8.7章(Phase5、マルチプロファイル共有、計画)
CREATE TABLE IF NOT EXISTS schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- 1行限り(常にDELETE全行→INSERTで更新する)。collaborativeモードのチェックアウト/
-- 公開状態(詳細設計書8.1章)。
CREATE TABLE IF NOT EXISTS sync_state (
    shared_dest  TEXT,
    base_seq     INTEGER NOT NULL DEFAULT 0,
    publisher_id TEXT
);

-- チェックアウト/公開成功時点のfiles/drivesの軽量な基準(詳細設計書8.1章・21.4章)。
-- 1世代のみ保持(常にDELETE全行→INSERTで置き換える)。
CREATE TABLE IF NOT EXISTS checkout_baseline_files (
    file_id           INTEGER PRIMARY KEY,
    content_hash      TEXT NOT NULL,
    status            TEXT NOT NULL,
    canonical_file_id INTEGER
);

CREATE TABLE IF NOT EXISTS checkout_baseline_drives (
    drive_id    INTEGER PRIMARY KEY,
    volume_guid TEXT NOT NULL,
    subpath     TEXT NOT NULL
);
