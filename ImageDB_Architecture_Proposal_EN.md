# External HDD Image Management & Similarity Search System — Architecture Proposal / Scale Estimates

[Japanese version](./ImageDB_Architecture_Proposal.md)

A feasibility study for a similarity image search mechanism built on a thumbnail cache plus a feature-vector DB.

---

## 1. Background and Purpose

This studies a mechanism for making it easier to work with the large number of image files stored on an external HDD. There are two requirements:

- Images must remain findable from a thumbnail list even after the HDD is disconnected
- Image features must be turned into a DB so that images that look or feel similar can be searched for

The current target data is a 2TB HDD (about 80% full, roughly 1.6TB of real data), with image sizes mixed between about 100KB and 3MB. Images will keep being added going forward, so the design must account for eventual growth to **more than 10 million images in total**.

## 2. Basic Architecture

The processing pipeline consists of the following five elements:

- **Scanner**: Walks the HDD and records the relative path, content hash, size, modification time, and EXIF info
- **Thumbnail generation**: Generates a reduced-size image (roughly 256px on the long edge) and stores it on the SSD side
- **Feature extraction**: Extracts pHash (for near-duplicate detection) and a CLIP embedding (for semantic similarity search)
- **DB**: Stores metadata, thumbnails, and features in a DB on the external SSD (nothing is written back to the original HDD)
- **Search/browse UI**: Provides a thumbnail list and similarity search via a CLI or a local web app

The key design point is the separation where **thumbnails and features are stored on the PC/SSD side, while only the original full-size images remain on the HDD side**. This means thumbnail browsing and similarity search keep working after the HDD is disconnected, and the HDD only needs to be reconnected when a full-size image is actually needed.

```mermaid
flowchart LR
    subgraph HDD["External HDD (can be disconnected)"]
        IMG[Original images<br/>full size]
    end
    subgraph SSD["External SSD (always accessible)"]
        THUMB[Thumbnails]
        FEAT[Feature DB<br/>pHash / CLIP embedding]
        META[Metadata DB]
    end
    IMG -- "Read once during scan" --> SCAN[Scanner]
    SCAN --> THUMB
    SCAN --> FEAT
    SCAN --> META
    UI[Search/browse UI] --> THUMB
    UI --> FEAT
    UI --> META
    UI -. "Only when full size is needed" .-> IMG
```

### Operating Flow

```mermaid
flowchart LR
    A["① Connect HDD"] --> B["② Differential scan<br/>(detects only new/changed files)"]
    B --> C["③ Generate thumbnails and<br/>extract features for new files only"]
    C --> D["④ Browse/search via the local DB<br/>even after the HDD is disconnected"]
    D -. "When full size is needed" .-> E["⑤ Reconnect the HDD and<br/>locate the original file"]
```

## 3. Technology Stack (Initial Proposal)

| Role | Tool | Rationale |
|---|---|---|
| Language/foundation | Python | Makes it easy to combine the various libraries |
| JPEG decoding | torchvision.io.decode_jpeg(device="cuda") (nvJPEG) | Uses the RTX 4080's hardware decoder, faster than CPU decoding |
| Thumbnail generation | Resize the decoded tensor on the GPU, then save with Pillow | Avoids decoding the image twice |
| Near-duplicate detection | imagehash (pHash/dHash) | Lightweight, fine on CPU |
| Features for similarity search | open_clip (ViT-B-32, or ViT-L-14 if accuracy matters more) | GPU batch inference, enables semantic similarity search |
| Vector storage/search | SQLite + NumPy cosine similarity (at small scale) | Simple to set up |
| Pipeline control | Producer-consumer (I/O thread + GPU batch inference) | Runs HDD reads and GPU computation concurrently |

> This structure assumes a "single pass": once an image is read from the HDD, it is decoded, turned into a thumbnail, and has its features extracted all in one go in memory. If scanning, thumbnail generation, and feature extraction were done as separate passes, the same file would have to be read from the slow HDD multiple times, doubling the processing time.

## 4. Comparison Against Existing OSS

Before building a foundation from scratch, existing OSS projects that meet similar requirements were compared.

| Tool | Characteristics | Fit to requirements |
|---|---|---|
| rclip | A Python CLI. Local photo search by text/image via CLIP embeddings. Caches embeddings in SQLite, with thumbnails cached separately | High. Already implements almost exactly the structure considered here (CLIP + SQLite + local cache). However, similarity search is brute-force and not suited to large-scale data |
| immich | A self-hosted web app (Docker). Fully equipped with CLIP similarity search, face recognition, and duplicate detection. Its External Libraries feature can reference folders on the HDD while keeping thumbnails in its own DB | High, but heavyweight. Requires Docker + Postgres (pgvector) and assumes a server running at all times |
| digiKam | A long-established photo management tool. Can browse albums on removable media offline, complete with thumbnails and metadata. Duplicate detection is pHash-based | Strong native support for disconnected operation, but has no CLIP-style semantic search |
| Hydrus Network | A media management tool strong on tag management. After import, it keeps a thumbnail DB separate from the original files and keeps working after the source is disconnected. Has pHash-based duplicate detection | Strong for post-disconnection operation, but has no CLIP-style search |

**Conclusion**: If the image count stays in the tens of thousands to around 1 million, adopting rclip (with minor customization) offers the best effort-to-benefit ratio. However, **if more than 10 million images are anticipated, switching to a custom pipeline is recommended**, given the limits of brute-force search and the need to handle incremental growth (details in the next chapter).

## 5. Design Revisions for Scaling Up (10M+ Images)

### 5.1 Vector Search Method

Brute-force cosine similarity becomes heavy to full-scan per query once the data reaches a scale of 10 million images (roughly 20GB at 512-dimensional float32), and it was not designed with incremental growth in mind. Switching to an ANN (approximate nearest neighbor) index via **FAISS** is recommended.

```mermaid
flowchart LR
    F["Flat<br/>(exact search)"] -->|data grows| H["HNSW<br/>(incremental add, no retraining)"]
    H -->|data grows| I["IVF-PQ<br/>(quantized, memory-efficient)"]
```

- **HNSW** (faiss or usearch): Can be added to directly without retraining, suiting incremental growth. Memory is estimated at roughly 25–35GB for 10 million records at 512 dimensions
- **IVF-PQ** (quantized): Can compress memory to 1/10–1/30, but the quantizer needs to be pretrained up front and retrained once the data grows substantially. A strong candidate once 50 million+ images are anticipated

Recommendation: Run on HNSW for the time being, and migrate to IVF-PQ once memory becomes tight (around the 50-million-image mark) — a realistic two-stage approach. Search itself is plenty fast on CPU (milliseconds to tens of milliseconds); the GPU continues to be used only for CLIP inference.

### 5.2 Metadata DB

SQLite handles around 10 million rows without issue. WAL mode is mandatory, and indexes should be set on content_hash, (drive_id, rel_path), and mtime. The embeddings themselves live in FAISS, metadata lives in SQLite, and the two are linked by file_id.

### 5.3 Thumbnail Storage Method

At a scale of 10 million images, storing thumbnails as individual files in a folder causes filesystem performance degradation from having too many files concentrated in one directory, and makes backups difficult. Storing them as **BLOBs in a dedicated SQLite file for thumbnails** is recommended. At 10–20KB per 256px JPEG, 10 million images comes to roughly 100–200GB, which is realistic in terms of SSD capacity.

### 5.4 Multi-Drive Management

10 million images will not fit on a single 2TB HDD (a simple calculation at an assumed average of 1MB gives 10TB, i.e. 5 drives), so the design needs to assume spanning multiple external drives from the start. A `drives` table records the volume GUID/serial number, label, and first-registration date, and the `files` table references the original file by `drive_id` + relative path.

### 5.5 Incremental Ingestion Pipeline

```mermaid
flowchart TD
    A["Connect a new drive"] --> B["Hash-based differential scan<br/>(existing files are not reprocessed)"]
    B --> C["New files only:<br/>decode → generate thumbnail → extract CLIP embedding"]
    C --> D["add to FAISS / append to SQLite"]
    D --> E{"Grown by a certain<br/>number (e.g. 5M)?"}
    E -- Yes --> F["Batch rebuild/optimize<br/>the FAISS index"]
    E -- No --> G["Wait, continue at next scan"]
```

## 6. Scale and Capacity Estimates

The estimated image count depends on the assumed average file size (for the current 1.6TB case):

| Assumed average size | Estimated count (at 1.6TB) |
|---|---|
| 500KB (mostly web images/screenshots) | ~3.2 million |
| 1MB (photos plus a mix of other files) | ~1.6 million |
| 2MB (mostly smartphone photos) | ~800,000 |

Resource estimates at a grown scale of 10 million images:

| Item | Estimate |
|---|---|
| Raw embedding data (512-dim float32) | ~20GB |
| HNSW index (memory) | ~25–35GB |
| Thumbnail DB (SSD, BLOB storage) | ~100–200GB |
| Total original image data (assuming 1MB average) | ~10TB (spread across multiple HDDs) |

## 7. DB Build Time Estimate

The processing bottleneck is **the read speed of the external HDD**, not the GPU computation (CLIP inference). The effective throughput of a USB 3.0-connected external HDD with a mix of medium-sized files is empirically around 60–120MB/s.

| Scenario | Assumptions | Time required |
|---|---|---|
| Current data (1.6TB, initial full build) | Effective 60–120MB/s; GPU side runs CLIP ViT-B/32 at 600–1200 images/sec (runs concurrently with I/O so it doesn't add to the total time) | ~3.7–7.4 hours (midpoint ~5 hours) |
| 10-million-image scale (cumulative, spread across multiple HDDs) | ~10TB total data, same throughput assumed. Since ingestion happens incrementally from multiple drives, this is not a single continuous run | ~23–46 hours cumulative (spread a few hours at a time, each time a drive is added) |
| Subsequent incremental scans | Only new files are processed, via hash comparison | Only the newly added portion; typically minutes to tens of minutes |

> Inexpensive SMR (shingled magnetic recording) HDDs can see much lower effective speed. Measuring the read speed on a few GB of the target HDD before the real run improves the accuracy of these estimates.

## 8. Open Questions and Next Steps

- Confirm the amount of RAM in the PC (directly affects HNSW index memory usage)
- Measure the target HDD's effective read speed up front (to tell SMR from CMR)
- Initial choice of vector search method: HNSW (easier to operate) vs. IVF-PQ (memory-efficient)
- Choice of CLIP model: ViT-B/32 (fast) vs. ViT-L/14 (more accurate, somewhat heavier)
- Form of the search UI: prioritize a CLI or a local web app
- Approval to begin implementation

> **Note**: Following on-device investigation and PM review after this document was written, some conclusions — such as the vector search method and CLIP model choice — have since been updated based on measured values in [ImageDB_BasicDesign_EN.md](./ImageDB_BasicDesign_EN.md). Refer to that document for the current, finalized policy.
