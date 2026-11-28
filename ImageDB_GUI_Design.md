# 外付けHDD画像管理・類似検索システム GUIラッパー設計書(Rev.2)

imgdb CLIをラップするデスクトップGUIアプリケーションの設計書です。

> [!NOTE]
> 本書は[基本設計書](./ImageDB_BasicDesign.md)(Rev.2)・[詳細設計書](./ImageDB_DetailedDesign.md)(Rev.6)・[CLI取扱説明書](./ImageDB_CLI_Manual.md)(Rev.4)で確定した仕様を前提にした設計です。本リポジトリは現時点では設計段階で、imgdb CLI本体・本GUIともに実装コードはまだありません。
>
> 本書の初版執筆時、GUI対応のためにCLI側に小さな拡張(12章)が必要であることが判明し、**詳細設計書Rev.5で解決済み**です(`--format json`の対象拡大、`imgdb config validate`コマンドの追加)。12章は対応状況を示す記録として残しています。
>
> **Rev.2での変更**: 「GUI自身が強制終了された場合、起動済みのimgdb CLIサブプロセスがOSに孤立して残り続けないか」という観点での点検により、以下を追加しました。(1) 書込み系サブプロセスをWindows Job Objectに紐づけ、GUIプロセスが(正常終了ではなく)強制終了された場合もOSが子プロセスを連動して終了させる(3章・6章)。(2) それでもなお多重実行が発生した場合の最終防御として、詳細設計書Rev.6で追加されたOSレベルの排他ロック(終了コード6)をエラー表示に反映(8章)。7章の「job_idはメモリ上のみで永続化しない」という既存の設計は、正しさの保証が元々CLI側のscan_sessionsテーブルにあったため変更不要だが、多重実行防止の正しさの根拠がどこにあるかを明記するよう追記しました。

---

## 目次

1. [目的・位置づけ](#1-目的位置づけ)
2. [スコープ](#2-スコープ)
3. [アーキテクチャ方針](#3-アーキテクチャ方針)
4. [技術スタック選定](#4-技術スタック選定)
5. [画面構成](#5-画面構成)
6. [CLIとの連携方式](#6-cliとの連携方式)
7. [状態管理・スレッディング](#7-状態管理スレッディング)
8. [エラー表示](#8-エラー表示)
9. [設定画面](#9-設定画面)
10. [配布・起動方法](#10-配布起動方法)
11. [非対応・将来検討](#11-非対応将来検討)
12. [このGUI設計で判明したCLI拡張の必要性](#12-このgui設計で判明したcli拡張の必要性)

---

## 1. 目的・位置づけ

CLIは強力だが、パスの入力・コマンドの記憶・表形式の結果読み取りが必要で、「画像を見て選ぶ」という本質的に視覚的な作業には不向きな面がある。GUIは以下を**CLIの上に被せる薄いラッパー**として提供する。

- ドライブ選択・スキャン実行をボタン操作にする
- スキャン進捗をプログレスバー・推定残り時間で見せる(詳細設計書10.2章で設計済みの`scan_sessions`ポーリングをそのまま活用)
- 検索結果をサムネイルのグリッドで見せる(テキストでの表検索より画像検索の体験に合う)
- 削除確認(`maintenance confirm-delete`)やバックアップ実行を、誤操作しにくいダイアログ・ボタンで提供する

**設計方針として、GUIは画像処理・DB操作・検索ロジックを一切持たない。** これらはすべてimgdb CLIが担い、GUIはCLIの起動・結果表示・進捗表示に専念する(基本設計書・詳細設計書で確定した設計をGUIのために変更しない)。

## 2. スコープ

Phase1のCLIサブコマンド全てをGUIから操作可能にする。

| CLIサブコマンド | GUIでの扱い |
|---|---|
| drives register / list | ○ ドライブ管理画面 |
| scan | ○ スキャン画面(進捗表示付き) |
| search text/image/similar/dup/meta | ○ 検索画面(サムネイルグリッド) |
| export | △ GUI自体がグリッド表示を提供するため、HTML出力は「エクスポート」ボタンとして任意機能に留める |
| maintenance check-consistency/review-missing/confirm-delete/gc-thumbnails | ○ メンテナンス画面 |
| backup run | ○ バックアップ画面 |
| index status/migrate | ○ ステータス画面に統合 |
| status | ○ ダッシュボード |

対象外(将来検討、11章): 複数PC/複数ユーザーからの同時アクセス、モバイル対応、クラウド連携。

## 3. アーキテクチャ方針

```mermaid
flowchart TB
    subgraph GUIProc["GUIアプリプロセス(1つのPythonプロセス)"]
        WV["pywebviewウィンドウ<br/>(Edge WebView2、Windows11標準搭載)"]
        FE["フロントエンド<br/>HTML/CSS/JS(静的配信)"]
        BE["FastAPIバックエンド<br/>(ローカルループバック 127.0.0.1のみ)"]
        WV --- FE
        FE -->|fetch/JSON| BE
    end
    BE -->|"① 操作コマンドはsubprocessで起動<br/>(scan/drives register/confirm-delete/<br/>backup run/index migrate)"| CLI["imgdb CLI"]
    BE -->|"② 参照系コマンドは--format json<br/>(search/*, drives list, status等)"| CLI
    BE -->|"③ 進捗・サムネイルは直接読み取り<br/>(読み取り専用、WALモードで安全)"| DB[("metadata.db<br/>thumbnails.db")]
    CLI --> DB
    CLI --> FS["faissインデックス<br/>(SSD上)"]
    CLI -.読み取り専用.-> HDD["外付けHDD<br/>(元画像)"]
```

- GUIは**1つのPythonプロセス**として動作し、内部でローカルWebサーバー(FastAPI/uvicorn、`127.0.0.1`の空きポートにバインド、外部には公開しない)を起動する
- 画面はpywebviewのネイティブウィンドウに表示する(ブラウザのアドレスバー等は出ない、見た目は通常のWindowsアプリ)
- **書込み/操作系コマンド**(scan、drives register、maintenance confirm-delete、maintenance gc-thumbnails、backup run、index migrate)は`subprocess`経由で`imgdb`コマンドを起動し、終了コードのみで成否を判断する(詳細設計書10.1章の終了コード表がそのままGUIの契機になる)
- **【Rev.2追加】** これらのサブプロセスはWindowsのJob Object(`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)に紐づけて起動する。GUIプロセスがウィンドウを閉じる正常経路以外の方法で終了した場合(タスクマネージャでの強制終了、クラッシュ、OSのシャットダウン等、7章の確認ダイアログが表示される余地が無いケース)でも、OSがJob Objectを閉じる際に子プロセスを連動して終了させるため、`imgdb`のサブプロセスがGUIの消滅後も孤立して動き続けることがない。孤立プロセスが残ると、利用者がそれに気づかずGUI再起動後に同じドライブへ新たな`scan`を始めてしまい、faissインデックス(SQLiteと異なり複数プロセスからの同時書込み保護を持たない、詳細設計書8.7章)を破損させる恐れがあるため、この対策はGUI固有の安全性要件として追加した
  - **実装上の注意【Rev.2追加】**: 子プロセスは`CREATE_SUSPENDED`で起動し、`AssignProcessToJobObject`でJob Objectへの割り当てが完了した後に`ResumeThread`で実行を開始する。これを守らないと、プロセス生成とJob割り当ての間のごく短い時間差でGUIが力まった場合にその子プロセスだけJob Objectの保護対象から漏れる可能性がある(Windows API一般に知られたパターン)
  - **この対策が無くとも安全性は保たれる設計**: 上記の実装不備やWindows側の制約(入れ子Job Objectが使えない旧環境等、本システムの対象であるWindows 11では該当しない)により万が一孤立プロセスが生き残っても、詳細設計書Rev.6のOSレベル排他ロックが働くため、孤立プロセスが生きている間に新たな書込み操作を開始しようとすると終了コード6で即座に失敗するだけであり、faissインデックスが破損することはない。つまりJob Objectは「孤立プロセスをそもそも発生させない」ための対策、排他ロックは「孤立プロセスが発生してもデータを守る」ための対策であり、両者は目的が異なる二重の防御である
- **参照系コマンド**(search、drives list、status等)は`imgdb ... --format json`(詳細設計書10.3章)でサブプロセスを起動し、標準出力のJSONをそのまま画面に流し込む
- **進捗とサムネイル画像**は、CLIを経由せず`metadata.db`/`thumbnails.db`を直接(読み取り専用で)参照する。これはCLIの出力を都度パースする必要がなく、詳細設計書10.2章で「機械向け進捗はscan_sessionsを直接ポーリングする」と既に決めている設計をそのまま使うだけなので、新しい仕組みは増えない

## 4. 技術スタック選定

| 選択肢 | 長所 | 短所 |
|---|---|---|
| Tkinter(標準ライブラリ) | 追加インストール不要 | 見た目が古い、サムネイルグリッドのようなレイアウトが組みにくい |
| PySide6(Qt) | 本格的なデスクトップUI、LGPLで利用可 | 独自のウィジェット体系を新たに学ぶ必要、HTML出力(既存資産)と作りが分断される |
| Electron(Node.js) | 見た目は自由度が高い | Node.jsという別スタックが増える。Pythonのみで統一したい方針に反する |
| **FastAPI + pywebview(採用)** | Python単一スタック。Windows 11標準のWebView2を使うため追加ランタイム不要。既存のHTML出力資産(`ui/html_export.py`)の知見をそのまま活かせる。サムネイルグリッドはHTML/CSSで素直に組める | ローカルサーバーを1つ内部で起動する構成がやや複雑(ただし外部公開はしないため実害は小さい) |

**採用**: FastAPI(ASGI, uvicorn) + pywebview。フロントエンドはビルド工程(webpack等)を避け、静的なHTML/CSS + 素のJavaScript(`fetch`によるAPI呼び出し)のみで構成する。Node.js/npmへの依存を持たない。

## 5. 画面構成

```mermaid
flowchart LR
    NAV["サイドナビゲーション"] --> D["ダッシュボード<br/>(status)"]
    NAV --> R["ドライブ管理<br/>(drives)"]
    NAV --> S["スキャン<br/>(scan)"]
    NAV --> Q["検索<br/>(search)"]
    NAV --> M["メンテナンス<br/>(maintenance)"]
    NAV --> B["バックアップ<br/>(backup)"]
    NAV --> C["設定<br/>(config)"]
```

### 5.1 ダッシュボード

登録ドライブ数、総ファイル数、インデックス種別・件数(Flat/HNSW/IVF-PQ、基本設計書13章)、最終スキャン日時をカード表示。実行中のスキャンがあれば進捗バーをここにも表示する。

### 5.2 ドライブ管理

登録済みドライブの一覧(ラベル・ボリュームGUID・最終確認日時・容量)。「ドライブを追加」ボタン→フォルダ選択ダイアログ→ラベル入力→`drives register`を実行。

### 5.3 スキャン

```mermaid
sequenceDiagram
    participant U as 利用者
    participant FE as フロントエンド
    participant BE as FastAPIバックエンド
    participant CLI as imgdb scan(subprocess)
    participant DB as metadata.db

    U->>FE: ドライブ選択→「スキャン開始」
    FE->>BE: POST /api/scan {drive_label}
    BE->>CLI: subprocess起動(非同期)
    BE-->>FE: job_id を返す
    loop 1~2秒ごと
        FE->>BE: GET /api/scan/{job_id}/progress
        BE->>DB: scan_sessionsを読み取り(読み取り専用)
        DB-->>BE: files_seen/added/skipped等
        BE-->>FE: 進捗JSON
        FE->>FE: プログレスバー更新
    end
    CLI-->>BE: 終了コード
    BE-->>FE: 完了通知(成功/一部スキップ/エラー)
```

ドライブ選択ドロップダウン、「フルスキャン」チェックボックス、「スキャン開始」ボタン。実行中はプログレスバー・処理件数・推定残り時間(CLI取扱説明書5.2章の1行進捗と同じデータソース)を表示し、「中断」ボタンでサブプロセスへ中断信号を送る(CLIの`Ctrl+C`と同義。安全に中断でき、次回は増分スキャンで再開されることをCLI取扱説明書6章の設計通りそのまま継承する)。

### 5.4 検索

タブ切り替え: テキスト/画像/類似/重複/メタデータ。クエリ入力欄(テキストボックス、または画像ファイルのドラッグ&ドロップ、またはfile_id指定)、フィルタ(日付範囲・カメラ・ドライブ)。結果はサムネイルのグリッド表示。

```mermaid
sequenceDiagram
    participant U as 利用者
    participant FE as フロントエンド
    participant BE as FastAPIバックエンド
    participant CLI as imgdb search(subprocess)
    participant TD as thumbnails.db

    U->>FE: クエリ入力→「検索」
    FE->>BE: POST /api/search {type, query, filters}
    BE->>CLI: imgdb search ... --format json
    CLI-->>BE: JSON(file_id, content_hash, score, path等)
    BE-->>FE: 検索結果リスト
    FE->>FE: グリッド描画(各セルは img タグ)
    loop サムネイルごと
        FE->>BE: GET /api/thumbnail/{content_hash}
        BE->>TD: BLOB読み取り(読み取り専用)
        BE-->>FE: image/jpeg バイナリ
    end
```

サムネイルをクリックすると詳細パネルが開き、重複している全パス(canonical_file_id、詳細設計書5章)、ドライブラベル、撮影日時等のメタデータを表示。「フルサイズを開く」ボタンは対象ドライブが接続中なら既定の画像ビューアで開き、未接続なら「{ドライブラベル}を接続してください」と案内する。

### 5.5 メンテナンス

`review-missing`の一覧(チェックボックス選択可)→「選択項目を削除確定」ボタン(`confirm-delete --file-id ... --yes`に相当、押す前に件数を示す確認ダイアログを出す)。`check-consistency`実行ボタンと結果表示。`gc-thumbnails`実行ボタン。

### 5.6 バックアップ

宛先パス選択(フォルダ選択ダイアログ)、Tier選択(1/2/all)、「バックアップ実行」ボタンと進捗、最終バックアップ日時の表示。

### 5.7 設定

config.yamlの主要項目(9章)をフォームで編集。

## 6. CLIとの連携方式

- 操作系コマンドは`subprocess`(Windowsでは`creationflags=CREATE_NO_WINDOW`でコンソールウィンドウの点滅を防ぐ)で起動し、**終了コードのみ**で成否を判定する(詳細設計書10.1章・9章の終了コード表に準拠)
- 参照系コマンドは`--format json`(詳細設計書10.3章)で起動し、標準出力のJSONをそのまま描画データとして使う。標準出力の表形式テキストをパースすることはしない(壊れやすいため)
- GUIは`--config`オプションで、GUI自身の設定(インストール時に決めた既定のconfig.yamlパス)を明示的に渡す。CLI取扱説明書3.3章の探索順序(`--config` > `IMGDB_CONFIG` > カレントディレクトリ)はGUIでは使わず、常に`--config`で明示する(GUIプロセスのカレントディレクトリに依存させないため)
- 長時間コマンド(scan、backup run、index migrate)はFastAPI側で`asyncio.create_subprocess_exec`を使い、イベントループをブロックしない
- **【Rev.2追加】** scan/index migrate/maintenance confirm-deleteを多重に起動してしまった場合(3章のJob Object対策をすり抜けてGUIの強制終了後に孤立プロセスが残った場合、またはGUIとは別にターミナルから手動で同じコマンドを実行した場合)、詳細設計書Rev.6のOSレベル排他ロックにより2つ目の起動は終了コード6で即座に失敗する。GUIはこれを他の終了コードと同様にそのまま検知し、8章のダイアログで通知する。つまり多重実行を防ぐ正しさの根拠はCLI/OS側にあり、GUIは単にその結果を表示するだけでよい

## 7. 状態管理・スレッディング

- FastAPIはasync定義とし、subprocess起動は`asyncio.create_subprocess_exec`、SQLite読み取りは同期APIのためスレッドプール(`run_in_executor`)経由で呼ぶ
- 実行中のジョブ(scan/backup run/index migrate等)はバックエンドのメモリ上に`job_id → {pid, started_at, command}`として保持する(プロセス再起動で消えてよい。永続化の必要はない。永続的な進捗の正データは7章同様`scan_sessions`テーブル側にある)。**【Rev.2で明記】** このjob_id管理はあくまで進捗表示用の便宜的な記録であり、「多重実行を防ぐ」という正しさの保証はこれには依存しない。GUIがクラッシュしてこのメモリ上の記録が失われても、多重実行の防止は詳細設計書Rev.6のOSレベル排他ロック(9章参照)と3章のJob Objectが担うため、GUI再起動後にjob_idを覚えていなくても安全性は損なわれない
- フロントエンドは`setInterval`(1〜2秒間隔)で進捗エンドポイントをポーリングする。CLI自身の進捗更新間隔(200件 or 2秒、詳細設計書10.2章)とほぼ同じ間隔にすることで、CLIとGUIの「見え方」の一貫性を保つ
- GUIを閉じる際、実行中のジョブがあれば「スキャンが実行中です。終了すると中断されます。続行しますか?」の確認を出す。続行を選ぶとサブプロセスへ中断信号を送って終了する(CLI取扱説明書6章の「Ctrl+Cで安全に中断できる」という既存の性質をそのまま利用するだけで、GUI側に新しい安全性保証を作り込む必要はない)

## 8. エラー表示

CLIの終了コード(詳細設計書9章・10.1章)をGUIのダイアログ種別にマッピングする。

| 終了コード | 意味 | GUIでの表示 |
|---|---|---|
| 0 | 成功 | トースト通知(「完了しました」) |
| 1 | 一般エラー | エラーダイアログ+ログ抜粋表示 |
| 2 | 設定/引数不正 | 設定画面なら該当フィールドを赤枠表示、それ以外はダイアログ |
| 3 | 一部スキップ/問題検出 | 警告トースト+「ログを開く」ボタン |
| 4 | ドライブ未接続 | ダイアログ「{ラベル}が見つかりません。接続を確認してください」+再試行ボタン |
| 5 | GPU利用不可(`GpuNotAvailableError`、詳細設計書9章) | ダイアログ「GPUが利用できません」+CLI取扱説明書2.5章を参照する案内リンク |
| 6 | 他の書込み操作が実行中(`AlreadyRunningError`、詳細設計書8.7章・9章。**Rev.2で追加**) | ダイアログ「既に他の操作が実行中です。しばらく待って再試行してください(前回強制終了した処理がまだ終了処理中の可能性があります)」。再試行ボタン付き |

## 9. 設定画面

config.yamlの主要項目(詳細設計書11章の検証ルールに対応)をフォームで編集する。

| フォーム項目 | config.yamlのキー | 検証 |
|---|---|---|
| SSDの保存先フォルダ | paths.ssd_root | 存在するフォルダであること(フォルダ選択ダイアログ) |
| CLIPモデル | model.clip.name / pretrained | プルダウン選択(ViT-B-32 / ViT-L-14) |
| GPUを使う | model.clip.device | チェックボックス(cuda/cpu) |
| ベクトルインデックスの閾値 | vector_index.thresholds | 数値入力、flat<hnswであることをクライアント側でも検証 |
| missing保持日数 | lifecycle.missing_retention_days | 数値入力 |
| バックアップ先 | backup.dest | フォルダ選択ダイアログ |

保存時はYAMLファイルを書き出した後、`imgdb config validate --config <path>`(詳細設計書10.1章)を呼んで検証し、結果(成功/ConfigErrorの詳細)を表示する。

## 10. 配布・起動方法

- `imgdb`と同じPython仮想環境に、GUI用の追加パッケージ(fastapi, uvicorn, pywebview)をインストールする
- `pyproject.toml`に`imgdb-gui = "imgdb_gui.app:main"`のエントリポイントを追加し、`imgdb-gui`コマンドで起動できるようにする(詳細設計書10.0章のCLIエントリポイントと同じ仕組み)
- 起動すると、ローカルサーバーが立ち上がり、pywebviewのウィンドウが開く。デスクトップにショートカットを作る場合は`imgdb-gui`を指すショートカットを作成する
- 初回起動時、config.yamlが見つからない場合は設定画面(9章)へ自動的に誘導する
- Phase1では配布形態(exe化)までは行わず、CLIと同じ開発環境で動かす利用者を対象とする。将来、技術に詳しくない利用者へ配布する必要が出た場合はPyInstaller等でのexe化を検討する(11章)

## 11. 非対応・将来検討

- 複数PC/複数ユーザーからの同時アクセス(現状はシングルユーザー・ローカルのみを前提)
- モバイル対応、クラウド連携
- 多言語対応(日本語UIのみを前提)
- 初回セットアップウィザード(ドライブ登録・config作成を1画面で案内する)は有用だが、Phase1では手動設定(CLI取扱説明書3章と同じ手順をGUIの設定画面で行う)で済ませ、将来の改善項目とする
- exe化・インストーラ配布

## 12. このGUI設計で判明したCLI拡張の必要性(解決済み)

GUIの画面・連携方式を検討する過程で、詳細設計書Rev.4までのCLI仕様だけでは機能が不足する箇所が2つ見つかった。いずれも**詳細設計書Rev.5で解決済み**。

- **`search text/image/similar/dup/meta --format json`** → 詳細設計書Rev.5で、`maintenance review-missing`だけでなく読み取り専用コマンド全般(drives list, search *, maintenance check-consistency/review-missing, index status, status)に`--format table|json`を持たせる一般原則として確定した(詳細設計書10.1章・10.3章)。出力する`SearchResult`のフィールド(file_id, canonical_file_id, content_hash, score, metric, rel_path, drive_label, exif_taken_at等)も定義済み(詳細設計書8.6章)
- **`imgdb config validate [--config <path>]`** → 詳細設計書Rev.5で追加した(詳細設計書10.1章・11章)。`load_config()`の既存検証ロジックを呼ぶだけの薄いコマンドとして実装する

6章・9章で参照している連携方式は、この確定した仕様(10.3章のJSONスキーマ)に基づいて設計している。
