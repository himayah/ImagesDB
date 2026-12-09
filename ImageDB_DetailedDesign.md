# 外付けHDD画像管理・類似検索システム 詳細設計書(Rev.31)

[English version](./ImageDB_DetailedDesign_EN.md)

基本設計書([ImageDB_BasicDesign.md](./ImageDB_BasicDesign.md) Rev.14)で確定した仕様に基づく詳細設計書。Phase1(imgdbパッケージ、CLI本体)・imgdb_gui(GUIラッパー)ともに実装済みで、試運転可能な段階にある。Phase5(マルチプロファイル管理・複数人での共有、8.7章等)もimgdbパッケージ側・imgdb_gui側(プロファイル管理・共有UI)ともに実装済み。過去の検討経緯・各決定の背景は巻末の「変更履歴」を参照。

---

## 1. 目的・適用範囲

対象は基本設計Rev.2の16章で定義したPhase1(単一ドライブ、Flatインデックス、CLI、現状データでの受け入れテスト)。Phase2以降(複数ドライブ、HNSW/IVF-PQ移行)の詳細設計は、Phase1着手後、必要なタイミングで追補する。

## 2. 用語・命名規約

- **canonical行**: 同一content_hashを持つファイル群のうち、サムネイル・pHash・embeddingの実体を保持する代表行(5章参照)
- **孤立レコード**: metadata.dbとthumbnails.dbの一方にのみ存在するレコード(6章参照)
- 命名規約: テーブル名/列名はsnake_case、Pythonモジュール/関数名もPEP8準拠のsnake_case、クラス名はPascalCase

## 3. DDL確定版

```mermaid
erDiagram
    DRIVES ||--o{ FILES : "drive_id"
    FILES ||--o{ FILES : "canonical_file_id(自己参照)"
    FILES {
        int file_id PK
        int drive_id FK
        string rel_path
        string content_hash
        int canonical_file_id "NULL=自分がcanonical"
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
    content_hash     TEXT NOT NULL,          -- BLAKE3。thumbnails.dbの自然キーとしても使う
    canonical_file_id INTEGER REFERENCES files(file_id),  -- NULL=自分がcanonical
    phash            TEXT,                   -- canonical行のみ値を持つ
    width            INTEGER,
    height           INTEGER,
    exif_taken_at    TEXT,
    exif_camera      TEXT,
    exif_json        TEXT,
    status           TEXT NOT NULL DEFAULT 'active', -- active/missing/deleted
    missing_since    TEXT,                   -- status='active'への復帰時はNULLに戻す(4.1章)
    vector_synced    INTEGER NOT NULL DEFAULT 0,  -- canonical行のみ意味を持つ
    caption_ja           TEXT,  -- VLMが生成した日本語説明文(基本設計書22章、Phase6)
    caption_model        TEXT,  -- 生成時のmodel.vlm.name
    caption_generated_at TEXT,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX idx_files_content_hash  ON files(content_hash);
CREATE INDEX idx_files_canonical     ON files(canonical_file_id);
CREATE INDEX idx_files_status        ON files(status);
-- missing_sinceは大半の行がNULLのため部分インデックス化(無駄なインデックス肥大化を避ける)
CREATE INDEX idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;

CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');

-- files_fts は external-content 方式のため、files側の変更を
-- 手動で反映するトリガーが必須(無いと検索インデックスが更新されない)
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

-- 日本語の説明文(caption_ja)専用のFTS5テーブル(基本設計書22章、Phase6)。
-- 既定のunicode61トークナイザは日本語の分かち書きができないため、CJK向けに
-- ビルトインのtrigramトークナイザを使う(MeCab等の追加依存は不要)。ただし
-- trigramは3文字未満のMATCH問い合わせで常に0件になる仕様のため、1〜2文字の
-- 検索語はアプリ側(search/meta_search.py)でLIKEへフォールバックする(8.6章)。
CREATE VIRTUAL TABLE files_caption_fts USING fts5(caption_ja,
    content='files', content_rowid='file_id', tokenize='trigram');

CREATE TRIGGER files_caption_ai AFTER INSERT ON files BEGIN
    INSERT INTO files_caption_fts(rowid, caption_ja)
    VALUES (new.file_id, new.caption_ja);
END;
CREATE TRIGGER files_caption_ad AFTER DELETE ON files BEGIN
    INSERT INTO files_caption_fts(files_caption_fts, rowid, caption_ja)
    VALUES ('delete', old.file_id, old.caption_ja);
END;
CREATE TRIGGER files_caption_au AFTER UPDATE ON files BEGIN
    INSERT INTO files_caption_fts(files_caption_fts, rowid, caption_ja)
    VALUES ('delete', old.file_id, old.caption_ja);
    INSERT INTO files_caption_fts(rowid, caption_ja)
    VALUES (new.file_id, new.caption_ja);
END;
```

```sql
CREATE TABLE drives (
    drive_id         INTEGER PRIMARY KEY AUTOINCREMENT,
    volume_guid      TEXT NOT NULL,
    subpath          TEXT NOT NULL DEFAULT '',  -- ''=ドライブ全体、それ以外はルートからの相対パス('/'正規化)
    volume_serial    TEXT,                      -- ボリュームシリアル番号(補助的な識別情報)
    label            TEXT,                      -- 表示名。内部参照には使わない(drive_idを使う)
    capacity_bytes   INTEGER,
    first_seen_at    TEXT NOT NULL,
    last_seen_at     TEXT,
    notes            TEXT,
    UNIQUE(volume_guid, subpath)
);

CREATE TABLE scan_sessions (
    session_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    drive_id         INTEGER NOT NULL REFERENCES drives(drive_id),
    scan_type        TEXT NOT NULL,             -- 'full' 等
    status           TEXT NOT NULL DEFAULT 'running',  -- running/completed/aborted/failed
    files_total      INTEGER,                   -- NULL=計測未完了(10.2章)
    files_seen       INTEGER NOT NULL DEFAULT 0,
    files_added      INTEGER NOT NULL DEFAULT 0,
    files_updated    INTEGER NOT NULL DEFAULT 0,
    files_skipped    INTEGER NOT NULL DEFAULT 0,
    last_rel_path    TEXT,
    started_at       TEXT NOT NULL,
    finished_at      TEXT,
    error_message    TEXT
);

-- faiss/HNSW/IVF-PQ各バックエンドの永続化状態(8.5章)。index_name単位で1行。
CREATE TABLE vector_index_state (
    index_name            TEXT PRIMARY KEY,
    index_type            TEXT NOT NULL,
    vector_count          INTEGER NOT NULL DEFAULT 0,
    dim                   INTEGER NOT NULL,
    last_synced_vector_id INTEGER NOT NULL DEFAULT 0,
    index_file_path       TEXT NOT NULL,
    updated_at            TEXT NOT NULL
);

-- DB単位の単一行キー値ストア(21.3章のグローバルID移行済みフラグ等、8.2章)。
CREATE TABLE schema_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- sharing.mode=="collaborative"のチェックアウト/公開状態(1行限り、21.4章・8.1章・8.7章)。
CREATE TABLE sync_state (
    shared_dest  TEXT,
    base_seq     INTEGER NOT NULL DEFAULT 0,
    publisher_id TEXT
);

-- チェックアウト/公開成功時点のfiles/drivesの軽量な基準(21.4章・8.1章・8.7章のcheck_and_merge)。
-- 1世代のみ保持(常にDELETE全行→INSERTで置き換える)。thumbnails.dbは複製しない。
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
```

```sql
-- thumbnails.db
-- content_hashをキーにする: file_idはmetadata.dbへのINSERT後にしか発行されないため、
-- 6章の書込み順序(thumbnails.db -> metadata.db)を成立させるには、
-- FeatureWorkerの時点で既に確定しているcontent_hashをキーにする必要がある。
-- INSERT OR IGNOREで書くことで、再試行時の重複書込みも自然に冪等になる。
CREATE TABLE thumbnails (
    content_hash TEXT PRIMARY KEY,
    format       TEXT NOT NULL DEFAULT 'jpeg',
    long_edge    INTEGER NOT NULL DEFAULT 256,
    data         BLOB NOT NULL
);
```

> duplicate行(canonical_file_id が非NULL)のサムネイル取得は、**自分自身のcontent_hash**でthumbnails.dbを引けばよい(duplicateも同一content_hashを持つため、canonical_file_idを解決する必要はない)。faissのベクトルIDは引き続き`canonical_file_id`を使う(ベクトルは整数IDが必須のため)。

## 4. 状態遷移設計

### 4.1 files.status ライフサイクル

```mermaid
stateDiagram-v2
    [*] --> active: 新規検出
    active --> missing: スキャンで未検出(missing_sinceに現在時刻を記録)
    missing --> active: 再検出(missing_sinceをNULLへクリア)
    missing --> deleted: 90日超過+手動確認(7章: 事前にcanonical委譲を実施)
    deleted --> [*]: 行はソフトデリートで保持
```

> missing→active復帰時は必ず`missing_since`をNULLへクリアする。クリアしないと、過去にmissingになった古いタイムスタンプが残存し、その後再度missingになった際の90日判定が誤ったタイミングで発生する。

### 4.2 scan_sessions.status ライフサイクル

```mermaid
stateDiagram-v2
    [*] --> running
    running --> completed: 正常終了
    running --> aborted: KeyboardInterrupt等(Writerのバッファをフラッシュ)
    running --> failed: 致命的例外(error_messageに記録)
    completed --> [*]
    aborted --> [*]
    failed --> [*]
```

いずれも終端状態からの遷移は無い(再実行は新しいsession_idで開始)。

## 5. 重複ファイル処理方針(確定)

同一content_hashを持つファイルが複数ドライブ/パスに存在する場合、物理的な配置(drive_id+rel_path)ごとに1行をfilesテーブルに保持する点は変えない。ただし**サムネイル・pHash・CLIP embeddingは最初に登録された行(canonical行)にのみ生成し、以降重複が見つかった行はメタデータのみ登録して計算をスキップする**。理由は2つ: (1) 同一内容の画像に同じ処理を繰り返すのは純粋な無駄(GPU時間・ディスク容量の節約)、(2) 増分スキャンでドライブをまたいだ重複が見つかった場合もHDD読込以外の処理(デコード以降)を省略でき、処理時間を短縮できる。

```mermaid
flowchart TD
    A["新規ファイル検出<br/>(content_hash計算済み)"] --> B{"同一content_hashが<br/>既存行にある?"}
    B -- No --> C["canonical行として登録<br/>(canonical_file_id=NULL)"]
    C --> D["FeatureWorkerへ投入<br/>(サムネ/phash/embedding計算)"]
    B -- Yes --> E["重複行として登録<br/>canonical_file_id=既存のcanonical"]
    E --> F["特徴量計算をスキップ<br/>(メタデータのみ保存)"]
```

```python
def on_new_file(stat, content_hash):
    existing = db.find_by_content_hash(content_hash)
    if existing:
        canonical = existing[0].canonical_file_id or existing[0].file_id
        # サムネ/phash/embedding計算をスキップし、メタデータ行のみ登録
        db.insert_file(stat, content_hash, canonical_file_id=canonical,
                        status='active', skip_feature_extraction=True)
    else:
        # 通常のフル処理(canonical行として登録、後続のFeatureWorkerへ)
        db.insert_file(stat, content_hash, canonical_file_id=None)
        enqueue_for_feature_extraction(stat)
```

検索結果表示時は、canonical_file_idに対応する全ての物理パスを `SELECT rel_path, drive_id FROM files WHERE canonical_file_id = ? OR file_id = ?` で引き出し、「このファイルは3箇所に重複して存在します」という情報として提示する。

canonical行が7章のライフサイクルでdeletedになる場合、他にactiveな重複行が残っていれば先にcanonicalを委譲する必要がある。具体的な手順は7章を参照。

## 6. metadata.db / thumbnails.db 整合性方針(確定)

2つのSQLiteファイルを跨ぐ厳密なACIDトランザクション(ATTACH DATABASEによる単一トランザクション化)は採用しない。ファイルを分離した目的(バックアップ単位の分割、基本設計14章)が薄れるためである。代わりに**書き込み順序の固定**と**起動時整合性チェック**の組み合わせで実用上十分な一貫性を確保する。

```mermaid
sequenceDiagram
    participant W as Writer
    participant T as thumbnails.db
    participant M as metadata.db
    participant F as faissインデックス
    W->>T: ① INSERT OR IGNORE thumbnail (content_hashキー)
    T-->>W: commit OK
    Note over W,T: content_hashは事前に確定済みのため、<br/>file_id発行前でも書き込み可能
    W->>M: ② INSERT/UPDATE files行(file_id/canonical_file_idが確定)
    M-->>W: commit OK
    W->>F: ③ add_with_ids(canonical_file_id, vector) + WAL追記
    Note over W,M: ②で失敗・中断しても孤立サムネイルが残るだけ(実害は小さい)
```

- ① thumbnails.dbへ`INSERT OR IGNORE`(content_hashキー、冪等。再試行時に同一content_hashが来ても安全)
- ② metadata.dbへfiles行をコミット(ここでfile_id/canonical_file_idが確定する)
- ③ canonical行(skip_feature_extraction=Falseの行)のみ、faissへ`add_with_ids(canonical_file_id, vector)`し、`vectors.wal`へ追記

この順序により、②や③で失敗・中断しても「孤立サムネイル(thumbnails.dbにあるがmetadata.dbに対応行が無い)」が残るだけで実害は小さい。逆の順序(メタデータ優先)だと「メタデータ上は存在するがサムネが無い」状態になり検索結果に欠落画像が表示される方が実害が大きいため、安全側に失敗する順序とした。

### 起動時整合性チェック(imgdb maintenance check-consistency)

- 孤立サムネイル検出: thumbnails.db内のcontent_hashでmetadata.db.filesに存在しないものを一覧
- 孤立メタデータ検出: files.vector_synced=1だがthumbnails.dbに対応レコードが無いものを一覧
- 検出結果はログ出力のみ(自動削除・自動修復はしない)。削除はimgdb maintenance gc-thumbnailsを明示実行した時のみ

## 7. status='missing' から完全削除へのライフサイクル(確定)

- スキャンで検出されなかったactive行はmissingへ遷移し、missing_sinceに現在時刻を記録
- missingのファイルが再検出された場合、自動的にactiveへ復帰し、missing_sinceをNULLへクリアする(4.1章)。既定の保持期間は**90日**で、`config.yaml`の`lifecycle.missing_retention_days`で変更可能(8.1章参照)
- 保持期間を超えたものは、`imgdb maintenance review-missing`実行時に一覧表示する(自動削除はしない。ドライブの入れ替え等でfalse-positiveが起きうるため)
- ユーザーが一覧から明示的に確認した行のみdeletedへ遷移する。対話的なy/n確認プロンプトは設けず、`imgdb maintenance confirm-delete`を明示的に実行した場合のみ遷移する(10章)。これにより対話シェルでもタスクスケジューラ等からの無人実行でも同一の挙動になる

### 削除前のcanonical委譲

canonical行(canonical_file_id が NULL の行)をdeletedにする前に、**同一content_hashを持つactiveな行が他に残っていないかを必ず確認する**。これを怠ると、まだ存在している重複ファイルがサムネイル・embeddingを失う。

```mermaid
flowchart TD
    A["canonical行をdeletedにする要求"] --> B{"同一content_hashで<br/>activeな行が他にある?"}
    B -- No --> C["サムネイル(thumbnails.db)と<br/>embedding(faiss remove_ids)を物理削除"]
    B -- Yes --> D["最も古いactive行を<br/>新canonicalに繰り上げ<br/>(canonical_file_id=NULLに変更)"]
    D --> E["他の重複行のcanonical_file_idを<br/>新canonicalのfile_idへ更新"]
    E --> F["旧canonical行のみdeletedへ遷移<br/>(サムネ/embeddingは削除しない)"]
    C --> G["旧canonical行をdeletedへ遷移"]
```

```python
def delete_file(file_id, pending_removals=None):
    row = db.get_file(file_id)
    canonical_id = row.canonical_file_id or row.file_id
    if row.file_id == canonical_id:
        # 自分がcanonical -> 他にactiveな重複が残っていないか確認
        siblings = db.find_active_duplicates(canonical_file_id=canonical_id,
                                               exclude_file_id=file_id)
        if siblings:
            new_canonical = min(siblings, key=lambda r: r.created_at)
            db.promote_canonical(new_canonical.file_id)  # 8.2章のMetadataDBインターフェース
            # 資産(サムネ/embedding)は維持されるので削除しない
        else:
            thumb_db.delete(row.content_hash)
            # pending_removalsが渡されていればそこへ積むだけにし、呼び出し側が
            # まとめてバッチでindex.remove()する(10.1章drives delete/
            # maintenance confirm-deleteのチャンク処理、8.7章参照)
            if pending_removals is not None:
                pending_removals.append(canonical_id)
            else:
                vector_index.remove(np.array([canonical_id]))
    db.set_status(file_id, 'deleted')
```

この関数は**既にstatus='deleted'の行に対しても安全に再実行できる**: 一度canonicalが昇格済みなら`canonical_file_id`が昇格先を指しているため、同じファイルを再度この関数に通してもcanonical扱いの分岐には二度と入らず、`set_status('deleted')`が無害に繰り返されるだけになる。これにより、この関数を使うどの操作(本章の個別削除、10.1章の`drives delete`/`maintenance confirm-delete`)も、処理の途中で中断されても同じ操作を再実行するだけで安全に完了できる。

filesの行自体は削除しない(ソフトデリートのまま保持)。理由: 将来同一content_hashのファイルが再度見つかった場合、deleted行の存在によって「過去に見たことがある画像」という情報を保持できる。一方、ドライブ/フォルダの登録そのものを削除する`drives delete`(10.1章)は、`files`/`scan_sessions`/`drives`の当該行を物理的に削除する(「登録を削除する」という要望を文字通り満たすため、個別ファイルのソフトデリートとは扱いが異なる)。

## 8. モジュール別インターフェース定義

以下はPhase1実装の起点となるインターフェース定義(型・docstring相当)。実装の詳細(クラス分割・内部状態の持ち方等)は本書の範囲外であり、実装時に合理的な範囲で変わりうる。

### 8.1 config.py

```python
def resolve_config_path(explicit: Path | None) -> Path:
    """config.yamlの場所を次の優先順位で決定する(10.0.1章):
    1. explicit(--configで明示された場合)
    2. 環境変数 IMGDB_CONFIG
    3. カレントディレクトリの .\\config.yaml
    いずれにも該当しなければ ConfigError(終了コード2)を発生させる。"""

def load_config(path: Path) -> AppConfig:
    """config.yamlを読み込み、HF_HOME/TORCH_HOMEを設定する。
    torch/open_clipをimportする前に呼ぶこと(基本設計7章)。
    検証エラー時は ConfigError を発生させる。
    model.clip.name/pretrainedの妥当性(open_clip.list_pretrained()との照合)は
    ここでは検証しない。open_clip/torchのimportをCLIPを使わない全コマンド
    (drives/maintenance/backup/index status/status等)に強制する遅延import設計
    (本章末尾のGpuNotAvailableError注記、9章参照)を崩さないため、
    load_clip_model()側で検証する(意図的な設計判断、経緯は変更履歴Rev.16参照)。"""

def load_clip_model(cfg: ClipConfig):
    """CLIPモデルを実際にロードする直前に呼ぶ共通ヘルパー。
    cfg.device == "cuda" かつ torch.cuda.is_available() が False の場合は
    GpuNotAvailableError を発生させ、モデルロードを試みずに即座に失敗させる
    (9章)。cfg.device == "cpu" を明示している場合は、速度低下の警告ログを
    出すのみで続行する(オプトイン)。
    open_clipを実際にimportした直後(モデルロード前)に、cfg.name/cfg.pretrainedの
    組み合わせを open_clip.list_pretrained() と照合する。該当しなければ
    ConfigErrorを発生させ、open_clip内部の分かりにくい例外のまま失敗するのを防ぐ。
    pipeline/embedding.py の load_and_warmup と search/vector_search.py の
    クエリembedding生成の両方からこの関数を呼び、チェックを一元化する。
    drives/maintenance/backup/index status/statusなど、CLIPを使わない
    コマンドではこの関数は呼ばれないため、GPU有無・モデル名の妥当性を問われない。
    既定モデル(ViT-B-32 / laion2b_s34b_b79k)のテキストトークナイザは
    英語中心のBPEであり、日本語等の非対応言語のテキストは意味を持たない
    バイト断片に分割されるため、テキスト検索(search text)は英語キーワードで
    使うことを前提とする(日本語での検索品質低下は既知の仕様上の制約であり、
    不具合ではない。経緯は変更履歴Rev.17参照)。"""

def load_vlm_model(cfg: VlmConfig) -> tuple:
    """[基本設計書22章、Phase6] VLM(説明文生成)モデルを実際にロードする直前に呼ぶ
    共通ヘルパー。load_clip_model()と同じ方針で、cfg.device=="cuda"かつCUDA利用不可なら
    GpuNotAvailableErrorを発生させる。cfg.quantizationが"int8"/"int4"の場合は
    transformers.BitsAndBytesConfig経由で量子化ロードする(VRAM 12〜16GB程度のGPUでも
    8B級モデルを載せられるようにするため)。戻り値は(model, processor)。
    caption/describe.py(8.8章)からのみ呼ばれ、CLIP検索コマンドの起動速度には影響しない
    (transformersのimportはこの関数内でのみ行う遅延import)。"""

@dataclass(frozen=True)
class VlmModelPreset:
    """[基本設計書22.7章、Phase6拡張] CLI `model list`・GUI設定画面のVLM選択UIで
    提示する既知モデル1件。repo_id, label, params_b, vision_encoder, note,
    disk_gb, vram_gb(dict、キーは"none"/"int8"/"int4")。disk_gb/vram_gbは
    Hugging Faceのモデルカード・公開済み量子化版のファイルサイズから得た概算値
    (実際の値はtransformers/bitsandbytesのバージョン・実行環境により変動する、
    ダウンロード前の判断材料としての目安)。"""

VLM_MODEL_PRESETS: tuple[VlmModelPreset, ...]  # モジュール定数。CLIPと相性の良い
    # (CLIP/SigLIP系ビジョンエンコーダを採用した)モデルを含む候補一覧
    # (Qwen3-VL-2B/4B/8B-Instruct、llava-hf/llava-1.5-7b-hf、
    # llava-hf/llava-v1.6-mistral-7b-hf)。describe.py・load_vlm_model()が前提とする
    # transformersのAutoModelForImageTextToText/AutoProcessor + chat_template方式で
    # trust_remote_code無しに動作するもののみを収録する。

def find_vlm_preset(name: str) -> VlmModelPreset | None:
    """[Phase6拡張] nameがVLM_MODEL_PRESETSのいずれかのrepo_idと一致すれば、その
    プリセットを返す。一致しない場合(任意のHugging Face repo idを直接指定した
    場合)はNoneを返す。"""

def vlm_cache_info(name: str) -> dict:
    """[基本設計書22.7章、Phase6・Phase6拡張] CLI `model status`・GUI設定画面用。
    指定したrepo id(VLM_MODEL_PRESETSの候補または任意のHugging Face repo id)の
    重みファイルがローカルのHF_HOMEキャッシュ(load_config()が設定済み)に
    ダウンロード済みかどうかと、そのディスク使用量を返す。モデル自体はロードしない
    (GPU/VRAMを使わず、huggingface_hub.scan_cache_dir()のみで判定する軽い処理)。
    一度もダウンロードしていない環境ではscan_cache_dir()がCacheNotFoundを出すため、
    それは未ダウンロード扱いに読み替える。戻り値は{"downloaded": bool, "size_bytes": int}。
    [Phase6拡張] 引数をVlmConfig全体からrepo id(str)に変更し、cfg.vlm.name以外の
    任意のモデルも問い合わせられるようにした。"""

def download_vlm_model(name: str) -> None:
    """[基本設計書22.7章、Phase6・Phase6拡張] CLI `model download`・GUI設定画面用。
    指定したrepo idのVLMモデルの重みファイルのみをダウンロードする(GPUへロード
    しない)。huggingface_hub.snapshot_download()を使い、describe実行時の初回
    ダウンロードと同じキャッシュ先(HF_HOME)を使うため、ここで取得したファイルは
    describeからもそのまま使われる。[Phase6拡張] 引数をVlmConfig全体からrepo id
    (str)に変更した。"""

def remove_vlm_model(name: str) -> dict:
    """[基本設計書22.7章、Phase6・Phase6拡張] CLI `model remove`・GUI設定画面用。
    ローカルにダウンロード済みの、指定したrepo idのVLMモデルファイルを削除する。
    huggingface_hub.scan_cache_dir()で対象リポジトリを見つけ、
    CacheInfo.delete_revisions()でblobs/snapshots/refsの整合性を保ったまま削除する
    (手動でのフォルダ削除は壊れたキャッシュ状態を残すおそれがあるため避ける)。
    vlm_cache_info()と同様、hubキャッシュが未存在の場合のCacheNotFoundは
    「何も削除するものがない」に読み替える。戻り値は{"removed": bool, "size_bytes": int}
    (removedは呼び出し時点でダウンロード済みだったかどうか)。[Phase6拡張] 引数を
    VlmConfig全体からrepo id(str)に変更した。"""

def set_vlm_model(path: Path, cfg: AppConfig, name: str) -> AppConfig:
    """[基本設計書22.7章、Phase6拡張] CLI `model use`・GUI設定画面の「このモデルを
    使用する」用。説明文生成に使うVLMのrepo idをconfig.yamlへ永続化する
    (dataclasses.replace()でcfg.vlm.nameだけを差し替えたAppConfigをwrite_config()で
    書き出す。モデル自体のダウンロードは行わない。未ダウンロードのまま使うと
    describe実行時にそこで自動ダウンロードされる、既存の挙動に委ねる)。戻り値は
    更新後のAppConfig。"""

def load_and_warmup(cfg: ClipConfig) -> tuple:
    """load_clip_model(cfg)でモデルをロードし、cfg.warmup_batches回のダミー推論
    (ゼロテンソル)でウォームアップする(基本設計18章)。戻り値は
    (model, preprocess, tokenizer, dim)。dimはウォームアップ推論の出力から
    読み取ったembedding次元数で、呼び出し側(scan/runner.py)がこのために
    別途もう一度推論を行う必要はない。"""

def write_config(path: Path, cfg: AppConfig) -> None:
    """AppConfigの内容をconfig.yamlへtmp+os.replaceでアトミックに書き出す
    (8.5章のfaissスナップショット保存や8.7章のロックファイルと同じ、書込み中の
    強制終了で中途半端なYAMLが残らないようにするための方式)。GUIの設定画面
    (GUIラッパー設計書9章)が保存ボタンで呼ぶ処理と、ops/relocate.py(8.7章)が
    移行完了時にssd_rootを切り替える処理の両方からこの関数を使う
    (書込み経路を一本化する)。"""

@dataclass
class LifecycleConfig:
    missing_retention_days: int = 90   # 7章

@dataclass
class ThumbnailConfig:
    long_edge: int = 256   # 6章
    format: str = "jpeg"
    quality: int = 85

@dataclass
class BackupConfig:
    dest: Path | None = None   # CLIの--dest未指定時のみ参照する既定値(8.7章)

@dataclass
class VectorIndexThresholds:
    flat_max_vectors: int = 1_000_000
    hnsw_max_vectors: int = 5_000_000

@dataclass
class VectorIndexCheckpoint:
    every_n_vectors: int = 5000   # チェックポイント(索引の永続化)を行う件数の下限
    every_seconds: int = 300      # 時間ベースのチェックポイント契機
    growth_ratio: float = 0.02    # 現在のベクトル数に対する比率で閾値を決める(下記参照)

@dataclass
class VectorIndexConfig:
    backend: str = "faiss"
    thresholds: VectorIndexThresholds = field(default_factory=VectorIndexThresholds)
    migrate_chunk_size: int = 100_000
    hnsw: dict = field(default_factory=lambda: {"M": 32, "ef_construction": 200, "ef_search": 64})
    ivf_pq: dict = field(default_factory=lambda: {"nlist": 4096, "m": 64, "nbits": 8})
    checkpoint: VectorIndexCheckpoint = field(default_factory=VectorIndexCheckpoint)

@dataclass
class SharingConfig:
    mode: Literal["owner", "readonly", "collaborative"] = "owner"   # 基本設計書21章
    shared_dest: str | None = None   # mode=="collaborative"の場合の共有先パス(21.4章)
    publish_recheck_delay_seconds: float = 10.0   # 版番号確保後の再確認までの待機時間
                                                   # (クラウド同期フォルダでの残存競合対策、21.4章3項)

@dataclass
class VlmConfig:
    """VLMによる画像の日本語説明文生成(基本設計書22章、Phase6)。ClipConfigと対の
    パターンで、画像キャプション生成でのみ使う(CLIP検索には影響しない)。"""
    name: str = "Qwen/Qwen3-VL-8B-Instruct"   # Hugging Face repo id
    device: Literal["cuda", "cpu"] = "cuda"
    dtype: str = "bfloat16"
    quantization: Literal["none", "int8", "int4"] = "int8"  # bitsandbytes経由(VRAM 12〜16GB想定)
    max_new_tokens: int = 200
    prompt: str = "この画像の内容を日本語で詳しく、自然な文章で説明してください。"

@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig          # name, pretrained, device, batch_size, max_wait_ms, warmup_batches
    vlm: VlmConfig            # name, device, dtype, quantization, max_new_tokens, prompt(22章)
    thumbnail: ThumbnailConfig  # long_edge, format, quality(6章)
    vector_index: VectorIndexConfig  # backend, thresholds: VectorIndexThresholds(flat_max_vectors/
                                     # hnsw_max_vectors), migrate_chunk_size, hnsw/ivf_pq(dict),
                                     # checkpoint: VectorIndexCheckpoint
    hashing: HashingConfig    # content_hash_algo='blake3', phash_hash_size
    lifecycle: LifecycleConfig
    backup: BackupConfig      # dest(CLIの--dest未指定時のみ参照する既定値、8.7章)
    pipeline: PipelineConfig  # reader_threads, feature_backend, feature_workers, queue_sizes
    sharing: SharingConfig    # mode='owner'|'readonly'|'collaborative'(基本設計書21章)
    # 登録済みドライブはconfig.yamlでは持たず、metadata.dbのdrivesテーブルで管理する
    # (基本設計書10章)。AppConfigにdrivesフィールドは存在しない。
```

**チェックポイント頻度(`vector_index.checkpoint`)**: インデックスへの書込みを永続化する間隔は、`every_n_vectors`件を固定の閾値として使うのではなく、`max(every_n_vectors, 現在のベクトル数 × growth_ratio)`を閾値とする。インデックスが成長するにつれて永続化1回あたりの書込み量(索引全体の再シリアライズ)も大きくなるため、固定の件数間隔のままだと累積の書込みI/O量がインデックス規模の2乗で増大する。閾値を現在件数に比例させることで、累積I/O量をインデックス規模に対して線形に抑える。小規模なインデックスでは`every_n_vectors`が下限として働き、クラッシュ時の再処理(redo)範囲が過度に大きくなることはない。

**読み取り専用プロファイル(`sharing.mode == "readonly"`、基本設計書21章)**: `load_config()`は、`mode == "readonly"`の場合、`HF_HOME`/`TORCH_HOME`を`cfg.models_dir`(=`ssd_root/models`)ではなく、固定のローカル専用ディレクトリ(`~/.imgdb/shared_cache/{huggingface,torch}`)へ設定し、`ssd_root`配下には一切ディレクトリを作成・書込みしない。理由: `ssd_root`が共有ドライブ・クラウドストレージの同期フォルダを指す運用を想定しており、各閲覧者のCLIPモデルキャッシュ(数百MB〜)を共有先へ書き込んでしまうと、共有ストレージの消費・クラウド同期対象の肥大化・複数閲覧者間での書込み競合を招くため。モデルキャッシュはモデル名・版数単位で内容が決まり閲覧者間で共有しても問題ないため、プロファイルごとに分けず単一のローカル専用ディレクトリに統一する。`logs_dir`(現状ロギングに未使用、8.1章のプロパティのみ)についても、将来ファイル出力を追加する場合は同様にローカル専用ディレクトリへ切り替えること。

**共同編集プロファイル(`sharing.mode == "collaborative"`、基本設計書21章)**: `ssd_root`自体は`"owner"`と同じくローカルのPC/外付けSSD上にあり(共有先を直接指すのではない)、`sharing.shared_dest`に共有先パスを別途持つ。モデルキャッシュのリダイレクトは行わない(`"readonly"`と異なり、通常のスキャン・推論をローカルで行うプロファイルであるため)。ローカルの`metadata.db`に、直近でチェックアウト/公開した共有先の履歴版番号を保持する1行限りの状態テーブル`sync_state(shared_dest TEXT, base_seq INTEGER, publisher_id TEXT)`を新設し、`imgdb share checkout`/`imgdb share publish`(8.7章)がこれを読み書きする。`publisher_id`はプロファイル初回チェックアウト時に生成するランダムなUUIDで、公開履歴(21.4章)に記録する発行者識別、および21.4章3項のタイブレークの決定的な基準に使う。

あわせて、チェックアウト/公開成功時点の`files`/`drives`の内容を軽量に保持するテーブル`checkout_baseline_files(file_id, content_hash, status, canonical_file_id)`・`checkout_baseline_drives(drive_id, volume_guid, subpath)`を新設する(基本設計書21.4章)。公開直前の差分計算(8.7章の`check_and_merge`)はこの基準テーブルと現在の`files`/`drives`を比較するだけで行う。thumbnails.dbは複製しない(file_id・content_hash・状態列のみの軽量なテーブルであり、1000万件規模でも数百MB程度に収まる)。チェックアウト/公開が成功するたびに最新状態へ置き換える1世代分のみを保持し、履歴として積み上げない。

### 8.2 db/metadata.py

```python
# 基本設計書21.3章。グローバルID計算の共通関数(migrate_ids(8.7章)・
# register_drive/insert_file(移行済みDBの場合、下記)の両方から呼ばれる)。
def compute_drive_id(volume_guid: str, subpath: str, salt: int = 0) -> int:
    """(volume_guid, subpath, salt)から決定的なハッシュ値を計算し、faissが要求する
    int64の範囲に収める(64bitへの切り詰め)。salt=0が既定。衝突時のみ呼び出し側が
    saltを変えて再計算する(下記)。"""

def compute_file_id(volume_guid: str, subpath: str, rel_path: str, salt: int = 0) -> int:
    """(volume_guid, subpath, rel_path, salt)から決定的なハッシュ値を計算する。
    衝突確率はごくわずか(数百万〜1000万件規模で数十万分の1程度、基本設計書21.5章)
    だが、呼び出し側(register_drive/insert_file/migrate_ids)は既存行との衝突を
    確認し、衝突時のみsaltを1増やして再計算する(無衝突時は常にsalt=0の結果を使うため、
    同じ入力からは常に同じIDが決定的に得られる)。"""

class MetadataDB:
    def register_drive(self, volume_guid: str, label: str, capacity_bytes: int,
                        subpath: str = "") -> int:
        """グローバルID移行済みのDB(基本設計書21.3章)では、drive_idをAUTOINCREMENTに
        任せず、compute_drive_id(volume_guid, subpath)で計算してから挿入する。
        計算結果が既存の別の(volume_guid, subpath)の行と衝突していた場合のみ、
        saltを変えて再計算する(ローカル内の衝突、移行ツールと同じ対策を恒常的に適用する、
        基本設計書21.5章)。未移行のDB(既定)では従来どおりAUTOINCREMENTに任せる。"""
    def resolve_drive_root(self, volume_guid: str, subpath: str) -> Path | None: ...
    def resolve_full_path(self, drive_id: int, rel_path: str,
                           cache: dict[int, Path | None] | None = None) -> str | None:
        """検索結果でフルパスを表示するためのヘルパー(Rev.26)。該当ドライブ/フォルダが
        接続されていなければNone(呼び出し側はrel_path+drive_labelで代替表示する)。cacheは
        resolve_drive_root()の呼び出しを同一drive_idに対して検索1回あたり1度だけで済ませる
        ための任意の辞書(search/query.py _to_resultのfull_path_cache)。"""
    def rename_drive(self, drive_id: int, new_label: str) -> None:
        """新しいラベルが別のdrive_idで既に使われている場合は呼び出し側
        (cli.py)でエラーにする。DBレベルのUNIQUE制約は使わない。"""
    def list_file_ids_by_drive(self, drive_id: int) -> list[int]: ...
    def purge_drive(self, drive_id: int) -> None:
        """files/scan_sessions/drivesの当該drive_idの行を物理的に削除する。
        呼び出し前に対象ファイルを_delete_file()(7章)で処理済みであることを前提とする。"""
    def find_by_content_hash(self, content_hash: str) -> list[FileRecord]: ...
    def find_active_duplicates(self, canonical_file_id: int,
                                exclude_file_id: int) -> list[FileRecord]:
        """canonical委譲(7章)のために使う。"""
    def promote_canonical(self, new_canonical_file_id: int) -> None:
        """new_canonical_file_id.canonical_file_id を NULL にし、
        同じグループの他の行のcanonical_file_idをnew_canonical_file_idへ更新する。"""
    def insert_file(self, drive_id: int, rel_path: str, stat: os.stat_result,
                     content_hash: str, canonical_file_id: int | None) -> int:
        """グローバルID移行済みのDBでは、file_idをAUTOINCREMENTに任せず、
        compute_file_id(volume_guid, subpath, rel_path)で計算してから挿入する
        (volume_guid/subpathはdrive_idから解決する)。register_driveと同様、
        既存行との衝突時のみsaltを変えて再計算する。未移行のDBでは従来どおり
        AUTOINCREMENTに任せる(基本設計書21.3章・21.5章)。"""
    def update_feature_result(self, file_id: int, phash: str, width: int,
                               height: int, exif: dict) -> None: ...
    def update_caption(self, file_id: int, caption: str, model_name: str) -> None:
        """[基本設計書22章、Phase6] VLMが生成した日本語説明文をfiles.caption_ja/
        caption_model/caption_generated_atへ保存する。update_feature_resultと同じ
        パターン。files_caption_fts(下記)への反映はDBトリガー任せで、ここでは
        明示的に行わない。"""
    def _backfill_caption_fts(self) -> None:
        """[Rev.28、既存行がある状態からの移行バグ修正] __init__()から呼ぶ。
        files_caption_ftsを既存DBに`CREATE VIRTUAL TABLE IF NOT EXISTS`で追加
        しただけでは、既存行が索引側(files_caption_fts_data等)へ反映されない。
        この状態でfiles_caption_auトリガーが未索引行に対して'delete'コマンドを
        発行すると、FTS5が内部不整合を検出してsqlite3.DatabaseError: database
        disk image is malformedになる(実ディスク破損ではない)。schema_metaの
        'caption_fts_backfilled'フラグで一度だけ全件を索引へ反映する。"""
    @dataclass
    class ResolvedFile:
        """resolve_original_fileの戻り値。errorが設定されている場合、
        full_path/file_nameのどちらか・両方がNoneになることがある。"""
        full_path: Path | None
        file_name: str | None
        drive_label: str | None
        error: str | None  # None(成功)|"not_found"|"drive_not_connected"|"missing"
    def resolve_original_file(self, file_id: int) -> ResolvedFile:
        """[Phase6で切り出し] file_idから元ファイルの実パスを解決する。従来は
        imgdb_gui/server.pyの_resolve_original_file()にのみ実装されていた
        (「フルサイズを開く」「ダウンロード」用)ロジックを、CLIの`describe`
        コマンド(8.8章・10.1章)からも使えるようMetadataDB側へ切り出した。
        GUI側はHTTPExceptionへ、CLI側は終了コード+メッセージへ、それぞれ
        errorの値を見て変換する(重複を排除しつつ、呼び出し側ごとの表現は
        自由に保つ)。"""
    def set_status(self, file_id: int, status: str) -> None:
        """status='active'に遷移する場合はmissing_sinceをNULLへクリアする。
        status='missing'に遷移する場合はmissing_sinceを現在時刻で上書きする
        (過去の古い値を残さない)。"""
    def sweep_missing(self, drive_id: int, root: Path) -> int:
        """今回のスキャン対象だったdrive_id配下で、DB上activeな各行について
        (root / rel_path).exists() を直接確認し、存在しないものをmissingへ
        遷移させる。件数を返す。『今回のスキャンで歩いたパスの集合』を
        メモリに保持してそれとの比較で判定する方式は採らない(大規模ドライブ
        では集合自体が数百MB規模になり、かつ拡張子フィルタ等でスキップした
        ファイルを誤ってmissingと判定しうる間接的な代用指標になるため)。
        ディスク上の実在を直接確認する本方式はメモリを使わず、意味的にも
        正確である。"""
    def start_scan_session(self, drive_id: int, scan_type: str) -> int: ...
    def update_scan_counters(self, session_id: int, **deltas: int) -> None: ...
    def finish_scan_session(self, session_id: int, status: str,
                             error_message: str | None = None) -> None: ...
```

### 8.3 scan/walker.py, diff.py, session.py

```python
class DiffResult(Enum):
    UNCHANGED = auto()   # size/mtime完全一致 -> HDD読込なしでスキップ
    NEW = auto()
    TOUCHED = auto()     # mtimeのみ変化、content_hash再確認が必要
    MODIFIED = auto()    # content_hashも変化、フル再処理

def classify(existing: FileRecord | None,
             stat: os.stat_result) -> DiffResult: ...

def walk_drive(root: Path) -> Iterator[tuple[str, os.stat_result]]:
    """rel_path('/'正規化)とstatを返す。シンボリックリンク・ジャンクションは辿らない。"""

def count_files_background(root: Path, stop: threading.Event) -> "Thread":
    """walk_drive(root)で対象ファイル数を数え、約1秒ごとにscan_sessions.files_totalを
    更新するバックグラウンドスレッドを起動する。スキャン本体の処理開始を待たせない
    (10.2章)。stopがsetされたら(スキャン本体の中断・完了・失敗のいずれでも)停止する。"""

def handle_diff(existing: FileRecord | None, stat: os.stat_result,
                 db: MetadataDB) -> DiffResult:
    """classify()の結果に応じた呼び出し側ロジックを明示する。これが抜けていると
    『一度missingになったファイルが再検出されてもactiveに戻らない』というバグになる。"""
    result = classify(existing, stat)
    if existing is not None and existing.status == 'missing' and \
       result != DiffResult.NEW:
        db.set_status(existing.file_id, 'active')  # missing_sinceも自動クリア
    return result
```

### 8.4 pipeline/*(queues.py, reader.py, features.py, embedding.py, writer.py)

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
    """clip_input(約600KB/枚のテンソル)は保持しない軽量な構造にする。
    Writerはclip_inputを一切使わないため、Writerへ渡すキューまで運ぶと
    メモリを無駄に専有する。"""
    raw: RawItem; content_hash: str; thumbnail: bytes
    phash: str; width: int; height: int; exif: dict
    skip_embedding: bool; vector: np.ndarray | None

def reader_loop(q_in: Queue[RawItem], q_out: Queue[bytes]) -> None: ...
def feature_worker(q_in: Queue[bytes], q_out: Queue[FeatureItem]) -> None: ...

def embedding_worker(q_in: Queue[FeatureItem], q_out: Queue[EmbeddedItem],
                      cfg: ClipConfig, model, preprocess) -> None:
    """モデルは呼び出し側がload_and_warmup(cfg)(8.1章)で事前にロードした
    ものを渡す(パイプライン起動前に同期的にロードすることで、GPU不可等の
    致命的エラーをHDD読込開始前に検出できる、9章)。バッチ(cfg.batch_size件
    または cfg.max_wait_ms、いずれか早い方)でGPU推論し、ベクトル計算後は
    FeatureItem.clip_inputへの参照を保持せず破棄し、EmbeddedItemには
    残りのフィールドのみを積んでq_outへ渡す。"""

def writer_loop(q_in: Queue[EmbeddedItem], meta_db: MetadataDB,
                thumb_db: ThumbnailDB, index: VectorIndexBackend,
                session_id: int) -> None:
    """6章の書込順序(① thumbnails.db(content_hashキー) -> ② metadata.db
    -> ③ faiss+WAL)を厳守する。併せてscan_sessionsの進捗カウンタ
    (files_seen/files_added/files_updated/files_skipped)を更新する。
    このカウンタが10.2章の進捗表示(人間向け1行表示・機械向けポーリング)の
    唯一のデータソースとなる。faissインデックスの永続化(チェックポイント)は
    8.1章のvector_index.checkpointの閾値に従って間引いて行う。"""
```

### 8.5 vectorindex/*(backend protocol + 移行)

```python
class VectorIndexBackend(Protocol):
    def add(self, ids: np.ndarray, vectors: np.ndarray) -> None: ...
    def search(self, query: np.ndarray, k: int
               ) -> tuple[np.ndarray, np.ndarray]: ...  # (ids, scores)
    def remove(self, ids: np.ndarray) -> None: ...
    def iter_reconstruct(self, batch_size: int
                          ) -> Iterator[tuple[np.ndarray, np.ndarray]]:
        """全件をbatch_size単位のチャンクに分けて返すイテレータ(移行処理の
        ピークメモリを抑えるため)。各チャンクのベクトル取得はfaissの
        reconstruct_batch()(id配列を渡して一括復元)を使う。1件ずつ
        reconstruct()をPythonループで呼ぶ方式は使わない(Flat/HNSWの
        IndexIDMap2、IVF-PQのDirectMap.Hashtableのいずれでも
        reconstruct_batch()が正しく動くことを確認済み)。"""
    def save(self, path: Path) -> None: ...   # tmpに書いてos.replaceでアトミック置換
    def load(self, path: Path) -> None: ...
    @property
    def count(self) -> int: ...
```

移行手順(migrate関数、基本設計13章の閾値に基づき呼び出される):

```mermaid
flowchart TD
    S1["① 新バックエンド作成<br/>(IVF-PQならサンプルでtrain()を先に実行)"] --> S2
    S2["② iter_reconstruct(chunk_size)で<br/>チャンク単位に取得"] --> S3
    S3["③ 新バックエンドへチャンクごとにadd()"] --> S4{"全チャンク<br/>処理済み?"}
    S4 -- No --> S2
    S4 -- Yes --> S5["④ .building として保存→検証<br/>(件数一致のみ。サンプルクエリ比較はテスト工程で別途行う、13章)"]
    S5 --> S6["⑤ os.replaceでアトミック切替<br/>旧indexは.bakとして1世代保持"]
```

`vector_index.migrate_chunk_size`(config.yaml、既定10万件)単位でチャンク処理することで、ピークメモリを再構築配列1チャンク分(約200MB)程度に抑える。

### 8.6 search/*

```python
@dataclass
class SearchQuery:
    vector: np.ndarray | None = None
    phash: str | None = None
    meta_filters: dict | None = None   # date_from/date_to, camera, drive_label, name_like,
                                       # caption_like(基本設計書22章、Phase6)、
                                       # width/height/size(各値はcli.py _parse_range_exprの
                                       # 戻り値{"op1","val1","logic","op2","val2"}、10.1章参照)
    top_k: int = 30

@dataclass
class SearchResult:
    """--format jsonで出力する構造化結果の単位(10.3章)。GUIラッパー
    (ImageDB_GUI_Design.md)がサムネイルグリッドを描画する際、このまま画面に
    表示する最小限のフィールドのみ持つ(サムネイル本体のバイト列は含まない。
    GUIはcontent_hashをキーにthumbnails.dbを直接読む、6章参照)。"""
    file_id: int
    canonical_file_id: int          # 自分がcanonicalならfile_idと同値
    content_hash: str
    score: float | None             # metric別の意味は下表参照。search metaではNone
    metric: str                     # "cosine_similarity" | "hamming_distance" | "none"
    rel_path: str
    drive_label: str
    drive_id: int
    exif_taken_at: str | None
    width: int | None
    height: int | None
    size_bytes: int
    duplicate_count: int            # 同一content_hashを持つ他行の数(0なら重複無し)
    full_path: str | None           # 該当ドライブ/フォルダが接続中でなければNone(Rev.26、
                                     # MetadataDB.resolve_full_path()。drive_label_cache等と同様
                                     # 検索1回あたりでキャッシュしてN+1問い合わせを避ける)
    caption_ja: str | None          # VLMで生成済みの日本語説明文。未生成ならNone(22章、Phase6)

def run_vector_search(q: SearchQuery, index: VectorIndexBackend,
                       meta_db: MetadataDB) -> list[SearchResult]:
    """k_over = max(top_k*16, 500) で検索し、meta_filtersでpost-filterしてスコア順にtop_k件。
    q.vectorは検索前に必ずL2正規化すること。IndexFlatIP/HNSWは内積をコサイン類似度として
    扱う前提のため、クエリ側が未正規化だとスコアの意味が崩れる(インデックス側は
    投入時に正規化済み)。結果変換(_to_result)はdrive_label・duplicate_countを
    検索1回あたりでキャッシュし、同一drive_id/canonical_idに対するSQL再発行
    (N+1問い合わせ)を避ける。"""
def run_phash_search(q: SearchQuery, meta_db: MetadataDB,
                      max_distance: int = 8) -> list[SearchResult]:
    """Hamming距離の計算はnp.unpackbits/np.count_nonzeroで全件を一括ベクトル化する
    (1行ずつPythonループで比較する方式は使わない)。"""
def _range_condition(column: str, cond: dict | None) -> tuple[str | None, list]:
    """幅・高さ・ファイルサイズ用。cond(_parse_range_exprの戻り値)が無ければ
    (None, [])。logicが無ければop1/val1のみのSQL条件、"and"なら両方を満たす行
    (範囲の内側)、"or"ならいずれかを満たす行(範囲の外側。andだけでは表現できない
    ため、以上/以下をプルダウンの選択肢にした上でorも選べるようにした)。"""
def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]:
    """ファイル名/パスのname_like検索はfiles_fts(FTS5)をMATCHで使い、SQL側で
    top_k件にLIMITする(全件取得してからPython側で切り詰める方式は使わない)。
    name_likeを含むすべてのmeta_filtersはANDで組み合わせられる(Rev.26以前は
    name_like指定時に他の項目が無視される不具合があった)。width/height/sizeは
    それぞれ_range_condition()を介して別次元同士はAND、同じ次元内の2条件は
    cond["logic"]どおりAND/ORで結合する。
    caption_like(22章、Phase6)はfiles_caption_fts(trigram)をMATCHで使うが、
    クエリが3文字未満の場合はtrigramの仕様上常に0件になるため、f.caption_ja LIKE
    '%...%'へフォールバックする(この場合に限りFTSのマッチ順ではなく撮影日時の
    新しい順になる)。"""

def embed_query_text(text: str, cfg: ClipConfig) -> np.ndarray: ...
def embed_query_image(path: Path, cfg: ClipConfig) -> np.ndarray:
    """いずれもload_clip_model(cfg)(8.1章)経由でモデルを取得する。
    device="cuda"指定でGPU不可ならここでGpuNotAvailableErrorが発生する(9章)。
    search text/image/similarコマンドでのみ呼ばれ、search dup(pHashのみ)・
    search metaでは呼ばれない。"""
```

### 8.7 ops/*(volume.py, maintenance.py, backup.py, lock.py, relocate.py, share.py, idmigrate.py, licenses.py)

「外部ツールを含めて一貫してCLIとして動作するか」という要件に基づくモジュール群。いずれも標準入力を読まず(対話的プロンプトなし)、スクリプト/タスクスケジューラからの無人実行と対話シェルからの実行が完全に同一の挙動になるようにする。

```python
# ops/volume.py
def get_volume_guid(drive_letter: str) -> str | None:
    """ctypes経由でkernel32.GetVolumeNameForVolumeMountPointWを呼び、
    \\\\?\\Volume{GUID}\\ 形式の文字列を返す。追加パッケージ(pywin32等)は不要、
    管理者権限も不要。対象ドライブが存在しない場合はNoneを返す。"""

def list_mounted_drives() -> dict[str, str]:
    """A:~Z:を走査し、{ドライブレター: volume_guid} の辞書を返す
    (未使用のレターはスキップ)。MetadataDB.resolve_drive_root()から呼ばれる。"""
```

```python
# ops/maintenance.py
def review_missing(db: MetadataDB, retention_days: int,
                    fmt: Literal["table", "json"] = "table") -> list[FileRecord]:
    """status='missing' かつ missing_since <= now - retention_days の行を列挙するだけ。
    読み取りのみで、状態を変更しない(maintenance review-missingの実体)。"""

def confirm_delete(db: MetadataDB, thumb_db: ThumbnailDB,
                    index: VectorIndexBackend, *,
                    file_ids: list[int] | None, all_reviewed: bool,
                    retention_days: int, execute: bool) -> list[int]:
    """7章のdelete_file()を対象行に適用する。execute=False(既定、--yes未指定時)は
    対象になる行の一覧を返すだけで何も変更しない(dry-run)。execute=Trueの時のみ
    実際にdeletedへ遷移させる。標準入力からの対話確認は行わない。
    実際の適用は500件単位のチャンクに分け、チャンク内のDB書込みを1トランザクション・
    ベクトル削除を1回のバッチ呼び出しにまとめて、チャンクの境界でのみ確定させる
    (1件ごとに個別コミット・個別ベクトル削除を行うと大量ファイルのドライブで
    著しく遅くなるため)。delete_file()自体が再実行に対して安全(7章)なため、
    チャンクの途中で中断しても、同じ操作を再実行するだけで安全に完了できる
    (クラッシュ時の再処理範囲は最大1チャンク分に限られる)。"""

def delete_drive(db: MetadataDB, thumb_db: ThumbnailDB, index: VectorIndexBackend,
                  drive_id: int, execute: bool) -> dict:
    """drives deleteの実体。execute=False(既定)はdry-runで対象ファイル数だけを
    返す。execute=True時は対象ファイルをconfirm_deleteと同じチャンク処理で
    delete_file()に通したうえで、MetadataDB.purge_drive(drive_id)でfiles/
    scan_sessions/drivesの当該行を物理的に削除する。他ドライブの重複ファイルが
    このドライブのcanonical行を参照していた場合も、delete_file()の資産ロスト
    防止ロジック(7章)がそのまま働き、該当ファイルの資産(サムネ/embedding)は
    失われない。"""
```

```python
# ops/backup.py
def run_backup(cfg: AppConfig, dest: Path,
                tier: Literal[1, 2, "all"] = 1) -> BackupResult:
    """Tier1: metadata.dbを `VACUUM INTO <dest>\\metadata.db.tmp` でコピーし、
    成功後に`os.replace`で`<dest>\\metadata.db`へアトミックに置き換える。
    移行先パスは`VACUUM INTO ?`のバインドパラメータとして渡す(文字列への
    直接埋め込みはしない。パスにシングルクオートを含む場合にSQL構文が
    壊れるため)。index/の現行スナップショット(*.faiss、os.replaceで常に
    アトミックに書かれているためコピー時点の状態がそのまま一貫した
    スナップショットになる)とvectors.walも、同様にdest側の`.tmp`名へ
    コピーしてから`os.replace`でdestへ置き換える。Tier2(tier=2 または
    "all"): thumbnails.dbも同様の手順でコピーする。
    VACUUM INTOはSQLite標準のオンラインバックアップ機構で、排他ロックが
    不要なため、スキャン実行中でも整合性のあるコピーが取れる(基本設計書14章)。

    VACUUM INTOは出力先ファイルが既に存在すると即座にエラーになる仕様のため、
    実行開始時に同名の`.tmp`ファイルが残っていれば(前回の中断の痕跡として)
    無条件に削除してからVACUUM INTOし直す。これにより、どのような理由
    (正常終了後の再実行・Ctrl+C・クラッシュ・タスクスケジューラ実行中の
    スリープ等)でも次回実行は必ず成功する。`os.replace`による置き換えの
    直前までは、destに残っている前回の正常なバックアップファイルは
    一切変更されないため、今回の実行が失敗しても前回分は失われない。"""
```

```python
# ops/share.py(基本設計書21章。実装済み)
def publish_share(cfg: AppConfig, dest: Path) -> ShareResult:
    """`imgdb share publish --dest <dest>`の実体。`dest`配下に、`cfg.ssd_root`と
    同一のディレクトリ構成(`db/metadata.db`・`db/thumbnails.db`・`index/`)で
    スナップショットをアトミックに書き出す。閲覧者はこの`dest`をそのまま
    `paths.ssd_root`に指定した`sharing.mode: "readonly"`のconfig.yamlを
    用意するだけで閲覧できる(AppConfigのパス解決プロパティは無改修)。

    run_backup()(本章)と同じ`_vacuum_into_atomic`/`_copy_atomic`ヘルパーを
    再利用し、個々のファイルはVACUUM INTO(metadata.db/thumbnails.db)または
    tmp名へのコピー+`os.replace`(index/配下、`imgdb.lock`を除く)でアトミックに
    置き換える。run_backup()と同様にVACUUM INTOは排他ロックを要求しないため、
    scan実行中でも整合性のあるスナップショットを公開できる(本章のrun_backup
    docstring、基本設計書14章)。

    run_backup()とは目的・出力先のディレクトリ構成が異なる独立したコマンドで
    ある。run_backup()はdest直下にフラットに書き出す(災害対策用バックアップ、
    `dest`をそのまま`ssd_root`として開くことは想定しない)のに対し、
    publish_share()は`dest/db/...`・`dest/index/...`という`ssd_root`と
    同一レイアウトで書き出す(共有先をそのまま開けることを想定する)。
    この違いにより、既存のrun_backup()の出力形式・タスクスケジューラでの
    週次運用には一切影響を与えない。

    cfg.sharing.mode == "owner"の場合はここで説明したとおりの単純な上書き公開
    のみを行う。cfg.sharing.mode == "collaborative"の場合は、公開前に
    check_and_merge()(下記)による差分計算・競合検知・自動マージ/部分除外判定を
    行い、claim_seq()(下記)による版番号の確保を経て書き出す(21.4章)。
    "readonly"の場合は呼び出し側(cli.py)が実行前にReadOnlyModeError(9章)で
    拒否するため、この関数自体には到達しない。

    既知の限界(基本設計書21.5章): `db/metadata.db`・`db/thumbnails.db`・
    `index/`の複数ファイルを横断したアトミック性は持たない(個々のファイルは
    アトミックに置き換わるが、複数ファイル全体としては一瞬だけ新旧が混在する
    可能性がある)。クラウド同期フォルダ上でのこの限界への対応は運用上の
    注意に留める(コードでは解決しない、基本設計書21.5章)。"""

def checkout_share(cfg: AppConfig, config_path: Path, dest: Path) -> CheckoutResult:
    """`imgdb share checkout --dest <dest>`の実体(`"collaborative"`モードの
    初回セットアップ)。`dest`配下の現在のスナップショットをローカルの
    `cfg.ssd_root`へコピーし、`dest/history/`(下記ShareHistory)の現在の
    最大版番号を`sync_state.base_seq`としてmetadata.dbへ記録する。同時に
    現在の`files`/`drives`の内容を`checkout_baseline_files`/
    `checkout_baseline_drives`(8.1章)へ保存する(公開直前の差分計算に使う、
    下記check_and_merge)。同時に`config_path`(呼び出し元が使っているconfig.yaml
    自身のパス。実行中の`cfg`オブジェクトを書き戻すのではなく、`write_config`で
    そのファイルへ`sharing.mode="collaborative"`・`sharing.shared_dest=dest`を
    明示的に書き込む)を書き換える。

    `dest/history/`がまだ存在しない場合(そのdestへの最初の参加者)も
    特別扱いはしない。base_seq=0とみなし、ローカルの既存DBをそのまま
    下記claim_seq(dest, 1, entry)の対象としてpublish_share()と全く同じ経路で
    版番号1の確保を試みる。これにより、複数人がほぼ同時に同じ空のdestへ
    チェックアウトを試みても、実際に版番号1を確保できるのは一方だけになる
    (「履歴が無いことの確認」と「自分が最初を名乗る」の間にアトミック性が
    無い、という21.2章でクラウド同期ベースのセマフォ方式を排除した理由と
    同種のレースが、チェックアウトの入口にだけ特別扱いとして残ることを
    避ける)。claim_seqが失敗した場合(他の参加者が先に版番号1を確保した
    場合)は、その時点の最新スナップショットを土台としてコピーをやり直す。

    事前条件: ローカルDBが21.3章のグローバルID(file_id/drive_id)へ既に
    移行済みであること(未移行の場合はConfigErrorで拒否し、先に
    `imgdb maintenance migrate-ids`の実行を案内する)。"""

@dataclass
class ShareHistoryEntry:
    seq: int                       # 公開の版番号(1から始まる連番)。history/<seq>.jsonのファイル名と一致
    base_seq: int                  # この公開時点での土台の版番号
    publisher_id: str              # 公開したプロファイルのsync_state.publisher_id
    published_at: str              # ISO8601(参考情報。タイブレークの基準には使わない、下記)
    added_content_hashes: list[str]     # 新規追加されたファイルのcontent_hash
    changed_content_hashes: list[str]   # 状態が変化した既存ファイルのcontent_hash
    added_drive_guids: list[str]        # 新規登録されたドライブのvolume_guid

@dataclass
class MergeDecision:
    action: Literal["publish", "merge", "partial_merge"]
    conflicting_hashes: list[str] = field(default_factory=list)
    remaining_empty: bool = False
    claimed_seq: int | None = None     # claim_seq成功時のみ意味を持つ
    # claim_seq成功時に実際に公開する対象。呼び出し元(publish_share)が
    # 再度diffを取り直さずに済むようここへ乗せる。
    publish_file_ids: list[int] = field(default_factory=list)
    publish_drive_ids: list[int] = field(default_factory=list)

@dataclass
class ShareResult:
    dest: Path
    conflicting_hashes: list[str]   # partial_mergeで除外された分
    nothing_published: bool         # partial_mergeでremaining_empty=Trueだった場合True
    invalidated: bool               # claim_seq成功後の再確認で自分の書き込みが無効化された場合True

@dataclass
class CheckoutResult:
    dest: Path
    seq: int   # チェックアウトした時点のsync_state.base_seq

def claim_seq(dest: Path, seq: int, entry: ShareHistoryEntry) -> bool:
    """`dest/history/<seq:07d>.json`を排他的に新規作成する。`os.open(path,
    os.O_CREAT | os.O_EXCL | os.O_WRONLY)`による直接のファイル作成を使う
    (一時ファイルへ書いてから対象ファイル名への`os.replace`を試みる方式は
    **不採用**: renameは「既に存在すれば上書きせず失敗する」という排他性
    そのものを保証しないため、ここで必要な「ちょうど1人だけが成功する」
    保証にはならない。`O_CREAT|O_EXCL`による新規作成だけがこの保証を持つ)。
    既に同名のファイルが存在する場合は`FileExistsError`を捕捉してFalseを返す。
    成功時はTrue(版番号`seq`の確保に成功)を返す。

    公開履歴を単一の追記ログではなく版番号ごとの個別ファイルにしているのは、
    この関数1つに「版番号を名乗る」という操作をアトミックな新規作成として
    一本化するためである。`publish_share()`の通常の公開・自動マージの再試行、
    および`checkout_share()`の初回ブートストラップ(版番号1の確保)は、
    いずれも例外扱いの経路を持たず、この関数だけを通じて版番号を確保する。

    NAS/SMB等の本物の共有ファイルシステムでは、ファイル作成の成否がそのまま
    確定的な競合判定になる。クラウド同期フォルダは結果整合のため、2つの
    作成が一時的に両方成功したように見える(同期時に競合コピーとして分岐する)
    余地が残る。この残存ケースは`check_and_merge()`側の再確認ロジック
    (下記)で扱う。"""

def check_and_merge(cfg: AppConfig, dest: Path) -> MergeDecision:
    """`"collaborative"`モードのpublish_share()が公開直前に呼ぶ。

    **差分計算**: ローカルの現在の`files`/`drives`テーブルと、チェックアウト/
    前回公開成功時に保存した`checkout_baseline_files`/`checkout_baseline_drives`
    (8.1章)を比較し、`added_content_hashes`/`changed_content_hashes`/
    `added_drive_guids`を求める。スキャンによる追加だけでなく、
    `confirm-delete`による状態変化やcanonical委譲も同じ比較で等しく捕捉できる
    (`scan_sessions`の集計はこれらを網羅できないため不採用、基本設計書21.4章)。

    `dest/history/`を読み、`sync_state.base_seq`より新しいエントリが無ければ
    `claim_seq(dest, base_seq+1, entry)`を試みる。成功すれば
    `MergeDecision(action="publish")`を返す。

    claim_seqが失敗した場合、またはチェック時点で既に新しいエントリが
    あった場合は、新しいエントリ群の`added_content_hashes`/
    `changed_content_hashes`/`added_drive_guids`の和集合と自分の差分を比較する。
    - 重なりが無ければ`MergeDecision(action="merge")`(21.3章のグローバルID
      により、IDの振り直しなしに新しいtipのスナップショットへ自分の新規行を
      そのまま合算できる)
    - 重なりがあれば、重なった`content_hash`集合(`conflicting_hashes`)**だけ**
      を自分の差分から除外し、`MergeDecision(action="partial_merge",
      conflicting_hashes=[...])`を返す。除外後に残る差分が無い(自分の差分の
      全部が重なっていた)場合は`MergeDecision(action="partial_merge",
      conflicting_hashes=[...], remaining_empty=True)`を返し、公開するものが
      無いことを呼び出し側に伝える(21.4章2項)

    publish_share()は"publish"/"merge"/"partial_merge"(remaining_emptyでない
    場合)のいずれでも、除外分を除いた差分を新しい版番号でclaim_seqする。
    claim_seqが成功した場合でも、`cfg.sharing.publish_recheck_delay_seconds`
    (既定10秒、8.1章)待った後に同じ`seq`のファイルをもう一度読み直し、
    自分が書いた内容と異なっていれば(クラウド同期フォルダがこの間に競合コピーを
    生成した場合)、**`publisher_id`の文字列比較のような決定的な基準**
    (`published_at`のようなウォールクロックには依存しない)でどちらを有効とするか
    機械的に決める。負けた側は何も変更せず終了し、次回の`check_and_merge()`
    呼び出しで新しいtipを土台として上記のmerge/partial_merge判定を再実行する。
    "partial_merge"かつ`remaining_empty=True`の場合は何も書き出さず、
    `sync_state`も更新しない(除外された`conflicting_hashes`のみを呼び出し元
    経由で利用者へ伝える)。"""

def _write_merged_snapshot(cfg: AppConfig, dest: Path, decision: MergeDecision) -> None:
    """collaborativeモードでの実際の書き出し処理(「スクラッチマージ」)。
    claim_seqで版番号を確保した**後**、check_and_mergeが求めた公開対象
    (`decision.publish_file_ids`/`publish_drive_ids`)をdestへ実際に合成する。

    手順: ①一時ディレクトリへ`dest`の現行スナップショット(claim_seq成功時点の
    もの)をコピーする(台本)。②公開対象のdrive行・file行を、ローカルDBから
    読み出して台本のmetadata.dbへ`INSERT OR REPLACE`で upsert する(file_idは
    21.3章のグローバルIDのため、どちらの側の値で上書きしても同じ行を指す。
    重複行の`canonical_file_id`がFOREIGN KEYでcanonical行を参照するため、
    canonical行(`canonical_file_id IS NULL`)を先に挿入する)。③公開対象の
    canonical行のうち`vector_synced`なものについて、サムネイルをローカルの
    thumbnails.dbから読み出して台本へコピーする。④同じ対象について、
    ローカルのfaissインデックスから`iter_reconstruct`でベクトルを取り出し、
    台本のインデックスに対して`remove`してから`add`する(既に同じidがあれば
    先に消すことで、同じ内容を複数回publishしても冪等になる)。⑤台本を
    `dest/db/...`・`dest/index/...`へ(run_backup/publish_shareの単純公開と
    同じ`_vacuum_into_atomic`/`_copy_atomic`で)書き戻す。

    台本を経由するのは、`dest`の現行スナップショットを直接書き換えると、
    途中でクラッシュした場合に他の参加者が読む`dest`自体が壊れた状態になり
    得るため(台本側で問題が起きても`dest`は無傷のまま)。"""

def _rewrite_index_file_path(metadata_db_path: Path, new_index_dir: Path) -> None:
    """`vector_index_state.index_file_path`(8.1章)は絶対パスで保存されており、
    元のマシン/ディレクトリ構成に依存する。`publish_share`・`checkout_share`・
    `_write_merged_snapshot`がmetadata.dbをあるディレクトリから別のディレクトリへ
    コピーした直後に必ず呼び、コピー先の`index_file_path`をそのコピー先の
    `index/`配下を指すよう書き換える(ファイル名部分は変えない)。これにより、
    `publish_share`のdocstringにある「閲覧者は`dest`をそのまま`paths.ssd_root`に
    指定するだけでよい」という前提が、インデックスのパス不整合で壊れることを防ぐ。"""
```

```python
# ops/idmigrate.py(基本設計書21.3章。実装済み)
def migrate_ids(cfg: AppConfig) -> IdMigrationResult:
    """`imgdb maintenance migrate-ids`の実体。既存のローカル連番ID
    (`files.file_id`・`drives.drive_id`、いずれも`INTEGER PRIMARY KEY
    AUTOINCREMENT`)を、21.3章のグローバルID(`drives.volume_guid`+`subpath`、
    `files`は`volume_guid`+`subpath`+`rel_path`から決定的に計算した64bit値)へ
    付け替える1回限りの移行処理。再スキャンは行わない。

    手順: ①drives・filesの全行を読み、db/metadata.pyの`compute_drive_id`/
    `compute_file_id`(8.2章。衝突検出時のsalt再計算を含む、以後の通常運用で
    `register_drive`/`insert_file`が使うのと同じ共通関数)で新IDを計算して
    旧ID→新IDの対応表を作る。②新しい
    metadata.dbを別ファイルとして構築し、`files.drive_id`・
    `files.canonical_file_id`等の参照を対応表に従って付け替える。
    `canonical_file_id`の選定も、発見順ではなく「同じcontent_hashを持つ
    候補群の中で新file_idが最小」という決定的な基準へ再計算する(21.3章)。
    ③faissインデックスの全ベクトルを`iter_reconstruct`で読み出し、
    対応表で変換したIDで新しいインデックスへ`add_with_ids`し直す
    (`index migrate`(8.5章)のバックエンド移行と同じ「全件読み出し→
    新IDで入れ直し」の手順を再利用する)。読み出しの**前**に、旧`vectors.wal`
    (直前の`scan`がインデックスのチェックポイント前に中断していた場合に
    備える書き込み先行ログ。`scan/runner.py`は次回`scan`開始時にのみこれを
    再生するため、`scan`より前に`migrate-ids`が実行されるとこれを見逃す)を
    まず旧インデックスへ再生してから`iter_reconstruct`する。これにより
    未チェックポイント分のベクトルも移行対象へ確実に含まれる。新インデックス
    への切替が成功した後、旧`vectors.wal`は空に戻す(その内容は新インデックス
    へ既に取り込まれているため、残しておくと次回`scan`起動時のWAL再生で
    旧IDのベクトルを誤って追加してしまう)。④`thumbnails.db`は`content_hash`
    キーのため変更しない。
    ⑤検証(新DBの行数・検索結果が旧DBと一致することを確認)後、
    `os.replace`で新metadata.db・新インデックスへ原子的に切り替える。

    `ops/lock.py`の排他ロックを処理開始時に取得する(構造を書き換える操作
    のため)。検証に失敗した場合は旧DB・旧インデックスを一切変更せず終了する
    (config relocate-ssdと同様の「検証成功時のみ切替、失敗時は移行元が無傷」
    という安全性、8.6章)。"""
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
    """`imgdb licenses`の実体。現在のPython環境(imgdbを実行している仮想環境)に
    インストール済みの全パッケージ(imgdb自身は除く)を対象に、名前・版数・
    ライセンス種別を列挙する。一覧をソースコード中に決め打ちで持たず、
    `importlib.metadata`経由で実行時に都度取得する(依存関係が更新されても
    記載が古くなったり漏れたりしない)。pyproject.tomlの直接の依存関係に
    限定しないのは、そこに書かれていない間接的な依存先(torch・numpy等)も
    実際にimgdbの実行時に読み込まれ、そのライセンスを同じく順守すべきため。
    ライセンス種別はLicense-Expression(PEP 639)・Classifier・Licenseフィールドの
    優先順で取得を試み、いずれも機械可読な形で得られない場合は「不明」とする
    (Licenseフィールドに著作権表示全文が埋め込まれているだけのパッケージがあり、
    それをそのまま出すのは実用的でないため、短い場合はそのまま、長い場合は
    1行目のみを「推定」として使う)。"""
```

```python
# ops/lock.py
@contextmanager
def acquire_exclusive_lock(ssd_root: Path) -> Iterator[None]:
    """scan / index migrate / maintenance confirm-delete(execute=Trueの時のみ) /
    drives delete(--yesの時のみ) / config relocate-ssd が処理開始前に呼ぶ。
    <ssd_root>\\imgdb.lock に対しOSレベルの排他ロック(Windowsではmsvcrt.locking。
    ファイルの『存在』ではなくOSが管理するファイルハンドルの状態そのもの)を
    無待機で取得する。既に他プロセスがロックを保持している場合は待たず即座に
    AlreadyRunningErrorを発生させる(9章)。with文を抜ける(正常終了・例外の
    いずれでも)とロックを解放する。プロセスが強制終了・クラッシュした場合も
    OSがプロセス終了時にファイルハンドルを回収してロックを解放するため、
    手動でのロック解除やimgdb.lockファイルの削除は不要(そのファイル自体は
    常に存在してよい無害な0バイトマーカーであり、ロック保持者がいなければ
    単なる空ファイル)。backup run・share publish(基本設計書21章)・
    maintenance gc-thumbnails/check-consistency/review-missing、drives rename、
    各dry-runはfaissインデックス本体を書き換えないため対象外とし、scan実行中
    でも並行実行できる性質(backup run・基本設計書14章)を損なわない。
    一方、share checkout・maintenance migrate-ids(いずれも基本設計書21章)
    はローカルのfaissインデックス本体を書き換えるため、scan等と同様に
    このロックを処理開始前に取得する。"""
```

faissインデックス・`vectors.wal`はSQLiteと異なり複数プロセスからの同時書込みに対する保護を持たない。GUIラッパー(ImageDB_GUI_Design.md)がimgdb CLIを`subprocess`として起動する構成では、GUI自身が強制終了された場合に子プロセスがOSに孤立して残り続け、GUI再起動後にその存在を知る手段が無いまま利用者が新たな書込み操作を開始してしまう恐れがある。本ロックはそのような多重起動を検出してfaissインデックスの破損を防ぐための最終防御であり、GUI側の対策(GUIラッパー設計書のWindows Job Object採用)と合わせて二重に保護する。

```python
# ops/relocate.py
def relocate_ssd_root(cfg: AppConfig, config_path: Path, dest: Path) -> None:
    """`imgdb config relocate-ssd --dest <dest>`の実体。現在の`cfg.ssd_root`配下
    (db/・index/。imgdb.lockは対象外、移行先で新規に生成されるため)を`dest`へ
    丸ごとコピーし、検証後に`config.yaml`の`paths.ssd_root`を`dest`へアトミックに
    切り替える(write_config、8.1章)。処理の全区間、acquire_exclusive_lock
    (cfg.ssd_root)を保持し、同一ssd_rootへのscan/index migrate/
    maintenance confirm-delete/他のrelocate-ssdの多重実行を防ぐ。
    destがcfg.ssd_rootと同一パスの場合は、コピーを試みる前に明確なエラー
    (『移行先が現在のDB保存先と同じです』)で即座に中止する。

    処理順序(いずれの段階で強制終了・クラッシュしても移行元データは無傷):
    ① dest検証: 空であること、または前回中断した移行の痕跡
       (`.imgdb_relocating`または`.imgdb_relocated_ok`マーカー)のみを含むこと。
       それ以外の既存ファイルがあれば利用者の別データを壊さないよう
       RelocationError(9章、終了コード2)で中止する。あわせて空き容量が
       移行元の合計サイズ以上あることを確認する(無ければ同様にRelocationError)。
    ② destに`.imgdb_relocating`マーカーを作成し、移行元を丸ごとファイルコピー
       する。進捗(コピー済み/合計バイト数)は10.2章の人向け1行表示と同様に
       標準エラー出力へ表示するほか、`<dest>\\.imgdb_relocating_progress.json`
       へ1〜2秒ごとに書き出す。GUIはこのJSONファイルを直接読み取ることで、
       scan_sessionsの直接ポーリング(10.2章)と同じやり方で進捗を表示できる
       (CLIの標準出力はパースしない)。
       この区間で中断・強制終了・クラッシュしても①移行元には一切書き込んでいない
       ため無傷、②destに残った不完全なコピーは次回実行時に`.imgdb_relocating`
       マーカーを検出して自動的に消去したうえで最初からやり直す(コピー自体を
       再開可能にする実装は、個人利用で頻度の低い本操作には見合わないと判断し
       採用しない)。
    ③ コピー完了後、dest側のmetadata.db/thumbnails.dbへ`PRAGMA integrity_check`、
       dest側のfaissインデックスを読み込んでvector_countが移行元の
       vector_index_state.vector_countと一致することを確認する。検証に
       失敗した場合はRelocationError(終了コード1)で中止し、config.yamlは
       書き換えない(destはそのまま残して調査できるようにする。移行元も無傷)。
    ④ 検証に成功したら`.imgdb_relocating`を`.imgdb_relocated_ok`へ改名する
       (「destは検証済みで切替待ち」を示す)。この後に強制終了しても、
       次回実行時にこのマーカーを見つけてコピー・検証を省略し⑤から再開できる。
    ⑤ write_config()で`config.yaml`の`paths.ssd_root`をdestへ切り替え、
       `.imgdb_relocated_ok`マーカーを削除する。
    ⑥ ロックを解放して終了する(終了コード0)。移行元フォルダは自動削除しない。
       内容を確認したうえで利用者が手動で削除する想定(CLI取扱説明書参照)。

    **中断ガード**: `Ctrl+C`(SIGINT)を1回受けても即座には中断せず、「中断すると
    次回は最初からコピーをやり直すことになります。本当に中断する場合は10秒以内に
    もう一度Ctrl+Cを押してください」という警告を標準エラー出力へ表示するだけで
    処理を継続する。10秒以内に2回目のSIGINTを受けた場合のみ、現在のコピーを
    中止してdestの不完全なコピーを削除し、終了コード3で終了する。`taskkill /F`・
    クラッシュ・電源断など警告を出す機会が無い終了の場合は、常に「次回は最初から
    やり直し」側(②)の挙動になるだけであり、手動後始末は不要。GUIから呼ぶ場合は
    この二段階SIGINTガードの代わりに、GUI自身が「中断すると最初からやり直しに
    なります。中断しますか?」という確認ダイアログを一度表示したうえでサブプロセス
    へ中断信号を送る(GUIラッパー設計書参照)。"""
```

### 8.8 caption/describe.py(基本設計書22章、Phase6)

```python
def generate_caption(image_path: Path, cfg: VlmConfig) -> str:
    """image_pathの画像についてcfg.promptで指示した日本語説明文を生成する。
    load_vlm_model(cfg)(8.1章)でモデル・プロセッサを取得し、
    processor.apply_chat_template(...)でVLM向けのchat形式入力を組み立て、
    model.generate()で生成する。入力トークン分を除いた生成部分のみをデコードして
    返す。CLIからの単発呼び出し(describe --file-id、10.1章)を想定し、呼び出し
    ごとにモデルをロードする(search text/image/similarコマンドと同じ流儀。
    GUIから都度起動されるdescribeサブプロセスも同様)。頻繁な一括生成が
    将来必要になった場合は、pipeline/embedding.py(8.4章)と同様の常駐ワーカー
    プロセス化を検討するが、本リビジョンでは「選んだ1枚を都度生成」のみに
    スコープを絞り、バッチ生成は対象外とする。"""
```

**VLMの選定**: Qwen2.5-VL/Qwen3-VL(Alibaba, Apache-2.0)は多言語instructionモデルで、日本語プロンプトにも素直に従い、`transformers`での統合が最も成熟している。既定モデルは`Qwen/Qwen3-VL-8B-Instruct`とする。より自然な日本語出力を優先する場合は、日本語ネイティブのVLMであるSarashina2-Vision(SB Intuitions)へ`model.vlm.name`の値だけ変更して切り替えられる(コード側は特定モデルに強く依存しない、`transformers`の`AutoProcessor`/`AutoModelForImageTextToText`相当のAPIで動かす)。GPU VRAM 12〜16GB程度を想定し、既定で`quantization: "int8"`(`transformers`の`BitsAndBytesConfig`経由)にして8B級モデルを載せる。VRAMがさらに厳しい場合は`model.vlm.name`を`Qwen/Qwen3-VL-4B-Instruct`に変更するだけで小さいモデルへ切替できる。

**画像の入力元**: VLMへはCLIPのベクトルを再利用せず、画像ファイルを直接読み込む(CLIPの埋め込みとVLMのキャプション生成は完全に独立した処理)。`describe`コマンドは`MetadataDB.resolve_original_file()`(8.2章)で解決した元ファイルの実パスをそのまま渡す(サムネイル(6章、長辺256px)は使わない。VLMの入力解像度としては低すぎ、説明文の精度が落ちるため)。ドライブ/フォルダが未接続の場合はエラーとし、サムネイルへのフォールバックは行わない。

## 9. エラーハンドリング・ログ仕様

```python
class ImgDBError(Exception): pass
class ConfigError(ImgDBError): pass          # 設定不備、起動時に即終了
class DriveNotFoundError(ImgDBError): pass    # volume_guid未解決、スキャン中止
class CorruptImageError(ImgDBError): pass     # 1ファイル単位、FeatureWorkerが捕捉してスキップ
class IndexMigrationError(ImgDBError): pass   # 移行検証失敗、旧インデックスを維持して中止
class ConsistencyError(ImgDBError): pass      # maintenanceコマンドが検出、非致命的
class GpuNotAvailableError(ImgDBError): pass  # device="cuda"指定だが利用不可。load_clip_model()が発生させる
class AlreadyRunningError(ImgDBError): pass   # 同一ssd_rootへのscan/index migrate/
                                               # maintenance confirm-delete/drives delete/relocate-ssdの多重起動。
                                               # ops.lock.acquire_exclusive_lock()が発生させる
class RelocationError(ImgDBError): pass       # config relocate-ssdの移行先検証失敗
                                               # (空でない/空き容量不足/移行元と同一パス)、
                                               # またはコピー後の整合性検証失敗。ops.relocate.relocate_ssd_root()が発生させる
class ReadOnlyModeError(ImgDBError): pass     # sharing.mode=="readonly"のconfig.yamlに対して
                                               # 書込み系サブコマンドが指定された
                                               # (基本設計書21章)。cli.pyのmain()が発生させる
```

- ロガーはモジュール単位(imgdb.scan, imgdb.pipeline, imgdb.search 等)
- ログファイルはlogs/scan_YYYYMMDD_HHMMSS.log(基本設計7章のディレクトリ構成)、デフォルトINFO、--verboseでDEBUG
- `logging.handlers.RotatingFileHandler`相当でファイルサイズ上限(既定100MB)とバックアップ数(既定3)を設定し、長時間スキャン(累計23〜46時間)でのログ肥大化を防ぐ
- 1ファイル単位の例外(CorruptImageError等)はWARNINGでパスと理由を記録し処理続行
- 致命的例外はERRORでトレースバックを記録し、Writerのバッファをフラッシュしてaborted/failedへ
- `GpuNotAvailableError`はCLIPモデルをロードする直前(load_clip_model()内)でのみ判定する遅延チェック。`drives`/`maintenance`/`backup`/`index status`/`status`等、CLIPを使わないコマンドでは判定自体が行われないため、GPU非搭載機でも支障なく動作する。VLMモデルをロードする直前(load_vlm_model()内、8.1章)でも同じ例外クラスを再利用して同様に判定する(`describe`コマンドでのみ発生する)
- `AlreadyRunningError`は処理開始前(パイプライン起動・インデックス移行・削除実行・移行コピー開始のいずれも始める前)に判定するため、ロック競合時はDB・faissインデックスへの書込みが一切発生しない状態で即座に終了する
- `RelocationError`はコピー開始前(移行先検証)またはコピー完了後(整合性検証)のいずれかの境界でのみ判定し、コピーの最中に判定することはない。いずれの場合も移行元のconfig.yaml・DB・faissインデックスには一切書き込みが発生しない(8.7章のops/relocate.py参照)
- `ReadOnlyModeError`(基本設計書21章)は`main()`がサブコマンドを解析した直後、処理を何も開始する前に一元的に判定する(個々のops/*.pyやハンドラ側では判定しない)。このため、読み取り専用プロファイルに対して書込み系コマンドを実行しても、DB・faissインデックス・config.yamlへの書込みは一切発生しない(終了コード7、10.1章)。`describe`(基本設計書22章、Phase6)は`--write-db`指定時のみ書込み系として扱う(指定無しなら生成結果を表示するだけで、DBは変更しない読み取り専用操作のため)。終了コード6(`AlreadyRunningError`)とは独立した判定であり、両方に該当する状況は起こらない(読み取り専用プロファイルではこれらのコマンド自体が常に即時拒否されるため、ロック取得の機会自体が無い)。`sharing.mode == "collaborative"`はローカルで通常の書込みを行うプロファイルであり、このエラーの対象ではない(`"readonly"`のみが対象)
- `sharing.mode == "collaborative"`を指定したプロファイルのローカルDBが21.3章のグローバルIDへ未移行の場合は、既存の`ConfigError`を再利用して起動直後に拒否する(新しい例外クラスは設けない。「設定と実体の不整合」という点で既存のConfigErrorの用途と同種のため)。`imgdb share publish`が21.4章の判定で競合を検出し、競合した分(`conflicting_hashes`)だけを除外して残りを公開・マージする場合(全てが競合して何も公開するものが無い場合を含む)は、エラーではなく正常な結果(終了コード3、10.1章)として扱う(scanの「一部スキップ」等、既存の終了コード3の用法と揃える)
- `scan`・`config relocate-ssd`はいずれも起動直後に、Windows環境でのみ存在する`signal.SIGBREAK`を`signal.default_int_handler`(`Ctrl+C`=`SIGINT`受信時にPythonが内部で使う、`KeyboardInterrupt`を発生させる標準関数)へ割り当てる。対話シェルから直接実行した場合は何も変わらない(`Ctrl+C`は元からこの経路を通る)。GUIラッパー(`CREATE_NO_WINDOW`+`CREATE_NEW_PROCESS_GROUP`で起動したコンソールを持たないサブプロセス)が`CTRL_BREAK_EVENT`を送った場合も、これにより全く同じ`KeyboardInterrupt`経路(`scan`は8.3章の再開性保証、`config relocate-ssd`は8.7章の二段階ガード)へ合流する。`config relocate-ssd`は`SIGINT`(対話シェルでの誤操作防止、二段階)と`SIGBREAK`(GUIは確認ダイアログを経てから送るため即時)でガードの強さを区別する(8.7章のops/relocate.py参照)
- GUIがCLIサブプロセスを起動する際は、`sys.executable`ではなく`sys._base_executable`(Python 3.12のvenv特有の中継バイナリ=venvlauncherを介さない実体のpython.exe)を直接起動する(`imgdb_gui/pyexec.py`)。`sys.executable`で起動すると中継バイナリがもう1段子プロセスを起動してしまい、`imgdb.cli`本体(≒SIGBREAKハンドラの登録先)が「孫」プロセスになってしまうため、GUIが`CREATE_NEW_PROCESS_GROUP`で直接起動したつもりの「子」プロセスへ`CTRL_BREAK_EVENT`を送っても、実際にSIGBREAKハンドラを持つ孫プロセスには届かない。

## 10. CLI仕様確定版

### 10.0 パッケージング・エントリポイント

`imgdb`を単なるスクリプトではなく、ターミナルから一貫して呼び出せるコマンドとして確定するため、`pyproject.toml`でエントリポイントを定義する。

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

`pip install -e .`(リポジトリルートで実行)で導入すると、Pythonのscriptsディレクトリに`imgdb.exe`相当の実行可能ラッパーが生成され、以後どのディレクトリからでも`imgdb scan ...`のようにコマンドとして実行できる。`python -m imgdb.cli ...`のような呼び出し方に依存しない。

### 10.0.1 config.yamlの探索順序

全サブコマンドに共通する前処理として、`cli.py`の`main()`は起動直後に`sys.stdout.reconfigure(encoding="utf-8")`・`sys.stderr.reconfigure(encoding="utf-8", errors="replace")`を呼んでCLIが常にUTF-8で入出力することを固定し、続いて`config.resolve_config_path()`(8.1章)で以下の優先順位にてconfig.yamlの場所を決定する。

1. `--config <path>`(グローバルオプション、明示指定)
2. 環境変数`IMGDB_CONFIG`
3. カレントディレクトリの`.\config.yaml`
4. いずれにも該当しなければ`ConfigError`を発生させ、終了コード2で即終了する(「`--config`を指定するか、`IMGDB_CONFIG`を設定するか、config.yamlのあるディレクトリで実行してください」という旨のメッセージを表示)

標準入出力をUTF-8に固定する理由: 標準出力が実コンソールではなくパイプ/キャプチャに接続されている場合(GUIラッパー経由の起動は常にこれに該当、`subprocess.run(capture_output=True)`/`subprocess.Popen(stdout=PIPE)`)、PythonはOSのANSIコードページ(日本語環境では`cp932`)を既定の文字コードとして使おうとする。`--format json`はファイルパス等の実データをUnicodeの生の文字として書き出すため、ファイル名にcp932で表現できない文字(ウムラウト・キリル文字等)が1文字でも含まれると`UnicodeEncodeError`で異常終了してしまう。これに対応してGUI側でサブプロセスの出力を読み取る`subprocess.run`/`subprocess.Popen`(`cli_bridge.py`・`jobs.py`)にも明示的に`encoding="utf-8"`を指定する。

### 10.1 サブコマンド一覧

対話的なプロンプト(y/n確認など)は一切使わない。確認が必要な操作(削除・バックアップ)は「一覧表示コマンド」と「実行コマンド(明示フラグ必須)」に分離し、対話シェルからの実行とタスクスケジューラ等からの無人実行が同一の挙動になるようにする。

**グローバルオプション**(サブコマンドの前に指定): `--config <path>`(10.0.1章)、`--verbose`(DEBUGログ)、`--quiet`(10.2章。進捗の1行表示を抑制)、`--lang {en,ja}`(既定`en`。ユーザー向け出力の言語、下記参照)、`--version`、`--help`。

**表示言語(`imgdb/i18n.py`)**: `print()`で出力する進捗・結果メッセージ、および各モジュール(`scan/runner.py`・`ops/*.py`・`vectorindex/migrate.py`・`db/metadata.py`・`config.py`・`ui/html_export.py`)が送出する例外のmessageは、キー付きの辞書(`_MESSAGES: dict[str, dict[str, str]]`、言語ごとの文言)を介して取得する。`main()`はargparseでの解析直後に`set_lang(args.lang)`をプロセスグローバルに一度だけ呼び、以降は`t(key, **kwargs)`で現在の言語の文言を取得する。英語版Windows環境でも素直に動作するよう既定は`en`とした。内部コメント・docstringは翻訳対象としない(ユーザーには表示されないため)。GUIラッパー(`imgdb_gui/app.py`)も同じ`--lang`・同じ`imgdb.i18n`モジュールを使い、GUIが起動するCLIサブプロセスにも同じ`--lang`をそのまま渡す(GUIラッパー設計書6章・10章)。

**出力形式の一般原則**: *読み取り専用の全コマンド*(表に◆で示す)は`--format table|json`を持つ(既定`table`)。操作系コマンド(scan, drives register/rename/delete, maintenance confirm-delete/gc-thumbnails/migrate-ids, backup run, index migrate, config relocate-ssd, share checkout/publish(基本設計書21章))は結果が成否(終了コード)に尽きるため対象外。JSON出力の具体的なスキーマは10.3章で定義する。この原則はGUIラッパー(ImageDB_GUI_Design.md)が標準出力のテキストをパースせずに結果を描画できるようにするため採用した。

| コマンド | 主な引数 | 終了コード |
|---|---|---|
| drives register | --path(ドライブのルート、または任意のフォルダ), --label | 0=成功, 2=パス不正, 7=sharing.mode=="readonly"のプロファイルで実行 |
| drives list ◆ | --format table\|json | 0 |
| drives rename | --drive-id, --label(新しい表示名) | 0=成功, 2=drive_id未登録またはラベル重複, 7=sharing.mode=="readonly"のプロファイルで実行 |
| drives delete | --drive-id, --yes(無指定ならdry-runで対象件数のみ表示), --format table\|json(dry-run・実行結果の件数表示用) | 0=成功(dry-run含む), 2=drive_id未登録, 6=--yes指定時のみ、他の書込み操作が実行中, 7=--yes指定時のみ、sharing.mode=="readonly"のプロファイルで実行 |
| scan --drive &lt;label&gt; または --drive-id &lt;id&gt; | --full(明示フルスキャン), --quiet(進捗1行表示を抑制) | 0=成功, 1=利用者によるCtrl+C中断, 2=--drive/--drive-idが未登録, 3=一部スキップあり, 4=ドライブ/フォルダ未接続, 5=GPU利用不可, 6=他の書込み操作が実行中, 7=sharing.mode=="readonly"のプロファイルで実行 |
| search text/image/similar/dup/meta ◆ | --top-k, --after, --camera, --phash-threshold, --format table\|json(metaのみ追加で--name, --caption(基本設計書22章、Phase6), --before, --drive-label, --width/--height/--size(範囲式、例: ">=72"・">=72 and <=144"・"<=72 or >=144"、--size はバイト単位)) | 0, 1, 2=search imageで指定した画像が存在しない/読み込めない、または--width/--height/--sizeの式が不正(argparseのArgumentTypeError), 5=GPU利用不可(text/image/similarのみ。dup/metaはCLIP不使用のため対象外) |
| describe --file-id &lt;id&gt;(基本設計書22章、Phase6) | --write-db(指定時のみDBのcaption_ja等を更新する。無指定なら生成結果の表示のみ), --format table\|json | 0=成功, 1=file_id未登録、該当ドライブ/フォルダ未接続、またはファイル実体が見つからない, 5=GPU利用不可, 7=--write-db指定時のみ、sharing.mode=="readonly"のプロファイルで実行 |
| model list(基本設計書22.7章、Phase6拡張) | --format table\|json。CLIPと相性の良いモデルを含むVLM_MODEL_PRESETS(8.1章)の一覧を、各候補の推定ディスク使用量・推定VRAM使用量(quantization別)・ビジョンエンコーダ種別・ダウンロード済みかどうか・現在使用中かどうかと共に返す(モデルをロードしないため、GPU無し環境・GPU利用不可時でも実行できる) | 0=成功 |
| model status/download/remove(基本設計書22.7章、Phase6・Phase6拡張) | --name(省略時はconfig.yamlのmodel.vlm.name)、--format table\|json。VLMモデルの重みファイルの状態確認・取得・削除(モデルをロードしないため、どのサブコマンドもGPU無し環境・GPU利用不可時でも実行できる。downloadは実行前に、--nameがVLM_MODEL_PRESETSの候補に一致する場合その推定サイズ・VRAM使用量を表示する。readonlyプロファイルでも、ローカル専用キャッシュ(8.1章)にのみ作用するため7で拒否しない) | 0=成功, 1=download/removeでネットワークエラー等 |
| model use --name &lt;repo id&gt;(基本設計書22.7章、Phase6拡張) | --format table\|json。指定したrepo idをconfig.yamlのmodel.vlm.nameへ永続化する(`set_vlm_model()`、8.1章。モデル自体のダウンロードは行わない。readonlyプロファイルでも、ローカル専用設定にのみ作用するため7で拒否しない) | 0=成功 |
| export --query-id --out | (検索結果のHTML出力。生成されたHTMLをブラウザで開く行為自体は人間が行うものであり、CLI一貫性の対象外とする) | 0, 1 |
| maintenance check-consistency ◆ | --format table\|json | 0=問題なし, 3=問題検出(ログ参照) |
| maintenance review-missing ◆ | --retention-days(既定はlifecycle.missing_retention_days), --format table\|json。**読み取り専用**、何も変更しない | 0 |
| maintenance confirm-delete | --file-id(複数指定可) または --all-reviewed のいずれか必須、--yes(無指定ならdry-runで対象一覧のみ表示) | 0=成功(dry-run含む), 1=対象なし, 2=引数不正(--file-id/--all-reviewedどちらも未指定), 6=--yes指定時のみ、他の書込み操作が実行中, 7=--yes指定時のみ、sharing.mode=="readonly"のプロファイルで実行 |
| maintenance gc-thumbnails | (孤立サムネイルの削除) | 0, 7=sharing.mode=="readonly"のプロファイルで実行 |
| maintenance migrate-ids(基本設計書21.3章) | (ローカルDBをグローバルIDへ1回限り移行。`"collaborative"`モードの前提条件) | 0=成功, 1=検証失敗(移行元は無傷), 6=他の書込み操作が実行中, 7=sharing.mode=="readonly"のプロファイルで実行 |
| backup run | --dest(既定はconfig.yamlのbackup.dest), --tier 1\|2\|all(既定1) | 0=成功, 1=コピー失敗, 2=引数不正(--dest未解決) |
| share checkout --dest &lt;path&gt;(基本設計書21.4章) | --dest(共有先フォルダ) | 0=成功(sharing.mode を collaborative へ切替), 1=コピー失敗, 2=引数不正(--dest未指定)またはローカルDBがグローバルID未移行, 6=他の書込み操作が実行中 |
| share publish --dest &lt;path&gt;(基本設計書21章) | --dest(既定はsharing.shared_dest) | 0=成功(公開または自動マージ、競合なし), 1=コピー失敗, 2=引数不正(--dest未指定), 3=collaborativeモードで競合検出・競合した分だけ除外して公開(全て競合した場合は何も公開されない、21.4章), 6=他の書込み操作が実行中, 7=sharing.mode=="readonly"のプロファイルで実行 |
| index status ◆ / migrate --to | --format table\|json(statusのみ。migrateは操作系のため対象外) | 0, 1, migrateのみ6=他の書込み操作が実行中, migrateのみ7=sharing.mode=="readonly"のプロファイルで実行 |
| status ◆ | --format table\|json。実行中のscan_sessionがあれば進捗も表示する | 0 |
| licenses ◆ | --format table\|json。config.yamlの有無・妥当性に関わらず実行できる(config読込より前に処理する) | 0 |
| config validate ◆ | --config(省略時は10.0.1章の探索順序)、--format table\|json | 0=有効, 2=ConfigError(詳細をメッセージ表示) |
| config relocate-ssd --dest &lt;path&gt; | --dest(移行先フォルダ) | 0=成功(切替完了), 1=コピー失敗または整合性検証失敗【RelocationError、destはそのまま残り移行元は無傷】, 2=移行先が不正(空でない/空き容量不足/移行元と同一)【RelocationError】, 3=利用者が中断(二段階Ctrl+Cガード、移行元は無傷・次回は最初から), 6=他の書込み操作が実行中, 7=sharing.mode=="readonly"のプロファイルで実行 |

> 終了コード6(`AlreadyRunningError`、8.7章のops/lock.py)は、`scan`/`index migrate`/`maintenance confirm-delete --yes`/`drives delete --yes`/`config relocate-ssd`が同一`ssd_root`に対して多重起動された場合に、処理を一切開始せず即座に返す。`backup run`・`maintenance gc-thumbnails`/`check-consistency`/`review-missing`・`drives register`/`list`/`rename`はこの対象外であり、`scan`実行中に実行しても従来通りブロックされない。`drives rename`・`drives delete`のdry-run(--yes無し)はDB書込みを一切行わないためロック対象外。
>
> `config relocate-ssd`の終了コード1〜3はいずれも「移行元データは無傷」という点で共通する。1と2はコピー自体が始まらない、または始まってもconfig.yamlを切り替える前に止まるケース、3は利用者自身が明示的に(二段階Ctrl+Cガードを経て)中断したケースである。中断・失敗後にdestへ残った不完全なコピーは、同じ`--dest`で再実行すれば自動的に消去されて最初からやり直される(8.7章のops/relocate.py)。
>
> 終了コード7(`ReadOnlyModeError`、9章・基本設計書21章)は、`sharing.mode: "readonly"`のconfig.yamlに対して書込み系コマンド(drives register/rename/delete、scan、maintenance confirm-delete/gc-thumbnails/migrate-ids、index migrate、config relocate-ssd、share publish、describe --write-db(基本設計書22章、Phase6))を実行した場合に、処理を一切開始せず即座に返す。`describe`は`--write-db`を指定しない限りこの対象に含まれない(表示のみの読み取り専用操作のため)。`backup run`・`drives list`・`search *`・`maintenance check-consistency`/`review-missing`・`index status`・`status`・`licenses`・`config validate`は読み取り専用操作であり、`sharing.mode`の値に関わらず常に実行できる。終了コード6(多重起動)とは独立した判定であり、両方に該当する状況は起こらない(読み取り専用プロファイルではこれらのコマンド自体が常に即時拒否されるため、ロック取得の機会自体が無い)。`share checkout`はそもそも`"readonly"`プロファイルに対する操作ではないため終了コード7の対象に含めない。
>
> 終了コード3は`share publish`では「collaborativeモードで公開直前に競合を検出し、競合した分(`conflicting_hashes`)だけを取り込まずに除外した」ことを示す(21.4章)。除外されなかった分は正常に公開・自動マージされる(全ての差分が競合した場合のみ、公開するものが無いため共有先は変更されない)。いずれもエラーではなく、他の誰かが同じ対象を先に公開していたという正常な結果である。

### 10.2 進捗表示

`scan`など長時間かかるコマンドの進捗は、人間向けと機械向けで異なる手段を使い分ける(新しい仕組みは増やさず、既存のscan_sessionsテーブルを正データとする)。

`scan`は対象ファイル数を数え、`scan_sessions.files_total`へ記録する(数え終わるまでは`files_total`がNULLのまま)。これにより`files_seen / files_total`で進捗率(%)を計算できる(`files_seen`は常に`files_added + files_updated + files_skipped`に等しい、7章・8.4章)。この計測(`walk_drive`での走査)は、スキャン本体の処理をブロックしないよう別スレッド(`imgdb/scan/walker.py`の`count_files_background()`、8.3章)で行い、スキャン本体の処理と並行して進める。計測スレッドは数え終わるまでの間、約1秒ごとに`files_total`を更新し、スレッドが終了する(正常終了・中断・例外のいずれでも)際には必ずその時点の最新件数で最後にもう一度更新する。このため、スキャン開始直後は`files_total`が無い状態から始まり、計測が進むにつれて`files_total`が増えていく過程で、進捗率(%)が一時的に下がって見えることがある(計測が追いつくほど`files_seen`に対する実際の分母に近づいていく)。計測より処理の開始を優先するトレードオフとして受け入れる。計測スレッドがSQLiteの一時的なロック競合等で例外終了した場合は、それまでの(本来より少ない)`files_total`を残さずNULLへ戻す。中断・再開を繰り返した後に計測スレッドが止まってしまっても、進捗率が実際には完了していないのに100%に貼り付いたまま動かなくなることを防ぎ、代わりに「計測しています...」表示へ戻る。

- **人間向け**: 標準エラー出力に、2秒ごとに1行の進捗を`[scan] <処理済み>/<対象総数> (<進捗率>%)`の形式で表示する(計測が終わるまでは`対象ファイル数を計測しています...`を表示)。
  TTY(対話ターミナル)接続時は同じ行を上書き表示(`\r`)する。`--quiet`で完全に抑制できる。スキャン完了時には`[scan] 完了: <処理済み>件処理(追加n/更新n/スキップn/見つからなくなったn件)`の要約を1行表示する。
- **機械向け(GUIラッパー等)**: 新しい進捗ファイルやAPIは用意しない。Writerが書込みの都度コミットする`scan_sessions`テーブル(metadata.db、WALモード)を直接ポーリングすればよい。SQLiteのWALモードは実行中の書込みと並行した読み取りを許容するため、別プロセスから安全に参照できる。`imgdb status`は、実行中のsession(`status='running'`)があればこのテーブルから同じ情報を整形して表示するだけの薄いラッパーである。GUIラッパー設計書のバーグラフは、この`files_total`を分母にして幅を描画し、分子を「進捗(`files_added + files_updated`、開始・再開後に実際に処理した件数)」と「スキップ(`files_skipped`、再開前に既にスキャン済みだったため確認だけで済んだ件数)」の2つに分けて表示する。

`config relocate-ssd`だけは例外的に、移行先(`dest`)側に`.imgdb_relocating_progress.json`という進捗ファイルを直接書き出す(8.7章のops/relocate.py)。理由: この処理はmetadata.dbそのものをコピー対象としており、進捗を記録する先として移行元のscan_sessionsテーブル(コピー元として凍結したい)も移行先のmetadata.db(コピー中で未確定)も使えないため。GUIはこのJSONファイルを直接読み取ることで、他コマンドと同じ「標準出力をパースしない」という方針を保ったまま進捗を表示できる。

### 10.3 JSON出力スキーマ

10.1章の◆印コマンドが`--format json`を指定された場合に標準出力へ出すJSONの形式を定義する。GUIラッパー(ImageDB_GUI_Design.md)はこれを直接パースする。いずれもトップレベルは1個のJSONオブジェクトで、エラー時は代わりに`{"error": {"type": "ConfigError", "message": "..."}}`を出力し、終了コードで成否を示す(標準出力のJSON構造自体で成否判定をさせない)。`--format json`は`print(json.dumps(obj, ensure_ascii=False))`でファイルパス等の実データをUnicodeのまま書き出す(10.0.1章のUTF-8固定を前提とする)。

```python
# search text/image/similar/dup/meta --format json
{
    "query": {"type": "text", "value": "beach", "top_k": 30},
    "metric": "cosine_similarity",   # or "hamming_distance"(dup) / "none"(meta)
    "results": [                     # SearchResult(8.6章)のリスト
        {"file_id": 12345, "canonical_file_id": 12345, "content_hash": "blake3:...",
         "score": 0.8732, "rel_path": "2020\\summer\\IMG_001.jpg", "drive_label": "HDD-01",
         "drive_id": 1, "exif_taken_at": "2020-07-15T10:22:00", "width": 4032,
         "height": 3024, "size_bytes": 5242880, "duplicate_count": 0,
         "full_path": "D:\\2020\\summer\\IMG_001.jpg", "caption_ja": null}
    ],
    "count": 30
}

# describe --file-id <id> --format json(基本設計書22章、Phase6。--write-db未指定でも同じ形式)
{"file_id": 12345, "caption_ja": "海辺で犬が走っている写真です。",
 "model": "Qwen/Qwen3-VL-8B-Instruct", "written": true}

# model list --format json(基本設計書22.7章、Phase6拡張。VLM_MODEL_PRESETSの各要素)
[{"name": "Qwen/Qwen3-VL-8B-Instruct", "label": "Qwen3-VL-8B-Instruct(既定)", "current": true,
  "downloaded": true, "disk_gb_estimate": 16.0, "vram_gb_estimate": {"none": 18.0, "int8": 9.5, "int4": 5.5},
  "vision_encoder": "Qwen3-VL専用ビジョンエンコーダ", "note": "..."}, ...]

# model status --format json(基本設計書22.7章、Phase6・Phase6拡張。--name省略時はconfig.yamlの現在値)
{"name": "Qwen/Qwen3-VL-8B-Instruct", "downloaded": true, "size_bytes": 17757827072}

# model download --format json(基本設計書22.7章、Phase6・Phase6拡張。ダウンロード後のstatusと同形式)
{"name": "Qwen/Qwen3-VL-8B-Instruct", "downloaded": true, "size_bytes": 17757827072}

# model remove --format json(基本設計書22.7章、Phase6・Phase6拡張。removedは呼び出し時点でダウンロード済みだったか)
{"name": "Qwen/Qwen3-VL-8B-Instruct", "removed": true, "size_bytes": 17757827072}

# model use --name <repo id> --format json(基本設計書22.7章、Phase6拡張)
{"name": "Qwen/Qwen3-VL-4B-Instruct", "downloaded": false}

# drives list --format json
{"drives": [{"drive_id": 1, "label": "HDD-01", "volume_guid": "{...}", "subpath": "",
             "last_seen_at": "2026-01-05T09:00:00", "capacity_bytes": 2000398934016}]}

# status --format json
{"drives_count": 1, "files_count": 1600000,
 "index": {"type": "flat", "vector_count": 1600000},
 "running_session": null}   # 実行中scanがあればscan_sessions相当のオブジェクト。最終スキャン日時は含まない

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
               "license": "不明(パッケージのメタデータに機械可読なライセンス表記なし)",
               "license_source": "unknown", "home_page": "https://..."}],
 "count": 61}

# config validate --format json
{"valid": true}
# 無効な場合(終了コード2、標準出力は以下。標準エラーには詳細ログも出す)
{"valid": false, "error": "vector_index.thresholds.flat_max_vectors must be < hnsw_max_vectors"}
```

## 11. 設定ファイルスキーマ・検証ルール

- paths.ssd_root: 存在するディレクトリであること。無ければ初回起動時に作成を促す
- model.clip.name / pretrained: open_clip.list_pretrained() に含まれる組み合わせであること。この検証はload_config()では行わず、load_clip_model()が実際にモデルをロードする直前に行う(8.1章。CLIPを使わないコマンドでopen_clip/torchのimportを強制しないため)
- model.clip.device は `"cuda"` または `"cpu"` のいずれかであること(それ以外はConfigError)。実際のGPU利用可否チェックも同様にload_clip_model()が呼ばれた時点で判定する遅延チェック方式とする(9章参照)
- model.vlm.device は `"cuda"` または `"cpu"` のいずれかであること(それ以外はConfigError。基本設計書22章、Phase6)。model.clip.deviceと同様、実際のGPU利用可否チェックはload_vlm_model()が呼ばれた時点で判定する遅延チェック方式とする
- model.vlm.quantization は `"none"`・`"int8"`・`"int4"` のいずれかであること(それ以外はConfigError。既定`"int8"`)
- vector_index.thresholds.flat_max_vectors < vector_index.thresholds.hnsw_max_vectors であること
- vector_index.migrate_chunk_size は正の整数であること(既定100,000)
- vector_index.checkpoint.growth_ratio は0より大きく1以下であること(既定0.02、8.1章)
- pipeline.queue_sizes の各値は正の整数であること
- lifecycle.missing_retention_days は正の整数であること(既定90)
- thumbnail.format は `"jpeg"` であること(それ以外はConfigError)。imgdb_gui側のサムネイル配信が`image/jpeg`固定のため、ここで食い違いを検出する
- 登録済みドライブ(volume_guid等)はconfig.yamlでは持たず、metadata.dbのdrivesテーブルで管理する(8.1章末尾参照)ため、config.yaml自体の検証対象ではない
- backup.dest はCLIの`--dest`未指定時のみ参照する既定値。指定されている場合はssd_rootと異なるドライブ(volume_guidが一致しない)であることを警告レベルで確認する(同一ドライブへのバックアップはSSD故障対策として無意味なため)
- sharing.mode は `"owner"`・`"readonly"`・`"collaborative"` のいずれかであること(それ以外はConfigError、既定`"owner"`。基本設計書21章)
- sharing.mode が `"collaborative"` の場合: sharing.shared_dest が設定されていること、かつローカルDBが21.3章のグローバルIDへ移行済みであること(metadata.dbの`schema_meta`相当の行で判定。いずれか不足時はConfigError。基本設計書21.3章)
- sharing.publish_recheck_delay_seconds は0より大きい数値であること(既定10.0、基本設計書21.4章3項)

> load_config()内でこれらをpydantic相当のバリデータ(詳細設計では型のみ規定、実装時にpydantic導入かdataclass+手動検証かを選択)で検証し、違反時はConfigErrorとして起動を中止する(サイレントに不正な設定で動かさない)。
>
> `imgdb config validate`(10.1章)は、スキャン等を実行せずこの検証だけを行う薄いコマンドである。cli.py内で`load_config()`を呼び、例外を捕捉してConfigErrorなら終了コード2、成功なら0を返すだけで、config.py自体に新しい関数は不要。

## 12. テスト計画

### 12.1 単体テスト(モジュール単位)

- scan.diff.classify / handle_diff: UNCHANGED/NEW/TOUCHED/MODIFIEDの境界値、および既存行がmissingだった場合にhandle_diffがactiveへ復帰させ、missing_sinceがNULLになること
- db.metadata: insert_file + find_by_content_hash による重複検出(5章のロジック)
- db.metadata.sweep_missing: ディスク上に存在しなくなったファイルがmissingへ遷移し、missing_sinceが記録されること。拡張子フィルタ等でスキップされたファイルを誤ってmissingと判定しないこと
- db.metadata.promote_canonical: canonical委譲後、旧canonicalの重複行全てのcanonical_file_idが新canonicalを指すこと
- thumbnails.db: 同一content_hashに対する`INSERT OR IGNORE`が冪等であること(再試行シナリオ)
- files_fts: files へのINSERT/UPDATE/DELETE後、トリガー経由でfiles_ftsの検索結果が整合すること
- vectorindex.iter_reconstruct: チャンク単位で全件を漏れなく重複なく返すこと、reconstruct_batch()による一括復元が1件ずつのreconstruct()と同じ結果になること(Flat/HNSW/IVF-PQ各バックエンド)
- vectorindex.migrate: 小規模(1000件程度)データでFlat→HNSW→IVF-PQの移行後、全件のサンプルクエリ結果が移行前後で一致すること
- pipeline.writer.maybe_checkpoint: チェックポイント閾値が現在のベクトル数に比例してスケールすること、小規模時はevery_n_vectorsが下限として働くこと
- ops.volume.get_volume_guid / list_mounted_drives: 実在するドライブレターに対しては`\\?\Volume{GUID}\`形式の文字列を返し、存在しないレターにはNoneを返すこと
- ops.maintenance.confirm_delete: execute=False(既定)の場合、対象を列挙するだけでdb/thumb_db/indexのいずれも変更されないこと
- ops.maintenance.delete_drive / confirm_delete: チャンク処理の途中で例外が発生した場合、そのチャンク分のDB変更のみロールバックされ、それより前のチャンクの削除は保持されること。チャンクをまたいでベクトル削除がバッチでまとめて呼ばれること
- ops.backup.run_backup: Tier1実行後、dest側のmetadata.dbが元のmetadata.dbと同一内容であること(VACUUM INTO結果の検証)。スキャン実行中(ファイルロック中)でもバックアップが失敗しないこと。移行先パスにシングルクオートを含む場合でも成功すること
- ops.backup.run_backup: 同じdestに対して正常終了後に**2回目のbackup runを実行しても成功すること**(1回目の出力を上書きできること)。destに`.tmp`ファイルを事前に作っておいた(前回の中断を模した)状態で実行しても、それを消してから成功すること
- ops.share.publish_share(基本設計書21章): 実行後、`dest/db/metadata.db`・`dest/db/thumbnails.db`・`dest/index/`が元のssd_root配下と同一内容であること。出力先のディレクトリ構成が`ssd_root`そのものと同一(`db/`・`index/`)であり、run_backup()の出力(dest直下にフラット)とは異なること。同じdestへの2回目以降の実行も成功すること(run_backupと同じtmp+os.replace方式の確認)
- ops.share.claim_seq(基本設計書21.4章): 対象の`history/<seq>.json`が存在しない場合は作成に成功しTrueを返すこと。既に存在する場合は何も変更せずFalseを返すこと(既存ファイルの内容が変化しないこと)
- ops.share.check_and_merge(基本設計書21.4章): 差分計算が`checkout_baseline_files`/`checkout_baseline_drives`との比較のみで行われ、`scan_sessions`を参照しないこと(スキャン以外の変更種別―`confirm-delete`による状態変化・canonical委譲―も差分として正しく捕捉されることを含む)。`sync_state.base_seq`と`dest/history/`の最大版番号が一致する場合は`action="publish"`を返すこと。自分の差分と他者の新しい公開分のcontent_hashが重ならない場合は`action="merge"`を返すこと。一部が重なる場合は`action="partial_merge"`かつ重なった分のみを`conflicting_hashes`に含め、重ならなかった分は実際に公開・マージされること。自分の差分の全部が重なる場合は`remaining_empty=True`を返し、共有先には何も書き出されないこと
- ops.share.check_and_merge のクラウド同期残存競合: `claim_seq`成功直後に同じ`seq`のファイル内容を別プロセスが書き換えた状況を模して注入し、`publish_recheck_delay_seconds`後の再確認で差異を検出し、`publisher_id`の文字列比較という決定的な基準でどちらが有効かが常に同じ結果になること(タイムスタンプの前後関係をわざと逆転させた状態でも結果が変わらないこと)
- db.metadata.compute_file_id / compute_drive_id(基本設計書21.3章): 同じ入力(salt=0)からは常に同じIDが得られること(決定性)。既存行と衝突する入力を与えた場合、saltを変えて別のIDが計算されること
- db.metadata.insert_file / register_drive(グローバルID移行済みDB、基本設計書21.3章): 移行済みのDBでは、挿入されるfile_id/drive_idがAUTOINCREMENTではなくcompute_file_id/compute_drive_idの結果になること。ローカル内で衝突する入力を与えた場合、saltを変えて別のIDが採番され挿入が成功すること。未移行のDBでは従来どおりAUTOINCREMENTのままであること
- ops.idmigrate.migrate_ids(基本設計書21.3章): 移行後、`files`/`drives`の件数・`content_hash`→thumbnail/embeddingの対応が移行前と一致すること。同一の`(volume_guid, subpath, rel_path)`を持つ行が無条件に同一file_idへ移行されること(決定性の確認)。`canonical_file_id`の選定が移行後も「新file_idが最小」の基準で一貫すること。検証失敗を注入した場合、旧metadata.db・旧インデックスが一切変更されないこと
- config.load_config: `sharing.mode: "readonly"`の場合、`HF_HOME`/`TORCH_HOME`が`cfg.models_dir`(ssd_root配下)ではなくローカル専用ディレクトリに設定されること。この場合、`ssd_root`配下に`models/`ディレクトリが作成されないこと(`mode: "owner"`では従来どおり作成されること)。`sharing.mode`に`"owner"`/`"readonly"`/`"collaborative"`以外の値を指定するとConfigErrorになること。`"collaborative"`かつローカルDBがグローバルID未移行の場合にConfigErrorになること
- config.resolve_config_path: `--config`指定時はそれを最優先、未指定時は`IMGDB_CONFIG`、さらに未指定時はカレントディレクトリの`.\config.yaml`の順で解決されること。いずれも無ければConfigErrorになること
- config.load_clip_model: device="cuda"でtorch.cuda.is_available()をFalseにモックした場合にGpuNotAvailableErrorが発生すること。device="cpu"の場合は同条件でも例外にならず警告ログのみで続行すること。model.clip.name/pretrainedがopen_clip.list_pretrained()に含まれない組み合わせの場合、モデルのダウンロードを試みずにConfigErrorが発生すること
- 進捗表示のレート制限: 200件未満の更新間隔、または2秒未満の時間間隔では進捗行が出力されないこと(過剰な出力の防止)
- 10.1章で◆印が付いた全コマンドについて、`--format json`出力が10.3章のスキーマに合致すること(キーの網羅性・型)。`--format`未指定時は従来のtable形式のままであること
- `imgdb config validate`: 正常なconfig.yamlでは終了コード0・`{"valid": true}`、不正な値(例: flat_max_vectors >= hnsw_max_vectors)では終了コード2・エラー内容を含むJSONを返すこと。この検証だけではSSD上のDB・インデックスに一切書込みが発生しないこと
- ops.lock.acquire_exclusive_lock: 同一ssd_rootに対し2回目の取得を試みると(別プロセスを模して)待たずに`AlreadyRunningError`が発生すること。1回目のロックを明示的に解放(またはそのプロセスを終了)した後は2回目の取得が成功すること
- ops.relocate.relocate_ssd_root: destが空でなく、かつ`.imgdb_relocating`/`.imgdb_relocated_ok`マーカー以外のファイルを含む場合、destがssd_rootと同一パスの場合、またはdest側の空き容量が移行元合計サイズより小さい場合に`RelocationError`が発生し、移行元・destのいずれも変更されないこと
- ops.relocate.relocate_ssd_root: コピー完了後、dest側で`PRAGMA integrity_check`またはvector_count不一致をモックして失敗させると`RelocationError`(終了コード1)になり、config.yamlが書き換わらないこと
- config.write_config: 書き出し中に例外を注入しても、tmp側のみが不完全になり既存のconfig.yaml自体は変化しないこと(os.replaceのアトミック性)
- caption.describe.generate_caption(基本設計書22章、Phase6): load_vlm_model()・processor.apply_chat_template()をモックし、入力トークン分を除いた生成部分のみが返り値になること
- db.metadata.update_caption / _backfill_caption_fts(Phase6): update_caption後、files_caption_ftsのトリガー経由で`search meta --caption`相当のMATCH検索結果に反映されること。既存行がある状態からfiles_caption_ftsを追加した場合でも、_backfill_caption_fts()が一度だけ全件を索引へ反映し、以後のUPDATEでdatabase disk image is malformedにならないこと(Rev.28)
- config.find_vlm_preset / VLM_MODEL_PRESETS(Phase6拡張): VLM_MODEL_PRESETSに含まれるrepo_idではプリセットが返り、任意のHugging Face repo idではNoneが返ること
- config.vlm_cache_info / download_vlm_model / remove_vlm_model(Phase6・Phase6拡張): 一度もモデルをダウンロードしていない環境(huggingface_hub.scan_cache_dir()がCacheNotFoundを出す状態)でも、downloaded=False・removed=Falseとして正常に扱われること(CacheNotFoundを未ダウンロード扱いに読み替える回帰確認)
- config.set_vlm_model(Phase6拡張): 呼び出し後、config.yamlのmodel.vlm.nameのみが更新され、モデルのダウンロードは行われないこと

### 12.2 結合テスト

- 合成画像10〜100枚でのフルスキャン→サムネ/embedding生成→検索の一連動作
- 処理中断(プロセスkill)→再起動→増分スキャンでの再開性確認(基本設計8.3章の再開性保証)
- 重複ファイル(同一content_hashを異なるパスに配置)でのスキップ動作確認
- canonical行をdeletedにする際、他にactiveな重複行が残っている場合に資産(サムネ/embedding)が失われないこと
- metadata.db/thumbnails.dbの一方を欠損させた状態でのmaintenance check-consistency動作確認
- `imgdb maintenance review-missing`→`confirm-delete`(--yesなし)→`confirm-delete --yes`の順に実行し、dry-run時に何も変わらないこと、--yes実行後にのみdeletedへ遷移することを確認
- `imgdb drives delete`(--yesなし)→`drives delete --yes`の順に実行し、対象ドライブのfiles/scan_sessions/drives行が物理的に削除されること。他ドライブの重複ファイルが削除対象ドライブのcanonical行を参照していた場合、削除後もその重複ファイルの資産が失われないこと
- `imgdb backup run --tier all`実行後、別プロセスで同時にscanを実行してもエラーにならないこと(VACUUM INTOの非排他性の確認)
- 合成データで`imgdb backup run --dest <path> --tier all`を2回連続で実行し、2回とも終了コード0で成功すること
- `imgdb backup run`実行中のプロセスを`taskkill /F`で終了させ、同じ`--dest`で再実行すると、残っていた`.tmp`ファイルが自動的に消去されたうえで最初からやり直され正常完了すること
- GPU無し(またはCUDA無効)の環境で`device: "cuda"`のままscan/search text/image/similarを実行し、終了コード5でGpuNotAvailableErrorのメッセージが表示されること。同環境で`device: "cpu"`に変更すると(低速ながら)正常終了すること
- scan実行中に別プロセスから`imgdb status`を実行し、scan_sessionsの進捗(files_seen等)が読み取れること(機械向け進捗ポーリングの確認)
- `imgdb scan`実行中に別プロセスで同じドライブ(または別ドライブ)に対し`imgdb scan`/`imgdb index migrate`/`imgdb maintenance confirm-delete --yes`/`imgdb drives delete --yes`を実行すると、即座に終了コード6で終了し、1つ目のscanのfaissインデックス・vectors.walに一切影響しないこと
- `imgdb scan`実行中のプロセスを`taskkill /F`(Ctrl+Cではない強制終了)で終了させた直後に、同じssd_rootへ`imgdb scan`を再実行すると、ロック競合にならず(OSがロックを既に解放済み)正常に増分スキャンとして再開できること
- `imgdb backup run --tier all`実行中に別プロセスで`imgdb scan`を実行しても従来通りブロックされないこと
- 合成データで`imgdb config relocate-ssd --dest <空フォルダ>`を実行し、コピー完了後にdestを新しい`--config`で指定した`imgdb status`が移行前と同じ件数を返すこと。移行元フォルダは変更されず残っていること
- `imgdb config relocate-ssd`実行中のプロセスを`taskkill /F`で終了させ、同じ`--dest`で再実行すると、残っていた不完全なコピーが自動的に消去されたうえで最初からやり直され、最終的に正常完了すること。移行元は終始無傷であること
- `imgdb config relocate-ssd`実行中に`Ctrl+C`を1回だけ送っても処理が継続すること、短時間内に2回目を送ると終了コード3で安全に中断し、destの不完全なコピーが残らないこと
- `imgdb config relocate-ssd`実行中に別プロセスから同じssd_rootへ`imgdb scan`を実行すると終了コード6で即座に失敗すること。逆に`imgdb scan`実行中に`imgdb config relocate-ssd`を実行しても同様に終了コード6になること
- (基本設計書21章)`sharing.mode: "readonly"`のconfig.yamlで、書込み系コマンド(drives register/rename/delete、scan、maintenance confirm-delete/gc-thumbnails/migrate-ids、index migrate、config relocate-ssd、share publish)それぞれを実行すると、全て終了コード7で即座に拒否され、DB・faissインデックス・config.yamlのいずれも変更されないこと。`drives list`・`search *`・`maintenance check-consistency`/`review-missing`・`backup run`・`index status`・`status`・`licenses`・`config validate`は同じconfig.yamlで正常に実行できること
- (基本設計書21章)オーナー側で`imgdb share publish --dest <共有先>`を実行し、生成された`<共有先>`を`paths.ssd_root`に指定した`sharing.mode: "readonly"`のconfig.yamlで`imgdb status`/`imgdb search text ...`を実行すると、公開時点のオーナー側の件数・検索結果と一致すること
- (基本設計書21.4章、2者の競合シナリオ)それぞれグローバルID移行済みの同一DBを土台にA・B 2つの`"collaborative"`プロファイルを`share checkout`で作成し、Aが**別々のドライブに新規ファイルを追加**して`share publish`した後、Bが**Aが触っていない別のドライブに新規ファイルを追加**して`share publish`すると、Bの公開が終了コード0で成功し、自動マージされた共有先には両者の新規ファイルが両方とも存在すること(file_id/drive_idが衝突しないこと)
- (基本設計書21.4章、部分競合シナリオ)A・Bが同一の土台から`share checkout`した後、Aは**別のドライブに新規ファイルを追加**し、Bは**Aが触っていない別のドライブに新規ファイルを追加したうえで、Aと同一の既存ファイルの状態も変更**(例: `confirm-delete`)してから、両者が`share publish`すると、先に公開した側は終了コード0で成功する。後から公開した側は終了コード3で終了するが、**Bが新規追加した別ドライブの分は正常に公開・マージされ**、共有先に反映されること。競合した既存ファイルの分だけが「取り込まれませんでした」と一覧表示され、Bのローカルの当該ファイルの状態は変更されないこと(次回チェックアウトで共有先の内容に上書きされる)。共有先・両者のローカルDBのいずれも不整合な状態にならないこと
- (基本設計書21.4章、全部競合シナリオ)A・Bが同一の土台から`share checkout`した後、**双方が同一ファイルの状態のみを別々に変更**してから両者が`share publish`すると、後から公開した側は終了コード3で終了し、共有先には何も書き出されないこと(除外後に残る差分が無いため版番号を確保しないこと)
- (基本設計書21.4章、チェックアウト競合シナリオ)A・Bが、履歴がまだ存在しない同一の空の共有先に対しほぼ同時に`share checkout`を実行すると、一方は版番号1の確保に成功して`"collaborative"`モードへの切替が完了するが、他方はclaim_seqの失敗を検知し、成功した側の公開済みスナップショットを土台として自動的にコピーをやり直したうえで`"collaborative"`モードへの切替が完了すること(両者のローカルDBが異なる「版番号1」を名乗る状態にならないこと)
- (基本設計書21.3章)グローバルID未移行のDBに対して`sharing.mode: "collaborative"`を設定した状態で任意のコマンドを実行すると、`imgdb maintenance migrate-ids`の実行を促すConfigErrorメッセージとともに終了コード2で拒否されること。`migrate-ids`実行後は同じプロファイルで`share checkout`が成功すること
- (基本設計書21.3章)グローバルID移行済みの`"collaborative"`プロファイルで、既存の別ファイルとfile_idが衝突する(人工的に衝突するよう仕込んだ)新規ファイルを`scan`すると、saltを変えた再計算により衝突せず別のfile_idが採番され、スキャン自体は正常終了すること

### 12.3 受け入れテスト(基本設計15章の運用化)

- 現状データ(約160万枚)に対しPhase1実装でフルスキャンを実行
- 利用者が選んだ20〜30組の類似画像ペアに対しimgdb search similarを実行し、相手画像が上位20件以内に入るかを記録(英語キーワードでの検索を前提とする。既定モデルは日本語テキストに最適化されていないため、日本語クエリでの受け入れ判定は対象外とする)
- 8割以上(16〜24組以上)が条件を満たせば合格。満たない場合はCLIPモデルをViT-L/14に変更し再実施

## 13. Phase1実装順序

基本設計17章の工数見積もり(Phase1小計約14日)を、依存関係に基づく実装順序として並べる。

```mermaid
flowchart LR
    Z["⓪ pyproject.toml<br/>(エントリポイント)"] --> A["① config.py + db/schema.sql<br/>+ db/metadata.py + ops/volume.py"]
    A --> B["② scan/walker.py<br/>+ diff.py(handle_diff含む)"]
    B --> C["③ pipeline/reader.py<br/>+ features.py"]
    C --> D["④ vectorindex/flat_backend.py<br/>+ embedding.py + writer.py"]
    D --> G["⑤ ops/maintenance.py<br/>+ ops/backup.py + ops/lock.py<br/>+ ops/relocate.py"]
    G --> E["⑥ search/*.py<br/>+ cli.py(全サブコマンド結線)"]
    E --> F["⑦ 結合テスト<br/>→ 受け入れテスト"]
```

- ⓪ pyproject.toml(10.0章のエントリポイント定義。早期に`pip install -e .`しておくと以降`imgdb --help`で都度動作確認できる)
- ① config.py(resolve_config_path/load_clip_model含む) + db/schema.sql(トリガー含む) + db/metadata.py + ops/volume.py(基盤。db/metadata.resolve_drive_rootがops/volume.list_mounted_drivesに依存するため同時に実装する)
- ② scan/walker.py + diff.py(handle_diff含む。①に依存。この時点でCLIのscan --dry-run相当が動く)
- ③ pipeline/reader.py + features.py(CLIPなしでサムネ/phash/exifまで動作確認)
- ④ vectorindex/flat_backend.py + pipeline/embedding.py(軽量EmbeddedItem、load_clip_model経由でGPUチェック) + writer.py(①②③の書込み順序込み+scan_sessions進捗カウンタ更新でGPU推論を統合)
- ⑤ ops/maintenance.py + ops/backup.py + ops/lock.py + ops/relocate.py(④で揃ったdb/thumb_db/vectorindexを対象に実装。ops/lock.py・ops/relocate.pyはcli.pyのscan/index migrate/maintenance confirm-delete/config relocate-ssdハンドラから呼ばれる前提のため、CLIサブコマンドとしての結線は⑥でまとめて行う。ops/relocate.pyはwrite_config()にも依存するため①のconfig.pyと合わせて実装する)
- ⑥ search/*.py(クエリ正規化込み、SearchResult/--format json出力含む)+ cli.py(search/export/maintenance/backup/index/status/config validate/config relocate-ssdの全サブコマンドをここで結線、◆印コマンドの--format table|jsonを共通処理として実装。scan/index migrate/maintenance confirm-delete --yes/config relocate-ssdのハンドラはops/lock.acquire_exclusive_lock()で処理本体を囲む)
- ⑦ 結合テスト(12.2章)→ 受け入れテスト(12.3章)実施

## 14. 次のステップ

本詳細設計書の内容に基づき、Phase1の実装(上記①〜⑥)は完了している。残るは⑦結合テスト・受け入れテスト(実データでの試運転)。

## 変更履歴

本章は各リビジョンで何が・なぜ変わったかの記録であり、最新の仕様は1章以降の本文を参照すること。

- **Rev.1**: 初版。
- **Rev.2**: 経験豊富なプログラマ/情報工学技術者の視点での第三者レビューを実施し、Critical 3件(thumbnails.dbの書込み順序とfile_id発行タイミングの矛盾、canonical行削除時の資産ロスト、files_fts同期トリガー欠落)・High 2件(EmbeddedItemの不要なテンソル保持、インデックス移行のピークメモリ)・Medium/Low数件(missing_sinceクリア漏れ、保持日数のハードコード、クエリベクトル正規化の明記漏れ、ログローテーション欠落)を解消した。
- **Rev.3**: 「外部ツールを含めて一貫してCLIとして動作するか」を点検し、CLIパッケージング(エントリポイント)・volume_guid解決方式・missing→deletedの無人実行対応・backupのCLIサブコマンド化(ops/volume.py・ops/maintenance.py・ops/backup.py新設)を確定した。
- **Rev.4**: CLI取扱説明書の執筆過程で、config.yamlの探索順序・GPU利用不可時の挙動(遅延チェック、GpuNotAvailableError)・進捗表示形式(scan_sessionsを正データとする)の3点が未確定であることが判明し、確定した。
- **Rev.5**: GUIラッパー設計の検討過程で、読み取り専用コマンドの構造化出力(JSON、SearchResultスキーマ)の欠落と、config検証専用コマンド(`config validate`)の欠落が判明し、追加した。
- **Rev.6**: 「強制終了からの再開性・外部ツール利用時のゴミの残留」の観点で点検し、GUIラッパーが孤立させた子プロセスとGUI再起動後の多重書込みによるfaissインデックス破損の恐れが判明し、OSレベルの排他ロック(ops/lock.py、AlreadyRunningError)による多重起動防止を追加した。
- **Rev.7**: SSD未調達のまま試運転を開始し後から調達した場合の「DB保存先(ssd_root)の安全な変更手段」が欠落していたため、`config relocate-ssd`(ops/relocate.py)を新設した。コピー完了・検証後にのみconfig.yamlをアトミックに切替え、中断時は次回最初からやり直す設計とし、誤操作防止の二段階Ctrl+Cガードを設けた。
- **Rev.8**: `backup run`は`VACUUM INTO`の「出力先が既に存在するとエラー」という仕様により、1回目が成功した後の2回目以降が常に失敗する欠陥があった。タスクスケジューラでの無人運用を壊す重大な問題のため、tmp名への書込み+`os.replace`方式に変更した。
- **Rev.9**: GUIから書込み系サブプロセスへ「Ctrl+Cと同義の中断信号」を送る具体的な手段が実機検証で判明していなかったため、`CREATE_NEW_PROCESS_GROUP`+`CTRL_BREAK_EVENT`と`signal.SIGBREAK`ハンドラの組合せを確定した。
- **Rev.10**: 試運転でGUIの進捗バーが動かないという報告を受けて調査し、`scan`の進捗表示が対象ファイルの総数(分母)を保持していなかったことが判明。`scan_sessions.files_total`を追加した。
- **Rev.11**: 試運転でGUIの「中断」ボタンがスキャンを止められないという報告を受けて調査し、Python 3.12のWindows venvの中継バイナリ(venvlauncher)構造により`CTRL_BREAK_EVENT`が実際にSIGBREAKハンドラを持つプロセス(孫プロセス)に届いていなかったことが判明。`sys._base_executable`を直接起動する方式(`imgdb_gui/pyexec.py`)に変更した。
- **Rev.12**: Rev.10の対象ファイル数計測が、計測完了までスキャン本体の開始を待たせていたため、計測を別スレッド(`count_files_background()`)でバックグラウンド化した。
- **Rev.13**: 「ドライブ全体しか登録できない」「表示名を変更できない」「登録を削除できない」という3点の要望を受け、`drives`に`subpath`列を追加してフォルダ単位の登録に対応し、`drives rename`・`drives delete`を追加した。内部参照をラベルからdrive_id基準へ切り替えた。
- **Rev.14**: GUIで「検索に失敗しました」の意味(0件か異常か)の問い合わせを受けて調査し、標準出力がパイプ接続時にPythonがOSのANSIコードページ(cp932)を既定にしてしまい、cp932で表現できない文字を含むファイル名があると`--format json`全体が`UnicodeEncodeError`で壊れる欠陥が判明。多言語混在データではほぼ確実に再現する深刻な問題だったため、CLI起動時の`sys.stdout/stderr.reconfigure(encoding="utf-8")`で解決した。
- **Rev.15**: 第三者視点でのコードレビュー(無駄な処理・リソース浪費・レアケースでのエラーの観点)を実施し、`backup run`のVACUUM INTO SQL構文エラー(シングルクオートを含む移行先パス)、検索処理のN+1問い合わせ、pHash総当たり比較の非ベクトル化、`config relocate-ssd`の移行先が移行元と同一の場合の分かりにくいエラー、`thumbnail.format`の検証欠落、GUIラッパーのJob Objectハンドルリークを解消した。チェックポイント頻度・スキャン中の全パス保持・削除処理のコミット頻度・CLIPモデル名検証・次元数検出の重複推論・ベクトル復元の非ベクトル化・GUI起動時のポート選定競合は、クラッシュ耐性等とのトレードオフを含むため対応を見送り、記録として残した。
- **Rev.16**: Rev.15で見送った各項目について、「ロバストであること」を基本方針として対応した。チェックポイント頻度は`vector_index.checkpoint.growth_ratio`で現在件数に比例させてO(N²)の累積書込みをO(N)に抑制。スキャン中の全パス保持は`sweep_missing()`をディスク実在確認方式に変更して不要化(同時に意味的にも正確になった)。`drives delete`/`maintenance confirm-delete`の削除処理は500件単位のチャンクでDBコミット・ベクトル削除をまとめ、クラッシュ時の再処理範囲を1チャンクに限定した。CLIPモデル名の検証は、遅延import設計を崩さない範囲で`load_clip_model()`内にて`open_clip.list_pretrained()`との照合を追加した。次元数検出はウォームアップ推論の出力を再利用して重複推論を解消し、ベクトル復元は`reconstruct_batch()`でベクトル化し、GUI起動時のポート選定競合は(uvicornの`fd`方式がWindowsでは使えないと判断したため)起動失敗検知による明確なエラー表示に置き換えた。
- **Rev.17**: 「英語キーワードの検索(`beach`)は期待通りだが日本語キーワード(`ビーチ`)では的外れな結果になる」という問い合わせを受けて調査した。既定のCLIPモデル(ViT-B-32/laion2b_s34b_b79k)のテキストトークナイザが英語中心のBPEであり、日本語を渡すと意味を持たないバイト断片に分割されてしまうため、画像embeddingとの対応関係が学習されておらず的外れな結果になることを実機で確認した。コードの不具合ではなくモデル選択に起因する既知の制約と判断し、英語キーワードでの検索を前提とする方針とした(多言語対応モデルへの切替は、画像コレクション全体の再埋め込みを要する大掛かりな変更になるため見送った)。あわせて、本書全体を再点検し、本文に残っていた各リビジョンの経緯説明を本章(変更履歴)へ集約し、本文は現行仕様のみの記述に整理した。この過程で8.2章`sweep_missing()`のインターフェース記述がRev.16の実装(ディスク実在確認方式)に追従しておらず旧シグネチャ(`seen_file_ids: set[int]`)のまま残っていたことが判明し、修正した。
- **Rev.18**: 「中止と再開を繰り返していたせいか対象数計測がおかしくなった。進捗が100%になった後もスキャンが継続している」という報告を受けて調査した。`count_files_background()`(8.3章)が、計測スレッドが停止指示(スキャン完了・中断)を受けた時点で即座にreturnしており、その時点までの最新件数を`files_total`へ反映する最後の1回を呼ばずに終わっていた欠陥と、計測スレッドがSQLiteの一時的なロック競合等で例外終了した場合、それ以降`files_total`が更新されなくなり、本来より少ない古い値のまま残り続ける欠陥の2つを修正した(10.2章)。後者は、`files_seen`(スキャン本体が実際に処理した件数、計測スレッドとは独立に増え続ける)が、更新が止まって動かなくなった`files_total`をいずれ上回ることで、進捗率が100%に貼り付いたまま実際には完了していないという症状として現れる。例外終了時は古い値を残さず`files_total`をNULLへ戻し、GUI・CLIともに「計測しています...」表示に戻るようにした。あわせて、GUIラッパーの進捗表示を「進捗(`files_added + files_updated`)」「スキップ(`files_skipped`、再開前に既にスキャン済みだったため確認だけで済んだ件数)」「対象総数(`files_total`)」の3つに分けて表示するよう変更した(GUIラッパー設計書参照)。
- **Rev.19**: 「使用している外部ツールの名前・版数・ライセンス種別を列挙するオプションが欲しい。一覧は決め打ちにせず、その都度ツール自体から取り出してほしい」という要望を受け、`imgdb licenses`(8.7章のops/licenses.py・10.1章・10.3章)を追加した。`importlib.metadata`経由で現在のPython環境にインストール済みの全パッケージ(pyproject.tomlの直接の依存関係に限らず、torch・numpy等の間接的な依存先も含む)を対象に、名前・版数・ライセンスを実行時に都度取得する(ソースコード中に固定の一覧は持たない)。GUIラッパーにも「情報」画面(GUIラッパー設計書参照)を追加し、同じ`imgdb licenses --format json`の結果を表示する。
- **Rev.20**: 実装との再照合により、本文が実装より先行して書かれたまま更新されていなかった箇所を修正した: 8.1章`VectorIndexCheckpointConfig`の既定値を実装(`every_n_vectors=5000`/`every_seconds=300.0`、基本設計10章と同一)に合わせて修正、`AppConfig`から存在しない`drives`フィールドを削除し登録ドライブはmetadata.dbで管理する旨を明記、3章の`drives`テーブルDDLに`volume_serial`・`notes`列を追加し`label`/`last_seen_at`のNOT NULL制約を外して実装(`schema_metadata.sql`)と一致させた、8.2章`register_drive`の引数順を実装(`volume_guid, label, capacity_bytes, subpath=""`)に合わせて修正、8.5章のインデックス移行検証は件数一致のみを行いサンプルクエリ比較は実装していないことを明記、10.3章`status --format json`の例から実際には出力されない`last_scan`キーを削除、10.1章の終了コード表に`scan`の1(Ctrl+C中断)・2(--drive/--drive-id未登録)と`search`の2(画像読み込み失敗)を追記した。
- **Rev.21**: 「英語版Windows環境でもそのまま使えるようにしてほしい」という要望を受け、表示言語切り替え機構(`imgdb/i18n.py`)を新設し、`--lang {en,ja}`(既定`en`)をグローバルオプションに追加した(10.1章)。GUIラッパー(`imgdb_gui/app.py`・Rev.17)にも同じオプションを追加し、同じ`imgdb.i18n`モジュールを共有する。
- **Rev.22**: 「私用/仕事用(クライアント別)でDBを切り替えたい。DBの保存先に共有ドライブ/クラウドストレージを指定し、他の人と共有したい」という要望(基本設計書21章・Phase5・計画)を受け、詳細設計を追加した。**本リビジョンは方針確定のみであり、実装はまだ行っていない。** config.pyに`SharingConfig`(`mode: "owner"|"readonly"`)を追加し、`"readonly"`時はHF_HOME/TORCH_HOMEをssd_root配下ではなくローカル専用ディレクトリへリダイレクトする(8.1章)。`ReadOnlyModeError`(終了コード7)を新設し、`main()`が書込み系サブコマンド(drives register/rename/delete、scan、maintenance confirm-delete/gc-thumbnails、index migrate、config relocate-ssd、新設`share publish`)の処理開始前に一元的に判定するようにした(9章・10.1章)。`ops/share.py`に`publish_share()`を新設し、既存の`ops/backup.py`のアトミック書込みヘルパーを再利用して、`ssd_root`と同一のディレクトリ構成(`db/`・`index/`)のスナップショットを共有先へ書き出す(8.7章)。既存の`backup run`(災害対策用、destへフラットに書き出す)とは目的・出力レイアウトが異なる独立したコマンドとし、既存の運用(タスクスケジューラでの週次実行)には影響を与えない。11章に`sharing.mode`の検証ルールを追加し、12章にテストケースを追加した。GUIラッパー側の詳細はGUIラッパー設計書Rev.21を参照。
- **Rev.23**: Rev.22の「1人(オーナー)固定・他は読み取り専用」という方式について、「複数人が交代で更新できるようにしたい」という要望(基本設計書21章Rev.7・計画)を受け、`SharingConfig.mode`に`"collaborative"`を追加した3値化を行った(8.1章)。`"collaborative"`では共有先に`sharing.shared_dest`で別途接続し、ローカルの`metadata.db`に新設の`sync_state`テーブル(`shared_dest`・`base_seq`・`publisher_id`)で直近のチェックアウト/公開の版番号を保持する。`ops/share.py`に`checkout_share()`・`check_and_merge()`を新設し、`publish_share()`を拡張して、公開直前に共有先の公開履歴(`history/`、追記専用)を確認し、競合が無ければ公開、別々のファイル/ドライブの追加のみで競合しなければ自動マージ、状態変更が重なって競合すれば自分の更新を破棄する楽観的並行性制御を追加した(8.7章・終了コード3)。この自動マージを安全にするため、ローカル連番だった`file_id`/`drive_id`を`volume_guid`・相対パス等から決定的に計算するグローバルなハッシュ値へ置き換える方針を確定し、既存DBを再スキャンなしで移行する`imgdb maintenance migrate-ids`(`ops/idmigrate.py`)を新設した(8.7章・10.1章)。11章に`"collaborative"`時の検証ルール(`shared_dest`必須、グローバルID移行済みであること)を追加し、12章に2者の競合シナリオを含む結合テストを追加した。**本リビジョンも方針確定のみであり、実装はまだ行っていない。** GUIラッパー側の詳細はGUIラッパー設計書Rev.22を参照。
- **Rev.24**: 経験豊富なプロジェクトマネジメント経験者の視点での第三者レビュー(基本設計書21章Rev.8)を受け、Rev.23の実装方針を以下のとおり見直した。**本リビジョンも方針確定のみであり、実装はまだ行っていない。** (1) 衝突検出(ソルト再計算)を移行ツール専用の処理から、`db/metadata.py`の共通関数`compute_drive_id`/`compute_file_id`へ切り出し、移行済みDBの`register_drive`/`insert_file`(8.2章)・`migrate_ids`(8.7章)の全てがこれを使う恒常的な仕組みに変更した。(2) 公開直前の差分計算を、曖昧だった「`scan_sessions`集計、またはローカル基準スナップショットとの比較」という両論併記から、チェックアウト/公開成功時点の軽量な基準テーブル`checkout_baseline_files`/`checkout_baseline_drives`(8.1章、thumbnails.dbは複製しない)との比較に一本化した。(3) 公開履歴(`history/`)を単一の追記ログから版番号ごとの排他的新規作成ファイルへ変更し、新設の`claim_seq()`(8.7章)に一本化した。`checkout_share()`の「最初の参加者」判定も特別扱いをやめ、claim_seqによる版番号1の確保という同じ経路に統一し、チェックアウト時に残っていたtest-and-set的な競合窓を解消した。(4) `check_and_merge()`の競合解決を、`conflicting_hashes`を実際に使った部分マージ(`action="partial_merge"`)に変更し、重なった`content_hash`だけを除外して残りは公開・マージするようにした(全差分が重なる場合のみ何も公開されない)。(5) 版番号確定の残存競合(クラウド同期フォルダ向け)のタイブレークを、`published_at`のようなウォールクロックから`publisher_id`の文字列比較のような決定的な基準へ変更した。(6) 公開後の再確認までの待機時間を`sharing.publish_recheck_delay_seconds`(既定10.0秒、8.1章・11章)としてconfig.yamlに明示した。9章・10.1章の終了コード3の説明、12章のテスト計画をいずれも上記に合わせて更新した。GUIラッパー側の詳細はGUIラッパー設計書Rev.24を参照。
- **Rev.25**: Rev.22〜24で確定した方針に基づき、imgdbパッケージ(CLI本体)側の実装を完了した。本章全体(3章のスキーマ・8.1章・8.2章・8.7章・9章・10.1章・11章・12章)から「計画」「現時点では未実装」の記述を外し、実装済みの仕様として記述し直した。実装にあたり、本文の方針から以下の2点を変更した: (1) `claim_seq()`(8.7章)は、21.4章・本章Rev.24時点では「一時ファイルへ書いてから`os.replace`を試みる」としていたが、renameは「既に存在すれば失敗する」という排他性を保証しないため、`os.open(path, os.O_CREAT|os.O_EXCL|os.O_WRONLY)`による直接の新規作成に変更した(8.7章)。(2) `migrate_ids()`(8.7章)が、直前の`scan`がインデックスのチェックポイント前に中断していた場合に`vectors.wal`(未チェックポイント分のベクトルを保持する書き込み先行ログ、`scan/runner.py`は次回`scan`開始時にのみこれを再生する)を移行対象に含めていなかった欠陥を実装レビューで発見し、移行前にWALを旧インデックスへ再生してから`iter_reconstruct`する処理と、移行成功後にWALを空へ戻す処理を追加して解決した(8.7章)。また、ドキュメント化が本文に欠けていた以下の実装詳細を追記した: `checkout_share()`の署名に`config_path`引数(呼び出し元のconfig.yaml自身のパス)が必要であること、`MergeDecision`データクラスの定義(`claimed_seq`・`publish_file_ids`・`publish_drive_ids`)、collaborativeモードでの実際の書き出し手順(「スクラッチマージ」、`_write_merged_snapshot()`)、スナップショットを別ディレクトリへコピーした後に`vector_index_state.index_file_path`を書き換える`_rewrite_index_file_path()`(いずれも8.7章)。新規23件のテスト(`tests/test_global_ids.py`・`tests/test_idmigrate.py`・`tests/test_sharing_config.py`・`tests/test_share.py`・`tests/test_cli_sharing.py`)を追加し、既存分を含め全テストが通ることを確認した。GUIラッパー側(GUIラッパー設計書12章)は本リビジョンの対象外で未着手のまま残っている。基本設計書Rev.9・CLI取扱説明書Rev.15を参照。
- **Rev.26**: 「検索結果にファイルのフルパスも表示してほしい」「メタデータ検索で画像の縦横のドット数・ファイルサイズをそれぞれ以上/以下で絞り込みたい」という要望を受け対応した。`MetadataDB.resolve_full_path(drive_id, rel_path, cache=None)`(8.2章)を新設し、`resolve_drive_root`で該当ドライブ/フォルダが接続中と判定できた場合のみ絶対パス文字列を返す(未接続時はNone、呼び出し側はrel_path+drive_labelで代替表示する)。`SearchResult`(8.6章)に`size_bytes`・`full_path`を追加し、`_to_result()`は`drive_label_cache`等と同様の検索1回あたりのキャッシュ(`full_path_cache`)を使ってN+1問い合わせを避ける。`search meta`(10.1章)に`--width`/`--height`/`--size`(`--size`のみバイト単位)を追加した。いずれも範囲式(`cli.py _parse_range_expr`、正規表現で検証)を受け取り、単一条件(`">=72"`)のほか、`and`で両条件を満たす行(範囲の内側、例: `">=72 and <=144"`)、`or`でいずれかを満たす行(範囲の外側、例: `"<=72 or >=144"`。`and`では表現できないためGUI側の「以上/以下」選択肢に`or`も用意する根拠になった)を指定できる。`run_meta_search()`(8.6章)に新設した`_range_condition()`がこれをSQLへ変換する(`op1`/`op2`は正規表現で`">="`/`"<="`の2値に限定済みのため、そのままSQLへ埋め込んでも injection の懸念はない)。当初`--width-min`/`--width-max`方式(AND専用)で実装したが、利用者からのフィードバックで「範囲の外側」を指定する手段が無いこと、2つの入力欄のどちらが以上/以下かが分かりにくいことが判明し、本リビジョン内で範囲式方式に改めた(CLIフラグの変更を伴うため、GUIラッパー設計書Rev.27時点の実装からは置き換えとなる)。あわせて、`run_meta_search()`が`--name`(name_like)指定時に他の条件(`--camera`/`--after`/`--before`/`--drive-label`)を無視していた不具合(利用者向け説明文は「組み合わせられる」としていたため、実装側の不備と判断)を修正し、name_likeを含むすべての条件がANDで組み合わせられるようにした。GUIラッパー側の詳細はGUIラッパー設計書Rev.27を参照。
- **Rev.27**: 「構築した画像特徴量のDBを利用して、選んだ画像の説明文を日本語で生成したい」という要望(基本設計書22章・Phase6)を受け対応した。CLIP検索とは独立した新しいモデル種別(VLM)として`VlmConfig`(8.1章、既定`Qwen/Qwen3-VL-8B-Instruct`・`quantization: "int8"`)・`load_vlm_model()`を追加し、`caption/describe.py`(新設、8.8章)の`generate_caption()`が画像ファイルを直接読み込んで日本語の説明文を生成する(CLIPの埋め込みは再利用しない)。`files`テーブルに`caption_ja`/`caption_model`/`caption_generated_at`列と、trigramトークナイザによる専用FTS5テーブル`files_caption_fts`(3章)を追加し、`MetadataDB.update_caption()`・`resolve_original_file()`(8.2章、GUIの`_resolve_original_file()`から切り出し共通化)を新設した。CLIに`imgdb describe --file-id <id> [--write-db]`(10.1章)を追加し、`--write-db`指定時のみ書込み系コマンドとして`sharing.mode=="readonly"`で拒否する(終了コード7)。`search meta`に`--caption`を追加し、`run_meta_search()`(8.6章)は3文字以上ならFTS、未満ならLIKEへフォールバックする(trigramは3文字未満のMATCHで常に0件を返す仕様のため)。GUIラッパー側の詳細はGUIラッパー設計書Rev.28を参照。
- **Rev.28**: 実機検証で、既に92,686件のファイルが登録済みの本番DBに対して`describe --write-db`を実行すると、ファイルを問わず`sqlite3.DatabaseError: database disk image is malformed`になる不具合が見つかった(実ディスクの物理破損ではない)。原因は、`files_caption_fts`(Rev.27で追加)を既存DBに対して`CREATE VIRTUAL TABLE IF NOT EXISTS`で追加しただけでは既存行が索引側(`files_caption_fts_data`等)へ反映されず、この状態で`files_caption_au`トリガーが未索引の行に対して`'delete'`コマンドを発行してFTS5が内部不整合を検出していたため。`MetadataDB.__init__()`に`_backfill_caption_fts()`(8.2章)を追加し、`schema_meta`のフラグで一度だけ既存行を索引へ反映するようにした。既存行がある状態からの移行を再現する回帰テスト(`tests/test_metadata_db.py::test_migration_backfills_caption_fts_for_preexisting_rows`)を追加した。
- **Rev.29**: 「VLMモデルファイルは常用しないこともあるので、必要な時にGUI/CLIからダウンロード・削除できるようにしたい」という要望(基本設計書22.7章)を受け対応した。`imgdb/config.py`に`vlm_cache_info()`・`download_vlm_model()`・`remove_vlm_model()`(8.1章、いずれも`huggingface_hub`のキャッシュAPIのみを使い、モデルをロードしない)を追加し、CLIに`imgdb model status/download/remove`(10.1章・10.3章)を新設した。GUIラッパー側の詳細はGUIラッパー設計書Rev.29を参照。
- **Rev.30**: 「CLIPと相性の良いVLMをいくつか選んでダウンロードできるようにし、選択時にストレージ・VRAM使用量を提示してほしい」という要望(基本設計書22.7章)を受け対応した。`imgdb/config.py`に`VlmModelPreset`データクラスと、CLIPと相性の良い(CLIP/SigLIP系ビジョンエンコーダを採用した)モデルを含む5件の候補`VLM_MODEL_PRESETS`(Qwen3-VL-2B/4B/8B-Instruct、llava-hf/llava-1.5-7b-hf、llava-hf/llava-v1.6-mistral-7b-hf。各々の推定ディスク使用量・quantization別の推定VRAM使用量・ビジョンエンコーダ種別を保持)・`find_vlm_preset()`・`set_vlm_model()`(8.1章)を追加した。`vlm_cache_info()`・`download_vlm_model()`・`remove_vlm_model()`の引数を`VlmConfig`全体からrepo id(`str`)へ変更し、config.yamlの現在値以外の任意のモデルも問い合わせ・取得・削除できるようにした(8.1章)。この変更で、一度もモデルをダウンロードしていない環境では`huggingface_hub.scan_cache_dir()`が`CacheNotFound`を出して`model list`が失敗する既存の欠陥が判明したため、`CacheNotFound`を未ダウンロード扱いに読み替える修正も合わせて行った。CLIに`imgdb model list`(候補一覧・推定サイズ/VRAM表示)・`imgdb model use --name`(使用モデルの切替、config.yamlへ保存)を新設し、`model status/download/remove`に`--name`(省略時はconfig.yamlの現在値)を追加した(10.1章・10.3章)。GUIラッパー側の詳細はGUIラッパー設計書Rev.30を参照。
- **Rev.31**: 「ドキュメントをコードに合わせて最新化してほしい。古い仕様やコードに依拠した記述が残っていないか、各ドキュメント間の一貫性も含めて再点検してほしい」という依頼を受け、実装(imgdb/config.py・db/metadata.py・db/schema_metadata.sql・search/*.py・ops/share.py等)との再照合を行った。3章のDDLに、実装には存在するが本書に記載が欠けていた`vector_index_state`・`schema_meta`・`sync_state`・`checkout_baseline_files`・`checkout_baseline_drives`の5テーブルを追加した。8.1章の`AppConfig`に欠落していた`thumbnail`/`backup`フィールドを追加し、`VectorIndexConfig`を実装の`thresholds: VectorIndexThresholds`(`flat_max_vectors`/`hnsw_max_vectors`)・`hnsw`/`ivf_pq`(dict)・`checkpoint: VectorIndexCheckpoint`という入れ子構造に合わせて修正した(誤って`VectorIndexCheckpointConfig`としていたクラス名・`every_seconds`の型も修正)。8.2章に欠落していた`resolve_full_path()`(Rev.26で追加)を追記した。8.7章に欠落していた`ShareResult`・`CheckoutResult`データクラスの定義を追記した。11章の検証ルールが、8.1章末尾で「AppConfigに`drives`フィールドは存在しない」と明記した内容と矛盾していた`drives[].volume_guid`の検証項目を削除し、`vector_index.thresholds.flat_max_vectors < hnsw_max_vectors`の記述を完全なパス表記に修正した。12.1章にPhase6(VLMキャプション・`model`サブコマンド)関連のテスト項目が1件も無かったため追加した。本文1行目の基本設計書参照Rev番号(Rev.10のまま)をRev.14へ更新した。8.7章の見出しのファイル名一覧に、同じ章で解説しているのに記載が漏れていた`share.py`・`idmigrate.py`を追加した。
