# External HDD Image Management / Similarity Search System — GUI Wrapper Design Document (Rev.31)

[Japanese version](./ImageDB_GUI_Design.md)

Design document for a desktop GUI application that wraps the imgdb CLI.

> [!NOTE]
> This document assumes the specifications finalized in the [Basic Design Document](./ImageDB_BasicDesign_EN.md) (Rev.14), the [Detailed Design Document](./ImageDB_DetailedDesign_EN.md) (Rev.31), and the [CLI Manual](./ImageDB_CLI_Manual_EN.md) (Rev.20). Both the imgdb CLI itself (Phase 1) and this GUI (imgdb_gui) are implemented and at the trial-run stage. **§12 (Profile Management and Shared Profiles) corresponds to Basic Design §21 (Phase5). The CLI-core (imgdb package) side is implemented, exactly as described in [CLI Manual](./ImageDB_CLI_Manual_EN.md) §5.11, and the GUI (imgdb_gui) side's profile-management/sharing UI that this chapter describes is implemented as well. Likewise, the part of §5.4 describing how the starting point is set on the Similar/Duplicates tabs (Rev.23) is a target spec after revision that the implementation (imgdb_gui) has not caught up with yet** (see the [GUI Manual](./ImageDB_GUI_Manual_EN.md) for the actual current behavior). See the "Change Log" at the end of this document for past discussion history and the background of each decision.

---

## Table of Contents

1. [Purpose and Positioning](#1-purpose-and-positioning)
2. [Scope](#2-scope)
3. [Architectural Policy](#3-architectural-policy)
4. [Technology Stack Selection](#4-technology-stack-selection)
5. [Screen Layout](#5-screen-layout)
6. [CLI Integration Approach](#6-cli-integration-approach)
7. [State Management / Threading](#7-state-management--threading)
8. [Error Display](#8-error-display)
9. [Settings Screen](#9-settings-screen)
10. [Distribution and Launch Method](#10-distribution-and-launch-method)
11. [Out of Scope / Future Considerations](#11-out-of-scope--future-considerations)
12. [Profile Management and Shared Profiles (Implemented)](#12-profile-management-and-shared-profiles-implemented)

---

## 1. Purpose and Positioning

The CLI is powerful but requires typing paths, remembering commands, and reading tabular results — aspects that don't suit the inherently visual task of "looking at images and choosing." The GUI provides the following as a **thin wrapper layered on top of the CLI**:

- Turns drive selection and running a scan into button clicks
- Shows scan progress with a progress bar and estimated remaining time (reusing the `scan_sessions` polling design already established in Detailed Design §10.2)
- Shows search results as a grid of thumbnails (a better fit for image search than a text table)
- Provides delete confirmation (`maintenance confirm-delete`) and backup execution through dialogs/buttons that are hard to trigger by mistake

**As a design policy, the GUI holds none of the image processing, DB operations, or search logic itself.** All of that is handled by the imgdb CLI; the GUI focuses solely on launching the CLI and displaying results/progress (the design finalized in the Basic and Detailed Design Documents is not changed for the GUI's sake).

## 2. Scope

Every Phase 1 CLI subcommand must be operable from the GUI.

| CLI subcommand | Handling in the GUI |
|---|---|
| drives register / list / rename / delete | ○ Drives screen |
| scan | ○ Scan screen (with progress display) |
| search text/image/similar/dup/meta | ○ Search screen (thumbnail grid) |
| export | △ Since the GUI itself provides grid display, HTML export is left as an optional "Export" button |
| maintenance check-consistency/review-missing/confirm-delete/gc-thumbnails | ○ Maintenance screen |
| backup run | ○ Backup screen |
| share checkout/publish (Basic Design §21. Implemented) | ○ The Backup screen's "Publish to Shared Folder" (owner) / "Sync with Shared Destination" (collaborative) section. checkout is invoked from the add-profile wizard (§12) |
| index status/migrate | △ The `status`-equivalent type/count is shown on the dashboard. The backend API (`POST /api/index/migrate`) is implemented, but there is no button/screen yet that calls it |
| status | ○ Dashboard |
| config relocate-ssd | ○ DB storage migration wizard inside the Settings screen (§9.2) |
| licenses | ○ "Info" screen (§5.8) |

Out of scope (future consideration, §11): simultaneous **write** access from multiple PCs/users, mobile support. Switching DBs between personal and work use, **asynchronous read-only sharing** to a shared drive/cloud storage, and **collaborative editing where multiple people take turns updating it**, had their policy finalized in §12 (implemented).

## 3. Architectural Policy

```mermaid
flowchart TB
    subgraph GUIProc["GUI app process (one Python process)"]
        WV["pywebview window<br/>(Edge WebView2, built into Windows 11)"]
        FE["Frontend<br/>HTML/CSS/JS (served statically)"]
        BE["FastAPI backend<br/>(local loopback 127.0.0.1 only)"]
        WV --- FE
        FE -->|fetch/JSON| BE
    end
    BE -->|"① action commands via subprocess<br/>(scan/drives register/confirm-delete/<br/>backup run/index migrate)"| CLI["imgdb CLI"]
    BE -->|"② read-only commands via --format json<br/>(search/*, drives list, status, etc.)"| CLI
    BE -->|"③ progress/thumbnails read directly<br/>(read-only, safe under WAL mode)"| DB[("metadata.db<br/>thumbnails.db")]
    CLI --> DB
    CLI --> FS["faiss index<br/>(on SSD)"]
    CLI -.read-only.-> HDD["External HDD<br/>(original images)"]
```

- The GUI runs as **a single Python process**, launching a local web server internally (FastAPI/uvicorn, bound to a free port on `127.0.0.1`, never exposed externally)
- The screen is displayed in a native pywebview window (no browser address bar, etc.; it looks like an ordinary Windows app)
- Port selection at startup is a two-stage process: a free port is checked once, then uvicorn actually binds to that same port number. The code waits a bounded time for uvicorn to finish starting (`server.started`); if it still hasn't started by the timeout (for any reason, including another process grabbing the port), the app shows an error and exits rather than silently opening a blank webview window
- `imgdb-gui` never shows a console window (the `gui-scripts` entry point in `pyproject.toml`, §10). Because of this, a startup failure or unexpected exception in the GUI process itself is reported to the user through means that don't depend on stdout/stdin (a dialog via Win32's `MessageBoxW`, plus details written to `~/.imgdb/gui_crash.log`). The whole of `main()` is wrapped in a single exception handler, so no matter where something goes wrong it always funnels through this path (`imgdb_gui/app.py`). This is a separate path from the "error display based on the CLI subprocess's exit code" described in §8 — it handles failures of the GUI process's own survival
- **Write/action commands** (scan, drives register/delete, maintenance confirm-delete, maintenance gc-thumbnails, backup run, index migrate, config relocate-ssd) are launched via `subprocess` to invoke the `imgdb` command, and success/failure is judged solely by the exit code (the exit-code table in Detailed Design §10.1 directly drives the GUI)
- These subprocesses are launched bound to a Windows Job Object (`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`). Even if the GUI process terminates by any means other than the normal window-close path (force-killed from Task Manager, a crash, an OS shutdown — cases where there is no opportunity to show the confirmation dialog from §7), the OS terminates the child process along with it when it closes the Job Object, so an `imgdb` subprocess never keeps running orphaned after the GUI disappears. If an orphaned process were left behind, the user might not notice and could start a new `scan` on the same drive after restarting the GUI, risking corruption of the faiss index (unlike SQLite, it has no protection against concurrent writes from multiple processes — Detailed Design §8.7); this safeguard exists as a GUI-specific safety requirement for that reason
  - **Implementation note**: Ideally the child process would be launched with `CREATE_SUSPENDED`, and execution would only begin with `ResumeThread` after `AssignProcessToJobObject` has completed the Job Object assignment (a commonly known Windows API pattern). **However, the current implementation (`imgdb_gui/jobs.py`) does not do this** — it calls `AssignProcessToJobObject` immediately after launching with `subprocess.Popen`, leaving a very short window between process creation and the Job assignment. If the GUI crashes during that window, that one child process could escape the Job Object's protection, but this is accepted because, as the next bullet explains, the exclusive lock serves as the final line of defense
  - **Safety is preserved even without this safeguard**: Even if an orphaned process somehow survives due to the implementation gap above or a Windows-side limitation (such as an old environment where nested Job Objects aren't available — not applicable to Windows 11, this system's target), the OS-level exclusive lock from Detailed Design §8.7 kicks in: attempting to start a new write operation while the orphaned process is still alive simply fails immediately with exit code 6, and the faiss index is never corrupted. In other words, the Job Object exists to "prevent an orphaned process from occurring in the first place," while the exclusive lock exists to "protect data even if an orphaned process does occur" — two defenses with different purposes
  - **Cleaning up job-tracking objects**: For a job whose process has already finished, the backend's in-memory job record (§7) releases the Job Object handle via `CloseHandle` and discards the record itself before registering a new job. Without this, handles and records would keep accumulating for the entire lifetime of the GUI process
- **Read-only commands** (search, drives list, status, etc.) are launched via `imgdb ... --format json` (Detailed Design §10.3), and the stdout JSON is fed straight into the screen as render data
- **Progress and thumbnail images** are read directly (read-only) from `metadata.db`/`thumbnails.db` without going through the CLI. This requires no new mechanism — it simply reuses the design already decided in Detailed Design §10.2 ("machine-oriented progress polls `scan_sessions` directly"), avoiding the need to parse CLI output each time
- **The search-result detail panel** (§5.4) likewise reads `metadata.db` directly (read-only) via `GET /api/files/{file_id}/detail` for the same reason, including the list of duplicate files (`MetadataDB.find_active_duplicates`, the canonical/duplicate mechanism from Detailed Design §5). "Open full size" (`POST /api/files/{file_id}/open`) and "Download" (`GET /api/files/{file_id}/download`) look like the one exception — a light write operation — but each is actually a read-only operation: the former just launches the OS's default image viewer via `os.startfile`, and the latter just returns the original file as-is via `FileResponse`; neither ever modifies, moves, or deletes the original file (an extension of the §10 policy that the act of a human viewing/saving a file, same as `export`'s HTML output, is outside the scope of CLI consistency). Both share drive-connection-check and path-resolution logic (`_resolve_original_file()`). If `os.startfile` itself fails — e.g. because there's no default app for the extension — a message explaining why is returned instead of an unhandled 500 error

## 4. Technology Stack Selection

| Option | Pros | Cons |
|---|---|---|
| Tkinter (standard library) | No extra install needed | Dated look, hard to build a layout like a thumbnail grid |
| PySide6 (Qt) | A proper desktop UI, usable under LGPL | Need to learn its own widget system; disconnected from the existing HTML export asset |
| Electron (Node.js) | Very flexible look | Adds a separate Node.js stack, against the policy of staying Python-only |
| **FastAPI + pywebview (adopted)** | Single Python stack. Uses the WebView2 runtime built into Windows 11, so no extra runtime is needed. Can directly reuse the know-how from the existing HTML-export asset (`ui/html_export.py`). A thumbnail grid is straightforward to build in HTML/CSS | Running one local server internally adds some complexity (but since it's never exposed externally, the actual risk is small) |

**Adopted**: FastAPI (ASGI, uvicorn) + pywebview. The frontend avoids a build pipeline (webpack, etc.) and is built from static HTML/CSS plus plain JavaScript (API calls via `fetch`) only. There is no dependency on Node.js/npm.

## 5. Screen Layout

```mermaid
flowchart LR
    NAV["Side navigation"] --> D["Dashboard<br/>(status)"]
    NAV --> R["Drives<br/>(drives)"]
    NAV --> S["Scan<br/>(scan)"]
    NAV --> Q["Search<br/>(search)"]
    NAV --> M["Maintenance<br/>(maintenance)"]
    NAV --> B["Backup<br/>(backup)"]
    NAV --> C["Settings<br/>(config)"]
    NAV -.always at the bottom.-> X["Exit"]
```

An "Exit" button is always present at the bottom of the sidebar, separate from screen navigation (placed visually distinct from the other screen buttons). Clicking it goes through the same confirmation flow (§7) as the X in the top-right corner of the window before exiting.

### 5.1 Dashboard

Shows the number of registered drives, total file count, and index type/count (Flat/HNSW/IVF-PQ, Basic Design §13) as cards. If a scan is running, a progress bar is also shown here. **There is currently no display of the last scan time or run history** (because `/api/status` does not return those fields).

### 5.2 Drives

A list of registered drives/folders (label, target — whole drive or a folder's subpath — and last-seen time). The "Add drive/folder" button → a folder-picker dialog (either a drive root or any folder works) → label entry → runs `drives register`.

Each row has "Rename" and "Delete" buttons. "Rename" opens a confirmation modal with an input field (an extension of the confirmation modal in §7) that takes a new display name and runs `drives rename` with the `drive_id` (renaming only affects the label; internal references such as in `scan` use `drive_id`, so they are unaffected — Detailed Design §9). "Delete" first calls a dry run of `drives delete` (count retrieval only) before confirming, shows "Data for X files will be deleted (the original images are not deleted)" along with the count, asks for confirmation, and only then runs `drives delete --yes`.

### 5.3 Scan

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI backend
    participant CLI as imgdb scan (subprocess)
    participant DB as metadata.db

    U->>FE: Select drive → "Start scan"
    FE->>BE: POST /api/scan {drive_id}
    BE->>CLI: Launch subprocess (async)
    BE-->>FE: Returns job_id
    loop every 1-2 seconds
        FE->>BE: GET /api/scan/{job_id}/progress
        BE->>DB: Read scan_sessions (read-only)
        DB-->>BE: files_seen/added/skipped etc.
        BE-->>FE: Progress JSON
        FE->>FE: Update progress bar
    end
    CLI-->>BE: Exit code
    BE-->>FE: Completion notice (success/partial skip/error)
```

A drive-selection dropdown (the value is `drive_id`, not the display name, so that renaming a drive doesn't affect which scan target is selected), a "Full scan" checkbox, and a "Start scan" button. While running, a progress bar and a breakdown of "progress (actually processed since this run started/resumed) + skipped (already scanned before resume, so only a quick check was needed) / total target count" (same data source as the CLI's one-line progress — CLI Manual §5.2, Detailed Design §10.2) are shown, and a "Cancel" button sends a cancel signal to the subprocess (equivalent to the CLI's `Ctrl+C`; it can be safely cancelled, and the design in CLI Manual §6 — resuming via an incremental scan next time — carries over unchanged).

### 5.4 Search

> [!NOTE]
> The part of this section describing how the starting point is set on the Similar/Duplicates tabs (revised in Rev.23, below) is the **target spec** after that revision; as of this revision, the imgdb_gui implementation itself has not been changed yet (it still behaves as of Rev.18-20, with the `file_id` number field still present). Until the implementation catches up, the [GUI Manual](./ImageDB_GUI_Manual_EN.md) describes the actual current behavior.

Tab switcher: Text / Image / Similar / Duplicates / Metadata. The query input differs per tab (see each tab's description at the end of this section). Filters (date range, camera, drive). Pressing Enter in any tab's input fields runs the same search as clicking "Search" (a `keydown` listener on every input/select element in the active tab's form just calls the "Search" button's `click()`; there is no `<form>` element, so this doesn't collide with the default form-submission behavior). Results are shown as a grid of thumbnails. Since a single `POST /api/search` returns at most `top_k` results (default 30), if the result count is exactly `top_k` (meaning there may be more), a "Load 30 more" button is shown below the grid. Clicking it increases `top_k` by 30 and re-runs the search with the same conditions, redrawing the result grid with the full set returned (there is no offset/cursor: since the data being searched can change, rather than appending a diff per page, simply re-fetching "the first `top_k` items" in full each time and redrawing is simpler and avoids duplicates/gaps). The Text tab always shows a note that search keywords should generally be in English (see the reason at the end of this section).

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI backend
    participant CLI as imgdb search (subprocess)
    participant TD as thumbnails.db

    U->>FE: Enter query → "Search"
    FE->>BE: POST /api/search {type, query, filters}
    BE->>CLI: imgdb search ... --format json
    CLI-->>BE: JSON (file_id, content_hash, score, path, etc.)
    BE-->>FE: Search result list
    FE->>FE: Render grid (each cell is an img tag)
    loop for each thumbnail
        FE->>BE: GET /api/thumbnail/{content_hash}
        BE->>TD: Read BLOB (read-only)
        BE-->>FE: image/jpeg binary
    end
    U->>FE: Click a thumbnail
    FE->>FE: Highlight selected cell with a border (deselect others)
    FE->>BE: GET /api/files/{file_id}/detail
    BE-->>FE: File info + duplicate file list
    FE->>FE: Render into the detail panel on the right
    U->>FE: "Open full size"
    FE->>BE: POST /api/files/{file_id}/open
    BE->>BE: Check drive connection → os.startfile
    U->>FE: "Download"
    FE->>BE: GET /api/files/{file_id}/download
    BE->>BE: Check drive connection → FileResponse
    FE->>FE: Save the received Blob via fetch + an <a> element with the download attribute
```

Clicking a thumbnail highlights the selected image with a border and opens a detail panel on the right. The panel shows all duplicate paths (`canonical_file_id`, Detailed Design §5), the drive label, the full path, the capture date, and other metadata. The full path is resolved by `GET /api/files/{file_id}/detail` via `MetadataDB.resolve_full_path()` (Detailed Design §8.2, Rev.26): it shows an absolute path string only when the target drive/folder is currently connected, and falls back to an "unavailable" message otherwise (the rel_path + drive label display is always shown regardless of connection state). Each thumbnail in the results grid also carries the same full path as a `title` attribute (a hover tooltip), left blank when the drive is not connected. "Open full size" opens the original file in the default image viewer if the target drive is connected, and otherwise shows guidance to "Please connect {drive label}". "Download" goes through the same connection check and then saves the original file as-is (it fetches the response with `fetch`, converts it to a `Blob`, and saves it via an `<a>` element with the `download` attribute; the reason it's not a direct page navigation to the endpoint is to avoid the error response (JSON) for a disconnected drive being displayed as a raw page, which would make the GUI look broken — on failure, an error message is shown in the same place as "Open full size").

If thumbnails are clicked in quick succession, the displayed panel always reflects the "last-clicked file" (if the detail fetch for an earlier click returns after a later click has already switched the selection, the stale response is not reflected in the render).The file name, drive label, capture date, and other metadata shown in the panel are rendered after escaping HTML special characters (so that HTML symbols in a file or folder name don't break the screen's structure).

The panel has a "Find similar images" button and a "Find duplicates of this image" button. Clicking one holds this file internally as the search's starting point (the reference file) and switches to the Similar/Duplicates tab, running a search immediately.

The panel also has a display area for the caption (`caption_ja`, Basic Design §22, Phase6). Using the `caption_ja`/`caption_model` fields in the `GET /api/files/{file_id}/detail` response (the response also includes `caption_generated_at`, but the UI does not use it), it shows only a "Generate caption" button when not yet generated (`caption_ja` is `null`), or the caption text (HTML-escaped) and the model name used, plus a "Regenerate" button, once generated. Clicking the button starts a job via `POST /api/files/{file_id}/describe` and waits for completion via the same `/api/jobs/{job_id}/status` polling used elsewhere (e.g. `start_scan`) — no new polling endpoint was added. Once the job finishes, the panel re-fetches `GET /api/files/{file_id}/detail` and re-renders. The button is disabled and shows "Generating..." while running (since the CLI's describe subprocess loads a VLM, the first call can take tens of seconds to a few minutes). If the job fails (a nonzero exit code), a toast notification reports the error, the same way as for a failed backup run, and the panel's display is left unchanged.

(Revised in Rev.23: the starting point is not placed on the Similar/Duplicates tab's screen as a numeric `file_id` input field, and the user never types or copies a `file_id` directly. A search's starting point is always decided by the flow of "find an image via Text/Image/Metadata search, pick one result, and press one of the two buttons above." Since the same detail panel and the same buttons are available on the Similar/Duplicates tabs' own result grids too, the user can select a different thumbnail there and press the same button to pivot the starting point further. If either of these tabs is opened directly while no starting point has yet been set, it shows only guidance — "find an image via Text/Image/Metadata search and pick one of the results" — instead of a search field, and runs no search. With this change, the feature that showed `file_id` in the panel with a Copy button (there being no longer any field to paste it into) has been removed.)

(Change from an earlier version: for a while the panel also showed the pHash (perceptual hash; a `phash` field on the `GET /api/files/{file_id}/detail` response) with its own Copy button, as the only human-readable per-file feature value stored in metadata.db. This was removed in response to the feedback "I assumed duplicate search would take the pHash value itself, but it doesn't — if there's nowhere to paste a pHash, there's no need to show it." Duplicate search takes a `file_id`, and neither the CLI nor the GUI has a way to feed in a raw pHash hex string directly (the "Find duplicates of this image" button above covers that use case via `file_id` instead). It was a defensible way to let a human read a stored feature value, but showing a value with no actual place to use it wasn't judged worth keeping.)

**Query input per tab**:

- **Text**: a text box (unchanged).
- **Image**: specified not by typing a file path but by dragging a file onto a drop zone, or via a "Browse..." button (the OS file picker, `Api.pick_file()`). Either way, the search runs immediately once a file is selected. Since the standard HTML5 File API never exposes a dropped file's absolute path for security reasons, the actual path is obtained via pywebview's DOM API (`window.dom.body.on("drop", ...)`, `imgdb_gui/app.py`) — pywebview's own mechanism, tied into each OS's native drag monitoring, that attaches `pywebviewFullPath` to the dropped `File` object. This is registered once on `document.body` when the window loads (`window.events.loaded`), so it does not need re-registering when the frontend re-renders `#content` on tab switches (`body` itself is never replaced). Because the path is obtained on a Python-side event thread, it is relayed to the frontend by firing an `imgdb-image-dropped` CustomEvent via `evaluate_js` (there is no way for Python to write a JS variable directly).
- **Similar** (revised in Rev.23): has no way to type a starting file in directly as a number. The starting point can only be set via the "Find similar images" button described above. While no starting point has been set, it shows only the guidance "find an image via Text/Image/Metadata search, pick one of the results, and press 'Find similar images'" (the `file_id` number field introduced in Rev.18-20, and the `no-spin` class that hid its spinner, are no longer needed now that the field itself has been removed).
- **Duplicates** (revised in Rev.23): the pHash distance threshold (0-64, default 6) remains an editable number field as before, but the starting file, like on the Similar tab, can now only be set via the "Find duplicates of this image" button — there is no way to type it in directly as a number. While no starting point has been set, it shows the same guidance as the Similar tab. The GUI has dropped the old quick-try fallback of "pick one arbitrary row from the database when no starting file is given" (`canonical_file_id IS NULL AND phash IS NOT NULL LIMIT 1`), since a search's starting point is now always a specific file the user picked, making an arbitrary suggestion less meaningful. The CLI's own behavior (`imgdb search dup` picking an arbitrary row when `--file-id` is omitted) is unchanged — the GUI simply now always passes the already-selected file_id. In response to "what is this distance a measure of, and on what scale," an always-shown note documents that pHash is an 8x8 = **64-bit fingerprint** and the distance (Hamming distance) ranges 0-64, with a rough scale (0-2 = essentially identical, 3-6 = near-duplicate — the default range, 7-12 = quite loose, 13+ = matches broadly even unrelated images, since two random images typically differ by around 32) (unchanged from Rev.19). The underlying behavior — a nearest-neighbor search around one arbitrary starting point each run, not an exhaustive scan of every duplicate cluster in the database — is unchanged.
- **Metadata**: alongside an always-shown note stating plainly that this tab has no "starting file" concept, it now has filter fields for file name (substring match), camera (substring match), taken on/after, taken on/before, drive (a dropdown populated from `GET /api/drives`), width in pixels, height in pixels, file size in MB, and caption (substring match, `caption_ja`, Basic Design §22, Phase6). The caption field is passed straight through as `SearchBody.caption` (`imgdb_gui/server.py`) to `search meta --caption`, so the CLI's own behavior — including the automatic fallback to LIKE for 1-2 character queries (Detailed Design §8.6) — applies as-is. Leaving all of them blank lists everything, most recently taken first (unchanged from before). The width/height/file-size fields share a compact, single-row layout (`condRowHtml()`, `imgdb_gui/static/app.js`; `.cond-row`/`.cond-extra` in `style.css`): an "at least/at most" dropdown plus a value for the first condition, a "—/and/or" dropdown, and a second condition (shown only once "and" or "or" is chosen). "And" returns rows satisfying both conditions (inside a range, e.g. width at least 72px and at most 144px); "or" returns rows satisfying either one (outside a range, e.g. width at most 72px or at least 144px — something "and" cannot express). This is implemented by passing the CLI's (`imgdb search meta`) already-supported `--name`/`--camera`/`--after`/`--before`/`--drive-label`, plus the `--width`/`--height`/`--size` (a range expression; `--size` in bytes) added in Rev.27, through via `SearchBody` (`imgdb_gui/server.py`) — `readRangeExpr()` builds the expression string (e.g. `">=72 and <=144"`) from the dropdowns and value fields. The file-size fields are shown in MB; the frontend converts the value to bytes (`value × 1024 × 1024`) before embedding it in the expression, since raw bytes are not a natural unit for a user to type.

  (Revised from the first implementation: it originally used two plain number fields per dimension, like `--width-min`/`--width-max` (AND-only), but user feedback reported no way to express "outside a range," and found the two boxes confusing about which meant at-least vs. at-most from position alone — so within this same revision it was replaced with the dropdown + and/or design above.)

  The drive dropdown's options are cached on the frontend for as long as the Search view is open, rather than re-fetched every time the tab is opened.

Text search assumes English keywords, since the default CLIP model's (ViT-B-32/laion2b_s34b_b79k) text encoder is English-centric. Japanese keywords get split into meaningless byte fragments and produce off-target results, because the correspondence with image embeddings was never learned for them (a known limitation stemming from model choice, not a bug).

### 5.5 Maintenance

A `review-missing` list (checkbox selectable) → "Confirm delete selected" button (equivalent to `confirm-delete --file-id ... --yes`, showing a count-confirmation dialog before running). A "Run consistency check" button with result display. A "Delete orphaned thumbnails" button.

### 5.6 Backup

Destination path selection (folder-picker dialog), Tier selection (1/2/all), and a "Run backup" button. While running, only a "Running..." indicator is shown; there is no progress bar. Once it completes, that indicator disappears and the result is reported only via a toast notification. **There is currently no feature to persistently show the last backup time on screen.**

### 5.7 Settings

Edit the main config.yaml items (§9) through a form. Besides a plain edit, the DB storage folder field has a "Migrate storage location" button that launches a wizard (§9.2) to change the storage location without losing existing data.

### 5.8 Info

Shows a table of the names, versions, and license types of the Python packages in use (`GET /api/licenses`, which uses `imgdb licenses --format json` directly as its render data). Package names are linked to their homepage/repository. The list is not held fixed on the GUI side; it is fetched from the CLI every time the screen is opened or reloaded (so it always reflects the current set of installed packages). This is the only screen that can be shown regardless of whether config.yaml exists or is valid, and it is exempt from the config-required check performed by `_require_cfg()` (§6).

## 6. CLI Integration Approach

- Action commands are launched via `subprocess` (on Windows, `creationflags=CREATE_NO_WINDOW` prevents a console window from flashing) and success/failure is judged **solely by the exit code** (conforming to the exit-code tables in Detailed Design §10.1 and §9)
- Read-only commands are launched with `--format json` (Detailed Design §10.3), and the stdout JSON is used directly as render data. The tabular text on stdout is never parsed (too fragile)
- The CLI side always writes to stdout/stderr as UTF-8 (Detailed Design §10.0.1). Wherever the GUI reads subprocess output (`cli_bridge.py`'s `subprocess.run`, `jobs.py`'s `subprocess.Popen`), it also explicitly specifies `encoding="utf-8"` (without it, the reading side would try to decode using the OS's ANSI code page, causing garbled text or an error)
- The GUI explicitly passes its own setting (the default config.yaml path decided at install time) via the `--config` option. The GUI does not use the search order from CLI Manual §3.3 (`--config` > `IMGDB_CONFIG` > current directory); it always specifies `--config` explicitly (to avoid depending on the GUI process's current directory)
- The GUI passes its own `--lang` (§10, default `en`) through, unchanged, as `--lang` to every CLI subprocess it launches (`cli_bridge.py`/`jobs.py`). This means not only that structured output from read-only commands is unaffected, but also that the CLI's stderr text — which `run_cli_json` returns as-is as `detail` to the frontend — matches the GUI's own display language
- Long-running commands (scan, backup run, index migrate) are launched via `subprocess.Popen` (with a Job Object, §3's `jobs.py`). The API routes themselves are defined as synchronous functions as described later (§7), and `asyncio`'s subprocess API is not used
- When the GUI launches a CLI subprocess, it directly launches `sys._base_executable` (the actual python.exe, bypassing Python 3.12 venv's special relay binary — the venvlauncher) rather than `sys.executable` (`imgdb_gui/pyexec.py`, Detailed Design §9). This ensures that the `CTRL_BREAK_EVENT` (cancel signal) the GUI sends to a child process launched with `CREATE_NEW_PROCESS_GROUP` reliably reaches the CLI itself (where the SIGBREAK handler is registered)
- If scan/index migrate/maintenance confirm-delete/drives delete/config relocate-ssd end up launched multiple times at once (an orphaned process slipping past the Job Object safeguard in §3 after the GUI was force-killed, or the same command being run manually from a terminal separately from the GUI), the OS-level exclusive lock from Detailed Design §8.7 makes the second launch fail immediately with exit code 6. The GUI simply detects this the same way as any other exit code and notifies via the dialog in §8. In other words, the correctness of preventing concurrent execution rests on the CLI/OS side; the GUI merely displays the result
- If `config relocate-ssd` succeeds (exit code 0), the GUI reloads `config.yaml`, and subsequent read-only commands and direct DB reads switch to the new `ssd_root`. **There is no need to restart the GUI process itself** (§9.2)

## 7. State Management / Threading

- Each API route is defined as a synchronous function (`def`), not `async def`. Since FastAPI (Starlette) automatically runs synchronous routes in a thread pool, both launching a subprocess (`subprocess.Popen`/`subprocess.run`, `jobs.py`/`cli_bridge.py`) and reading SQLite can simply call the plain synchronous API directly; `asyncio` is not used at all
- Running jobs (scan/backup run/index migrate, etc.) are kept in the backend's memory as `job_id → {pid, started_at, command}` (it's fine for this to disappear on a process restart; no persistence is needed — the persistent source of truth for progress, as in §7, lives in the `scan_sessions` table). This job_id tracking is merely a convenience record for progress display; the correctness guarantee of "preventing concurrent execution" does not depend on it. Even if the GUI crashes and this in-memory record is lost, preventing concurrent execution is still handled by the OS-level exclusive lock from Detailed Design §8.7 (see §9) and the Job Object from §3, so safety is not compromised even if the job_id is forgotten after a GUI restart
- The frontend polls the progress endpoint via `setInterval` (every 1-2 seconds). Using an interval close to the CLI's own progress-update interval (every 200 items or 2 seconds, Detailed Design §10.2) keeps the "look" of the CLI and GUI consistent
- When closing the GUI, if a job is running, a confirmation is shown: "A scan is running. Exiting will abort it. Continue?" Choosing to continue sends a cancel signal to the subprocess before exiting (this simply reuses the CLI Manual §6 property that "Ctrl+C safely cancels it," without building any new safety guarantee on the GUI side)
- The confirmation above happens through the same path both from the X in the window's top-right corner and from the explicit "Exit" button at the bottom of the sidebar (§5). Whether a job is running is judged solely from the backend's job_id list (this section); no new state is introduced

## 8. Error Display

Maps the CLI's exit code (Detailed Design §9, §10.1) to a GUI dialog type.

| Exit code | Meaning | GUI display |
|---|---|---|
| 0 | Success | Toast notification ("Done") |
| 1 | General error | Error dialog + log excerpt |
| 2 | Invalid config/arguments | On the Settings screen, show the error details as text below the save button (no field-level red-outline highlight); elsewhere, a dialog |
| 3 | Partial skip / issue detected | Warning toast + "Open log" button |
| 4 | Drive not connected | Dialog "{label} not found. Check the connection" + retry button |
| 5 | GPU not available (`GpuNotAvailableError`, Detailed Design §9) | Dialog "GPU not available" + a guidance link referencing CLI Manual §2.5 |
| 6 | Another write operation is running (`AlreadyRunningError`, Detailed Design §8.7, §9) | Dialog "Another operation is already running. Wait a bit and try again (a previously force-killed process may still be finishing up)." With a retry button |
| 7 | Read-only profile (`ReadOnlyModeError`, Detailed Design §9, §12.4) | Warning toast: "This is a shared (read-only) profile. Writes are not allowed." |
| 1 or 2 (`config relocate-ssd` only) | DB storage migration's copy/verification failed, or the destination folder is invalid (`RelocationError`, Detailed Design §8.7, §9) | The implementation only goes as far as the generic warning/error toast from `describeExitCode()`; it does not implement a dedicated §9.2-wizard dialog or wording (that the source data is left unchanged is still guaranteed by the CLI side's own behavior) |
| 3 (`config relocate-ssd` only) | Aborted by the user | The implementation only goes as far as the generic toast (exit code 3's default wording, "Partial skip, or an issue was detected"). The "Aborted" wording appears only in a separate toast (`settings.relocate_cancel_sent`) shown right after the Ctrl+Break signal is sent. Since it cannot be resumed, retrying means running the wizard from the beginning |

## 9. Settings Screen

Edit config.yaml items through a form. **Only the following one item is currently form-editable**; the CLIP model, GPU usage, vector-index thresholds, missing-file retention period, and backup destination cannot be edited from the GUI — edit config.yaml directly if those need to change (the validation rules in §3.2 and Detailed Design §11 are the same regardless of which editing method is used).

| Form item | config.yaml key | Validation |
|---|---|---|
| DB storage folder (an external SSD is recommended for production use) | paths.ssd_root | Text input + folder-picker dialog. Validated via `imgdb config validate` on save |

A single "Save and validate" button writes the input to the YAML file and simultaneously performs validation equivalent to `imgdb config validate --config <path>` (there is no separate button for checking the input only). The result is shown as text below the form: either "The configuration is valid" or the details of a `ConfigError`. **There is no feature to highlight an invalid form field with a red outline** (no field-level highlighting is performed).

Next to "Save and validate" is a "Save as New Profile" button. Instead of writing back to the currently open config.yaml, it registers the content currently being edited as a brand-new profile (ch. 12) in `~/.imgdb/profiles.yaml` — a safe way to duplicate settings without risking an accidental overwrite of an existing profile.

### 9.2 DB Storage Migration Wizard

Launched from the "Migrate storage location" button next to the "DB storage folder" item. The user only has to pick a folder; the GUI handles all the input/steps that `config relocate-ssd` (Detailed Design §8.7) requires.

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI backend
    participant CLI as imgdb config relocate-ssd (subprocess)

    U->>FE: Click "Migrate storage location" on the Settings screen
    FE->>BE: GET /api/config/ssd-size
    BE-->>FE: Total size of the current ssd_root (read-only file-size aggregation, no CLI)
    U->>FE: Select destination folder (folder-picker dialog)
    FE->>BE: GET /api/fs/free-space?path=...
    BE-->>FE: Free space. If less than the total size, warn on screen and disable "Start"
    U->>FE: Click "Start migration"
    FE->>BE: POST /api/config/relocate-ssd {dest}
    BE->>CLI: Launch subprocess (bound to a Job Object, as in §3)
    BE-->>FE: Returns job_id
    loop every 1-2 seconds
        FE->>BE: GET /api/config/relocate-ssd/{job_id}/progress
        BE->>BE: Read "<dest>\.imgdb_relocating_progress.json" directly (Detailed Design §10.2)
        BE-->>FE: Progress JSON (bytes copied / total bytes)
        FE->>FE: Update progress bar
    end
    CLI-->>BE: Exit code
    BE-->>FE: Completion notice
    FE->>FE: If success (0), request a config.yaml reload
```

1. **Show current storage location and size**: The GUI directly aggregates and shows the file sizes under `ssd_root` (a read-only operation that doesn't call the CLI; the same idea as reading the thumbnail BLOB directly in §5.4)
2. **Choose destination folder**: A folder-picker dialog. Free space is checked the moment a folder is chosen; if it's less than the current size, the "Start" button is disabled and a warning is shown (this upfront check is a convenience double-check the GUI performs ahead of `relocate-ssd` itself's `RelocationError` judgment; the actual guarantee of safety rests with the CLI-side `RelocationError` judgment)
3. **Start**: Launches `config relocate-ssd --dest <path>` as a subprocess with a Windows Job Object, same as in §3
4. **Progress display**: Directly polls `<dest>\.imgdb_relocating_progress.json` (Detailed Design §8.7, §10.2) to update the progress bar. Standard output is not parsed (same policy as other action commands)
5. **Cancel**: Pressing "Cancel" first shows a confirmation dialog: "Aborting now means the copy will start over from scratch next time. Abort?" The cancel signal is only sent to the subprocess if "Abort" is chosen. The GUI achieves the same safety as the CLI's two-step `Ctrl+C` guard (CLI Manual §5.9) with a single confirmation dialog (since the GUI fully controls when it sends the signal to the subprocess, there's no risk of "accidentally sending it only once" as there is with the CLI)
6. **Completion**: On exit code 0, the GUI reloads `config.yaml`, and subsequent screens (dashboard, search, etc.) reference the new `ssd_root`. **There is no need to close and reopen the window.** The completion dialog advises: "Please check the contents of the source folder (`<original path>`) and delete it manually."
7. **Failure/abort**: Exit codes 1/2/3/6 are shown per the table in §8. In every case the source data is unharmed, and retrying just means running the wizard again from the beginning (from folder selection)

### 9.3 Selecting / Downloading / Removing the Captioning Model (VLM)

The VLM model's weight files are several GB to over ten GB, and for a user who never uses `describe` (§5.4) they just sit on disk for nothing, so the settings screen gets a card for selecting, downloading, and removing it (Basic Design §22.7, Phase6, Phase6 extension).

`GET /api/model/vlm/presets` is a thin wrapper that returns the `imgdb model list --format json` subprocess output as-is: a list of candidates (`VLM_MODEL_PRESETS` in `imgdb/config.py`, Detailed Design §8.1) that includes models well-suited to pairing with CLIP (CLIP/SigLIP-family vision encoders), each with `name` (repo id), `label`, `current` (whether it matches config.yaml's current value), `downloaded`, `disk_gb_estimate`, `vram_gb_estimate` (keyed `"none"`/`"int8"`/`"int4"`), `vision_encoder`, and `note`. The settings screen renders these as `<select>` options (the one in use marked with a star), and on selection shows that model's estimated disk usage, estimated VRAM usage (based on config.yaml's `model.vlm.quantization`, fetched via `GET /api/config`), vision-encoder type, and whether it is already downloaded — so storage/VRAM requirements can be checked before starting a download.

- **Download**: enabled only when the selected model is not yet downloaded. Starts a job via `POST /api/model/vlm/download` (body: `{"name": <repo id>}`; an `imgdb model download --name <repo id>` subprocess) and waits for completion via the existing `/api/jobs/{job_id}/status` polling (no new polling endpoint is added).
- **Delete**: enabled only when the selected model is downloaded. Only deletes a local file and uses no GPU/network, so `POST /api/model/vlm/remove` (body: `{"name": <repo id>}`) is called synchronously and is not turned into a job.
- **Use this model**: disabled when the selected model is already in use. `POST /api/model/vlm/use` (body: `{"name": <repo id>}`) synchronously calls the `imgdb model use --name <repo id>` subprocess, rewriting config.yaml's `model.vlm.name` (does not download the model). The server-side config cache is then reloaded via `get_state().reload()`.

After any of these operations, `GET /api/model/vlm/presets` is re-fetched and the card redrawn. This card is always shown regardless of mode (owner/readonly/collaborative), since it only acts on the local-only cache/local-only setting and never affects a shared destination, so it also works on a readonly profile. `GET /api/model/vlm/status?name=` remains available for querying a single model when `--name` is omitted, but the settings screen itself fetches everything in bulk via `presets` instead of using it directly.

## 10. Distribution and Launch Method

- Install the GUI's additional packages (fastapi, uvicorn, pywebview) into the same Python virtual environment as `imgdb`
- In `pyproject.toml`, `imgdb-gui` is registered under `[project.gui-scripts]` rather than `[project.scripts]` (which `imgdb` uses, producing a console-subsystem exe). This builds `.venv\Scripts\imgdb-gui.exe` as a GUI-subsystem exe, launched via a mechanism equivalent to `pythonw.exe` rather than `python.exe`, so no launch method (direct execution, a shortcut, or the batch files below) ever shows a black command-prompt window
- After `pip install -e .`, if you want a desktop shortcut, create one pointing at `.venv\Scripts\imgdb-gui.exe` (no need to activate the venv — the entry-point exe runs standalone)
- `imgdb-gui.exe` accepts the same `--lang {en,ja}` as the `imgdb` CLI (default `en`, CLI Manual §4.1). Calling `imgdb.i18n.set_lang()` once at startup makes the GUI backend (its own error dialogs, API responses), the frontend (`imgdb_gui/static/i18n.js`), and the CLI subprocesses the GUI launches all use the same language (§6). English is the default so that it works out of the box even on an English-language Windows install
- Three launch batch files are provided at the repository root: `run_imgdb_gui.bat` (omits `--lang`, same as the English default), `run_imgdb_gui_en.bat` (explicit `--lang en`), and `run_imgdb_gui_ja.bat` (`--lang ja`). All three set the environment variable to work around a WebView2 GPU rendering issue (§3), then launch `imgdb-gui.exe` as a separate process via the `start` command and return immediately without waiting for it to exit. Since `imgdb-gui.exe` itself has no console, these batch files' own console windows also close within a second, and no black window is left after the GUI starts
- On first launch, if config.yaml is not found, the user is automatically guided to the Settings screen (§9)
- Phase 1 does not go as far as a distributable form (an exe build); it targets users who run it in the same development environment as the CLI. If distribution to less technical users becomes necessary in the future, an exe build via PyInstaller or similar will be considered (§11)

## 11. Out of Scope / Future Considerations

- Simultaneous **write** access from multiple PCs/users (currently assumes a single user, local only; SQLite WAL/faiss do not assume concurrent writes from multiple processes/machines, so this remains out of scope under the §12 plan as well)
- Mobile support
- Support for languages other than English and Japanese (§10's `--lang {en,ja}` already covers switching between English and Japanese; switching while running, without a restart, is out of scope — it's a startup option only)
- A first-run setup wizard (guiding drive registration and config creation on a single screen) would be useful, but Phase 1 settles for manual setup (performing the same steps as CLI Manual §3 through the GUI's Settings screen), leaving it as a future improvement
- An exe build / installer distribution

> Switching DBs between personal and work use (per client), asynchronous read-only sharing to a shared drive/cloud storage, and collaborative editing where multiple people take turns updating it, were previously listed as "out of scope," but §12 (implemented) has now finalized their requirements and architectural policy, and implementation is complete. **Simultaneous** write access, mobile support, runtime UI-language switching, and exe builds remain out of scope.

## 12. Profile Management and Shared Profiles (Implemented)

> **This section corresponds to Basic Design §21 (Phase5). The CLI-core (imgdb package) side is already implemented, and can already be used as-is following [CLI Manual](./ImageDB_CLI_Manual_EN.md) §5.11 (the `sharing` section, `imgdb maintenance migrate-ids`, `imgdb share checkout`/`imgdb share publish`). The screens this section describes for operating that from the GUI (imgdb_gui) — a profile-switch UI, an add-profile wizard, a publish-result display, etc. — are implemented as well.** Implementation details (class breakdown, etc.) may reasonably change at implementation time, the same caveat as at the start of §8. See [GUI Manual](./ImageDB_GUI_Manual_EN.md) §4.9 for the actual screens.

### 12.1 The Profile Concept

A "profile" is a GUI-only concept; it doesn't exist in the imgdb CLI or config.yaml itself (the CLI still only knows about whatever config.yaml is given via `--config <path>`). The GUI manages a profile as a (name, config.yaml path) pair, and loads the config.yaml of whichever profile the user picked into `imgdb_gui/state.py`'s `AppState`.

- The profile list is stored in `~/.imgdb/profiles.yaml` (GUI-only; the imgdb CLI has nothing to do with it).
  ```yaml
  profiles:
    - name: "Personal"
      config_path: "C:\\Users\\<user>\\.imgdb\\config.yaml"
    - name: "Work - Client A"
      config_path: "C:\\Users\\<user>\\.imgdb\\profiles\\client_a\\config.yaml"
    - name: "Work - Client B (shared, view-only)"
      config_path: "C:\\Users\\<user>\\.imgdb\\profiles\\client_b_shared\\config.yaml"
    - name: "Work - Client C (collaborative)"
      config_path: "C:\\Users\\<user>\\.imgdb\\profiles\\client_c_collab\\config.yaml"
  active: "Personal"
  ```
- **Backward compatibility**: if `profiles.yaml` does not exist (an existing user), the GUI behaves as if there is a single implicit profile (displayed as "Default") pointing at whatever `--config` was given at launch (or `_default_config_path()` = `~/.imgdb/config.yaml` if omitted). `profiles.yaml` itself is not created until the user explicitly adds a profile (so existing users see no change in behavior at all)
- Adding or removing a profile never changes config.yaml itself or any data under ssd_root. "Removing" a profile means only unregistering it from `profiles.yaml`; it never deletes the DB itself (the same philosophy as the delete confirmations in §5.2/§5.5 — never lose real data to a careless action)

### 12.2 The Add-Profile Wizard

Launched from "Add Profile" in the sidebar. The user only needs to supply a name, the DB's storage folder, and a type. There are three types: "Normal (read/write)," "Shared (read-only)," and "Collaborative (multiple people take turns updating it, Basic Design §21. Implemented)."

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI Backend
    participant CLI as imgdb share checkout (subprocess)

    U->>FE: Click "Add Profile"
    FE->>FE: Enter a name
    U->>FE: Pick a storage folder (Api.pick_folder())
    U->>FE: Pick a type ("Normal" / "Shared (read-only)" / "Collaborative")
    alt Type is "Collaborative"
        U->>FE: Pick a shared destination folder (Api.pick_folder())
        FE->>BE: POST /api/profiles/new {name, folder, mode: "collaborative", shared_dest}
        BE->>BE: Generate a new config.yaml (paths.ssd_root=folder, sharing.mode left unset)
        BE->>BE: Register it in profiles.yaml
        BE->>CLI: Launches a subprocess (with a Job Object, as in §3; `imgdb share checkout --dest <shared_dest>`)
        BE-->>FE: Returns a job_id (shows a progress bar, since this can take a while depending on the shared destination's size)
        CLI->>CLI: Copies the shared destination's snapshot into folder, rewrites config.yaml's sharing.mode to collaborative (Detailed Design §8.7)
        CLI-->>BE: Exit code
        BE-->>FE: Completion notice (success/failure). On failure (e.g. global IDs not yet migrated), follows the error-display mapping in §8
    else Type is "Normal" or "Shared (read-only)"
        FE->>BE: POST /api/profiles/new {name, folder, mode}
        BE->>BE: Generate a new config.yaml (paths.ssd_root=folder, sharing.mode=mode)
        BE->>BE: Register it in profiles.yaml
        BE-->>FE: {ok: true}
    end
    FE->>FE: Re-fetch the profile list and switch to the new profile
```

- If "Shared (read-only)" is chosen, the generated config.yaml has `sharing.mode: "readonly"`. The user picks the shared drive's or cloud storage's sync folder (the destination the owner published to via `share publish`) as the storage folder
- If "Normal (read/write)" is chosen, `sharing.mode` is left at its default (`"owner"`) and omitted, and behavior is unchanged from the current GUI
- If "Collaborative" is chosen, the user supplies both a new local storage folder and an existing shared destination folder (either already started by another collaborator via `share checkout`, or started fresh by the user as the first collaborator). The underlying operation is `imgdb share checkout` (Detailed Design §8.7), which assumes the local DB has already been migrated to global IDs (Basic Design §21.3). If not, it fails with guidance to "run `maintenance migrate-ids` first," routed from the Maintenance screen (§5.5)
- A way to later "register an existing config.yaml as a profile" (picking the config.yaml file itself rather than a folder) is also provided (`POST /api/profiles` `{name, config_path}`). The add-profile wizard's "Register an existing config.yaml" tab has, alongside a text input for the path, a "Browse" button (an OS file-picker dialog, equivalent to `Api.pick_file()`), as an on-ramp for users who were already managing multiple config.yaml files by hand and want to move to the GUI's profile feature
- The checkout itself can take longer than usual due to a very brief contention with another participant against the same shared destination (Detailed Design §8.7's `checkout_share` automatically redoing the copy after a failed claim on version 1). From the user's perspective this just looks like a slightly longer progress bar, not a failure (the copy still completes successfully, based on whichever side's snapshot ended up published)

### 12.3 Switching Profiles from the Sidebar

A profile-selection dropdown is placed at the top of the sidebar (above the navigation). Next to the current display name, a "Shared (read-only)" badge is shown at all times if the active profile is `readonly`, and a "Collaborative" badge if it is `collaborative` (so the user can always tell, from anywhere on screen, which profile is open and whether it is writable).

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI Backend

    U->>FE: Picks a different profile from the dropdown
    FE->>BE: GET /api/jobs/running
    alt A job is running
        BE-->>FE: {running: true}
        FE->>FE: Shows "Please wait for the running operation to finish before switching" and cancels the switch
    else No job running
        BE-->>FE: {running: false}
        FE->>BE: POST /api/profiles/switch {name}
        BE->>BE: state.switch_profile(new config_path) -> AppState.reload()
        BE-->>FE: {ok: true, access_mode}
        FE->>FE: Returns to the dashboard and re-renders the whole screen
    end
```

- Switching only needs to swap `imgdb_gui/state.py`'s `AppState`-held `config_path`/`cfg`. Since every API route reopens `MetadataDB`/`ThumbnailDB` fresh for each request (§6, §7), with nothing keeping the old profile's DB connection or an in-memory cache alive inside the process, **the GUI process itself never needs to restart** (the same reasoning as after a successful `config relocate-ssd` in §9.2)
- Switching is refused while a job (scan/backup run/share publish/index migrate, etc.) is running (simply reusing `job_manager.has_running_job()` from §7). A running subprocess was already launched with the old `config_path` as its `--config`, so switching the GUI's own profile mid-flight wouldn't affect the subprocess itself, but switching is paused anyway to avoid confusing the user about which DB the progress belongs to
- `access_mode: "owner" | "readonly" | "collaborative" | null` is added to `GET /api/bootstrap` (§3), and the frontend consults it on every screen render to drive the gating in §12.4

### 12.4 Screen Gating for a Read-Only or Collaborative Profile

While `access_mode == "readonly"`, the UI is gated as follows. `access_mode == "collaborative"` is a profile that performs ordinary local writes, and is gated exactly like `owner` except for the Backup screen's publish section (§12.5). Since the backend's CLI calls themselves are also protected by `ReadOnlyModeError` (exit code 7, Detailed Design §9, §10.1), this gating is purely a courtesy to prevent user mistakes — the actual safety guarantee rests on the CLI side (the same owner/CLI vs. GUI double-defense philosophy as the duplicate-launch prevention in §8).

| Screen | owner (normal) | collaborative | readonly (shared, view-only) |
|---|---|---|---|
| Drives (§5.2) | List + add/rename/delete | List + add/rename/delete (same as owner) | List only (add/rename/delete buttons hidden) |
| Scan (§5.3) | ○ | ○ (same as owner) | Screen itself hidden (removed from the side nav) |
| Search (§5.4) | ○ | ○ | ○ (unchanged) |
| Maintenance (§5.5) | ○ | ○ (`migrate-ids` is normally hidden, since the DB is already migrated) | Screen itself hidden |
| Backup (§5.6) | Run backup + Publish to shared folder (§12.5, owner only) | Run backup + Sync with shared destination (§12.5, collaborative only) | Run backup only (publish/sync section hidden) |
| Settings (§5.7, §9) | Form editing + storage migration wizard | Form editing + storage migration wizard (same as owner; `sharing.shared_dest` is shown but not editable) | Form editing only (storage migration wizard hidden) |
| Info (§5.8) | ○ | ○ | ○ (unchanged) |

The Dashboard (§5.1) shows a "Shared (read-only)" or "Collaborative" badge alongside the running-scan progress bar (surfacing the same information as the sidebar badge in §12.3 on the main screen as well).

### 12.5 Publishing (Owner Side) / Syncing (Collaborative Side)

Adds one section to the Backup screen (§5.6), whose content depends on `access_mode`.

**When `access_mode == "owner"` (the "Publish to Shared Folder" section)**: built almost identically to the existing backup-run UI: just a destination-folder picker (folder dialog) and a "Publish" button (no tier selection — `share publish` always publishes metadata.db + thumbnails.db + the full index).

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI Backend
    participant CLI as imgdb share publish (subprocess)

    U->>FE: Picks a shared destination folder, clicks "Publish"
    FE->>BE: POST /api/share/publish {dest}
    BE->>CLI: Launches a subprocess (with a Job Object, as in §3)
    BE-->>FE: Returns a job_id
    CLI-->>BE: Exit code
    BE-->>FE: Completion notice (success/failure)
```

- As with the existing backup-run UI (§5.6), only a "Running..." indicator is shown while it runs, with no progress bar. Completion is announced only via a toast
- On failure, follows the error-display mapping in §8 (exit code 1 is an error dialog plus a log excerpt)
- For an `access_mode == "readonly"` profile, `share publish` itself is already rejected on the CLI side with exit code 7, so this section is not shown by the GUI either (§12.4)

**When `access_mode == "collaborative"` (the "Sync with Shared Destination" section, Basic Design §21.4. Implemented)**: no destination picker is needed (`sharing.shared_dest` is already set); just a "Sync" button. The underlying operation is `imgdb share publish` (with `--dest` omitted, using `sharing.shared_dest`), which performs the optimistic-merge check from Detailed Design §21.4 internally.

```mermaid
sequenceDiagram
    participant U as User
    participant FE as Frontend
    participant BE as FastAPI Backend
    participant CLI as imgdb share publish (subprocess)

    U->>FE: Clicks "Sync"
    FE->>BE: POST /api/share/publish {}
    BE->>CLI: Launches a subprocess (with a Job Object, as in §3)
    BE-->>FE: Returns a job_id
    CLI-->>BE: Exit code (0=published/auto-merged, no conflict, 3=some or all excluded due to conflict, 1=failure)
    BE-->>FE: Completion notice (for exit code 3, includes the list of excluded files)
    alt Exit code 0
        FE->>FE: Toast notice: "Synced"
    else Exit code 3
        FE->>FE: Not a toast — an explicit dialog instead:<br/>"The following files conflicted with someone else's update and were<br/>not incorporated:<br/>- &lt;filename 1&gt;<br/>- &lt;filename 2&gt;<br/>...<br/>Everything else was synced successfully. The conflicting files will be<br/>replaced with the other side's content the next time you check out."<br/>(if everything excluded was the entirety of my own update, shows "Every file conflicted, so nothing was synced this time" instead)
    else Exit code 1
        FE->>FE: Follows the error-display mapping in §8 (error dialog + log excerpt)
    end
```

- Exit code 3 (some or all excluded due to conflict) is not a failure but a normal outcome; however, since an unobtrusive display like a toast risks the user missing it and not noticing which files were excluded, it is shown as explicitly as an ordinary error, via a dialog naming the affected files (handled separately from the §8 error-display mapping). Whatever did not conflict is already reflected in the same sync round, so "get the latest state and redo" is only needed for the individual excluded files
- This chapter does not specify a dedicated UI for re-incorporating excluded files (for now, re-running `scan` on the drive/folder containing the excluded files is expected to surface them as a diff again on the next sync; the steps will be documented in the manual)

### 12.6 Known Limitations

Same as Basic Design §21.5.

- Right after publishing to a cloud-sync folder, before the sync has finished, a viewer who opens it may briefly see a mix of old and new data (this is not a fatal corruption). The GUI has no feature to detect or warn about this in code (to be documented as an operational caveat in the manuals)
- If a "sync" on a `collaborative` profile results in exit code 3 (some or all excluded due to conflict), the individual excluded files still require redoing the update work (a re-scan, etc.). The Detailed Design §21.4 revision means unrelated, non-conflicting work is no longer thrown away wholesale, but the cost of the excluded portion itself is not eliminated. The GUI has no feature to prevent this; it only surfaces the affected files via the §12.5 dialog
- Hash collisions (Basic Design §21.3, §21.5) can occur at low frequency not just during migration but also during ordinary file additions and publishing after migration, but since both are resolved automatically by recomputing with a different salt, no dedicated GUI-side handling is introduced. Contention at the moment a version number is finalized is judged almost entirely on genuine shared filesystems such as NAS/SMB via exclusive file creation, but a small residual window remains on cloud-sync folders due to their eventually-consistent nature (Basic Design §21.4); the residual tie-break is decided mechanically by a deterministic criterion based on publisher IDs and requires no user action

Sharing the original full-size images themselves is out of scope. For a viewer to "open the full-size image" or "download" it, the relevant drive must also be connected on the viewer's own PC; if it isn't, the existing error display (§5.4) appears as-is (no change needed).

## Change Log

This section records what changed in each revision and why; refer to the body text from §1 onward for the current specification.

- **Rev.1**: Initial version.
- **Rev.2**: Following a review of "if the GUI itself is force-killed, could an already-launched imgdb CLI subprocess be left orphaned on the OS?", added binding write-side subprocesses to a Windows Job Object so the OS terminates the child process along with it even if the GUI process is force-killed (§3, §6), and added the error display (§8) for the Detailed Design Document's OS-level exclusive lock (exit code 6) as the final defense in case concurrent execution still occurs.
- **Rev.3**: In response to the request "if a trial run was started without an SSD on hand, and an SSD is obtained later, can the DB storage location be changed while the GUI keeps running?", added a migration wizard to the Settings screen that runs `imgdb config relocate-ssd` from the GUI (§9.2).
- **Rev.4**: Based on the actual feel of operating it during trial runs, added an explicit "Exit" button at the bottom of the sidebar (§5, §7). It goes through exactly the same confirmation flow as the X in the top-right of the window.
- **Rev.5**: Upon starting Phase 1 implementation, it turned out that the concrete means of "sending a cancel signal to a subprocess" is not obvious on Windows, and the `CREATE_NEW_PROCESS_GROUP` + `CTRL_BREAK_EVENT` approach was settled on (Detailed Design Rev.9).
- **Rev.6**: Investigated a trial-run report that pressing "Cancel" didn't stop the scan, and found that Python 3.12's Windows venv-specific relay process (venvlauncher) meant the Rev.5 approach never actually reached its target. Changed to a direct launch bypassing the relay (`imgdb_gui/pyexec.py`) (Detailed Design Rev.11).
- **Rev.7**: In response to the requests "only a whole drive can be registered," "the display name can't be changed," and "a registration can't be removed," added rename/delete buttons to the Drives screen (§5.2), and changed the Scan screen's (§5.3) `POST /api/scan` from `drive_label` to `drive_id` (Detailed Design Rev.13).
- **Rev.8**: A user report revealed that the search-result detail panel (§5.4), though documented in the design and manual, was not actually implemented; it was implemented (`GET /api/files/{file_id}/detail`, `POST /api/files/{file_id}/open`).
- **Rev.9**: Did a full code review and resolved: a defect where Job Object handles were never released even after a job finished, accumulating for the GUI process's whole lifetime; an unhandled 500 error when `os.startfile` failed; a race where a stale response from a previous thumbnail click could overwrite the render after a newer click; an XSS concern from rendering file names, etc. in the detail panel unescaped; and a port-selection race at startup (if another process grabbed the port, a blank window would be left open). Also consolidated the per-revision history that had been scattered through the body text into this Change Log section, and tidied the body to describe only the current specification. §12 (CLI extensions discovered during GUI design, already resolved in Detailed Design Rev.5) was fully resolved past history, so it was folded into this section and removed from the body.
- **Rev.10**: Investigated reports that "a black command-prompt window remains after launch" and "can't that black window's process also be terminated when the GUI exits?" The cause was that `pyproject.toml` registered `imgdb-gui` under `[project.scripts]` (same as `imgdb`), making the generated `imgdb-gui.exe` a console-subsystem exe that always claimed a console window regardless of how it was launched. Changed it to `[project.gui-scripts]` to make it a GUI-subsystem exe, resolving the root cause (§3, §10). As a side effect, the GUI process now has no console at all (`sys.stdout`/`sys.stderr`, stdin), so the startup-failure error display that had previously relied on `print()`/`input()` (§3) stopped working. Resolved this by substituting dummy output streams when `sys.stdout`/`sys.stderr` are absent, and replacing the display with a `MessageBoxW` dialog plus writing to a log file. Also changed `run_imgdb_gui.bat` to return without waiting for the GUI itself to finish starting, so the batch file's own console window also closes immediately (§10).
- **Rev.11**: Investigated a report that "after repeatedly stopping and resuming, the target-file count seemed to break — the scan kept running even after progress reached 100%." Resolved a defect in the counting thread (`count_files_background()` in Detailed Design §8.3) where it stopped without reflecting the latest count on termination or an exceptional exit (Detailed Design Rev.18). Along with this, changed the Scan screen's (§5.3) progress display from a single combined processed count to three separate figures: "progress (actually processed since this run started/resumed)," "skipped (already scanned before resume, so only a quick check was needed)," and "total target count."
- **Rev.12**: In response to the request "I want to see the names, versions, and license types of the external tools in use," added an "Info" screen (§5.8) to the sidebar. It uses `imgdb licenses --format json` (Detailed Design Rev.19) directly as its render data, holding no fixed list on the GUI side and fetching it every time the screen is opened. Made it the one screen that can be shown regardless of whether config.yaml exists or is valid.
- **Rev.13**: In response to the feedback "search results only go up to 30 and there's no way to see more," added a "Load 30 more" button below the result grid on the Search screen (§5.4). It works by increasing the existing `top_k` parameter (no CLI-side change needed) by 30 and re-running the search with the same conditions; there is no offset/cursor.
- **Rev.14**: In response to the request "I'd like not just to open the full-size image but also a button to download the original file," added a "Download" button to the search-result detail panel (§5.4). Added `GET /api/files/{file_id}/download`, which shares drive-connection-check and path-resolution logic (`_resolve_original_file()`) with "Open full size" (`POST /api/files/{file_id}/open`).
- **Rev.15**: In response to the request "please add a note on the text search screen that search keywords should generally be in English," added a persistently shown note to the Text tab (§5.4). This limitation itself was already documented in the GUI Manual and CLI Manual, but had not been surfaced on the screen itself.
- **Rev.16**: Upon re-checking against the implementation, corrected places where the body text had been written ahead of the actual implementation: noted that the dashboard (§5.1) has no feature to show the last scan time or run history; noted that the Settings screen's (§9) form items currently cover only the DB storage folder, and the other five items cannot be edited from the GUI; reflected in §8 and §9 that saving settings is a single button that also performs validation, with no field-level red-outline display on failure; noted that the Backup screen (§5.6) has no feature to persistently show the last run time; reflected in the §2 scope table that index migrate's `POST /api/index/migrate` is implemented but there is no screen/button that calls it yet; and corrected the Job Object assignment description (§3's "Implementation note") to match the actual state of `imgdb_gui/jobs.py` (it does not implement `CREATE_SUSPENDED`/`ResumeThread`; it calls `AssignProcessToJobObject` right after `Popen`, leaving a very short gap).
- **Rev.17**: In response to the request "please make it work out of the box even on an English-language Windows install," added a shared CLI/GUI display-language switching mechanism (`imgdb/i18n.py`). `imgdb-gui.exe` now accepts the same `--lang {en,ja}` (default `en`) as `imgdb` (§10); calling `imgdb.i18n.set_lang()` once at startup makes the GUI backend (error dialogs, API responses), the CLI subprocesses it launches (§6, which pass `--lang` through unchanged), and the frontend (the new `imgdb_gui/static/i18n.js`, via the `lang` field of `/api/bootstrap`) all use the same language. Increased the launch batch files to two more variants, `run_imgdb_gui_en.bat` and `run_imgdb_gui_ja.bat` (the existing `run_imgdb_gui.bat` is kept, defaulting to English as before), and updated the "multi-language support is out of scope" note in §11 to reflect what is now implemented.
- **Rev.18**: In response to the feedback "please revisit the search tabs other than Text. Image search should let me specify the query image by drag-and-drop or a file picker instead of typing a path. I have no idea what to enter for Similar/Duplicates search or what results to expect. Doesn't the Metadata search detail panel show a summary of the feature data stored in the DB?", made the following changes (§5.4). (1) Image tab: this section had always described "drag-and-drop of an image file" as the design, but it was never implemented — only a text field for typing a file path existed. Closed that gap: the query image can now be given via drop-zone drag-and-drop or a "Browse..." button (the OS file picker), working around the standard HTML5 File API's refusal to expose an absolute path via pywebview's DOM API (`window.dom.body.on("drop", ...)`, `imgdb_gui/app.py`). (2) Similar/Duplicates tabs: since how to use them and what to expect was unclear, added always-shown explanatory notes without changing any behavior. In particular, documented in-place that the Duplicates tab's existing behavior is a nearest-neighbor search around one arbitrary row in the database, not an exhaustive sweep of every duplicate cluster. (3) Search-result detail panel: added a `phash` field to the `GET /api/files/{file_id}/detail` response, showing pHash — the only human-readable per-file feature value stored in metadata.db (the CLIP embedding vector itself lives only in the faiss index and cannot be read back per file). Also added a `file_id` display and a "Find similar images" button (switches to the Similar tab and runs an immediate search with that file_id), closing the gap where the Similar tab's file_id had no other way to be discovered inside the GUI. Keyword-filtering UI for the Metadata tab itself (the CLI's `--name`/`--drive-label`, etc.) was left out of scope for this revision; only the always-shown note documents that limitation.
- **Rev.19**: In response to further feedback on Rev.18's Duplicates tab and detail panel — "how do I specify the starting file for duplicate search? What is the 'nearest neighbor' distance a measure of, and on what scale (I can't tell if a single digit is right or if I need something like 10)?" and "the pHash in the detail panel has too many digits to be usable without a way to copy it" — made the following changes. (1) Added a starting-file (`file_id`, optional) field to the Duplicates tab, and `--file-id`/`file_id` to both the CLI (`imgdb/cli.py`'s `_cmd_search`, the `dup` branch) and `SearchBody` (`imgdb_gui/server.py`). When given, it uses that file as the starting point instead of an arbitrary database row (when omitted, the previous "pick one arbitrary row" behavior is kept, useful for a quick try). When the given file_id doesn't exist or has no pHash yet, it returns the `file_id_not_found` message or the newly added `file_has_no_phash` message, respectively. (2) Added a "Find duplicates of this image" button to the detail panel (paired with "Find similar images"), which switches to the Duplicates tab and runs an immediate search with that file_id pre-filled as the starting file. (3) In response to "what is the distance a measure of and on what scale," an always-shown note now documents that pHash is an 8x8 = 64-bit fingerprint, the distance (Hamming distance) ranges 0-64, and a rough scale (0-2 = essentially identical, 3-6 = near-duplicate — the default range, 7-12 = quite loose, 13+ = matches broadly even unrelated images, since two random images typically differ by around 32). (4) Added a "Copy" button next to each of the detail panel's `file_id` and pHash values, copying it to the clipboard via `navigator.clipboard.writeText()` (falling back to a hidden `<textarea>` + `execCommand("copy")` if that fails). The underlying behavior — duplicate search is a nearest-neighbor search around one arbitrary starting point each run, not an exhaustive sweep of every duplicate cluster in the database — remains unchanged.
- **Rev.20**: In response to four further points of feedback on Rev.19 — "I assumed duplicate search would take the pHash value itself, but it doesn't; if there's nowhere to use a pHash, no need to show it in the detail panel," "Metadata search is still unclear on how to specify a starting point or narrow results," "pressing Enter should run the search in every tab," and "do the file_id fields on the Similar/Duplicates tabs need increment/decrement spinners?" — made the following changes. (1) Removed the pHash display and its Copy button from the detail panel (and the `phash` field from `GET /api/files/{file_id}/detail`), since duplicate search takes a `file_id` and neither the CLI nor the GUI has any way to feed in a raw pHash value directly. (2) Added a note to the Metadata tab stating that it has no "starting file" concept, plus five optional filter fields — file name (substring), camera (substring), taken on/after, taken on/before, and drive (dropdown) — implemented by passing the CLI's already-supported `--name`/`--camera`/`--after`/`--before`/`--drive-label` straight through via `SearchBody`. (3) Made Enter in any tab's input fields trigger the same search as clicking "Search" (no `<form>` element is used, so there's no collision with default form submission). (4) Hid the browser's default spinner on the Similar tab's `file_id` field and the Duplicates tab's starting-file `file_id` field via a `no-spin` class, reasoning that stepping through an unknown ID one at a time can't lead you to a meaningful ID and the spinner would only invite misclicks; the Duplicates tab's pHash-threshold field keeps its spinner, since stepping through its 0-64 range one at a time is meaningful.
- **Rev.21**: In response to a request to "switch DBs between personal and work use (per client), and be able to point the DB's storage location at a shared drive/cloud storage to share it with other people" (Basic Design §21, Phase5, planned), added §12. **This revision is a finalized policy only; nothing has been implemented yet.** Planned a profile (a name + config.yaml-path pair) managed in a GUI-only `~/.imgdb/profiles.yaml`, switchable from a sidebar dropdown. An existing user (with no `profiles.yaml` yet) behaves as a single implicit profile, with no change in behavior. Switching only needs to swap `AppState`'s `config_path`/`cfg`, and thanks to the existing design where every API route reopens the DB fresh per request (§6, §7), the GUI process itself never needs to restart. For a `sharing.mode: "readonly"` profile (introduced in Detailed Design Rev.22), planned to hide the Scan, Maintenance, and storage-migration-wizard screens (§12.4), and to add an owner-only "Publish to Shared Folder" section to the Backup screen (calling the newly added `imgdb share publish`, §12.5). Updated the scope table in §2 and the out-of-scope list in §11.
- **Rev.22**: In response to a request to revisit Rev.21's "single fixed owner, others read-only" model so that "multiple people can take turns updating it" (Basic Design §21 Rev.7, Detailed Design Rev.23, planned), updated §12. **This revision, too, is a finalized policy only; nothing has been implemented yet.** Added a "Collaborative" type to the add-profile wizard (§12.2); choosing it supplies both a local storage folder and a shared destination folder, and invokes the newly added `imgdb share checkout` (Detailed Design §8.7) as a background job (shown with a progress bar, since this can take a while depending on the shared destination's size). Added a "Collaborative" badge to the sidebar (§12.3) and `"collaborative"` to the `access_mode` type. Added a `collaborative` column to the screen-gating table (§12.4), gated identically to `owner` except for the Backup screen. Added a collaborative-only "Sync with Shared Destination" section to the Backup screen (§12.5, no destination picker needed — just a "Sync" button), and planned that when `imgdb share publish` returns exit code 3 (discarded due to conflict), it is shown via an explicit dialog rather than a toast. Added a note to Known Limitations (§12.6) that the cost of discarded work on conflict, hash collisions, and the version-finalization contention window all receive no dedicated GUI-side handling. Updated the scope table in §2 and the out-of-scope list in §11. See the corresponding Basic Design Rev.7 and Detailed Design Rev.23 for details.
- **Rev.23**: Revisited §5.4 in response to the observation that "`file_id` is never actually typed in by hand, so there's no need to let that constrain the design; the real flow is to narrow things down first via Text/Image/Metadata search, then pick one result and run a Similar or Duplicates search from it." **This revision revisits an already-implemented Phase 1 feature (§5.4); it is a documentation-only change — the implementation (the imgdb_gui code) has not been touched yet.** Removed the numeric `file_id` input field from the Similar and Duplicates tabs; the starting file is now set only via the "Find similar images"/"Find duplicates of this image" buttons in the search-result detail panel (an internal reference, not an editable on-screen field). If either tab is opened with no starting point set, it only shows guidance to search via Text/Image/Metadata first, without running a search. Accordingly, removed the `file_id` number field and the `no-spin`-class spinner-hiding introduced in Rev.18-20, and the detail panel's `file_id` display-and-copy feature (Rev.18), since there is no longer a field to paste it into. Also dropped the Duplicates tab's "pick an arbitrary row from the DB when no starting file is given" quick-try fallback from the GUI (the CLI's own `imgdb search dup` behavior is unchanged). Note that the global-ID plan for `file_id`/`drive_id` examined in Basic Design Rev.7/Detailed Design Rev.23 was grounded solely in faiss's `int64` requirement, never in GUI display/copy convenience, so it is unaffected by this revision.
- **Rev.24**: Following a third-party review from the perspective of an experienced project-management professional (Basic Design §21 Rev.8, Detailed Design Rev.24), updated §12. **This revision, too, is a finalized policy only; nothing has been implemented yet.** Since the meaning of exit code 3 from `imgdb share publish` changed from "my entire update was discarded" to "only the conflicting portion was excluded, and the rest was published/merged," changed the §12.5 "Sync with Shared Destination" dialog to concretely list the conflicting files (showing "nothing was synced" only when everything conflicted). Added a note to the §12.2 add-profile wizard that checkout itself can take longer than usual due to a very brief contention with another participant (Detailed Design §8.7's `checkout_share` redoing its copy). Updated §12.6's known limitations to match the move to partial exclusion (lowering the cost of a conflict, though the cost of the excluded portion itself remains), the fact that hash-collision handling is now a standing mechanism that keeps working after migration, and the fact that residual contention in finalizing a version number is now resolved mechanically via a deterministic tie-break on publisher IDs.
- **Rev.25**: With Detailed Design Rev.25 completing the CLI-core (imgdb package) implementation of Phase5, updated the opening note and the framing at the start of §12. **The GUI (imgdb_gui) side's profile-management/sharing UI that this chapter (§12) describes remains policy-only in this revision too; nothing has been implemented there yet.** Noted explicitly that the CLI core can already be used as-is following [CLI Manual](./ImageDB_CLI_Manual_EN.md) §5.11. This is a cross-reference update only, reflecting Basic Design Rev.9, Detailed Design Rev.25, and CLI Manual Rev.15; the content of §12.1-12.6 (the screen design itself) is unchanged.
- **Rev.26**: Implemented the GUI (imgdb_gui) side's profile-management/sharing UI described in §12. Added reading/writing `~/.imgdb/profiles.yaml` (new `imgdb_gui/profiles.py`), `AppState.access_mode`/`switch_profile()`, API endpoints for listing/adding (create new or register an existing config.yaml)/switching/deleting profiles, joining a shared destination (checkout), publishing, and global-ID migration status (`imgdb_gui/server.py`), and the sidebar profile bar, add-profile wizard, screen gating by readonly/collaborative mode, the backup screen's publish/sync cards, and the maintenance screen's migrate-to-global-IDs button (`imgdb_gui/static/*`). Added `--format json` to `share checkout`/`share publish` in `imgdb/cli.py` so the GUI can read structured job results (publish destination, whether conflicts occurred, etc.) from a job's captured stdout (`imgdb_gui/jobs.py` now supports stdout capture). Updated the opening note and the start of §12 to "Implemented," and added the screens and screenshots to [GUI Manual](./ImageDB_GUI_Manual_EN.md) §4.9.
- **Rev.27**: In response to requests to "also show the file's full path in search results" and to "let metadata search filter by the image's width/height in pixels and by file size, each with an independent at-least/at-most bound" (Detailed Design Rev.26), updated the §5.4 Search screen. Added a "Full path" row to the search-result detail panel (shown only when the target drive/folder is currently connected, otherwise showing that it is unavailable), and added the same value as a hover tooltip on each thumbnail in the results grid. Each row in the duplicate-files list now also shows the full path when connected. Added six filter fields to the Metadata tab — width in pixels, height in pixels, and file size in MB, each with an independent min/max — all optional, and either bound of a pair can be given alone.
- **Rev.28**: Implemented in response to a request to "use the already-built image feature DB to generate a Japanese caption for a selected image" (Basic Design §22, Phase6; Detailed Design Rev.27). Added a display area for the VLM-generated Japanese caption (`caption_ja`) and a "Generate caption"/"Regenerate" button to the §5.4 detail panel (starts a job via `POST /api/files/{file_id}/describe`, waiting for completion via the existing `/api/jobs/{job_id}/status` polling; no new polling endpoint was added). Added a caption (substring match) filter field to the Metadata tab, passed straight through to `search meta --caption` via `SearchBody.caption`. The §9 settings screen gained no form fields for the VLM's model name/device/quantization, for the same reason CLIP's never did (config.yaml is edited directly; same treatment as CLIP).
- **Rev.29**: Implemented in response to a request that "the VLM model file isn't always used, so let me download/delete it on demand from the GUI/CLI" (Basic Design §22.7; Detailed Design Rev.29). Added new §9.3, "Downloading / Removing the Captioning Model (VLM)," to the settings screen: a display of whether it is downloaded and how much space it uses, plus "Download"/"Delete" buttons. Added `GET /api/model/vlm/status`, `POST /api/model/vlm/download` (a job, reusing the existing `/api/jobs/{job_id}/status` polling), and `POST /api/model/vlm/remove` (a synchronous call, since it only deletes a local file). It only acts on the local-only cache, so it also works on a readonly profile.
- **Rev.30**: Implemented in response to a request to "let me pick from several VLMs well-suited to pairing with CLIP and download one, showing its storage and VRAM requirements at selection time" (Detailed Design Rev.30). Renamed §9.3 to "Selecting / Downloading / Removing the Captioning Model (VLM)," and changed the card from supporting only a single model's download/delete to a `<select>` that picks from a list of candidates including models well-suited to pairing with CLIP. Added new `GET /api/model/vlm/presets` (a wrapper around `imgdb model list --format json`) that fetches the candidate list (estimated disk usage, estimated VRAM usage, vision-encoder type, whether downloaded, whether in use) and displays it on selection. Added a `name` (repo id) to the body/query of the existing `GET /api/model/vlm/status`, `POST /api/model/vlm/download`, and `POST /api/model/vlm/remove` so any model can be targeted, and added a new "Use this model" button backed by `POST /api/model/vlm/use` that saves the model in use to config.yaml. All of these only act on the local-only cache/local-only setting, so they also work on a readonly profile.
- **Rev.31**: Re-checked this document against the implementation (`imgdb_gui/server.py`, `imgdb_gui/static/app.js`) in response to a request to bring the documentation up to date with the code and re-check consistency across documents, including any remaining references to outdated specs. The table of contents, §2, §11, and §12.2 had several places still reading "planned"/"not implemented" for §12 (Profile Management and Shared Profiles) even though it was already implemented (§12's own heading already said "Implemented," so this was internally contradictory); fixed all of them to "Implemented." For §5.4's caption display area, removed the claim that the generation time is shown in the UI: `caption_generated_at` is included in the `GET /api/files/{file_id}/detail` response but is never actually used by the implementation (app.js). Added the missing exit-code-7 (`ReadOnlyModeError`) row to the error tables in §8 and §9.2. Fixed the description of `config relocate-ssd` failure/abort display, which claimed a dedicated migration dialog/wording that the implementation does not have — it only goes as far as the generic warning/error toast — to match the actual implementation. Added a description of the implemented "Save as New Profile" button to §9. Added a description of the file-picker dialog ("Browse" button) on the existing-config.yaml registration tab to §12.2.
