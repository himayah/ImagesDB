# imgdb CLI Manual (Rev.21)

[Japanese version](./ImageDB_CLI_Manual.md)

User manual for "imgdb", the CLI (command-line tool) of the external HDD image management / similarity search system.

> [!NOTE]
> This manual is based on the specifications finalized in the [Basic Design](./ImageDB_BasicDesign_EN.md) (Rev.14) and [Detailed Design](./ImageDB_DetailedDesign_EN.md) (Rev.31). Phase 1 implementation (the imgdb core) is complete. Phase 5 (multi-profile management and multi-person sharing, section 5.11, Basic Design §21) is implemented on both the CLI core (the imgdb package) side and the GUI wrapper side (GUI Wrapper Design, chapter 12) — see [GUI Manual](./ImageDB_GUI_Manual_EN.md) §4.9. If any discrepancy is found with actual behavior (error message wording, output format details, etc.), update this manual to match the real system. See the "Change Log" at the end for past revision history and rationale.

---

## Table of Contents

1. [Assumed Hardware Configuration](#1-assumed-hardware-configuration)
2. [Setup Procedure on a Clean Windows Install](#2-setup-procedure-on-a-clean-windows-install)
3. [Configuration Before First Launch](#3-configuration-before-first-launch)
4. [How to Launch](#4-how-to-launch)
5. [Operating Procedures](#5-operating-procedures)
6. [How to Stop](#6-how-to-stop)
7. [Expected Errors and How to Handle Them](#7-expected-errors-and-how-to-handle-them)
8. [Impact of Installing and Running on the Environment](#8-impact-of-installing-and-running-on-the-environment)

---

## 1. Assumed Hardware Configuration

| Item | Requirement | Notes |
|---|---|---|
| OS | Windows 11 (64-bit) | Development and real-hardware verification was done on Windows 11 Pro (10.0.26300). Windows 10 is untested |
| CPU | No specific requirement | Used for image decoding and hash computation. More cores means faster scanning |
| GPU | NVIDIA, CUDA-capable | Used for feature extraction (CLIP inference) for similarity search. 8GB+ VRAM recommended. Real-hardware verification was done on an RTX 4080 (16GB VRAM) |
| RAM | 16GB+ (32GB recommended) | As the image count grows, the vector search index uses more memory (a few GB at 1 million images, roughly 12GB at 5 million). 32GB is enough to safely operate up to the design ceiling of 5 million images (Basic Design, chapter 13) |
| Disk (system) | 10GB+ free | Python itself plus the full library set (torch, etc.) uses about 4.4GB |
| External HDD | The existing HDD holding your images (USB 3.0 connection) | **imgdb never writes to this HDD (read-only access)** |
| External SSD | Storage location for the DB, thumbnails, and search index (USB 3.0 connection) | Capacity guideline: tens of GB for the current dataset (~1.6 million images), hundreds of GB at a future scale of 10 million images (Basic Design, chapter 11) |

> The design allows startup even without a GPU, or where CUDA is unavailable, but feature extraction then runs on the CPU and becomes dramatically slower (untested). This manual assumes an environment where a GPU is available.

---

## 2. Setup Procedure on a Clean Windows Install

### 2.1 Install Python

1. Download and run the Python 3.12 installer from [python.org](https://www.python.org/downloads/)
2. On the installer's first screen, **make sure to check "Add python.exe to PATH"** (forgetting this will break the commands below)
3. After installation, verify in a terminal (PowerShell):
   ```powershell
   python --version
   pip --version
   ```

### 2.2 Verify the GPU Driver

If you're using an NVIDIA GPU, install the latest Game Ready/Studio driver from the [NVIDIA website](https://www.nvidia.com/Download/index.aspx) first. **There is no need to separately install the full CUDA Toolkit** (the CUDA build of torch, described below, bundles its own runtime). After installing the driver, confirm it is recognized:

```powershell
nvidia-smi
```

OK if the GPU name and VRAM size are displayed.

### 2.3 Get the Repository

```powershell
git clone https://github.com/himayah/ImagesDB.git
cd ImagesDB
```

(If you don't use git, you can instead download and extract a ZIP via GitHub's "Code → Download ZIP".)

### 2.4 Create a Python Virtual Environment

To avoid dependency conflicts with other Python projects, create a dedicated virtual environment.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

(Run all subsequent commands in a terminal with this virtual environment activated. If you close the terminal, re-run `.venv\Scripts\Activate.ps1` next time.)

### 2.5 Install torch/torchvision (CUDA build)

> [!WARNING]
> **This is the single most important thing to get right.** Installing with `pip install torchvision` directly from plain PyPI installs the CPU-only build, and **GPU support silently stops working with no error or warning** (reproduced during real-hardware verification; see Basic Design, chapter 18). Always install from the CUDA build's distribution source exactly as shown below.

```powershell
pip install torch==2.5.1 torchvision==0.20.1 --index-url https://download.pytorch.org/whl/cu121
```

After installing, always verify:

```powershell
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

If it shows `True` (e.g. `2.5.1+cu121 True`), the GPU is usable. If it shows `False` or `+cpu`, redo this step with `--force-reinstall --no-deps` appended.

### 2.6 Install the Remaining Dependencies

To keep torch/torchvision from being unintentionally overwritten during the rest of the setup, install the remaining packages pinned via the repository's bundled `scripts/constraints.txt`.

```powershell
pip install -c scripts\constraints.txt open_clip_torch faiss-cpu imagehash blake3 pillow pyyaml
```

After installing, run `python -c "import torch; print(torch.cuda.is_available())"` again to confirm CUDA is still `True` (another package's dependency resolution can sometimes overwrite it).

### 2.7 Install imgdb Itself

Install it using the `pyproject.toml` at the repository root (Detailed Design, chapter 10.0).

```powershell
pip install -e .
```

After installing, confirm the command is available:

```powershell
imgdb --help
```

---

## 3. Configuration Before First Launch

> [!NOTE]
> **Prerequisite for this chapter**: work in a terminal with the virtual environment created in chapter 2 activated. If you open a new terminal, move to the folder where you placed the repository and run the following before any command below.
> ```powershell
> .venv\Scripts\Activate.ps1
> ```

### 3.1 Connect the External SSD and HDD

Connect the external HDD holding your images and the external SSD for DB storage to your PC (USB 3.0 ports recommended for both). After connecting, check the drive letters in Windows Explorer (e.g. `D:` for the image HDD, `E:` for the SSD).

### 3.2 Create config.yaml

Create a working folder on the SSD and place the configuration file there (see the directory layout in Basic Design, chapter 7).

```powershell
mkdir E:\ImageDB\config
notepad E:\ImageDB\config\config.yaml
```

Fill it in referring to the example below (based on the configuration example in Basic Design, chapter 10):

```yaml
paths: { ssd_root: "E:\\ImageDB" }
model:
  clip: { name: "ViT-B-32", pretrained: "laion2b_s34b_b79k", device: "cuda",
          batch_size: 128, max_wait_ms: 200, warmup_batches: 3 }
thumbnail: { long_edge: 256, format: "jpeg", quality: 85 }
hashing: { content_hash_algo: "blake3", phash_hash_size: 8 }
vector_index:
  backend: "faiss"
  thresholds: { flat_max_vectors: 1000000, hnsw_max_vectors: 5000000 }
  migrate_chunk_size: 100000
  checkpoint: { every_n_vectors: 1000, every_seconds: 60, growth_ratio: 0.02 }
lifecycle:
  missing_retention_days: 90
backup:
  dest: "F:\\ImageDB_Backup"   # Only if you have a separate drive available (see chapter 4)
pipeline:
  reader_threads: 1
  feature_backend: "thread"
  feature_workers: 6
  queue_sizes: { raw_bytes: 50, feature: 256, embedding: 1000 }
drives: []   # Leave this empty; it is appended to automatically by "drives register" (section 3.4)
```

Rewrite `ssd_root` to match the drive letter of the SSD you actually prepared. `thumbnail.format` is fixed at `"jpeg"` (any other value is rejected by config validation). `vector_index.checkpoint.growth_ratio` must be greater than 0 and at most 1 (default 0.02; a coefficient that auto-scales how often the index is flushed to disk based on the current vector count — normally no need to change it). After filling it in, you can check the configuration's validity alone, before running a scan or anything else (Detailed Design, chapter 10.1).

```powershell
imgdb --config E:\ImageDB\config\config.yaml config validate
```

If there are no problems, a message equivalent to `{"valid": true}` is shown (exit code 0). If an item is wrong, the error message points to it (exit code 2); fix it and re-run. Configuration errors — including when the `model.clip.name`/`pretrained` combination is not recognized by `open_clip` — are detected as a `ConfigError` at runtime, right before the model is actually used.

### 3.3 Tell imgdb Where the Config File Is

`imgdb` needs to know the location of the config file every time it starts. The lookup order is fixed as follows (Detailed Design, chapter 10.0.1):

1. The `--config <path>` option (specified explicitly per command, section 4.1)
2. The `IMGDB_CONFIG` environment variable
3. `.\config.yaml` in the current directory
4. If none apply, it exits immediately with an error (exit code 2)

The simplest approach is to set the environment variable (to have it read automatically every time you open PowerShell, add it to your PowerShell profile).

```powershell
$env:IMGDB_CONFIG = "E:\ImageDB\config\config.yaml"
```

### 3.4 Register a Drive

Register the external HDD holding your images with imgdb under a label (first time only).

```powershell
imgdb drives register --path D:\ --label "HDD-01"
```

Check the registration:

```powershell
imgdb drives list
```

### 3.5 Network Connection Needed Only the First Time

The CLIP model weights used for similarity search (about 580MB) are automatically downloaded from the Hugging Face Hub the first time you run `scan` or `search`. **An internet connection is only needed at that moment**; after that, it's cached on the SSD and runs fully offline. In environments without internet access (e.g. a corporate network), run it once beforehand in an environment that does have network access.

> If Windows developer mode is not enabled, this cache is stored as an actual file copy rather than a symbolic link, slightly increasing disk usage (Basic Design, chapter 18). This causes no functional problem, so it's fine to leave as-is if it doesn't matter to you.

---

## 4. How to Launch

> [!NOTE]
> **Prerequisite for this chapter**: work in a terminal with the virtual environment created in chapter 2 activated. If you open a new terminal, move to the folder where you placed the repository and run the following before any command below.
> ```powershell
> .venv\Scripts\Activate.ps1
> ```

imgdb is not a resident application. **Each command runs its own processing and the process exits when done** (it does not stay "running" in the background). The basic invocation form is:

```text
imgdb [--config <path>] [--verbose] <subcommand> [subcommand-specific options]
```

### 4.1 Global Options

| Option | Description |
|---|---|
| `--config <path>` | Specifies the location of config.yaml to use. If omitted, the `IMGDB_CONFIG` environment variable is checked, then `.\config.yaml` in the current directory |
| `--verbose` | Sets log output to DEBUG level (usually not needed. See Detailed Design, chapter 9) |
| `--quiet` | Suppresses `scan`'s single-line progress display (log file recording is not suppressed). Only `scan` is affected — `config relocate-ssd`, `index migrate`, and `backup run`'s progress displays cannot be suppressed with `--quiet`. See section 5.2 and Detailed Design, chapter 10.2 |
| `--lang {en,ja}` | Switches the language of displayed messages. Default is `en` (English). English is the default so it works out of the box on English-language Windows; specify `--lang ja` explicitly if you want Japanese. A CLI subprocess launched by the GUI wrapper inherits the GUI's own `--lang` setting as-is (GUI Wrapper Design, chapter 3) |
| `--version` | Shows imgdb's version and exits |
| `--help` | Shows the command list / usage and exits |

### 4.2 First Launch Example

```powershell
imgdb --help
```

If this shows the subcommand list without error, the installation succeeded.

---

## 5. Operating Procedures

> [!NOTE]
> **Prerequisite for this chapter**: work in a terminal with the virtual environment activated (chapter 2; re-run `.venv\Scripts\Activate.ps1` if you open a new terminal). Each command also needs to be able to resolve the location of config.yaml. Unless you have already set the `IMGDB_CONFIG` environment variable (section 3.3), add `--config <path to config.yaml>` right after `imgdb` in each example command below.

Typical usage flow:

```mermaid
flowchart LR
    A["drives register<br/>(first time only)"] --> B["scan<br/>(first time = full, then = incremental)"]
    B --> C["search<br/>(text/image/similar/duplicates/metadata)"]
    C --> D["export<br/>(export search results as HTML)"]
    B -.periodically.-> E["backup run"]
    B -.as needed.-> F["maintenance *<br/>(consistency check, missing-file cleanup)"]
```

### 5.1 Drive Management

```powershell
# Register a new drive (the entire drive)
imgdb drives register --path D:\ --label "HDD-01"

# You can also register at folder granularity (everything under it becomes scannable)
imgdb drives register --path D:\Photos\2024 --label "2024 Photos"

# List registered drives/folders (the first column is drive_id)
imgdb drives list

# If another program (e.g. the GUI wrapper) needs to read this, JSON output is also available
imgdb drives list --format json
```

The display name (label) can be changed later. For `--drive-id`, use the ID shown in the first column of `drives list` (since the label can change, always use this internal ID for identification).

```powershell
imgdb drives rename --drive-id 1 --label "2024 Photos (organized)"
```

Deleting a registration completely removes, from the database, all metadata/thumbnail/similarity-search data that was scanned from that drive/folder (the original image files themselves are never deleted). The default is a dry run (only shows the count; changes nothing); it only executes once you add `--yes`. Since this cannot be undone, always check the count before adding `--yes`.

```powershell
# First check how many items would be deleted (dry run, changes nothing)
imgdb drives delete --drive-id 1

# After confirming, actually delete
imgdb drives delete --drive-id 1 --yes

# --format json returns {"file_count": <count>, "executed": <whether it ran>}
imgdb drives delete --drive-id 1 --format json
```

### 5.2 Scan (Ingesting Images)

```powershell
# Scan by specifying a registered label
imgdb scan --drive HDD-01

# You can also specify drive_id (unaffected even if the label changes)
imgdb scan --drive-id 1
```

Specify only one of `--drive` or `--drive-id` (specifying both is an error).

- The first scan is a full scan; subsequent scans are automatically incremental (diff-based) (Basic Design, chapter 8)
- To explicitly force a full rescan, add `--full`
- Counting the target file count runs on a background thread separate from the scan itself, so it never delays the scan's own start (Detailed Design, chapter 10.2). Until the count finishes, `[scan] <processed> processed (counting total files...)` is shown on stderr; once the count finishes (or once a provisional value becomes available even mid-count), the display switches to the progress-percentage form below. This target file count (the denominator) is also used as-is by the GUI's progress bar, but while the count is still catching up, the denominator keeps increasing, and the percentage may temporarily appear to drop:
  ```text
  [scan] 12345/160000 (7.7%)
  ```
  Both forms update every 2 seconds; add `--quiet` to suppress this display. When the scan completes, a one-line summary like `[scan] Done: <processed> processed (added n / updated n / skipped n / missing n)` is shown
- You can also check scan progress from another terminal by running `imgdb status` (it just displays the running session from scan_sessions, so it's always safe to check this without affecting the scan)
- An initial full scan of a 1.6TB dataset takes **several hours (roughly 3.7–7.4 hours)** (Basic Design, chapter 12). Make sure the PC does not sleep while it runs

### 5.3 Search

```powershell
# Search for similar images by text (looks for images "about" the text, not images that "look like" it)
# Can be narrowed with --after (earliest capture date) and --camera (camera name); both optional
imgdb search text "beach" --top-k 30 --after 2018-01-01 --camera "Canon"

# Search for images similar to a local image file
imgdb search image .\query.jpg --top-k 30

# Search for images similar to a registered file ID
imgdb search similar --file-id 12345 --top-k 20

# Find near-duplicate images
imgdb search dup --phash-threshold 6

# Explicitly specify the reference file
imgdb search dup --file-id 12345 --phash-threshold 6

# Filter by file name, capture date, camera, and storage drive (fast metadata search, no embedding used)
imgdb search meta --name "IMG_" --camera "Canon" --after 2020-01-01 --before 2020-12-31 --drive-label "HDD-01"

# Can also filter by image width/height in pixels and file size in bytes (--width/--height/--size are all
# optional; the value is a range expression like ">=72", using "and" for rows inside a range (both
# conditions) or "or" for rows outside a range (either condition); combines with the filters above via AND)
imgdb search meta --width ">=3000"
imgdb search meta --width ">=1920 and <=4000"
imgdb search meta --width "<=100 or >=4000"
```

> **Use English search keywords.** The default CLIP model (ViT-B-32 / laion2b_s34b_b79k) has a text encoder trained on an English-centric vocabulary, so passing Japanese (e.g. "ビーチ") is not recognized as meaningful words and produces results unrelated to the image content. This is a known limitation of the model's characteristics, not a bug (`search image`, `search similar`, `search dup`, and `search meta` use the image/metadata directly, so they are unaffected by this limitation).

All of these accept `--format json` to output structured JSON instead of a display-oriented table (Detailed Design, chapter 10.3). Not needed for a human reader, but used when another program (e.g. the GUI wrapper) ingests the results.

### 5.3.1 Generating a Japanese Caption for an Image (describe)

Uses a Vision-Language Model (VLM, default `Qwen/Qwen3-VL-8B-Instruct`) to generate a Japanese caption for one selected image (Basic Design, chapter 22, Phase6). This loads a model separate from CLIP search on every call, so the first run can take a few minutes, including the model download.

```powershell
# Generate a caption for a given file_id (display only, not saved to the DB)
imgdb describe --file-id 12345

# With --write-db, the generated caption is saved to files.caption_ja
imgdb describe --file-id 12345 --write-db

# A saved caption can be full-text searched via search meta --caption
# (3+ character queries use FTS; 1-2 character queries fall back to LIKE automatically)
imgdb search meta --caption "海辺"

# --format json returns {"file_id","caption_ja","model","written"} (same shape even without --write-db)
imgdb describe --file-id 12345 --format json
```

(The caption itself is always generated in Japanese by the VLM, so the search term here must be Japanese too — an English term such as "beach" would not match anything.)

This is an error (exit code 1) if the drive/folder holding the original file is not connected (there is no fallback to the thumbnail). If `model.vlm.device: cuda` is left set while no GPU is available, this fails the same way CLIP search does (exit code 5).

### 5.3.2 Selecting / Downloading / Removing the Captioning Model (model)

The VLM model's weight files are several GB to over ten GB, and sit on disk doing nothing while the captioning feature is never used. Separately from the automatic download on `describe`, you can download it only when you need it and delete it again once you no longer do (Basic Design ch. 22.7, Phase6). You can also pick any model from a list of candidates that includes ones well-suited to pairing with CLIP (CLIP/SigLIP-family vision encoders), and switch the model in use (Phase6 extension). `status`/`list`/`download`/`remove` are light operations that never load the model, so they work even without a GPU.

```powershell
# List the selectable models (each entry shows estimated disk usage, estimated VRAM usage,
# vision encoder type, whether it's downloaded, and whether it's currently in use)
imgdb model list

# Check whether the model currently set in config.yaml's model.vlm.name is downloaded, and how much space it uses
imgdb model status

# Check the state of any model (omit --name to target config.yaml's current value)
imgdb model status --name Qwen/Qwen3-VL-4B-Instruct

# Fetch it if not already downloaded (writes to the same location as describe's automatic
# first-use download; omit --name to target config.yaml's current value; prints the
# estimated size/VRAM usage before downloading)
imgdb model download --name llava-hf/llava-1.5-7b-hf

# Delete it once no longer needed (frees disk space; downloading it again re-fetches it)
imgdb model remove --name llava-hf/llava-1.5-7b-hf

# Switch the model that describe/the GUI's "Generate caption" uses from now on (only saves to
# config.yaml; does not download automatically. If not yet downloaded, it is downloaded
# automatically the next time describe runs)
imgdb model use --name Qwen/Qwen3-VL-4B-Instruct
```

`list`/`status`/`download`/`remove`/`use` all support `--format json`.

The candidates `model list` presents (`VLM_MODEL_PRESETS` in `imgdb/config.py`) are:

| repo id | approx. params | vision encoder | approx. disk | approx. VRAM (none/int8/int4) |
| --- | --- | --- | --- | --- |
| `Qwen/Qwen3-VL-2B-Instruct` | 2B | Qwen3-VL-specific | ~4.5GB | ~6.0/3.5/2.5GB |
| `Qwen/Qwen3-VL-4B-Instruct` | 4B | Qwen3-VL-specific | ~8.0GB | ~9.5/5.0/3.0GB |
| `Qwen/Qwen3-VL-8B-Instruct` (default) | 8B | Qwen3-VL-specific | ~16.0GB | ~18.0/9.5/5.5GB |
| `llava-hf/llava-1.5-7b-hf` | 7B | OpenAI CLIP ViT-L/14-336px | ~14.0GB | ~15.5/7.7/4.7GB |
| `llava-hf/llava-v1.6-mistral-7b-hf` | 7B | OpenAI CLIP ViT-L/14-336px (higher resolution) | ~15.0GB | ~16.5/8.5/5.0GB |

These disk/VRAM figures are rough estimates taken from Hugging Face model cards and similar sources, and vary by runtime environment. `--name` also accepts any Hugging Face repo id not in this list (limited to models that work through transformers' `AutoModelForImageTextToText`/`AutoProcessor`). The LLaVA entries use CLIP's vision encoder directly, but since their LLM is English-centric, caption quality/fluency for the Japanese instruction in `model.vlm.prompt` may be weaker than the Qwen3-VL family.

### 5.4 Viewing Search Results (HTML Export)

```powershell
imgdb export --query-id <the ID shown by the previous search> --out .\result.html
```

Double-clicking the generated `result.html` and opening it in a browser shows a list with thumbnails. **Viewing this HTML is itself outside the scope of the CLI — a human does it in a browser** (Detailed Design, chapter 10).

### 5.5 Maintenance

```powershell
# Check the consistency of metadata.db and thumbnails.db (read-only)
imgdb maintenance check-consistency

# List files not seen for 90+ days (read-only, changes nothing)
imgdb maintenance review-missing

# To temporarily change the retention period (overrides config.yaml's lifecycle.missing_retention_days)
imgdb maintenance review-missing --retention-days 30

# After reviewing the list, actually mark them as deleted (nothing changes unless --yes is given)
imgdb maintenance confirm-delete --all-reviewed --yes

# Individual file_ids can also be specified (--file-id can be repeated)
imgdb maintenance confirm-delete --file-id 101 --file-id 102 --yes

# Delete orphaned thumbnails
imgdb maintenance gc-thumbnails
```

`confirm-delete` is designed to never prompt interactively (no y/n wait). If you forget `--yes`, it only shows the "this would be deleted" list and changes nothing (dry run). The deletion itself is batched internally in chunks of 500, so even with a large target count it is far faster than processing items one at a time.

`check-consistency` and `review-missing` also support `--format json` (Detailed Design, chapter 10.3).

### 5.6 Backup

```powershell
imgdb backup run --dest F:\ImageDB_Backup --tier 1
```

- `--tier 1` (default): metadata.db and the vector index only (required, roughly weekly)
- `--tier 2` or `--tier all`: also includes the thumbnail DB (optional). **In the implementation, `--tier` treats any value other than `1`/`2` (e.g. a typo) as `all`** (it is not an error). To avoid unintentionally backing up the thumbnail DB as well, always specify exactly `1`, `2`, or `all`
- If `--dest` is omitted, config.yaml's `backup.dest` is used when set. If `--dest` is omitted and `backup.dest` is also unset, it errors with "`--dest` was not given, and config.yaml's backup.dest is not set either" and exits with code 2
- It's fine to run a backup even while a scan is in progress (safe thanks to SQLite's `VACUUM INTO` mechanism; Detailed Design, chapter 8.7)
- You can automate this by registering the same command in Windows Task Scheduler (no interactive confirmation, so unattended execution is possible)
- **Running it repeatedly against the same `--dest` always succeeds** (whether the previous run finished normally, or ended in an interruption/crash) (Detailed Design, chapter 8.7). Internally it copies to a temporary file and then swaps it in under the final name, so there is no need to manually clean up after a previous run. The previous successful backup remains unchanged until the swap completes, so a failure in this run never loses the previous one

### 5.7 Checking / Migrating the Vector Index

```powershell
# Check the current index type and vector count
imgdb index status

# Migrate once the count approaches the threshold (Basic Design, chapter 13)
imgdb index migrate --to hnsw
imgdb index migrate --to ivf_pq
```

`index status` also supports `--format json` (`migrate` does not, being an execution command).

If `index migrate` is interrupted mid-run (`Ctrl+C`, a forced kill, etc.), the new index under construction is **restarted from scratch rather than resumed** (the old index is left untouched and remains usable for search; see chapter 7). Since the migration itself only takes a few minutes (measured at around 6 minutes even at 5 million vectors), there is no two-step confirmation before interrupting, unlike `config relocate-ssd` (section 5.9).

### 5.8 Checking Overall Status

```powershell
imgdb status
```

Shows a summary of the registered drive count, total file count, index type and vector count, and more. If a scan is running, its progress is also shown (section 5.2). `--format json` output is also supported.

### 5.9 Changing the DB Storage Location (Moving It)

If you did a trial run in a temporary location such as an internal drive without an SSD, and later obtained an SSD for DB storage, this moves `ssd_root` to the new location without losing existing data.

```powershell
imgdb config relocate-ssd --dest E:\ImageDB
```

- The destination (`--dest`) must be an empty folder (create a non-existent folder beforehand). It errors before starting if free space is less than the total size at the source. If the destination given is the same folder as the current `ssd_root`, it also aborts with a clear error before attempting to copy
- Once run, it copies everything under db/ and index/ to the destination in full, then verifies integrity, and only switches `config.yaml`'s `paths.ssd_root` to the new location if verification passes. **Nothing is ever written to the source while copying/verifying, so whatever happens partway through, the source data remains untouched**
- The copy does not support resuming a partial transfer. **If interrupted, the next run starts over from scratch** (this can take several hours at tens/hundreds of GB scale). Because of this, a single `Ctrl+C` does not interrupt it — it just shows a warning ("Aborting now means the copy will start over from scratch next time. If you really want to abort, press Ctrl+C again within 10 seconds.") and continues. To really interrupt, press `Ctrl+C` a second time within 10 seconds
- For a termination with no chance to show a warning, such as `taskkill /F` or a PC crash, the result is always the "starts from scratch next time" behavior. Any incomplete copy left at the destination is automatically cleared and restarted from scratch the next time you re-run with the same `--dest`, so there's nothing to clean up manually
- The source folder is **never automatically deleted** on completion. Delete it manually once you've confirmed the new location works correctly
- While running, `scan`/`index migrate`/`maintenance confirm-delete --yes`/`maintenance migrate-ids`/`drives delete --yes`/`share checkout` cannot be run concurrently against the same `ssd_root` (subject to the multi-launch-prevention lock in chapter 8.5; exit code 6)

When done via the GUI wrapper, you just pick the destination folder in the setup-screen wizard, and the GUI runs the command above on your behalf (see the GUI Manual).

### 5.10 Checking Third-Party Tools and Licenses in Use

```powershell
imgdb licenses
```

Lists the name, version, and license type of the Python packages imgdb actually uses (including not just direct dependencies but also indirect ones such as torch and numpy).

```powershell
imgdb licenses --format json
```

If a package's metadata does not state its license type in a machine-readable form, it is shown as "Unknown" (this does not mean there is no license at all — it means checking requires looking at that package's own distribution or repository). For packages where only the full license text is embedded in the metadata with no short identifier, the first line of the full text is used as a provisional label, annotated with "(estimated)". The same content can also be seen on the GUI wrapper's "Info" screen (see the GUI Manual).

This command can be run regardless of whether config.yaml exists or what it contains (it never accesses the DB, index, etc.).

### 5.11 Multi-Profile Management and Multi-Person Sharing (Phase5)

A feature for switching DBs between uses (personal/work, per client, etc.) or for pointing the DB's storage location at a shared drive (NAS/SMB, etc.) or a cloud-storage sync folder to share it with other people (Basic Design §21). Used by adding a `sharing` section to config.yaml (no addition needed for the default `"owner"` mode, which behaves exactly as today).

```yaml
sharing:
  mode: "owner"                        # "owner" (default) | "readonly" | "collaborative"
  shared_dest: null                     # required only for "collaborative". Path to the shared destination folder
  publish_recheck_delay_seconds: 10.0   # wait time before the post-publish re-check (for cloud-sync folders)
```

**Migrating to global IDs (a prerequisite for `"collaborative"` mode)**: so that files added by different people with no coordination never collide on ID, the local DB's IDs (`file_id`, `drive_id`) must be rewritten once into "hash values deterministically computed from content" (no re-scan needed; takes seconds to minutes).

```powershell
imgdb maintenance migrate-ids
```

- If already migrated, this does nothing and exits with code 0 (safe to re-run)
- If verification fails, the original DB and index are left completely unchanged, and the process exits with code 1 (check the log and re-run)
- Not required for `"owner"`/`"readonly"` modes (you can keep using them as-is)

**Creating/joining a shared destination (`share checkout`)**: run this once, on the profile that is about to start collaborating.

```powershell
imgdb share checkout --dest \\NAS\ImageDB_Shared

# --format json returns {"dest","seq"} (the shared destination's version number at checkout time)
imgdb share checkout --dest \\NAS\ImageDB_Shared --format json
```

- If the given shared destination has nothing in it yet, the local DB is published there as-is, and this profile becomes the first participant for that destination
- If the shared destination already has data, **the local DB is replaced with its contents** (whatever was in the local DB before this is lost). For this reason, run `share checkout` only on a profile you are willing to discard, before you start collaborating
- On success, config.yaml's `sharing.mode` is automatically rewritten to `"collaborative"`, with `sharing.shared_dest` set to the given path
- The local DB must already have been migrated to global IDs beforehand (if not, this fails with an error prompting you to run `imgdb maintenance migrate-ids`, exit code 2)

**Publishing updates (`share publish`)**: after checking out, update the local DB as usual (via `scan`, etc.), then run this whenever you want to publish.

```powershell
imgdb share publish
```

- If `--dest` is omitted, config.yaml's `sharing.shared_dest` (set automatically at checkout) is used
- If no one has published since you did, your update is published as-is (exit code 0)
- If another profile already published since you did, and the changes were to different files/drives, they are auto-merged and published together (exit code 0)
- If both sides independently changed the same file's state, only the overlapping portion is excluded as "conflicted with someone else's update and was not incorporated," and the rest is published (exit code 3). The excluded file's local state is left unchanged, and gets overwritten with the shared destination's contents at the next `share checkout`
- If the overlap covers the entirety of your update, nothing is published (exit code 3)
- If the shared destination is a cloud-sync folder (OneDrive/Google Drive, etc.), the post-claim re-check (after `sharing.publish_recheck_delay_seconds` seconds) may discover that sync delay let another participant's write create a diverging copy, in which case your publish can be invalidated (exit code 1 — re-running `share publish`, which rebuilds on top of the latest content, resolves it)
- `--format json` returns `{"dest","conflicting_hashes","nothing_published","invalidated","published"}`

**Setting up a read-only viewing profile (`"readonly"`)**: anyone who only wants to browse the shared destination creates a separate config.yaml whose `paths.ssd_root` points directly at the shared destination itself (no checkout needed).

```yaml
paths:
  ssd_root: \\NAS\ImageDB_Shared
sharing:
  mode: "readonly"
```

- Under this config.yaml, `drives register/rename/delete`, `scan`, `maintenance confirm-delete/gc-thumbnails/migrate-ids`, `index migrate`, `config relocate-ssd`, `share publish`, and `describe --write-db` are all rejected immediately, before doing anything (exit code 7). Read-only commands (`search`, `status`, `drives list`, etc.) work as usual
- `model download`/`model remove`/`model use` act only on the local-only model cache and the local-only config.yaml, so they are exempt from this rejection (they work even on a readonly profile)
- The CLIP model cache (hundreds of MB or more) is not stored at the shared destination; it goes to a local-only folder per viewer (`~/.imgdb/shared_cache/`), to avoid bloating the shared destination or its sync footprint

**Known limitations** (see Basic Design §21.5 for details): multiple people writing **at the same time** (real-time collaborative editing) is out of scope; only a "take turns updating" workflow is supported. The original full-size images themselves are never shared — only thumbnails, metadata, and the vector index are. On cloud-sync folders (OneDrive, Google Drive, etc.), opening the shared destination before sync has finished may briefly show a mix of old and new data; confirm sync has completed before opening it.

---

## 6. How to Stop

> [!NOTE]
> **What this chapter covers**: how to stop processing that is already running, and what happens when you do — no additional setup is needed. The main action is pressing `Ctrl+C` in the terminal where the process is running.

- Each command **exits automatically** once its processing is done. There is no explicit "stop command"
- To stop a long-running operation such as `scan` partway through, press `Ctrl+C` in the terminal. You may lose the file currently being processed, but the next `scan` run automatically resumes from the diff (the resumability guarantee in Basic Design, section 8.3). **Data is never corrupted.** If `scan` is interrupted with Ctrl+C, it exits with code 1
- **Exception: only `config relocate-ssd` (section 5.9) behaves differently with `Ctrl+C`.** A single press does not interrupt it — it just shows a warning and continues; only a second press within 10 seconds actually interrupts it (exit code 3). This is because, unlike other commands, interrupting it means "starting over from scratch" (it cannot resume), so this guards against wasting a long copy due to an accidental keypress (Detailed Design, chapter 8.7)
- Data is likewise never corrupted if terminated by a method other than `Ctrl+C` (ending the task in Task Manager, closing the terminal, a power loss, etc.). You only lose the portion that was in progress, and the next `scan` run automatically resumes via the diff scan. The multi-launch-prevention lock that `scan` was holding (chapter 8.5) is also automatically released by the OS in this case, so no manual cleanup such as deleting a lock file is ever needed
- Before disconnecting the external HDD/SSD, confirm that no `imgdb` command is currently running (using Explorer's "Safely Remove Hardware" is recommended)

---

## 7. Expected Errors and How to Handle Them

> [!NOTE]
> To actually try the commands in this table yourself, you need the same prerequisites as chapter 5 (virtual environment activated, config.yaml location specified).

| Situation | Exception / exit code | What to do |
|---|---|---|
| config.yaml content is invalid (a path doesn't exist, an invalid model name, thresholds in the wrong order, `thumbnail.format` other than `jpeg`, `growth_ratio` out of range, etc.) | `ConfigError` / exit code 2 | Fix the item shown in the error message in config.yaml and re-run |
| The `--drive`/`--drive-id` given to `scan` is not registered | Exit code 2 | Check the correct label/drive_id with `drives list`, or register it with `drives register` |
| A registered drive/folder is not connected (volume_guid cannot be resolved) | Exit code 4 (during scan; internally, a `DriveNotFoundError` exception class is defined but never actually raised — the code returns exit code 4 directly once it detects this situation) | Check whether the external HDD in question is connected. If volume_guid changed (e.g. it was reformatted on another PC), re-run `drives register` |
| Some files are corrupted / unreadable | `CorruptImageError` (per-file; the overall run continues) / the scan as a whole exits with code 3 | Check the log file to see which files were skipped. Processing itself does not stop |
| Index migration (`index migrate`) failed verification or was interrupted | `IndexMigrationError` / exit code 1 | **The old index is kept as it was before migration, so no data is lost.** Check the log and re-run `index migrate` (**it starts over from scratch rather than resuming, but only takes a few minutes**) |
| `maintenance check-consistency` found orphaned records | `ConsistencyError` / exit code 3 | Not auto-repaired. Review the content, and if unneeded, delete with `maintenance gc-thumbnails` |
| The SSD/HDD is out of free space | (an OS I/O error, exit code 1) | Free up space and re-run. The scan can resume partway through |
| GPU not recognized / CUDA unavailable while running `scan` or `search text/image/similar` | `GpuNotAvailableError` / exit code 5 (Detailed Design, chapter 9) | Redo the steps in section 2.5 if `python -c "import torch; print(torch.cuda.is_available())"` shows `False`. To run without a GPU anyway (slowly), change config.yaml's `model.clip.device` from `"cuda"` to `"cpu"` (in that case it does not error, and continues with only a warning log) |
| `backup run` omitted `--dest` and config.yaml's `backup.dest` is also not set | Exit code 2 | Specify `--dest`, or set `backup.dest` in config.yaml |
| `confirm-delete` was given neither `--file-id` nor `--all-reviewed` | Exit code 2 | Specify one of them and re-run |
| `confirm-delete` had 0 matching targets (whether a dry run or an actual run) | Exit code 1 | Review your conditions (if using `--all-reviewed`, check for matches with `review-missing`) |
| The `--drive-id` given to `drives rename` is not registered, or the new label is already used by a different drive_id | Exit code 2 | Check the correct drive_id with `drives list`. For a duplicate label, specify a different display name |
| The `--drive-id` given to `drives delete`/`scan --drive-id` is not registered | Exit code 2 | Check the correct drive_id with `drives list` |
| The path given to `search image` does not exist, or cannot be read as an image | Exit code 2 | Check the path. In the GUI, this is entered directly into the "image file path" field, so watch out for typos or stray quotes from copy-pasting |
| `scan`/`index migrate`/`maintenance confirm-delete --yes`/`maintenance migrate-ids`/`config relocate-ssd`/`drives delete --yes`/`share checkout` was already running against the same SSD (`ssd_root`) (multiple launch) | `AlreadyRunningError` / exit code 6 (Detailed Design, chapter 8.7 and chapter 9) | Wait for the running job to finish and re-run. The lock is managed automatically by the OS, so whether the previous run ended normally or was force-killed, it is already released once that process has exited. There's no need to manually delete the `imgdb.lock` file itself (chapter 8.5). If this error keeps appearing, check in Task Manager whether another imgdb process is really still running |
| `config relocate-ssd`'s destination folder is not empty, is the same path as the source, or has insufficient free space | `RelocationError` / exit code 2 (Detailed Design, chapter 8.7 and chapter 9) | Specify an empty folder (different from the source), or free up space and re-run. Neither the source nor the destination is changed |
| `config relocate-ssd`'s copy or integrity verification failed | `RelocationError` / exit code 1 | Check the log. The source remains untouched, so once the issue is resolved, simply re-run with the same `--dest` (any incomplete copy left at the destination is automatically cleared before starting over) |
| The user interrupted `config relocate-ssd` via the two-step `Ctrl+C` | Exit code 3 (section 5.9) | The interruption is safe and the source is untouched. Resuming is not possible, so re-run the same command to start over from scratch if needed |
| A write command (drives register/rename/delete, scan, maintenance confirm-delete/gc-thumbnails/migrate-ids, index migrate, config relocate-ssd, share publish) was run against a config.yaml with `sharing.mode: "readonly"` | `ReadOnlyModeError` / exit code 7 (section 5.11, Basic Design §21) | Expected rejection — this is a read-only profile. If a write is needed, do it from a different (non-readonly) profile. Nothing was changed in the DB, index, or config.yaml |
| `sharing.mode: "collaborative"` was set, but the local DB has not been migrated to global IDs | `ConfigError` / exit code 2 (section 5.11, Basic Design §21.3) | Run `imgdb maintenance migrate-ids`, then retry `share checkout` / the command |
| `maintenance migrate-ids` failed verification | `IdMigrationError` / exit code 1 (section 5.11) | **The original DB and index are left completely unchanged, so no data is lost.** Check the log and re-run `migrate-ids` (it starts over from scratch, but only takes a few minutes) |
| `share checkout`'s shared destination is not migrated to global IDs, or `--dest` was omitted | Exit code 2 | Specify `--dest`, or run `migrate-ids` beforehand |
| `share publish` omitted `--dest` and config.yaml's `sharing.shared_dest` is also unset (i.e. `share checkout` was never run) | Exit code 2 | Run `share checkout --dest <shared destination>` first |
| `share publish`: some or all of your update conflicted with someone else's update | Exit code 3 (section 5.11, Basic Design §21.4) | Not an error — a normal outcome. Review the "excluded due to conflict" file list shown, redo those files if needed, then re-run. The non-conflicting portion has already been published |
| The `--file-id` given to `describe` is not registered | Exit code 1 (section 5.3.1, Basic Design §22) | Check the correct file_id, e.g. via `search meta` |
| The drive/folder holding `describe`'s target file is not connected, or the file itself is missing | Exit code 1 (section 5.3.1) | Connect the external HDD in question and re-run |
| GPU not recognized / CUDA unavailable while running `describe` | `GpuNotAvailableError` / exit code 5 (section 5.3.1) | Same as `search text`, etc. Changing config.yaml's `model.vlm.device` to `"cpu"` lets it run (slowly) |
| `describe --write-db` was run against a config.yaml with `sharing.mode: "readonly"` | `ReadOnlyModeError` / exit code 7 (section 5.3.1, Basic Design §22) | Without `--write-db` (display only), this is not rejected. If saving is needed, do it from a different (non-readonly) profile |

---

## 8. Impact of Installing and Running on the Environment

### 8.1 Disk Impact

| Item | Impact |
|---|---|
| Python packages (inside the virtual environment) | About 4.4GB (mostly torch itself, measured on real hardware; see Basic Design, chapter 18) |
| CLIP model cache | About 580MB (`E:\ImageDB\models\huggingface\`. Configured to live on the SSD, so it does not consume C: drive space) |
| Metadata / thumbnail DB | Grows with image count (tens of GB at 1.6 million images, hundreds of GB at 10 million; Basic Design, chapter 11) |
| Original image files (on the HDD) | **Never changed, moved, or deleted** (accessed read-only) |

### 8.2 System Impact

- Does not modify the Windows registry or system environment variables. All installation is confined inside the virtual environment (the `.venv` folder)
- The `HF_HOME`/`TORCH_HOME` environment variables are set temporarily only while an imgdb command is running (within that process), and do not affect OS-wide environment variables (Basic Design, chapter 7)
- Retrieving a drive's volume GUID (a Windows API call) is a read-only query and requires no administrator privileges (verified on real hardware)

### 8.3 Network Impact

- Normal operations (scan, search, backup, etc.) all run entirely locally and never communicate externally
- Only the first-time CLIP model download triggers communication with the Hugging Face Hub (`huggingface.co`) (section 3.5)

### 8.4 GPU Impact

- During feature extraction (CLIP inference), it uses a few hundred MB to 1GB of VRAM. Running heavy GPU workloads concurrently with another GPU-using application (a game, another AI tool, etc.) may slow things down

### 8.5 Preventing Multiple Launches

`imgdb scan`, `imgdb index migrate`, `imgdb maintenance confirm-delete --yes`, `imgdb maintenance migrate-ids`, `imgdb config relocate-ssd`, `imgdb drives delete --yes`, and `imgdb share checkout` can each run only once at a time against the same SSD (`ssd_root`) (Detailed Design, chapter 8.7). Running these commands creates an empty lock file at `<ssd_root>\imgdb.lock` (if it doesn't already exist), and the OS tracks which process holds the lock. If another imgdb process is already running one of the commands above, a new attempt exits immediately with `AlreadyRunningError` (exit code 6, chapter 7) with no waiting.

This lock is tied to an OS file handle; the file's mere "existence" is not itself the lock. So no matter how the process ends (normal exit, `Ctrl+C`, a forced kill in Task Manager, a crash, a power loss), the OS always releases it when the process exits. **There is never any need to manually delete the `imgdb.lock` file or perform any kind of lock-release operation** (if deleting it doesn't fix things, check in Task Manager whether another imgdb process is genuinely still running).

Note that `imgdb backup run`, `maintenance gc-thumbnails`/`check-consistency`/`review-missing`, `drives register`/`list`/`rename`, and a dry-run `drives delete` (without `--yes`) are exempt from this lock, and can run concurrently with a running `scan` as before (section 5.6, Detailed Design, chapter 12.2).

---

## Change Log

This section records what changed in each revision and why; refer to the chapters above for the current specification.

- **Rev.1**: Initial version.
- **Rev.2**: Updated the relevant sections to match three specifications finalized in Detailed Design Rev.4 (config.yaml lookup order, behavior when GPU/CUDA is unavailable, progress display format for long-running commands).
- **Rev.3**: Reflected the expanded scope of `--format json` and the new `imgdb config validate` command (Detailed Design Rev.5), added during the GUI wrapper design process.
- **Rev.4**: Reflected multi-launch prevention (an OS-level exclusive lock, Detailed Design Rev.6).
- **Rev.5**: Added the `imgdb config relocate-ssd` command (Detailed Design Rev.7, a way to change the storage location before an SSD has been procured).
- **Rev.6**: Reflected the fix for a defect where `backup run` always failed on the second and later run against the same destination (Detailed Design Rev.8), and noted that `index migrate` restarting from scratch on interruption has little practical impact.
- **Rev.7**: Reflected the resolution (Detailed Design Rev.10, Rev.11) of three implementation defects found during real-hardware trial runs (a duplicate `--config` definition in `config validate` causing misbehavior via the GUI, `scan`'s progress display lacking a total count so a percentage couldn't be computed, and the GUI's "cancel" button failing to stop a scan).
- **Rev.8**: Reflected moving the target-file-count measurement to a background process running alongside the scan itself (Detailed Design Rev.12).
- **Rev.9**: Reflected the response (Detailed Design Rev.13) to requests that "only the entire drive can be registered," "the display name cannot be changed," and "a registration cannot be deleted" (folder support for `drives register --path`, and the addition of `drives rename`, `drives delete`, `scan --drive-id`).
- **Rev.10**: Fixed a defect where `search image` showed an unhandled traceback when given a nonexistent/unreadable path ("Cannot read image: ..." / exit code 2), and clarified the difference between zero matches and an error.
- **Rev.11**: Re-reviewed the whole manual, consolidating the rationale for each revision from the body text into this chapter (Change Log), and tightened the body to describe only the current specification. Also, by cross-checking against real hardware and the source code: added a missing usage example for `search meta`; added a usage note that `search text` with Japanese keywords produces off-target results because the default CLIP model's vocabulary is English-centric (a model limitation, not a bug); documented in chapters 7 and 8.5 the exit code when `scan` is interrupted with Ctrl+C (1), when `confirm-delete` has 0 matching targets (1), and when the `--drive`/`--drive-id` given to `scan` is unregistered (2, a separate case from the existing "exit code 4" for one that is connected but not registered); added `vector_index.checkpoint` (including `growth_ratio`) to the config.yaml example.
- **Rev.12**: Added `imgdb licenses` (section 5.10) in response to a request for "an option to list the name, version, and license type of the external tools in use." The list is not hardcoded in the source; it is retrieved at runtime via `importlib.metadata` from the installed packages each time (Detailed Design Rev.19).
- **Rev.13**: Re-cross-checked against real hardware and the source code and filled in the following: noted that `--quiet` actually only affects `scan` (the progress displays of `config relocate-ssd`, `index migrate`, and `backup run` are not suppressed by it); added documentation for `maintenance review-missing --retention-days`; added an example showing `--camera` also works with `search text`; documented the fallback of `backup run --dest` to config.yaml's `backup.dest` when omitted, and the error (exit code 2) when neither is set; clarified that `--tier` treats any value other than `1`/`2` as `all` unconditionally (no value validation); clarified in chapter 7 that `DriveNotFoundError` is not actually a raised exception but return-value-driven control that produces exit code 4.
- **Rev.14**: In response to a request to "make it usable as-is on an English-language Windows environment," added a shared CLI/GUI display-language switching mechanism (`imgdb/i18n.py`) and added `--lang {en,ja}` (default `en`) as a global option (section 4.1). Following the change of default to English, the progress and error messages — previously fixed in Japanese — now appear in the Japanese wording documented in this manual only when `--lang ja` is given explicitly (they appear in English when `--lang` is omitted or `--lang en` is given explicitly). A CLI subprocess launched by the GUI wrapper also inherits the GUI's own `--lang` setting as-is (GUI Wrapper Design Rev.17).
- **Rev.15**: With the CLI-core (imgdb package) implementation of Phase5 (multi-profile management and multi-person sharing) now complete, added section 5.11: the `sharing` section (config.yaml), `imgdb maintenance migrate-ids` (global-ID migration), `imgdb share checkout`/`imgdb share publish`, and how to set up a `"readonly"` profile. Added rows to chapter 7 for exit code 7 (`ReadOnlyModeError`) and the `migrate-ids`/`share checkout`/`share publish`-related errors and normal-outcome exit code 3. The GUI wrapper's profile-management/sharing UI (GUI Wrapper Design, chapter 12) remains unimplemented and out of scope (see the note at the top). Reflects Detailed Design Rev.25 and Basic Design Rev.9.
- **Rev.16**: In response to requests to "also show the file's full path in search results" and to "let metadata search filter by the image's width/height in pixels and by file size" (Detailed Design Rev.26), added a `search meta` usage example in §5.3 for `--width`/`--height`/`--size` (`--size` in bytes only). The value is a range expression like `">=72"`, where `"and"` selects rows inside a range (both conditions) and `"or"` selects rows outside a range (either condition); a malformed expression exits with code 2. `--format json`'s `SearchResult` gained `size_bytes` and `full_path` (null when the drive/folder is not connected), and `--format table` rows gained a full-path column, but there is no other change to chapter 7's exit codes or overall behavior. Reflects Detailed Design Rev.26.
- **Rev.17**: In response to a request to "use the already-built image feature DB to generate a Japanese caption for a selected image" (Basic Design chapter 22, Phase6; Detailed Design Rev.27), added new §5.3.1 with usage examples for `imgdb describe --file-id <id> [--write-db]` using a VLM (default `Qwen/Qwen3-VL-8B-Instruct`), and for full-text search via `search meta --caption`. Added `describe`-related errors to chapter 7 (file not registered, drive not connected, GPU unavailable, `--write-db` rejected under read-only mode).
- **Rev.18**: In response to a request that "the VLM model file isn't always used, so let me download/delete it on demand" (Basic Design ch. 22.7; Detailed Design Rev.29), added new §5.3.2 with usage examples for `imgdb model status/download/remove`.
- **Rev.19**: In response to a request to "let me pick from several VLMs well-suited to pairing with CLIP and download one, showing its storage and VRAM requirements at selection time" (Detailed Design Rev.30), extended §5.3.2: added `imgdb model list` (lists candidates with estimated disk/VRAM usage and vision-encoder type) and `imgdb model use --name` (switches the model in use, saved to config.yaml), and added `--name` (defaulting to config.yaml's current value) to `model status/download/remove`. Also added the candidate list table.
- **Rev.20**: Re-checked this manual against `imgdb/cli.py` in response to a request to bring the documentation up to date with the code and re-check consistency across documents, including any remaining references to outdated specs. Fixed `describe`'s exit code for a disconnected drive/missing file from an unused 4 to the correct 1. The lists of commands subject to the multi-launch-prevention lock (ch. 7, §8.5) were missing `maintenance migrate-ids` and `share checkout`, which actually acquire the same lock; added them. Added to §5.11: the case where `share publish` can invalidate a publish after detecting a diverging copy on a cloud-sync folder (exit code 1), the `--format json` shapes for `share checkout`/`share publish`, and a note that `model download`/`remove`/`use` act only on local-only state and so are not rejected on a read-only profile. Added `drives delete --format json`, `search dup --file-id`, `--format json` support for the `model` subcommands, and repeated `--file-id` for `maintenance confirm-delete` — all already implemented but previously undocumented — to §5.1/§5.3/§5.3.2/§5.5. Updated the Basic Design / Detailed Design reference versions at the top. Fixed the `search meta --caption` example, which used the English word "beach" even though a VLM-generated caption is always Japanese and an English term would never match — changed to a Japanese example.
- **Rev.21**: In response to feedback that readers often jump straight to the one chapter they need instead of reading the manual start to finish, added a note at the top of chapters 3–7 stating the prerequisites for that chapter's operations (virtual environment activated, and where applicable, config.yaml location specified). This lets each chapter be read and followed on its own without having read the earlier chapters first; no command behavior changed.
