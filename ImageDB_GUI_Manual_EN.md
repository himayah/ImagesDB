# imgdb GUI Manual (Rev.30)

[Japanese version](./ImageDB_GUI_Manual.md)

Manual for the GUI wrapper application (imgdb-gui) of the external HDD image management / similarity search system.

> [!NOTE]
> **The screenshots in this manual are from an actual capture of the English-language UI (`--lang en`, the default), registered and scanned with dummy test data (solid-color shapes).** They are not the user's own actual photo collection. The DB-storage migration wizard (§4.7.1) and the sidebar's "Exit" button (§5) have no screenshots, so they are described in text only.
>
> This document is a manual assuming **Phase 1 implementation is complete**, based on the specifications finalized in the [Basic Design Document](./ImageDB_BasicDesign_EN.md) (Rev.14), the [Detailed Design Document](./ImageDB_DetailedDesign_EN.md) (Rev.31), the [CLI Manual](./ImageDB_CLI_Manual_EN.md) (Rev.20), and the [GUI Wrapper Design Document](./ImageDB_GUI_Design_EN.md) (Rev.31). This manual documents only already-implemented GUI (imgdb_gui) behavior: §21/§12 of the documents above (Profile Management / Multi-Person Sharing, Phase5) are now implemented on both the CLI-core (imgdb package) side and the GUI side (profile-management/sharing UI) — see §4.9. The revised starting-point-selection flow for the Similar/Duplicates tabs in §5.4 (Rev.23) is still policy-only and not yet implemented, so it is not covered here. See the "Change Log" at the end for past discussion history and the background of each decision.

---

## Table of Contents

1. [Prerequisites](#1-prerequisites)
2. [Installation / Preparation Before Launch](#2-installation--preparation-before-launch)
3. [How to Launch](#3-how-to-launch)
4. [Screens and Operation](#4-screens-and-operation)
5. [How to Exit](#5-how-to-exit)
6. [Reading Error Displays](#6-reading-error-displays)
7. [Impact on the Environment from Installation/Use](#7-impact-on-the-environment-from-installationuse)

---

## 1. Prerequisites

imgdb-gui is **an application that wraps the imgdb CLI**, and assumes the CLI itself has already been set up. The hardware requirements (GPU, RAM, external HDD/SSD, etc.) and the steps to install torch/torchvision, etc. on Windows are identical to chapters 1-3 of the [CLI Manual](./ImageDB_CLI_Manual_EN.md). This document covers only the parts specific to the GUI.

## 2. Installation / Preparation Before Launch

Add the GUI's packages to the same Python virtual environment where the CLI setup (CLI Manual §2, §3) was already completed (GUI Wrapper Design Document §4, §10).

```powershell
.venv\Scripts\Activate.ps1
pip install -c scripts\constraints.txt fastapi uvicorn pywebview
pip install -e .   # assumes the imgdb-gui entry point has been added to pyproject.toml
```

config.yaml (the one created in CLI Manual §3.2) is also read by the GUI. Either register drives beforehand with the CLI (CLI Manual §3.4), or do it from the screen the first time the GUI launches (§4.2).

## 3. How to Launch

With the virtual environment activated, launch with the following command.

```powershell
imgdb-gui
```

Three files are provided at the repository root: `run_imgdb_gui.bat` (default, English), `run_imgdb_gui_en.bat` (explicitly English), and `run_imgdb_gui_ja.bat` (Japanese). Double-click any one of them and `imgdb-gui` launches. `imgdb-gui` never shows a black command-prompt window (same as an ordinary Windows application). The batch file's own window also closes right after launching.

A local web server (a free port on 127.0.0.1, never exposed externally) starts, and a pywebview window opens automatically. There is no browser address bar, etc. — it looks like an ordinary Windows application (GUI Wrapper Design Document §3). If the local server itself fails to start (e.g. another app is using the same port), or an unexpected error occurs during startup, an error dialog is shown and the app exits instead of leaving a blank window. Details are recorded in `%USERPROFILE%\.imgdb\gui_crash.log`.

- `--config <path>`: Specifies which config.yaml to use explicitly (if omitted, uses the default path decided at GUI install time; unlike the CLI, it does not search the current directory — GUI Wrapper Design Document §6). This default path is used no matter which launch batch file you use
- `--lang {en,ja}`: Switches the language of the screen and error messages (default `en`). English is the default so it works out of the box even on an English-language Windows install; `--lang ja` is passed, giving Japanese display, only when launched via `run_imgdb_gui_ja.bat`. The CLI subprocesses the GUI launches behind the scenes inherit the same language, so CLI-originated messages shown in error dialogs also match the screen's language (GUI Wrapper Design Document §6, §10)
- If config.yaml is not found, you are automatically guided to the Settings screen (§4.7)

## 4. Screens and Operation

The left-hand side navigation switches between eight screens (GUI Wrapper Design Document §5). The explanation below follows the basic flow of use.

```mermaid
flowchart LR
    A[4.1 Dashboard] --> B[4.2 Drives]
    B --> C[4.3 Scan]
    C --> D[4.4 Search]
    D -.as needed.-> E[4.5 Maintenance]
    D -.as needed.-> F[4.6 Backup]
    A -.first time only.-> G[4.7 Settings]
    A -.as needed.-> H[4.8 Info]
```

### 4.1 Dashboard

The screen shown right after launch. At a glance, you can see the number of registered drives, total file count, and the index type and count. If a scan is running, a progress bar is also shown here. **There is currently no display of the last scan time, or a history of past scans, backups, etc.**

![Dashboard](./images/gui_screenshots_en/01_dashboard.png)

### 4.2 Drives

Clicking "Drives" in the sidebar shows a list of registered drives/folders (label, target, last-seen time) — equivalent to the CLI's `drives list` (CLI Manual §3.4). Rows do not carry a connection-status badge (connected/not connected); that is only determined the moment a `scan` is run (§4.3).

![Drives](./images/gui_screenshots_en/02_drives_list.png)

Clicking "+ Add drive/folder" opens a dialog for folder selection and label entry (equivalent to the CLI's `drives register`). The folder can be either a drive root or any folder (everything under it becomes a scan target recursively). Clicking "Register" applies the registration, adds a new row to the list, and closes the dialog.

![Add a drive/folder](./images/gui_screenshots_en/03_drives_add.png)

Clicking "Rename" on a row opens a confirmation modal with an input field pre-filled with the current display name. Enter a new display name and click "Rename" to apply it. The display name can be changed freely at any time and does not affect internal GUI behavior such as which scan target is selected (internally it is managed by a separate identifier — drive_id — from the display name).

Clicking "Delete" on a row first retrieves the number of scanned files for that drive/folder, then shows a confirmation: "Data for this many files will be deleted (the original images are not deleted). This cannot be undone." Clicking "Delete" completely removes the registration itself, along with the metadata, thumbnails, and similarity-search data scanned so far, from the database. **The original image files on the external HDD are never deleted.**

### 4.3 Scan

On the "Scan" screen, choose a target from the registered drives and click "Start scan" (equivalent to the CLI's `imgdb scan --drive <label>`). The "Full scan" checkbox is always shown unchecked (it is never checked automatically, whether this is the first scan or not); running without checking it automatically performs a differential (incremental) scan. Check it if you want to explicitly force a full scan (Basic Design Document §8).

![Scan screen, before starting](./images/gui_screenshots_en/04_scan_idle.png)

Clicking "Start scan" switches the same screen to a progress-bar display, and the scan itself starts right away (counting the target file count proceeds in parallel in the background, so you are never kept waiting for the count to finish — Detailed Design §10.2). While the count isn't finished yet, "Counting total files..." is shown; once the count has progressed somewhat, "progress (actually processed since this run started/resumed) + skipped (already scanned before resume, so only a quick check was needed) / total target count (%)" is updated in real time by polling the same `scan_sessions` table as the CLI's one-line progress (CLI Manual §5.2, GUI Wrapper Design Document §5.3). While the count isn't finished, the total target count (the denominator of the progress percentage) keeps increasing provisionally, so the percentage may temporarily appear to decrease — this is not abnormal. If the target-file count itself is interrupted or fails for some reason, the display reverts to "Counting total files..." (the progress percentage never gets stuck at 100% while the scan is actually still running). Pressing "Cancel" stops it safely, the same as the CLI's `Ctrl+C`; the next scan resumes incrementally from where it left off. Also, if you come back to this screen after viewing another one, the buttons and progress display are automatically restored if a scan is still running in the background.

![Scan screen, running](./images/gui_screenshots_en/05_scan_running.png)

### 4.4 Search

The "Search" screen switches between search methods via tabs (Text/Image/Similar/Duplicates/Metadata). In the initial state, only the query input field and a hint are shown.

![Search screen, before input](./images/gui_screenshots_en/06_search_input.png)

Enter a keyword and click "Search" (equivalent to the CLI's `imgdb search text ... --format json`) and the results are shown as a grid of thumbnails. Each thumbnail has a score (similarity) overlaid as a badge, with the file name, storage drive, and capture date below it. If there are zero matching results, only "No results" is shown (this is a normal outcome, not an error). If instead "Search failed" is shown, it means the CLI command itself failed to run for some reason (e.g. the image file specified for `search image` doesn't exist/can't be read, or the GPU isn't available). The specific reason follows the message, so check there.

A single search shows up to 30 results. If there are more matches, a "Load 30 more" button is shown below the result grid; clicking it reloads with the next 30 included (and can be clicked repeatedly). If there are fewer than 30 matching results, this button is not shown.

**Text search assumes English keywords as the baseline.** Since the default CLIP model's (ViT-B-32/laion2b_s34b_b79k) text encoder was built from English-centric training data, an English keyword like "beach" gives the expected results, while a Japanese keyword like "ビーチ" tends to produce results almost unrelated to the image content (because the Japanese text gets split into byte fragments that were not treated as meaningful units during training). This is a known limitation stemming from model choice, not a bug. If search results in Japanese are poor, try an English keyword instead. This note is always shown on the text-search screen.

![Search results](./images/gui_screenshots_en/07_search_results.png)

Clicking a thumbnail opens a detail panel on the right. The selected image is highlighted with a border. In addition to file info (full path, capture date, size, camera, File ID), the panel also shows a list of other locations if the same content is duplicated in multiple places (directly reflecting the canonical/duplicate mechanism in Detailed Design §5). The "full path" is shown only when the target drive/folder is currently connected; otherwise it shows "unavailable" (the folder/drive label itself is always shown regardless of connection state). Hovering over a thumbnail in the results list also shows the same full path as a tooltip (nothing is shown for an image whose drive is not connected). Clicking "Open full size" opens the original file in the default image viewer if the target drive is connected. Clicking "Download" likewise saves the original file as-is if the target drive is connected (it behaves as an ordinary browser/WebView download). If the drive is not connected in either case, guidance to "Please connect {drive label}" is shown. If thumbnails are clicked in quick succession, the panel always shows information for the last-clicked image.

The "File ID" in the panel is exactly the ID the Similar tab expects; clicking "Find similar images" switches to the Similar tab and runs the search immediately with this file_id already filled in (there's no need to type it in by hand). Likewise, clicking "Find duplicates of this image" switches to the Duplicates tab and runs the search immediately with this file_id already filled in as the starting file (see below). Since dragging to select and copy such a long File ID by hand is tedious, a "Copy" button next to it copies it to the clipboard, ready to paste into another app. (The perceptual hash (pHash) was shown here for a while too, but it was removed: duplicate search takes a file_id, and there was nowhere in the app to actually paste a raw pHash value to use it.)

Near the bottom of the panel is a caption field (Basic Design §22, Phase6). For an image with no caption yet, only a "Generate caption" button is shown. Clicking it has a Vision-Language Model (VLM, default `Qwen/Qwen3-VL-8B-Instruct`) read the image and generate a Japanese caption; once done, the generated text and the model name used are shown (the button reads "Generating..." and is disabled while running — the first call can take tens of seconds to a few minutes). For an image that already has a caption, the text is shown as-is, with a "Regenerate" button to redo it. If generation fails, an error toast appears in the bottom-right corner and the panel's display is left unchanged.

Pressing Enter in any tab's input fields runs the same search as clicking "Search."

![Search result detail panel](./images/gui_screenshots_en/08_search_detail.png)

> The caption field added in this revision (Rev.27) is not yet reflected in screenshot 08 above (the captured image still shows the look from before this change).

**Image tab**: the query image is specified by drag-and-drop or the "Browse..." button (the OS file picker) instead of typing a file path. Dropping or picking a file shows the chosen path and runs the search automatically (no need to press "Search" again).

**Similar tab**: enter the file_id of an image already in the database, and it returns images whose CLIP embedding is closest to that file's (similar overall content/composition). The file_id is shown in the detail panel that opens when you click a thumbnail in another search tab; normally you'd get it there, or jump directly via the "Find similar images" button described above. This field has no up/down spinner (stepping through an unknown file_id one at a time can't get you to a meaningful ID).

**Duplicates tab**: has two fields, "Starting file (file_id, optional)" and "pHash distance threshold (0-64, default 6)". When you give a starting file, it returns files within the threshold's Hamming distance of that file's perceptual hash (pHash), so it finds near-identical images (resized/recompressed/lightly edited copies of the same shot), not merely similar-looking photos.

If you leave the starting file blank, an arbitrary file from the database is picked (useful for a quick try). **In that case the file picked can differ run to run, so results can change at the same threshold.** To pin down the starting file, use the "Find duplicates of this image" button in the detail panel that opens when you click a thumbnail in another tab, or type a file_id directly (this field has no spinner either, for the same reason as the Similar tab's). **Either way, it checks against only one starting file each run, not every file in the database, so it will not surface every duplicate cluster.**

The pHash distance threshold is specified on a 0-64 scale, since a perceptual hash is an 8x8 = **64-bit fingerprint** (a single digit is enough — you don't need anything like a 2-digit value in the teens or higher). Rough scale: **0-2** = essentially identical (only resize/recompression-level differences); **3-6** = near-duplicate (the default range; may include cropping or light edits); **7-12** = quite loose (unrelated images start to slip in); **13+** = matches broadly, even unrelated images (two random images typically differ by around 32). This guidance is always shown below the Duplicates tab's fields.

**Metadata tab**: unlike the Similar/Duplicates tabs, there is no "starting file" concept here. It simply lists files from the database filtered by the following optional fields: "File name contains" and "Camera contains" (both substring matches), "Taken on/after" and "Taken on/before" (by the photo's EXIF capture date, not the scan date), "Drive" (a dropdown; leave as "(any drive)" for no filter), "Width (px)", "Height (px)", "File size (MB)", and "Caption contains" (substring match, Basic Design §22, Phase6 — searches captions saved via "Generate caption" above). Leave every field blank and click "Show list" to list everything, most recently taken first, as before.

Width, Height, and File size share the same compact layout: pick "at least (≥)" or "at most (≤)" from the first dropdown and enter a number (that alone gives a simple one-sided filter). The next dropdown offers "—" (no second condition, the default), "and", or "or"; choosing "and" or "or" reveals a second condition (another at-least/at-most dropdown plus a number) to its right. "And" keeps only rows satisfying both conditions — **inside** a range (e.g. width at least 72px and at most 144px → within the 72–144px range). "Or" keeps rows satisfying either condition — **outside** a range (e.g. width at most 72px or at least 144px → outside the 72–144px range; "and" cannot express this).

![Metadata tab filter condition (width at least 72px and at most 144px)](./images/gui_screenshots_en/search_meta_filter.png)

Combine any number of fields to narrow the list further — for example, Camera = "Canon", Taken on/after = 2024-01-01, and Width = "at least" 3000 together list only photos taken on a Canon camera from 2024 onward that are at least 3000px wide.

### 4.5 Maintenance

The "Maintenance" screen shows a list of files not seen for 90+ days (equivalent to the CLI's `maintenance review-missing`, read-only). Select targets with checkboxes and click "Confirm delete selected." The "Run consistency check" and "Delete orphaned thumbnails" buttons in the top right correspond to `maintenance check-consistency` and `maintenance gc-thumbnails`, respectively. If the current profile hasn't yet migrated to global IDs, a "Migrate to global IDs" card is shown at the top of the screen (see §4.9).

![Maintenance screen](./images/gui_screenshots_en/09_maintenance.png)

Clicking "Confirm delete selected" shows a confirmation dialog in place of an interactive y/n prompt (corresponding to the design where the CLI's `confirm-delete` defaults to a dry run). Review the content and click "Delete N item(s)" to actually transition them to the deleted state for the first time. Cancelling leaves everything unchanged.

![Delete confirmation dialog](./images/gui_screenshots_en/10_maintenance_confirm.png)

### 4.6 Backup

Choose a backup destination folder and a Tier (1: required — metadata.db + index / 2, all: also includes the thumbnail DB), then click "Run backup" (equivalent to the CLI's `imgdb backup run`). It's fine to click this even while a scan is running (a safe online backup via SQLite's `VACUUM INTO` mechanism, Detailed Design §8.7). While running, "Running..." is shown; once it completes, that indicator disappears and the result is reported via a toast notification. **There is currently no feature to persistently show the last run's time and result on screen.**

![Backup screen](./images/gui_screenshots_en/11_backup.png)

Depending on the profile's type, one more card is shown below the backup card (see §4.9): a normal profile shows a "Publish to shared folder" card, a collaborative profile shows a "Sync with shared destination" card. A read-only (shared) profile shows neither.

### 4.7 Settings

The screen for editing config.yaml. **Only the "DB storage folder" item is currently form-editable**; other items such as the CLIP model, GPU usage, vector-index thresholds, and missing-file retention period cannot be edited from this screen — edit config.yaml directly if a change is needed. Clicking "Save and validate" writes the input back to config.yaml and simultaneously performs validation equivalent to `imgdb config validate`, showing the result ("The configuration is valid" or the details of a `ConfigError`) as text below the button. **There is no separate button for validation only, and no feature to highlight an invalid item with a red outline.** "Save and validate" **rewrites the currently active profile's own config.yaml in place**, and the screen always shows a note to that effect.

To try a different DB folder without losing the current profile's settings, use the "Save as a new profile" button on the same screen instead. It registers the folder entered in the "DB storage folder" field as a new, separate normal (read/write) profile under a name you choose (added to the profile bar immediately, with no need to restart the GUI). For a shared (read-only) or collaborative profile, use the "Add profile" wizard described in §4.9 instead.

![Settings screen](./images/gui_screenshots_en/12_settings.png)

For a normal profile, this screen also shows a "Join a shared destination" card for checking out a shared folder (see §4.9). A collaborative profile shows a read-only card displaying the shared destination instead. A read-only (shared) profile hides the "Migrate storage location" button (§4.7.1).

### 4.7.1 Changing the DB Storage Location (Moving It)

> No mockup image exists for this feature yet. The description below is based on the specification in GUI Wrapper Design Document §9.2.

Used when you started a trial run without an SSD on hand (using an internal drive, etc.) and later obtained an SSD for DB storage. Clicking "Migrate storage location" next to the "DB storage folder" item on the Settings screen opens the wizard.

1. The current storage location and the total size of the data stored there are shown
2. "Select destination folder" opens a folder-picker dialog. If the chosen folder's free space is insufficient, a warning is shown on the spot and "Start migration" becomes unclickable
3. Clicking "Start migration" shows a progress bar (copied / total), just like on the Scan screen
4. On completion, a message is shown: "The DB storage location has been changed. After checking its contents, delete the old folder (the previous path) manually." **There is no need to close and reopen the window** — subsequent screens automatically reference the new storage location
5. Pressing "Cancel" partway through shows a confirmation: "Aborting means the copy will start over from scratch next time. Abort?" It is only actually aborted if "Abort" is chosen. **Since the copy doesn't support resuming, if it is aborted or fails, running the wizard again next time means copying everything from scratch.** The source data, however, always remains intact

### 4.7.2 Selecting / Downloading / Removing the Captioning Model (VLM)

> No mockup image exists for this feature (it was added after the screenshots were last updated).

The settings screen has a card for selecting and managing the VLM model used by caption generation (the "Generate caption" button in §4.4) (Basic Design §22.7, Phase6, Phase6 extension). The model file is several GB to over ten GB, and sits on disk doing nothing while the captioning feature is never used, so you can download it only when you need it and delete it again once you no longer do.

A dropdown at the top of the card lets you pick any model from a list of candidates that includes ones well-suited to pairing with CLIP (CLIP/SigLIP-family vision encoders); the option for the model currently in use is marked with a star. Selecting one shows that model's vision-encoder type, a short description, its estimated disk usage, its estimated VRAM usage (based on config.yaml's `model.vlm.quantization`), and whether it is already downloaded — so you can check the storage/VRAM requirements before starting a download.

- **Download**: clickable only when the selected model is not yet downloaded. Starts a background process the same way Scan does (the first time can take a while); once it completes, the display changes to "Downloaded."
- **Delete**: clickable only when the selected model is downloaded. Only deletes the local file, so it finishes right away. If you try to generate a caption with that model after deleting it, the next `describe` run automatically re-downloads it.
- **Use this model**: disabled when the selected model is already in use. Clicking it switches config.yaml so that "Generate caption" uses this model from now on (this does not download it; if it is switched to while not yet downloaded, it is downloaded automatically the next time a caption is generated).

To use a Hugging Face repo id that is not in the list, either edit the config file directly, or use the CLI's `imgdb model use --name <repo id>` (see §5.3.2).

### 4.8 Info

> No mockup image exists for this screen (it was added after the screenshots were last updated).

The names, versions, and license types of the Python packages imgdb actually uses (the full set of libraries used for CLIP inference, vector search, the GUI display, etc.) are as follows (the same content as `imgdb licenses` in CLI Manual §5.10). Package names are linked to their homepage/repository. A package whose license type is not recorded in its metadata in a machine-readable form is shown as "Unknown (needs review)"; one estimated from the first line of its full license text is shown as "(estimated)" — both indicate that the package's own distribution needs to be checked directly. This is the one screen that can be shown even with config.yaml unset or unvalidated.

### 4.9 Profile Management and Shared Profiles

The "profile bar" at the top of the sidebar switches between multiple config.yaml files (= profiles). Profiles are a GUI-only concept, with the list stored in `~/.imgdb/profiles.yaml` (the imgdb CLI itself has no knowledge of this file; see GUI Wrapper Design Document §12 for details). If no profile has been registered yet, a single profile named "Default" pointing at the current config.yaml is shown automatically.

![Profile bar](./images/gui_screenshots_en/13_profile_bar.png)

- Switching profiles in the dropdown returns to the dashboard and shows that profile's DB. Switching is blocked while a job (scan, backup, etc.) is running, with a toast explaining why.
- If a profile is "Shared (read-only)" or "Collaborative," a badge (orange for read-only, blue for collaborative) is shown below the dropdown. A normal profile shows no badge.
- The "Add profile" button opens a wizard. The "Create new" tab asks for a name, a DB storage folder, and a type (Normal / Shared (read-only) / Collaborative). Choosing Collaborative reveals an additional shared-destination-folder field. The "Register existing config.yaml" tab lets you register an existing config.yaml under a name as-is. Both tabs have a "Browse" button that opens a file/folder picker dialog, so the path never has to be typed by hand.

![Add-profile wizard](./images/gui_screenshots_en/14_profile_add_wizard.png)

**Screen gating**: for a "Shared (read-only)" profile, the sidebar's "Scan" and "Maintenance" items are hidden, and the "Drives" screen becomes list-only (registering, renaming, and deleting a drive are all disabled). "Normal" and "Collaborative" profiles both get every screen as usual.

**Migrating to global IDs**: before a profile can join a shared destination as "Collaborative," it must first be migrated once, on the Maintenance screen, to global IDs (values computed deterministically from content), so that IDs added independently by different people never collide. A profile that hasn't migrated yet shows a dedicated card at the top of the Maintenance screen; clicking "Migrate to global IDs" runs the migration (no rescan is needed, and normal use is unaffected). The card disappears once migration is done.

![Migrate to global IDs](./images/gui_screenshots_en/15_maintenance_migrate_ids.png)

**Joining a shared destination**: on the Settings screen, the "Join a shared destination" card lets you specify a shared folder and click "Join" to convert this profile to "Collaborative" (if global-ID migration hasn't been done yet, this fails with a message directing you to migrate on the Maintenance screen first). If the shared destination already has data, the local DB is replaced with its content. On success, the profile bar's badge changes to "Collaborative," and from then on you can take turns updating the data with others.

**Publish and sync**: the Backup screen gets one extra card depending on the profile's type.

- Normal profile: the "Publish to shared folder" card — specify a shared destination folder and click "Publish" to publish the full current metadata, thumbnails, and vector index to the shared destination (unlike the backup above, there's no Tier choice; the full set is always published).

![Publish to shared folder](./images/gui_screenshots_en/16_backup_publish.png)

- Collaborative profile: the "Sync with shared destination" card — clicking "Sync" publishes your local updates to the shared destination and merges in anyone else's updates published since your last sync.

![Sync with shared destination](./images/gui_screenshots_en/17_backup_sync.png)

For both publish and sync, if someone else updated the same file first (a conflict), a dialog lists the conflicting files and those files' updates are not published (non-conflicting updates still publish normally). If there was nothing new to publish, a toast reports that instead of an error.

## 5. How to Exit

Pressing the "×" in the top-right of the window, or the "Exit" button at the bottom of the sidebar, terminates the GUI process (both go through the same confirmation flow). If a job is running (a scan, a backup, etc.), a confirmation is shown: "Exiting will abort it. Continue?" Choosing to continue sends a cancel signal to the subprocess, which is safely cancelled just as in CLI Manual §6 (it can resume automatically via an incremental scan next time). If no job is running, it exits immediately without confirmation.

Even if the GUI terminates suddenly without going through the confirmation dialog above — a force-kill from Task Manager, a PC crash, etc. — a running subprocess such as a scan is automatically terminated along with it by the OS (GUI Wrapper Design Document §3). There is no need to manually find and terminate the process. After restarting the GUI, the dashboard is shown reflecting the same resumability guarantee as CLI Manual §6 (the next scan automatically resumes from the diff).

## 6. Reading Error Displays

Shows the CLI's exit code as a dialog or toast notification (GUI Wrapper Design Document §8).

| Exit code | Display |
|---|---|
| 0 | Success toast notification |
| 1 | Error dialog + log excerpt |
| 2 | On the Settings screen, error details shown as text below the save button (no field-level red-outline display); elsewhere, a dialog |
| 3 | Warning toast + "Open log" button |
| 4 | "Drive not found" dialog + retry button |
| 5 | "GPU not available" dialog (guides to the check command in CLI Manual §2.5) |
| 6 | "Another operation is already running" dialog + retry button |
| 7 | "This is a shared (read-only) profile. Writes are not allowed." warning toast |

The exact wording and behavior pair up with the table in CLI Manual §7. Exit code 6 can appear when a scan or similar is started in very quick succession, or when the same operation is attempted from the GUI while the CLI is being run directly from a terminal at the same time. Since this is simply the CLI's own concurrency-prevention mechanism at work (CLI Manual §8.5), there is no problem if you wait a bit and retry. There is no need to manually touch a file like `imgdb.lock`.

Failures and aborts for "Migrate storage location" (§4.7.1) are shown with the same generic warning/error toast as the table above (there is no dedicated dialog or wording). On an abort, a separate notification ("Cancellation request sent") also appears right after the cancel signal is sent. In neither case is the source data ever damaged — just run the wizard again from the beginning.

## 7. Impact on the Environment from Installation/Use

In addition to the CLI-only case (CLI Manual §8), the following are GUI-specific impacts.

- Disk: roughly tens of MB for adding fastapi/uvicorn/pywebview (contained within the virtual environment)
- Network: communicates only over the local loopback (127.0.0.1); never exposed externally
- Process: one local web server runs internally while the GUI is running (it terminates when the window closes)
- Impact on the original images, DB, and index is the same as the CLI (read-only access; all writes go through a CLI subprocess)

## Change Log

This section records what changed in each revision and why; refer to the body text from §1 onward for the current specification. Until now, this document had written the background of each revision directly into the body text on every revision; this is the first time (Rev.9) it has been given a version number, and the past changes that can be inferred from the existing text have been retroactively organized as Rev.1-8.

- **Rev.1**: Initial version (a manual written as a design mockup based on the GUI Wrapper Design Document's screen layout).
- **Rev.2**: Updated §3 (How to Launch) since `run_imgdb_gui.bat` was added to the repository root.
- **Rev.3**: Added §4.7.1, describing how to change (move) the storage location when a trial run was started without an SSD on hand and an SSD was obtained later (corresponding to the migration wizard added to the GUI Wrapper Design Document).
- **Rev.4**: Updated §5 since an explicit "Exit" button was added to the bottom of the sidebar, based on the actual feel of operating it during trial runs.
- **Rev.5**: Investigated a trial-run report that the Scan screen's progress bar didn't move at all, and found that `scan_sessions` held no total target-file count and so couldn't compute a percentage; updated §4.3 to match the addition of `files_total`. At the same time, a separate implementation bug — "the progress display and cancel button aren't restored after viewing another screen and coming back to the Scan screen" — was also found and resolved.
- **Rev.6**: Investigated a report that "the scan doesn't stop even when I press Cancel," and found that a Python 3.12 venv-specific relay process was in the way, preventing CTRL_BREAK_EVENT from actually reaching the process running the scan; fixed with a direct launch bypassing the relay. The "can be safely cancelled" statements in §4.3 and §5 now actually hold true thanks to this fix. In addition, in response to the feedback "in an environment where counting the target-file count takes a long time, starting the scan itself gets delayed," updated §4.3 to reflect that counting was changed to run in the background in parallel with the scan itself.
- **Rev.7**: Updated §4.2 to reflect that, following requests "only a whole drive can be registered," "the display name can't be changed," and "a registration can't be removed," the Drives screen gained folder-specific addition, renaming, and deletion.
- **Rev.8**: Investigated a report that "clicking a thumbnail doesn't open the detail panel and doesn't show a border either," and found that the feature described in §4.4 had not actually been implemented; implemented it. Following that, in response to a question about whether the "Search failed" display also appears when there are zero matching results, found and resolved a defect where an invalid path given to `search image` produced an unhandled error display as-is, and a defect where any search method failed if the file name contained a character not representable in the ANSI code page of a Japanese-language environment; documented the difference in §4.4.
- **Rev.9**: Gave this document a version number for the first time, consolidating the revision history that had been written throughout the body text into this Change Log section and tidying the body to describe only the current specification. In doing so, it turned out the body was referencing the [GUI Wrapper Design Document](./ImageDB_GUI_Design.md) as two different, contradictory versions (Rev.5 and Rev.8) at once; unified it to Rev.9. The opening note had read as if the mockups were pre-implementation, so it was corrected to state that implementation and trial runs were already complete and only the images were not yet updated. Also added a note to §4.4 about Japanese keyword search results being markedly worse than English ones (confirmed to be a known limitation stemming from the default CLIP model's English-centric tokenizer).
- **Rev.10**: In response to a comment that "the screenshots are not up to date," replaced the 12 design-mockup images with screenshots from an actual build (captured via Playwright with dummy test data registered and scanned; the user's own real data was not used). The migration wizard and the "Exit" button's confirmation dialog had no images to begin with and were out of scope for this replacement. Updated the opening note from "design mockup" to state that these are captures from an actual build.
- **Rev.11**: Investigated reports that "a black command-prompt window remains after launch" and "can't that black window's process also be terminated when the GUI exits," and found the cause was that `imgdb-gui.exe` had been built as a console-subsystem exe; resolved it by changing it to a GUI-subsystem exe (GUI Wrapper Design Document Rev.10). Updated §3 accordingly, noting that startup-failure error display is now a dialog plus a log file (`gui_crash.log`).
- **Rev.12**: Investigated a report that "after repeatedly stopping and resuming, the target-file count seemed to break — the scan kept running even after progress reached 100%," and resolved a defect where the counting thread stopped without reflecting the latest count on termination or an exceptional exit (Detailed Design Rev.18, GUI Wrapper Design Document Rev.11). Updated the progress display on the Scan screen (§4.3) accordingly, breaking it into three figures: "progress (actually processed since this run started/resumed)," "skipped (already scanned before resume, so only a quick check was needed)," and "total target count."
- **Rev.13**: Added a description of the new "Info" screen (§4.8, GUI Wrapper Design Document Rev.12), added in response to the request "I want to see the names, versions, and license types of the external tools in use." Updated the left-navigation screen count from 7 to 8.
- **Rev.14**: Added a description to §4.4 of the "Load 30 more" button (GUI Wrapper Design Document Rev.13), added in response to feedback that "search results only go up to 30 and there's no way to see more."
- **Rev.15**: Added a description to §4.4 of the "Download" button (GUI Wrapper Design Document Rev.14), added in response to the request "I'd like not just to open the full-size image but also a button to download the original file."
- **Rev.16**: Added a description to §4.4 of the persistently shown note (GUI Wrapper Design Document Rev.15) on the text-search tab, added in response to the request "please add a note on the text search screen that search keywords should generally be in English."
- **Rev.17**: Upon re-checking against the implementation, corrected places where the body text had been written ahead of the actual implementation: noted that the dashboard (§4.1) has no feature to show the last scan time or run history; noted that the Scan screen's (§4.3) "Full scan" checkbox is never checked automatically, even on the first scan; noted that the Backup screen (§4.6) has no feature to persistently show the last result; noted that the Settings screen (§4.7) only form-edits the "DB storage folder," with "validate" and "save" being a single button and no red-outline display for an invalid item; and updated the exit-code-2 display content in §6 to match (GUI Wrapper Design Document Rev.16).
- **Rev.18**: In response to the request "please make it work out of the box even on an English-language Windows install," updated §3 to reflect the addition of a display-language switch (`--lang {en,ja}`, default `en`) to the GUI. Reflected that the launch batch files are now three: `run_imgdb_gui.bat` (default = English), `run_imgdb_gui_en.bat`, and `run_imgdb_gui_ja.bat` (GUI Wrapper Design Document Rev.17). **This manual is itself the English version: the screenshots (§4) show the English UI (`--lang en`, the default). The Japanese-language screenshots are collected in the separate [Japanese version](./ImageDB_GUI_Manual.md) of this manual.**
- **Rev.19**: Updated §4.4 for the change (GUI Wrapper Design Document Rev.18) made in response to the feedback "please revisit the search tabs other than Text. Image search should let me specify the file by drag-and-drop or a file picker. I have no idea how to use Similar/Duplicates search or what to expect. Doesn't the Metadata search detail panel show a summary of the feature data?" Replaced the Image tab's description with one based on drag-and-drop / the "Browse..." button, added the content of the new always-shown explanatory notes on the Similar, Duplicates, and Metadata tabs, and documented that the Duplicates tab performs a nearest-neighbor search around one arbitrary row each run rather than an exhaustive sweep of every duplicate cluster in the database. Also documented the detail panel's new File ID and perceptual-hash (pHash) display and the "Find similar images" button. The screenshots in this section (06-08) still show the pre-change appearance and have not been updated.
- **Rev.20**: Updated §4.4 for the change (GUI Wrapper Design Document Rev.19) made in response to further feedback on Rev.19's Duplicates tab and detail panel: "how do I specify the starting file for duplicate search? What is the 'nearest neighbor' distance a measure of, and on what scale (I can't tell if a single digit is right or if I need something like 10)?" and "the pHash in the detail panel has too many digits to be usable without a way to copy it." Documented the Duplicates tab's new "Starting file (file_id, optional)" field, which now lets you point the search at a specific file instead of an arbitrary database row, and the always-shown guidance on the pHash distance threshold (0-64) scale (0-2 = essentially identical, 3-6 = near-duplicate — the default range, 7-12 = quite loose, 13+ = matches broadly even unrelated images). Also documented the detail panel's new "Find duplicates of this image" button and the "Copy" buttons next to the File ID and pHash values. The screenshots in this section (06-08) still show the pre-change appearance and have not been updated.
- **Rev.21**: Updated §4.4 for the change (GUI Wrapper Design Document Rev.20) made in response to four further points of feedback: "I assumed duplicate search would take the pHash value itself, but it doesn't — if there's nowhere to use a pHash, no need to show it in the detail panel," "Metadata search is still unclear on how to specify a starting point or narrow results," "pressing Enter should run the search in every tab," and "do the file_id fields on the Similar/Duplicates tabs need increment/decrement spinners?" Documented that the pHash display and its Copy button were removed from the detail panel (duplicate search takes a file_id, and there was no way anywhere in the app to actually use a raw pHash value), that the Metadata tab now has five optional filter fields (file name, camera, taken on/after, taken on/before, drive) after an always-shown note stating it has no "starting file" concept, that Enter now runs the search in every tab, and that the Similar/Duplicates tabs' file_id fields no longer show the browser's default spinner (the Duplicates tab's pHash-threshold field keeps its spinner, since stepping through its 0-64 range is meaningful). The screenshots in this section (06-08) still show the pre-change appearance and have not been updated.
- **Rev.22**: With Detailed Design Rev.25 completing the CLI-core (imgdb package) implementation of Phase5, updated the cross-reference revision numbers at the top and the reason given for excluding Phase5 content (this manual still covers only already-implemented GUI (imgdb_gui) behavior, and since the GUI side's profile-management/sharing UI itself remains unimplemented, the conclusion that it is out of scope here is unchanged). No change to the body (§4 onward).
- **Rev.23**: With the profile-management/sharing UI described in GUI Wrapper Design Document §12 now implemented, added a new §4.9 "Profile Management and Shared Profiles" covering the profile bar, the add-profile wizard, screen gating by read-only/collaborative mode, global-ID migration, joining a shared destination, and publish/sync, with real screenshots. Added one-line mentions of the new cards/buttons to §4.5 (Maintenance), §4.6 (Backup), and §4.7 (Settings). Updated the cross-reference revision numbers at the top and removed the Phase5 exclusion reason (GUI side not yet implemented).
- **Rev.24**: In response to requests to "also show the file's full path in search results" and to "let metadata search filter by the image's width/height and file size" (GUI Wrapper Design Document Rev.27), updated §4.4. Documented the new "full path" display in the search-result detail panel (showing "unavailable" when the drive/folder is not connected) and the matching hover tooltip on each thumbnail in the results list. Added width, height, and file-size filter fields to the Metadata tab. These were first implemented as two plain number fields per dimension (at-least/at-most only via field position, and only able to express the inside of a range), but further feedback — "I can enter a dot count but can't choose at-least/at-most, since it's unclear which of the two boxes means which" and "I also want to specify the outside of a range (e.g. at most 72 or at least 144)" — led to replacing them, within this same revision, with a compact layout where "at least"/"at most" is an explicit dropdown choice and a second condition can be added via "and"/"or".
- **Rev.25**: In response to a request to "bring the documentation up to date with the code," comprehensively retook the §4 screenshots to match the current implementation (01-04, 06-12, plus a newly added capture of the Metadata tab's filter condition builder at the end of §4.4). This clears a long-standing, explicitly acknowledged backlog: Rev.19-21 each noted "the screenshots in this section (06-08) still show the pre-change appearance and have not been updated," so several rounds of Similar/Duplicates/Metadata-tab explanatory-note additions, the File ID/full-path display, and the profile bar had never been reflected in the images. §4.9's screenshots 13-17 were already captured when added and are out of scope here. While retaking the shots, found and fixed a display bug in the detail panel: when the "full path" value was long, the label column (e.g. "Full path") would collapse to one character per line because the table had no wrap control and the label column got squeezed by the long, unbreakable value string. 05_scan_running alone remains unupdated (as of Rev.10), since the progress bar's brief in-progress state could not be reproduced reliably.
- **Rev.26**: Investigated a request to "let the GUI point the scan destination and the search-target DB at a chosen location, and switch without restarting," and found the underlying capability (editing the DB storage folder directly on the Settings screen; registering and switching between multiple DBs without restart via profiles) was already implemented. Made two usability improvements anyway. (1) Added a "Browse" button to the "Register existing config.yaml" tab of the Add-profile wizard, so the path can be picked from a file dialog instead of typed by hand. (2) Added a note on the Settings screen making explicit that "Save and validate" rewrites the currently active profile's own config.yaml in place, and added a "Save as a new profile" button that registers a different folder as a separate profile without touching the current one. Updated §4.7 and §4.9. The CLI Manual was not changed, since `--config` already covers specifying this at startup.
- **Rev.27**: In response to a request to "use the already-built image feature DB to generate a Japanese caption for a selected image" (Basic Design §22, Phase6; GUI Wrapper Design Rev.28), updated §4.4. Added a caption display area and "Generate caption"/"Regenerate" buttons to the search-result detail panel, describing how a Vision-Language Model (VLM, default `Qwen/Qwen3-VL-8B-Instruct`) reads the image and generates a Japanese caption. Added a "Caption contains" filter field to the Metadata tab. The caption field added in this revision is not yet reflected in screenshot 08 (captured in Rev.25; it still shows the pre-change look).
- **Rev.28**: In response to a request that "the VLM model file isn't always used, so let me download/delete it on demand" (Basic Design §22.7; GUI Wrapper Design Rev.29), added new §4.7.2 describing the settings screen's "Downloading / Removing the Captioning Model (VLM)" card. Updated the cross-referenced revision numbers at the top.
- **Rev.29**: In response to a request to "let me pick from several VLMs well-suited to pairing with CLIP and download one, showing its storage and VRAM requirements at selection time" (GUI Wrapper Design Rev.30), updated §4.7.2. The settings card changed from supporting only download/delete of a single fixed model to a dropdown that picks from a list of candidates that includes ones well-suited to pairing with CLIP, showing the selected model's estimated disk usage, estimated VRAM usage (by quantization), and vision-encoder type at selection time; added a "Use this model" button to switch the model in use.
- **Rev.30**: Re-checked this manual against the implementation in response to a request (GUI Wrapper Design Rev.31) to bring the documentation up to date with the code and re-check consistency across documents, including any remaining references to outdated specs. In §4.4, removed the claim that the caption display shows a generation time — the implementation shows only the text and the model name used. Added the missing exit-code-7 row to the error table in §6, and fixed the description of "Migrate storage location" failure/abort display to match the actual implementation (the table's generic toast, not a dedicated dialog; a separate "cancellation request sent" notification on abort).
