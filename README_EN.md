# imgdb — External HDD Image Management & Similarity Search System

[日本語版](./README.md)

This is the design repository for a system that lets you **browse images from a thumbnail list even after the external HDD holding them has been disconnected**, and **run semantic similarity search over images using CLIP embeddings**, for the large number of image files stored on external HDDs.

> [!IMPORTANT]
> **Based on the design documents, Phase 1 implementation (the `imgdb` package and `imgdb_gui`) is complete and ready for a trial run.**
> The design documents, specifications, and implementation code below were **written by [Claude Code](https://claude.com/claude-code) (an AI)**, following requirements interviews and technical verification (including on-device library checks and benchmark measurements). Design decisions such as the architecture, DB schema, module interfaces, and CLI specification have been reviewed and approved by a human, but it is noted here that the documents and code themselves were authored by AI.

## Overview

| Requirement | Approach |
|---|---|
| Images must remain searchable after the HDD is disconnected | Thumbnails, features, and metadata are stored in a DB on the external SSD; only the original full-size images remain on the HDD |
| Must be able to search for images that look or feel similar | Semantic similarity search over CLIP (open_clip, ViT-B/32) embeddings via FAISS |
| Must scale to 10M+ images and multiple drives in the future | The vector index is staged across Flat → HNSW → IVF-PQ, migrating as the data grows |

## Documentation

The design was tightened in stages — "architecture proposal → basic design → detailed design" — with third-party review from both a PM and an engineering perspective at each stage, updated based on on-device verification (measured GPU inference speed, memory usage, and library compatibility).

| Document | Contents |
|---|---|
| [ImageDB_Architecture_Proposal_EN.md](./ImageDB_Architecture_Proposal_EN.md) | The initial architecture proposal. Requirements breakdown, basic architecture, comparison against existing OSS (rclip/immich/digiKam/Hydrus), revisions for scaling up, and estimates of scale and DB build time |
| [ImageDB_BasicDesign_EN.md](./ImageDB_BasicDesign_EN.md) (Rev.14) | Basic design document. On-device GPU/CUDA and library verification results, DB schema, pipeline structure, vector index operating policy (3-stage structure), backup policy, acceptance criteria, phased delivery plan, effort estimates, multi-profile management and multi-person sharing (§21, implemented). Change log at the end |
| [ImageDB_DetailedDesign_EN.md](./ImageDB_DetailedDesign_EN.md) (Rev.31) | Detailed design document. Finalized DDL, state transitions, duplicate file handling, per-module interface definitions, finalized CLI specification (config search order, behavior when GPU is unavailable, progress display, JSON output schema, `config validate`, duplicate-launch prevention, safe DB storage migration (`config relocate-ssd`), re-run safety of `backup run`, per-folder scan targets, `drives rename`/`delete`, global-ID migration, publishing to / checking out from a shared destination), test plan, Phase 1 implementation order. Change log at the end |
| [ImageDB_CLI_Manual_EN.md](./ImageDB_CLI_Manual_EN.md) (Rev.20) | CLI user manual. Prerequisite hardware, setup procedure, pre-launch configuration, operating procedures (including the DB storage migration procedure and multi-profile management / multi-person sharing), error handling, impact on the environment (assuming Phase 1 and Phase 5's CLI core implementation are complete). Change log at the end |
| [ImageDB_GUI_Design_EN.md](./ImageDB_GUI_Design_EN.md) (Rev.31) | GUI wrapper design document. FastAPI + pywebview architecture, screen layout, integration with the CLI (subprocess + JSON output + direct DB reads, child-process termination tied to the parent via a Job Object), error display, settings screen (including the DB storage migration wizard), multi-profile management and multi-person sharing (chapter 12, implemented). Change log at the end |
| [ImageDB_GUI_Manual_EN.md](./ImageDB_GUI_Manual_EN.md) (Rev.30) | GUI user manual. Walks through the operating procedure screen by screen, with real screenshots. Change log at the end |

All of these include Mermaid diagrams (ER diagrams, state transition diagrams, pipeline diagrams, Gantt charts, etc.), which render as diagrams as-is on GitHub or in any Mermaid-capable Markdown viewer. Each document also has a Japanese original at the same filename without the `_EN` suffix (e.g. [ImageDB_BasicDesign.md](./ImageDB_BasicDesign.md)); see [README.md](./README.md) for that index.

## Key Design Points

- **Disconnection tolerance**: Thumbnails, features, and the index are stored in SQLite (metadata.db / thumbnails.db) and a FAISS index on the external SSD, so browsing and search keep working even while the original-image HDD is unplugged
- **Semantic similarity search**: CLIP (ViT-B/32) embeddings searched via FAISS as vectors. Near-duplicate detection also uses brute-force pHash comparison (measured at roughly 34ms even at a scale of 10 million records)
- **Scalable vector index**: A 3-stage structure — Flat (up to ~1M records) → HNSW (up to ~5M) → IVF-PQ (5M+) — migrating as data volume grows (thresholds fixed based on measured on-device memory usage)
- **Multi-drive management**: Since Windows drive letters change on every reconnect, drives are identified permanently by volume GUID (via ctypes; no extra package and no admin rights required)
- **Consistent CLI**: No interactive confirmation prompts are ever used. By separating "listing commands" from "execution commands with an explicit flag," interactive-shell use and unattended execution (e.g. from Task Scheduler) behave identically
- **Crash tolerance**: Regardless of when a process ends — `Ctrl+C`, a forced termination from Task Manager, a crash, or a power loss — no half-finished state is left behind; the next run safely resumes only the unprocessed portion (checkpoints + WAL, with an OS-level exclusive lock preventing duplicate launches; since the OS releases the lock automatically, there is never any manual cleanup)
- **Phased delivery**: Rather than building all of the complexity needed for large scale (multi-drive support, an ANN index, etc.) from day one, the plan starts with an MVP (Phase 1) that validates CLIP similarity search against the current data (roughly 1.6M images, a single drive)
- **English/Japanese display switch**: Both the CLI and the GUI can switch their display language with `--lang {en,ja}` (default `en`). English is the default so it works out of the box on an English-language Windows environment; the GUI chooses its language via its launch batch file (`run_imgdb_gui_en.bat` / `run_imgdb_gui_ja.bat`)

## Assumed Technology Stack

| Role | Tool |
|---|---|
| Language | Python 3.12 |
| Image decoding / thumbnails | Pillow |
| Near-duplicate detection | imagehash (pHash) |
| File-identity hash | BLAKE3 |
| Feature extraction | open_clip_torch (ViT-B-32, laion2b_s34b_b79k) + torch/torchvision (CUDA) |
| Vector search | faiss-cpu (Flat → HNSW → IVF-PQ) |
| Metadata/thumbnail DB | SQLite (standard library) |
| GPU | NVIDIA GPU (CLIP inference only; search itself is plenty fast on CPU) |

All of these were selected only after on-device installation and verification on Windows (see Basic Design Document, chapter 18, for the verification results).

## Project Status

- [x] Drafted the architecture proposal and compared it against existing OSS
- [x] Basic design (architecture, DB schema, and scale estimates finalized; addressed PM review)
- [x] Detailed design (module interfaces and CLI specification finalized; addressed engineering review)
- [x] Wrote the CLI user manual (setup procedure, operating procedure, error handling; specification gaps found while writing it have been folded back into the detailed design document)
- [x] Designed the GUI wrapper app (FastAPI + pywebview architecture; CLI extensions discovered during design have been folded back into the detailed design document)
- [x] **Phase 1 implementation** — config/DB foundation, scan, pipeline, vector index/embedding integration, search/CLI, GUI wrapper (`imgdb_gui`). Integration testing has gone as far as unit tests plus on-device end-to-end verification; acceptance testing against the ~1.6M real images (Basic Design Document, chapter 15) has not yet been performed
- [ ] Phase 2 and beyond (multi-drive support, HNSW/IVF-PQ migration, backup operations)
- [x] Phase 5 (multi-profile management / multi-person sharing) design — finalized in the corresponding chapters of the Basic Design, Detailed Design, and GUI Wrapper Design documents (addressed a third-party PM-perspective review)
- [x] Phase 5 implementation (CLI core) — global-ID migration (`maintenance migrate-ids`), `share checkout`/`share publish`, readonly/collaborative modes, all implemented in the `imgdb` package (CLI Manual §5.11). All tests pass, including 23 new ones
- [x] Phase 5 implementation (GUI wrapper) — profile management and the sharing UI (GUI Wrapper Design, chapter 12) implemented in `imgdb_gui` (GUI Manual §4.9)
- [x] Phase 6 (Japanese image captioning via a VLM) — `imgdb describe`, and `imgdb model list/status/download/remove/use` for picking, downloading, and switching between VLM candidates well-suited to pairing with CLIP (Basic Design ch. 22, 22.7), implemented in the `imgdb` package. The GUI wrapper side also implements caption display (§5.4) and the VLM selection UI (§9.3)

A human will run the trial and acceptance testing against real data, and the system will move to production once there are no issues.

## License

This project is released under the [Apache License 2.0](./LICENSE).
