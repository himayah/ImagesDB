# 外付けHDD画像管理・類似検索システム 基本設計書(Rev.5)

[English version](./ImageDB_BasicDesign_EN.md)

サムネイルキャッシュ + 特徴量DBによる類似画像検索システムの基本設計書。実機検証(ウォーキングスケルトン)の結果に基づく。過去の検討経緯・各決定の背景は巻末の「変更履歴」を参照。

---

## 1. 要件

1. 外付けHDD切断後も、サムネイル一覧から画像を探せること
2. 画像の特徴量をDB化し、見た目・内容が似ている画像を検索できる(意味的類似検索)こと
3. 画像は継続的に追加され、将来**総数1000万枚超**・**複数の外付けHDD**にまたがる規模まで成長する
4. サムネイルと特徴量は外付けSSD側のDBに保存し、元画像(フルサイズ)はHDD側に残す(切断後も閲覧・検索可能にするため)

## 2. 前提環境(実機調査済み)

| 項目 | 内容 |
|---|---|
| OS | Windows 11 Pro 64bit (10.0.26300) |
| GPU | NVIDIA RTX4080、VRAM 16,376MiB、CUDA認識済み(torch経由でCUDA12.1系動作確認) |
| RAM | 32GB(8GB×4) |
| Python | 3.12.0 / pip 26.2.1 |
| 導入済み | torch 2.5.1+cu121、torchvision 0.20.1+cu121、open_clip_torch、faiss-cpu 1.16.0、imagehash、blake3、numpy、pillow |
| ディスク | C:ドライブ空き約85GB(パッケージ導入後時点)。外付けHDD/SSDはいずれもUSB3.0接続 |

**設計上の制約**: DB・ベクトルインデックス・モデルキャッシュは全て外付けSSD側に置く。HuggingFace Hub / torchのモデルキャッシュ先(デフォルトC:ドライブ)は環境変数(`HF_HOME`, `TORCH_HOME`)でSSD側に変更する。

**GPUが必須なコマンド**: GPU(CUDA)を実際に使うのは`scan`と`search text/image/similar`(CLIP推論を伴うもの)のみ。`drives`/`maintenance`/`backup`/`index status`/`search dup`/`search meta`/`status`はCLIPを使わないため、GPU非搭載機でも動作する(モデルロード直前の遅延チェック方式。詳細設計書8.1章・9章)。

## 3. 採用ツール・ライブラリ(フィージビリティ確認済み)

| 役割 | ツール | 判定・備考 |
|---|---|---|
| 画像デコード | Pillow(CPU) | torchvisionのGPU nvJPEGデコードはv0.29で非推奨化・Windows動作未確証のため不採用。ボトルネックはHDD I/Oであり影響は小さい |
| 近似重複検出 | imagehash(pHash/dHash) | 純Python実装、問題なし。10,000,000件規模でのHamming距離総当たり検索も実機で約34msと確認済み(18章) |
| ファイル同一性ハッシュ | **BLAKE3(確定)** | 実機でWindows導入・ハッシュ計算まで動作確認済み。content_hashアルゴリズムとして確定 |
| 特徴量抽出 | open_clip_torch(ViT-B-32, laion2b_s34b_b79k) | 実機でGPU推論まで動作確認済み(steady-state 2,300〜2,480枚/秒、18章)。torch/torchvisionのCUDA版が別途必要。このモデルのテキストトークナイザは英語中心のBPEであり、日本語等の非対応言語のテキスト検索は意味を持たないバイト断片に分割されるため精度が大きく落ちる(既知の制約、詳細設計書8.1章) |
| ベクトル検索(ANN) | **faiss-cpu(確定)** | faiss-gpuはWindows非対応のため不採用。HNSWメモリ・速度を実機で実測済み(13章・18章)。GPUはCLIP推論専用に使う |
| ANN代替候補 | usearch | Windows wheel有、軽量な代替として保留。既定はfaiss-cpu |
| メタデータ/サムネイルDB | 標準sqlite3(BLOB列) | 標準ライブラリで追加導入不要 |
| ベクトル検索補助 | sqlite-vec(不採用) | 開発者が「総当たりのみ、ANN未対応」と明言。1000万枚規模には不向きのため不採用、faiss-cpuに一本化 |
| EXIF読み取り | Pillow.ExifTags(基本)+pyexiv2(高度) | 基本はPillowで十分、XMP/IPTCが必要な場合のみpyexiv2追加 |

## 4. システム構成(パイプライン)

ボトルネックはHDD I/O(実効60〜120MB/s)である。GPU推論(CLIP ViT-B/32)は実機実測でsteady-state 2,300〜2,480枚/秒(18章)に達し、I/Oと並行させれば全体時間にほぼ影響しない。シングルパス(1ファイル1回読込で全処理完了)を維持するため、producer-consumer型の多段パイプラインを採用する。

```mermaid
flowchart LR
    SC["Scanner/Diff"] -->|"Q1: path+stat"| RD["Reader<br/>(1 thread, HDD逐次読込)"]
    RD -->|"Q2: raw bytes<br/>maxsize=50"| FW["FeatureWorker ×N<br/>decode→thumbnail→pHash→EXIF→CLIP前処理"]
    FW -->|"Q3: maxsize=256"| EW["EmbeddingWorker<br/>(1, GPU, バッチ推論)"]
    EW -->|"Q4: maxsize=1000"| WR["Writer<br/>(1, SQLite + faiss + WAL)"]
```

- **Reader**: HDDアクセスは単一スレッドで逐次実行(並行ランダムアクセスはHDDスループットを劣化させるため)。ファイルを読むのはここのみ(シングルパスの要)
- **FeatureWorker**: デコード〜CLIP前処理まで1回のデコード結果に対して実施。まずThreadPoolExecutor、CPU律速時はProcessPoolExecutorに切替可能
- **EmbeddingWorker**: open_clipモデルを起動時に1回ロードし、バッチ(128件 or 200ms待ちの早い方)でGPU推論。初回呼び出しはコールドスタートで遅い(実測約150ms/batch)ため、起動時に数バッチのウォームアップを行う(18章の実測より判明)。モデルロード直前に`device: "cuda"`設定でGPUが利用できない場合はその場でエラーにする(遅延チェック方式。詳細設計書8.1章・9章)
- **Writer**: SQLite・faissへの書込を一元化する単一スレッド(競合・所有権の単純化)。処理件数の進捗カウンタ(scan_sessions)もここで更新する

全キューにmaxsizeを設定しバックプレッシャーでメモリ膨張を防止する。

## 5. モジュール構成(案)

```text
pyproject.toml         # [project.scripts] imgdb = "imgdb.cli:main"(詳細設計書10.0章)
imgdb/
├─ config.py          # config.yaml読込、HF_HOME/TORCH_HOME設定(import順序に注意)
├─ cli.py             # argparseサブコマンド
├─ i18n.py            # 表示メッセージの英語/日本語切替(--lang、既定en。詳細設計書10.1章)
├─ db/
│   ├─ metadata.py    # drives/files/scan_sessions/vector_index_state CRUD
│   ├─ thumbnails.py  # thumbnails.db CRUD(別ファイル)
│   ├─ schema_metadata.sql    # metadata.dbのDDL
│   └─ schema_thumbnails.sql  # thumbnails.dbのDDL(metadata.dbとはファイル単位で分離)
├─ scan/
│   ├─ walker.py      # 走査、volume_guid解決(ドライブレター変動対策)
│   ├─ diff.py        # size/mtime差分判定、content_hash再確認
│   └─ session.py     # scan_sessions進捗・再開
├─ pipeline/
│   └─ queues.py / reader.py / features.py / embedding.py / writer.py
├─ vectorindex/
│   ├─ flat_backend.py    # Phase1: faiss.IndexFlatIP(厳密検索、〜100万件)
│   ├─ hnsw_backend.py    # Phase3: faiss.IndexHNSWFlat(100万〜500万件)
│   ├─ ivfpq_backend.py   # Phase4: faiss.IndexIVFPQ(500万件〜)
│   └─ wal.py             # vectors.wal 追記/再生/truncate(全バックエンド共通)
├─ search/
│   └─ query.py / vector_search.py / meta_search.py / phash_search.py
├─ ops/                # ドライブ識別・保守・バックアップ(詳細設計書8.7章)
│   ├─ volume.py       # ctypesによるvolume_guid解決(追加パッケージ・管理者権限不要、実機検証済み)
│   ├─ maintenance.py  # review_missing / confirm_delete / delete_drive(対話プロンプト無し、dry-run既定)
│   ├─ backup.py       # run_backup(SQLite VACUUM INTOによるオンラインバックアップ)
│   ├─ lock.py         # OSレベルの排他ロックによる多重起動防止(詳細設計書8.7章)
│   ├─ relocate.py     # ssd_root移行(詳細設計書8.7章)
│   └─ licenses.py     # 使用パッケージの名前・版数・ライセンス種別を列挙(詳細設計書8.7章)
└─ ui/
    └─ html_export.py  # 検索結果サムネ一覧をHTML出力
```

> 16章の段階的デリバリー計画により、ベクトルインデックスは最初からHNSWではなくFlat→HNSW→IVF-PQの3段階構成とした(詳細は13章)。

## 6. DBスキーマ

メタデータDB(metadata.db)とサムネイルDB(thumbnails.db)を別ファイルに分離(BLOBアクセスとメタデータ更新のI/O競合回避、バックアップ単位の分離)。両DBとも `PRAGMA journal_mode=WAL;` を必須とする。

```mermaid
erDiagram
    DRIVES ||--o{ FILES : "drive_id"
    DRIVES ||--o{ SCAN_SESSIONS : "drive_id"
    FILES ||--o{ FILES : "canonical_file_id(自己参照)"
    FILES ||--o| THUMBNAILS : "content_hash(別DBファイル、論理参照)"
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
    volume_guid     TEXT NOT NULL,           -- \\?\Volume{GUID}\ (ドライブレター非依存の恒久識別子)
    subpath         TEXT NOT NULL DEFAULT '', -- ''=ドライブ全体、それ以外はルートからの相対パス
    volume_serial   TEXT,
    label           TEXT,
    capacity_bytes  INTEGER,
    first_seen_at   TEXT NOT NULL,
    last_seen_at    TEXT,
    notes           TEXT,
    UNIQUE(volume_guid, subpath)            -- 同一ボリューム上の複数フォルダ登録を許容
);

CREATE TABLE files (
    file_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id        INTEGER NOT NULL REFERENCES drives(drive_id),
    rel_path        TEXT NOT NULL,
    file_name       TEXT NOT NULL,
    ext             TEXT,
    size_bytes      INTEGER NOT NULL,
    mtime_utc       TEXT NOT NULL,
    content_hash    TEXT NOT NULL,          -- BLAKE3(確定。Windows動作確認済み、3章参照)
    canonical_file_id INTEGER REFERENCES files(file_id),  -- NULL=自分がcanonical(詳細設計書5章)
    phash           TEXT,                   -- canonical行のみ値を持つ
    width           INTEGER,
    height          INTEGER,
    exif_taken_at   TEXT,
    exif_camera     TEXT,
    exif_json       TEXT,
    status          TEXT NOT NULL DEFAULT 'active',  -- active/missing/deleted
    missing_since   TEXT,                   -- active復帰時はNULLに戻す(詳細設計書4章)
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
-- missing_sinceは大半の行がNULLのため部分インデックス化
CREATE INDEX idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;
CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');
-- files_fts は external-content 方式のため、files側の変更を反映する
-- トリガーが必須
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
    files_total   INTEGER,           -- 進捗率計算用の対象ファイル総数
    files_seen    INTEGER DEFAULT 0,
    files_added   INTEGER DEFAULT 0,
    files_updated INTEGER DEFAULT 0,
    files_skipped INTEGER DEFAULT 0,
    last_rel_path TEXT,
    error_message TEXT
);

CREATE TABLE vector_index_state (
    index_name             TEXT PRIMARY KEY,
    index_type             TEXT NOT NULL,  -- flat/hnsw/ivf_pq(13章)
    vector_count           INTEGER NOT NULL DEFAULT 0,
    dim                    INTEGER NOT NULL,
    last_synced_vector_id  INTEGER NOT NULL DEFAULT 0,
    index_file_path        TEXT NOT NULL,
    updated_at             TEXT NOT NULL
);

-- thumbnails.db
-- キーはfile_idではなくcontent_hashとする: file_idはmetadata.dbへのINSERT後にしか
-- 発行されないため、file_id発行前にサムネイルを書き込む必要がある書込み順序(6章)
-- ではfile_idをキーにできない
CREATE TABLE thumbnails (
    content_hash TEXT PRIMARY KEY,
    format       TEXT NOT NULL DEFAULT 'jpeg',
    long_edge    INTEGER NOT NULL DEFAULT 256,
    data         BLOB NOT NULL
);
```

> thumbnails.dbはBLOBの差し替え(re-embedding時の再生成等)が発生し得るため、定期的に `PRAGMA incremental_vacuum` またはVACUUMでファイル肥大化を抑える(auto_vacuum=INCREMENTALを初期化時に設定)。duplicate行(canonical_file_idが非NULLの行)のサムネイルは、自分自身のcontent_hashで引けばよい(canonicalの解決は不要)。

**faiss ⇔ SQLiteの対応付け**: `faiss.IndexIDMap2` でラップし、`add_with_ids(vector, canonical_file_id)` でSQLiteのcanonical行のfile_id(=canonical_file_id)をそのままfaissのベクトルIDとする(別マッピング表不要)。重複行は独自のベクトルを持たない(詳細設計書5章)。`remove_ids` も可能なため再埋め込み・論理削除に対応できる。

生ベクトルはfaiss側のみが保持し、SQLiteには重複保存しない。クラッシュ耐性のため `index/vectors.wal` に `(canonical_file_id, float32[dim])` を逐次追記し、スナップショット作成時に `vector_index_state.last_synced_vector_id` を更新してWALを切り詰める。書込み順序(thumbnails.db→metadata.db→faiss+WAL)の詳細は詳細設計書6章を参照。

## 7. ディレクトリ構成(外付けSSD上)

```text
E:\ImageDB\
├─ config\config.yaml
├─ db\
│   ├─ metadata.db (+ -wal/-shm)
│   └─ thumbnails.db (+ -wal/-shm)
├─ index\
│   ├─ main.<type>.faiss       現行スナップショット(type: flat/hnsw/ivf_pq)
│   ├─ main.<type>.faiss.bak   直前世代(ロールバック用)
│   └─ vectors.wal             未反映ベクトルの追記ログ
├─ models\
│   ├─ huggingface\            HF_HOME
│   └─ torch\                  TORCH_HOME
├─ logs\
└─ tmp\
```

> HF_HOME/TORCH_HOMEは torch/open_clipをimportする前 に設定する必要があるため、imgdb/config.py冒頭(他モジュールimportより前)で処理する。Windows環境ではHuggingFace Hubのキャッシュがシンボリックリンク未対応のため劣化モード(コピー保存)になる場合がある(18章)。バックアップ対象・頻度は14章を参照。

## 8. 処理フロー

### 8.1 初回フルスキャン

1. scan_sessions(scan_type='full', status='running')を作成
2. ドライブ直下を再帰走査し、全ファイルを新規としてパイプラインへ投入
3. Writerが一定件数/時間ごとにコミット、同時にfaiss.add_with_ids+WAL追記
4. チェックポイント(8.3)、完了後scan_sessionsをcompletedに更新

### 8.2 増分スキャン(2回目以降)

```mermaid
flowchart TD
    A["ファイルを検出"] --> B{"既存レコードと<br/>size/mtimeが一致?"}
    B -- Yes --> C["HDD読込なしでスキップ<br/>(files_skipped++)"]
    B -- No --> D{"既存レコードが<br/>存在する?"}
    D -- No --> E["新規ファイルとして<br/>フル処理"]
    D -- Yes --> F["読込してcontent_hash再計算"]
    F --> G{"content_hashが<br/>一致?"}
    G -- Yes --> H["mtimeのみ更新<br/>(再計算スキップ)"]
    G -- No --> I["実体変更としてフル再処理"]
```

今回検出されなかった既存アクティブファイルはstatus='missing'へ一括更新(即時削除はしない)。vector_index_state.vector_countを確認し、13章の閾値(100万件/500万件)に接近していたらスキャン完了時に移行作業の推奨メッセージを表示する。

### 8.3 チェックポイントと再開性

- 一定間隔(件数・時間、10章のvector_index.checkpoint)でfaissインデックスをアトミック置換(write→os.replace)で保存し、WALを切り詰める。インデックスが大きくなるほど1回のチェックポイントの書込み量(索引全体の再シリアライズ)も大きくなるため、間隔は固定件数ではなく現在のベクトル数に比例させ、累積の書込みI/O量をインデックス規模に対して線形に抑える(詳細設計書8.1章)
- 起動時は最新スナップショット読込後、vectors.walの未反映分のみ再生して復旧(HDD再読込・CLIP再推論は不要)
- キュー内で処理中だった(未コミットの)ファイルは次回差分スキャンで自然に「新規」として再検出され再処理される(ロスはキュー滞留分のみ)
- 1ファイル単位の例外(破損JPEG等)はスキップしてログ記録、パイプライン全体は継続
- 上記の再開性はプロセス単体のクラッシュ耐性であり、別プロセスが同時に同じSSD(`ssd_root`)へ書込みを行うケースは別途の保護が必要になる。SQLite側(metadata.db/thumbnails.db)はWALモードの排他制御で保護されるが、faissインデックス・`vectors.wal`は単純なファイルI/Oであり複数プロセスからの同時書込みに対する保護を持たない。`scan`・`index migrate`・`maintenance confirm-delete`・`drives delete`・`config relocate-ssd`はOSレベルの排他ロックで多重起動を防止する(詳細設計書8.7章)。このロックはプロセスが強制終了されてもOSが自動的に解放するため、手動でのロック解除やゴミファイルの後始末は不要

## 9. 検索機能の設計

- **ベクトル検索**: クエリ画像/テキストをCLIPでembedding化→インデックス(Flat/HNSW/IVF-PQ、13章)で目的件数より大きめに取得→file_id群にSQLiteでメタデータpost-filterを適用し、スコア順を保ったまま上位N件に絞る
- **近似重複検出**: pHashのHamming距離総当たり。実機実測で1000万件規模でも約34msと確認済み(18章)であり、BK-tree等の追加索引化は不要と判断する
- **メタデータ検索**: ファイル名/パスはFTS5、日付・カメラ・ドライブ等はSQL

### CLI最小構成(例)

```text
imgdb drives register --path E:\Photos2020 --label "HDD-01"
imgdb drives list
imgdb drives rename --drive-id 1 --label "新しい表示名"
imgdb drives delete --drive-id 1 --yes
imgdb scan --drive HDD-01          # 初回=full、以後=incrementalを自動判定
imgdb search text "beach" --top-k 30 --after 2018-01-01   # 既定モデルは英語キーワードを前提
imgdb search image .\query.jpg --top-k 30
imgdb search similar --file-id 12345 --top-k 20
imgdb search dup --phash-threshold 6
imgdb search text "beach" --format json             # GUIラッパー等が構造化結果を取得する場合
imgdb export --query-id <id> --out .\result.html   # サムネ一覧HTML出力
imgdb maintenance review-missing                   # 読み取り専用、一覧表示のみ
imgdb maintenance confirm-delete --all-reviewed --yes  # --yes無しはdry-run
imgdb backup run --dest F:\ImageDB_Backup --tier 1
imgdb index status / migrate --to hnsw|ivf_pq
imgdb config relocate-ssd --dest <path>              # ssd_rootの安全な移行
imgdb status
imgdb config validate                               # config.yamlの検証のみ(詳細設計書10.1章)
```

**閲覧UI**: CLI単体のMVPでは常駐サーバは置かず、検索結果をサムネイル付き単一HTMLファイルとして出力しブラウザで閲覧する方式とする。`export`自体は非対話的なCLIコマンドだが、生成されたHTMLをブラウザで開く行為は人間が行うものであり、CLI一貫性の対象外とする(詳細設計書10章)。より統合的な閲覧・操作体験が必要な場合は[GUIラッパー](./ImageDB_GUI_Design.md)を参照(FastAPI+pywebviewで同じCLIをラップする設計。実装済み)。

## 10. 設定管理

固定構成値はconfig.yaml(SSD上)、実行時に変化する状態(進捗・同期位置)はSQLite側(scan_sessions, vector_index_state)に分離する。

```yaml
paths: { ssd_root: "E:\\ImageDB" }
model:
  clip: { name: "ViT-B-32", pretrained: "laion2b_s34b_b79k", device: "cuda",  # "cpu"も可(低速)
          batch_size: 128, max_wait_ms: 200, warmup_batches: 3 }
thumbnail: { long_edge: 256, format: "jpeg", quality: 85 }   # formatは"jpeg"固定(GUI側の配信形式と一致させる)
hashing: { content_hash_algo: "blake3", phash_hash_size: 8 }
vector_index:
  backend: "faiss"
  thresholds: { flat_max_vectors: 1000000, hnsw_max_vectors: 5000000 }  # 13章で実測に基づき確定
  migrate_chunk_size: 100000  # 移行時のピークメモリを抑えるチャンクサイズ(詳細設計書8.5章)
  hnsw: { M: 32, ef_construction: 200, ef_search: 64 }
  ivf_pq: { nlist: 4096, m: 64, nbits: 8 }
  checkpoint: { every_n_vectors: 5000, every_seconds: 300, growth_ratio: 0.02 }  # growth_ratioは8.3章参照
lifecycle:
  missing_retention_days: 90  # missing->deletedへの保持期間(詳細設計書7章)
backup:
  dest: "F:\\ImageDB_Backup"  # ssd_rootと異なるドライブを指定(14章・詳細設計書8.7章)
pipeline:
  reader_threads: 1
  feature_backend: "thread"   # CPU律速時は "process" へ
  feature_workers: 6
  queue_sizes: { raw_bytes: 50, feature: 256, embedding: 1000 }
```

ドライブレターは再接続ごとに変わり得るため、正式識別子はvolume_guidとし、起動時に接続中ドライブを走査して一致するものを自動解決する(`resolve_drive_root(volume_guid, subpath) -> Path`)。**登録済みドライブ/フォルダの一覧はconfig.yamlではなくmetadata.dbの`drives`テーブル側で管理する**(`imgdb drives register`/`list`/`rename`/`delete`、6章・詳細設計書参照)。config.yamlは実行環境ごとの固定構成値のみを持つ。

## 11. 規模・容量の見積もり

| 項目 | 見積もり |
|---|---|
| 現状データ量 | 約1.6TB(2TB HDD使用率80%) |
| 推定枚数(平均1MB想定) | 約160万枚 |
| 1000万枚規模: embedding生データ | 約20GB(faiss側で保持) |
| 1000万枚規模: HNSWインデックス(メモリ) | 約24.6GB(実機実測2,460バイト/件 × 1000万件。13章で詳述) |
| 1000万枚規模: サムネイルDB(BLOB) | 約100〜200GB |
| 1000万枚規模: 元画像データ総量 | 約10TB(複数HDDに分散、平均1MB想定) |

> RAM32GBに対しHNSW想定メモリ24.6GB(1000万枚時)は76%を占め、Pythonプロセス・パイプラインバッファ・CLIPモデル・OSの余地がほぼ無くなる。この実測結果を踏まえ、HNSWの運用上限を500万枚に設定し、それ以降はIVF-PQへ移行する方針を13章で確定した。

## 12. DB構築時間の見積もり

ボトルネックはHDD I/O(実効60〜120MB/s)。GPU推論は実機実測でも2,300〜2,480枚/秒とI/Oよりはるかに高速であり(18章)、並行処理のため全体時間にほぼ乗らない。

| シナリオ | 所要時間 |
|---|---|
| 現状(1.6TB、初回フルビルド) | 約3.7〜7.4時間(中間値 約5時間) |
| 1000万枚規模(累計、複数HDD分散) | 累計約23〜46時間相当(ドライブ追加ごとに数時間ずつ分散) |
| 2回目以降の増分スキャン | 新規追加分のみ、通常数分〜数十分 |

## 13. ベクトルインデックス運用方針(3段階構成)

**実測結果**: faiss-cpuでHNSW(M=32, dim=512)インデックスを実機で構築し、プロセスのメモリ使用量(RSS)を計測した。1,000,000件を逐次追加した結果、ベクトルあたり約2,460バイト(生ベクトル2,048バイト+グラフ構造オーバーヘッド約412バイト相当)で線形に増加することを確認した。ベクトル追加速度は約13,850件/秒、検索速度は0.10ms/クエリ(100万件規模)であり、いずれもHDD読込速度(60〜120MB/s、画像換算で数十〜百数十枚/秒)を大きく上回るため、ベクトルインデックス自体がパイプラインのボトルネックになることはない。

この実測値を1000万件に外挿すると約24.6GBとなり、RAM32GBの76%を占める。OS・Pythonプロセス・パイプラインバッファ・CLIPモデル・SQLiteキャッシュの余地がほぼ無くなるため、HNSWは500万件程度までの運用とし、それ以降はIVF-PQへ移行する(下記)。

### 確定方針(3段階構成)

```mermaid
flowchart LR
    F["Flat<br/>〜100万件<br/>厳密検索"] -->|"flat_max_vectors<br/>=1,000,000"| H["HNSW<br/>100万〜500万件<br/>推定メモリ~12.3GB"]
    H -->|"hnsw_max_vectors<br/>=5,000,000"| I["IVF-PQ<br/>500万件〜<br/>量化圧縮"]
```

- **Flat(〜100万件)**: faiss.IndexFlatIP(厳密な総当たり検索)。100万件規模でも数GB・数ms〜数十msで十分高速なため、複雑なANN構造を導入せず最初はこれで十分
- **HNSW(100万〜500万件)**: 500万件時点の推定メモリは約12.3GB(RAM32GBの約38%)に収め、安全マージンを確保する
- **IVF-PQ(500万件〜)**: メモリを1/10〜1/30に圧縮できる量化索引へ移行し、1000万件超でも現実的なメモリで運用する

config.yamlのvector_index.thresholds(flat_max_vectors=1,000,000, hnsw_max_vectors=5,000,000)として設定値を持ち、増分スキャン完了時にvector_index_state.vector_countと比較して閾値接近を警告する。閾値を超えて追加しようとした場合は移行(imgdb index migrate)を促し、未移行のまま追加をcontinueするかはユーザー判断とする(自動ブロックはしない。理由: 個人利用システムで処理を止めてしまうと不便なため、警告止まりとする)。

> 移行処理自体がこの章で確保したメモリ余裕を食い潰さないよう、`vector_index.migrate_chunk_size`(10章)でチャンク単位に処理する設計とした(詳細設計書8.5章)。

## 14. バックアップ・DR方針

**リスク**: 本システムの価値(サムネイル・特徴量・インデックス)は外付けSSD1台に集約される。SSD故障時、①元HDDが全て手元に残っていれば23〜46時間相当の再構築が可能だが、②元HDD自体を既に手放している場合は当該画像への検索・閲覧手段を完全に失う。後者は特に重大なため、バックアップ方針を本基本設計の確定事項として定める。

### 確定方針: 2段階バックアップ

- **Tier1(必須)**: metadata.db + index/(faissスナップショット+WAL)を週1回、別ドライブまたはクラウドストレージへコピーする。1000万件規模でもサイズは数十GB程度に収まり、再構築コストが最も高い部分(全ドライブ再読込+GPU推論+ハッシュ計算)を保護できる
- **Tier2(任意)**: thumbnails.db(100〜200GB)。元HDDが手元にあればデコード+リサイズのみ(GPU不要)で再生成可能なため必須ではないが、容量に余裕があれば合わせてバックアップする

バックアップ先(NAS/クラウド/別ドライブのどれにするか)と自動化スクリプトの実装は詳細設計で確定するが、「バックアップを取る」こと自体と上記の優先順位は基本設計で確定事項とする。

> **実行手段(確定)**: `imgdb backup run --dest <path> --tier 1|2|all`としてCLIサブコマンド化した(詳細設計書8.7章・10章)。内部的にはSQLiteの`VACUUM INTO`(排他ロック不要のオンラインバックアップ機構)でmetadata.db/thumbnails.dbを安全にコピーする。対話的な確認は行わないため、Windowsタスクスケジューラから`imgdb backup run --dest F:\ImageDB_Backup --tier 1`を週1回実行するだけで運用できる。
>
> 上記はSSD故障に備えた「別の場所へのコピー」(バックアップ)だが、これとは別に「`ssd_root`そのものを別のドライブへ恒久的に移す」(引っ越し)需要もある(例: 試運転はPC内蔵ドライブ等で始め、後からSSDを調達した場合)。`imgdb config relocate-ssd --dest <path>`として別コマンド化し、コピー完了・整合性検証後にのみ`config.yaml`を新しい場所へアトミックに切り替える(詳細設計書8.7章)。backup runのような日常運用コマンドではなく、生涯で数回程度しか使わない想定のため、差分コピーや再開可能性は持たせず「中断したら最初からやり直し」という単純な設計にとどめている。

## 15. 受け入れ基準(検索品質)

個人用途のシステムであり、精度評価用の正解データセットを別途作成するコストは正当化しづらいため、軽量な目視評価による受け入れテストを採用する。

- 利用者が「似ている」と感じる画像ペアを20〜30組選定する
- 一方をクエリにして類似画像検索(imgdb search similar)を実行する
- もう一方のペア画像が検索結果の上位20件以内に入るかを目視確認する
- 合格基準(初期MVPの目安): 20〜30組中、概ね8割以上が上位20件以内に入ること

この受け入れテストの結果が基準に満たない場合、CLIPモデルをViT-B/32からViT-L/14に切り替える(19章の残課題「CLIPモデル変更時の全件re-embedding手順」と連動)。

## 16. 段階的デリバリー計画

1000万枚規模の複雑性(複数ドライブ管理・ANN・WAL復旧等)を最初から全て実装するのはリスクが高いため、現状データ(約160万枚・単一ドライブ)でまず価値(CLIP類似検索が実用的か)を検証してから、スケール対応を段階的に積む計画とする。

```mermaid
flowchart TD
    P1["Phase1: MVP<br/>単一ドライブ、Flatインデックス、CLI<br/>160万枚で受け入れテスト実施"] -->|"受け入れテスト合格"| P2
    P2["Phase2: スケールアウト<br/>複数ドライブ管理、WAL再開性、<br/>FTS5検索、HTML出力"] -->|"複数ドライブ運用開始"| P3
    P3["Phase3: HNSW導入<br/>vector_countがflat_max_vectorsに接近"] -->|"継続成長"| P4
    P4["Phase4: IVF-PQ移行・運用強化<br/>vector_countがhnsw_max_vectorsに接近、<br/>バックアップ自動化"]
```

Phase1(imgdbパッケージ・imgdb_gui)は実装済みで試運転可能な段階にある(17章)。Phase2以降は未着手。

## 17. 実装工数の見積もり(WBS)

AIアシスト(Claude Code)を前提とした粗い見積もり。単位は人日。

```mermaid
gantt
    dateFormat YYYY-MM-DD
    axisFormat %m/%d
    title Phase1-4 実装スケジュール(目安、着手日は例)
    section Phase1(MVP)
    config/db基盤          :p1a, 2026-01-05, 2d
    scan/walker+diff        :p1b, after p1a, 2d
    pipeline(reader〜writer):p1c, after p1b, 4d
    search(Flat)+CLI+html   :p1d, after p1c, 3d
    結合・受け入れテスト     :p1e, after p1d, 3d
    section Phase2(スケールアウト)
    複数ドライブ+WAL再開性   :p2a, after p1e, 5d
    FTS5+結合テスト          :p2b, after p2a, 2d
    section Phase3(HNSW)
    HNSW切替+閾値監視        :p3a, after p2b, 3d
    section Phase4(IVF-PQ)
    IVF-PQ移行+バックアップ化:p4a, after p3a, 5d
```

| フェーズ | 作業項目 | 見積り |
|---|---|---|
| Phase1 | config/db基盤(schema+CRUD) | 2日 |
| Phase1 | scan/walker + diff(差分検知) | 2日 |
| Phase1 | pipeline(reader/feature/embedding/writer) | 4日 |
| Phase1 | search(Flat+メタデータ)+ CLI + html export | 3日 |
| Phase1 | 結合テスト・15章の受け入れテスト実施 | 3日 |
| **Phase1 小計** | | **約14日** |
| Phase2 | 複数ドライブ管理 + WAL再開性 | 5日 |
| Phase2 | FTS5メタデータ検索 + 結合テスト | 2日 |
| **Phase2 小計** | | **約7日** |
| Phase3 | HNSW切替 + 閾値監視 | 3日 |
| Phase4 | IVF-PQ移行 + バックアップ自動化 | 5日 |
| **合計(目安)** | | **約29日(約6週間相当)** |

## 18. 実機検証結果(ウォーキングスケルトン)

torch 2.5.1+cu121 / torchvision 0.20.1+cu121 / open_clip_torch / faiss-cpu 1.16.0 / imagehash / blake3 を実機にインストールし、1枚のテスト画像でdecode→thumbnail→phash→exif→CLIP embedding(GPU)→SQLite書込→faiss追加/検索までをEnd-to-Endで実行し、成功を確認した。

### インストール手順のリスク

open_clip_torch等を素のpip installで追加する過程で、依存解決によりtorch/torchvisionが**無警告でCPU専用ビルドに差し替えられる事象を実機で再現した**(torchvisionがcu121→0.29.2+cpuへ、torchが2.5.1+cu121→2.15.0+cpuへ変化)。これはGPU推論が意図せず無効化されるにもかかわらずエラーも警告も表示されない重大な罠であり、実装手順書に以下を必須項目として明記する。

- torch/torchvisionは常にCUDA版のバージョンを明示し、pip constraints file(`scripts/constraints.txt`として作成済み)で固定する
- 以後のパッケージインストールは必ず `pip install -c constraints.txt ...` を付けて実行する
- 環境構築後は `python -c "import torch; print(torch.__version__, torch.cuda.is_available())"` で都度確認する(セットアップスクリプトに組み込む)

### 実測値のまとめ

| 項目 | 実測値 |
|---|---|
| CLIP ViT-B/32 GPU推論(steady-state) | 2,300〜2,480枚/秒(batch 32〜256、RTX4080) |
| CLIP推論コールドスタート | 初回呼び出しのみ約150ms/batch(以降は上記速度に収束)。起動時ウォームアップが必要 |
| faiss-cpu HNSW メモリ(M=32, dim=512) | 約2,460バイト/件(100万件実測、線形外挿で10,000,000件=24.6GB) |
| faiss-cpu HNSW 追加速度 | 約13,850件/秒(100万件規模) |
| faiss-cpu HNSW 検索速度 | 0.10ms/クエリ(100万件規模、k=10) |
| pHash Hamming距離 総当たり | 約34ms(10,000,000件規模、numpyベクトル化実装) |
| 追加パッケージのディスク容量 | 約4.4GB(torch本体が大半、C:ドライブ空き85GBに対し問題なし) |
| CLIPモデルキャッシュ(ViT-B/32 laion2b) | 約578MB(SSDへのリダイレクトが必要、7章参照) |

> Windows特有の注記: HuggingFace Hubのキャッシュはデフォルトでシンボリックリンクを使うが、開発者モード未有効/管理者権限なしのWindowsではシンボリックリンクが使えず、劣化モード(ファイルをコピー保存)になる。ディスク使用量が想定より増える可能性があるため運用メモとして残す。

## 19. 残課題

**解消済み**(詳細設計フェーズで確定):

- 別ドライブ・別パスで同一content_hashを持つ真の重複ファイルの扱い方針 → canonical行モデルとして確定(詳細設計書5章)
- metadata.dbとthumbnails.db分離時の2ファイル間トランザクション整合性方針 → 書込み順序の固定+起動時整合性チェックとして確定(詳細設計書6章)
- status='missing'から完全削除への運用ルール(保持期間・手動確認フロー) → 90日保持+明示的な`confirm-delete`実行として確定(詳細設計書7章)
- フルサイズ画像を開く際、対象HDD未接続時のガイダンスUX → GUIが接続確認を先に行い、未接続時は対象ドライブ名を示す明確なエラーを表示する(`imgdb_gui/server.py`の`/api/files/{file_id}/open`で実装済み)

**実装中に決めればよいもの(未解消)**

- faiss remove_ids+再追加の繰り返しによるHNSWグラフ品質劣化の実測・対策(Phase1はFlatのみ運用のためHNSW導入時に要検証)
- CLIPモデル変更時(ViT-B/32→ViT-L/14等、15章の受け入れテスト不合格時)の全件re-embedding手順

**後回しでよいもの(バックログ)**

- SMR方式HDD混在時の実効速度実測とパイプラインパラメータチューニング(実際のHDD接続後に実施)
- usearch採用に切り替える場合の移行コスト・性能比較(faiss-cpuで要件を満たせているため優先度低)
- 動画等、画像以外メディアへの対応要否

## 20. 次のステップ

本基本設計書の内容に基づき、詳細設計([ImageDB_DetailedDesign.md](./ImageDB_DetailedDesign.md))でDDL最終化・モジュールインターフェース定義を行い、Phase1の実装は完了している。残るは実データでの受け入れテスト(15章)。

## 変更履歴

本章は各リビジョンで何が・なぜ変わったかの記録であり、最新の仕様は1章以降の本文を参照すること。

- **Rev.1**: 初版。1000万枚規模の複雑性(複数ドライブ管理・ANN・WAL復旧等)を最初から全て実装する前提で書かれ、ベクトル検索のメモリ見積もりは「5000万枚前後で移行」としていた。
- **Rev.2**: ベテランPM視点での第三者レビューを受け、(a)ベクトル検索方式のメモリ見積もりと移行方針の内部矛盾、(b)SSD故障時のバックアップ方針の欠落、(c)ライブラリ構成の実機結合動作が未検証、(d)実装工数・段階的デリバリー計画の欠落、(e)検索品質の受け入れ基準の欠落、の5点を指摘された。実機でのウォーキングスケルトン検証(18章)を行い、(a)はHNSWメモリ実測(約2,460バイト/件)によりRev.1の「5000万枚で移行」が実測と矛盾することを確認してHNSW上限を500万枚に訂正(13章)、(b)は2段階バックアップ方針を新設(14章)、(c)はtorch/torchvisionが無警告でCPU版に差し替わる罠を発見して対策を明記、(d)はWBS(17章)を追加、(e)は目視評価による受け入れ基準(15章)を追加して、全指摘を解消した。また、1000万枚規模を最初から一括実装する計画をMVPからの段階的デリバリー(16章)に改めた。
- **Rev.3**: 詳細設計(Rev.17時点)で確定・実装された内容に合わせて本文を更新した。`drives`テーブルのフォルダ単位登録(subpath)・`drives rename`/`delete`、チェックポイント間隔の`growth_ratio`、`ops/lock.py`・`ops/relocate.py`の追加、既定CLIPモデルが日本語テキスト検索に適さない既知の制約、フルサイズ画像を開く際のHDD未接続ガイダンス実装済みであることを反映した。あわせて、本文に残っていた各リビジョンの経緯説明(Context章、DDL・設定例のRev.X注記等)を本章(変更履歴)へ集約し、本文は現行仕様のみの記述に整理した。他ドキュメントとの相互参照の版数も更新した。
- **Rev.4**: 実装との再照合により、5章のモジュール構成(案)を実装に合わせて修正した: `db/schema.sql`(単一ファイル)を実際の`schema_metadata.sql`/`schema_thumbnails.sql`(2ファイル分離)に訂正し、記載が漏れていた`ops/licenses.py`(`imgdb licenses`、詳細設計書8.7章)を追加した。
- **Rev.5**: 「英語版Windows環境でもそのまま使えるようにしてほしい」という要望を受け、表示メッセージの英語/日本語切替(`imgdb/i18n.py`、`--lang`オプション、既定`en`)を追加したことを5章のモジュール構成に反映した(詳細設計書Rev.21)。
