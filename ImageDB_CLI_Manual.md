# imgdb CLI 取扱説明書(Rev.21)

[English version](./ImageDB_CLI_Manual_EN.md)

外付けHDD画像管理・類似検索システム「imgdb」の、CLI(コマンドラインツール)としての取扱説明書です。

> [!NOTE]
> 本書は[基本設計書](./ImageDB_BasicDesign.md)(Rev.14)・[詳細設計書](./ImageDB_DetailedDesign.md)(Rev.31)で確定した仕様に基づいて作成したマニュアルです。Phase1実装(imgdb本体)は完了しています。Phase5(マルチプロファイル管理・複数人での共有、5.11章・基本設計書21章)はCLI本体(imgdbパッケージ)側・GUIラッパー側(GUIラッパー設計書12章)ともに実装済みです([GUI取扱説明書](./ImageDB_GUI_Manual.md)4.9章参照)。実際の挙動(エラーメッセージの文言、出力フォーマットの細部など)に差異が見つかった場合は本書を実機に合わせて更新してください。過去の改訂内容・経緯は巻末の「変更履歴」を参照してください。

---

## 目次

1. [前提ハードウェア構成](#1-前提ハードウェア構成)
2. [真っ新なWindowsへの導入手順](#2-真っ新なwindowsへの導入手順)
3. [起動前に行う設定・準備作業](#3-起動前に行う設定準備作業)
4. [起動方法](#4-起動方法)
5. [操作手順](#5-操作手順)
6. [終了手順](#6-終了手順)
7. [想定されるエラーと対処](#7-想定されるエラーと対処)
8. [導入・実行による環境への影響](#8-導入実行による環境への影響)

---

## 1. 前提ハードウェア構成

| 項目 | 要件 | 備考 |
|---|---|---|
| OS | Windows 11(64bit) | 開発・実機検証はWindows 11 Pro(10.0.26300)。Windows 10での動作は未検証 |
| CPU | 特に指定なし | 画像デコード・ハッシュ計算に使われる。コア数が多いほどスキャンが速くなる |
| GPU | NVIDIA製、CUDA対応 | 類似検索の特徴量抽出(CLIP推論)に使用。VRAM 8GB以上を推奨。実機検証はRTX4080(VRAM16GB)で実施 |
| RAM | 16GB以上(32GB推奨) | 画像枚数が増えるとベクトル検索用インデックスがメモリを使う(100万件規模で数GB、500万件規模で約12GB)。32GBあれば基本設計書13章の設計上限(500万件)まで安全に運用できる |
| ディスク(システム) | 空き10GB以上 | Python本体とライブラリ一式(torch等)で約4.4GB使用 |
| 外付けHDD | 画像を保存している既存のHDD(USB3.0接続) | **imgdbはこのHDDに一切書き込みを行わない(読み取り専用)** |
| 外付けSSD | DB・サムネイル・検索用インデックスの保存先(USB3.0接続) | 容量目安: 現状データ(約160万枚)で数十GB、将来1000万枚規模で数百GB(基本設計書11章) |

> GPUが無い、またはCUDAが利用できない環境でも起動自体は可能な設計ですが、特徴量抽出がCPU実行になり著しく遅くなります(未検証)。本書はGPUが利用できる環境を前提に説明します。

---

## 2. 真っ新なWindowsへの導入手順

### 2.1 Pythonのインストール

1. [python.org](https://www.python.org/downloads/)からPython 3.12系のインストーラをダウンロードし実行する
2. インストーラの最初の画面で**「Add python.exe to PATH」に必ずチェックを入れる**(これを忘れると以降のコマンドが動かない)
3. インストール完了後、ターミナル(PowerShell)で確認:
   ```powershell
   python --version
   pip --version
   ```

### 2.2 GPUドライバの確認

NVIDIA製GPUを使う場合、最新のGame Ready/Studioドライバを[NVIDIA公式サイト](https://www.nvidia.com/Download/index.aspx)からインストールしておく。**CUDA Toolkitを別途フルインストールする必要はない**(後述のtorchのCUDA版パッケージにランタイムが同梱されるため)。ドライバ導入後、以下で認識を確認する:

```powershell
nvidia-smi
```

GPU名・VRAM容量が表示されればOK。

### 2.3 リポジトリの取得

```powershell
git clone https://github.com/himayah/ImagesDB.git
cd ImagesDB
```

(gitを使わない場合は、GitHubの「Code → Download ZIP」で取得して展開してもよい)

### 2.4 Python仮想環境の作成

他のPythonプロジェクトと依存関係が衝突しないよう、専用の仮想環境を作る。

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
```

(以降のコマンドは、この仮想環境を有効化した状態のターミナルで実行する。ターミナルを閉じたら次回は`.venv\Scripts\Activate.ps1`を再実行する)

### 2.5 torch/torchvision(CUDA版)のインストール

> [!WARNING]
> **ここが最大の注意点です。** `pip install torchvision`のように素のPyPIからインストールすると、CPU専用版が入り、しかも**エラーも警告も出ないままGPUが使われなくなります**(実機検証で再現済み、基本設計書18章)。必ず以下の手順通り、CUDA版の配布元を指定してインストールしてください。

```powershell
pip install torch==2.5.1 torchvision==0.20.1 --index-url https://download.pytorch.org/whl/cu121
```

インストール後、必ず確認する:

```powershell
python -c "import torch; print(torch.__version__, torch.cuda.is_available())"
```

`2.5.1+cu121 True` のように`True`が表示されればGPUが使える状態。`False`や`+cpu`と表示された場合は、この手順を`--force-reinstall --no-deps`付きでやり直す。

### 2.6 残りの依存パッケージのインストール

以降の作業でtorch/torchvisionが意図せず上書きされないよう、リポジトリ同梱の`scripts/constraints.txt`を使って固定しながらインストールする。

```powershell
pip install -c scripts\constraints.txt open_clip_torch faiss-cpu imagehash blake3 pillow pyyaml
```

インストール後、再度`python -c "import torch; print(torch.cuda.is_available())"`でCUDAが`True`のままであることを確認する(他パッケージの依存関係で巻き込まれて上書きされることがあるため)。

### 2.7 imgdb本体のインストール

リポジトリルートの`pyproject.toml`(詳細設計書10.0章)を使って導入する。

```powershell
pip install -e .
```

インストール後、コマンドとして使えることを確認する:

```powershell
imgdb --help
```

---

## 3. 起動前に行う設定・準備作業

> [!NOTE]
> **本章の操作を行う前提**: 2章で作成した仮想環境を有効化した状態のターミナルで作業する。新しいターミナルを開いた場合は、リポジトリを配置したフォルダに移動し、次を実行してから以降のコマンドを打つ。
> ```powershell
> .venv\Scripts\Activate.ps1
> ```

### 3.1 外付けSSD・HDDの接続

画像が入った外付けHDDと、DB保存用の外付けSSDをPCに接続する(いずれもUSB3.0ポート推奨)。接続後、Windowsのエクスプローラーでドライブレター(例: `D:`が画像HDD、`E:`がSSD)を確認する。

### 3.2 config.yamlの作成

SSD上に作業用フォルダを作り、設定ファイルを配置する(基本設計書7章のディレクトリ構成)。

```powershell
mkdir E:\ImageDB\config
notepad E:\ImageDB\config\config.yaml
```

以下を参考に記入する(基本設計書10章の設定例がベース):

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
  dest: "F:\\ImageDB_Backup"   # 別ドライブを用意できる場合のみ(4章参照)
pipeline:
  reader_threads: 1
  feature_backend: "thread"
  feature_workers: 6
  queue_sizes: { raw_bytes: 50, feature: 256, embedding: 1000 }
drives: []   # ここは空のままでよい。3.4節のdrives registerで自動的に追記される
```

`ssd_root`は実際に用意したSSDのドライブレターに合わせて書き換える。`thumbnail.format`は`"jpeg"`固定(他の値を指定するとconfig検証で拒否される)。`vector_index.checkpoint.growth_ratio`は0より大きく1以下の値を指定する(既定0.02。インデックスへの書込み頻度を現在のベクトル数に応じて自動調整するための係数で、通常は変更不要)。記入後は、スキャン等を実行する前に設定の妥当性だけを確認できる(詳細設計書10.1章)。

```powershell
imgdb --config E:\ImageDB\config\config.yaml config validate
```

問題が無ければ`{"valid": true}`相当のメッセージが表示される(終了コード0)。項目に誤りがある場合は該当箇所がエラーメッセージに示される(終了コード2)ので、修正してから再実行する。`model.clip.name`/`pretrained`の組み合わせが`open_clip`で認識できない場合も含め、設定の誤りは実行時(モデルを実際に使う直前)に`ConfigError`として検出される。

### 3.3 imgdbに設定ファイルの場所を伝える

`imgdb`は起動のたびに設定ファイルの場所を知る必要がある。探索順序は次の通り確定している(詳細設計書10.0.1章)。

1. `--config <path>`オプション(コマンドごとに明示指定、4.1節)
2. 環境変数`IMGDB_CONFIG`
3. カレントディレクトリの`.\config.yaml`
4. いずれも無ければエラー(終了コード2)で即終了する

最も簡単なのは環境変数を設定しておく方法(PowerShellを開くたびに自動で読まれるようにするには、PowerShellプロファイルに追記する)。

```powershell
$env:IMGDB_CONFIG = "E:\ImageDB\config\config.yaml"
```

### 3.4 ドライブの登録

画像が入っている外付けHDDを、ラベル名を付けてimgdbに登録する(初回のみ)。

```powershell
imgdb drives register --path D:\ --label "HDD-01"
```

登録状況の確認:

```powershell
imgdb drives list
```

### 3.5 初回のみ必要なネットワーク接続

類似検索に使うCLIPモデルの重み(約580MB)は、初回の`scan`または`search`実行時にHugging Face Hubから自動ダウンロードされる。**このときだけインターネット接続が必要**で、以後はSSD上にキャッシュされるため完全にオフラインで動作する。社内NW等でインターネットに出られない環境では、事前に一度だけネットワークにつながる環境で実行しておくこと。

> Windowsで開発者モードを有効にしていない場合、このキャッシュはシンボリックリンクではなくファイルの実コピーとして保存され、ディスク使用量がやや増える(基本設計書18章)。動作に問題はないため、気にする必要がなければそのままで構わない。

---

## 4. 起動方法

> [!NOTE]
> **本章の操作を行う前提**: 2章で作成した仮想環境を有効化した状態のターミナルで作業する。新しいターミナルを開いた場合は、リポジトリを配置したフォルダに移動し、次を実行してから以降のコマンドを打つ。
> ```powershell
> .venv\Scripts\Activate.ps1
> ```

imgdbは常駐するアプリケーションではない。**コマンドを実行するたびにそのコマンドの処理を行い、終わればプロセスは終了する**(いわゆる「起動した状態が続く」ものではない)。基本の呼び出し方は次の形。

```text
imgdb [--config <path>] [--verbose] <サブコマンド> [サブコマンド固有のオプション]
```

### 4.1 グローバルオプション

| オプション | 説明 |
|---|---|
| `--config <path>` | 使用するconfig.yamlの場所を明示する。省略時は環境変数`IMGDB_CONFIG`、さらに省略時はカレントディレクトリの`.\config.yaml`を探す |
| `--verbose` | ログ出力をDEBUGレベルにする(通常は何も付けなくてよい。詳細設計書9章) |
| `--quiet` | `scan`の進捗1行表示を抑制する(ログファイルへの記録は抑制されない。`scan`のみが対象で、`config relocate-ssd`・`index migrate`・`backup run`の進捗表示は`--quiet`では抑制できない。5.2章・詳細設計書10.2章) |
| `--lang {en,ja}` | 画面に表示するメッセージの言語を切り替える。既定は`en`(英語)。英語版Windows環境でもそのまま使えるよう、英語を既定とし、日本語で使いたい場合のみ`--lang ja`を明示する。GUIラッパーから起動されたCLIサブプロセスにも、GUI自身の`--lang`設定がそのまま引き継がれる(GUIラッパー設計書3章) |
| `--version` | imgdbのバージョンを表示して終了する |
| `--help` | コマンド一覧・使い方を表示して終了する |

### 4.2 最初の起動例

```powershell
imgdb --help
```

これでエラーなくサブコマンド一覧が表示されれば、導入は成功している。

---

## 5. 操作手順

> [!NOTE]
> **本章の操作を行う前提**: 2章で作成した仮想環境を有効化した状態のターミナルで作業する(新しいターミナルを開いた場合は`.venv\Scripts\Activate.ps1`を再実行する)。さらに、各コマンドがconfig.yamlの場所を解決できる必要がある。環境変数`IMGDB_CONFIG`を設定済み(3.3節)でなければ、以下の各コマンド例の`imgdb`の直後に`--config <config.yamlのパス>`を付けて実行する。

典型的な利用の流れ:

```mermaid
flowchart LR
    A["drives register<br/>(初回のみ)"] --> B["scan<br/>(初回=フル、以後=増分)"]
    B --> C["search<br/>(テキスト/画像/類似/重複/メタデータ)"]
    C --> D["export<br/>(検索結果をHTML出力)"]
    B -.定期的に.-> E["backup run"]
    B -.必要に応じて.-> F["maintenance *<br/>(整合性確認・missing整理)"]
```

### 5.1 ドライブ管理

```powershell
# 新しいドライブ(ルート全体)を登録する
imgdb drives register --path D:\ --label "HDD-01"

# フォルダ単位で登録することもできる(配下を再帰的にスキャン対象にする)
imgdb drives register --path D:\Photos\2024 --label "2024年の写真"

# 登録済みドライブ/フォルダの一覧を見る(1列目がdrive_id)
imgdb drives list

# 他のプログラム(GUIラッパー等)から読み込みたい場合はJSON形式でも出力できる
imgdb drives list --format json
```

表示名(ラベル)は後から変更できる。`--drive-id`には`drives list`の1列目に表示されるIDを指定する(ラベルは変更されうるため、識別には常にこの内部IDを使う)。

```powershell
imgdb drives rename --drive-id 1 --label "2024年の写真(整理後)"
```

登録を削除すると、そのドライブ/フォルダからスキャンした分のメタデータ・サムネイル・類似検索用データがDBから完全に削除される(元画像のファイルそのものは一切削除されない)。既定はdry-run(件数だけ表示し何も変更しない)で、`--yes`を付けて初めて実行される。元に戻せないため、`--yes`を付ける前に必ず件数を確認すること。

```powershell
# まずは何件削除されるかを確認する(dry-run、何も変更しない)
imgdb drives delete --drive-id 1

# 確認した上で実際に削除する
imgdb drives delete --drive-id 1 --yes

# --format jsonを付けると{"file_count": <件数>, "executed": <実行したかどうか>}を返す
imgdb drives delete --drive-id 1 --format json
```

### 5.2 スキャン(画像の取り込み)

```powershell
# 登録済みラベルを指定してスキャン
imgdb scan --drive HDD-01

# drive_idを指定することもできる(ラベルが変更されても影響を受けない)
imgdb scan --drive-id 1
```

`--drive`と`--drive-id`はどちらか一方だけを指定する(両方指定するとエラー)。

- 初回はフルスキャン、2回目以降は自動的に差分(増分)スキャンになる(基本設計書8章)
- 明示的にフルスキャンし直したい場合は `--full` を付ける
- 対象ファイル数の計測はスキャン本体とは別スレッドでバックグラウンドで行われ、スキャン自体の開始を待たせない(詳細設計書10.2章)。計測が終わるまでは標準エラー出力に`[scan] <処理済み> 件処理(対象ファイル数を計測しています...)`と表示され、計測が終わると(または計測中でも暫定値が分かった時点で)以下のように進捗率付きの表示に切り替わる。この対象ファイル数(分母)はGUI版のプログレスバーにもそのまま使われるが、計測が追いつくまでの間は分母が増え続け、進捗率が一時的に下がって見えることがある:
  ```text
  [scan] 12345/160000 (7.7%)
  ```
  いずれも2秒ごとに更新され、`--quiet`を付けるとこの表示を抑制できる。スキャンが完了すると`[scan] 完了: <処理済み>件処理(追加n/更新n/スキップn/見つからなくなったn件)`という要約が1行表示される
- スキャンの進捗は、別のターミナルで`imgdb status`を実行しても確認できる(scan_sessionsの実行中セッションをそのまま表示するだけなので、スキャンを止めずに安全に確認できる)
- 1.6TB規模のデータで初回フルスキャンは**数時間(目安3.7〜7.4時間)**かかる(基本設計書12章)。PCをスリープさせずに実行すること

### 5.3 検索

```powershell
# テキストで類似画像を検索(「〜に似た画像」ではなく「〜の内容の画像」を探す)
# --after(撮影日の下限)・--camera(カメラ名)で絞り込める(どちらも省略可)
imgdb search text "beach" --top-k 30 --after 2018-01-01 --camera "Canon"

# 手元の画像ファイルに似た画像を検索
imgdb search image .\query.jpg --top-k 30

# 登録済みのファイルIDに似た画像を検索
imgdb search similar --file-id 12345 --top-k 20

# ほぼ同一の重複画像を探す(起点ファイル--file-idを省略するとDB内の任意の1件が起点になる)
imgdb search dup --phash-threshold 6

# 起点ファイルを明示して重複を探す
imgdb search dup --file-id 12345 --phash-threshold 6

# ファイル名・撮影日・カメラ・保存先ドライブで絞り込む(embeddingを使わない、高速なメタデータ検索)
imgdb search meta --name "IMG_" --camera "Canon" --after 2020-01-01 --before 2020-12-31 --drive-label "HDD-01"

# 画像の横/縦のドット数(px)・ファイルサイズ(バイト)でも絞り込める(--width/--height/--sizeは
# いずれも省略可。値は">=72"のような範囲式で、"and"で両方満たす行(範囲の内側)、
# "or"でいずれかを満たす行(範囲の外側)を指定できる。上記の他の条件とはANDで組み合わせられる)
imgdb search meta --width ">=3000"
imgdb search meta --width ">=1920 and <=4000"
imgdb search meta --width "<=100 or >=4000"
```

> **検索キーワードは英語を使うこと。** 既定のCLIPモデル(ViT-B-32 / laion2b_s34b_b79k)のテキスト側は英語中心の語彙で学習されているため、日本語(例: 「ビーチ」)を渡すと単語として認識されず、画像の内容とは無関係な結果になる。これはモデルの特性による既知の制約であり、不具合ではない(`search image`・`search similar`・`search dup`・`search meta`は画像/メタデータそのものを使うため、この制約の影響を受けない)。

いずれも`--format json`を付けると、画面表示用の表の代わりに構造化されたJSONを出力する(詳細設計書10.3章)。人が読む場合は不要だが、GUIラッパー等の別プログラムから結果を取り込む場合に使う。

### 5.3.1 画像の説明文を日本語で生成する(describe)

Vision-Language Model(VLM、既定`Qwen/Qwen3-VL-8B-Instruct`)を使い、選んだ1枚の画像について日本語の説明文を生成する(基本設計書22章・Phase6)。CLIP検索とは別のモデルを都度ロードするため、初回実行はモデルのダウンロードを含めて数分かかることがある。

```powershell
# file_idを指定して説明文を生成する(表示のみ、DBには保存しない)
imgdb describe --file-id 12345

# --write-dbを付けると、生成した説明文をfiles.caption_jaへ保存する
imgdb describe --file-id 12345 --write-db

# 保存した説明文は search meta --caption で全文検索できる(3文字以上ならFTS、
# 1〜2文字ならLIKEへ自動的にフォールバックする)
imgdb search meta --caption "海辺"

# --format jsonを付けると{"file_id","caption_ja","model","written"}を返す(--write-db未指定でも同形式)
imgdb describe --file-id 12345 --format json
```

元ファイルの実体が置かれているドライブ/フォルダが接続されていない場合はエラーになる(サムネイルへの代替は行わない、終了コード1)。GPUが使えない状態で`model.vlm.device: cuda`のままだと、CLIP検索と同様にエラーで終了する(終了コード5)。

### 5.3.2 説明文生成モデルの選択・ダウンロード・削除(model)

VLMモデルの重みファイルは数GB〜十数GBと大きく、説明文生成機能を使わない間はディスクを占有するだけになる。`describe`実行時の自動ダウンロードとは別に、使う時だけ明示的にダウンロードし、不要になったら削除できる(基本設計書22.7章・Phase6)。また、CLIPと相性の良い(CLIP/SigLIP系ビジョンエンコーダを採用した)モデルを含む候補一覧から任意に選んで使用モデルを切り替えられる(Phase6拡張)。status/list/download/removeはモデルをロードしない軽い処理のため、GPUが無い環境でも実行できる。

```powershell
# 選択可能なモデルの一覧を見る(各モデルの推定ディスク使用量・推定VRAM使用量・
# ビジョンエンコーダの種類・ダウンロード済みかどうか・現在使用中かどうかを含む)
imgdb model list

# 現在config.yamlのmodel.vlm.nameに設定されているモデルのダウンロード状態・使用容量を確認する
imgdb model status

# 任意のモデルの状態を確認する(--name省略時はconfig.yamlの現在値が対象)
imgdb model status --name Qwen/Qwen3-VL-4B-Instruct

# まだダウンロードしていなければ取得する(describeの初回自動ダウンロードと同じ保存先を使う。
# --name省略時はconfig.yamlの現在値、ダウンロード前に推定サイズ・VRAM使用量を表示する)
imgdb model download --name llava-hf/llava-1.5-7b-hf

# 不要になったら削除する(disk使用量を解放する。再度使う場合は再ダウンロードされる)
imgdb model remove --name llava-hf/llava-1.5-7b-hf

# 以後describe/GUIの「説明文を生成」が使うモデルを切り替える(config.yamlへ保存するのみで、
# 自動ダウンロードはしない。未ダウンロードならdescribe実行時に自動的にダウンロードされる)
imgdb model use --name Qwen/Qwen3-VL-4B-Instruct
```

`list`/`status`/`download`/`remove`/`use`いずれも`--format json`に対応する。

`model list`が提示する候補(`imgdb/config.py`の`VLM_MODEL_PRESETS`)は以下の通り。disk/VRAMの数値はHugging Faceのモデルカード等から得た概算値で、実行環境により変動する目安。`--name`には一覧に無い任意のHugging Face repo idも指定できる(transformersの`AutoModelForImageTextToText`/`AutoProcessor`で動作するモデルに限る)。

| repo id | 概算パラメータ数 | ビジョンエンコーダ | 概算ディスク | 概算VRAM(none/int8/int4) |
| --- | --- | --- | --- | --- |
| `Qwen/Qwen3-VL-2B-Instruct` | 2B | Qwen3-VL専用 | ~4.5GB | ~6.0/3.5/2.5GB |
| `Qwen/Qwen3-VL-4B-Instruct` | 4B | Qwen3-VL専用 | ~8.0GB | ~9.5/5.0/3.0GB |
| `Qwen/Qwen3-VL-8B-Instruct`(既定) | 8B | Qwen3-VL専用 | ~16.0GB | ~18.0/9.5/5.5GB |
| `llava-hf/llava-1.5-7b-hf` | 7B | OpenAI CLIP ViT-L/14-336px | ~14.0GB | ~15.5/7.7/4.7GB |
| `llava-hf/llava-v1.6-mistral-7b-hf` | 7B | OpenAI CLIP ViT-L/14-336px(高解像度) | ~15.0GB | ~16.5/8.5/5.0GB |

LLaVA系はCLIPのビジョンエンコーダを直接採用しているが、LLMが英語中心のため、`model.vlm.prompt`の日本語指示に対する説明文の精度・流暢さはQwen3-VL系に劣る可能性がある。

### 5.4 検索結果の閲覧(HTML出力)

```powershell
imgdb export --query-id <直前の検索で表示されたID> --out .\result.html
```

生成された`result.html`をダブルクリックしてブラウザで開くと、サムネイル付きの一覧が見られる。**このHTMLを見る操作自体はCLIの範囲外で、人間がブラウザで行う**(詳細設計書10章)。

### 5.5 メンテナンス

```powershell
# metadata.dbとthumbnails.dbの整合性をチェック(読み取り専用)
imgdb maintenance check-consistency

# 90日以上見つからないファイルの一覧を見る(読み取り専用、何も変更しない)
imgdb maintenance review-missing

# 保持日数を一時的に変える場合(config.yamlのlifecycle.missing_retention_daysを上書きする)
imgdb maintenance review-missing --retention-days 30

# 一覧を確認した上で、実際にdeleted状態にする(--yesを付けない限り何も変更されない)
imgdb maintenance confirm-delete --all-reviewed --yes

# file_idを個別に指定することもできる(--file-idは複数回指定可能)
imgdb maintenance confirm-delete --file-id 101 --file-id 102 --yes

# 孤立したサムネイルを削除する
imgdb maintenance gc-thumbnails
```

`confirm-delete`は対話的な確認(y/nの入力待ち)を行わない設計。`--yes`を付け忘れた場合は「これを消します」という一覧が表示されるだけで、実際には何も変更されない(dry-run)。削除処理そのものは内部で500件単位にまとめて行われるため、対象件数が多い場合でも1件ごとに個別処理するより大幅に高速である。

`check-consistency`と`review-missing`は`--format json`にも対応している(詳細設計書10.3章)。

### 5.6 バックアップ

```powershell
imgdb backup run --dest F:\ImageDB_Backup --tier 1
```

- `--tier 1`(既定): metadata.dbとベクトルインデックスのみ(必須、週1回目安)
- `--tier 2`または`--tier all`: サムネイルDBも含める(任意)。**実装上`--tier`は`1`/`2`以外の値(誤字等)を全て`all`として扱う**(エラーにはならない)。意図せずサムネイルDBまでバックアップしてしまわないよう、`--tier`は`1`・`2`・`all`のいずれかを正確に指定すること
- `--dest`を省略した場合、config.yamlの`backup.dest`が設定されていればそれが使われる。`--dest`省略かつ`backup.dest`も未設定の場合は「`--dest` が未指定で、config.yamlのbackup.destも設定されていません」というエラーで終了コード2になる
- スキャン実行中でもバックアップを実行してよい(SQLiteの`VACUUM INTO`機構により安全、詳細設計書8.7章)
- Windowsのタスクスケジューラに同じコマンドを登録すれば自動化できる(対話確認が無いため無人実行可能)
- **同じ`--dest`に対して何度実行しても(前回が正常終了していても、中断・クラッシュで終わっていても)問題なく成功する**(詳細設計書8.7章)。内部的には一時ファイルへコピーしてから正式名へ置き換える方式のため、前回分の後始末を手動で行う必要は無い。置き換えが完了するまで前回の正常なバックアップは変更されないため、今回の実行が失敗しても前回分が失われることはない

### 5.7 ベクトルインデックスの状態確認・移行

```powershell
# 現在のインデックス方式・件数を確認
imgdb index status

# 件数が閾値に近づいたら移行する(基本設計書13章)
imgdb index migrate --to hnsw
imgdb index migrate --to ivf_pq
```

`index status`は`--format json`にも対応している(`migrate`は実行コマンドのため対応しない)。

`index migrate`の実行中に中断(`Ctrl+C`・強制終了等)すると、構築中だった新しいインデックスは**再開ではなく最初からやり直し**になる(旧インデックスは無傷で検索に使い続けられる、7章)。移行自体は数分程度(実測速度から500万件規模でも6分前後)で済むため、`config relocate-ssd`(5.9章)のような中断前の二段階確認は設けていない。

### 5.8 全体状況の確認

```powershell
imgdb status
```

登録ドライブ数、総ファイル数、最終スキャン日時、インデックスの種類・件数などをまとめて表示する。実行中のスキャンがあればその進捗も表示される(5.2章)。`--format json`での出力にも対応している。

### 5.9 DBの保存先を変更する(引っ越し)

SSD未調達のまま内蔵ドライブ等の一時的な場所で試運転を行い、後からDB保存用のSSDを調達した場合などに、`ssd_root`を既存データを失わずに新しい場所へ移す。

```powershell
imgdb config relocate-ssd --dest E:\ImageDB
```

- 移行先(`--dest`)は空のフォルダを指定する(存在しないフォルダは事前に作成しておく)。空き容量が移行元の合計サイズ未満だと開始前にエラーになる。移行先に現在の`ssd_root`と同一のフォルダを指定した場合も、コピーを試みる前に明確なエラーで中止する
- 実行すると、db/・index/配下を丸ごと移行先へコピーしたあと整合性を検証し、検証に通った場合にのみ`config.yaml`の`paths.ssd_root`が新しい場所へ切り替わる。**コピー中・検証中は移行元に一切書き込まないため、途中で何が起きても移行元データは無傷のまま**
- コピーは差分再開に対応していない。**中断すると次回は最初からやり直しになる**(数十〜数百GB規模だと数時間かかる場合がある)。このため`Ctrl+C`を1回押しただけでは中断されず、「中断すると最初からやり直しになります。本当に中断する場合は10秒以内にもう一度Ctrl+Cを押してください」という警告が表示されるだけで処理が続く。本当に中断したい場合は10秒以内に2回目の`Ctrl+C`を押す
- `taskkill /F`での強制終了やPCのクラッシュ等、警告を出す機会が無い終了の場合は、常に「次回は最初からやり直し」側の挙動になる。移行先に残った不完全なコピーは、同じ`--dest`で再実行すれば自動的に消去されてから最初からやり直されるため、手動で片付ける必要はない
- 完了しても**移行元フォルダは自動削除されない**。新しい場所で問題なく動作することを確認してから、利用者が手動で削除する
- 実行中は、同じ`ssd_root`に対する`scan`/`index migrate`/`maintenance confirm-delete --yes`/`maintenance migrate-ids`/`drives delete --yes`/`share checkout`を同時に実行できない(8.5章の多重起動防止ロックの対象。終了コード6になる)

GUIラッパーから行う場合は、設定画面のウィザードで移行先フォルダを選ぶだけでよく、上記のコマンドをGUIが代わりに実行する(GUIラッパー取扱説明書参照)。

### 5.10 使用している外部ツール・ライセンスの確認

```powershell
imgdb licenses
```

imgdbが実際に使用しているPythonパッケージ(直接の依存関係だけでなく、torch・numpy等の間接的な依存先も含む)の名前・版数・ライセンス種別を一覧表示する。

```powershell
imgdb licenses --format json
```

パッケージのメタデータにライセンス種別が機械可読な形で記載されていない場合は「不明」と表示される(ライセンス自体が無い訳ではなく、確認にはそのパッケージ自体の配布物やリポジトリを参照する必要がある、という意味)。ライセンス全文がメタデータに埋め込まれているだけで短い識別名が無いパッケージについては、全文の1行目を暫定的な表示として使い、「(推定)」の注記を付ける。GUIラッパーの「情報」画面(GUIラッパー取扱説明書参照)でも同じ内容を見られる。

このコマンドはconfig.yamlの有無・内容によらず実行できる(DB・インデックス等には一切アクセスしない)。

### 5.11 マルチプロファイル管理・複数人での共有(Phase5)

私用/仕事用、クライアント別等でDBを切り替えたり、DBの保存先を共有ドライブ(NAS/SMB等)やクラウドストレージの同期フォルダに指定して他の人と共有したりする機能(基本設計書21章)。config.yamlに`sharing`節を追加して使う(既定は追加不要の`"owner"`モードで、現状の挙動そのまま)。

```yaml
sharing:
  mode: "owner"                        # "owner"(既定) | "readonly" | "collaborative"
  shared_dest: null                     # "collaborative"時のみ必須。共有先フォルダのパス
  publish_recheck_delay_seconds: 10.0   # 公開直後の再確認までの待機時間(クラウド同期フォルダ向け)
```

**グローバルIDへの移行(`"collaborative"`モードの前提条件)**: 複数人が連絡なしに追加したファイルのIDが衝突しないよう、ローカルDBのID(`file_id`・`drive_id`)を1回限り「内容から決定的に計算したハッシュ値」へ付け替える必要がある(再スキャンは不要、数秒〜数分程度)。

```powershell
imgdb maintenance migrate-ids
```

- 既に移行済みの場合は何もせず終了コード0で終わる(再実行して安全)
- 検証に失敗した場合は元のDB・インデックスは一切変更されず終了コード1になる(ログを確認し再実行する)
- `"owner"`・`"readonly"`モードでは移行は不要(そのまま使い続けられる)

**共有先の作成・参加(`share checkout`)**: これから共同編集を始めるプロファイルで、最初に1回だけ実行する。

```powershell
imgdb share checkout --dest \\NAS\ImageDB_Shared

# --format jsonを付けると{"dest","seq"}(チェックアウト時点の共有先の版番号)を返す
imgdb share checkout --dest \\NAS\ImageDB_Shared --format json
```

- 指定した共有先にまだ何も無ければ、ローカルのDBをそのまま共有先へ公開し、自分がその共有先の最初の参加者になる
- 共有先に既にデータがある場合は、**ローカルのDBがその内容で置き換えられる**(それまでローカルにあったデータは失われる)。このため`share checkout`は、共同編集を始める前の(捨ててよい)プロファイルで実行すること
- 成功すると、config.yamlの`sharing.mode`が自動的に`"collaborative"`へ書き換わり、`sharing.shared_dest`に指定したパスが設定される
- 事前にローカルDBがグローバルIDへ移行済みである必要がある(未移行の場合は`imgdb maintenance migrate-ids`の実行を促すエラーで終了コード2になる)

**更新の公開(`share publish`)**: チェックアウト後は通常どおり`scan`等でローカルのDBを更新し、公開したいタイミングで実行する。

```powershell
imgdb share publish
```

- `--dest`を省略した場合、config.yamlの`sharing.shared_dest`(チェックアウト時に自動設定された値)が使われる
- 自分より後に誰も公開していなければそのまま公開される(終了コード0)
- 自分より後に別のプロファイルが先に公開していた場合、別々のファイル/ドライブの追加であれば自動的にマージして公開される(終了コード0)
- 同じファイルの状態を双方が別々に変えていた場合は、重なった分だけが「他の人の更新と競合したため取り込まれませんでした」として除外され、残りは公開される(終了コード3)。除外された分のローカルの状態は変更されず、次回の`share checkout`で共有先の内容に上書きされる
- 重なった分が自分の更新の全部を占める場合は何も公開されない(終了コード3)
- クラウド同期フォルダ(OneDrive/Google Drive等)を共有先にしている場合、版番号を確保した直後の再確認(`sharing.publish_recheck_delay_seconds`秒後)で、同期の遅延により他の参加者の書き込みと分岐コピーが生じていたことが判明すると、自分の公開が無効化されることがある(終了コード1。次回の`share publish`で最新の内容を土台に取り直せば解決する)
- `--format json`を付けると`{"dest","conflicting_hashes","nothing_published","invalidated","published"}`を返す

**閲覧専用プロファイルの用意(`"readonly"`)**: 共有先を閲覧のみしたい人は、`paths.ssd_root`を共有先そのものに向けたconfig.yamlを別途作る(チェックアウトは不要)。

```yaml
paths:
  ssd_root: \\NAS\ImageDB_Shared
sharing:
  mode: "readonly"
```

- このconfig.yamlでは、`drives register/rename/delete`・`scan`・`maintenance confirm-delete/gc-thumbnails/migrate-ids`・`index migrate`・`config relocate-ssd`・`share publish`・`describe --write-db`は全て処理を始める前に即座に拒否される(終了コード7)。`search`・`status`・`drives list`等の読み取り系コマンドはそのまま使える
- `model download`/`model remove`/`model use`は、ローカル専用のモデルキャッシュ・ローカル専用のconfig.yamlにのみ作用するため、この拒否の対象外(readonlyプロファイルでも実行できる)
- CLIPモデルのキャッシュ(数百MB〜)は共有先ではなく、閲覧者ごとのローカル専用フォルダ(`~/.imgdb/shared_cache/`)に保存される(共有先の肥大化・同期対象の増大を避けるため)

**既知の限界**(詳細は基本設計書21.5章): 複数人が**同時に**書き込む運用(リアルタイム共同編集)は対象外で、「交代で更新する」運用のみを想定している。元画像(フルサイズ)そのものは共有されず、共有されるのはサムネイル・メタデータ・ベクトルインデックスのみ。クラウド同期フォルダ(OneDrive/Google Drive等)では、同期が完了する前に共有先を開くと一時的に新旧データが混在して見える場合があるため、同期完了を確認してから開くこと。

---

## 6. 終了手順

> [!NOTE]
> **本章の内容**: ここで説明する「終了」は、既に実行中の処理をどう止めるか・止めた場合に何が起きるかであり、追加の準備は不要。処理を止めたいターミナルで`Ctrl+C`を押す操作が中心になる。

- 各コマンドは処理が終わると**自動的に終了する**。明示的な「終了コマンド」は無い
- `scan`など時間のかかる処理を途中で止めたい場合は、ターミナルで`Ctrl+C`を押す。処理中のファイルがロスする可能性はあるが、次回`scan`を実行すれば差分スキャンにより自動的に続きから再開される(基本設計書8.3章の再開性保証)。**データが壊れることはない**。`scan`はCtrl+Cで中断した場合、終了コード1で終了する
- **例外: `config relocate-ssd`(5.9章)のみ`Ctrl+C`の挙動が異なる**。1回では中断されず警告が表示されるだけで処理が続き、10秒以内に2回目を押した場合のみ中断される(終了コード3)。これは、他のコマンドと異なり中断すると「最初からやり直し」になる(続きから再開できない)ため、誤操作で長時間のコピーを無駄にしないための配慮である(詳細設計書8.7章)
- `Ctrl+C`以外の方法(タスクマネージャでの「タスクの終了」、ターミナルを閉じる、PCの電源断等)で途中終了した場合も同様にデータは壊れない。処理中だった分がロスするだけで、次回`scan`を実行すれば差分スキャンで自動的に再開される。このとき`scan`が保持していた多重起動防止ロック(8.5章)もOSによって自動的に解放されるため、ロックファイルの手動削除などの後始末は一切不要
- 外付けHDD/SSDを取り外す前に、`imgdb`のコマンドが実行中でないことを確認すること(エクスプローラーで「ハードウェアの安全な取り外し」を行うのが望ましい)

---

## 7. 想定されるエラーと対処

> [!NOTE]
> 表中のコマンドを自分の環境で実際に試す場合は、5章と同じ前提(仮想環境の有効化、config.yamlの場所の指定)が必要。

| 状況 | 例外/終了コード | 対処 |
|---|---|---|
| config.yamlの内容に不備がある(パスが存在しない、モデル名が無効、しきい値の大小関係が逆、`thumbnail.format`が`jpeg`以外、`growth_ratio`が範囲外、等) | `ConfigError` / 終了コード2 | エラーメッセージに示された項目をconfig.yamlで修正し再実行する |
| `scan`で指定した`--drive`/`--drive-id`が登録されていない | 終了コード2 | `drives list`で正しいラベル/drive_idを確認するか、`drives register`で登録する |
| 登録済みのドライブ/フォルダが接続されていない(volume_guidが解決できない) | 終了コード4(scan時。内部的には`DriveNotFoundError`という例外クラスが定義されているが、実際にはraiseされず、この状況を検出した時点で直接終了コード4を返す) | 対象の外付けHDDが接続されているか確認する。別のPCで初期化し直した等でvolume_guidが変わった場合は`drives register`を再実行する |
| 一部のファイルが壊れている/読み込めない | `CorruptImageError`(1ファイル単位、全体は継続) / scan全体としては終了コード3 | ログファイルでどのファイルがスキップされたか確認する。処理自体は止まらない |
| インデックス移行(`index migrate`)が検証に失敗した、または中断された | `IndexMigrationError` / 終了コード1 | **古いインデックスは移行前のまま保持されるためデータは失われない**。ログを確認し、再度`index migrate`を実行する(**再開ではなく最初からやり直しになるが、数分程度で済む**) |
| `maintenance check-consistency`で孤立レコードが見つかった | `ConsistencyError` / 終了コード3 | 自動修復はされない。内容を確認し、不要なら`maintenance gc-thumbnails`で削除する |
| SSD/HDDの空き容量が不足している | (OSのI/Oエラー、終了コード1) | 空き容量を確保してから再実行する。スキャンは途中から再開可能 |
| GPUが認識されない/CUDAが使えない状態で`scan`や`search text/image/similar`を実行した | `GpuNotAvailableError` / 終了コード5(詳細設計書9章) | `python -c "import torch; print(torch.cuda.is_available())"`で`False`なら2.5節の手順をやり直す。GPUを使わずそのまま(低速で)動かしたい場合は、config.yamlの`model.clip.device`を`"cuda"`から`"cpu"`に変更する(その場合はエラーにならず、警告ログのみで続行される) |
| `backup run`で`--dest`を省略し、config.yamlの`backup.dest`も設定されていない | 終了コード2 | `--dest`を指定するか、config.yamlに`backup.dest`を設定する |
| `confirm-delete`で`--file-id`も`--all-reviewed`も指定しなかった | 終了コード2 | いずれか一方を指定して再実行する |
| `confirm-delete`で対象(dry-run・実行とも)が0件だった | 終了コード1 | 条件を見直す(`--all-reviewed`の場合は`review-missing`で対象の有無を確認する) |
| `drives rename`で指定した`--drive-id`が登録されていない、または新しいラベルが別のdrive_idで既に使われている | 終了コード2 | `drives list`で正しいdrive_idを確認する。ラベル重複の場合は別の表示名を指定する |
| `drives delete`/`scan --drive-id`で指定した`--drive-id`が登録されていない | 終了コード2 | `drives list`で正しいdrive_idを確認する |
| `search image`で指定したパスが存在しない、または画像として読み込めない | 終了コード2 | パスを確認する。GUI版は「画像ファイルのパス」欄に直接入力する方式のため、誤字・コピー時の余分な引用符等に注意する |
| 既に同じSSD(`ssd_root`)に対して`scan`/`index migrate`/`maintenance confirm-delete --yes`/`maintenance migrate-ids`/`config relocate-ssd`/`drives delete --yes`/`share checkout`のいずれかが実行中だった(多重起動) | `AlreadyRunningError` / 終了コード6(詳細設計書8.7章・9章) | 実行中のジョブが終わるまで待って再実行する。ロックはOSが自動管理するため、前回の実行が正常終了・強制終了のいずれであっても、プロセスが終了した時点で既に解放されている。`imgdb.lock`ファイル自体を手動で削除する必要はない(8.5章)。このエラーが出続ける場合は、タスクマネージャで本当に別のimgdbプロセスが動いていないか確認する |
| `config relocate-ssd`の移行先フォルダが空でない、移行元と同一パスである、または空き容量が不足している | `RelocationError` / 終了コード2(詳細設計書8.7章・9章) | 空のフォルダ(移行元とは別のフォルダ)を指定し直す、または空き容量を確保してから再実行する。移行元・移行先のいずれも変更されていない |
| `config relocate-ssd`のコピーまたは整合性検証に失敗した | `RelocationError` / 終了コード1 | ログを確認する。移行元は無傷のまま残っているため、問題を解消してから同じ`--dest`で再実行すればよい(移行先に残った不完全なコピーは自動的に消去されてからやり直される) |
| `config relocate-ssd`を二段階の`Ctrl+C`で利用者自身が中断した | 終了コード3(5.9章) | 中断は安全に行われており、移行元は無傷。再開はできないため、やり直す場合は同じコマンドを再実行する(最初から) |
| `sharing.mode: "readonly"`のconfig.yamlで書込み系コマンド(drives register/rename/delete、scan、maintenance confirm-delete/gc-thumbnails/migrate-ids、index migrate、config relocate-ssd、share publish)を実行した | `ReadOnlyModeError` / 終了コード7(5.11章・基本設計書21章) | 読み取り専用プロファイルであり仕様どおりの拒否。書込みが必要な場合は別の(readonlyでない)プロファイルから行う。DB・インデックス・config.yamlのいずれも変更されていない |
| `sharing.mode: "collaborative"`を指定したが、ローカルDBがグローバルIDへ未移行だった | `ConfigError` / 終了コード2(5.11章・基本設計書21.3章) | `imgdb maintenance migrate-ids`を実行してから再度`share checkout`/起動し直す |
| `maintenance migrate-ids`の検証に失敗した | `IdMigrationError` / 終了コード1(5.11章) | **元のDB・インデックスは一切変更されないため、データは失われない**。ログを確認し、再度`migrate-ids`を実行する(最初からやり直しになるが数分程度で済む) |
| `share checkout`で指定した共有先がグローバルID未移行、または`--dest`を指定しなかった | 終了コード2 | `--dest`を指定する、または事前に`migrate-ids`を実行する |
| `share publish`で`--dest`を省略し、config.yamlの`sharing.shared_dest`も設定されていない(`share checkout`未実行) | 終了コード2 | 先に`share checkout --dest <共有先>`を実行する |
| `share publish`で、自分の更新の一部または全部が他の人の更新と競合した | 終了コード3(5.11章・基本設計書21.4章) | エラーではなく正常な結果。表示された「競合により除外されたファイル」を確認し、必要なら再度更新してから再実行する。競合しなかった分は既に公開済み |
| `describe`で指定した`--file-id`が登録されていない | 終了コード1(5.3.1章・基本設計書22章) | `search meta`等で正しいfile_idを確認する |
| `describe`の対象ファイルが置かれているドライブ/フォルダが接続されていない、またはファイル自体が見つからない | 終了コード1(5.3.1章) | 対象の外付けHDDを接続してから再実行する |
| GPUが認識されない/CUDAが使えない状態で`describe`を実行した | `GpuNotAvailableError` / 終了コード5(5.3.1章) | `search text`等と同様。config.yamlの`model.vlm.device`を`"cpu"`に変更すれば(低速ながら)動かせる |
| `sharing.mode: "readonly"`のconfig.yamlで`describe --write-db`を実行した | `ReadOnlyModeError` / 終了コード7(5.3.1章・基本設計書22章) | `--write-db`を付けない場合(表示のみ)は拒否されない。保存が必要な場合は別の(readonlyでない)プロファイルから行う |

---

## 8. 導入・実行による環境への影響

### 8.1 ディスクへの影響

| 項目 | 影響 |
|---|---|
| Pythonパッケージ(仮想環境内) | 約4.4GB(torch本体が大半、実機検証済み。基本設計書18章) |
| CLIPモデルキャッシュ | 約580MB(`E:\ImageDB\models\huggingface\`。SSD上に置くよう設定するため、Cドライブは消費しない) |
| メタデータ・サムネイルDB | 画像枚数に応じて増加(160万枚規模で数十GB、1000万枚規模で数百GB。基本設計書11章) |
| 元画像ファイル(HDD上) | **変更・移動・削除は一切行わない**(読み取り専用でアクセスする) |

### 8.2 システムへの影響

- Windowsのレジストリやシステム環境変数は変更しない。インストール作業は仮想環境(`.venv`フォルダ)内に閉じる
- `HF_HOME`/`TORCH_HOME`環境変数は、imgdbの各コマンド実行中(プロセス内)だけ一時的に設定され、OS全体の環境変数には影響しない(基本設計書7章)
- ドライブのボリュームGUID取得(Windows APIの呼び出し)は読み取り専用の問い合わせであり、管理者権限は不要(実機検証済み)

### 8.3 ネットワークへの影響

- 通常の操作(スキャン・検索・バックアップ等)はすべてローカルで完結し、外部に通信しない
- CLIPモデルの初回ダウンロード時のみ、Hugging Face Hub(`huggingface.co`)への通信が発生する(3.5節)

### 8.4 GPUへの影響

- 特徴量抽出(CLIP推論)実行中、VRAMを数百MB〜1GB程度使用する。他のGPUを使うアプリケーション(ゲーム、別のAIツール等)と同時に重い処理を行うと速度が低下する可能性がある

### 8.5 多重起動の防止

`imgdb scan`・`imgdb index migrate`・`imgdb maintenance confirm-delete --yes`・`imgdb maintenance migrate-ids`・`imgdb config relocate-ssd`・`imgdb drives delete --yes`・`imgdb share checkout`は、同一のSSD(`ssd_root`)に対して同時に1つしか実行できない(詳細設計書8.7章)。これらのコマンドを実行すると`<ssd_root>\imgdb.lock`という空のロック用ファイルが(無ければ)作られ、どのプロセスがロックを保持しているかをOSが管理する。既に他のimgdbプロセスが実行中の状態で上記コマンドを実行すると、待たされることなく即座に`AlreadyRunningError`(終了コード6、7章)で終了する。

このロックはOSのファイルハンドルに紐づくものであり、ファイルの「存在」そのものがロックではない。そのため、プロセスがどのように終了しても(正常終了・`Ctrl+C`・タスクマネージャでの強制終了・クラッシュ・電源断)、OSがプロセス終了時に必ず解放する。**`imgdb.lock`ファイル自体を手動で削除したり、ロックを解除する操作を行う必要は一切無い**(削除しても解決しない場合は、本当に他のimgdbプロセスがまだ動いていないかタスクマネージャで確認すること)。

なお、`imgdb backup run`・`maintenance gc-thumbnails`/`check-consistency`/`review-missing`・`drives register`/`list`/`rename`・`drives delete`のdry-run(--yes無し)はこのロックの対象外であり、`scan`実行中でも従来通り並行して実行できる(5.6章、詳細設計書12.2章)。

---

## 変更履歴

本章は各リビジョンで何が・なぜ変わったかの記録であり、最新の仕様は1章以降の本文を参照すること。

- **Rev.1**: 初版。
- **Rev.2**: 詳細設計書Rev.4で確定した3つの仕様(config.yamlの探索順序、GPU/CUDA利用不可時の挙動、長時間実行コマンドの進捗表示形式)に合わせて該当箇所を更新した。
- **Rev.3**: GUIラッパー設計の検討過程で追加された`--format json`の対象拡大と`imgdb config validate`コマンド(詳細設計書Rev.5)を反映した。
- **Rev.4**: 多重起動防止(OSレベルの排他ロック、詳細設計書Rev.6)を反映した。
- **Rev.5**: `imgdb config relocate-ssd`コマンド(詳細設計書Rev.7、SSD未調達時の保存先変更手段)を追加した。
- **Rev.6**: `backup run`を同じ宛先に2回目以降実行すると常に失敗する欠陥が解決された(詳細設計書Rev.8)ことを反映し、`index migrate`が中断時に最初からやり直しになる点(実害は小さい)を明記した。
- **Rev.7**: 実機試運転で見つかった3つの実装欠陥(`config validate`の`--config`二重定義によるGUI経由呼び出しの誤動作、`scan`の進捗表示に総数が無く進捗率を計算できなかった欠陥、GUIの「中断」ボタンがスキャンを止められなかった欠陥)の解決(詳細設計書Rev.10・Rev.11)を反映した。
- **Rev.8**: 対象ファイル数の計測をスキャン本体と並行するバックグラウンド処理に変更した(詳細設計書Rev.12)ことを反映した。
- **Rev.9**: 「ドライブ全体しか登録できない」「表示名を変更できない」「登録を削除できない」という要望への対応(`drives register --path`のフォルダ対応、`drives rename`・`drives delete`・`scan --drive-id`の追加、詳細設計書Rev.13)を反映した。
- **Rev.10**: `search image`で存在しない/読み込めないパスを指定した際に未処理のトレースバックが表示される欠陥を修正し(「画像を読み込めません: ...」・終了コード2)、該当件数0件とエラーの違いを明記した。
- **Rev.11**: 本書全体を再点検し、各リビジョンの経緯説明を本文から本章(変更履歴)へ集約し、本文を現行仕様のみの記述に整理した。あわせて実機・ソースコードとの照合により以下を補った: `search meta`コマンドの使用例が無かったため追加、既定のCLIPモデルは英語中心の語彙のため日本語キーワードでの`search text`は的外れな結果になる(モデルの制約であり不具合ではない)という利用上の注意を追加、`scan`がCtrl+Cで中断した場合の終了コード(1)・`confirm-delete`で対象0件の場合の終了コード(1)・`scan`で指定した`--drive`/`--drive-id`が未登録の場合の終了コード(2、接続されているが登録が無い場合の既存の「終了コード4」とは別のケース)を7章・8.5章に追記、config.yamlの例に`vector_index.checkpoint`(`growth_ratio`含む)を追加。
- **Rev.12**: 「使用している外部ツールの名前・版数・ライセンス種別を列挙するオプションが欲しい」という要望を受け、`imgdb licenses`(5.10章)を追加した。一覧はソースコード中に決め打ちで持たず、実行時に`importlib.metadata`経由でインストール済みパッケージから都度取得する(詳細設計書Rev.19)。
- **Rev.13**: 実機・ソースコードとの再照合により以下を補った: `--quiet`が実際には`scan`のみに効く(`config relocate-ssd`・`index migrate`・`backup run`の進捗表示は抑制されない)ことを明記、`maintenance review-missing --retention-days`を追加記載、`search text`でも`--camera`が使える例を追加、`backup run --dest`省略時にconfig.yamlの`backup.dest`へフォールバックする挙動と両方未設定時のエラー(終了コード2)を追記、`--tier`が`1`/`2`以外の値を無条件に`all`として扱う(値検証をしていない)実際の挙動を明記、7章の`DriveNotFoundError`が実際にはraiseされる例外ではなく戻り値による終了コード4の制御であることを明記。
- **Rev.14**: 「英語版Windows環境でもそのまま使えるようにしてほしい」という要望を受け、CLI・GUI共通の表示言語切り替え機構(`imgdb/i18n.py`)を追加し、`--lang {en,ja}`(既定`en`)をグローバルオプション(4.1章)に追加した。既定を英語に変更したことに伴い、これまで固定で日本語だった進捗表示・エラーメッセージは`--lang ja`を明示した場合のみ本書に記載の日本語文言になる(`--lang`省略時・`--lang en`明示時は英語になる)。GUIラッパーから起動されるCLIサブプロセスにもGUI側の`--lang`がそのまま引き継がれる(GUIラッパー設計書Rev.17)。
- **Rev.15**: Phase5(マルチプロファイル管理・複数人での共有)のCLI本体(imgdbパッケージ)実装が完了したことを受け、5.11章を新設した: `sharing`節(config.yaml)・`imgdb maintenance migrate-ids`(グローバルID移行)・`imgdb share checkout`/`imgdb share publish`・`"readonly"`プロファイルの用意方法を記載した。7章に終了コード7(`ReadOnlyModeError`)および`migrate-ids`/`share checkout`/`share publish`関連のエラー・正常終了(終了コード3)の行を追加した。GUIラッパー側のプロファイル管理・共有UI(GUIラッパー設計書12章)は未実装のため対象外(冒頭の注記)。詳細設計書Rev.25・基本設計書Rev.9を反映。
- **Rev.16**: 「検索結果にファイルのフルパスも表示してほしい」「メタデータ検索で画像の縦横のドット数・ファイルサイズを絞り込みたい」という要望(詳細設計書Rev.26)を受け、5.3章に`search meta`の`--width`/`--height`/`--size`(`--size`のみバイト単位)の使用例を追加した。値は`">=72"`のような範囲式で、`"and"`で範囲の内側(両条件を満たす)、`"or"`で範囲の外側(いずれかを満たす)を指定できる(不正な式は終了コード2)。`--format json`の`SearchResult`に`size_bytes`・`full_path`(該当ドライブ/フォルダ未接続時はnull)が追加され、`--format table`の各行にもフルパス列が追加されたが、7章の終了コード・大枠の挙動には変更が無い。詳細設計書Rev.26を反映。
- **Rev.17**: 「構築した画像特徴量のDBを利用して、選んだ画像の説明文を日本語で生成したい」という要望(基本設計書22章・Phase6、詳細設計書Rev.27)を受け、新設の5.3.1章にVLM(既定`Qwen/Qwen3-VL-8B-Instruct`)による`imgdb describe --file-id <id> [--write-db]`の使用例、`search meta --caption`での全文検索の例を追加した。7章に`describe`関連のエラー(ファイル未登録・ドライブ未接続・GPU利用不可・readonlyモードでの`--write-db`拒否)を追加した。
- **Rev.18**: 「VLMモデルファイルは常用しないこともあるので、必要な時にダウンロード・削除できるようにしたい」という要望(基本設計書22.7章、詳細設計書Rev.29)を受け、新設の5.3.2章に`imgdb model status/download/remove`の使用例を追加した。
- **Rev.19**: 「CLIPと相性の良いVLMをいくつか選んでダウンロードできるようにし、選択時にストレージ・VRAM使用量を提示してほしい」という要望(詳細設計書Rev.30)を受け、5.3.2章を拡張した: `imgdb model list`(候補一覧・推定ディスク/VRAM使用量・ビジョンエンコーダ種別の表示)・`imgdb model use --name`(使用モデルの切替、config.yamlへ保存)を追加し、`model status/download/remove`に`--name`(省略時はconfig.yamlの現在値)を追加した。候補一覧の表も掲載した。
- **Rev.20**: 「ドキュメントをコードに合わせて最新化してほしい。古い仕様やコードに依拠した記述が残っていないか、各ドキュメント間の一貫性も含めて再点検してほしい」という依頼を受け、`imgdb/cli.py`との再照合を行った。`describe`のドライブ未接続/ファイル不明時の終了コードを、実際には使われていない4から正しい1へ修正した。多重起動防止の対象コマンド列挙(7章・8.5章)に、実際には同じロックを取得している`maintenance migrate-ids`・`share checkout`が漏れていたため追加した。5.11章に、`share publish`がクラウド同期フォルダでの分岐コピー検出時に公開を無効化するケース(終了コード1)の記載、`share checkout`/`share publish`の`--format json`出力形式の記載、`model download`/`remove`/`use`がローカル専用のため読み取り専用プロファイルでも拒否されない旨の記載を追加した。5.1章・5.3章・5.3.2章・5.5章に、既に実装されているが未記載だった`drives delete --format json`・`search dup --file-id`・`model`系各コマンドの`--format json`対応・`maintenance confirm-delete --file-id`の複数指定を追記した。冒頭の基本設計書・詳細設計書参照Rev番号を更新した。英語版では、`search meta --caption`の例文が英語の"beach"になっており日本語キャプションに対して意味を持たない(VLMは常に日本語で生成するため)不備があったため、日本語の例文に修正した。
- **Rev.21**: 「最初から最後まで通して読むのではなく、必要な章だけを読んで操作することが多い」という指摘を受け、3〜7章それぞれの先頭に、その章の操作を行う前提(仮想環境の有効化、該当する場合はconfig.yamlの場所の指定)を明記する注記を追加した。これにより、前の章を通読していなくても各章を単独で読んで実行できる。コマンド自体の仕様変更は無い。
