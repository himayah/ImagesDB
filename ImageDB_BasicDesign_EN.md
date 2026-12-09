# External HDD Image Management / Similarity Search System — Basic Design Document (Rev.14)

[Japanese version](./ImageDB_BasicDesign.md)

Basic design document for a similarity-search system built on a thumbnail cache + feature-vector DB. Based on the results of in-the-field verification (a walking skeleton). For past deliberations and the background behind each decision, see the "Change Log" at the end of this document.

---

## 1. Requirements

1. Images can still be found from the thumbnail list even after the external HDD is disconnected.
2. Image feature vectors are stored in a DB so that visually/content-similar images can be searched (semantic similarity search).
3. Images are added continuously, and the collection is expected to grow to **over 10 million images** across **multiple external HDDs**.
4. Thumbnails and feature vectors are stored in a DB on the external SSD, while the original images (full size) remain on the HDD (so browsing/search still work after disconnection).

## 2. Assumed Environment (verified in the field)

| Item | Details |
|---|---|
| OS | Windows 11 Pro 64-bit (10.0.26300) |
| GPU | NVIDIA RTX 4080, VRAM 16,376 MiB, CUDA recognized (confirmed working via torch with CUDA 12.1 series) |
| RAM | 32 GB (8 GB × 4) |
| Python | 3.12.0 / pip 26.2.1 |
| Installed | torch 2.5.1+cu121, torchvision 0.20.1+cu121, open_clip_torch, faiss-cpu 1.16.0, imagehash, blake3, numpy, pillow |
| Disk | About 85 GB free on the C: drive (after package installation). Both the external HDD and SSD are connected via USB 3.0 |

**Design constraint**: The DB, vector index, and model cache all live on the external SSD. The HuggingFace Hub / torch model cache locations (which default to the C: drive) are redirected to the SSD via environment variables (`HF_HOME`, `TORCH_HOME`).

**Commands that require a GPU**: Only `scan` and `search text/image/similar` (which involve CLIP inference) actually use the GPU (CUDA). `drives`/`maintenance`/`backup`/`index status`/`search dup`/`search meta`/`status` do not use CLIP and work fine on a machine without a GPU (checked lazily, right before the model would be loaded; see Detailed Design §8.1, §9).

## 3. Chosen Tools/Libraries (feasibility confirmed)

| Role | Tool | Verdict / Notes |
|---|---|---|
| Image decoding | Pillow (CPU) | torchvision's GPU nvJPEG decoding is deprecated as of v0.29 and its Windows behavior is unconfirmed, so it was not adopted. The bottleneck is HDD I/O, so the impact is small |
| Approximate duplicate detection | imagehash (pHash/dHash) | Pure-Python implementation, no issues. Brute-force Hamming-distance search was confirmed in the field at about 34 ms even at a scale of 10,000,000 items (§18) |
| File-identity hash | **BLAKE3 (final)** | Installation and hash computation on Windows confirmed in the field. Finalized as the content_hash algorithm |
| Feature extraction | open_clip_torch (ViT-B-32, laion2b_s34b_b79k) | GPU inference confirmed working in the field (steady-state 2,300–2,480 images/sec, §18). Requires CUDA builds of torch/torchvision separately. This model's text tokenizer is an English-centric BPE, so text search in unsupported languages such as Japanese gets split into meaningless byte fragments, greatly reducing accuracy (a known limitation; see Detailed Design §8.1) |
| Vector search (ANN) | **faiss-cpu (final)** | faiss-gpu is not supported on Windows, so it was not adopted. HNSW memory/speed were measured in the field (§13, §18). The GPU is used solely for CLIP inference |
| ANN alternative candidate | usearch | A Windows wheel exists; kept as a lightweight alternative on hold. faiss-cpu is the default |
| Metadata/thumbnail DB | Standard sqlite3 (BLOB column) | No additional installation needed; part of the standard library |
| Vector search helper | sqlite-vec (not adopted) | The developers explicitly state it is "brute-force only, no ANN support." Unsuitable at a scale of 10 million images, so it was dropped in favor of faiss-cpu alone |
| EXIF reading | Pillow.ExifTags (basic) + pyexiv2 (advanced) | Pillow is sufficient for the basics; pyexiv2 is added only if XMP/IPTC support is needed |

## 4. System Architecture (Pipeline)

The bottleneck is HDD I/O (effective 60–120 MB/s). GPU inference (CLIP ViT-B/32) reached a measured steady-state of 2,300–2,480 images/sec in the field (§18), so running it in parallel with I/O has almost no effect on overall time. To preserve a single pass (each file is read exactly once to complete all processing), a producer-consumer multi-stage pipeline is adopted.

```mermaid
flowchart LR
    SC["Scanner/Diff"] -->|"Q1: path+stat"| RD["Reader<br/>(1 thread, sequential HDD reads)"]
    RD -->|"Q2: raw bytes<br/>maxsize=50"| FW["FeatureWorker ×N<br/>decode→thumbnail→pHash→EXIF→CLIP preprocessing"]
    FW -->|"Q3: maxsize=256"| EW["EmbeddingWorker<br/>(1, GPU, batched inference)"]
    EW -->|"Q4: maxsize=1000"| WR["Writer<br/>(1, SQLite + faiss + WAL)"]
```

- **Reader**: HDD access runs sequentially on a single thread (concurrent random access would degrade HDD throughput). This is the only place that reads files (the key to keeping a single pass)
- **FeatureWorker**: Performs everything from decoding through CLIP preprocessing on a single decode result. Starts with a ThreadPoolExecutor; can switch to a ProcessPoolExecutor if CPU-bound
- **EmbeddingWorker**: Loads the open_clip model once at startup and runs GPU inference in batches (128 items, or whichever comes first after a 200ms wait). The first call is a slow cold start (measured at about 150 ms/batch), so a few warm-up batches run at startup (discovered from the measurements in §18). If `device: "cuda"` is set but the GPU is unavailable, this is detected right before the model would be loaded (lazy-check design; see Detailed Design §8.1, §9)
- **Writer**: A single thread that centralizes all writes to SQLite and faiss (simplifying contention/ownership). It also updates the progress counters (scan_sessions) here

All queues have a maxsize set, using backpressure to prevent unbounded memory growth.

## 5. Module Structure (draft)

```text
pyproject.toml         # [project.scripts] imgdb = "imgdb.cli:main" (Detailed Design §10.0)
imgdb/
├─ config.py          # Loads config.yaml, sets HF_HOME/TORCH_HOME (import order matters)
├─ cli.py             # argparse subcommands
├─ i18n.py            # English/Japanese display-message switch (--lang, default en; Detailed Design §10.1)
├─ db/
│   ├─ metadata.py    # CRUD for drives/files/scan_sessions/vector_index_state, global-ID
│   │                 # computation (compute_drive_id/compute_file_id), sync_state,
│   │                 # checkout_baseline_*, and caption-related CRUD (§21/§22, Phase5/6)
│   ├─ thumbnails.py  # CRUD for thumbnails.db (separate file)
│   ├─ schema_metadata.sql    # DDL for metadata.db
│   └─ schema_thumbnails.sql  # DDL for thumbnails.db (kept in a separate file from metadata.db)
├─ scan/
│   ├─ walker.py      # Walking, volume_guid resolution (handles drive-letter changes)
│   ├─ diff.py        # size/mtime diff detection, content_hash re-verification
│   └─ session.py     # scan_sessions progress/resume
├─ pipeline/
│   └─ queues.py / reader.py / features.py / embedding.py / writer.py
├─ vectorindex/
│   ├─ flat_backend.py    # Phase1: faiss.IndexFlatIP (exact search, up to ~1M)
│   ├─ hnsw_backend.py    # Phase3: faiss.IndexHNSWFlat (1M–5M)
│   ├─ ivfpq_backend.py   # Phase4: faiss.IndexIVFPQ (5M+)
│   └─ wal.py             # vectors.wal append/replay/truncate (shared by all backends)
├─ search/
│   └─ query.py / vector_search.py / meta_search.py / phash_search.py
├─ caption/
│   └─ describe.py    # Japanese image captioning via a VLM (§22, Phase6)
├─ ops/                # Drive identification, maintenance, backup, sharing (Detailed Design §8.7)
│   ├─ volume.py       # volume_guid resolution via ctypes (no extra package, no admin rights needed; verified in the field)
│   ├─ maintenance.py  # review_missing / confirm_delete / delete_drive (no interactive prompts, dry-run by default)
│   ├─ backup.py       # run_backup (online backup via SQLite VACUUM INTO)
│   ├─ lock.py         # OS-level exclusive lock preventing multiple concurrent instances (Detailed Design §8.7)
│   ├─ relocate.py     # ssd_root migration (Detailed Design §8.7)
│   ├─ share.py        # publish_share/checkout_share/check_and_merge (multi-person sharing, §21, Phase5)
│   ├─ idmigrate.py    # migrate_ids (migrates local sequential IDs to global IDs, §21.3, Phase5)
│   └─ licenses.py     # Lists the name/version/license type of each dependency used (Detailed Design §8.7)
└─ ui/
    └─ html_export.py  # Exports a thumbnail list of search results as HTML
```

> Per the phased-delivery plan in §16, the vector index starts as a three-stage Flat→HNSW→IVF-PQ design rather than HNSW from day one (details in §13).

## 6. DB Schema

The metadata DB (metadata.db) and thumbnail DB (thumbnails.db) are kept as separate files (to avoid I/O contention between BLOB access and metadata updates, and to keep backup units separate). Both DBs require `PRAGMA journal_mode=WAL;`.

```mermaid
erDiagram
    DRIVES ||--o{ FILES : "drive_id"
    DRIVES ||--o{ SCAN_SESSIONS : "drive_id"
    FILES ||--o{ FILES : "canonical_file_id (self-reference)"
    FILES ||--o| THUMBNAILS : "content_hash (separate DB file, logical reference)"
    DRIVES {
        int drive_id PK
        string volume_guid
        string subpath
        string volume_serial
        string label
        int capacity_bytes
    }
    FILES {
        int file_id PK
        int drive_id FK
        string rel_path
        string content_hash
        int canonical_file_id
        string phash
        string status
        string missing_since
        int vector_synced
        string caption_ja
    }
    SCAN_SESSIONS {
        int session_id PK
        int drive_id FK
        string scan_type
        string status
        int files_total
    }
    VECTOR_INDEX_STATE {
        string index_name PK
        string index_type
        int last_synced_vector_id
    }
    THUMBNAILS {
        string content_hash PK
        string format
        blob data
    }
```

```sql
-- metadata.db
CREATE TABLE drives (
    drive_id        INTEGER PRIMARY KEY AUTOINCREMENT,
    volume_guid     TEXT NOT NULL,           -- \\?\Volume{GUID}\ (a permanent identifier independent of drive letter)
    subpath         TEXT NOT NULL DEFAULT '', -- ''=the whole drive, otherwise a path relative to the root
    volume_serial   TEXT,
    label           TEXT,
    capacity_bytes  INTEGER,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT,
    notes           TEXT,
    UNIQUE(volume_guid, subpath)            -- allows registering multiple folders on the same volume
);

CREATE TABLE files (
    file_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id        INTEGER NOT NULL REFERENCES drives(drive_id),
    rel_path        TEXT NOT NULL,
    file_name       TEXT NOT NULL,
    ext             TEXT,
    size_bytes      INTEGER NOT NULL,
    mtime_utc       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,          -- BLAKE3 (final; confirmed working on Windows, see §3)
    canonical_file_id INTEGER REFERENCES files(file_id),  -- NULL = this row is itself canonical (Detailed Design §5)
    phash           TEXT,                   -- only set on the canonical row
    width           INTEGER,
    height          INTEGER,
    exif_taken_at   TEXT,
    exif_camera     TEXT,
    exif_json       TEXT,
    status          TEXT NOT NULL DEFAULT 'active',  -- active/missing/deleted
    missing_since   TEXT,                   -- reset to NULL when it returns to active (Detailed Design §4)
    vector_synced   INTEGER NOT NULL DEFAULT 0,
    caption_ja           TEXT,  -- Japanese caption generated by a VLM (§22, Phase6)
    caption_model        TEXT,  -- model.vlm.name at generation time
    caption_generated_at TEXT,
    created_at      TEXT NOT NULL,
    updated_at      TEXT NOT NULL,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX idx_files_content_hash  ON files(content_hash);
CREATE INDEX idx_files_canonical     ON files(canonical_file_id);
CREATE INDEX idx_files_mtime         ON files(mtime_utc);
CREATE INDEX idx_files_exif_taken    ON files(exif_taken_at);
CREATE INDEX idx_files_status        ON files(status);
-- missing_since is NULL for most rows, so it is made a partial index
CREATE INDEX idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;
CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');
-- Because files_fts uses the external-content method, triggers are required
-- to propagate changes from the files table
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

-- Dedicated FTS5 table for the Japanese caption column (§22, Phase6). The default
-- unicode61 tokenizer cannot segment Japanese, so this uses the built-in trigram
-- tokenizer for CJK text instead (no extra dependency such as MeCab is needed)
CREATE VIRTUAL TABLE files_caption_fts USING fts5(caption_ja,
    content='files', content_rowid='file_id', tokenize='trigram');
-- Triggers equivalent to files_ai/ad/au are also defined for caption_ja (Detailed Design ch. 3)

CREATE TABLE scan_sessions (
    session_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id      INTEGER REFERENCES drives(drive_id),
    scan_type     TEXT NOT NULL,     -- full/incremental
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL DEFAULT 'running', -- running/completed/aborted/failed
    files_total   INTEGER,           -- total target file count, for computing progress percentage
    files_seen    INTEGER DEFAULT 0,
    files_added   INTEGER DEFAULT 0,
    files_updated INTEGER DEFAULT 0,
    files_skipped INTEGER DEFAULT 0,
    last_rel_path TEXT,
    error_message TEXT
);

CREATE TABLE vector_index_state (
    index_name             TEXT PRIMARY KEY,
    index_type             TEXT NOT NULL,  -- flat/hnsw/ivf_pq (§13)
    vector_count           INTEGER NOT NULL DEFAULT 0,
    dim                    INTEGER NOT NULL,
    last_synced_vector_id  INTEGER NOT NULL DEFAULT 0,
    index_file_path        TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

-- thumbnails.db
-- The key is content_hash rather than file_id: file_id is only issued after the
-- INSERT into metadata.db, but the write ordering (§6) requires the thumbnail to
-- be written before file_id exists, so file_id cannot be used as the key here
CREATE TABLE thumbnails (
    content_hash TEXT PRIMARY KEY,
    format       TEXT NOT NULL DEFAULT 'jpeg',
    long_edge    INTEGER NOT NULL DEFAULT 256,
    data         BLOB NOT NULL
);
```

> Because thumbnails.db can have BLOBs replaced (e.g. regenerated during re-embedding), periodically run `PRAGMA incremental_vacuum` or VACUUM to keep the file from bloating (set auto_vacuum=INCREMENTAL at initialization). The thumbnail for a duplicate row (one whose canonical_file_id is non-NULL) can be looked up by its own content_hash (no need to resolve the canonical row first).

**Mapping between faiss and SQLite**: Wrap the index with `faiss.IndexIDMap2` and use `add_with_ids(vector, canonical_file_id)` so that the canonical row's file_id (=canonical_file_id) in SQLite is used directly as the faiss vector ID (no separate mapping table needed). Duplicate rows do not have their own vector (Detailed Design §5). `remove_ids` is also available, so re-embedding and logical deletion are both supported.

Only faiss holds the raw vectors; SQLite does not duplicate them. For crash resilience, `(canonical_file_id, float32[dim])` is appended sequentially to `index/vectors.wal`, and `vector_index_state.last_synced_vector_id` is updated (truncating the WAL) whenever a snapshot is taken. See Detailed Design §6 for the write ordering (thumbnails.db → metadata.db → faiss+WAL).

## 7. Directory Layout (on the external SSD)

```text
E:\ImageDB\
├─ config\config.yaml
├─ db\
│   ├─ metadata.db (+ -wal/-shm)
│   └─ thumbnails.db (+ -wal/-shm)
├─ index\
│   ├─ main.<type>.faiss       Current snapshot (type: flat/hnsw/ivf_pq)
│   ├─ main.<type>.faiss.bak   Previous generation (for rollback)
│   └─ vectors.wal             Append log of not-yet-applied vectors
├─ models\
│   ├─ huggingface\            HF_HOME
│   └─ torch\                  TORCH_HOME
├─ logs\
└─ tmp\
```

> HF_HOME/TORCH_HOME must be set *before* torch/open_clip are imported, so this is handled at the top of imgdb/config.py (before any other module import). On Windows, the HuggingFace Hub cache may fall back to a degraded mode (copying files instead of symlinking) since symlinks aren't supported in that environment (§18). See §14 for what gets backed up and how often.

## 8. Processing Flow

### 8.1 Initial Full Scan

1. Create a scan_sessions row (scan_type='full', status='running')
2. Recursively walk the drive root and feed every file into the pipeline as new
3. The Writer commits at a fixed count/time interval, simultaneously calling faiss.add_with_ids and appending to the WAL
4. Checkpoint (§8.3); update scan_sessions to completed once finished

### 8.2 Incremental Scan (second run onward)

```mermaid
flowchart TD
    A["File detected"] --> B{"Does size/mtime match<br/>the existing record?"}
    B -- Yes --> C["Skip without reading from HDD<br/>(files_skipped++)"]
    B -- No --> D{"Does an existing<br/>record exist?"}
    D -- No --> E["Process in full<br/>as a new file"]
    D -- Yes --> F["Read and recompute content_hash"]
    F --> G{"Does content_hash<br/>match?"}
    G -- Yes --> H["Update mtime only<br/>(skip recomputation)"]
    G -- No --> I["Reprocess in full as a content change"]
```

Any existing active file not detected this time is bulk-updated to status='missing' (not deleted immediately). vector_index_state.vector_count is checked, and if it is approaching the thresholds in §13 (1 million / 5 million), a recommendation to migrate is shown when the scan completes.

### 8.3 Checkpointing and Resumability

- At a fixed interval (by count or time, see vector_index.checkpoint in §10), the faiss index is saved via an atomic swap (write→os.replace), and the WAL is truncated. As the index grows, each checkpoint's write volume (re-serializing the whole index) also grows, so the interval scales with the current vector count rather than a fixed item count, keeping cumulative write I/O linear relative to index size (Detailed Design §8.1)
- On startup, after loading the latest snapshot, only the unapplied portion of vectors.wal is replayed to recover (no need to re-read from the HDD or re-run CLIP inference)
- Files that were mid-queue (not yet committed) when interrupted are naturally rediscovered as "new" on the next incremental scan and reprocessed (the only loss is what was sitting in the queue)
- Per-file exceptions (e.g. a corrupt JPEG) are skipped and logged; the pipeline as a whole continues
- The resumability above covers crash resilience for a single process; a separate kind of protection is needed when another process writes to the same SSD (`ssd_root`) at the same time. The SQLite side (metadata.db/thumbnails.db) is protected by WAL-mode exclusive control, but the faiss index and `vectors.wal` are plain file I/O with no protection against concurrent writes from multiple processes. `scan`, `index migrate`, `maintenance confirm-delete`, `drives delete`, and `config relocate-ssd` are all prevented from running concurrently by an OS-level exclusive lock (Detailed Design §8.7). This lock is released automatically by the OS even if the process is force-killed, so no manual unlocking or cleanup of stray files is ever needed

## 9. Search Design

- **Vector search**: Embed the query image/text with CLIP → retrieve more candidates than needed from the index (Flat/HNSW/IVF-PQ, §13) → apply SQLite metadata post-filtering to the resulting file_ids, narrowing to the top N while preserving score order
- **Approximate duplicate detection**: Brute-force pHash Hamming distance. Confirmed in the field at about 34 ms even at a scale of 10 million items (§18), so an additional index structure such as a BK-tree is judged unnecessary
- **Metadata search**: File name/path via FTS5; date, camera, drive, etc. via SQL

### Minimal CLI Shape (example)

```text
imgdb drives register --path E:\Photos2020 --label "HDD-01"
imgdb drives list
imgdb drives rename --drive-id 1 --label "New display name"
imgdb drives delete --drive-id 1 --yes
imgdb scan --drive HDD-01          # Automatically full the first time, incremental thereafter
imgdb search text "beach" --top-k 30 --after 2018-01-01   # the default model expects English keywords
imgdb search image .\query.jpg --top-k 30
imgdb search similar --file-id 12345 --top-k 20
imgdb search dup --phash-threshold 6
imgdb search text "beach" --format json             # for a GUI wrapper etc. to consume structured results
imgdb export --query-id <id> --out .\result.html   # export a thumbnail list as HTML
imgdb maintenance review-missing                   # read-only, just lists
imgdb maintenance confirm-delete --all-reviewed --yes  # dry-run without --yes
imgdb backup run --dest F:\ImageDB_Backup --tier 1
imgdb index status / migrate --to hnsw|ivf_pq
imgdb config relocate-ssd --dest <path>              # safely relocate ssd_root
imgdb status
imgdb config validate                               # only validates config.yaml (Detailed Design §10.1)
```

**Viewing UI**: The CLI-only MVP runs no persistent server; search results are instead exported as a single HTML file with embedded thumbnails and viewed in a browser. `export` itself is a non-interactive CLI command, but actually opening the generated HTML in a browser is something a human does, and is out of scope for CLI consistency (Detailed Design §10). For a more integrated browsing/operating experience, see the [GUI wrapper](./ImageDB_GUI_Design_EN.md) (a design that wraps the same CLI with FastAPI+pywebview; implemented).

## 10. Configuration Management

Fixed configuration values live in config.yaml (on the SSD); runtime state that changes during execution (progress, sync position) lives in SQLite (scan_sessions, vector_index_state).

```yaml
paths: { ssd_root: "E:\\ImageDB" }
model:
  clip: { name: "ViT-B-32", pretrained: "laion2b_s34b_b79k", device: "cuda",  # "cpu" also works (slow)
          batch_size: 128, max_wait_ms: 200, warmup_batches: 3 }
thumbnail: { long_edge: 256, format: "jpeg", quality: 85 }   # format is fixed to "jpeg" (must match the GUI's serving format)
hashing: { content_hash_algo: "blake3", phash_hash_size: 8 }
vector_index:
  backend: "faiss"
  thresholds: { flat_max_vectors: 1000000, hnsw_max_vectors: 5000000 }  # finalized from measurements in §13
  migrate_chunk_size: 100000  # chunk size that keeps peak memory in check during migration (Detailed Design §8.5)
  hnsw: { M: 32, ef_construction: 200, ef_search: 64 }
  ivf_pq: { nlist: 4096, m: 64, nbits: 8 }
  checkpoint: { every_n_vectors: 5000, every_seconds: 300, growth_ratio: 0.02 }  # see §8.3 for growth_ratio
lifecycle:
  missing_retention_days: 90  # retention period before missing -> deleted (Detailed Design §7)
backup:
  dest: "F:\\ImageDB_Backup"  # specify a drive different from ssd_root (§14, Detailed Design §8.7)
sharing:
  mode: "owner"  # "owner" (default), "readonly", or "collaborative". See §21
pipeline:
  reader_threads: 1
  feature_backend: "thread"   # switch to "process" if CPU-bound
  feature_workers: 6
  queue_sizes: { raw_bytes: 50, feature: 256, embedding: 1000 }
```

Because drive letters can change on reconnection, volume_guid is used as the canonical identifier, and at startup the connected drives are scanned to automatically resolve a match (`resolve_drive_root(volume_guid, subpath) -> Path`). **The list of registered drives/folders is managed in metadata.db's `drives` table, not in config.yaml** (via `imgdb drives register`/`list`/`rename`/`delete`; see §6 and the Detailed Design). config.yaml holds only the fixed configuration values for a given environment.

## 11. Scale/Capacity Estimates

| Item | Estimate |
|---|---|
| Current data volume | About 1.6 TB (80% usage of a 2 TB HDD) |
| Estimated image count (assuming 1 MB average) | About 1.6 million images |
| At 10 million images: raw embedding data | About 20 GB (held by faiss) |
| At 10 million images: HNSW index (memory) | About 24.6 GB (measured in the field at 2,460 bytes/item × 10 million; details in §13) |
| At 10 million images: thumbnail DB (BLOB) | About 100–200 GB |
| At 10 million images: total original image data | About 10 TB (spread across multiple HDDs, assuming 1 MB average) |

> Against 32 GB of RAM, the projected HNSW memory of 24.6 GB (at 10 million images) would occupy 76%, leaving almost no room for the Python process, pipeline buffers, the CLIP model, or the OS. Based on this measurement, §13 sets the HNSW operating ceiling at 5 million images, migrating to IVF-PQ beyond that.

## 12. DB Build Time Estimates

The bottleneck is HDD I/O (effective 60–120 MB/s). GPU inference, measured in the field at 2,300–2,480 images/sec, is far faster than I/O (§18), and running concurrently it adds almost nothing to the overall time.

| Scenario | Time required |
|---|---|
| Current data (1.6 TB, initial full build) | About 3.7–7.4 hours (median about 5 hours) |
| At 10 million images (cumulative, spread across multiple HDDs) | Roughly 23–46 hours cumulative (spread over several hours each time a drive is added) |
| Incremental scans from the second run onward | Only newly added items, typically minutes to tens of minutes |

## 13. Vector Index Operating Policy (three-stage design)

**Measurement results**: An HNSW index (M=32, dim=512) was built with faiss-cpu in the field, measuring the process's memory usage (RSS). After sequentially adding 1,000,000 vectors, memory grew linearly at about 2,460 bytes per vector (2,048 bytes of raw vector plus roughly 412 bytes of graph-structure overhead). The vector-add rate was about 13,850 items/sec, and search speed was 0.10 ms/query (at 1 million items) — both far exceeding HDD read speed (60–120 MB/s, i.e. tens to around a hundred images/sec), so the vector index itself never becomes the pipeline bottleneck.

Extrapolating this measurement to 10 million items gives about 24.6 GB, occupying 76% of 32 GB of RAM. That leaves almost no room for the OS, the Python process, pipeline buffers, the CLIP model, or the SQLite cache, so HNSW is operated only up to about 5 million items, migrating to IVF-PQ beyond that (below).

### Finalized Policy (three-stage design)

```mermaid
flowchart LR
    F["Flat<br/>up to 1M<br/>exact search"] -->|"flat_max_vectors<br/>=1,000,000"| H["HNSW<br/>1M–5M<br/>estimated memory ~12.3GB"]
    H -->|"hnsw_max_vectors<br/>=5,000,000"| I["IVF-PQ<br/>5M+<br/>quantized compression"]
```

- **Flat (up to 1 million)**: faiss.IndexFlatIP (exact brute-force search). Fast enough (a few GB, a few ms to tens of ms) even at 1 million items that there's no need to introduce a complex ANN structure to start
- **HNSW (1 million–5 million)**: Estimated memory at 5 million items is kept to about 12.3 GB (about 38% of 32 GB of RAM), leaving a safety margin
- **IVF-PQ (5 million+)**: Migrates to a quantized index that compresses memory by 10–30×, keeping memory usage practical even beyond 10 million items

config.yaml's vector_index.thresholds (flat_max_vectors=1,000,000, hnsw_max_vectors=5,000,000) hold these settings, and vector_index_state.vector_count is compared against them at the end of each incremental scan, warning when a threshold is being approached. If adding beyond a threshold is attempted, migration (`imgdb index migrate`) is recommended, but whether to keep adding without migrating is left to the user's judgment (there is no automatic block — stopping processing outright would be inconvenient for a personal-use system, so it only warns).

> So that the migration process itself doesn't eat into the memory headroom secured in this section, it is designed to process in chunks via `vector_index.migrate_chunk_size` (§10) (Detailed Design §8.5).

## 14. Backup / DR Policy

**Risk**: This system's value (thumbnails, feature vectors, index) is concentrated on a single external SSD. If that SSD fails: ① if all the original HDDs are still on hand, a rebuild taking roughly 23–46 hours is possible, but ② if the original HDDs themselves have already been disposed of, the means to search/browse those images is lost entirely. The latter is especially serious, so a backup policy is established here as a finalized part of this basic design.

### Finalized Policy: Two-Tier Backup

- **Tier 1 (required)**: Copy metadata.db + index/ (the faiss snapshot + WAL) to a separate drive or cloud storage once a week. Even at a scale of 10 million items this stays around a few tens of GB, and it protects the part of the system that is most expensive to rebuild (re-reading every drive, GPU inference, and hash computation)
- **Tier 2 (optional)**: thumbnails.db (100–200 GB). If the original HDDs are still on hand it can be regenerated with decode+resize alone (no GPU needed), so it isn't required, but it's worth backing up too if there's spare capacity

Where to back up to (NAS/cloud/a separate drive) and the automation script's implementation are finalized in the detailed design, but the decision to back up at all, and the priority order above, are finalized here in the basic design.

> **Execution mechanism (finalized)**: Implemented as the CLI subcommand `imgdb backup run --dest <path> --tier 1|2|all` (Detailed Design §8.7, §10). Internally it safely copies metadata.db/thumbnails.db using SQLite's `VACUUM INTO` (an online backup mechanism that needs no exclusive lock). It performs no interactive confirmation, so it can be run from the Windows Task Scheduler as simply `imgdb backup run --dest F:\ImageDB_Backup --tier 1` once a week.
>
> The above is a "copy to another location" (backup) against SSD failure, but there is also a separate need to "permanently move `ssd_root` itself to another drive" (relocation) — for example, starting a trial run on an internal drive and later acquiring the SSD. This is a separate command, `imgdb config relocate-ssd --dest <path>`, which atomically switches `config.yaml` to the new location only after the copy completes and passes integrity verification (Detailed Design §8.7). Unlike a routine command like backup run, this is expected to be used only a handful of times over the system's lifetime, so it intentionally keeps a simple design with no differential copy or resumability — "if interrupted, start over from scratch."

## 15. Acceptance Criteria (search quality)

Since this is a personal-use system, the cost of building a separate ground-truth dataset for accuracy evaluation is hard to justify, so a lightweight visual-inspection acceptance test is adopted instead.

- Select 20–30 pairs of images the user subjectively considers "similar"
- Use one image of each pair as the query and run a similarity search (`imgdb search similar`)
- Visually confirm whether the other image of the pair appears within the top 20 results
- Passing criterion (initial MVP target): roughly 80% or more of the 20–30 pairs land within the top 20 results

If this acceptance test fails to meet the criterion, the CLIP model is switched from ViT-B/32 to ViT-L/14 (tied to the open item in §19, "procedure for re-embedding everything when the CLIP model changes").

## 16. Phased Delivery Plan

Implementing all the complexity needed at a scale of 10 million images (multi-drive management, ANN, WAL recovery, etc.) from day one is too risky, so the plan is to first verify the value (whether CLIP similarity search is practically useful) against the current data (about 1.6 million images, a single drive), then layer on scale support in stages.

```mermaid
flowchart TD
    P1["Phase1: MVP<br/>single drive, Flat index, CLI<br/>acceptance test run at 1.6M images"] -->|"acceptance test passed"| P2
    P2["Phase2: Scale-out<br/>multi-drive management, WAL resumability,<br/>FTS5 search, HTML export"] -->|"start multi-drive operation"| P3
    P3["Phase3: Introduce HNSW<br/>vector_count approaching flat_max_vectors"] -->|"continued growth"| P4
    P4["Phase4: Migrate to IVF-PQ, operational hardening<br/>vector_count approaching hnsw_max_vectors,<br/>backup automation"]
    P1 -->|"request raised after GUI went into real use"| P5["Phase5: multi-profile management &<br/>multi-person sharing (implemented)"]
    P1 -->|"request raised after GUI went into real use"| P6["Phase6: Japanese image captioning<br/>via a VLM (implemented)"]
```

Phase1 (the imgdb package and imgdb_gui) is implemented and ready for a trial run (§17). Phase2 through Phase4 have not yet been started. Phase5 (§21) and Phase6 (§22) are implemented, on both the CLI core and the GUI wrapper side (see §21.6 for Phase5's effort estimate). Both are independent requests from the scale-related phases (Phase2-4) and can be started without them having progressed first.

## 17. Implementation Effort Estimate (WBS)

A rough estimate assuming AI-assisted development (Claude Code). Units are person-days.

```mermaid
gantt
    dateFormat YYYY-MM-DD
    axisFormat %m/%d
    title Phase1-4 implementation schedule (illustrative; start dates are examples)
    section Phase1 (MVP)
    config/db foundation    :p1a, 2026-01-05, 2d
    scan/walker+diff        :p1b, after p1a, 2d
    pipeline(reader〜writer):p1c, after p1b, 4d
    search(Flat)+CLI+html   :p1d, after p1c, 3d
    Integration & acceptance tests :p1e, after p1d, 3d
    section Phase2 (Scale-out)
    Multi-drive + WAL resumability :p2a, after p1e, 5d
    FTS5 + integration tests :p2b, after p2a, 2d
    section Phase3 (HNSW)
    HNSW switch + threshold monitoring :p3a, after p2b, 3d
    section Phase4 (IVF-PQ)
    IVF-PQ migration + backup automation :p4a, after p3a, 5d
```

| Phase | Task | Estimate |
|---|---|---|
| Phase1 | config/db foundation (schema+CRUD) | 2 days |
| Phase1 | scan/walker + diff (change detection) | 2 days |
| Phase1 | pipeline (reader/feature/embedding/writer) | 4 days |
| Phase1 | search (Flat+metadata) + CLI + html export | 3 days |
| Phase1 | integration testing, running the §15 acceptance test | 3 days |
| **Phase1 subtotal** | | **About 14 days** |
| Phase2 | multi-drive management + WAL resumability | 5 days |
| Phase2 | FTS5 metadata search + integration tests | 2 days |
| **Phase2 subtotal** | | **About 7 days** |
| Phase3 | HNSW switch + threshold monitoring | 3 days |
| Phase4 | IVF-PQ migration + backup automation | 5 days |
| **Total (estimate)** | | **About 29 days (roughly 6 weeks)** |

## 18. In-the-Field Verification Results (walking skeleton)

torch 2.5.1+cu121 / torchvision 0.20.1+cu121 / open_clip_torch / faiss-cpu 1.16.0 / imagehash / blake3 were installed in the field, and a single test image was run end-to-end through decode→thumbnail→phash→exif→CLIP embedding (GPU)→SQLite write→faiss add/search, confirming success.

### Installation Risk

During the process of installing open_clip_torch etc. via plain pip install, dependency resolution was observed in the field to **silently replace torch/torchvision with CPU-only builds, with no warning** (torchvision changed from cu121 to 0.29.2+cpu, and torch from 2.5.1+cu121 to 2.15.0+cpu). This is a serious trap where GPU inference is unintentionally disabled without any error or warning being shown, so the following are mandated in the setup procedure:

- Always pin the CUDA build versions of torch/torchvision explicitly, using a pip constraints file (already created as `scripts/constraints.txt`)
- Every subsequent package installation must include `pip install -c constraints.txt ...`
- After setting up the environment, always verify with `python -c "import torch; print(torch.__version__, torch.cuda.is_available())"` (built into the setup script)

### Summary of Measurements

| Item | Measured value |
|---|---|
| CLIP ViT-B/32 GPU inference (steady-state) | 2,300–2,480 images/sec (batch 32–256, RTX 4080) |
| CLIP inference cold start | About 150 ms/batch on the first call only (converges to the speed above afterward). Requires a warm-up at startup |
| faiss-cpu HNSW memory (M=32, dim=512) | About 2,460 bytes/item (measured at 1 million items; linearly extrapolated to 24.6 GB at 10,000,000 items) |
| faiss-cpu HNSW add speed | About 13,850 items/sec (at 1 million items) |
| faiss-cpu HNSW search speed | 0.10 ms/query (at 1 million items, k=10) |
| Brute-force pHash Hamming distance | About 34 ms (at a scale of 10,000,000 items, numpy-vectorized implementation) |
| Disk footprint of added packages | About 4.4 GB (mostly torch itself; no problem against 85 GB free on the C: drive) |
| CLIP model cache (ViT-B/32 laion2b) | About 578 MB (needs to be redirected to the SSD; see §7) |

> Windows-specific note: The HuggingFace Hub cache uses symlinks by default, but on Windows without Developer Mode enabled or without administrator rights, symlinks aren't available, so it falls back to a degraded mode (copying files instead). Disk usage may end up higher than expected, which is noted here as an operational reminder.

## 19. Open Items

**Resolved** (finalized during the detailed-design phase):

- Policy for handling genuine duplicate files sharing the same content_hash across different drives/paths → finalized as the canonical-row model (Detailed Design §5)
- Transactional consistency policy across the two files when metadata.db and thumbnails.db are split → finalized as a fixed write order plus a startup consistency check (Detailed Design §6)
- Operational rules for moving from status='missing' to full deletion (retention period, manual confirmation flow) → finalized as a 90-day retention period plus an explicit `confirm-delete` run (Detailed Design §7)
- UX guidance when opening a full-size image while the target HDD is disconnected → the GUI checks the connection first and, if disconnected, shows a clear error naming the target drive (implemented in `imgdb_gui/server.py`'s `/api/files/{file_id}/open`)

**To be decided during implementation (still open)**

- Measuring and addressing HNSW graph-quality degradation from repeated faiss remove_ids + re-add cycles (Phase1 only operates Flat, so this needs verification once HNSW is introduced)
- Procedure for re-embedding everything when the CLIP model changes (e.g. ViT-B/32 → ViT-L/14, if the §15 acceptance test fails)

**Can wait (backlog)**

- Measuring effective throughput with SMR-type HDDs in the mix, and tuning pipeline parameters accordingly (to be done once real HDDs are connected)
- Migration cost/performance comparison if switching to usearch (low priority, since faiss-cpu already meets requirements)
- Whether support for non-image media such as video is needed

## 20. Next Steps

Based on this basic design document, the detailed design ([ImageDB_DetailedDesign_EN.md](./ImageDB_DetailedDesign_EN.md)) finalizes the DDL and module interfaces, and Phase1 implementation is complete. What remains is the acceptance test against real data (§15). Phase5 (§21) and Phase6 (§22) are also now fully implemented, on both the CLI core and the GUI wrapper side.

## 21. Multi-Profile Management and Multi-Person Sharing (Phase5. Implemented)

**Background**: In response to a request to be able to switch databases between personal and work use (and per client within work use), and to be able to point the DB's storage location at a shared drive or cloud storage so it can be shared with other people, the requirements and architectural policy have been finalized. During the discussion, a further requirement emerged — "allow multiple people to take turns updating it (first-come-first-served, semaphore-like exclusion)" — and the design was revisited accordingly. **Based on this section's policy, the imgdb package (CLI core) implementation is complete** (see Detailed Design §8.1/8.2/8.7/9/10.1, Rev.25). The GUI wrapper's profile-management/sharing UI (GUI Wrapper Design, chapter 12) is implemented as well (not included in the §17 WBS; see the estimate in §21.6; see Change Log Rev.10 for the actuals covering both the CLI core and the GUI).

### 21.1 Finalized Requirements

- Being able to switch DBs between personal and work use, and per client within work use
- Being able to point the DB's storage location at a shared drive (NAS/SMB, etc.) or cloud storage (a sync folder such as OneDrive/Google Drive) and share it with other people
- Allowing multiple people to update the shared destination in turn (not simultaneously). Whoever wants to update should be able to do so first-come-first-served; there is no need to fix a single owner in advance

### 21.2 Finalized Sharing Model: Three Modes

A model where multiple people write to the DB at the **same time** (real-time concurrent editing) remains out of scope, unchanged. Reason: metadata.db/thumbnails.db allow concurrent reads from multiple processes under SQLite's WAL mode, but this relies on OS-level file locking and shared-memory mmap working correctly, which is not guaranteed on network shares or cloud-sync folders. In addition, the faiss index and `vectors.wal`, unlike SQLite, have no protection against concurrent writes from multiple processes in the first place (Detailed Design §8.7).

However, the requirement that "multiple people can take turns updating it" cannot be met by using cloud storage itself as the basis for mutual-exclusion locking (grabbing a semaphore-like update flag). Cloud sync is eventually consistent and offers no true atomic test-and-set, so if two people check "is the lock free?" at the same time, both can be fooled into thinking it is free. Nor is there any mechanism to auto-release a lock if a PC crashes (unlike the local `imgdb.lock`, which is auto-released because the OS detects the holding process has exited — that property does not carry over across machines). In light of this, the design adopts **optimistic concurrency control**: rather than fighting over a lock, detect conflicts right before publishing, auto-merge when it is safe to do so, and otherwise exclude only the conflicting portion and redo it (§21.4). As the finalized policy, three sharing modes are provided.

- **`"owner"` (default)**: an ordinary profile with no awareness of sharing. Behaves exactly as today; out of scope for this chapter
- **`"readonly"`**: opens the shared destination read-only, for search/browsing only. Write operations are rejected (Detailed Design §9, §10.1, §11)
- **`"collaborative"` (new)**: can "check out → update locally → publish" against a shared destination. Multiple people may use this mode against the same shared destination; publishing is first-come-first-served, and whoever tries to publish later is handled safely by the mechanism in §21.4, either through auto-merge or exclusion of only the conflicting portion

The existing design of "one config.yaml = one independent ssd_root" (§5, §7, §10) is unchanged. Each config.yaml remains a local file on its own PC, and what is placed at the shared destination is not config.yaml but **only the DB snapshot and the publish history described in §21.4**. This means the scan/inference pipeline and search logic (§5-10) require no modification. Safe merging across multiple people does, however, require the ID redesign in §21.3 as a precondition.

### 21.3 Precondition — Global IDs

In the current schema (Detailed Design §3), `files.file_id` and `drives.drive_id` are SQLite `INTEGER PRIMARY KEY AUTOINCREMENT` — that is, **locally assigned sequence numbers, numbered in insertion order**. This gets in the way of safe merging under `"collaborative"` mode. If two people on two different PCs each discover a new file without coordinating with each other, each independently assigns "the next free number," so **two completely unrelated files can end up claiming the same file_id**. Since the faiss vector index also uses `canonical_file_id` itself as its ID (`vectorindex/ivfpq_backend.py`), this collision affects both the metadata and the vector index.

To resolve this, the ID-generation scheme changes from "sequence number in insertion order" to a **hash value deterministically derived from content**.

- `drive_id`: computed deterministically from `(volume_guid, subpath)` (`volume_guid` is a hardware-derived GUID, already shared across all profiles)
- `file_id`: computed deterministically from `(volume_guid, subpath, rel_path)` — the identifier of the file's "location." Note that duplicate files sharing the same content_hash sit at different locations and must not be conflated; duplicate detection itself continues to use `content_hash` exactly as today
- Both are fit into the `int64` range faiss requires (the top 8 bytes of the hash, with the sign bit forced to 0, giving an effective 63-bit value). This way, two files or drives independently discovered by two different people land in the same ID space without coordination and do not collide (except for a very small residual probability — see §21.5)
- The rule for selecting `canonical_file_id` (the representative row among duplicates) also changes, from "whichever was discovered first" (an order-dependent criterion) to a **deterministic criterion independent of discovery order**, such as "whichever candidate sharing the same content_hash has the smallest file_id (hash value)" — so that two people who discover the same thing independently always reach the same conclusion

**Handling of databases already accumulated**: this change does **not require a re-scan** (re-reading every image, re-running GPU inference, recomputing hashes). Thumbnails are already keyed by `content_hash` and are unaffected. The CLIP embedding vectors themselves do not change — only their IDs need to be re-tagged (reusing the same approach already used by `index migrate` (Detailed Design §8.5): read out every vector and re-insert it under a new ID). On the metadata.db side as well, only the ID columns and the foreign-key references that point to them (`canonical_file_id`, `files.drive_id`, etc.) need to be rewritten. A one-time migration tool that performs this rewrite (`imgdb maintenance migrate-ids`) is newly added (Detailed Design §8.7). **This migration is a prerequisite for using a DB in `"collaborative"` mode** (attempting to use an unmigrated DB as `"collaborative"` is rejected with a ConfigError). It is not required for `"owner"`/`"readonly"` modes (no merging occurs there, so keeping local sequence numbers is fine).

**Collision detection is a standing mechanism, not a migration-only special case**: the salt-and-recompute collision fallback is not implemented only inside the one-time migration tool; it is implemented as a common operation attached to ID computation itself (Detailed Design §8.2). Once a DB is migrated, files and drives added afterward must keep computing IDs with the same deterministic hash, so an ordinary scan always has an opportunity to trigger a "collision within my own local DB" check. Separately, "collision with a row someone else independently added" cannot be detected locally at all and is instead detected during the publish process (§21.4). A safeguard scoped only to the one-time migration would fail to protect ongoing operation after migration.

### 21.4 Publishing and Conflict Resolution: Optimistic Concurrency Control

The core of `"collaborative"` mode. In addition to the DB snapshot (`db/`, `index/`, using the existing publish mechanism as-is), a **publish history (`history/`)** is kept at the shared destination. Rather than a single append-only log, the history is kept as **one file per version number** (`history/0000001.json`, `history/0000002.json`, ...). "Claiming version N" means a single atomic operation: "exclusively create `history/<N>.json` (fails if a file of that name already exists)." This single operation itself doubles as the deterministic judge of any conflict (Detailed Design §8.7).

1. **Checkout** (`imgdb share checkout --dest <shared destination>`, new): copies the shared destination's current snapshot locally, and records the history's current maximum version number as "my base." At the same time, it saves the current local DB's contents as a lightweight "baseline" (used for diff computation right before publishing, below). This sets the local config.yaml's mode to `sharing.mode: "collaborative"`. From then on, scanning/updates proceed entirely locally as before (the shared destination's files are never written to directly).
   If no history yet exists at the shared destination (i.e., this is the first participant for that destination), this is not treated as a special case either: the base is simply treated as "version 0," and the publish procedure in item 2 below is run as-is to attempt to claim version 1. This way, even if multiple people attempt to check out the same empty shared destination at nearly the same time, only one of them actually succeeds in claiming version 1 — avoiding the very race that §21.2 ruled out a cloud-sync-based semaphore scheme for ("checking that no history exists" and "claiming to be first" have no atomicity between them) from sneaking back in just at the checkout entry point
2. **Publish** (`imgdb share publish --dest <shared destination>`, extending the existing command): right before publishing, computes my own update diff (per `content_hash`) by comparing the current local DB against the "baseline" saved at checkout time (item 1), and checks the shared destination's history
   - If no one has published since mine, attempts to claim version N+1 (the exclusive creation above). If it succeeds, writes my own update diff straight to the snapshot under that version number and publishing is complete
   - If the claim fails, or if someone else has already published since mine by the time of checking, compares their diff against mine
     - **If they don't overlap** (different files added, different drives registered, etc.): thanks to the global IDs in §21.3, both sides' new rows can be combined with no ID renumbering needed, so the two are **auto-merged**, and publishing is retried under a new version number
     - **If they do overlap** (e.g., both sides independently changed the same file's status): only the overlapping `content_hash` values are excluded from my diff, and the rest is still auto-merged and published (if the overlap covers the entirety of my diff, there is nothing left to publish, so no version number is claimed). Only the excluded files are reported to the user as "conflicted with someone else's update and were not incorporated" (erring on the side of safety only for the files that actually conflict — the policy of preferring the cost of redoing individual files over a silent, hard-to-notice inconsistency from an ambiguous auto-merge is unchanged). The local rows for the excluded files get overwritten with the shared destination's contents (i.e., someone else's update) the next time a checkout is performed
3. Claiming a version number (the exclusive creation in items 1-2) can be judged atomically and reliably on a genuine shared filesystem such as NAS/SMB. Cloud-sync folders, however, are eventually consistent, so there remains room for two simultaneous creations to both appear to succeed momentarily (diverging into conflicting copies once sync catches up). For this residual risk, even when the creation appears to have succeeded, the same version number's file is checked again after a configurable wait, and if it differs from what I wrote (someone else's diverged copy exists), a **deterministic criterion such as comparing publisher IDs (an identifier assigned per profile at checkout time)** — not dependent on either PC's clock — mechanically decides which one is valid. The losing side detects at its next publish attempt that "my publish has already been invalidated" and redoes step 2

### 21.5 Known Limitations (Scope Excluded and Remaining Risk)

- **Atomicity across multiple files in a publish**: `share publish` atomically replaces each file individually, but the snapshot's files as a whole could briefly mix old and new content. This would not cause fatal corruption, but because cloud-sync folders sync asynchronously on a per-file basis, opening it mid-sync may temporarily show a mix of old and new data. Handled with an operational caveat (open it only after confirming sync has finished); not solved in code
- **Hash collisions are not literally zero**: truncating `file_id`/`drive_id` to an effective 63 bits (sign bit forced to 0) leaves a theoretical, very small collision probability (roughly on the order of one in several hundred thousand at a scale of several million to ten million rows). The salt-and-recompute fallback on detection is not a special case limited to the migration tool; it is applied as a standing mechanism both when ordinary file additions occur after migration (collisions within my own local DB) and at publish time (collisions with someone else's rows) (§21.3)
- **On conflict, only the conflicting portion is discarded**: the §21.4 revision changed the behavior from "discard the whole update on any overlap" to "exclude only the overlapping `content_hash` values and merge/publish the rest." This avoids throwing away a large amount of unrelated update work over a single unrelated conflict, but the excluded files themselves still require redoing the update work (a re-scan, etc.). Operationally, people who update should briefly coordinate with each other (this mechanism is a safety net for when they don't, not a substitute for that coordination)
- **Contention at the moment the version number is finalized can be eliminated almost entirely on a genuine shared filesystem such as NAS/SMB (via atomic exclusive file creation), but not completely on cloud-sync folders, due to their eventually-consistent nature** (§21.4, item 3). The residual tie-break is decided mechanically by a deterministic criterion based on publisher IDs, so it is unaffected by clock skew or tampering on either PC. For low-frequency use, the practical impact is judged to be small
- **Sharing the original full-size images themselves is out of scope.** Only thumbnails, metadata, and the vector index are shared
- The same optimistic concurrency control also applies to network shares (SMB, etc.): since the mechanism in this chapter addresses the underlying mismatch between concurrent multi-machine writes and SQLite WAL/faiss, rather than anything specific to cloud sync, it remains effective on a network share too

### 21.6 Estimate (Rough)

A rough estimate assuming AI-assisted implementation (Claude Code), in the same unit (person-days) as the §17 WBS. **This is the final version reflecting a third-party review (including the §21.4/§21.5 revisions); it replaces every intermediate estimate given along the way during this chapter's discussion (roughly 7 days, roughly 10 days, roughly 17-20 days, roughly 16 days, etc.).**

| Item | Estimate |
|---|---|
| Global IDs (change to the ID-computation scheme, including collision detection that keeps working after migration) + migration tool for existing DBs (`maintenance migrate-ids`, including faiss re-tagging) | 4 days |
| Publish history (one file per version number) read/write, diff computation (comparison against the lightweight baseline saved at checkout), partial-merge/conflict-detection logic | 4 days |
| New `share checkout` (claiming a version number through the same path as publish also eliminates the checkout-time race) + `share publish`'s auto-merge/partial-exclusion flow + deterministic tie-break by publisher ID | 3 days |
| config.py (`SharingConfig` now 3-valued, cache redirection, the post-publish re-check wait setting), cli.py (centralized write-rejection check, new exit codes) | 1 day |
| GUI wrapper: profile management (profiles.yaml, switch API, sidebar UI, 3 add-profile wizard variants), screen gating for read-only/collaborative, displaying the publish outcome (success / partial conflict / failure) | 3 days |
| Integration testing (including two-person conflict and checkout-race scenarios) & documentation updates (this document, Detailed Design, GUI Wrapper Design, manuals) | 2 days |
| **Core implementation subtotal** | **about 17 days** |
| Buffer for issues found during trial use | 5-8 days |
| **Total (rough)** | **about 22-25 days** |

> **Basis for the buffer**: Phase1 was originally estimated at 14 days (§17), but required 23 revisions after implementation was "complete" during trial use (Detailed Design Change Log Rev.2-Rev.21). Phase5 deals with optimistic concurrency control and global IDs, a field that is inherently harder to verify than Phase1's pipeline-level bugs (consistency issues spanning multiple machines and multiple independently-evolved DBs), so a comparable or larger trial-use cost is anticipated and budgeted as a separate buffer from the core implementation. Rather than trying to refine this number further before implementation starts, this is treated as an operational commitment: **allow ample time for verification and trial use after implementation.**

> **Actuals (Rev.9)**: Of the table above, the CLI-core rows (rows 1-4, excluding the GUI wrapper) are now implemented. The GUI wrapper (row 5) is out of scope for this revision and remains not started. See Change Log Rev.9 for what changed from this section's policy during core implementation. Trial use against large-scale real data (corresponding to the "trial-use buffer" row above) is planned once the CLI core is complete.
>
> **Actuals (Rev.10)**: The GUI wrapper (row 5) is now implemented as well. Added reading/writing `~/.imgdb/profiles.yaml`, the profile switch/add APIs and sidebar UI, screen gating by read-only/collaborative mode, the backup screen's publish/sync cards, and the maintenance screen's migrate-to-global-IDs button (see GUI Wrapper Design Rev.26 and its Change Log for details). This section (§21) is now implemented on both the CLI-core and GUI-wrapper sides.

## 22. Japanese Image Captioning via a VLM (Phase6. Implemented)

**Background**: A request to use the already-built image feature DB (CLIP vectors, metadata) to generate a natural-language Japanese caption for a single selected image via a Vision-Language Model (VLM), viewable in the GUI's detail panel, storable in the DB, and searchable through metadata search.

### 22.1 Relationship to CLIP search

CLIP's embedding vectors and VLM caption generation are completely independent processes. A CLIP vector cannot be reused as VLM input (CLIP is a contrastive model that maps images/text into a shared vector space, whereas a VLM is a different architecture that reads an image directly and generates natural-language text). The existing CLIP search pipeline (§4-§10) therefore needs no changes at all; this only adds a new model kind (VLM) with its own load/inference path.

### 22.2 VLM selection

Based on web research as of 2026 (direct benchmark comparisons specific to Japanese captioning are limited, so confidence is moderate):

- **Qwen2.5-VL / Qwen3-VL (Alibaba, Apache-2.0)**: multilingual instruction models that follow Japanese prompts readily. Available in 2B/4B/8B/30B+ sizes, with the most mature `transformers` integration (plenty of GGUF-quantized builds too).
- **Sarashina2-Vision (SB Intuitions, 3B/8B/14B)**: a Japanese-native VLM, further trained on Japanese data on top of a Japanese LLM (Sarashina2). Expected to produce more natural, less broken Japanese, but with a smaller ecosystem/track record than the Qwen line.
- **InternVL3 (OpenGVLab, MIT)**: a general-purpose VLM in the same class as the Qwen line, but with little Japanese-specific track record.

**Decision**: the default model is `Qwen/Qwen3-VL-8B-Instruct`, chosen for its versatility and ecosystem maturity. The model name is switchable via `model.vlm.name` in config.yaml alone, so switching to Sarashina2-Vision to try for more natural Japanese is a config-only change (the code does not depend strongly on any specific model; it runs on the `transformers` `AutoProcessor`/`AutoModelForImageTextToText`-equivalent API). Assuming roughly 12-16GB of GPU VRAM, `quantization: "int8"` (via `transformers`' `BitsAndBytesConfig`) is the default so an 8B-class model still fits. If VRAM is tighter still, switching `model.vlm.name` to `Qwen/Qwen3-VL-4B-Instruct` is enough to move to a smaller model.

**Extension in Rev.13 (§22.7)**: in response to a request to "let me pick from several VLMs well-suited to pairing with CLIP and download one," lighter/heavier Qwen3-VL variants (2B/4B/8B) were joined in the candidate list (`VLM_MODEL_PRESETS`) by `llava-hf/llava-1.5-7b-hf` and `llava-hf/llava-v1.6-mistral-7b-hf` — representative VLMs that adopt CLIP's own vision encoder directly (both OpenAI CLIP ViT-L/14-336px). Since the LLaVA family's LLM is English-centric, caption quality/fluency for the Japanese instruction in `model.vlm.prompt` may be weaker than the Qwen3-VL family, but they were included to serve demand for "trying a VLM that uses CLIP itself as its vision encoder." Each candidate's estimated disk usage and per-quantization estimated VRAM usage are presented in both the CLI (`model list`) and the GUI (settings screen) before downloading.

### 22.3 Scope: on-demand generation only (no batch generation)

This feature is scoped to "generate for the one image currently selected in the GUI's detail panel, on demand." Batch generation of captions across search results or the whole DB (e.g. a resident worker process during scan) is out of scope for this revision. This keeps the implementation simple: the VLM model is loaded fresh on every invocation (the same approach as the existing `search text/image/similar` commands). If demand for batch generation becomes clear later, extending toward a resident worker / batched inference similar to `pipeline/embedding.py` (§8.4) can be considered separately.

### 22.4 Reflecting into the DB and search

The generated caption is stored in `files.caption_ja` (along with the model name and generation time), and becomes searchable via `search meta --caption`. For Japanese full-text search, a dedicated FTS5 table using SQLite's built-in `trigram` tokenizer is added, separate from the existing `files_fts` (used for file name/path, with the default `unicode61` tokenizer) — no extra dependency such as MeCab is needed. However, since `trigram` always returns zero matches for queries under 3 characters, 1-2 character queries (not uncommon in Japanese) fall back to a `LIKE` search on the application side.

### 22.5 Image source

The VLM is fed the original file, not the thumbnail (long edge 256px, §6) — a thumbnail's resolution carries too little information for the VLM, degrading caption accuracy. Resolving the original file's real path reuses the same logic as the GUI's "open full size" / "download" (checking that the relevant drive/folder is connected). If the drive/folder is not connected, this is an error; there is no fallback to the thumbnail.

### 22.6 Detailed design / implementation

See ImageDB_DetailedDesign.md §8.1 (VlmConfig, load_vlm_model), §8.2 (caption columns, update_caption, resolve_original_file), §8.6 (the caption_like filter), §8.8 (caption/describe.py), §10.1 (the describe subcommand), and §11 (config schema) for details. For the GUI wrapper side, see ImageDB_GUI_Design.md.

### 22.7 Model selection and on-demand download / removal

The VLM model's weight files are several GB to over ten GB, and some users never use the captioning feature at all, so in addition to the automatic first-use download on `describe` (§22.2), both the CLI (`imgdb model status`/`download`/`remove`) and the GUI (a card on the settings screen) let a user explicitly fetch the model only when needed and delete it again once they no longer do. This does not load the model (no GPU/VRAM use); it only calls `huggingface_hub`'s cache-scan, download, and delete APIs, so it works even without a GPU.

In addition, besides the Qwen3-VL family settled on in §22.2, a user can pick any model from a candidate list (`VLM_MODEL_PRESETS`) that includes ones well-suited to pairing with CLIP (CLIP/SigLIP-family vision encoders), downloading it and switching the model in use. Both the CLI (`imgdb model list`) and the GUI (the settings screen's dropdown) present each candidate's estimated disk usage, estimated VRAM usage (by `model.vlm.quantization`), and vision-encoder type before a download starts, so storage/VRAM requirements can be understood before choosing. Switching the model in use (`imgdb model use`) itself only rewrites config.yaml's `model.vlm.name`; it does not download the model (if switched to while not yet downloaded, it is downloaded automatically the next time a caption is generated — reusing the existing behavior from §22.2).

See ImageDB_DetailedDesign.md §8.1 (VlmModelPreset, VLM_MODEL_PRESETS, find_vlm_preset, vlm_cache_info, download_vlm_model, remove_vlm_model, set_vlm_model) and §10.1 (the model subcommand) for details.

## Change Log

This section records what changed and why in each revision; for the current specification, refer to the body of the document (§1 onward).

- **Rev.1**: Initial version. Written on the premise of implementing all the complexity needed at a scale of 10 million images (multi-drive management, ANN, WAL recovery, etc.) from the start; the vector-search memory estimate assumed migration "around 50 million images."
- **Rev.2**: Following a third-party review from the perspective of an experienced PM, five issues were raised: (a) an internal contradiction between the vector-search memory estimate and the migration policy, (b) a missing backup policy for SSD failure, (c) unverified real-world integration behavior of the library stack, (d) a missing implementation-effort/phased-delivery plan, and (e) missing acceptance criteria for search quality. An in-the-field walking-skeleton verification (§18) was performed: for (a), measured HNSW memory (about 2,460 bytes/item) confirmed that Rev.1's "migrate around 50 million images" contradicted the measurement, so the HNSW ceiling was corrected to 5 million (§13); for (b), a two-tier backup policy was newly added (§14); for (c), the trap where torch/torchvision silently get replaced with CPU builds was discovered and documented as a countermeasure; for (d), a WBS was added (§17); for (e), visual-inspection acceptance criteria were added (§15) — resolving all the issues raised. The plan to implement everything at a 10-million-image scale in one shot was also revised into a phased delivery starting from an MVP (§16).
- **Rev.3**: Updated the body to match what had been finalized/implemented in the detailed design (as of Rev.17 at the time): per-folder drive registration (subpath), `drives rename`/`delete`, the checkpoint interval's `growth_ratio`, the addition of `ops/lock.py`/`ops/relocate.py`, the known limitation that the default CLIP model is unsuited to Japanese text search, and that the guidance UX for opening a full-size image when the HDD is disconnected is implemented. Also consolidated the per-revision background explanations that had been left scattered through the body (the Context section, Rev.X notes on the DDL/config examples, etc.) into this Change Log section, leaving the body describing only the current specification. Cross-reference version numbers to other documents were also updated.
- **Rev.4**: Re-checked against the implementation and corrected §5's module structure (draft) to match: corrected `db/schema.sql` (a single file) to the actual `schema_metadata.sql`/`schema_thumbnails.sql` (split into two files), and added `ops/licenses.py` (`imgdb licenses`, Detailed Design §8.7), which had been missing.
- **Rev.5**: In response to a request to "make it work as-is on an English-language Windows environment too," reflected in §5's module structure the addition of an English/Japanese display-message switch (`imgdb/i18n.py`, the `--lang` option, default `en`) (Detailed Design Rev.21).
- **Rev.6**: In response to a request to "switch DBs between personal and work use (per client), and be able to point the DB's storage location at a shared drive/cloud storage to share it with other people," added requirements and architectural policy as a new §21 (planned as Phase5; policy finalized only, implementation not started). Concurrent multi-person writes were ruled out of scope, since SQLite WAL/faiss do not assume concurrent writes from multiple processes/machines, and an asynchronous sharing model was adopted instead: "one person (the owner) writes, others open the shared destination read-only to browse." The existing design of "one config.yaml = one independent ssd_root" was left unchanged, with only the DB snapshot under ssd_root being shared, never config.yaml itself. Added `sharing.mode` to the §10 configuration example, and added Phase5 to the §16 phased delivery plan. See GUI Wrapper Design Rev.21 and Detailed Design Rev.22 for details.
- **Rev.7**: Following Rev.6's "single fixed owner, others read-only" sharing model, a further request came in: "allow multiple people to take turns updating it." A design based on using cloud storage itself as a mutual-exclusion lock (fighting over a semaphore-like update flag) was rejected, since cloud sync is eventually consistent with no atomic test-and-set, and has no mechanism to auto-release a lock when a PC crashes. Optimistic concurrency control was adopted instead: detect conflicts right before publishing, auto-merge when safe, and otherwise discard and redo. To make this auto-merge safe, local sequence numbers (`INTEGER PRIMARY KEY AUTOINCREMENT`) such as `file_id`/`drive_id` are replaced with globally deterministic hash values computed from `volume_guid`, relative paths, etc. (confirmed that existing DBs can be migrated via an ID-rewrite tool with no re-scan required). Restructured §21 as "Multi-Profile Management and Multi-Person Sharing," with three sharing modes: `"owner"`/`"readonly"`/`"collaborative"`. Updated the estimate to about 16 person-days (replacing every intermediate estimate given along the way). The corresponding Detailed Design/GUI Wrapper Design revisions will be updated separately.
- **Rev.8**: Had an experienced project-management professional review §21 from a third-party perspective, as of Rev.7. The review raised: (a) collision detection (salt recomputation) was specified only for the migration tool, not for ongoing operation after migration; (b) the diff-computation method at publish time (aggregating `scan_sessions` vs. comparing against a local baseline) was left as an either/or, undecided; (c) checkout (deciding who is "first") still has the same kind of test-and-set race that §21.2 had ruled out elsewhere; (d) on conflict, the information needed to identify exactly what conflicts (`conflicting_hashes`) is computed but never used — everything gets discarded regardless; (e) the tie-break for finalizing a version number depends on each PC's wall clock, which is fragile against clock skew or tampering; (f) the wait time for "wait a bit, then re-check" was never given a concrete value. It also raised (g): given that Phase1, originally estimated at 14 days, required 23 revisions after trial use, is Phase5's roughly-16-day estimate too optimistic?
  All of these were addressed: (a) collision detection is now a standing mechanism attached to ID computation itself, not a migration-tool-only special case (§21.3). (b) The diff computation is now unified on "comparison against a lightweight baseline saved at checkout time"; the `scan_sessions`-aggregation option was dropped as a non-starter on accuracy grounds (§21.4, Detailed Design §8.1/§8.7). (c) The publish history changed from a single append-only log to one exclusively-created file per version number, and checkout's "first participant" decision now goes through the exact same path as publishing (attempting to claim version 1), eliminating the special-cased race window (§21.4). (d) Conflict resolution now partially merges: only the overlapping `content_hash` values are excluded, and the rest is merged (§21.4, §21.5). (e) The tie-break for the residual cloud-sync race now compares publisher IDs (a deterministic identifier) instead of the wall clock (§21.4, item 3). (f) This wait time will be finalized as an explicit config.yaml setting (Detailed Design §8.7). (g) §21.6's estimate now includes a separate trial-use buffer (5-8 days) based on the Phase1 track record.
- **Rev.9**: Completed the imgdb package (CLI core) implementation based on the policy finalized in Rev.7/Rev.8 (Detailed Design Rev.25; CLI Manual Rev.15 §5.11). Implemented global IDs (`compute_drive_id`/`compute_file_id`, the first 63 bits of a BLAKE3 hash), exclusive version-number claiming via `claim_seq` (a direct `O_CREAT|O_EXCL` creation rather than a temp-file-plus-rename), diff computation and partial merging via `check_and_merge`, `imgdb maintenance migrate-ids`, `imgdb share checkout`/`imgdb share publish`, and rejection of write commands under `"readonly"` mode (exit code 7) — adding 23 new tests, all of which pass along with the full existing suite. Two points changed from the original policy during implementation: (1) §21.4 had specified that `claim_seq` would "write to a temp file, then attempt a rename," but since rename does not guarantee the "fail if it already exists" exclusivity needed here, it was changed to a direct `os.open` with `O_CREAT|O_EXCL`. (2) An implementation review found that global-ID migration (`migrate-ids`) failed to include `vectors.wal` (the write-ahead log holding not-yet-checkpointed vectors) in the migration when the prior `scan` had been interrupted before its index checkpoint; this was fixed by replaying the WAL before migration and truncating it afterward (Detailed Design §8.7). The GUI wrapper's profile-management/sharing UI (GUI Wrapper Design, chapter 12) is out of scope for this revision and remains not started.
- **Rev.10**: Implemented the GUI wrapper's profile-management/sharing UI described in §12 of the GUI Wrapper Design Document. Added reading/writing `~/.imgdb/profiles.yaml`, profile switch/add/delete APIs, the sidebar profile bar and add-profile wizard, screen gating by read-only/collaborative mode, the backup screen's publish/sync cards, and the maintenance screen's migrate-to-global-IDs button, plus `--format json` on `share checkout`/`share publish` so the GUI can read structured job results. §21's policy is now implemented on both the CLI-core and GUI-wrapper sides; see GUI Wrapper Design Rev.26 for implementation details.
- **Rev.11**: In response to a request to generate a Japanese caption for a selected image using the already-built image feature DB, added and implemented new §22 (Phase6): requirements, VLM-selection policy, and scope. Added a VLM (default `Qwen/Qwen3-VL-8B-Instruct`) as a new model kind independent of CLIP search, scoped to "generate for one selected image on demand" only (batch generation is out of scope). See Detailed Design Rev.27 and GUI Wrapper Design Rev.28 for details.
- **Rev.12**: Real-world verification found that the VLM model's weight files are several GB to over ten GB and sit on disk even when the captioning feature is never used. Added new §22.7: both the CLI (`imgdb model status`/`download`/`remove`) and the GUI settings screen can now download/delete the model on demand, separately from the automatic download on `describe`. See Detailed Design Rev.28 for details.
- **Rev.13**: In response to a request to "let me pick from several VLMs well-suited to pairing with CLIP and download one, showing its storage and VRAM requirements at selection time," updated §22.2 and §22.7. Added `llava-hf/llava-1.5-7b-hf` and `llava-hf/llava-v1.6-mistral-7b-hf` — which adopt CLIP's own vision encoder directly — to the candidate list alongside lighter/heavier Qwen3-VL variants (2B/4B/8B), and let a user pick any of them to download and switch to via the CLI (`imgdb model list`/`use`) and the GUI (the settings screen's dropdown). Each candidate's estimated disk usage and per-quantization estimated VRAM usage are presented before downloading. See Detailed Design Rev.30 and GUI Wrapper Design Rev.30 for details.
- **Rev.14**: Re-checked this document against the implementation and the other documents in response to a request to bring the documentation up to date with the code and re-check consistency across documents, including any remaining references to outdated specs. Chapter 6's DB schema had fallen behind the implementation: added the `caption_ja`/`caption_model`/`caption_generated_at` columns and `files_caption_fts` (§22, Phase6) to the `files` table, and added the four tables `schema_meta`/`sync_state`/`checkout_baseline_files`/`checkout_baseline_drives` (§21, Phase5) — all of which already existed in `imgdb/db/schema_metadata.sql` but were missing from this chapter's DDL. Fixed the Phase5 node label in chapter 16's delivery diagram, which still read "(planned)" even though it already contradicted the adjacent Phase6 node and chapter 21's own heading; changed it to "(implemented)". Added `ops/share.py`/`ops/idmigrate.py` (Phase5) and `caption/describe.py` (Phase6) to chapter 5's module structure, which existed in the implementation but were missing from the list. Fixed the "truncated to 64 bits" wording in §21.3/§21.5, which contradicted both the implementation (an effective 63 bits, with the sign bit forced to 0) and the Rev.9 changelog entry's own "63 bits," to the 63-bit wording. Chapter 20 ("Next Steps") mentioned only Phase5 and not Phase6; added the missing reference. Also fixed the version numbers and project-status entries (a missing Phase6-complete item) in `README.md`/`README_EN.md`.
