# 外付けHDD画像管理・類似検索システム 詳細設計書(Rev.21)

[English version](./ImageDB_DetailedDesign_EN.md)

基本設計書([ImageDB_BasicDesign.md](./ImageDB_BasicDesign.md) Rev.5)で確定した仕様に基づく詳細設計書。Phase1(imgdbパッケージ、CLI本体)・imgdb_gui(GUIラッパー)ともに実装済みで、試運転可能な段階にある。過去の検討経緯・各決定の背景は巻末の「変更履歴」を参照。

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
class VectorIndexCheckpointConfig:
    every_n_vectors: int = 5000   # チェックポイント(索引の永続化)を行う件数の下限
    every_seconds: float = 300.0  # 時間ベースのチェックポイント契機
    growth_ratio: float = 0.02    # 現在のベクトル数に対する比率で閾値を決める(下記参照)

@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig          # name, pretrained, device, batch_size, max_wait_ms, warmup_batches
    vector_index: VectorIndexConfig  # backend, flat_max_vectors, hnsw_max_vectors,
                                     # migrate_chunk_size, checkpoint: VectorIndexCheckpointConfig
    pipeline: PipelineConfig  # reader_threads, feature_backend, feature_workers, queue_sizes
    hashing: HashingConfig    # content_hash_algo='blake3', phash_hash_size
    lifecycle: LifecycleConfig
    # 登録済みドライブはconfig.yamlでは持たず、metadata.dbのdrivesテーブルで管理する
    # (基本設計書10章)。AppConfigにdrivesフィールドは存在しない。
```

**チェックポイント頻度(`vector_index.checkpoint`)**: インデックスへの書込みを永続化する間隔は、`every_n_vectors`件を固定の閾値として使うのではなく、`max(every_n_vectors, 現在のベクトル数 × growth_ratio)`を閾値とする。インデックスが成長するにつれて永続化1回あたりの書込み量(索引全体の再シリアライズ)も大きくなるため、固定の件数間隔のままだと累積の書込みI/O量がインデックス規模の2乗で増大する。閾値を現在件数に比例させることで、累積I/O量をインデックス規模に対して線形に抑える。小規模なインデックスでは`every_n_vectors`が下限として働き、クラッシュ時の再処理(redo)範囲が過度に大きくなることはない。

### 8.2 db/metadata.py

```python
class MetadataDB:
    def register_drive(self, volume_guid: str, label: str, capacity_bytes: int,
                        subpath: str = "") -> int: ...
    def resolve_drive_root(self, volume_guid: str, subpath: str) -> Path | None: ...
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
                     content_hash: str, canonical_file_id: int | None) -> int: ...
    def update_feature_result(self, file_id: int, phash: str, width: int,
                               height: int, exif: dict) -> None: ...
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
    meta_filters: dict | None = None   # date_from/date_to, camera, drive_label, name_like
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
    duplicate_count: int            # 同一content_hashを持つ他行の数(0なら重複無し)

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
def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]:
    """ファイル名/パスのname_like検索はfiles_fts(FTS5)をMATCHで使い、SQL側で
    top_k件にLIMITする(全件取得してからPython側で切り詰める方式は使わない)。"""

def embed_query_text(text: str, cfg: ClipConfig) -> np.ndarray: ...
def embed_query_image(path: Path, cfg: ClipConfig) -> np.ndarray:
    """いずれもload_clip_model(cfg)(8.1章)経由でモデルを取得する。
    device="cuda"指定でGPU不可ならここでGpuNotAvailableErrorが発生する(9章)。
    search text/image/similarコマンドでのみ呼ばれ、search dup(pHashのみ)・
    search metaでは呼ばれない。"""
```

### 8.7 ops/*(volume.py, maintenance.py, backup.py, lock.py, relocate.py, licenses.py)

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
    単なる空ファイル)。backup run・maintenance gc-thumbnails/check-consistency/
    review-missing、drives rename、各dry-runはfaissインデックス本体を
    書き換えないため対象外とし、scan実行中でも並行実行できる性質
    (backup run・基本設計書14章)を損なわない。"""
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
```

- ロガーはモジュール単位(imgdb.scan, imgdb.pipeline, imgdb.search 等)
- ログファイルはlogs/scan_YYYYMMDD_HHMMSS.log(基本設計7章のディレクトリ構成)、デフォルトINFO、--verboseでDEBUG
- `logging.handlers.RotatingFileHandler`相当でファイルサイズ上限(既定100MB)とバックアップ数(既定3)を設定し、長時間スキャン(累計23〜46時間)でのログ肥大化を防ぐ
- 1ファイル単位の例外(CorruptImageError等)はWARNINGでパスと理由を記録し処理続行
- 致命的例外はERRORでトレースバックを記録し、Writerのバッファをフラッシュしてaborted/failedへ
- `GpuNotAvailableError`はCLIPモデルをロードする直前(load_clip_model()内)でのみ判定する遅延チェック。`drives`/`maintenance`/`backup`/`index status`/`status`等、CLIPを使わないコマンドでは判定自体が行われないため、GPU非搭載機でも支障なく動作する
- `AlreadyRunningError`は処理開始前(パイプライン起動・インデックス移行・削除実行・移行コピー開始のいずれも始める前)に判定するため、ロック競合時はDB・faissインデックスへの書込みが一切発生しない状態で即座に終了する
- `RelocationError`はコピー開始前(移行先検証)またはコピー完了後(整合性検証)のいずれかの境界でのみ判定し、コピーの最中に判定することはない。いずれの場合も移行元のconfig.yaml・DB・faissインデックスには一切書き込みが発生しない(8.7章のops/relocate.py参照)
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

**出力形式の一般原則**: *読み取り専用の全コマンド*(表に◆で示す)は`--format table|json`を持つ(既定`table`)。操作系コマンド(scan, drives register/rename/delete, maintenance confirm-delete/gc-thumbnails, backup run, index migrate, config relocate-ssd)は結果が成否(終了コード)に尽きるため対象外。JSON出力の具体的なスキーマは10.3章で定義する。この原則はGUIラッパー(ImageDB_GUI_Design.md)が標準出力のテキストをパースせずに結果を描画できるようにするため採用した。

| コマンド | 主な引数 | 終了コード |
|---|---|---|
| drives register | --path(ドライブのルート、または任意のフォルダ), --label | 0=成功, 2=パス不正 |
| drives list ◆ | --format table\|json | 0 |
| drives rename | --drive-id, --label(新しい表示名) | 0=成功, 2=drive_id未登録またはラベル重複 |
| drives delete | --drive-id, --yes(無指定ならdry-runで対象件数のみ表示), --format table\|json(dry-run・実行結果の件数表示用) | 0=成功(dry-run含む), 2=drive_id未登録, 6=--yes指定時のみ、他の書込み操作が実行中 |
| scan --drive &lt;label&gt; または --drive-id &lt;id&gt; | --full(明示フルスキャン), --quiet(進捗1行表示を抑制) | 0=成功, 1=利用者によるCtrl+C中断, 2=--drive/--drive-idが未登録, 3=一部スキップあり, 4=ドライブ/フォルダ未接続, 5=GPU利用不可, 6=他の書込み操作が実行中 |
| search text/image/similar/dup/meta ◆ | --top-k, --after, --camera, --phash-threshold, --format table\|json | 0, 1, 2=search imageで指定した画像が存在しない/読み込めない, 5=GPU利用不可(text/image/similarのみ。dup/metaはCLIP不使用のため対象外) |
| export --query-id --out | (検索結果のHTML出力。生成されたHTMLをブラウザで開く行為自体は人間が行うものであり、CLI一貫性の対象外とする) | 0, 1 |
| maintenance check-consistency ◆ | --format table\|json | 0=問題なし, 3=問題検出(ログ参照) |
| maintenance review-missing ◆ | --retention-days(既定はlifecycle.missing_retention_days), --format table\|json。**読み取り専用**、何も変更しない | 0 |
| maintenance confirm-delete | --file-id(複数指定可) または --all-reviewed のいずれか必須、--yes(無指定ならdry-runで対象一覧のみ表示) | 0=成功(dry-run含む), 1=対象なし, 2=引数不正(--file-id/--all-reviewedどちらも未指定), 6=--yes指定時のみ、他の書込み操作が実行中 |
| maintenance gc-thumbnails | (孤立サムネイルの削除) | 0 |
| backup run | --dest(既定はconfig.yamlのbackup.dest), --tier 1\|2\|all(既定1) | 0=成功, 1=コピー失敗, 2=引数不正(--dest未解決) |
| index status ◆ / migrate --to | --format table\|json(statusのみ。migrateは操作系のため対象外) | 0, 1, migrateのみ6=他の書込み操作が実行中 |
| status ◆ | --format table\|json。実行中のscan_sessionがあれば進捗も表示する | 0 |
| licenses ◆ | --format table\|json。config.yamlの有無・妥当性に関わらず実行できる(config読込より前に処理する) | 0 |
| config validate ◆ | --config(省略時は10.0.1章の探索順序)、--format table\|json | 0=有効, 2=ConfigError(詳細をメッセージ表示) |
| config relocate-ssd --dest &lt;path&gt; | --dest(移行先フォルダ) | 0=成功(切替完了), 1=コピー失敗または整合性検証失敗【RelocationError、destはそのまま残り移行元は無傷】, 2=移行先が不正(空でない/空き容量不足/移行元と同一)【RelocationError】, 3=利用者が中断(二段階Ctrl+Cガード、移行元は無傷・次回は最初から), 6=他の書込み操作が実行中 |

> 終了コード6(`AlreadyRunningError`、8.7章のops/lock.py)は、`scan`/`index migrate`/`maintenance confirm-delete --yes`/`drives delete --yes`/`config relocate-ssd`が同一`ssd_root`に対して多重起動された場合に、処理を一切開始せず即座に返す。`backup run`・`maintenance gc-thumbnails`/`check-consistency`/`review-missing`・`drives register`/`list`/`rename`はこの対象外であり、`scan`実行中に実行しても従来通りブロックされない。`drives rename`・`drives delete`のdry-run(--yes無し)はDB書込みを一切行わないためロック対象外。
>
> `config relocate-ssd`の終了コード1〜3はいずれも「移行元データは無傷」という点で共通する。1と2はコピー自体が始まらない、または始まってもconfig.yamlを切り替える前に止まるケース、3は利用者自身が明示的に(二段階Ctrl+Cガードを経て)中断したケースである。中断・失敗後にdestへ残った不完全なコピーは、同じ`--dest`で再実行すれば自動的に消去されて最初からやり直される(8.7章のops/relocate.py)。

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
         "height": 3024, "duplicate_count": 0}
    ],
    "count": 30
}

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
- vector_index.thresholds.flat_max_vectors < hnsw_max_vectors であること
- vector_index.migrate_chunk_size は正の整数であること(既定100,000)
- vector_index.checkpoint.growth_ratio は0より大きく1以下であること(既定0.02、8.1章)
- pipeline.queue_sizes の各値は正の整数であること
- lifecycle.missing_retention_days は正の整数であること(既定90)
- thumbnail.format は `"jpeg"` であること(それ以外はConfigError)。imgdb_gui側のサムネイル配信が`image/jpeg`固定のため、ここで食い違いを検出する
- drives[].volume_guid は `{xxxxxxxx-xxxx-...}` 形式の正規表現で検証
- backup.dest はCLIの`--dest`未指定時のみ参照する既定値。指定されている場合はssd_rootと異なるドライブ(volume_guidが一致しない)であることを警告レベルで確認する(同一ドライブへのバックアップはSSD故障対策として無意味なため)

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
- config.resolve_config_path: `--config`指定時はそれを最優先、未指定時は`IMGDB_CONFIG`、さらに未指定時はカレントディレクトリの`.\config.yaml`の順で解決されること。いずれも無ければConfigErrorになること
- config.load_clip_model: device="cuda"でtorch.cuda.is_available()をFalseにモックした場合にGpuNotAvailableErrorが発生すること。device="cpu"の場合は同条件でも例外にならず警告ログのみで続行すること。model.clip.name/pretrainedがopen_clip.list_pretrained()に含まれない組み合わせの場合、モデルのダウンロードを試みずにConfigErrorが発生すること
- 進捗表示のレート制限: 200件未満の更新間隔、または2秒未満の時間間隔では進捗行が出力されないこと(過剰な出力の防止)
- 10.1章で◆印が付いた全コマンドについて、`--format json`出力が10.3章のスキーマに合致すること(キーの網羅性・型)。`--format`未指定時は従来のtable形式のままであること
- `imgdb config validate`: 正常なconfig.yamlでは終了コード0・`{"valid": true}`、不正な値(例: flat_max_vectors >= hnsw_max_vectors)では終了コード2・エラー内容を含むJSONを返すこと。この検証だけではSSD上のDB・インデックスに一切書込みが発生しないこと
- ops.lock.acquire_exclusive_lock: 同一ssd_rootに対し2回目の取得を試みると(別プロセスを模して)待たずに`AlreadyRunningError`が発生すること。1回目のロックを明示的に解放(またはそのプロセスを終了)した後は2回目の取得が成功すること
- ops.relocate.relocate_ssd_root: destが空でなく、かつ`.imgdb_relocating`/`.imgdb_relocated_ok`マーカー以外のファイルを含む場合、destがssd_rootと同一パスの場合、またはdest側の空き容量が移行元合計サイズより小さい場合に`RelocationError`が発生し、移行元・destのいずれも変更されないこと
- ops.relocate.relocate_ssd_root: コピー完了後、dest側で`PRAGMA integrity_check`またはvector_count不一致をモックして失敗させると`RelocationError`(終了コード1)になり、config.yamlが書き換わらないこと
- config.write_config: 書き出し中に例外を注入しても、tmp側のみが不完全になり既存のconfig.yaml自体は変化しないこと(os.replaceのアトミック性)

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
