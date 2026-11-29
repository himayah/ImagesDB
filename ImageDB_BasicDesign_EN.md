# External HDD Image Management / Similarity Search System — Basic Design Document (Rev.5)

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
│   ├─ metadata.py    # CRUD for drives/files/scan_sessions/vector_index_state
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
├─ ops/                # Drive identification, maintenance, backup (Detailed Design §8.7)
│   ├─ volume.py       # volume_guid resolution via ctypes (no extra package, no admin rights needed; verified in the field)
│   ├─ maintenance.py  # review_missing / confirm_delete / delete_drive (no interactive prompts, dry-run by default)
│   ├─ backup.py       # run_backup (online backup via SQLite VACUUM INTO)
│   ├─ lock.py         # OS-level exclusive lock preventing multiple concurrent instances (Detailed Design §8.7)
│   ├─ relocate.py     # ssd_root migration (Detailed Design §8.7)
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
```

Phase1 (the imgdb package and imgdb_gui) is implemented and ready for a trial run (§17). Phase2 onward has not yet been started.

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

Based on this basic design document, the detailed design ([ImageDB_DetailedDesign_EN.md](./ImageDB_DetailedDesign_EN.md)) finalizes the DDL and module interfaces, and Phase1 implementation is complete. What remains is the acceptance test against real data (§15).

## Change Log

This section records what changed and why in each revision; for the current specification, refer to the body of the document (§1 onward).

- **Rev.1**: Initial version. Written on the premise of implementing all the complexity needed at a scale of 10 million images (multi-drive management, ANN, WAL recovery, etc.) from the start; the vector-search memory estimate assumed migration "around 50 million images."
- **Rev.2**: Following a third-party review from the perspective of an experienced PM, five issues were raised: (a) an internal contradiction between the vector-search memory estimate and the migration policy, (b) a missing backup policy for SSD failure, (c) unverified real-world integration behavior of the library stack, (d) a missing implementation-effort/phased-delivery plan, and (e) missing acceptance criteria for search quality. An in-the-field walking-skeleton verification (§18) was performed: for (a), measured HNSW memory (about 2,460 bytes/item) confirmed that Rev.1's "migrate around 50 million images" contradicted the measurement, so the HNSW ceiling was corrected to 5 million (§13); for (b), a two-tier backup policy was newly added (§14); for (c), the trap where torch/torchvision silently get replaced with CPU builds was discovered and documented as a countermeasure; for (d), a WBS was added (§17); for (e), visual-inspection acceptance criteria were added (§15) — resolving all the issues raised. The plan to implement everything at a 10-million-image scale in one shot was also revised into a phased delivery starting from an MVP (§16).
- **Rev.3**: Updated the body to match what had been finalized/implemented in the detailed design (as of Rev.17 at the time): per-folder drive registration (subpath), `drives rename`/`delete`, the checkpoint interval's `growth_ratio`, the addition of `ops/lock.py`/`ops/relocate.py`, the known limitation that the default CLIP model is unsuited to Japanese text search, and that the guidance UX for opening a full-size image when the HDD is disconnected is implemented. Also consolidated the per-revision background explanations that had been left scattered through the body (the Context section, Rev.X notes on the DDL/config examples, etc.) into this Change Log section, leaving the body describing only the current specification. Cross-reference version numbers to other documents were also updated.
- **Rev.4**: Re-checked against the implementation and corrected §5's module structure (draft) to match: corrected `db/schema.sql` (a single file) to the actual `schema_metadata.sql`/`schema_thumbnails.sql` (split into two files), and added `ops/licenses.py` (`imgdb licenses`, Detailed Design §8.7), which had been missing.
- **Rev.5**: In response to a request to "make it work as-is on an English-language Windows environment too," reflected in §5's module structure the addition of an English/Japanese display-message switch (`imgdb/i18n.py`, the `--lang` option, default `en`) (Detailed Design Rev.21).
