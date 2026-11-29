-- thumbnails.db (詳細設計書 3章の確定DDL)
PRAGMA journal_mode = WAL;
PRAGMA auto_vacuum = INCREMENTAL;

CREATE TABLE IF NOT EXISTS thumbnails (
    content_hash TEXT PRIMARY KEY,
    format       TEXT NOT NULL DEFAULT 'jpeg',
    long_edge    INTEGER NOT NULL DEFAULT 256,
    data         BLOB NOT NULL
);
