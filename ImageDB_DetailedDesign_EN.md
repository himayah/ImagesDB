# External HDD Image Management / Similarity Search System — Detailed Design Document (Rev.26)

[Japanese version](./ImageDB_DetailedDesign.md)

Detailed design document based on the specification finalized in the Basic Design Document ([ImageDB_BasicDesign_EN.md](./ImageDB_BasicDesign_EN.md), Rev.10). Phase 1 (the imgdb package, the CLI itself) and imgdb_gui (the GUI wrapper) are both implemented and at the stage where a trial run can begin. Phase 5 (multi-profile management and multi-person sharing, ch. 8.7 and others) is implemented on both the imgdb package side and the imgdb_gui side (profile-management/sharing UI). Past deliberation history and the background of each decision are in the "Change Log" at the end of this document.

---

## 1. Purpose and Scope

The target is Phase 1 as defined in chapter 16 of Basic Design Rev.2 (single drive, Flat index, CLI, acceptance testing on the current dataset). Detailed design for Phase 2 and beyond (multiple drives, HNSW/IVF-PQ migration) will be supplemented once Phase 1 is under way, at whatever timing becomes necessary.

## 2. Terminology and Naming Conventions

- **Canonical row**: among a group of files sharing the same content_hash, the representative row that holds the actual thumbnail, pHash, and embedding (see chapter 5)
- **Orphaned record**: a record that exists in only one of metadata.db or thumbnails.db (see chapter 6)
- Naming conventions: table/column names use snake_case, Python module/function names also follow PEP 8 snake_case, and class names use PascalCase

## 3. Finalized DDL

```mermaid
erDiagram
    DRIVES ||--o{ FILES : "drive_id"
    FILES ||--o{ FILES : "canonical_file_id (self-reference)"
    FILES {
        int file_id PK
        int drive_id FK
        string rel_path
        string content_hash
        int canonical_file_id "NULL = this row is canonical"
        string status "active/missing/deleted"
        string missing_since
        int vector_synced
    }
```

```sql
CREATE TABLE files (
    file_id          INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id         INTEGER NOT NULL REFERENCES drives(drive_id),
    rel_path         TEXT NOT NULL,
    file_name        TEXT NOT NULL,
    ext              TEXT,
    size_bytes       INTEGER NOT NULL,
    mtime_utc        TEXT NOT NULL,
    content_hash     TEXT NOT NULL,          -- BLAKE3. Also used as the natural key for thumbnails.db
    canonical_file_id INTEGER REFERENCES files(file_id),  -- NULL = this row is canonical
    phash            TEXT,                   -- only canonical rows have a value
    width            INTEGER,
    height           INTEGER,
    exif_taken_at    TEXT,
    exif_camera      TEXT,
    exif_json        TEXT,
    status           TEXT NOT NULL DEFAULT 'active', -- active/missing/deleted
    missing_since    TEXT,                   -- cleared back to NULL when status returns to 'active' (ch. 4.1)
    vector_synced    INTEGER NOT NULL DEFAULT 0,  -- only meaningful for canonical rows
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX idx_files_content_hash  ON files(content_hash);
CREATE INDEX idx_files_canonical     ON files(canonical_file_id);
CREATE INDEX idx_files_status        ON files(status);
-- Most rows have missing_since = NULL, so this is a partial index
-- (avoids needlessly bloating the index)
CREATE INDEX idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;

CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');

-- Because files_fts uses the external-content method, triggers that manually
-- propagate changes from the files side are mandatory (without them the
-- search index never gets updated)
CREATE TRIGGER files_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_fts(rowid, file_name, rel_path)
    VALUES (new.file_id, new.file_name, new.rel_path);
END;
CREATE TRIGGER files_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
    VALUES ('delete', old.file_id, old.file_name, old.rel_path);
END;
CREATE TRIGGER files_au AFTER UPDATE ON files BEGIN
    INSERT INTO files_fts(files_fts, rowid, file_name, rel_path)
    VALUES ('delete', old.file_id, old.file_name, old.rel_path);
    INSERT INTO files_fts(rowid, file_name, rel_path)
    VALUES (new.file_id, new.file_name, new.rel_path);
END;
```

```sql
CREATE TABLE drives (
    drive_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    volume_guid      TEXT NOT NULL,
    subpath          TEXT NOT NULL DEFAULT '',  -- '' = entire drive, otherwise a root-relative path ('/'-normalized)
    volume_serial    TEXT,                      -- volume serial number (supplementary identifying info)
    label            TEXT,                      -- display name only; never used for internal lookups (drive_id is used instead)
    capacity_bytes   INTEGER,
    first_seen_at    TEXT NOT NULL,
    last_seen_at     TEXT,
    notes            TEXT,
    UNIQUE(volume_guid, subpath)
);

CREATE TABLE scan_sessions (
    session_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id         INTEGER NOT NULL REFERENCES drives(drive_id),
    scan_type        TEXT NOT NULL,             -- 'full', etc.
    status           TEXT NOT NULL DEFAULT 'running',  -- running/completed/aborted/failed
    files_total      INTEGER,                   -- NULL = counting not yet finished (ch. 10.2)
    files_seen       INTEGER NOT NULL DEFAULT 0,
    files_added      INTEGER NOT NULL DEFAULT 0,
    files_updated    INTEGER NOT NULL DEFAULT 0,
    files_skipped    INTEGER NOT NULL DEFAULT 0,
    last_rel_path    TEXT,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    error_message    TEXT
);
```

```sql
-- thumbnails.db
-- Keyed by content_hash: because file_id is only issued after an INSERT into
-- metadata.db, honoring the write order in chapter 6 (thumbnails.db -> metadata.db)
-- requires keying on the content_hash that is already known at the
-- FeatureWorker stage. Writing with INSERT OR IGNORE also makes duplicate
-- writes on retry naturally idempotent.
CREATE TABLE thumbnails (
    content_hash TEXT PRIMARY KEY,
    format       TEXT NOT NULL DEFAULT 'jpeg',
    long_edge    INTEGER NOT NULL DEFAULT 256,
    data         BLOB NOT NULL
);
```

> To fetch the thumbnail of a duplicate row (one whose canonical_file_id is non-NULL), it is enough to look up thumbnails.db by **the row's own content_hash** (a duplicate shares the same content_hash, so there's no need to resolve canonical_file_id). The faiss vector ID still uses `canonical_file_id` (vectors require an integer ID).

## 4. State Transition Design

### 4.1 files.status Lifecycle

```mermaid
stateDiagram-v2
    [*] --> active: newly detected
    active --> missing: not found during a scan (missing_since is recorded as the current time)
    missing --> active: re-detected (missing_since is cleared to NULL)
    missing --> deleted: past 90 days + manual confirmation (ch. 7: canonical handoff performed beforehand)
    deleted --> [*]: the row is kept as a soft delete
```

> Whenever a row returns from missing to active, `missing_since` must always be cleared to NULL. If it isn't, an old timestamp from a previous missing period would linger, causing the 90-day threshold to be evaluated at the wrong time the next time the row goes missing.

### 4.2 scan_sessions.status Lifecycle

```mermaid
stateDiagram-v2
    [*] --> running
    running --> completed: finished normally
    running --> aborted: KeyboardInterrupt, etc. (the Writer's buffer is flushed)
    running --> failed: a fatal exception (recorded in error_message)
    completed --> [*]
    aborted --> [*]
    failed --> [*]
```

None of these have a transition out of a terminal state (re-running starts a new session_id).

## 5. Duplicate File Handling Policy (Finalized)

When files with the same content_hash exist at multiple drives/paths, one row is still kept in the files table per physical location (drive_id + rel_path); that doesn't change. However, **the thumbnail, pHash, and CLIP embedding are generated only for the row registered first (the canonical row); any row found to be a duplicate afterward registers metadata only and skips the computation**. There are two reasons: (1) repeating the same processing for identical image content is pure waste (it costs GPU time and disk space), and (2) when a cross-drive duplicate is found during an incremental scan, everything past the HDD read (decoding onward) can be skipped, shortening processing time.

```mermaid
flowchart TD
    A["New file detected<br/>(content_hash already computed)"] --> B{"Does an existing row<br/>share the same content_hash?"}
    B -- No --> C["Register as a canonical row<br/>(canonical_file_id = NULL)"]
    C --> D["Hand off to FeatureWorker<br/>(compute thumbnail/phash/embedding)"]
    B -- Yes --> E["Register as a duplicate row,<br/>canonical_file_id = existing canonical"]
    E --> F["Skip feature computation<br/>(save metadata only)"]
```

```python
def on_new_file(stat, content_hash):
    existing = db.find_by_content_hash(content_hash)
    if existing:
        canonical = existing[0].canonical_file_id or existing[0].file_id
        # Skip thumbnail/phash/embedding computation, register the metadata row only
        db.insert_file(stat, content_hash, canonical_file_id=canonical,
                        status='active', skip_feature_extraction=True)
    else:
        # Normal full processing (register as a canonical row, hand off to FeatureWorker)
        db.insert_file(stat, content_hash, canonical_file_id=None)
        enqueue_for_feature_extraction(stat)
```

When displaying search results, all physical paths corresponding to a canonical_file_id are retrieved with `SELECT rel_path, drive_id FROM files WHERE canonical_file_id = ? OR file_id = ?` and presented as information such as "this file exists in 3 duplicate locations."

When a canonical row is to become deleted under the lifecycle in chapter 7, and other active duplicate rows still remain, the canonical status must be handed off first. See chapter 7 for the specific procedure.

## 6. metadata.db / thumbnails.db Consistency Policy (Finalized)

Strict ACID transactions spanning the two SQLite files (combining them into a single transaction via ATTACH DATABASE) are not adopted, since that would undermine the purpose of keeping the files separate (splitting backup units, Basic Design ch. 14). Instead, the combination of a **fixed write order** and a **startup consistency check** provides consistency that is sufficient in practice.

```mermaid
sequenceDiagram
    participant W as Writer
    participant T as thumbnails.db
    participant M as metadata.db
    participant F as faiss index
    W->>T: ① INSERT OR IGNORE thumbnail (keyed by content_hash)
    T-->>W: commit OK
    Note over W,T: content_hash is already fixed beforehand,<br/>so this can be written even before file_id is issued
    W->>M: ② INSERT/UPDATE the files row (file_id/canonical_file_id become fixed)
    M-->>W: commit OK
    W->>F: ③ add_with_ids(canonical_file_id, vector) + append to the WAL
    Note over W,M: a failure/interruption at ② just leaves an orphaned thumbnail (low impact)
```

- ① `INSERT OR IGNORE` into thumbnails.db (keyed by content_hash, idempotent; safe even if the same content_hash arrives again on retry)
- ② Commit the files row to metadata.db (this is where file_id/canonical_file_id become fixed)
- ③ Only for canonical rows (rows with skip_feature_extraction=False), `add_with_ids(canonical_file_id, vector)` into faiss and append to `vectors.wal`

With this ordering, a failure/interruption at ② or ③ just leaves an "orphaned thumbnail" (present in thumbnails.db but with no corresponding row in metadata.db), which has low impact. The opposite order (metadata first) would instead produce "exists in metadata but has no thumbnail," which is worse because it shows up as a missing image in search results — so the order was chosen to fail on the safer side.

### Startup Consistency Check (imgdb maintenance check-consistency)

- Orphaned thumbnail detection: list content_hashes in thumbnails.db that have no corresponding row in metadata.db.files
- Orphaned metadata detection: list rows where files.vector_synced = 1 but there is no corresponding record in thumbnails.db
- Detection results are logged only (no automatic deletion or auto-repair). Deletion only happens when `imgdb maintenance gc-thumbnails` is explicitly run

## 7. Lifecycle from status='missing' to Permanent Deletion (Finalized)

- An active row that a scan fails to detect transitions to missing, recording the current time in missing_since
- If a missing file is detected again, it automatically returns to active and missing_since is cleared to NULL (ch. 4.1). The default retention period is **90 days**, changeable via `lifecycle.missing_retention_days` in `config.yaml` (see ch. 8.1)
- Rows past the retention period are listed when `imgdb maintenance review-missing` is run (no automatic deletion, since swapping drives, etc. can produce false positives)
- Only rows the user has explicitly confirmed from that list transition to deleted. There is no interactive y/n confirmation prompt; the transition happens only when `imgdb maintenance confirm-delete` is explicitly run (ch. 10). This keeps the behavior identical whether run from an interactive shell or unattended from Task Scheduler, etc.

### Canonical Handoff Before Deletion

Before setting a canonical row (a row where canonical_file_id is NULL) to deleted, **it must always be confirmed whether any other active row sharing the same content_hash remains**. Skipping this would cause a duplicate file that still exists to lose its thumbnail and embedding.

```mermaid
flowchart TD
    A["Request to set a canonical row to deleted"] --> B{"Is there another active row<br/>with the same content_hash?"}
    B -- No --> C["Physically delete the thumbnail<br/>(thumbnails.db) and the embedding<br/>(faiss remove_ids)"]
    B -- Yes --> D["Promote the oldest active row<br/>to the new canonical<br/>(set its canonical_file_id to NULL)"]
    D --> E["Update the canonical_file_id of the<br/>other duplicate rows to point to<br/>the new canonical's file_id"]
    E --> F["Only the old canonical row transitions<br/>to deleted (thumbnail/embedding are NOT deleted)"]
    C --> G["The old canonical row transitions to deleted"]
```

```python
def delete_file(file_id, pending_removals=None):
    row = db.get_file(file_id)
    canonical_id = row.canonical_file_id or row.file_id
    if row.file_id == canonical_id:
        # This row is canonical -> check whether any other active duplicate remains
        siblings = db.find_active_duplicates(canonical_file_id=canonical_id,
                                               exclude_file_id=file_id)
        if siblings:
            new_canonical = min(siblings, key=lambda r: r.created_at)
            db.promote_canonical(new_canonical.file_id)  # MetadataDB interface from ch. 8.2
            # The assets (thumbnail/embedding) are preserved, so they are not deleted
        else:
            thumb_db.delete(row.content_hash)
            # If pending_removals was passed in, just append to it and let the
            # caller batch-call index.remove() all at once (the chunked
            # processing for drives delete/maintenance confirm-delete in
            # ch. 10.1, see ch. 8.7)
            if pending_removals is not None:
                pending_removals.append(canonical_id)
            else:
                vector_index.remove(np.array([canonical_id]))
    db.set_status(file_id, 'deleted')
```

This function **can safely be re-run even on a row that is already status='deleted'**: once canonical has already been promoted, `canonical_file_id` already points to the promoted row, so running the same file through this function again never re-enters the canonical branch — `set_status('deleted')` is simply repeated harmlessly. This means any operation that uses this function (individual deletion in this chapter, or `drives delete`/`maintenance confirm-delete` in ch. 10.1) can safely finish just by re-running the same operation, even if it was interrupted partway through.

The files row itself is never deleted (it is kept as a soft delete). Reason: if a file with the same content_hash is found again in the future, the existence of the deleted row preserves the information that "this image has been seen before." On the other hand, `drives delete` (ch. 10.1), which removes the drive/folder registration itself, physically deletes the corresponding rows in `files`/`scan_sessions`/`drives` (to literally satisfy the request to "remove the registration" — this is handled differently from the soft-delete of an individual file).

## 8. Per-Module Interface Definitions

The following are the interface definitions (roughly types and docstrings) that serve as the starting point for the Phase 1 implementation. Implementation details (how classes are split up, how internal state is held, etc.) are outside the scope of this document and may reasonably change during implementation.

### 8.1 config.py

```python
def resolve_config_path(explicit: Path | None) -> Path:
    """Determines the location of config.yaml in the following priority order (ch. 10.0.1):
    1. explicit (when given via --config)
    2. the IMGDB_CONFIG environment variable
    3. .\\config.yaml in the current directory
    If none apply, raises ConfigError (exit code 2)."""

def load_config(path: Path) -> AppConfig:
    """Loads config.yaml and sets HF_HOME/TORCH_HOME.
    Must be called before importing torch/open_clip (Basic Design ch. 7).
    Raises ConfigError on a validation error.
    The validity of model.clip.name/pretrained (checked against
    open_clip.list_pretrained()) is NOT validated here. This is so as not to
    break the deferred-import design that avoids forcing an open_clip/torch
    import on every command that doesn't use CLIP (drives/maintenance/backup/
    index status/status, etc.) (see the GpuNotAvailableError note at the end
    of this chapter, and ch. 9); that check instead happens in
    load_clip_model() (an intentional design choice — see Change Log Rev.16
    for the background)."""

def load_clip_model(cfg: ClipConfig):
    """A shared helper called right before actually loading the CLIP model.
    If cfg.device == "cuda" and torch.cuda.is_available() is False, raises
    GpuNotAvailableError, failing immediately without attempting to load the
    model (ch. 9). If cfg.device == "cpu" is explicitly set, it only logs a
    slowdown warning and continues (opt-in).
    Right after actually importing open_clip (before loading the model), the
    combination of cfg.name/cfg.pretrained is checked against
    open_clip.list_pretrained(). If it doesn't match, raises ConfigError,
    preventing a failure buried in an obscure open_clip-internal exception.
    This function is called both from load_and_warmup in
    pipeline/embedding.py and from query-embedding generation in
    search/vector_search.py, centralizing the check in one place.
    Commands that don't use CLIP (drives/maintenance/backup/index status/
    status, etc.) never call this function, so they are never affected by
    GPU availability or model-name validity.
    The default model's (ViT-B-32 / laion2b_s34b_b79k) text tokenizer is an
    English-centric BPE, so text in unsupported languages such as Japanese
    gets split into byte fragments with no meaning; text search (search text)
    is therefore meant to be used with English keywords (degraded search
    quality for Japanese is a known constraint of the design, not a bug — see
    Change Log Rev.17 for the background)."""

def load_and_warmup(cfg: ClipConfig) -> tuple:
    """Loads the model via load_clip_model(cfg), then warms it up with
    cfg.warmup_batches rounds of dummy inference (zero tensors) (Basic Design
    ch. 18). Returns (model, preprocess, tokenizer, dim). dim is the embedding
    dimensionality read off the warmup inference's output, so the caller
    (scan/runner.py) never needs a separate inference pass just to learn it."""

def write_config(path: Path, cfg: AppConfig) -> None:
    """Atomically writes out the contents of AppConfig to config.yaml via a
    tmp file + os.replace (the same approach used for saving the faiss
    snapshot in ch. 8.5 and the lock file in ch. 8.7, so that a forced
    termination mid-write never leaves a half-written YAML behind). Both the
    GUI's settings screen (GUI Wrapper Design ch. 9, called from its save
    button) and ops/relocate.py (ch. 8.7, called when switching ssd_root at
    the end of a migration) use this function (consolidating the write path
    into one place)."""

@dataclass
class LifecycleConfig:
    missing_retention_days: int = 90   # ch. 7

@dataclass
class VectorIndexCheckpointConfig:
    every_n_vectors: int = 5000   # lower bound on the vector count between checkpoints (index persistence)
    every_seconds: float = 300.0  # time-based checkpoint trigger
    growth_ratio: float = 0.02    # scales the threshold with the current vector count (see below)

@dataclass
class SharingConfig:
    mode: Literal["owner", "readonly", "collaborative"] = "owner"   # Basic Design ch. 21
    shared_dest: str | None = None   # shared destination path when mode == "collaborative" (ch. 21.4)
    publish_recheck_delay_seconds: float = 10.0   # wait before the post-publish re-check
                                                   # (residual cloud-sync conflict, ch. 21.4 item 3)

@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig          # name, pretrained, device, batch_size, max_wait_ms, warmup_batches
    vector_index: VectorIndexConfig  # backend, flat_max_vectors, hnsw_max_vectors,
                                     # migrate_chunk_size, checkpoint: VectorIndexCheckpointConfig
    pipeline: PipelineConfig  # reader_threads, feature_backend, feature_workers, queue_sizes
    hashing: HashingConfig    # content_hash_algo='blake3', phash_hash_size
    lifecycle: LifecycleConfig
    sharing: SharingConfig    # mode='owner'|'readonly'|'collaborative' (Basic Design ch. 21)
    # Registered drives are not kept in config.yaml; they are managed in
    # metadata.db's drives table (Basic Design ch. 10). AppConfig has no
    # drives field.
```

**Checkpoint frequency (`vector_index.checkpoint`)**: rather than using `every_n_vectors` as a fixed threshold for how often index writes are persisted, the threshold is `max(every_n_vectors, current vector count × growth_ratio)`. As the index grows, the amount of data written per persistence (re-serializing the entire index) also grows, so a fixed count-based interval would make cumulative write I/O scale with the square of the index size. By scaling the threshold proportionally to the current count, cumulative I/O is kept linear with respect to index size. For small indexes, `every_n_vectors` acts as a floor, so the redo range on a crash never becomes excessively large.

**Read-only profile (`sharing.mode == "readonly"`, Basic Design ch. 21)**: when `mode == "readonly"`, `load_config()` points `HF_HOME`/`TORCH_HOME` not at `cfg.models_dir` (= `ssd_root/models`) but at a fixed, local-only directory (`~/.imgdb/shared_cache/{huggingface,torch}`), and creates/writes nothing under `ssd_root` at all. Reason: `ssd_root` is expected to point at a shared drive or a cloud-storage sync folder in this mode, and writing each viewer's CLIP model cache (hundreds of MB or more) into the shared destination would consume shared storage, bloat what the cloud client has to sync, and risk write contention between multiple viewers. Since the model cache's contents are determined purely by model name/version and are safe to share across viewers, a single local-only directory is used for all read-only profiles rather than one per profile. If file-based logging is ever added (`logs_dir` is currently an unused property on ch. 8.1 and logging has no file output today), it should likewise be redirected to a local-only directory.

**Collaborative profile (`sharing.mode == "collaborative"`, Basic Design ch. 21)**: `ssd_root` itself stays local, on the user's own PC/external SSD, just as under `"owner"` (it does not point directly at the shared destination); the shared destination path is held separately in `sharing.shared_dest`. No model-cache redirection is performed (unlike `"readonly"`, this is a profile that runs ordinary local scanning/inference). A new single-row state table, `sync_state(shared_dest TEXT, base_seq INTEGER, publisher_id TEXT)`, is added to the local `metadata.db` to track the history version number most recently checked out/published against the shared destination; `imgdb share checkout`/`imgdb share publish` (ch. 8.7) read and write it. `publisher_id` is a random UUID generated at the profile's first checkout, used to identify the publisher in the publish history (ch. 21.4), and as the deterministic tie-break criterion in ch. 21.4 item 3.

In addition, two lightweight tables, `checkout_baseline_files(file_id, content_hash, status, canonical_file_id)` and `checkout_baseline_drives(drive_id, volume_guid, subpath)`, are added to hold the contents of `files`/`drives` as of the most recent successful checkout/publish (Basic Design ch. 21.4). The diff computation right before publishing (`check_and_merge` in ch. 8.7) is done by simply comparing these baseline tables against the current `files`/`drives`. thumbnails.db is not duplicated (these are lightweight tables holding only file_id, content_hash, and status columns; even at a scale of 10 million rows this stays on the order of a few hundred MB). Only one generation is kept, replaced on every successful checkout/publish — it is not accumulated as a history.

### 8.2 db/metadata.py

```python
# Basic Design ch. 21.3. Shared global-ID computation functions
# (called both by migrate_ids (ch. 8.7) and by register_drive/insert_file
# on an already-migrated DB, below).
def compute_drive_id(volume_guid: str, subpath: str, salt: int = 0) -> int:
    """Computes a deterministic hash from (volume_guid, subpath, salt) and
    fits it into the int64 range faiss requires (truncated to 64 bits).
    salt=0 by default; the caller only changes salt and recomputes on
    collision (below)."""

def compute_file_id(volume_guid: str, subpath: str, rel_path: str, salt: int = 0) -> int:
    """Computes a deterministic hash from (volume_guid, subpath, rel_path, salt).
    The collision probability is very small (on the order of one in several
    hundred thousand at a scale of several million to ten million rows,
    Basic Design ch. 21.5), but the caller (register_drive/insert_file/
    migrate_ids) checks for a collision against existing rows and only
    increments salt and recomputes on an actual collision (absent a
    collision, salt=0's result is always used, so the same input
    deterministically yields the same ID every time)."""

class MetadataDB:
    def register_drive(self, volume_guid: str, label: str, capacity_bytes: int,
                        subpath: str = "") -> int:
        """On a DB already migrated to global IDs (Basic Design ch. 21.3),
        drive_id is not left to AUTOINCREMENT; it is computed via
        compute_drive_id(volume_guid, subpath) before inserting. Only if the
        result collides with another existing (volume_guid, subpath) row
        does it change the salt and recompute (a local collision; the same
        safeguard as the migration tool, applied as a standing mechanism,
        Basic Design ch. 21.5). On an unmigrated DB (the default), AUTOINCREMENT
        is still used as before."""
    def resolve_drive_root(self, volume_guid: str, subpath: str) -> Path | None: ...
    def rename_drive(self, drive_id: int, new_label: str) -> None:
        """The caller (cli.py) is responsible for raising an error if the new
        label is already used by a different drive_id. No DB-level UNIQUE
        constraint is used."""
    def list_file_ids_by_drive(self, drive_id: int) -> list[int]: ...
    def purge_drive(self, drive_id: int) -> None:
        """Physically deletes the rows for the given drive_id from
        files/scan_sessions/drives. Assumes the caller has already processed
        the target files through _delete_file() (ch. 7) beforehand."""
    def find_by_content_hash(self, content_hash: str) -> list[FileRecord]: ...
    def find_active_duplicates(self, canonical_file_id: int,
                                exclude_file_id: int) -> list[FileRecord]:
        """Used for canonical handoff (ch. 7)."""
    def promote_canonical(self, new_canonical_file_id: int) -> None:
        """Sets new_canonical_file_id.canonical_file_id to NULL, and updates
        the canonical_file_id of the other rows in the same group to point to
        new_canonical_file_id."""
    def insert_file(self, drive_id: int, rel_path: str, stat: os.stat_result,
                     content_hash: str, canonical_file_id: int | None) -> int:
        """On a DB already migrated to global IDs, file_id is not left to
        AUTOINCREMENT; it is computed via compute_file_id(volume_guid, subpath,
        rel_path) before inserting (volume_guid/subpath are resolved from
        drive_id). As with register_drive, it only changes salt and
        recomputes on a collision with an existing row. On an unmigrated DB,
        AUTOINCREMENT is still used as before (Basic Design ch. 21.3, 21.5)."""
    def update_feature_result(self, file_id: int, phash: str, width: int,
                               height: int, exif: dict) -> None: ...
    def set_status(self, file_id: int, status: str) -> None:
        """When transitioning to status='active', clears missing_since to
        NULL. When transitioning to status='missing', overwrites
        missing_since with the current time (never leaves an old stale
        value)."""
    def sweep_missing(self, drive_id: int, root: Path) -> int:
        """For each row under the drive_id targeted by this scan that is
        currently active in the DB, directly checks
        (root / rel_path).exists() and transitions any that don't exist to
        missing. Returns the count. Does NOT use the approach of holding 'the
        set of paths walked during this scan' in memory and diffing against
        it (for a large drive, that set itself would run to hundreds of MB,
        and it is an indirect proxy that risks misjudging files skipped by an
        extension filter, etc. as missing). This direct, on-disk-existence
        approach uses no extra memory and is also semantically correct."""
    def start_scan_session(self, drive_id: int, scan_type: str) -> int: ...
    def update_scan_counters(self, session_id: int, **deltas: int) -> None: ...
    def finish_scan_session(self, session_id: int, status: str,
                             error_message: str | None = None) -> None: ...
```

### 8.3 scan/walker.py, diff.py, session.py

```python
class DiffResult(Enum):
    UNCHANGED = auto()   # size/mtime exactly match -> skip without reading from the HDD
    NEW = auto()
    TOUCHED = auto()     # only mtime changed, content_hash must be re-checked
    MODIFIED = auto()    # content_hash also changed, full reprocessing

def classify(existing: FileRecord | None,
             stat: os.stat_result) -> DiffResult: ...

def walk_drive(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """Returns rel_path ('/'-normalized) and stat. Does not follow symbolic
    links or junctions."""

def count_files_background(root: Path, stop: threading.Event) -> "Thread":
    """Launches a background thread that counts the target file count via
    walk_drive(root) and updates scan_sessions.files_total roughly once per
    second. Does not make the start of the scan proper wait for this (ch.
    10.2). Stops once `stop` is set (whether the scan itself was interrupted,
    completed, or failed)."""

def handle_diff(existing: FileRecord | None, stat: os.stat_result,
                 db: MetadataDB) -> DiffResult:
    """Makes the caller-side logic that reacts to classify()'s result
    explicit. Without this, a bug appears where 'a file that once went
    missing never returns to active even when it is detected again.'"""
    result = classify(existing, stat)
    if existing is not None and existing.status == 'missing' and \
       result != DiffResult.NEW:
        db.set_status(existing.file_id, 'active')  # missing_since is also auto-cleared
    return result
```

### 8.4 pipeline/* (queues.py, reader.py, features.py, embedding.py, writer.py)

```python
@dataclass
class RawItem:      path: Path; drive_id: int; rel_path: str; stat: os.stat_result

@dataclass
class FeatureItem:
    raw: RawItem; content_hash: str; thumbnail: bytes
    phash: str; width: int; height: int; exif: dict
    clip_input: torch.Tensor; skip_embedding: bool

@dataclass
class EmbeddedItem:
    """A lightweight structure that does NOT hold on to clip_input (roughly a
    600 KB tensor per image). The Writer never uses clip_input at all, so
    carrying it all the way to the queue that feeds the Writer would waste
    memory for no reason."""
    raw: RawItem; content_hash: str; thumbnail: bytes
    phash: str; width: int; height: int; exif: dict
    skip_embedding: bool; vector: np.ndarray | None

def reader_loop(q_in: Queue[RawItem], q_out: Queue[bytes]) -> None: ...
def feature_worker(q_in: Queue[bytes], q_out: Queue[FeatureItem]) -> None: ...

def embedding_worker(q_in: Queue[FeatureItem], q_out: Queue[EmbeddedItem],
                      cfg: ClipConfig, model, preprocess) -> None:
    """The model is passed in already loaded by the caller via
    load_and_warmup(cfg) (ch. 8.1) (loading it synchronously before the
    pipeline starts lets a fatal error such as GPU unavailability be detected
    before HDD reading even begins, ch. 9). Runs GPU inference in batches
    (whichever comes first: cfg.batch_size items, or cfg.max_wait_ms), and
    once the vector is computed, discards the reference to
    FeatureItem.clip_input (does not keep it) and pushes only the remaining
    fields, packed into an EmbeddedItem, onto q_out."""

def writer_loop(q_in: Queue[EmbeddedItem], meta_db: MetadataDB,
                thumb_db: ThumbnailDB, index: VectorIndexBackend,
                session_id: int) -> None:
    """Strictly follows the write order from chapter 6 (① thumbnails.db,
    keyed by content_hash -> ② metadata.db -> ③ faiss + WAL). Also updates
    scan_sessions' progress counters (files_seen/files_added/files_updated/
    files_skipped) along the way. This counter is the SOLE data source for
    the progress display described in ch. 10.2 (both the human-readable
    one-line display and machine-oriented polling). Persisting the faiss
    index (checkpointing) is throttled according to the threshold in
    vector_index.checkpoint from ch. 8.1."""
```

### 8.5 vectorindex/* (backend protocol + migration)

```python
class VectorIndexBackend(Protocol):
    def add(self, ids: np.ndarray, vectors: np.ndarray) -> None: ...
    def search(self, query: np.ndarray, k: int
               ) -> tuple[np.ndarray, np.ndarray]: ...  # (ids, scores)
    def remove(self, ids: np.ndarray) -> None: ...
    def iter_reconstruct(self, batch_size: int
                          ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """An iterator that returns all rows split into batch_size-sized
        chunks (to keep peak memory down during migration). Vector retrieval
        for each chunk uses faiss's reconstruct_batch() (bulk reconstruction
        given an array of IDs); it does NOT call reconstruct() one-by-one in
        a Python loop (confirmed that reconstruct_batch() works correctly on
        both Flat/HNSW's IndexIDMap2 and IVF-PQ's DirectMap.Hashtable)."""
    def save(self, path: Path) -> None: ...   # writes to a tmp path, then an atomic os.replace
    def load(self, path: Path) -> None: ...
    @property
    def count(self) -> int: ...
```

Migration procedure (the migrate function, invoked based on the thresholds in Basic Design ch. 13):

```mermaid
flowchart TD
    S1["① Create the new backend<br/>(for IVF-PQ, run train() on a sample first)"] --> S2
    S2["② Fetch in chunks via<br/>iter_reconstruct(chunk_size)"] --> S3
    S3["③ add() each chunk into<br/>the new backend"] --> S4{"All chunks<br/>processed?"}
    S4 -- No --> S2
    S4 -- Yes --> S5["④ Save as .building, then verify<br/>(count match only; sample-query comparison is done separately in the test process, ch. 13)"]
    S5 --> S6["⑤ Atomically swap in via os.replace,<br/>keeping the old index as .bak for one generation"]
```

Processing in `vector_index.migrate_chunk_size`-sized chunks (config.yaml, default 100,000) keeps peak memory to roughly one chunk's worth of the reconstruction array (about 200 MB).

### 8.6 search/*

```python
@dataclass
class SearchQuery:
    vector: np.ndarray | None = None
    phash: str | None = None
    meta_filters: dict | None = None   # date_from/date_to, camera, drive_label, name_like,
                                       # width/height/size (each value is the dict returned by
                                       # cli.py's _parse_range_expr: {"op1","val1","logic","op2","val2"},
                                       # see ch. 10.1)
    top_k: int = 30

@dataclass
class SearchResult:
    """The unit of the structured result output by --format json (ch. 10.3).
    Holds only the minimal fields the GUI wrapper (ImageDB_GUI_Design_EN.md)
    needs to render the thumbnail grid as-is (does not include the thumbnail
    bytes themselves — the GUI reads thumbnails.db directly, keyed by
    content_hash; see chapter 6)."""
    file_id: int
    canonical_file_id: int          # equal to file_id if this row is canonical
    content_hash: str
    score: float | None             # meaning depends on metric, see table below. None for search meta
    metric: str                     # "cosine_similarity" | "hamming_distance" | "none"
    rel_path: str
    drive_label: str
    drive_id: int
    exif_taken_at: str | None
    width: int | None
    height: int | None
    size_bytes: int
    duplicate_count: int            # number of other rows sharing the same content_hash (0 = no duplicates)
    full_path: str | None           # None if the drive/folder is not currently connected (Rev.26,
                                     # MetadataDB.resolve_full_path()); cached per search the same way
                                     # as drive_label_cache etc. to avoid an N+1 query problem

def run_vector_search(q: SearchQuery, index: VectorIndexBackend,
                       meta_db: MetadataDB) -> list[SearchResult]:
    """Searches with k_over = max(top_k*16, 500), post-filters with
    meta_filters, then returns the top_k by score. q.vector must always be
    L2-normalized before searching: IndexFlatIP/HNSW treat the inner product
    as cosine similarity, so an unnormalized query vector would make the
    score meaningless (vectors are normalized at ingestion time on the index
    side). Result conversion (_to_result) caches drive_label and
    duplicate_count once per search, avoiding re-issuing SQL for the same
    drive_id/canonical_id (an N+1 query problem)."""
def run_phash_search(q: SearchQuery, meta_db: MetadataDB,
                      max_distance: int = 8) -> list[SearchResult]:
    """Hamming distance is computed for all rows at once, vectorized with
    np.unpackbits/np.count_nonzero (does NOT compare row-by-row in a Python
    loop)."""
def _range_condition(column: str, cond: dict | None) -> tuple[str | None, list]:
    """For width/height/size. Returns (None, []) if cond (the dict _parse_range_expr
    returns) is absent. With no logic, a single op1/val1 SQL condition; with
    "and", rows satisfying both (inside a range); with "or", rows satisfying
    either (outside a range — the reason "or" exists as an option alongside
    "and" once at-least/at-most became an explicit dropdown)."""
def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]:
    """A name_like search over the file name/path uses files_fts (FTS5) with
    MATCH, LIMITed to top_k on the SQL side (does NOT fetch everything and
    then truncate on the Python side). Every meta_filters entry, including
    name_like, is combined with AND (before Rev.26, the other fields were
    silently ignored whenever name_like was given, which was a bug). width/
    height/size each go through _range_condition(): different dimensions are
    ANDed together, while the two conditions within one dimension combine via
    AND/OR as cond["logic"] says."""

def embed_query_text(text: str, cfg: ClipConfig) -> np.ndarray: ...
def embed_query_image(path: Path, cfg: ClipConfig) -> np.ndarray:
    """Both obtain the model via load_clip_model(cfg) (ch. 8.1). If
    device="cuda" is specified and the GPU is unavailable,
    GpuNotAvailableError is raised here (ch. 9). Only called by the search
    text/image/similar commands; never called by search dup (pHash only) or
    search meta."""
```

### 8.7 ops/* (volume.py, maintenance.py, backup.py, lock.py, relocate.py, licenses.py)

This group of modules exists to satisfy the requirement that "the system, including external tools, behaves consistently as a CLI." None of them read standard input (no interactive prompts), so unattended execution from a script/Task Scheduler and execution from an interactive shell behave completely identically.

```python
# ops/volume.py
def get_volume_guid(drive_letter: str) -> str | None:
    """Calls kernel32.GetVolumeNameForVolumeMountPointW via ctypes and
    returns a string of the form \\\\?\\Volume{GUID}\\. Requires no extra
    package (e.g. pywin32) and no administrator privileges. Returns None if
    the target drive doesn't exist."""

def list_mounted_drives() -> dict[str, str]:
    """Scans A: through Z: and returns a dict of {drive letter: volume_guid}
    (unused letters are skipped). Called from
    MetadataDB.resolve_drive_root()."""
```

```python
# ops/maintenance.py
def review_missing(db: MetadataDB, retention_days: int,
                    fmt: Literal["table", "json"] = "table") -> list[FileRecord]:
    """Simply enumerates rows where status='missing' and
    missing_since <= now - retention_days. Read-only; does not change any
    state (this is the implementation behind maintenance review-missing)."""

def confirm_delete(db: MetadataDB, thumb_db: ThumbnailDB,
                    index: VectorIndexBackend, *,
                    file_ids: list[int] | None, all_reviewed: bool,
                    retention_days: int, execute: bool) -> list[int]:
    """Applies chapter 7's delete_file() to the target rows. With
    execute=False (the default, when --yes is not given), it only returns the
    list of rows that would be affected and changes nothing (dry run). Only
    with execute=True does it actually transition them to deleted. There is
    no interactive confirmation read from standard input.
    The actual application is split into chunks of 500 rows, with the DB
    writes within a chunk committed as a single transaction and vector
    deletion for the chunk batched into a single call, finalized only at
    chunk boundaries (deleting a massive number of files one row at a time —
    one commit and one vector deletion each — would be prohibitively slow).
    Because delete_file() itself is safe to re-run (ch. 7), an interruption
    partway through a chunk can be safely recovered from just by re-running
    the same operation (the range that must be reprocessed after a crash is
    limited to at most one chunk)."""

def delete_drive(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend,
                  drive_id: int, execute: bool) -> dict:
    """The implementation behind drives delete. With execute=False (the
    default) it's a dry run that only returns the target file count. With
    execute=True, it runs the target files through delete_file() using the
    same chunked processing as confirm_delete, and then physically deletes
    the corresponding rows in files/scan_sessions/drives via
    MetadataDB.purge_drive(drive_id). Even if a duplicate file on another
    drive referenced a canonical row belonging to this drive, delete_file()'s
    asset-loss-prevention logic (ch. 7) still applies as-is, so that file's
    assets (thumbnail/embedding) are not lost."""
```

```python
# ops/backup.py
def run_backup(cfg: AppConfig, dest: Path,
                tier: Literal[1, 2, "all"] = 1) -> BackupResult:
    """Tier 1: copies metadata.db via
    `VACUUM INTO <dest>\\metadata.db.tmp`, then atomically swaps it into
    `<dest>\\metadata.db` with `os.replace` on success. The destination path
    is passed as a bound parameter to `VACUUM INTO ?` (never embedded
    directly into the SQL string, since a path containing a single quote
    would break the SQL syntax). The current snapshot under index/ (*.faiss,
    always written atomically via os.replace, so the state at copy time is
    already a consistent snapshot as-is) and vectors.wal are likewise copied
    to a `.tmp` name on the dest side and then swapped in with os.replace.
    Tier 2 (tier=2 or "all"): thumbnails.db is copied the same way.
    VACUUM INTO is SQLite's standard online backup mechanism; it requires no
    exclusive lock, so a consistent copy can be taken even while a scan is
    running (Basic Design ch. 14).

    Because VACUUM INTO fails immediately if the output file already exists,
    if a `.tmp` file of the same name is still present at the start of a run
    (a trace of a previous interruption), it is unconditionally deleted
    before re-running VACUUM INTO. This guarantees the next run always
    succeeds regardless of the reason for the previous interruption (a normal
    re-run, Ctrl+C, a crash, the machine sleeping mid-Task-Scheduler-run,
    etc.). Up until the moment of the `os.replace` swap, the previous
    successful backup file remaining at dest is never touched at all, so if
    this run fails, the previous one is not lost."""
```

```python
# ops/share.py (Basic Design ch. 21. Implemented)
def publish_share(cfg: AppConfig, dest: Path) -> ShareResult:
    """The implementation behind `imgdb share publish --dest <dest>`. Writes
    out a snapshot under `dest` atomically, using the exact same directory
    layout as `cfg.ssd_root` (`db/metadata.db`, `db/thumbnails.db`,
    `index/`). A viewer can browse it just by pointing a `sharing.mode:
    "readonly"` config.yaml's `paths.ssd_root` at this `dest` as-is
    (AppConfig's path-resolution properties need no modification).

    Reuses the same `_vacuum_into_atomic`/`_copy_atomic` helpers as
    run_backup() (above). Each individual file is swapped in atomically,
    either via VACUUM INTO (metadata.db/thumbnails.db) or by copying to a
    `.tmp` name followed by `os.replace` (everything under index/, excluding
    `imgdb.lock`). Like run_backup(), VACUUM INTO requires no exclusive lock,
    so a consistent snapshot can be published even while a scan is in
    progress (see the run_backup() docstring above; Basic Design ch. 14).

    This is an independent command from run_backup(), with a different
    purpose and output directory layout. run_backup() writes flat, directly
    under dest (a disaster-recovery backup; `dest` is never meant to be
    opened as `ssd_root` itself), whereas publish_share() writes using the
    same layout as `ssd_root` (`dest/db/...`, `dest/index/...`), since the
    destination is meant to be opened directly as a shared read-only copy.
    This distinction means existing run_backup() output format and its
    weekly Task Scheduler operation are left completely unaffected.

    When cfg.sharing.mode == "owner", this performs exactly the simple
    overwrite-and-publish described above. When cfg.sharing.mode ==
    "collaborative", it runs check_and_merge() (below) for diff computation,
    conflict detection, and the auto-merge/partial-exclusion decision, then
    writes out through claim_seq() (below) to secure a version number
    (ch. 21.4). If it is `"readonly"`, the caller (cli.py) rejects the call
    before this is reached, with ReadOnlyModeError (ch. 9); this function
    itself is never reached in that case.

    Known limitation (Basic Design ch. 21.5): has no atomicity across
    `db/metadata.db`, `db/thumbnails.db`, and `index/` as a whole (each
    individual file is swapped in atomically, but the set of files as a
    whole could briefly mix old and new content). Handling this limitation
    on cloud-sync folders is left to operational guidance rather than solved
    in code (Basic Design ch. 21.5)."""

def checkout_share(cfg: AppConfig, config_path: Path, dest: Path) -> CheckoutResult:
    """The implementation behind `imgdb share checkout --dest <dest>` (the
    initial setup step for `"collaborative"` mode). Copies the current
    snapshot under `dest` down into the local `cfg.ssd_root`, and records
    the current maximum version number in `dest/history/` (ShareHistory,
    below) locally as `sync_state.base_seq`. Also saves the current contents
    of `files`/`drives` into `checkout_baseline_files`/`checkout_baseline_drives`
    (ch. 8.1, used for the diff computation right before publishing, see
    check_and_merge below). Also rewrites `config_path` (the path to the
    caller's own config.yaml file — rather than mutating the in-memory `cfg`
    object, `write_config` writes `sharing.mode="collaborative"` and
    `sharing.shared_dest=dest` to that file explicitly).

    If `dest/history/` does not exist yet (this is the first participant
    against that destination), this is not treated as a special case either:
    base_seq is simply treated as 0, and the existing local DB is run through
    claim_seq(dest, 1, entry) — the exact same path as publish_share() — to
    attempt to claim version 1. This way, even if multiple people check out
    the same empty destination at nearly the same time, only one of them
    actually succeeds in claiming version 1 (avoiding leaving the same kind
    of test-and-set race that ch. 21.2 ruled out a cloud-sync-based semaphore
    scheme for, sitting unguarded as a special case right at the checkout
    entry point). If claim_seq fails (someone else already claimed version
    1 first), the copy is redone using that participant's now-published
    snapshot as the base.

    Precondition: the local DB must already have been migrated to the
    global IDs of ch. 21.3 (`file_id`/`drive_id`). If not, this is rejected
    with a ConfigError directing the user to run
    `imgdb maintenance migrate-ids` first."""

@dataclass
class ShareHistoryEntry:
    seq: int                       # publish version number (sequential, starting at 1); matches the history/<seq>.json filename
    base_seq: int                  # the base version this publish was built on
    publisher_id: str              # the publishing profile's sync_state.publisher_id
    published_at: str              # ISO8601 (informational only; not used for the tie-break, below)
    added_content_hashes: list[str]     # content_hash of newly added files
    changed_content_hashes: list[str]   # content_hash of existing files whose state changed
    added_drive_guids: list[str]        # volume_guid of newly registered drives

@dataclass
class MergeDecision:
    action: Literal["publish", "merge", "partial_merge"]
    conflicting_hashes: list[str] = field(default_factory=list)
    remaining_empty: bool = False
    claimed_seq: int | None = None     # meaningful only once claim_seq succeeds
    # The actual publish targets once claim_seq succeeds, so the caller
    # (publish_share) doesn't need to recompute the diff itself.
    publish_file_ids: list[int] = field(default_factory=list)
    publish_drive_ids: list[int] = field(default_factory=list)

def claim_seq(dest: Path, seq: int, entry: ShareHistoryEntry) -> bool:
    """Exclusively creates `dest/history/<seq:07d>.json`, using a direct
    `os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)` creation. The
    "write to a temp file, then attempt `os.replace` into the target name"
    approach is **deliberately not used**: a rename does not itself guarantee
    the "fail if it already exists" exclusivity this needs — only an
    `O_CREAT|O_EXCL` creation guarantees that exactly one caller succeeds.
    If a file of that name already exists, catches `FileExistsError` and
    returns False. Returns True on success (version `seq` secured).

    The publish history is kept as individual per-version files rather than
    a single append-only log precisely so that this one function can
    consolidate "claiming a version number" into a single atomic creation.
    Both publish_share()'s ordinary publish/auto-merge retry loop and
    checkout_share()'s initial bootstrap (claiming version 1) go through
    this function alone to secure a version number, with no separate
    special-cased path for either.

    On a genuine shared filesystem such as NAS/SMB, the success or failure
    of the file creation is itself the deterministic conflict judgment. A
    cloud-sync folder is eventually consistent, so there remains room for
    two creations to both appear to succeed momentarily (diverging into
    conflicting copies once sync catches up); this residual case is handled
    by the re-check logic in check_and_merge() below."""

def check_and_merge(cfg: AppConfig, dest: Path) -> MergeDecision:
    """Called by publish_share() right before publishing, under
    `"collaborative"` mode.

    **Diff computation**: compares the current local `files`/`drives`
    tables against `checkout_baseline_files`/`checkout_baseline_drives`
    (ch. 8.1), saved at checkout time or at the last successful publish, to
    derive `added_content_hashes`/`changed_content_hashes`/
    `added_drive_guids`. This equally captures not just scan-driven
    additions but also state changes from `confirm-delete` and canonical
    handoffs (aggregating `scan_sessions` cannot cover these, so it was not
    adopted, Basic Design ch. 21.4).

    Reads `dest/history/`; if there is no entry newer than
    `sync_state.base_seq`, attempts `claim_seq(dest, base_seq+1, entry)`. If
    it succeeds, returns `MergeDecision(action="publish")`.

    If the claim fails, or if a newer entry already existed by the time of
    the check, compares the union of the new entries'
    `added_content_hashes`/`changed_content_hashes`/`added_drive_guids`
    against my own diff.
    - If there is no overlap, returns `MergeDecision(action="merge")`
      (thanks to the global IDs in ch. 21.3, the new tip's snapshot and my
      own new rows can simply be combined with no ID renumbering needed)
    - If there is overlap, excludes **only** the overlapping `content_hash`
      values (`conflicting_hashes`) from my diff and returns
      `MergeDecision(action="partial_merge", conflicting_hashes=[...])`. If
      nothing remains after exclusion (my entire diff overlapped), returns
      `MergeDecision(action="partial_merge", conflicting_hashes=[...],
      remaining_empty=True)`, telling the caller there is nothing left to
      publish (ch. 21.4, item 2)

    For "publish"/"merge"/"partial_merge" (when not remaining_empty),
    publish_share() claims a new version number via claim_seq for the diff
    with the excluded portion removed. Even once claim_seq succeeds, after
    waiting `cfg.sharing.publish_recheck_delay_seconds` (default 10 seconds,
    ch. 8.1), it re-reads the same `seq` file once more, and if it differs
    from what I wrote (a cloud-sync folder generated a conflicting copy in
    the interim), a **deterministic criterion such as comparing
    `publisher_id` strings** (not a wall-clock value such as `published_at`)
    mechanically decides which one is valid. The loser exits without
    changing anything, and at its next `check_and_merge()` call re-runs the
    merge/partial_merge decision above against the new tip. For
    "partial_merge" with `remaining_empty=True`, nothing is written and
    `sync_state` is left unchanged (only the excluded `conflicting_hashes`
    are reported to the user via the caller)."""

def _write_merged_snapshot(cfg: AppConfig, dest: Path, decision: MergeDecision) -> None:
    """The actual write-out for collaborative mode (the "scratch merge").
    Runs **after** claim_seq has secured a version number, and actually
    composes the publish targets that check_and_merge determined
    (`decision.publish_file_ids`/`publish_drive_ids`) into `dest`.

    Steps: (1) Copy `dest`'s current snapshot (as of the moment claim_seq
    succeeded) into a temp directory (the "scratch" copy). (2) Read the
    publish-target drive/file rows from the local DB and upsert them into
    the scratch metadata.db with `INSERT OR REPLACE` (since file_id is a
    global ID per ch. 21.3, whichever side's value overwrites, it still
    refers to the same row; canonical rows — `canonical_file_id IS NULL` —
    are inserted first, since a duplicate row's `canonical_file_id` is a
    FOREIGN KEY referencing the canonical row). (3) For target canonical
    rows with `vector_synced`, read the thumbnail from the local
    thumbnails.db and copy it into the scratch copy. (4) For the same
    targets, read the vectors out of the local faiss index via
    `iter_reconstruct` and `remove` then `add` them into the scratch index
    (removing first makes re-publishing the same content idempotent). (5)
    Write the scratch copy back to `dest/db/...`/`dest/index/...` (using the
    same `_vacuum_into_atomic`/`_copy_atomic` as the simple-overwrite publish
    in run_backup/publish_share).

    Going through a scratch copy rather than mutating `dest`'s current
    snapshot directly means that if this process crashes partway through,
    `dest` itself — which other participants read — is never left in a
    broken state (only the scratch copy, which no one else sees, could be
    affected)."""

def _rewrite_index_file_path(metadata_db_path: Path, new_index_dir: Path) -> None:
    """`vector_index_state.index_file_path` (ch. 8.1) is stored as an
    absolute path, tied to the original machine/directory layout.
    `publish_share`, `checkout_share`, and `_write_merged_snapshot` always
    call this right after copying metadata.db from one directory to another,
    rewriting the copy's `index_file_path` to point at that copy's own
    `index/` directory (the filename itself is left unchanged). This
    prevents the premise stated in publish_share()'s docstring — that a
    viewer can simply point `paths.ssd_root` at `dest` as-is — from breaking
    due to a stale index path."""
```

```python
# ops/idmigrate.py (Basic Design ch. 21.3. Implemented)
def migrate_ids(cfg: AppConfig) -> IdMigrationResult:
    """The implementation behind `imgdb maintenance migrate-ids`. A one-time
    migration that re-keys the existing local sequence IDs (`files.file_id`,
    `drives.drive_id`, both `INTEGER PRIMARY KEY AUTOINCREMENT`) to the
    global IDs of ch. 21.3 (`drives.volume_guid` + `subpath`; for `files`, a
    64-bit value computed deterministically from `volume_guid` + `subpath` +
    `rel_path`). No re-scan is performed.

    Steps: (1) Read every row of drives/files, compute the new IDs with
    `compute_drive_id`/`compute_file_id` in db/metadata.py (ch. 8.2,
    including salt recomputation on collision — the same shared functions
    `register_drive`/`insert_file` use for ongoing operation), and build an
    old-ID-to-new-ID mapping. (2) Build a new metadata.db as a
    separate file, rewriting references such as `files.drive_id` and
    `files.canonical_file_id` according to the mapping. The selection of
    `canonical_file_id` is also recomputed under the new, deterministic rule
    — "whichever candidate sharing the same content_hash has the smallest
    new file_id" — rather than discovery order (ch. 21.3). (3) Read out every
    vector of the faiss index via `iter_reconstruct` and re-add them with the
    IDs converted through the mapping, into a new index (reusing the same
    "read everything out, re-insert under new IDs" procedure already used
    for backend migration in `index migrate`, ch. 8.5). Before this read,
    the old `vectors.wal` (the write-ahead log guarding against the prior
    `scan` having been interrupted before the index's checkpoint;
    `scan/runner.py` replays this only at the start of the next `scan`, so
    running `migrate-ids` before that `scan` would otherwise miss these
    entries) is first replayed into the old index, then `iter_reconstruct`
    is run. This guarantees that not-yet-checkpointed vectors are also
    reliably included in the migration. Once the switch to the new index
    succeeds, the old `vectors.wal` is truncated to empty (its content has
    already been folded into the new index, so leaving it in place would
    cause the next `scan`'s startup WAL-replay to wrongly re-add those
    vectors under their stale old IDs). (4) `thumbnails.db` is left
    unchanged, since it is already keyed by `content_hash`. (5) After verification (confirming
    the new DB's row counts and search results match the old one), atomically
    switches over to the new metadata.db and new index via `os.replace`.

    Acquires the exclusive lock from `ops/lock.py` at the start (since this
    rewrites structural data). If verification fails, the old DB and old
    index are left completely unchanged (the same safety property as
    `config relocate-ssd` — switch over only on verified success, leave the
    source untouched on failure; ch. 8.6)."""
```

```python
# ops/licenses.py
@dataclass
class ThirdPartyPackage:
    name: str
    version: str
    license: str
    license_source: str  # "license-expression" | "classifier" | "license-field" |
                          # "license-field-first-line" | "unknown"
    home_page: str | None

def list_third_party_packages() -> list[ThirdPartyPackage]:
    """The implementation behind `imgdb licenses`. Enumerates the name,
    version, and license type for every package installed in the current
    Python environment (the virtual environment running imgdb), excluding
    imgdb itself. Does not keep a fixed list hard-coded in the source; it is
    fetched at run time via `importlib.metadata` each time (so the listing
    never goes stale or has gaps as dependencies are updated). It is not
    limited to the direct dependencies in pyproject.toml, because indirect
    dependencies not listed there (torch, numpy, etc.) are also actually
    loaded when imgdb runs, and their licenses must be honored just the same.
    License type is attempted in priority order from License-Expression (PEP
    639), Classifier, then the License field; if none of these yield a
    machine-readable result, it is reported as "Unknown" (some packages embed
    the full copyright text in the License field, which isn't practical to
    print as-is, so a short value is used verbatim and a long one uses only
    its first line, labeled as "estimated")."""
```

```python
# ops/lock.py
@contextmanager
def acquire_exclusive_lock(ssd_root: Path) -> Iterator[None]:
    """Called before scan / index migrate / maintenance confirm-delete (only
    when execute=True) / drives delete (only with --yes) / config
    relocate-ssd begin processing. Acquires an OS-level exclusive lock
    (msvcrt.locking on Windows — the state of an OS-managed file handle
    itself, not the file's mere 'existence') on `<ssd_root>\\imgdb.lock`,
    without waiting. If another process already holds the lock, it does not
    wait and immediately raises AlreadyRunningError (ch. 9). The lock is
    released on exiting the with-block (whether normally or via an
    exception). Even if the process is forcibly killed or crashes, the OS
    reclaims the file handle and releases the lock when the process ends, so
    there is never a need to manually release the lock or delete the
    imgdb.lock file (that file itself may always exist harmlessly as a
    0-byte marker; it is just an empty file whenever no one holds the lock).
    backup run, share publish (Basic Design ch. 21), maintenance
    gc-thumbnails/check-consistency/review-missing, drives rename, and every
    dry run are excluded from this lock since they never modify the faiss
    index itself, which preserves their property of being able to run
    concurrently with an in-progress scan (backup run, Basic Design
    ch. 14). share checkout and maintenance migrate-ids (both Basic Design
    ch. 21), on the other hand, do rewrite the local faiss index
    itself, so like scan they acquire this lock before starting."""
```

Unlike SQLite, the faiss index and `vectors.wal` have no protection against simultaneous writes from multiple processes. In the configuration where the GUI wrapper (ImageDB_GUI_Design_EN.md) launches the imgdb CLI as a `subprocess`, if the GUI itself is forcibly terminated, the child process could be left orphaned by the OS with no way for the GUI to learn of its existence after restarting, risking the user starting a new write operation while it's still running. This lock is the last line of defense that detects such multiple launches and prevents faiss index corruption, doubling up with the GUI-side countermeasure (the Windows Job Object used in the GUI Wrapper Design document).

```python
# ops/relocate.py
def relocate_ssd_root(cfg: AppConfig, config_path: Path, dest: Path) -> None:
    """The implementation behind `imgdb config relocate-ssd --dest <dest>`.
    Copies everything under the current `cfg.ssd_root` (db/, index/ —
    imgdb.lock is excluded, since it is freshly created at the destination)
    to `dest` wholesale, and after verification atomically switches
    `config.yaml`'s `paths.ssd_root` to `dest` (write_config, ch. 8.1). Holds
    acquire_exclusive_lock(cfg.ssd_root) for the entire operation, preventing
    concurrent scan/index migrate/maintenance confirm-delete/another
    relocate-ssd against the same ssd_root.
    If dest is the same path as cfg.ssd_root, it aborts immediately with a
    clear error ("the destination is the same as the current DB storage
    location") before even attempting to copy.

    Processing order (the source data is left intact no matter at which
    stage a forced termination or crash occurs):

    ① Validate dest: it must either be empty, or contain only traces of a
       previously interrupted migration (the `.imgdb_relocating` or
       `.imgdb_relocated_ok` marker). If any other existing file is present,
       abort with RelocationError (ch. 9, exit code 2) so as not to destroy
       the user's other data. Also confirm the free space is at least the
       total size of the source (otherwise, likewise RelocationError).
    ② Create an `.imgdb_relocating` marker at dest, and copy the source
       wholesale, file by file. Progress (bytes copied / total) is shown on
       standard error as a one-line human-oriented display, the same as ch.
       10.2, and is also written to
       `<dest>\\.imgdb_relocating_progress.json` every one to two seconds.
       The GUI can display progress by reading this JSON file directly, the
       same way it directly polls scan_sessions (ch. 10.2) (it never parses
       the CLI's standard output).
       If interrupted, forcibly terminated, or crashed during this stage, (1)
       nothing has been written to the source at all, so it is intact, and
       (2) any incomplete copy left at dest is automatically erased the next
       time this runs, upon detecting the `.imgdb_relocating` marker, and
       starts over from scratch (making the copy itself resumable was judged
       not to be worth the implementation cost for this low-frequency,
       individual-use operation, so it was not adopted).
    ③ After the copy finishes, run `PRAGMA integrity_check` on the dest-side
       metadata.db/thumbnails.db, and confirm that loading the dest-side
       faiss index yields a vector_count matching the source's
       vector_index_state.vector_count. If verification fails, abort with
       RelocationError (exit code 1) without rewriting config.yaml (dest is
       left as-is so it can be investigated; the source is also intact).
    ④ Once verification succeeds, rename `.imgdb_relocating` to
       `.imgdb_relocated_ok` (signaling "dest is verified and awaiting the
       switch"). Even a forced termination after this point just means the
       next run finds this marker, skips the copy and verification, and
       resumes from ⑤.
    ⑤ Switch `config.yaml`'s `paths.ssd_root` to dest via write_config(), and
       remove the `.imgdb_relocated_ok` marker.
    ⑥ Release the lock and finish (exit code 0). The source folder is not
       automatically deleted; the assumption is the user checks its contents
       and deletes it manually (see the CLI Manual).

    **Interrupt guard**: receiving `Ctrl+C` (SIGINT) once does not abort
    immediately; it just shows a warning on standard error — "aborting now
    means the copy will start over from scratch next time; if you really
    want to abort, press Ctrl+C again within 10 seconds" — and keeps running.
    Only upon receiving a second SIGINT within 10 seconds does it stop the
    current copy, remove the incomplete copy at dest, and exit with code 3.
    For a termination with no opportunity to show a warning (`taskkill /F`,
    a crash, a power outage), the behavior is always just "start over from
    scratch next time" (②); no manual cleanup is needed. When invoked from
    the GUI, instead of this two-stage SIGINT guard, the GUI itself shows a
    confirmation dialog once ("aborting will mean starting over from scratch
    — abort?") and then sends the abort signal to the subprocess (see the GUI
    Wrapper Design document)."""
```

## 9. Error Handling and Logging Specification

```python
class ImgDBError(Exception): pass
class ConfigError(ImgDBError): pass          # bad configuration, exits immediately at startup
class DriveNotFoundError(ImgDBError): pass    # volume_guid could not be resolved, aborts the scan
class CorruptImageError(ImgDBError): pass     # per-file, caught and skipped by the FeatureWorker
class IndexMigrationError(ImgDBError): pass   # migration verification failed, aborts while keeping the old index
class ConsistencyError(ImgDBError): pass      # detected by a maintenance command, non-fatal
class GpuNotAvailableError(ImgDBError): pass  # device="cuda" specified but unavailable; raised by load_clip_model()
class AlreadyRunningError(ImgDBError): pass   # multiple concurrent launches of scan/index migrate/
                                               # maintenance confirm-delete/drives delete/relocate-ssd
                                               # against the same ssd_root. Raised by ops.lock.acquire_exclusive_lock()
class RelocationError(ImgDBError): pass       # config relocate-ssd destination validation failure
                                               # (non-empty / insufficient free space / same path as source),
                                               # or post-copy consistency verification failure.
                                               # Raised by ops.relocate.relocate_ssd_root()
class ReadOnlyModeError(ImgDBError): pass     # a write subcommand was given against a config.yaml with
                                               # sharing.mode=="readonly" (Basic Design ch. 21).
                                               # Raised by main() in cli.py
```

- Loggers are per-module (imgdb.scan, imgdb.pipeline, imgdb.search, etc.)
- Log files live at logs/scan_YYYYMMDD_HHMMSS.log (the directory layout from Basic Design ch. 7); default level is INFO, DEBUG with --verbose
- A `logging.handlers.RotatingFileHandler`-equivalent sets a file-size cap (default 100 MB) and backup count (default 3), to prevent log bloat during a long scan (23–46 cumulative hours)
- Per-file exceptions (CorruptImageError, etc.) are logged at WARNING with the path and reason, and processing continues
- A fatal exception is logged at ERROR with its traceback, the Writer's buffer is flushed, and the session moves to aborted/failed
- `GpuNotAvailableError` is judged only via a deferred check, right before loading the CLIP model (inside load_clip_model()). Commands that don't use CLIP (drives/maintenance/backup/index status/status, etc.) never perform this check at all, so the tool works fine even on a machine with no GPU
- `AlreadyRunningError` is judged before processing begins (before starting the pipeline, index migration, deletion execution, or migration copy — in every case). This means that on a lock conflict, the process exits immediately in a state where no writes to the DB or faiss index have occurred at all
- `RelocationError` is judged only at one of two boundaries — before the copy begins (destination validation) or after the copy finishes (consistency verification) — never partway through the copy. Either way, nothing is ever written to the source's config.yaml, DB, or faiss index (see ops/relocate.py in ch. 8.7)
- `ReadOnlyModeError` (Basic Design ch. 21) is judged centrally by `main()` right after it parses the subcommand, before anything else begins (not judged separately inside each ops/*.py module or handler). This means running a write command against a read-only profile never writes anything at all to the DB, the faiss index, or config.yaml (exit code 7, ch. 10.1). This is an independent check from exit code 6 (`AlreadyRunningError`); the two never both apply at once (a read-only profile always rejects these commands outright, so there is never an opportunity to even attempt acquiring the lock). `sharing.mode == "collaborative"` is a profile that performs ordinary local writes and is not subject to this error (only `"readonly"` is)
- If a profile with `sharing.mode == "collaborative"` has a local DB that has not yet been migrated to the global IDs of ch. 21.3, this is rejected at startup by reusing the existing `ConfigError` (no new exception class is introduced, since this is the same kind of "configuration doesn't match reality" situation ConfigError already covers). When `imgdb share publish` detects a conflict under ch. 21.4 and excludes only the conflicting portion (`conflicting_hashes`) while publishing/merging the rest (including the case where everything conflicts and nothing is left to publish), this is not an error but a normal outcome (exit code 3, ch. 10.1), consistent with the existing use of exit code 3 elsewhere (e.g. scan's "some files skipped")
- Both `scan` and `config relocate-ssd` assign, right at startup, the Windows-only `signal.SIGBREAK` to `signal.default_int_handler` (the standard function Python internally uses on receiving `Ctrl+C` = `SIGINT`, which raises `KeyboardInterrupt`). Nothing changes when run directly from an interactive shell (`Ctrl+C` already goes through this path). When the GUI wrapper (a console-less subprocess launched with `CREATE_NO_WINDOW` + `CREATE_NEW_PROCESS_GROUP`) sends `CTRL_BREAK_EVENT`, this makes it converge onto the exact same `KeyboardInterrupt` path too (`scan`'s resumability guarantee in ch. 8.3, `config relocate-ssd`'s two-stage guard in ch. 8.7). `config relocate-ssd` distinguishes the strength of the guard between `SIGINT` (two-stage, to prevent accidental interactive-shell mistakes) and `SIGBREAK` (immediate, since the GUI only sends it after going through its own confirmation dialog) (see ops/relocate.py in ch. 8.7)
- When the GUI launches a CLI subprocess, it launches not `sys.executable` but `sys._base_executable` directly (the actual python.exe, bypassing the Python-3.12-venv-specific relay binary known as venvlauncher) (`imgdb_gui/pyexec.py`). Launching via `sys.executable` would cause the relay binary to spawn yet another child process, making `imgdb.cli` itself (i.e., where the SIGBREAK handler is registered) a "grandchild" process — so even though the GUI believes it launched a "child" process directly with `CREATE_NEW_PROCESS_GROUP`, a `CTRL_BREAK_EVENT` sent to it would never actually reach the grandchild process that holds the SIGBREAK handler.

## 10. Finalized CLI Specification

### 10.0 Packaging and Entry Point

To make `imgdb` a command that can be invoked consistently from a terminal rather than a mere script, an entry point is defined in `pyproject.toml`.

```toml
[build-system]
requires = ["setuptools>=68"]
build-backend = "setuptools.build_meta"

[project]
name = "imgdb"
version = "0.1.0"
requires-python = ">=3.12"

[project.scripts]
imgdb = "imgdb.cli:main"
```

Installing with `pip install -e .` (run from the repository root) generates an `imgdb.exe`-equivalent executable wrapper in Python's scripts directory, after which `imgdb scan ...`-style commands can be run from any directory. It does not depend on an invocation style like `python -m imgdb.cli ...`.

### 10.0.1 config.yaml Lookup Order

As preprocessing common to every subcommand, `cli.py`'s `main()` calls `sys.stdout.reconfigure(encoding="utf-8")` / `sys.stderr.reconfigure(encoding="utf-8", errors="replace")` right at startup to fix the CLI's I/O to always use UTF-8, then uses `config.resolve_config_path()` (ch. 8.1) to determine the location of config.yaml in the following priority order.

1. `--config <path>` (a global option, explicitly given)
2. The `IMGDB_CONFIG` environment variable
3. `.\config.yaml` in the current directory
4. If none apply, raises `ConfigError` and exits immediately with exit code 2 (displaying a message to the effect of "specify --config, set IMGDB_CONFIG, or run from the directory containing config.yaml")

Why standard I/O is fixed to UTF-8: whenever standard output is connected not to a real console but to a pipe/capture (which is always the case when launched via the GUI wrapper — `subprocess.run(capture_output=True)` / `subprocess.Popen(stdout=PIPE)`), Python tries to use the OS's ANSI code page (`cp932` on a Japanese-locale system) as the default encoding. Since `--format json` writes real data such as file paths out as raw Unicode characters, even a single character in a file name that cp932 cannot represent (an umlaut, a Cyrillic character, etc.) would abort the process with `UnicodeEncodeError`. To match this, the GUI's own code that reads subprocess output (`subprocess.run`/`subprocess.Popen` in `cli_bridge.py`/`jobs.py`) also explicitly specifies `encoding="utf-8"`.

### 10.1 Subcommand List

No interactive prompt (such as a y/n confirmation) is ever used. Operations that need confirmation (deletion, backup) are split into a "listing command" and an "execution command (an explicit flag is mandatory)," so that running from an interactive shell and running unattended from Task Scheduler, etc. behave identically.

**Global options** (given before the subcommand): `--config <path>` (ch. 10.0.1), `--verbose` (DEBUG logging), `--quiet` (ch. 10.2; suppresses the one-line progress display), `--lang {en,ja}` (default `en`; the language of user-facing output, see below), `--version`, `--help`.

**Display language (`imgdb/i18n.py`)**: the progress/result messages printed with `print()`, and the messages of exceptions raised by each module (`scan/runner.py`, `ops/*.py`, `vectorindex/migrate.py`, `db/metadata.py`, `config.py`, `ui/html_export.py`), are obtained via a keyed dictionary (`_MESSAGES: dict[str, dict[str, str]]`, with wording per language). Right after argparse finishes parsing, `main()` calls `set_lang(args.lang)` once as a process-global setting, and from then on `t(key, **kwargs)` retrieves the wording for the currently active language. The default is `en` so the tool works naturally on an English-language Windows environment too. Internal comments and docstrings are not translated (they are never shown to the user). The GUI wrapper (`imgdb_gui/app.py`) also uses the same `--lang` and the same `imgdb.i18n` module, and passes the same `--lang` straight through to any CLI subprocess it launches (GUI Wrapper Design ch. 6, ch. 10).

**General output-format principle**: *every read-only command* (marked ◆ in the table) has `--format table|json` (default `table`). Operation commands (scan, drives register/rename/delete, maintenance confirm-delete/gc-thumbnails/migrate-ids, backup run, index migrate, config relocate-ssd, share checkout/publish (Basic Design ch. 21)) are excluded from this, since their result boils down entirely to success/failure (the exit code). The concrete JSON schema is defined in ch. 10.3. This principle was adopted so the GUI wrapper (ImageDB_GUI_Design_EN.md) can render results without parsing standard-output text.

| Command | Main arguments | Exit codes |
|---|---|---|
| drives register | --path (a drive root, or any folder), --label | 0=success, 2=invalid path, 7=run against a sharing.mode=="readonly" profile |
| drives list ◆ | --format table\|json | 0 |
| drives rename | --drive-id, --label (new display name) | 0=success, 2=drive_id not registered or label already in use, 7=run against a sharing.mode=="readonly" profile |
| drives delete | --drive-id, --yes (omit for a dry run showing only the affected count), --format table\|json (for displaying the count in dry-run/execution results) | 0=success (including dry-run), 2=drive_id not registered, 6=(only with --yes) another write operation is in progress, 7=(only with --yes) run against a sharing.mode=="readonly" profile |
| scan --drive &lt;label&gt; or --drive-id &lt;id&gt; | --full (explicit full scan), --quiet (suppresses the one-line progress display) | 0=success, 1=aborted by the user via Ctrl+C, 2=--drive/--drive-id not registered, 3=some items were skipped, 4=drive/folder not connected, 5=GPU unavailable, 6=another write operation is in progress, 7=run against a sharing.mode=="readonly" profile |
| search text/image/similar/dup/meta ◆ | --top-k, --after, --camera, --phash-threshold, --format table\|json (meta also adds --name, --before, --drive-label, --width/--height/--size (a range expression, e.g. ">=72", ">=72 and <=144", "<=72 or >=144"; --size is in bytes)) | 0, 1, 2=the image given to search image does not exist/cannot be read, or a --width/--height/--size expression is malformed (argparse ArgumentTypeError), 5=GPU unavailable (text/image/similar only; dup/meta don't use CLIP so this is excluded) |
| export --query-id --out | (exports search results as HTML; the act of opening the generated HTML in a browser is something a human does, and is outside the scope of CLI consistency) | 0, 1 |
| maintenance check-consistency ◆ | --format table\|json | 0=no issues, 3=issues detected (see the log) |
| maintenance review-missing ◆ | --retention-days (defaults to lifecycle.missing_retention_days), --format table\|json. **Read-only**, changes nothing | 0 |
| maintenance confirm-delete | one of --file-id (repeatable) or --all-reviewed is required, --yes (omit for a dry run showing only the target list) | 0=success (including dry-run), 1=no targets, 2=invalid arguments (neither --file-id nor --all-reviewed given), 6=(only with --yes) another write operation is in progress, 7=(only with --yes) run against a sharing.mode=="readonly" profile |
| maintenance gc-thumbnails | (deletes orphaned thumbnails) | 0, 7=run against a sharing.mode=="readonly" profile |
| maintenance migrate-ids (Basic Design ch. 21.3) | (one-time migration of the local DB to global IDs; prerequisite for `"collaborative"` mode) | 0=success, 1=verification failed (source left unchanged), 6=another write operation is in progress, 7=run against a sharing.mode=="readonly" profile |
| backup run | --dest (defaults to config.yaml's backup.dest), --tier 1\|2\|all (default 1) | 0=success, 1=copy failed, 2=invalid arguments (--dest could not be resolved) |
| share checkout --dest &lt;path&gt; (Basic Design ch. 21.4) | --dest (the shared destination folder) | 0=success (switches sharing.mode to collaborative), 1=copy failed, 2=invalid arguments (--dest not given) or local DB not yet migrated to global IDs, 6=another write operation is in progress |
| share publish --dest &lt;path&gt; (Basic Design ch. 21) | --dest (defaults to sharing.shared_dest) | 0=success (published, or auto-merged, no conflict), 1=copy failed, 2=invalid arguments (--dest not given), 3=under collaborative mode, a conflict was detected and only the conflicting portion was excluded from publishing (nothing is published if everything conflicted, ch. 21.4), 6=another write operation is in progress, 7=run against a sharing.mode=="readonly" profile |
| index status ◆ / migrate --to | --format table\|json (status only; migrate is excluded, being an operation command) | 0, 1, migrate only: 6=another write operation is in progress, migrate only: 7=run against a sharing.mode=="readonly" profile |
| status ◆ | --format table\|json. If a scan_session is running, its progress is also shown | 0 |
| licenses ◆ | --format table\|json. Runs regardless of whether config.yaml exists or is valid (processed before config loading) | 0 |
| config validate ◆ | --config (omit for the lookup order in ch. 10.0.1), --format table\|json | 0=valid, 2=ConfigError (the message shows the detail) |
| config relocate-ssd --dest &lt;path&gt; | --dest (the destination folder) | 0=success (the switch completed), 1=copy failed or consistency verification failed [RelocationError, dest is left as-is and the source is intact], 2=the destination is invalid (non-empty / insufficient free space / same as the source) [RelocationError], 3=the user aborted (the two-stage Ctrl+C guard; the source is intact, next run starts over from scratch), 6=another write operation is in progress, 7=run against a sharing.mode=="readonly" profile |

> Exit code 6 (`AlreadyRunningError`, ops/lock.py from ch. 8.7) is returned immediately, without starting any processing at all, whenever `scan`/`index migrate`/`maintenance confirm-delete --yes`/`drives delete --yes`/`config relocate-ssd` is launched a second time concurrently against the same `ssd_root`. `backup run`, `maintenance gc-thumbnails`/`check-consistency`/`review-missing`, and `drives register`/`list`/`rename` are excluded from this and are not blocked as before even while a `scan` is running. A dry run of `drives rename`/`drives delete` (without --yes) never writes to the DB at all, so it too is excluded from the lock.
>
> `config relocate-ssd`'s exit codes 1 through 3 all share the property that "the source data is intact." 1 and 2 are cases where the copy either never starts, or starts but stops before config.yaml is switched; 3 is the case where the user explicitly aborted it (via the two-stage Ctrl+C guard). Any incomplete copy left at dest after an interruption/failure is automatically erased and started over from scratch the next time the same `--dest` is run (see ops/relocate.py in ch. 8.7).
>
> Exit code 7 (`ReadOnlyModeError`, ch. 9; Basic Design ch. 21) is returned immediately, without starting any processing at all, whenever a write command (drives register/rename/delete, scan, maintenance confirm-delete/gc-thumbnails/migrate-ids, index migrate, config relocate-ssd, share publish) is run against a config.yaml with `sharing.mode: "readonly"`. `backup run`, `drives list`, `search *`, `maintenance check-consistency`/`review-missing`, `index status`, `status`, `licenses`, and `config validate` are read-only operations and always run regardless of `sharing.mode`. This is an independent check from exit code 6 (multiple concurrent launches); the two never both apply at once (a read-only profile always rejects these commands outright, so there is never an opportunity to even attempt acquiring the lock). `share checkout` is not an operation performed against a `"readonly"` profile in the first place, so it is not subject to exit code 7.
>
> For `share publish`, exit code 3 means "under collaborative mode, a conflict was detected right before publishing, and only the conflicting portion (`conflicting_hashes`) was excluded without being incorporated" (ch. 21.4). Whatever was not excluded is published/auto-merged normally (the shared destination is left unchanged only when every diff item conflicted and there is nothing left to publish). Either way, this is not an error but a normal outcome — someone else had already published the same thing first.

### 10.2 Progress Display

For a long-running command like `scan`, progress is shown through different means for humans versus machines (without adding any new mechanism — the existing scan_sessions table is treated as the single source of truth).

`scan` counts the target file count and records it in `scan_sessions.files_total` (which stays NULL until the counting finishes). This lets `files_seen / files_total` give the progress percentage (`files_seen` is always equal to `files_added + files_updated + files_skipped`, ch. 7, ch. 8.4). This counting (walking via `walk_drive`) runs in a separate thread (`count_files_background()` in `imgdb/scan/walker.py`, ch. 8.3) so as not to block the scan's own processing, proceeding in parallel with it. Until counting finishes, the counting thread updates `files_total` roughly once per second, and whenever the thread ends — whether it finished normally, was aborted, or hit an exception — it always performs one final update with the latest count at that point. This means `scan` starts out with no `files_total` at all, and as counting proceeds and `files_total` increases, the progress percentage can temporarily appear to drop (it approaches the true denominator relative to `files_seen` as counting catches up). This is accepted as a trade-off that prioritizes starting processing over having an accurate count up front. If the counting thread exits with an exception (e.g. a transient SQLite lock conflict), it resets `files_total` back to NULL rather than leaving the (now too-low) count it had reached. This prevents the progress percentage from getting stuck at 100% — looking finished when it actually isn't — after the counting thread has died following repeated interrupt/resume cycles; instead the display reverts to "counting...".

- **For humans**: standard error shows a one-line progress update every 2 seconds, in the form `[scan] <processed>/<total> (<percentage>%)` (showing `counting the target file count...` until counting finishes).
  When connected to a TTY (an interactive terminal), the same line is overwritten (`\r`). Can be fully suppressed with `--quiet`. On completion, a one-line summary is shown: `[scan] done: processed <n> (added n / updated n / skipped n / missing n)`.
- **For machines (the GUI wrapper, etc.)**: no new progress file or API is introduced. It is enough to directly poll the `scan_sessions` table (metadata.db, in WAL mode), which the Writer commits to on every write. SQLite's WAL mode allows reads concurrent with ongoing writes, so it can be safely read from a separate process. `imgdb status` is itself just a thin wrapper that, if a session is running (`status='running'`), formats and displays the same information from this table. The GUI Wrapper Design document's bar graph uses this `files_total` as the denominator for its width, splitting the numerator into "progress" (`files_added + files_updated`, the count actually processed since the start/resume) and "skipped" (`files_skipped`, the count that only needed re-confirming because it was already scanned before the resume).

`config relocate-ssd` is the one exception: it writes a progress file, `.imgdb_relocating_progress.json`, directly at the destination (`dest`) side (ops/relocate.py, ch. 8.7). Reason: this operation copies metadata.db itself, so neither the source's scan_sessions table (which should be left frozen, as the thing being copied) nor the destination's metadata.db (still mid-copy, unconfirmed) is available as a place to record progress. By reading this JSON file directly, the GUI can display progress while still honoring the same "never parse standard output" policy used for every other command.

### 10.3 JSON Output Schema

Defines the JSON format written to standard output when a ◆-marked command from ch. 10.1 is given `--format json`. The GUI wrapper (ImageDB_GUI_Design_EN.md) parses this directly. In every case the top level is a single JSON object; on an error, `{"error": {"type": "ConfigError", "message": "..."}}` is output instead, and success/failure is indicated by the exit code (success/failure is never inferred from the JSON structure on standard output itself). `--format json` writes real data such as file paths out verbatim as Unicode via `print(json.dumps(obj, ensure_ascii=False))` (this assumes the UTF-8 fix from ch. 10.0.1).

```python
# search text/image/similar/dup/meta --format json
{
    "query": {"type": "text", "value": "beach", "top_k": 30},
    "metric": "cosine_similarity",   # or "hamming_distance" (dup) / "none" (meta)
    "results": [                     # a list of SearchResult (ch. 8.6)
        {"file_id": 12345, "canonical_file_id": 12345, "content_hash": "blake3:...",
         "score": 0.8732, "rel_path": "2020\\summer\\IMG_001.jpg", "drive_label": "HDD-01",
         "drive_id": 1, "exif_taken_at": "2020-07-15T10:22:00", "width": 4032,
         "height": 3024, "size_bytes": 5242880, "duplicate_count": 0,
         "full_path": "D:\\2020\\summer\\IMG_001.jpg"}
    ],
    "count": 30
}

# drives list --format json
{"drives": [{"drive_id": 1, "label": "HDD-01", "volume_guid": "{...}", "subpath": "",
             "last_seen_at": "2026-01-05T09:00:00", "capacity_bytes": 2000398934016}]}

# status --format json
{"drives_count": 1, "files_count": 1600000,
 "index": {"type": "flat", "vector_count": 1600000},
 "running_session": null}   # an scan_sessions-equivalent object if a scan is running. Does not include the last scan's timestamp

# index status --format json
{"index_type": "flat", "vector_count": 1600000, "dim": 512,
 "thresholds": {"flat_max_vectors": 1000000, "hnsw_max_vectors": 5000000}}

# maintenance check-consistency --format json
{"orphaned_thumbnails": ["blake3:...", "..."], "orphaned_metadata": [12345, 67890]}

# maintenance review-missing --format json
{"files": [{"file_id": 999, "rel_path": "...", "drive_label": "HDD-01",
            "missing_since": "2025-10-01T00:00:00"}]}

# licenses --format json
{"packages": [{"name": "fastapi", "version": "0.165.0", "license": "MIT",
               "license_source": "license-expression", "home_page": "https://..."},
              {"name": "clr_loader", "version": "0.3.1",
               "license": "Unknown (no machine-readable license info in package metadata)",
               "license_source": "unknown", "home_page": "https://..."}],
 "count": 61}

# config validate --format json
{"valid": true}
# when invalid (exit code 2, this is what's on standard output; standard error also carries a detailed log)
{"valid": false, "error": "vector_index.thresholds.flat_max_vectors must be < hnsw_max_vectors"}
```

## 11. Configuration File Schema and Validation Rules

- paths.ssd_root: must be an existing directory. If missing, the first run prompts the user to create it
- model.clip.name / pretrained: must be a combination included in open_clip.list_pretrained(). This validation is NOT performed in load_config(); it happens right before load_clip_model() actually loads the model (ch. 8.1 — so as not to force an open_clip/torch import on commands that don't use CLIP)
- model.clip.device must be either `"cuda"` or `"cpu"` (anything else is a ConfigError). The actual check of GPU availability is likewise a deferred check, performed at the point load_clip_model() is called (see ch. 9)
- vector_index.thresholds.flat_max_vectors must be < hnsw_max_vectors
- vector_index.migrate_chunk_size must be a positive integer (default 100,000)
- vector_index.checkpoint.growth_ratio must be greater than 0 and at most 1 (default 0.02, ch. 8.1)
- Each value in pipeline.queue_sizes must be a positive integer
- lifecycle.missing_retention_days must be a positive integer (default 90)
- thumbnail.format must be `"jpeg"` (anything else is a ConfigError). This catches a mismatch early, since imgdb_gui's thumbnail-serving endpoint is fixed to `image/jpeg`
- drives[].volume_guid is validated against the regular expression for the `{xxxxxxxx-xxxx-...}` form
- backup.dest is a default that is only consulted when the CLI's `--dest` is not given. If it is set, a warning-level check confirms it is on a different drive from ssd_root (volume_guid doesn't match), since backing up to the same drive is pointless as a safeguard against SSD failure
- sharing.mode must be one of `"owner"`, `"readonly"`, or `"collaborative"` (anything else is a ConfigError; default `"owner"`. Basic Design ch. 21)
- When sharing.mode is `"collaborative"`: sharing.shared_dest must be set, and the local DB must already be migrated to the global IDs of ch. 21.3 (judged from a `schema_meta`-equivalent row in metadata.db; a ConfigError if either is missing. Basic Design ch. 21.3)
- sharing.publish_recheck_delay_seconds must be a number greater than 0 (default 10.0, Basic Design ch. 21.4 item 3)

> Inside load_config(), these are validated with a pydantic-equivalent validator (the detailed design only specifies the types; whether to actually adopt pydantic or dataclass + manual validation is chosen at implementation time), and a violation raises ConfigError, aborting startup (the tool is never silently run with an invalid configuration).
>
> `imgdb config validate` (ch. 10.1) is a thin command that performs only this validation without running a scan or anything else. Inside cli.py it just calls `load_config()`, catches the exception, returns exit code 2 on ConfigError or 0 on success — config.py itself needs no new function for this.

## 12. Test Plan

### 12.1 Unit Tests (per module)

- scan.diff.classify / handle_diff: boundary cases for UNCHANGED/NEW/TOUCHED/MODIFIED, and that handle_diff restores an existing missing row back to active with missing_since set to NULL
- db.metadata: duplicate detection (the logic in ch. 5) via insert_file + find_by_content_hash
- db.metadata.sweep_missing: a file no longer present on disk transitions to missing and missing_since is recorded. A file skipped by an extension filter, etc. is never mistakenly judged as missing
- db.metadata.promote_canonical: after a canonical handoff, every duplicate row that belonged to the old canonical now has its canonical_file_id pointing at the new canonical
- thumbnails.db: `INSERT OR IGNORE` for the same content_hash is idempotent (a retry scenario)
- files_fts: after an INSERT/UPDATE/DELETE on files, files_fts's search results stay consistent via the triggers
- vectorindex.iter_reconstruct: returns every row exactly once across chunks with no gaps or duplicates, and bulk reconstruction via reconstruct_batch() gives the same result as one-by-one reconstruct() calls (for each of the Flat/HNSW/IVF-PQ backends)
- vectorindex.migrate: after migrating Flat→HNSW→IVF-PQ on a small (around 1,000-row) dataset, sample query results for every row match before and after the migration
- pipeline.writer.maybe_checkpoint: the checkpoint threshold scales proportionally to the current vector count, and every_n_vectors acts as a floor at small scale
- ops.volume.get_volume_guid / list_mounted_drives: for an actually existing drive letter, returns a string of the form `\\?\Volume{GUID}\`; returns None for a letter that doesn't exist
- ops.maintenance.confirm_delete: with execute=False (the default), merely enumerates the targets and changes none of db/thumb_db/index
- ops.maintenance.delete_drive / confirm_delete: if an exception occurs partway through chunked processing, only that chunk's DB changes are rolled back, and the deletions from earlier chunks are preserved. Vector deletion is batched together across a chunk
- ops.backup.run_backup: after a Tier 1 run, the dest-side metadata.db has identical content to the original metadata.db (verifying the VACUUM INTO result). Backup does not fail even while a scan is running (holding file locks). Succeeds even if the destination path contains a single quote
- ops.backup.run_backup: **running backup run a second time against the same dest after a successful first run also succeeds** (able to overwrite the first run's output). Also succeeds, clearing a pre-existing `.tmp` file first (simulating a previous interruption), before running
- ops.share.publish_share (Basic Design ch. 21): after running, `dest/db/metadata.db`, `dest/db/thumbnails.db`, and `dest/index/` have identical content to the source ssd_root's. Confirming the output directory layout matches `ssd_root` itself (`db/`, `index/`), unlike run_backup()'s output (written flat, directly under dest). A second and later run against the same dest also succeeds (confirming the same tmp + os.replace approach as run_backup)
- ops.share.claim_seq (Basic Design ch. 21.4): if the target `history/<seq>.json` does not exist, creation succeeds and returns True. If it already exists, returns False without changing anything (the existing file's content is left unchanged)
- ops.share.check_and_merge (Basic Design ch. 21.4): confirming the diff computation uses only a comparison against `checkout_baseline_files`/`checkout_baseline_drives`, never `scan_sessions` (including that change types other than scanning — a `confirm-delete` state change, a canonical handoff — are also correctly captured as diffs). When `sync_state.base_seq` equals the current max version number in `dest/history/`, returns `action="publish"`. When my own diff's content_hashes don't overlap the newer publishes' content_hashes, returns `action="merge"`. When some overlap, returns `action="partial_merge"` with only the overlapping portion in `conflicting_hashes`, and the non-overlapping portion is actually published/merged. When my entire diff overlaps, returns `remaining_empty=True` and nothing is written to the shared destination
- ops.share.check_and_merge's residual cloud-sync conflict: injecting a simulated situation where another process overwrites the same `seq` file's content immediately after `claim_seq` succeeds, confirming the post-`publish_recheck_delay_seconds` re-check detects the difference and that the deterministic `publisher_id`-string comparison always yields the same winner (confirming the result does not change even with the wall-clock order of the two deliberately reversed)
- db.metadata.compute_file_id / compute_drive_id (Basic Design ch. 21.3): the same input (salt=0) always yields the same ID (determinism). Given an input that collides with an existing row, a different ID is computed after changing the salt
- db.metadata.insert_file / register_drive (on a DB already migrated to global IDs, Basic Design ch. 21.3): on a migrated DB, confirming the inserted file_id/drive_id is the result of compute_file_id/compute_drive_id rather than AUTOINCREMENT. Given an input that collides locally, confirming a different ID is assigned after changing the salt and the insert succeeds. On an unmigrated DB, confirming AUTOINCREMENT is still used as before
- ops.idmigrate.migrate_ids (Basic Design ch. 21.3): after migration, the row counts of `files`/`drives` and the mapping from `content_hash` to thumbnail/embedding match what they were before migration. Rows sharing the same `(volume_guid, subpath, rel_path)` are unconditionally migrated to the same file_id (confirming determinism). `canonical_file_id` selection remains consistent after migration under the "smallest new file_id" rule. Injecting a verification failure leaves the old metadata.db and old index completely unchanged
- config.load_config: with `sharing.mode: "readonly"`, confirming `HF_HOME`/`TORCH_HOME` are set to a local-only directory rather than `cfg.models_dir` (under ssd_root), and that no `models/` directory is created under `ssd_root` in this case (while it is still created as before with `mode: "owner"`). Confirming that a value for `sharing.mode` other than `"owner"`/`"readonly"`/`"collaborative"` raises ConfigError, and that `"collaborative"` with a local DB not yet migrated to global IDs also raises ConfigError
- config.resolve_config_path: resolved in the order `--config` (highest priority if given) → `IMGDB_CONFIG` if not given → `.\config.yaml` in the current directory if neither is given. ConfigError if none apply
- config.load_clip_model: GpuNotAvailableError is raised when device="cuda" with torch.cuda.is_available() mocked to False. With device="cpu", the same condition does NOT raise and only logs a warning while continuing. When model.clip.name/pretrained is a combination not in open_clip.list_pretrained(), ConfigError is raised without attempting to download the model
- Progress-display rate limiting: no progress line is printed for an update interval under 200 items, or a time interval under 2 seconds (preventing excessive output)
- For every command marked ◆ in ch. 10.1, `--format json` output matches the schema in ch. 10.3 (key coverage and types). Without `--format` given, output stays in the traditional table form
- `imgdb config validate`: for a valid config.yaml, returns exit code 0 and `{"valid": true}`; for an invalid value (e.g. flat_max_vectors >= hnsw_max_vectors), returns exit code 2 and JSON containing the error detail. This validation alone writes nothing at all to the DB/index on the SSD
- ops.lock.acquire_exclusive_lock: a second attempt to acquire the lock for the same ssd_root (simulating another process) raises `AlreadyRunningError` without waiting. After the first lock is explicitly released (or that process ends), a second acquisition succeeds
- ops.relocate.relocate_ssd_root: `RelocationError` is raised, and neither the source nor dest is modified, when dest is non-empty and contains a file other than the `.imgdb_relocating`/`.imgdb_relocated_ok` markers, when dest is the same path as ssd_root, or when dest's free space is smaller than the source's total size
- ops.relocate.relocate_ssd_root: mocking a failure of either `PRAGMA integrity_check` or a vector_count mismatch on the dest side after the copy finishes results in `RelocationError` (exit code 1), and config.yaml is not rewritten
- config.write_config: injecting an exception mid-write leaves only the tmp side incomplete; the existing config.yaml itself is unchanged (os.replace's atomicity)

### 12.2 Integration Tests

- The full cycle of a full scan → thumbnail/embedding generation → search, using 10–100 synthetic images
- Confirming resumability (Basic Design ch. 8.3's resumability guarantee) via processing interruption (killing the process) → restart → incremental scan
- Confirming the skip behavior for duplicate files (the same content_hash placed at different paths)
- Confirming that setting a canonical row to deleted while another active duplicate row remains does not lose its assets (thumbnail/embedding)
- Confirming maintenance check-consistency's behavior with one of metadata.db/thumbnails.db artificially missing
- Running `imgdb maintenance review-missing` → `confirm-delete` (without --yes) → `confirm-delete --yes` in sequence, confirming nothing changes on the dry run and the transition to deleted happens only after running with --yes
- Running `imgdb drives delete` (without --yes) → `drives delete --yes` in sequence, confirming that the target drive's files/scan_sessions/drives rows are physically deleted. Confirming that if a duplicate file on another drive referenced the deleted drive's canonical row, that duplicate file's assets are not lost even after the deletion
- Confirming that running a scan concurrently in a separate process right after `imgdb backup run --tier all` does not error out (confirming VACUUM INTO's non-exclusivity)
- Running `imgdb backup run --dest <path> --tier all` twice in a row against synthetic data, confirming both runs succeed with exit code 0
- Terminating a running `imgdb backup run` process with `taskkill /F`, then re-running against the same `--dest`, confirming the leftover `.tmp` file is automatically erased and the run starts over from scratch and completes successfully
- On a machine with no GPU (or CUDA disabled), running scan/search text/image/similar with `device: "cuda"` still set, confirming exit code 5 and the GpuNotAvailableError message is shown. Confirming that changing to `device: "cpu"` on the same machine finishes successfully (if slowly)
- Running `imgdb status` from a separate process while a scan is running, confirming scan_sessions' progress (files_seen, etc.) can be read (confirming the machine-oriented progress-polling path)
- Confirming that running `imgdb scan`/`imgdb index migrate`/`imgdb maintenance confirm-delete --yes`/`imgdb drives delete --yes` from a separate process against the same drive (or a different drive) while `imgdb scan` is running immediately fails with exit code 6, and has no effect at all on the first scan's faiss index/vectors.wal
- Confirming that terminating a running `imgdb scan` process with `taskkill /F` (a forced kill, not Ctrl+C), then immediately re-running `imgdb scan` against the same ssd_root, does not hit a lock conflict (the OS has already released the lock) and resumes normally as an incremental scan
- Confirming that running `imgdb scan` from a separate process while `imgdb backup run --tier all` is running is still not blocked, as before
- Running `imgdb config relocate-ssd --dest <an empty folder>` against synthetic data, confirming that after the copy finishes, `imgdb status` pointed at dest via a new `--config` returns the same count as before the migration, and the source folder remains unchanged
- Terminating a running `imgdb config relocate-ssd` process with `taskkill /F`, then re-running against the same `--dest`, confirming the leftover incomplete copy is automatically erased, the run starts over from scratch, and ultimately completes successfully, with the source intact throughout
- Confirming that sending a single `Ctrl+C` to a running `imgdb config relocate-ssd` process does not stop it, but a second one within a short time safely aborts it with exit code 3, leaving no incomplete copy at dest
- Confirming that running `imgdb scan` against the same ssd_root from a separate process while `imgdb config relocate-ssd` is running immediately fails with exit code 6 — and likewise the other way around, running `imgdb config relocate-ssd` while `imgdb scan` is running also results in exit code 6
- (Basic Design ch. 21) For a config.yaml with `sharing.mode: "readonly"`, confirming that each write command (drives register/rename/delete, scan, maintenance confirm-delete/gc-thumbnails/migrate-ids, index migrate, config relocate-ssd, share publish) is immediately rejected with exit code 7, with no change at all to the DB, faiss index, or config.yaml. Confirming `drives list`, `search *`, `maintenance check-consistency`/`review-missing`, `backup run`, `index status`, `status`, `licenses`, and `config validate` all still run normally against the same config.yaml
- (Basic Design ch. 21) After the owner runs `imgdb share publish --dest <shared destination>`, confirming that `imgdb status`/`imgdb search text ...` run with a `sharing.mode: "readonly"` config.yaml whose `paths.ssd_root` points at `<shared destination>` match the owner's count/search results at the time of publishing
- (Basic Design ch. 21.4, two-person non-conflicting scenario) Starting from the same DB already migrated to global IDs, create two `"collaborative"` profiles A and B via `share checkout`. A adds new files **to a drive B never touches** and runs `share publish`; B then adds new files **to a different drive A never touched** and runs `share publish`. Confirming B's publish succeeds with exit code 0, and the resulting auto-merged shared destination contains both A's and B's new files (no file_id/drive_id collision)
- (Basic Design ch. 21.4, partial-conflict scenario) A and B both check out from the same base via `share checkout`. A adds new files **to a drive of its own**; B adds new files **to a different drive A never touched, and also changes the state of an existing file A also changed** (e.g. `confirm-delete`). Both then run `share publish`. Confirming whichever publishes first succeeds with exit code 0. The one that publishes later exits with code 3, but **B's new-drive addition is published/merged normally** and reflected at the shared destination; only the conflicting existing file is listed as "not incorporated," and B's local row for it is left unchanged (it gets overwritten on the next checkout). Confirming neither the shared destination nor either side's local DB ends up in an inconsistent state
- (Basic Design ch. 21.4, full-conflict scenario) A and B both check out from the same base via `share checkout`. **Both independently change only the state of the same file**, then both run `share publish`. Confirming the one that publishes later exits with code 3 and nothing is written to the shared destination (no version number is claimed, since nothing remains to publish after exclusion)
- (Basic Design ch. 21.4, checkout-race scenario) A and B both run `share checkout` against the same empty shared destination (no history yet) at nearly the same time. Confirming one of them succeeds in claiming version 1 and completes the switch to `"collaborative"` mode, while the other detects the claim_seq failure, automatically redoes the copy using the successful side's published snapshot as the base, and then likewise completes the switch to `"collaborative"` mode (neither side's local DB ends up claiming a different "version 1")
- (Basic Design ch. 21.3) Running any command against a profile with `sharing.mode: "collaborative"` set but whose local DB has not been migrated to global IDs is rejected with exit code 2 and a ConfigError message directing the user to run `imgdb maintenance migrate-ids`. Confirming `share checkout` succeeds on the same profile after running `migrate-ids`
- (Basic Design ch. 21.3) On a `"collaborative"` profile already migrated to global IDs, running `scan` against a new file deliberately rigged to collide in file_id with an existing, unrelated file confirms that a different file_id is assigned after recomputing with a changed salt, and the scan itself completes successfully

### 12.3 Acceptance Testing (operationalizing Basic Design ch. 15)

- Run a full scan with the Phase 1 implementation against the current dataset (about 1.6 million images)
- Run `imgdb search similar` against 20–30 pairs of similar images chosen by the user, and record whether the matching image lands within the top 20 results (assuming English-keyword search; the default model is not optimized for Japanese text, so acceptance judging on Japanese-language queries is out of scope)
- Pass if 80% or more (16–24 or more of the pairs) meet the condition. If not, switch the CLIP model to ViT-L/14 and retry

## 13. Phase 1 Implementation Order

Lays out Basic Design ch. 17's effort estimate (roughly 14 person-days in total for Phase 1) as an implementation order based on dependencies.

```mermaid
flowchart LR
    Z["⓪ pyproject.toml<br/>(entry point)"] --> A["① config.py + db/schema.sql<br/>+ db/metadata.py + ops/volume.py"]
    A --> B["② scan/walker.py<br/>+ diff.py (including handle_diff)"]
    B --> C["③ pipeline/reader.py<br/>+ features.py"]
    C --> D["④ vectorindex/flat_backend.py<br/>+ embedding.py + writer.py"]
    D --> G["⑤ ops/maintenance.py<br/>+ ops/backup.py + ops/lock.py<br/>+ ops/relocate.py"]
    G --> E["⑥ search/*.py<br/>+ cli.py (wiring up every subcommand)"]
    E --> F["⑦ Integration testing<br/>→ acceptance testing"]
```

- ⓪ pyproject.toml (the entry-point definition from ch. 10.0; running `pip install -e .` early lets `imgdb --help` be used to spot-check progress throughout)
- ① config.py (including resolve_config_path/load_clip_model) + db/schema.sql (including triggers) + db/metadata.py + ops/volume.py (the foundation; implemented together since db/metadata.resolve_drive_root depends on ops/volume.list_mounted_drives)
- ② scan/walker.py + diff.py (including handle_diff; depends on ①. At this point the CLI's equivalent of a scan --dry-run already works)
- ③ pipeline/reader.py + features.py (confirming thumbnail/phash/exif work with no CLIP involved)
- ④ vectorindex/flat_backend.py + pipeline/embedding.py (the lightweight EmbeddedItem, GPU check via load_clip_model) + writer.py (integrates the write order from ①②③ plus scan_sessions progress-counter updates with GPU inference)
- ⑤ ops/maintenance.py + ops/backup.py + ops/lock.py + ops/relocate.py (implemented against the db/thumb_db/vectorindex assembled in ④; since ops/lock.py and ops/relocate.py assume they are called from cli.py's scan/index migrate/maintenance confirm-delete/config relocate-ssd handlers, wiring them up as CLI subcommands happens together in ⑥. ops/relocate.py also depends on write_config(), so it is implemented alongside ①'s config.py)
- ⑥ search/*.py (including query normalization, SearchResult/--format json output) + cli.py (wires up every subcommand here — search/export/maintenance/backup/index/status/config validate/config relocate-ssd — implementing the common `--format table|json` handling for ◆-marked commands. The handlers for scan/index migrate/maintenance confirm-delete --yes/config relocate-ssd wrap the body of their processing in ops.lock.acquire_exclusive_lock())
- ⑦ Run integration testing (ch. 12.2) → acceptance testing (ch. 12.3)

## 14. Next Steps

Based on the content of this detailed design document, Phase 1's implementation (① through ⑥ above) is complete. What remains is ⑦ integration testing → acceptance testing (a trial run with real data).

## Change Log

This chapter records what changed in each revision and why; the current specification is always in the body of chapters 1 and onward.

- **Rev.1**: Initial version.
- **Rev.2**: A third-party review from the perspective of an experienced programmer/software engineer resolved 3 Critical items (a conflict between thumbnails.db's write order and when file_id is issued, asset loss on canonical-row deletion, the missing files_fts sync triggers), 2 High items (EmbeddedItem needlessly holding a tensor, peak memory during index migration), and several Medium/Low items (missing_since not being cleared, the hard-coded retention period, the unwritten requirement to normalize query vectors, missing log rotation).
- **Rev.3**: Inspected "does the system, including external tools, behave consistently as a CLI" and finalized CLI packaging (the entry point), the volume_guid resolution method, unattended missing→deleted execution, and turning backup into a CLI subcommand (adding ops/volume.py, ops/maintenance.py, ops/backup.py).
- **Rev.4**: While writing the CLI Manual, it turned out that 3 points were still unsettled — config.yaml's lookup order, the behavior when the GPU is unavailable (a deferred check, GpuNotAvailableError), and the progress-display format (treating scan_sessions as the source of truth) — and they were finalized.
- **Rev.5**: While working through the GUI wrapper design, it turned out that structured output for read-only commands (JSON, the SearchResult schema) and a dedicated config-validation command (`config validate`) were both missing, and they were added.
- **Rev.6**: Inspected from the angle of "resumability after a forced termination, and leftover junk from using external tools," which revealed a risk of orphaned child processes left by the GUI wrapper and faiss index corruption from multiple writes after the GUI restarts, and OS-level exclusive locking (ops/lock.py, AlreadyRunningError) was added to prevent multiple launches.
- **Rev.7**: A safe means of changing the DB storage location (ssd_root) was missing for the case where a trial run begins without an SSD procured yet, and one is procured afterward, so `config relocate-ssd` (ops/relocate.py) was newly introduced. It was designed to atomically switch config.yaml only after the copy completes and is verified, to start over from scratch next time on an interruption, and with a two-stage Ctrl+C guard against accidental mistakes.
- **Rev.8**: `backup run` had a defect, caused by `VACUUM INTO`'s "errors if the output already exists" behavior, where every run after the first successful one would always fail. Since this was a serious problem that broke unattended operation via Task Scheduler, it was changed to a write-to-a-tmp-name-plus-`os.replace` approach.
- **Rev.9**: The concrete means for the GUI to send a "signal equivalent to Ctrl+C" to a write-side subprocess had not been determined through hands-on testing, so the combination of `CREATE_NEW_PROCESS_GROUP` + `CTRL_BREAK_EVENT` and a `signal.SIGBREAK` handler was finalized.
- **Rev.10**: Investigated a report during a trial run that the GUI's progress bar didn't move, which revealed that `scan`'s progress display held no total target file count (the denominator). `scan_sessions.files_total` was added.
- **Rev.11**: Investigated a report during a trial run that the GUI's "abort" button couldn't stop a scan, which revealed that, due to the structure of Python 3.12's Windows venv relay binary (venvlauncher), `CTRL_BREAK_EVENT` was not actually reaching the process holding the SIGBREAK handler (a grandchild process). Switched to a method that directly launches `sys._base_executable` (`imgdb_gui/pyexec.py`).
- **Rev.12**: Since Rev.10's target-file-count counting made the scan body wait until counting finished, counting was moved to a background thread (`count_files_background()`).
- **Rev.13**: In response to three requests — "only an entire drive can be registered," "the display name can't be changed," and "a registration can't be removed" — a `subpath` column was added to `drives` to support per-folder registration, and `drives rename`/`drives delete` were added. Internal references were switched from label-based to drive_id-based.
- **Rev.14**: Investigated a question from the GUI side about what "search failed" means (zero results, or something actually wrong), which revealed that when standard output is pipe-connected, Python defaults to the OS's ANSI code page (cp932), and a file name containing a character cp932 cannot represent would break the entire `--format json` output with `UnicodeEncodeError`. Since this was a serious issue that reproduces almost certainly with multilingual data, it was resolved via `sys.stdout/stderr.reconfigure(encoding="utf-8")` at CLI startup.
- **Rev.15**: Conducted a third-party code review (from the angle of wasted processing, resource waste, and rare-case errors), and resolved a VACUUM INTO SQL syntax error in `backup run` (a destination path containing a single quote), an N+1 query problem in search processing, non-vectorized brute-force pHash comparison, a confusing error when `config relocate-ssd`'s destination is the same as the source, missing validation of `thumbnail.format`, and a Job Object handle leak in the GUI wrapper. Checkpoint frequency, holding the full path set during a scan, the commit frequency during deletion, CLIP model-name validation, redundant inference for dimensionality detection, non-vectorized vector reconstruction, and the GUI's port-selection race at startup were all deferred, since they involve trade-offs against crash resilience, etc., and were recorded as-is.
- **Rev.16**: Addressed each item deferred in Rev.15, under the basic policy of "be robust." Checkpoint frequency now scales with the current count via `vector_index.checkpoint.growth_ratio`, reducing cumulative write volume from O(N²) to O(N). Holding the full path set during a scan became unnecessary by changing `sweep_missing()` to an on-disk-existence-check approach (which also made it semantically more accurate). The deletion processing of `drives delete`/`maintenance confirm-delete` now batches DB commits and vector deletion into 500-row chunks, limiting the reprocessing range on a crash to one chunk. CLIP model-name validation was added inside `load_clip_model()`, checked against `open_clip.list_pretrained()`, without breaking the deferred-import design. Dimensionality detection was de-duplicated by reusing the warmup inference's output, vector reconstruction was vectorized via `reconstruct_batch()`, and the GUI's port-selection race at startup was replaced with a clear error display upon detecting a startup failure (since uvicorn's `fd` approach was judged unusable on Windows).
- **Rev.17**: Investigated an inquiry that "an English keyword search (`beach`) works as expected, but a Japanese keyword (`ビーチ`) gives off-target results." Confirmed on real hardware that the default CLIP model's (ViT-B-32/laion2b_s34b_b79k) text tokenizer is an English-centric BPE, and feeding it Japanese splits it into byte fragments with no meaning, so there is no learned correspondence with image embeddings, producing off-target results. Judged this to be a known constraint stemming from model choice rather than a code defect, and adopted the policy of assuming English-keyword search (switching to a multilingual model was deferred, since it would be a large-scale change requiring re-embedding the entire image collection). Also re-reviewed the whole document, consolidating the per-revision background explanations that had been left in the body into this chapter (Change Log), and tidying the body to describe only the current specification. In the process it turned out that ch. 8.2's `sweep_missing()` interface description had not kept pace with Rev.16's implementation (the on-disk-existence-check approach) and was left with the old signature (`seen_file_ids: set[int]`); this was corrected.
- **Rev.18**: Investigated a report that "the target-count measurement seems to have gotten confused, maybe from repeated interrupt/resume cycles — the scan keeps running even after progress hits 100%." Fixed two defects in `count_files_background()` (ch. 8.3): the counting thread, upon receiving a stop signal (scan completion or interruption), returned immediately without performing the one final update of `files_total` with the latest count reached up to that point; and if the counting thread exited via an exception (e.g. a transient SQLite lock conflict), `files_total` would stop being updated from then on and remain stuck at its old, too-low value. The latter shows up as a symptom where `files_seen` (which keeps increasing, independent of the counting thread, as the scan body actually processes files) eventually overtakes the stalled `files_total`, making the progress percentage stick at 100% while the scan is actually still incomplete. On an exceptional exit, `files_total` is now reset to NULL instead of leaving the stale value, so both the GUI and the CLI revert to a "counting..." display. Also changed the GUI wrapper's progress display to show three separate figures: "progress" (`files_added + files_updated`), "skipped" (`files_skipped`, the count that only needed re-confirming because it was already scanned before the resume), and "total target" (`files_total`) (see the GUI Wrapper Design document).
- **Rev.19**: In response to a request for "an option to list the name, version, and license type of the external tools in use, fetched from the tools themselves each time rather than a fixed list," added `imgdb licenses` (ops/licenses.py in ch. 8.7, ch. 10.1, ch. 10.3). Targets every package currently installed in the Python environment via `importlib.metadata` (not limited to pyproject.toml's direct dependencies — also including indirect dependencies such as torch and numpy), fetching the name, version, and license at run time each time (no fixed list is kept in the source). Also added an "Info" screen to the GUI wrapper (see the GUI Wrapper Design document), displaying the same `imgdb licenses --format json` result.
- **Rev.20**: Re-checked against the implementation and fixed places where the body had been written ahead of the implementation and never updated: corrected ch. 8.1's `VectorIndexCheckpointConfig` defaults to match the implementation (`every_n_vectors=5000`/`every_seconds=300.0`, the same as Basic Design ch. 10); removed the nonexistent `drives` field from `AppConfig` and noted that registered drives are managed in metadata.db; added the `volume_serial`/`notes` columns to ch. 3's `drives` table DDL and dropped the NOT NULL constraints on `label`/`last_seen_at` to match the implementation (`schema_metadata.sql`); corrected ch. 8.2's `register_drive` argument order to match the implementation (`volume_guid, label, capacity_bytes, subpath=""`); noted that ch. 8.5's index-migration verification only checks the count match and that sample-query comparison is not implemented; removed the `last_scan` key — which is not actually output — from ch. 10.3's `status --format json` example; and added exit codes 1 (Ctrl+C abort) and 2 (--drive/--drive-id not registered) for `scan`, and exit code 2 for `search` (image failed to load), to ch. 10.1's exit-code table.
- **Rev.21**: In response to a request to "make it usable as-is on an English-language Windows environment too," introduced a display-language-switching mechanism (`imgdb/i18n.py`) and added `--lang {en,ja}` (default `en`) as a global option (ch. 10.1). The same option was also added to the GUI wrapper (`imgdb_gui/app.py`, Rev.17), sharing the same `imgdb.i18n` module.
- **Rev.22**: In response to a request to "switch DBs between personal and work use (per client), and be able to point the DB's storage location at a shared drive/cloud storage to share it with other people" (Basic Design ch. 21, Phase5, planned), added the detailed design. **This revision is a finalized policy only; nothing has been implemented yet.** Added `SharingConfig` (`mode: "owner"|"readonly"`) to config.py; when `"readonly"`, HF_HOME/TORCH_HOME are redirected to a local-only directory rather than under ssd_root (ch. 8.1). Introduced `ReadOnlyModeError` (exit code 7), judged centrally by `main()` before processing starts for any write subcommand (drives register/rename/delete, scan, maintenance confirm-delete/gc-thumbnails, index migrate, config relocate-ssd, and the newly added `share publish`) (ch. 9, ch. 10.1). Added `publish_share()` to a new `ops/share.py`, reusing the existing `ops/backup.py`'s atomic-write helpers to write a snapshot in the same directory layout as `ssd_root` (`db/`, `index/`) to the shared destination (ch. 8.7). This is an independent command from the existing `backup run` (a disaster-recovery backup, written flat directly under dest), with a different purpose and output layout, so as not to affect the existing weekly Task-Scheduler operation. Added the `sharing.mode` validation rule to ch. 11 and added test cases to ch. 12. See GUI Wrapper Design Rev.21 for the GUI-side details.
- **Rev.23**: In response to a request to revisit Rev.22's "single fixed owner, others read-only" model so that "multiple people can take turns updating it" (Basic Design ch. 21 Rev.7, planned), extended `SharingConfig.mode` to a 3-valued type by adding `"collaborative"` (ch. 8.1). Under `"collaborative"`, a profile connects to a shared destination separately via `sharing.shared_dest`, and a new `sync_state` table (`shared_dest`, `base_seq`, `publisher_id`) in the local `metadata.db` tracks the version number of the most recent checkout/publish. Added `checkout_share()`/`check_and_merge()` to `ops/share.py` and extended `publish_share()` with optimistic concurrency control: right before publishing, it checks the shared destination's append-only publish history (`history/`), publishes if there is no conflict, auto-merges if the only changes are disjoint file/drive additions, and otherwise discards its own update when a state change genuinely conflicts (ch. 8.7, exit code 3). To make this auto-merge safe, finalized a plan to replace the locally sequential `file_id`/`drive_id` with globally deterministic hash values computed from `volume_guid`, relative paths, etc., and added `imgdb maintenance migrate-ids` (`ops/idmigrate.py`) to migrate existing DBs with no re-scan required (ch. 8.7, ch. 10.1). Added validation rules for `"collaborative"` mode to ch. 11 (requiring `shared_dest`, requiring migration to global IDs), and added integration tests covering a two-person conflict scenario to ch. 12. **This revision, too, is a finalized policy only; nothing has been implemented yet.** See GUI Wrapper Design Rev.22 for the GUI-side details.
- **Rev.24**: Following a third-party review from the perspective of an experienced project-management professional (Basic Design ch. 21 Rev.8), revised Rev.23's implementation plan as follows. **This revision, too, is a finalized policy only; nothing has been implemented yet.** (1) Moved collision detection (salt recomputation) out of the migration tool's own special-cased logic into shared functions `compute_drive_id`/`compute_file_id` in `db/metadata.py`, used uniformly by a migrated DB's `register_drive`/`insert_file` (ch. 8.2) and by `migrate_ids` (ch. 8.7), making it a standing mechanism. (2) Unified the pre-publish diff computation — previously left as an undecided either/or between "aggregating `scan_sessions`" and "comparing against a local baseline snapshot" — on comparison against lightweight baseline tables, `checkout_baseline_files`/`checkout_baseline_drives` (ch. 8.1, thumbnails.db is not duplicated). (3) Changed the publish history (`history/`) from a single append-only log to one exclusively-created file per version number, consolidated into the new `claim_seq()` (ch. 8.7). Also removed the special case for `checkout_share()`'s "first participant" decision, unifying it onto the same path (claiming version 1 via claim_seq), eliminating the test-and-set-like race window that had remained at checkout. (4) Changed `check_and_merge()`'s conflict resolution to an actual partial merge (`action="partial_merge"`) that uses `conflicting_hashes`: only the overlapping `content_hash` values are excluded, and the rest is published/merged (nothing is published only when the entire diff overlaps). (5) Changed the tie-break for the residual conflict (for cloud-sync folders) in finalizing a version number, from a wall-clock value such as `published_at` to a deterministic criterion such as comparing `publisher_id` strings. (6) Made the wait before the post-publish re-check an explicit config.yaml setting, `sharing.publish_recheck_delay_seconds` (default 10.0 seconds, ch. 8.1/ch. 11). Updated ch. 9's and ch. 10.1's description of exit code 3, and ch. 12's test plan, to match all of the above. See GUI Wrapper Design Rev.24 for the GUI-side details.
- **Rev.25**: Completed the imgdb package (CLI core) implementation based on the policy finalized in Rev.22-24. Removed every "planned"/"not yet implemented" marker throughout this chapter (ch. 3's schema, ch. 8.1, ch. 8.2, ch. 8.7, ch. 9, ch. 10.1, ch. 11, ch. 12), rewriting it to describe the now-implemented specification. During implementation, two points changed from the body's stated policy: (1) `claim_seq()` (ch. 8.7) had been specified in ch. 21.4 and as of this chapter's Rev.24 as "write to a temp file, then attempt `os.replace`," but since a rename does not guarantee the "fail if it already exists" exclusivity needed here, it was changed to a direct `os.open(path, os.O_CREAT|os.O_EXCL|os.O_WRONLY)` creation (ch. 8.7). (2) An implementation review found that `migrate_ids()` (ch. 8.7) failed to include `vectors.wal` (the write-ahead log holding not-yet-checkpointed vectors; `scan/runner.py` replays this only at the start of the next `scan`) in the migration when the prior `scan` had been interrupted before its index checkpoint; this was fixed by replaying the WAL into the old index before `iter_reconstruct`, and truncating it once the migration succeeds (ch. 8.7). Also added the following implementation details that the body had omitted: `checkout_share()`'s signature requires a `config_path` argument (the path to the caller's own config.yaml), the `MergeDecision` dataclass's definition (`claimed_seq`, `publish_file_ids`, `publish_drive_ids`), the actual write-out procedure for collaborative mode (the "scratch merge," `_write_merged_snapshot()`), and `_rewrite_index_file_path()`, which rewrites `vector_index_state.index_file_path` after a snapshot is copied to a different directory (all in ch. 8.7). Added 23 new tests (`tests/test_global_ids.py`, `tests/test_idmigrate.py`, `tests/test_sharing_config.py`, `tests/test_share.py`, `tests/test_cli_sharing.py`) and confirmed the full test suite, including the existing tests, passes. The GUI wrapper side (GUI Wrapper Design, chapter 12) is out of scope for this revision and remains not started. See Basic Design Rev.9 and CLI Manual Rev.15.
- **Rev.26**: Addressed requests to "also show the file's full path in search results" and to "let metadata search filter by the image's width/height in pixels and by file size, each with an independent at-least/at-most bound." Added `MetadataDB.resolve_full_path(drive_id, rel_path, cache=None)` (ch. 8.2), which returns an absolute path string only when `resolve_drive_root` can determine that the drive/folder is currently connected (None otherwise; callers fall back to showing rel_path + drive_label). Added `size_bytes` and `full_path` to `SearchResult` (ch. 8.6); `_to_result()` caches `full_path` per search the same way it already does for `drive_label_cache` etc., to avoid an N+1 query problem. Added `--width`/`--height`/`--size` (`--size` in bytes) to `search meta` (ch. 10.1). Each takes a range expression (`cli.py`'s `_parse_range_expr`, validated with a regex): a single condition (`">=72"`), or two conditions joined by `and` (rows satisfying both — inside a range, e.g. `">=72 and <=144"`) or `or` (rows satisfying either — outside a range, e.g. `"<=72 or >=144"`, which `and` cannot express — this is why the GUI's at-least/at-most dropdown also offers `or`). The new `_range_condition()` in `run_meta_search()` (ch. 8.6) converts this into SQL (`op1`/`op2` are restricted by the regex to exactly `">="`/`"<="`, so embedding them directly in the SQL string carries no injection risk). This was first implemented as `--width-min`/`--width-max` (AND-only), but user feedback reported that there was no way to express "outside a range" and that the two plain boxes were confusing about which meant at-least vs. at-most, so it was replaced with the range-expression design within this same revision (a CLI flag change, superseding the implementation as of GUI Wrapper Design Rev.27). Also fixed a bug where `run_meta_search()` silently ignored the other filters (`--camera`/`--after`/`--before`/`--drive-label`) whenever `--name` (name_like) was given — the user-facing copy had always claimed these could be combined, so this was treated as an implementation defect — so that name_like now combines with every other filter via AND. See GUI Wrapper Design Rev.27 for the GUI-side details.
