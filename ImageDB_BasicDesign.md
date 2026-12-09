# 外付けHDD画像管理・類似検索システム 基本設計書(Rev.14)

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
│   ├─ metadata.py    # drives/files/scan_sessions/vector_index_state CRUD、グローバルID
│   │                 # 計算(compute_drive_id/compute_file_id)・sync_state・
│   │                 # checkout_baseline_*・caption関連CRUD(21章・22章、Phase5/6)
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
├─ caption/
│   └─ describe.py    # VLMによる画像の日本語説明文生成(22章、Phase6)
├─ ops/                # ドライブ識別・保守・バックアップ・共有(詳細設計書8.7章)
│   ├─ volume.py       # ctypesによるvolume_guid解決(追加パッケージ・管理者権限不要、実機検証済み)
│   ├─ maintenance.py  # review_missing / confirm_delete / delete_drive(対話プロンプト無し、dry-run既定)
│   ├─ backup.py       # run_backup(SQLite VACUUM INTOによるオンラインバックアップ)
│   ├─ lock.py         # OSレベルの排他ロックによる多重起動防止(詳細設計書8.7章)
│   ├─ relocate.py     # ssd_root移行(詳細設計書8.7章)
│   ├─ share.py        # publish_share/checkout_share/check_and_merge(複数人での共有、21章、Phase5)
│   ├─ idmigrate.py    # migrate_ids(ローカル連番IDからグローバルIDへの移行、21.3章、Phase5)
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
    caption_ja           TEXT,  -- VLMが生成した日本語説明文(22章、Phase6)
    caption_model        TEXT,  -- 生成時のmodel.vlm.name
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

-- 日本語の説明文(caption_ja)専用のFTS5テーブル(22章、Phase6)。files_ftsの既定
-- unicode61トークナイザは日本語の分かち書きができないため、CJK向けの
-- trigramトークナイザを使う(MeCab等の追加依存は不要)
CREATE VIRTUAL TABLE files_caption_fts USING fts5(caption_ja,
    content='files', content_rowid='file_id', tokenize='trigram');
-- files_ai/ad/auと同様のトリガーをcaption_ja用にも設ける(詳細設計書3章)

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

-- DB単位の単一行キー値ストア(グローバルID移行済みフラグ等、21.3章)
CREATE TABLE schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- sharing.mode=="collaborative"のチェックアウト/公開状態(1行限り、21.4章)
CREATE TABLE sync_state (
    shared_dest  TEXT,
    base_seq     INTEGER NOT NULL DEFAULT 0,
    publisher_id TEXT
);

-- チェックアウト/公開成功時点のfiles/drivesの軽量な基準(21.4章)。1世代のみ保持
CREATE TABLE checkout_baseline_files (
    file_id           INTEGER PRIMARY KEY,
    content_hash      TEXT NOT NULL,
    status            TEXT NOT NULL,
    canonical_file_id INTEGER
);
CREATE TABLE checkout_baseline_drives (
    drive_id    INTEGER PRIMARY KEY,
    volume_guid TEXT NOT NULL,
    subpath     TEXT NOT NULL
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
sharing:
  mode: "owner"  # "owner"(既定)・"readonly"・"collaborative"。21章参照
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
    P1 -->|"GUI実運用開始後の要望"| P5["Phase5: マルチプロファイル管理・<br/>複数人での共有(実装済み)"]
    P1 -->|"GUI実運用開始後の要望"| P6["Phase6: VLMによる画像の<br/>日本語説明文生成(実装済み)"]
```

Phase1(imgdbパッケージ・imgdb_gui)は実装済みで試運転可能な段階にある(17章)。Phase2〜4は未着手。Phase5(21章)・Phase6(22章)はCLI本体・GUIラッパーともに実装済み(Phase5の規模の見積もりは21.6章)。Phase2〜4(スケール対応)とは独立した要望であり、スケールが先に進んでいなくても着手できる。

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

本基本設計書の内容に基づき、詳細設計([ImageDB_DetailedDesign.md](./ImageDB_DetailedDesign.md))でDDL最終化・モジュールインターフェース定義を行い、Phase1の実装は完了している。残るは実データでの受け入れテスト(15章)。Phase5(21章)・Phase6(22章)もCLI本体・GUIラッパーともに実装が完了している。

## 21. マルチプロファイル管理と複数人での共有(Phase5。実装済み)

**背景**: 私用/仕事用、仕事用の中でもクライアントごとにDBを切り替えられるようにしたい、またDBの保存先に共有ドライブやクラウドストレージを指定して他の人と共有できるようにしたいという要望を受け、要件とアーキテクチャ方針を確定した。検討の過程で「複数人が交代で更新できるようにしたい(早い者勝ち、セマフォ的な排他)」という要件が追加され、方式を見直した。**本章の方針に基づき、imgdbパッケージ(CLI本体)側の実装は完了している**(詳細設計書8.1/8.2/8.7/9/10.1章、Rev.9参照)。GUIラッパー側のプロファイル管理・共有UI(GUIラッパー設計書12章)も実装が完了している(17章のWBSには含めておらず、見積もりは21.6章。CLI本体・GUI双方の実績は変更履歴Rev.10参照)。

### 21.1 要件の確定

- 私用/仕事用、仕事用の中でもクライアントごとにDBを切り替えられること
- DBの保存先に共有ドライブ(NAS/SMB等)やクラウドストレージ(OneDrive/Google Drive等の同期フォルダ)を指定し、他の人と共有できること
- 共有先に対して、複数人が(同時にではなく)交代で更新できること。更新したい人が早い者勝ちで更新できればよく、オーナーを事前に1人に固定する必要はない

### 21.2 共有方式の確定: 3つのモード

複数人が**同時に**DBへ書込む方式(リアルタイムの共同編集)は対象外のまま変更しない。理由: metadata.db/thumbnails.dbはSQLiteのWALモードで複数プロセスからの読み取りを許容するが、これはOSレベルのファイルロック・mmapによる共有メモリが正しく機能する前提に立っており、ネットワーク共有やクラウド同期フォルダ上では保証されない。加えてfaissインデックス・`vectors.wal`は元々SQLiteと異なり複数プロセスからの同時書込みに対する保護を持たない(詳細設計書8.7章)。

一方で、「複数人が入れ替わり立ち替わり更新できる」という要件には、クラウドストレージそのものを排他ロックの基盤として使う(セマフォを掛ける)方式では応えられない。クラウド同期は結果整合であり、「ロックが空いているかの確認」と「自分がロックを握る」の間に本物のアトミック性(test-and-set)が無いため、2人が同時に確認すると両方が「空いている」と誤認し得る。また、PCがクラッシュした場合にロックを自動解放する仕組みも無い(ローカルの`imgdb.lock`がOSのプロセス終了検知で自動解放されるのとは事情が異なる)。これらの検討を踏まえ、**ロックの奪い合いではなく、公開の直前に衝突を検知し、安全な場合のみ自動マージ・衝突した分だけ除外してやり直す「楽観的並行性制御」**を採用する(21.4章)。確定方針として、共有モードを3種類用意する。

- **`"owner"`(既定)**: 共有を意識しない通常のプロファイル。現行の挙動そのまま、本章の対象外
- **`"readonly"`**: 共有先を読み取り専用で開き、検索・閲覧のみ行う。書込み系操作は拒否する(詳細設計書9章・10.1章・11章)
- **`"collaborative"`(新設)**: 共有先に対して「チェックアウト→ローカルで更新→公開」ができる。複数人がこのモードで同じ共有先を使ってよく、公開は早い者勝ちで、後から公開しようとした人は21.4章の仕組みにより自動マージ、または競合した分だけの除外のいずれかで安全に処理される

既存の「1つのconfig.yaml = 1つの独立したssd_root」という設計(5章・7章・10章)は変更しない。各config.yamlは引き続き自分のPC上のローカルファイルであり、共有先に置かれるのはconfig.yamlではなく**DBのスナップショットと、21.4章で説明する公開履歴のみ**である。これにより、スキャン・推論パイプライン・検索ロジック(5〜10章)は無改修で済む。ただし、複数人での安全なマージを成立させるため、21.3章のID設計の変更が前提になる。

### 21.3 前提となるID設計の変更: グローバルID化

現行のスキーマ(詳細設計書3章)では`files.file_id`・`drives.drive_id`はSQLiteの`INTEGER PRIMARY KEY AUTOINCREMENT`、つまり**挿入した順に振られるローカルな連番**である。これは`"collaborative"`モードの安全なマージを妨げる。2人が別々のPC上で、互いに連絡を取らずに新しいファイルを見つけた場合、両者が独立に「次の空き番号」を振るため、**全く無関係な2つのファイルが同じfile_idを名乗る**事態になり得る。faissのベクトルインデックスのIDも`canonical_file_id`そのものを使っている(`vectorindex/ivfpq_backend.py`)ため、この衝突はメタデータとベクトルインデックスの両方に影響する。

これを解消するため、ID生成の方式を「挿入順の連番」から「**内容から一意に決まるハッシュ値**」へ変更する。

- `drive_id`: `(volume_guid, subpath)`から決定的に計算する(`volume_guid`はハードウェア由来のGUIDで、元から全プロファイル共通の値)
- `file_id`: `(volume_guid, subpath, rel_path)`から決定的に計算する(ファイルの「置かれている場所」の識別子。同一content_hashの重複ファイルは別々の場所にあるため、同一視してはいけないことに注意。重複検出自体は既存どおり`content_hash`で行う)
- いずれも計算結果をfaissが要求する`int64`の範囲に収める(ハッシュの先頭8バイトから符号ビットを0に固定した63bit相当の値を使う)。これにより、2人が独立に見つけた別々のファイル・ドライブは、連絡なしに同じID空間へ書き込んでも衝突しない(ごくわずかな確率を除く、21.5章参照)
- `canonical_file_id`(重複ファイルの代表行)の選定ルールも、「先に見つかった方」という発見順に依存した基準から、「同じcontent_hashを持つ候補の中でfile_id(ハッシュ値)が最小の方」のような、**発見順に依存しない決定的な基準**へ変更する(複数人が独立に発見しても同じ結論になるようにするため)

**既存に蓄積済みのDBの扱い**: この変更のために**再スキャン(全画像の再読込・GPU推論・ハッシュ再計算)は不要**である。サムネイルは元から`content_hash`キーで無関係。CLIP埋め込みベクトルの値そのものは変わらず、IDの付け替えのみで済む(既存の`index migrate`(詳細設計書8.5章)と同様に、全ベクトルを読み出して新しいIDで入れ直す処理を再利用する)。metadata.db側もID列と外部キー参照(`canonical_file_id`、`files.drive_id`等)の付け替えのみで済む。この付け替えを行う1回限りの移行ツール(`imgdb maintenance migrate-ids`)を新設する(詳細設計書8.7章)。**`"collaborative"`モードで使うにはこの移行が前提条件となる**(未移行のDBを`"collaborative"`として使おうとした場合はConfigErrorで拒否する)。`"owner"`・`"readonly"`モードでは移行は必須ではない(マージが起きないため、ローカル連番のままでも問題ない)。

**衝突検出は移行ツール専用ではなく恒常的な仕組みとする**: ソルトを変えて再計算する衝突検出フォールバックは、1回限りの移行ツールだけに実装するのではなく、ID計算そのものに付随する共通処理として実装する(詳細設計書8.2章)。移行済みのDBでは、移行後に新規追加されるファイル・ドライブも同じ決定的ハッシュでIDを計算し続ける必要があるため、通常のスキャン時にも「ローカル内での衝突」を検出する機会が常に生じる。これとは別に「他人が独立に追加した行との衝突」はローカルだけでは分からず、21.4章の公開処理の中で検出する。1回限りの移行だけを想定した対策では、移行後の運用を正しく保護できない。

### 21.4 公開と競合解決: 楽観的並行性制御

`"collaborative"`モードの核心部分。共有先には、DBスナップショット(`db/`・`index/`、既存の公開の仕組みをそのまま使う)に加えて、**公開履歴(`history/`)**を置く。履歴は単一の追記ログではなく、**版番号ごとに1ファイル**(`history/0000001.json`、`history/0000002.json`、…)として保持する。「版番号Nを名乗る」とは「`history/<N>.json`を排他的に新規作成する(既に同名のファイルがあれば失敗する)」という単一のアトミックな操作であり、この操作自体が競合の確定的な判定を兼ねる(詳細設計書8.7章)。

1. **チェックアウト**(`imgdb share checkout --dest <共有先>`、新設): 共有先の現在のスナップショットをローカルへコピーし、その時点の履歴の最大版番号を「自分の土台」として記録する。同時に、現在のローカルDBの内容を軽量な「基準」として保存する(公開直前の差分計算に使う、下記)。これによりローカルのconfig.yamlは`sharing.mode: "collaborative"`になる。以後のスキャン・更新は従来どおり完全にローカルで行う(共有先のファイルを直接書き換えることは一切ない)。
   共有先に履歴がまだ存在しない場合(そのdestへの最初の参加者)も特別扱いはしない。土台を「版番号0」とみなし、下記2の公開手順をそのまま実行して版番号1の確保を試みる。これにより、複数人がほぼ同時に同じ空の共有先へチェックアウトを試みても、実際に版番号1を確保できるのは一方だけになる(「履歴が無いことの確認」と「自分が最初を名乗る」の間にアトミック性が無いという、21.2章でクラウド同期ベースのセマフォ方式を排除した理由と同種のレースが、チェックアウトの入口にだけ残ってしまうことを避ける)
2. **公開**(`imgdb share publish --dest <共有先>`、既存コマンドを拡張): 公開前に、現在のローカルDBと1のチェックアウト時に保存した「基準」を比較して自分の更新差分(`content_hash`単位)を求め、共有先の履歴を確認する
   - 誰も自分より後に公開していなければ、版番号N+1の確保(上記の排他的新規作成)を試みる。成功すれば自分の更新差分をそのままスナップショットへ書き出し、その版番号で公開完了とする
   - 確保に失敗した場合、または確認時点で既に誰かが自分より後に公開していた場合は、相手の差分と自分の差分を比較する
     - **重ならなければ(別々のファイル・別々のドライブの追加等)**: 21.3章のグローバルID化により、IDの振り直しなしに両者の新規行をそのまま合わせられるため、**自動マージ**して新しい版番号で公開を再試行する
     - **重なれば(同じファイルの状態を双方が別々に変えていた等)**: 重なった`content_hash`**だけ**を自分の差分から除外し、残りは引き続き自動マージして公開する(重なった分が自分の差分の全部を占める場合は、公開するものが無いため版番号は確保しない)。除外した分だけを「他の人の更新と競合したため取り込まれませんでした」と利用者に一覧で伝える(安全側に倒す対象を、衝突した箇所だけに絞る。曖昧な自動マージによる気づかれにくいデータ不整合より、個々のファイルの再実行コストを優先するという方針自体は変えない)。除外されたファイルのローカル行は、次回チェックアウト時に共有先の内容(=他の人の更新)で上書きされる
3. 版番号の確保(1・2の排他的新規作成)は、NAS/SMB等の本物の共有ファイルシステムでは確実にアトミックに判定できる。一方、クラウド同期フォルダは結果整合であり、同時作成の両方が一時的に成功したように見える(同期時に競合コピーとして分岐する)余地が残る。この残存リスクに対しては、新規作成に成功したと思える場合でも設定可能な待機時間の後に同じ版番号のファイルをもう一度確認し、自分が書いた内容と異なっていれば(他の人の分岐コピーが存在する)、**各プロファイルに割り当てた発行者ID(チェックアウト時に生成する識別子)の比較のような決定的な基準**(PCの時計には依存しない)でどちらを有効とするか機械的に決める。負けた側は次回の公開操作で「既に自分の公開は無効化されている」と検出し、2の手順をやり直す

### 21.5 既知の限界(対象外とする範囲とリスク)

- **複数ファイルをまたいだ公開の原子性**: `share publish`は1ファイルずつはアトミックに置き換えるが、スナップショットの複数ファイル全体としては一瞬だけ新旧が混在する可能性がある。致命的な破損にはならないが、クラウド同期フォルダはファイル単位で非同期に同期されるため、同期の途中で開くと一時的に新旧データが混在して見える場合がある。運用上の注意(同期完了を確認してから開く)で対応する(コードでは解決しない)
- **ハッシュ衝突はゼロではない**: `file_id`/`drive_id`を63bit相当(符号ビットを0に固定)へ切り詰める都合上、理論上の衝突確率はごくわずかだが存在する(数百万〜1000万件規模で数十万分の1程度の目安)。衝突検出時はソルトを変えて再計算するフォールバックは、移行ツールだけの特別処理ではなく、移行後の通常のファイル追加時(ローカル内の衝突)・公開時(他者との衝突)にも恒常的に適用する仕組みとして実装する(21.3章)
- **競合時は衝突した分だけが破棄される**: 21.4章の見直しにより、「重なれば更新を全部破棄」ではなく「重なった`content_hash`だけを除外し、残りはマージして公開する」方式に改めた。これにより無関係な大量の更新作業が1件の競合で丸ごと無駄になることは避けられるが、除外された個々のファイルについては再度の更新作業(再スキャン等)が必要になる点は変わらない。運用としては、更新する人同士で軽く声をかけ合うことを推奨する(本機構はそれを強制しないための安全網であり、調整自体を代替するものではない)
- **版番号確定の競合は、NAS/SMB等の本物の共有ファイルシステムでは排他的な新規作成によりほぼ確実に排除できるが、クラウド同期フォルダでは結果整合の性質上完全には排除できない**(21.4章3項)。残存するタイブレークは発行者IDに基づく決定的な基準で機械的に行われるため、PCの時計のずれや改ざんの影響を受けない。低頻度利用では実害は小さいと判断する
- **元画像(フルサイズ)そのものの共有は対象外**。共有されるのはサムネイル・メタデータ・ベクトルインデックスのみ
- ネットワーク共有(SMB等)の場合も同じ楽観的並行性制御を適用できる(クラウド同期特有の問題とは独立に、複数マシンからの同時書込みという前提自体がSQLite WAL/faissと相性が悪いため、本章の仕組みはネットワーク共有でも有効)

### 21.6 見積もり(概算)

AIアシスト(Claude Code)前提の粗い見積もり。17章のWBSと同じ単位(人日)。**第三者視点でのレビュー(21.4章・21.5章の見直しを含む)を反映した最終版であり、本章の検討過程で逐次示した中間的な見積もり(約7日・約10日・約17〜20日・約16日等)はいずれもこの表で置き換える。**

| 項目 | 見積り |
|---|---|
| グローバルID化(ID計算方式の変更、移行後も恒常的に働く衝突検出込み)+ 既存DB移行ツール(`maintenance migrate-ids`、faissの再タグ付け含む) | 4日 |
| 公開履歴(版番号ごとのファイル方式)の読み書き・差分計算(チェックアウト時の軽量な基準との比較)・部分マージ/衝突検知ロジック | 4日 |
| `share checkout`新設(公開と同じ経路での版番号確保によりチェックアウト時の競合も解消)+ `share publish`の自動マージ/部分除外フロー + 発行者IDによる決定的タイブレーク | 3日 |
| config.py(`SharingConfig`3値化、キャッシュリダイレクト、公開再確認の待機時間設定)・cli.py(書込み拒否の一元チェック、新しい終了コード) | 1日 |
| GUIラッパー: プロファイル管理(profiles.yaml、切替API、サイドバーUI、3種の追加ウィザード)・読み取り専用/共同編集での画面出し分け・公開結果(成功/部分競合/失敗)の表示 | 3日 |
| 結合テスト(2者の競合・チェックアウト競合シナリオ含む)・ドキュメント更新(本書・詳細設計書・GUIラッパー設計書・取扱説明書) | 2日 |
| **コア実装小計** | **約17日** |
| 試運転での不具合対応バッファ | 5〜8日 |
| **合計(目安)** | **約22〜25日** |

> **バッファの根拠**: Phase1は当初14日(17章)と見積もったが、実装完了後の試運転で23回の改訂(詳細設計書の変更履歴Rev.2〜Rev.21)を要した実績がある。Phase5が扱う楽観的並行性制御・グローバルIDは、Phase1のパイプライン系の不具合よりも検証が本質的に難しい分野(複数マシン・複数DBの絡む整合性の問題)であるため、同様かそれ以上の試運転コストが生じる可能性を見込み、コア実装とは別枠でバッファを確保する。実装着手前の見積もりとしてこの数字自体を精緻化することはせず、**実装後は検証・試運転の期間を十分に確保する**という運用上の対応として扱う。

> **実績(Rev.9)**: 上表のうちCLI本体(1〜4行目、GUIラッパーを除く)の実装が完了した。GUIラッパー(5行目)は本リビジョンの対象外で未着手のまま残っている。コア実装中に本章の方針から変わった点は変更履歴Rev.9を参照。実機の大規模データでの試運転(表中の「試運転バッファ」に相当する期間)は、CLI本体の実装完了後に実施予定。
>
> **実績(Rev.10)**: GUIラッパー(5行目)の実装も完了した。`~/.imgdb/profiles.yaml`・プロファイル切替/追加APIとサイドバーUI・読み取り専用/共同編集での画面出し分け・バックアップ画面の公開/同期カード・メンテナンス画面のグローバルID移行ボタンを実装(GUIラッパー設計書Rev.26、詳細はそちらの変更履歴を参照)。これにより本章(21章)の方針はCLI本体・GUIラッパーの両面で実装済みとなった。

## 22. VLMによる画像の日本語説明文生成(Phase6。実装済み)

**背景**: 構築済みの画像特徴量DB(CLIPベクトル・メタデータ)を利用して、選んだ1枚の画像についてVision-Language Model(VLM)で自然な日本語の説明文を生成し、GUIの詳細パネルで確認・DBへ保存・メタデータ検索の対象にできるようにしたいという要望を受けた。

### 22.1 CLIP検索との関係

CLIPの埋め込みベクトルとVLMのキャプション生成は完全に独立した処理である。CLIPベクトルをVLMの入力として再利用することはできない(CLIPは画像/テキストを同じベクトル空間へ写す対照学習モデルであり、VLMは画像を直接読み込んで自然文を生成する別アーキテクチャのモデルのため)。このため、既存のCLIP検索パイプライン(4〜10章)には一切変更を加えず、新しいモデル種別(VLM)のロード・推論経路を追加するだけで済む。

### 22.2 VLMの選定

Web調査の結果(2026年時点の情報。日本語キャプション生成に特化した直接のベンチマーク比較は限定的で、確度は中程度)に基づき検討した。

- **Qwen2.5-VL / Qwen3-VL(Alibaba、Apache-2.0)**: 多言語instructionモデルで日本語プロンプトにも素直に従う。2B/4B/8B/30B等のサイズ展開があり、`transformers`での統合が最も成熟している(GGUF量子化版も豊富)。
- **Sarashina2-Vision(SB Intuitions、3B/8B/14B)**: 日本語LLM(Sarashina2)をベースに日本語データで追加学習された日本語ネイティブのVLM。より自然で破綻の少ない日本語出力が期待できるが、Qwen系ほどエコシステム・実績は豊富ではない。
- **InternVL3(OpenGVLab、MIT)**: 汎用VLMとしてQwen系と同等クラスだが、日本語特化の実績情報は薄い。

**確定方針**: 既定モデルは汎用性とエコシステムの成熟度から`Qwen/Qwen3-VL-8B-Instruct`とする。モデル名は`config.yaml`の`model.vlm.name`だけで切り替えられる設計とし、日本語の自然さを優先したい場合はSarashina2-Visionへそのまま切り替えて試せるようにする(コード側は特定モデルに強く依存しない、`transformers`の`AutoProcessor`/`AutoModelForImageTextToText`相当のAPIで動かす)。想定GPU VRAMは12〜16GB程度のため、既定で`quantization: "int8"`(`transformers`の`BitsAndBytesConfig`経由)にして8B級モデルを載せる。VRAMがさらに厳しい場合は`model.vlm.name`を`Qwen/Qwen3-VL-4B-Instruct`に変更するだけで小さいモデルへ切替できる。

**Rev.13での拡張(22.7章)**: 「CLIPと相性の良いVLMをいくつか選んでダウンロードできるようにしてほしい」という要望を受け、Qwen3-VL系の軽量/重量バリエーション(2B/4B/8B)に加え、CLIPのビジョンエンコーダを直接採用した代表的なVLMである`llava-hf/llava-1.5-7b-hf`・`llava-hf/llava-v1.6-mistral-7b-hf`(いずれもOpenAI CLIP ViT-L/14-336px)を候補一覧(`VLM_MODEL_PRESETS`)に加えた。LLaVA系はLLMが英語中心のため、`model.vlm.prompt`の日本語指示に対する説明文の精度・流暢さはQwen3-VL系に劣る可能性があるが、「CLIPそのものをビジョンエンコーダに使うVLMを試したい」という需要に応えるため候補に含めた。各候補の推定ディスク使用量・quantization別の推定VRAM使用量は、ダウンロード前にCLI(`model list`)・GUI(設定画面)の双方で提示する。

### 22.3 スコープ: 単発生成のみ(バッチ生成は対象外)

今回の機能は「GUIの詳細パネルで選んだ1枚を都度生成する」ことに限定する。検索結果やDB全体に対して一括で説明文を生成するバッチ処理(スキャン時の常駐ワーカープロセス化等)は、本リビジョンのスコープ外とする。これにより、VLMモデルは呼び出しごとにロードする単純な実装で済む(既存の`search text/image/similar`コマンドと同じ流儀)。将来、一括生成の需要が明確になった場合は、`pipeline/embedding.py`(8.4章)と同様の常駐ワーカー・バッチ推論への拡張を別途検討する。

### 22.4 DB・検索への反映

生成した説明文は`files.caption_ja`(モデル名・生成時刻も合わせて記録)へ保存し、`search meta --caption`で検索できるようにする。日本語の全文検索には、既存の`files_fts`(ファイル名/パス用、既定の`unicode61`トークナイザ)とは別に、SQLite FTS5のビルトイン`trigram`トークナイザを使う専用テーブルを新設する(MeCab等の形態素解析の追加依存は不要)。ただし`trigram`は3文字未満の検索語では常に0件になる仕様のため、1〜2文字の検索語(日本語では珍しくない)はアプリ側でLIKE検索へフォールバックする。

### 22.5 画像の入力元

VLMへの入力は、サムネイル(長辺256px、6章)ではなく元ファイルをそのまま使う(サムネイルの解像度ではVLMが読み取れる情報量が少なく、説明文の精度が落ちるため)。元ファイルの実パス解決は、GUIの「フルサイズを開く」「ダウンロード」と同じロジック(該当ドライブ/フォルダの接続確認)を共通化して使う。ドライブ/フォルダが未接続の場合は、サムネイルへのフォールバックは行わずエラーとする。

### 22.6 詳細設計・実装

詳細はImageDB_DetailedDesign.md 8.1章(VlmConfig・load_vlm_model)・8.2章(caption列・update_caption・resolve_original_file)・8.6章(caption_likeフィルタ)・8.8章(caption/describe.py)・10.1章(describeサブコマンド)・11章(設定スキーマ)を参照。GUIラッパー側はImageDB_GUI_Design.mdを参照。

### 22.7 モデルの選択・オンデマンドダウンロード・削除

VLMモデルの重みファイルは数GB〜十数GBと巨大で、かつ説明文生成機能自体を使わない利用者もいるため、describe実行時に初回自動ダウンロードされる挙動(22.2章)とは別に、CLI(`imgdb model status`/`download`/`remove`)とGUI(設定画面のカード)の両方から、使う時だけ明示的にダウンロードし、不要になったら削除できるようにする。モデルのロード(GPU/VRAM使用)は行わず、`huggingface_hub`のキャッシュ走査・ダウンロード・削除APIのみを使う軽い処理のため、GPU無し環境でも実行できる。

さらに、22.2章で確定したQwen3-VL系に加え、CLIPと相性の良い(CLIP/SigLIP系ビジョンエンコーダを採用した)モデルを含む候補一覧(`VLM_MODEL_PRESETS`)から任意に選んでダウンロード・使用モデルの切替ができるようにする。CLI(`imgdb model list`)・GUI(設定画面のドロップダウン)のいずれも、ダウンロードを始める前に各候補の推定ディスク使用量・推定VRAM使用量(`model.vlm.quantization`別)・ビジョンエンコーダの種類を提示する(ストレージ・VRAMの要件を把握してから選べるようにするため)。使用モデルの切替自体(`imgdb model use`)はconfig.yamlの`model.vlm.name`を書き換えるだけで、モデルのダウンロードは行わない(未ダウンロードのまま切り替えた場合、次回の説明文生成時に自動的にダウンロードされる、22.2章の既存動作をそのまま使う)。

詳細はImageDB_DetailedDesign.md 8.1章(VlmModelPreset・VLM_MODEL_PRESETS・find_vlm_preset・vlm_cache_info・download_vlm_model・remove_vlm_model・set_vlm_model)・10.1章(modelサブコマンド)を参照。

## 変更履歴

本章は各リビジョンで何が・なぜ変わったかの記録であり、最新の仕様は1章以降の本文を参照すること。

- **Rev.1**: 初版。1000万枚規模の複雑性(複数ドライブ管理・ANN・WAL復旧等)を最初から全て実装する前提で書かれ、ベクトル検索のメモリ見積もりは「5000万枚前後で移行」としていた。
- **Rev.2**: ベテランPM視点での第三者レビューを受け、(a)ベクトル検索方式のメモリ見積もりと移行方針の内部矛盾、(b)SSD故障時のバックアップ方針の欠落、(c)ライブラリ構成の実機結合動作が未検証、(d)実装工数・段階的デリバリー計画の欠落、(e)検索品質の受け入れ基準の欠落、の5点を指摘された。実機でのウォーキングスケルトン検証(18章)を行い、(a)はHNSWメモリ実測(約2,460バイト/件)によりRev.1の「5000万枚で移行」が実測と矛盾することを確認してHNSW上限を500万枚に訂正(13章)、(b)は2段階バックアップ方針を新設(14章)、(c)はtorch/torchvisionが無警告でCPU版に差し替わる罠を発見して対策を明記、(d)はWBS(17章)を追加、(e)は目視評価による受け入れ基準(15章)を追加して、全指摘を解消した。また、1000万枚規模を最初から一括実装する計画をMVPからの段階的デリバリー(16章)に改めた。
- **Rev.3**: 詳細設計(Rev.17時点)で確定・実装された内容に合わせて本文を更新した。`drives`テーブルのフォルダ単位登録(subpath)・`drives rename`/`delete`、チェックポイント間隔の`growth_ratio`、`ops/lock.py`・`ops/relocate.py`の追加、既定CLIPモデルが日本語テキスト検索に適さない既知の制約、フルサイズ画像を開く際のHDD未接続ガイダンス実装済みであることを反映した。あわせて、本文に残っていた各リビジョンの経緯説明(Context章、DDL・設定例のRev.X注記等)を本章(変更履歴)へ集約し、本文は現行仕様のみの記述に整理した。他ドキュメントとの相互参照の版数も更新した。
- **Rev.4**: 実装との再照合により、5章のモジュール構成(案)を実装に合わせて修正した: `db/schema.sql`(単一ファイル)を実際の`schema_metadata.sql`/`schema_thumbnails.sql`(2ファイル分離)に訂正し、記載が漏れていた`ops/licenses.py`(`imgdb licenses`、詳細設計書8.7章)を追加した。
- **Rev.5**: 「英語版Windows環境でもそのまま使えるようにしてほしい」という要望を受け、表示メッセージの英語/日本語切替(`imgdb/i18n.py`、`--lang`オプション、既定`en`)を追加したことを5章のモジュール構成に反映した(詳細設計書Rev.21)。
- **Rev.6**: 「私用/仕事用(クライアント別)でDBを切り替えたい。DBの保存先に共有ドライブ/クラウドストレージを指定し、他の人と共有したい」という要望を受け、要件とアーキテクチャ方針を新設の21章として追加した(Phase5として計画。方針確定のみで実装は未着手)。複数人による同時書込みは、SQLite WAL/faissが複数プロセス・複数マシンからの同時書込みを前提にしていないため対象外とし、「1人(オーナー)が書込み、他の人は共有先を読み取り専用で閲覧する」非同期共有方式を採用した。既存の「1 config.yaml = 1 独立したssd_root」という設計は変更せず、共有されるのはconfig.yamlではなくssd_root配下のDBスナップショットのみとした。10章の設定例に`sharing.mode`を追加し、16章の段階的デリバリー計画にPhase5を追加した。詳細はGUIラッパー設計書Rev.21・詳細設計書Rev.22を参照。
- **Rev.7**: Rev.6の「1人(オーナー)固定・他は読み取り専用」という共有方式について、「複数人が交代で更新できるようにしたい」という追加要望を受けて検討した。クラウドストレージ自体を排他ロックの基盤にする方式(セマフォ的な更新者フラグの奪い合い)は、クラウド同期が結果整合でありtest-and-setのアトミック性を持たないこと、PCクラッシュ時にロックを自動解放する仕組みが無いことから不採用とし、代わりに「公開直前に衝突を検知し、安全なら自動マージ・危険なら破棄してやり直す」楽観的並行性制御を採用した。この自動マージを安全に行うため、`file_id`/`drive_id`等のローカル連番(`INTEGER PRIMARY KEY AUTOINCREMENT`)を、`volume_guid`・相対パス等から決定的に計算するグローバルなハッシュ値へ置き換える方針も確定した(既存DBは再スキャン不要で、ID付け替えのみの移行ツールで対応できることを確認済み)。21章を「マルチプロファイル管理と複数人での共有」として再構成し、共有モードを`"owner"`/`"readonly"`/`"collaborative"`の3種とした。見積もりは約16人日に更新した(検討過程で示した中間的な見積もりはすべて置き換える)。詳細設計書・GUIラッパー設計書の対応するRevは追って更新する。
- **Rev.8**: 経験豊富なプロジェクトマネジメント経験者の視点での第三者レビューを実施し、Rev.7の21章について以下の指摘を受けた: (a)衝突検出(ソルト再計算)が移行ツールにしか規定されておらず移行後の通常運用で未規定、(b)公開時の差分計算方法(`scan_sessions`集計orローカル基準との比較)が両論併記のまま未確定、(c)チェックアウト(最初の参加者判定)に、21.2章で排除したはずのtest-and-setレースと同種の競合が残っている、(d)衝突時に衝突箇所を特定できる情報(`conflicting_hashes`)を持ちながら活用せず、無関係な更新まで一律に破棄している、(e)版番号確定のタイブレークがPCのウォールクロックに依存し時計のずれ・改ざんに弱い、(f)「少し待って再確認」の待機時間が数値化されていない。(g)Phase1が当初14日見積もりに対し試運転後23回の改訂を要した実績を踏まえると、Phase5の約16日見積もりは楽観的ではないか、という指摘も受けた。
  全指摘に対応した: (a)衝突検出を移行ツール専用でなくID計算に付随する恒常的な仕組みへ変更(21.3章)。(b)差分計算は「チェックアウト時に保存する軽量な基準との比較」に一本化し、`scan_sessions`集計案は正確性の観点で廃案にした(21.4章・詳細設計書8.1章・8.7章)。(c)公開履歴を単一の追記ログから版番号ごとの排他的新規作成ファイルへ変更し、チェックアウトの最初の参加者判定を公開と全く同じ経路(版番号1の確保を試みる)に統一することで、特別扱いの競合窓を無くした(21.4章)。(d)衝突解決を「重なった`content_hash`だけを除外し残りはマージする」部分マージ方式に変更した(21.4章・21.5章)。(e)クラウド同期フォルダ向けの残存競合のタイブレークを、ウォールクロックではなく発行者ID(決定的な識別子)の比較に変更した(21.4章3項)。(f)この待機時間はconfig.yamlの明示的な設定項目として確定する(詳細設計書8.7章)。(g)21.6章の見積もりに、Phase1の実績を踏まえた試運転バッファ(5〜8日)を別枠で追加した。
- **Rev.9**: Rev.7・Rev.8で確定した方針に基づき、imgdbパッケージ(CLI本体)側の実装を完了した(詳細設計書Rev.25、CLI取扱説明書Rev.15・5.11章)。グローバルID(`compute_drive_id`/`compute_file_id`、BLAKE3ハッシュの先頭63bit)・`claim_seq`による版番号の排他的確保(一時ファイル+renameではなく`O_CREAT|O_EXCL`による直接新規作成)・`check_and_merge`による差分計算と部分マージ・`imgdb maintenance migrate-ids`・`imgdb share checkout`/`imgdb share publish`・`"readonly"`モードでの書込み系コマンド拒否(終了コード7)を実装し、これらを含め新規23件のテストを追加して全テストが通ることを確認した。実装過程で以下の2点が当初の方針から変わった: (1)`claim_seq`は21.4章で「一時ファイルへ書いてからrenameを試みる」としていたが、renameは「既にあれば失敗」という排他性を保証しないため、`os.open`の`O_CREAT|O_EXCL`による直接新規作成に変更した。(2)グローバルID移行(`migrate-ids`)が、直前の`scan`がインデックスのチェックポイント前に中断していた場合に`vectors.wal`(未チェックポイント分のベクトルを保持する書き込み先行ログ)を移行対象に含めていなかった欠陥を実装レビューで発見し、移行前にWALを読み出してから移行後に空へ戻す処理を追加して解決した(詳細設計書8.7章)。GUIラッパー側のプロファイル管理・共有UI(GUIラッパー設計書12章)は本リビジョンの対象外で、未着手のまま残っている。
- **Rev.10**: GUIラッパー設計書12章が記述するプロファイル管理・共有UIを実装した。`~/.imgdb/profiles.yaml`の読み書き、プロファイル切替/追加/削除API、サイドバーのプロファイルバー・追加ウィザード、読み取り専用/共同編集での画面出し分け、バックアップ画面の公開/同期カード、メンテナンス画面のグローバルID移行ボタンを追加し、`share checkout`/`share publish`に`--format json`を追加してGUIがジョブ結果を構造化して取得できるようにした。これにより21章の方針はCLI本体・GUIラッパーの両面で実装済みとなった。詳細はGUIラッパー設計書Rev.26を参照。
- **Rev.11**: 「構築した画像特徴量のDBを利用して、選んだ画像の説明文を日本語で生成したい」という要望を受け、新設の22章(Phase6)として要件・VLM選定方針・スコープを追加し、実装した。CLIP検索とは独立した新しいモデル種別としてVLM(既定`Qwen/Qwen3-VL-8B-Instruct`)を追加し、スコープは「選んだ1枚を都度生成」のみとしてバッチ生成は対象外とした。詳細は詳細設計書Rev.27・GUIラッパー設計書Rev.28を参照。
- **Rev.12**: 実機検証で、VLMモデルの重みファイルが数GB〜十数GBと大きく、説明文生成機能を使わない時はディスクを占有するだけという問題が見つかった。22.7章を新設し、describe実行時の自動ダウンロードとは別に、CLI(`imgdb model status`/`download`/`remove`)とGUI設定画面からオンデマンドでダウンロード・削除できるようにした。詳細は詳細設計書Rev.28を参照。
- **Rev.13**: 「CLIPと相性の良いVLMをいくつか選んでダウンロードできるようにし、選択時にストレージ・VRAM使用量を提示してほしい」という要望を受け、22.2章・22.7章を更新した。Qwen3-VL系の軽量/重量バリエーション(2B/4B/8B)に加え、CLIPのビジョンエンコーダを直接採用した`llava-hf/llava-1.5-7b-hf`・`llava-hf/llava-v1.6-mistral-7b-hf`を候補一覧に加え、CLI(`imgdb model list`/`use`)・GUI(設定画面のドロップダウン)から任意に選んでダウンロード・使用モデルの切替ができるようにした。各候補の推定ディスク使用量・quantization別の推定VRAM使用量をダウンロード前に提示する。詳細は詳細設計書Rev.30・GUIラッパー設計書Rev.30を参照。
- **Rev.14**: 「ドキュメントをコードに合わせて最新化してほしい。古い仕様やコードに依拠した記述が残っていないか、各ドキュメント間の一貫性も含めて再点検してほしい」という依頼を受け、実装・他ドキュメントとの再照合を行った。6章のDBスキーマが実装から取り残されていたため、`files`テーブルに`caption_ja`/`caption_model`/`caption_generated_at`列と`files_caption_fts`(22章、Phase6)を追加し、`schema_meta`/`sync_state`/`checkout_baseline_files`/`checkout_baseline_drives`(21章、Phase5)の4テーブルを追加した(いずれも`imgdb/db/schema_metadata.sql`には既に存在していたがDDLに未反映だった)。16章のPhase5デリバリー図のノードラベルが「(計画)」のまま残っていたのを「(実装済み)」に修正した(隣接するPhase6ノード・21章見出し自体とは既に矛盾していた)。5章のモジュール構成に、実装には存在するが記載の無かった`ops/share.py`・`ops/idmigrate.py`(Phase5)・`caption/describe.py`(Phase6)を追加した。21.3章・21.5章の「64bitへの切り詰め」という記述が、実装(符号ビットを0に固定した63bit相当)および変更履歴Rev.9の「63bit」という記述と矛盾していたため63bit相当の記述に修正した。20章「次のステップ」がPhase5にのみ言及しPhase6に触れていなかったため追記した。あわせて`README.md`/`README_EN.md`のRev番号表記・プロジェクトステータス(Phase6実装完了の記載漏れ)を修正した。
