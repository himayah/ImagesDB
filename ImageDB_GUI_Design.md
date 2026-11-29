# 外付けHDD画像管理・類似検索システム GUIラッパー設計書(Rev.8)

imgdb CLIをラップするデスクトップGUIアプリケーションの設計書です。

> [!NOTE]
> 本書は[基本設計書](./ImageDB_BasicDesign.md)(Rev.2)・[詳細設計書](./ImageDB_DetailedDesign.md)(Rev.14)・[CLI取扱説明書](./ImageDB_CLI_Manual.md)(Rev.10)で確定した仕様を前提にした設計です。imgdb CLI本体(Phase1)・本GUI(imgdb_gui)ともに実装済みで、試運転できる段階にあります。
>
> 本書の初版執筆時、GUI対応のためにCLI側に小さな拡張(12章)が必要であることが判明し、**詳細設計書Rev.5で解決済み**です(`--format json`の対象拡大、`imgdb config validate`コマンドの追加)。12章は対応状況を示す記録として残しています。
>
> **Rev.2での変更**: 「GUI自身が強制終了された場合、起動済みのimgdb CLIサブプロセスがOSに孤立して残り続けないか」という観点での点検により、以下を追加しました。(1) 書込み系サブプロセスをWindows Job Objectに紐づけ、GUIプロセスが(正常終了ではなく)強制終了された場合もOSが子プロセスを連動して終了させる(3章・6章)。(2) それでもなお多重実行が発生した場合の最終防御として、詳細設計書Rev.6で追加されたOSレベルの排他ロック(終了コード6)をエラー表示に反映(8章)。7章の「job_idはメモリ上のみで永続化しない」という既存の設計は、正しさの保証が元々CLI側のscan_sessionsテーブルにあったため変更不要だが、多重実行防止の正しさの根拠がどこにあるかを明記するよう追記しました。
>
> **Rev.3での変更**: 「SSDを未調達のまま試運転を始め、後からSSDを調達した場合、GUIを動かしたままDB保存先を変更できないか」という要望を受け、`imgdb config relocate-ssd`(詳細設計書Rev.7で追加)をGUIから実行できるウィザードを設定画面に追加しました(2章・3章・5章・6章・8章・9.2章)。アプリの再起動や「繋ぎなおし」は不要で、移行完了後にGUIが`config.yaml`を再読込するだけで新しい保存先に切り替わります。
>
> **Rev.4での変更**: 試運転時の実際の操作感を踏まえ、サイドバー下部に明示的な「終了」ボタンを追加しました(5章・7章)。ウィンドウ右上のXと全く同じ確認フロー(実行中ジョブがあれば7章の確認ダイアログを経る)を通るため、安全性に関する既存設計への影響はありません。
>
> **Rev.5での変更**: Phase1実装(imgdb_gui)に着手した結果、「サブプロセスへ中断信号を送る」(5.3章・9.2章)を実現する具体的な手段がWindowsでは自明でないことが判明しました。コンソールを持たないサブプロセス(3章、`CREATE_NO_WINDOW`)には通常の`Ctrl+C`を外部から送る標準的な方法が無いため、`CREATE_NEW_PROCESS_GROUP`で起動したうえで`CTRL_BREAK_EVENT`を送る方式に確定しました(詳細設計書Rev.9・9章)。CLI側が`SIGBREAK`を`Ctrl+C`と同じ経路に割り当てているため、本書が既に記述していた「CLIのCtrl+Cと同義」という振る舞い自体に変更はありません。
>
> **Rev.6での変更**: 試運転で「中断」ボタンを押してもスキャンが全く止まらないという報告を受けて調査したところ、Rev.5で確定した`CTRL_BREAK_EVENT`方式は、Python 3.12のWindows版venv特有の中継プロセス(venvlauncher)が間に挟まることで、実際にSIGBREAKハンドラを持つプロセスまで信号が届いていなかったことが判明しました(詳細設計書Rev.11)。`imgdb_gui/jobs.py`・`imgdb_gui/cli_bridge.py`がサブプロセスを起動する際の実体Pythonの解決方法を修正し(`imgdb_gui/pyexec.py`新設)、中継プロセスを挟まない直接起動に変更しました。3章の「subprocess起動」・9.2章の中断手段そのものの設計(CREATE_NEW_PROCESS_GROUP+CTRL_BREAK_EVENT)自体に変更はなく、起動時に使うPythonインタプリタの解決方法だけが変わります。
>
> **Rev.7での変更**: 「ドライブ全体しか登録できない」「登録後の表示名を変更できない」「登録を削除できない」という要望により、詳細設計書Rev.13で`drives register`がフォルダ指定にも対応し、`drives rename`・`drives delete`が追加されました。ドライブ管理画面(5.2章)に表示名変更・削除ボタンを追加し、スキャン画面(5.3章)の`POST /api/scan`は`drive_label`ではなく`drive_id`を送るように変更しました(表示名の変更が内部参照に影響しないようにするため、ラベルではなく既存の内部ID(`drive_id`)を使う)。
>
> **Rev.8での変更**: 検索結果の詳細パネル(5.4章)が、設計・GUI取扱説明書には記載されていたものの実装されていないことが利用者からの報告で判明しました。サムネイルクリック時の選択枠線・詳細パネル・「フルサイズを開く」を実装し、6章に新設した`/api/files/{file_id}/detail`・`/api/files/{file_id}/open`を追記しました。いずれも読み取り専用の参照、またはOS既定ビューアでの読み取り専用のファイルオープンのみであり、CLIを経由しない(サムネイル画像と同じ、6章の既存方針の延長)。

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
| drives register / list / rename / delete【Rev.7で拡張】 | ○ ドライブ管理画面 |
| scan | ○ スキャン画面(進捗表示付き) |
| search text/image/similar/dup/meta | ○ 検索画面(サムネイルグリッド) |
| export | △ GUI自体がグリッド表示を提供するため、HTML出力は「エクスポート」ボタンとして任意機能に留める |
| maintenance check-consistency/review-missing/confirm-delete/gc-thumbnails | ○ メンテナンス画面 |
| backup run | ○ バックアップ画面 |
| index status/migrate | ○ ステータス画面に統合 |
| status | ○ ダッシュボード |
| **config relocate-ssd【Rev.3で追加】** | ○ 設定画面内のDB保存先移行ウィザード(9.2章) |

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
- **書込み/操作系コマンド**(scan、drives register、maintenance confirm-delete、maintenance gc-thumbnails、backup run、index migrate、**config relocate-ssd【Rev.3】**)は`subprocess`経由で`imgdb`コマンドを起動し、終了コードのみで成否を判断する(詳細設計書10.1章の終了コード表がそのままGUIの契機になる)
- **【Rev.2追加】** これらのサブプロセスはWindowsのJob Object(`JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE`)に紐づけて起動する。GUIプロセスがウィンドウを閉じる正常経路以外の方法で終了した場合(タスクマネージャでの強制終了、クラッシュ、OSのシャットダウン等、7章の確認ダイアログが表示される余地が無いケース)でも、OSがJob Objectを閉じる際に子プロセスを連動して終了させるため、`imgdb`のサブプロセスがGUIの消滅後も孤立して動き続けることがない。孤立プロセスが残ると、利用者がそれに気づかずGUI再起動後に同じドライブへ新たな`scan`を始めてしまい、faissインデックス(SQLiteと異なり複数プロセスからの同時書込み保護を持たない、詳細設計書8.7章)を破損させる恐れがあるため、この対策はGUI固有の安全性要件として追加した
  - **実装上の注意【Rev.2追加】**: 子プロセスは`CREATE_SUSPENDED`で起動し、`AssignProcessToJobObject`でJob Objectへの割り当てが完了した後に`ResumeThread`で実行を開始する。これを守らないと、プロセス生成とJob割り当ての間のごく短い時間差でGUIが力まった場合にその子プロセスだけJob Objectの保護対象から漏れる可能性がある(Windows API一般に知られたパターン)
  - **この対策が無くとも安全性は保たれる設計**: 上記の実装不備やWindows側の制約(入れ子Job Objectが使えない旧環境等、本システムの対象であるWindows 11では該当しない)により万が一孤立プロセスが生き残っても、詳細設計書Rev.6のOSレベル排他ロックが働くため、孤立プロセスが生きている間に新たな書込み操作を開始しようとすると終了コード6で即座に失敗するだけであり、faissインデックスが破損することはない。つまりJob Objectは「孤立プロセスをそもそも発生させない」ための対策、排他ロックは「孤立プロセスが発生してもデータを守る」ための対策であり、両者は目的が異なる二重の防御である
- **参照系コマンド**(search、drives list、status等)は`imgdb ... --format json`(詳細設計書10.3章)でサブプロセスを起動し、標準出力のJSONをそのまま画面に流し込む
- **進捗とサムネイル画像**は、CLIを経由せず`metadata.db`/`thumbnails.db`を直接(読み取り専用で)参照する。これはCLIの出力を都度パースする必要がなく、詳細設計書10.2章で「機械向け進捗はscan_sessionsを直接ポーリングする」と既に決めている設計をそのまま使うだけなので、新しい仕組みは増えない
- **【Rev.8追加】検索結果の詳細パネル**(5.4章)も同じ理由で`GET /api/files/{file_id}/detail`から`metadata.db`を直接(読み取り専用で)参照し、重複ファイルの一覧(`MetadataDB.find_active_duplicates`、詳細設計書5章のcanonical/重複の仕組み)まで含めて返す。「フルサイズを開く」(`POST /api/files/{file_id}/open`)は唯一の例外として軽い書込み系に見えるが、実際は`os.startfile`でOS既定の画像ビューアを起動するだけの読み取り専用操作であり、元ファイルの変更・移動・削除は一切発生しない(`export`のHTML出力と同様、人間がファイルを見る行為そのものはCLI一貫性の対象外とする10章の方針の延長)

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
    NAV -.常に最下部.-> X["終了【Rev.4で追加】"]
```

サイドバー最下部には画面遷移とは別に「終了」ボタンを常設する(他の画面ボタンから視覚的に区別して配置)。押すとウィンドウ右上のXと同じ確認フロー(7章)を経て終了する。

### 5.1 ダッシュボード

登録ドライブ数、総ファイル数、インデックス種別・件数(Flat/HNSW/IVF-PQ、基本設計書13章)、最終スキャン日時をカード表示。実行中のスキャンがあれば進捗バーをここにも表示する。

### 5.2 ドライブ管理【Rev.7で拡張】

登録済みドライブ/フォルダの一覧(ラベル・対象(ドライブ全体、またはフォルダのsubpath)・最終確認日時)。「ドライブ/フォルダを追加」ボタン→フォルダ選択ダイアログ(ドライブのルートでも任意のフォルダでもよい)→ラベル入力→`drives register`を実行。

各行に「表示名を変更」「削除」ボタンを持つ。「表示名を変更」は入力欄付き確認モーダル(7章の確認モーダルを拡張)で新しい表示名を受け取り、`drive_id`を指定して`drives rename`を実行する(表示名の変更はラベルのみに影響し、`scan`等の内部参照は`drive_id`を使うため影響を受けない、詳細設計書Rev.13・9章)。「削除」は確認前に`drives delete`のdry-run(件数取得のみ)を呼び、「X件のファイル分のデータが削除されます(元画像は削除されません)」と件数を示した上で確認を求め、確認後に`drives delete --yes`を実行する。

### 5.3 スキャン

```mermaid
sequenceDiagram
    participant U as 利用者
    participant FE as フロントエンド
    participant BE as FastAPIバックエンド
    participant CLI as imgdb scan(subprocess)
    participant DB as metadata.db

    U->>FE: ドライブ選択→「スキャン開始」
    FE->>BE: POST /api/scan {drive_id}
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
    U->>FE: サムネイルをクリック
    FE->>FE: 選択したセルに枠線を付ける(他の選択は解除)
    FE->>BE: GET /api/files/{file_id}/detail
    BE-->>FE: ファイル情報・重複ファイル一覧
    FE->>FE: 右側の詳細パネルに描画
    U->>FE: 「フルサイズを開く」
    FE->>BE: POST /api/files/{file_id}/open
    BE->>BE: ドライブ接続確認→os.startfile
```

サムネイルをクリックすると、選択した画像に枠線が付き、右側に詳細パネルが開く。パネルには重複している全パス(canonical_file_id、詳細設計書5章)、ドライブラベル、撮影日時等のメタデータを表示。「フルサイズを開く」ボタンは対象ドライブが接続中なら既定の画像ビューアで開き、未接続なら「{ドライブラベル}を接続してください」と案内する【Rev.8で実装】。

### 5.5 メンテナンス

`review-missing`の一覧(チェックボックス選択可)→「選択項目を削除確定」ボタン(`confirm-delete --file-id ... --yes`に相当、押す前に件数を示す確認ダイアログを出す)。`check-consistency`実行ボタンと結果表示。`gc-thumbnails`実行ボタン。

### 5.6 バックアップ

宛先パス選択(フォルダ選択ダイアログ)、Tier選択(1/2/all)、「バックアップ実行」ボタンと進捗、最終バックアップ日時の表示。

### 5.7 設定

config.yamlの主要項目(9章)をフォームで編集。**【Rev.3追加】** DB保存先フォルダの項目には、単純な書き換えとは別に「保存先を移行」ボタンを設け、既存データを失わずに保存先を変更するウィザード(9.2章)を起動できる。

## 6. CLIとの連携方式

- 操作系コマンドは`subprocess`(Windowsでは`creationflags=CREATE_NO_WINDOW`でコンソールウィンドウの点滅を防ぐ)で起動し、**終了コードのみ**で成否を判定する(詳細設計書10.1章・9章の終了コード表に準拠)
- 参照系コマンドは`--format json`(詳細設計書10.3章)で起動し、標準出力のJSONをそのまま描画データとして使う。標準出力の表形式テキストをパースすることはしない(壊れやすいため)
- GUIは`--config`オプションで、GUI自身の設定(インストール時に決めた既定のconfig.yamlパス)を明示的に渡す。CLI取扱説明書3.3章の探索順序(`--config` > `IMGDB_CONFIG` > カレントディレクトリ)はGUIでは使わず、常に`--config`で明示する(GUIプロセスのカレントディレクトリに依存させないため)
- 長時間コマンド(scan、backup run、index migrate)は`subprocess.Popen`(Job Object付き、3章の`jobs.py`)で起動する。APIルート自体は後述(7章)の通り同期関数として定義しており、`asyncio`のサブプロセスAPIは使わない
- **【Rev.2追加】** scan/index migrate/maintenance confirm-delete/**config relocate-ssd【Rev.3】**を多重に起動してしまった場合(3章のJob Object対策をすり抜けてGUIの強制終了後に孤立プロセスが残った場合、またはGUIとは別にターミナルから手動で同じコマンドを実行した場合)、詳細設計書Rev.6のOSレベル排他ロックにより2つ目の起動は終了コード6で即座に失敗する。GUIはこれを他の終了コードと同様にそのまま検知し、8章のダイアログで通知する。つまり多重実行を防ぐ正しさの根拠はCLI/OS側にあり、GUIは単にその結果を表示するだけでよい
- **【Rev.3追加】** `config relocate-ssd`が成功した場合(終了コード0)、GUIは`config.yaml`を再読込し、以後の参照系コマンド・直接DB読み取りの接続先を新しい`ssd_root`へ切り替える。**GUIプロセス自身の再起動は不要**(9.2章)

## 7. 状態管理・スレッディング

- 各APIルートは`async def`ではなく同期関数(`def`)として定義する。FastAPI(Starlette)は同期関数のルートを自動的にスレッドプールで実行するため、subprocess起動(`subprocess.Popen`・`subprocess.run`、`jobs.py`・`cli_bridge.py`)やSQLite読み取りはどちらも素の同期APIをそのまま呼ぶだけでよく、`asyncio`は一切使っていない
- 実行中のジョブ(scan/backup run/index migrate等)はバックエンドのメモリ上に`job_id → {pid, started_at, command}`として保持する(プロセス再起動で消えてよい。永続化の必要はない。永続的な進捗の正データは7章同様`scan_sessions`テーブル側にある)。**【Rev.2で明記】** このjob_id管理はあくまで進捗表示用の便宜的な記録であり、「多重実行を防ぐ」という正しさの保証はこれには依存しない。GUIがクラッシュしてこのメモリ上の記録が失われても、多重実行の防止は詳細設計書Rev.6のOSレベル排他ロック(9章参照)と3章のJob Objectが担うため、GUI再起動後にjob_idを覚えていなくても安全性は損なわれない
- フロントエンドは`setInterval`(1〜2秒間隔)で進捗エンドポイントをポーリングする。CLI自身の進捗更新間隔(200件 or 2秒、詳細設計書10.2章)とほぼ同じ間隔にすることで、CLIとGUIの「見え方」の一貫性を保つ
- GUIを閉じる際、実行中のジョブがあれば「スキャンが実行中です。終了すると中断されます。続行しますか?」の確認を出す。続行を選ぶとサブプロセスへ中断信号を送って終了する(CLI取扱説明書6章の「Ctrl+Cで安全に中断できる」という既存の性質をそのまま利用するだけで、GUI側に新しい安全性保証を作り込む必要はない)
- **【Rev.4追加】** 上記の確認は、ウィンドウ右上のXからだけでなく、サイドバー下部の明示的な「終了」ボタンからも同じ経路で行われる(5章)。実行中ジョブの有無はバックエンドのjob_id一覧(本章)で判定するだけで、新たな状態は持たない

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
| 1 or 2(`config relocate-ssd`のみ) | DB保存先移行のコピー・検証失敗、または移行先フォルダが不正(`RelocationError`、詳細設計書8.7章・9章。**Rev.3で追加**) | 9.2章のウィザード内にエラーダイアログ「移行に失敗しました。移行元データは変更されていません」+ログ抜粋。移行先フォルダ選択からやり直せる |
| 3(`config relocate-ssd`のみ) | 利用者による中断(**Rev.3で追加**) | 情報トースト「中断しました(移行元データは無事です)」。再開はできないため、やり直す場合はウィザードを最初から実行する |

## 9. 設定画面

config.yamlの主要項目(詳細設計書11章の検証ルールに対応)をフォームで編集する。

| フォーム項目 | config.yamlのキー | 検証 |
|---|---|---|
| DBの保存先フォルダ(本格運用では外付けSSDを推奨) | paths.ssd_root | 存在するフォルダであること(フォルダ選択ダイアログ) |
| CLIPモデル | model.clip.name / pretrained | プルダウン選択(ViT-B-32 / ViT-L-14) |
| GPUを使う | model.clip.device | チェックボックス(cuda/cpu) |
| ベクトルインデックスの閾値 | vector_index.thresholds | 数値入力、flat<hnswであることをクライアント側でも検証 |
| missing保持日数 | lifecycle.missing_retention_days | 数値入力 |
| バックアップ先 | backup.dest | フォルダ選択ダイアログ |

保存時はYAMLファイルを書き出した後、`imgdb config validate --config <path>`(詳細設計書10.1章)を呼んで検証し、結果(成功/ConfigErrorの詳細)を表示する。

### 9.2 DB保存先の移行ウィザード【Rev.3で追加】

「DBの保存先フォルダ」項目の横にある「保存先を移行」ボタンから起動する。利用者はフォルダを選ぶだけでよく、`config relocate-ssd`(詳細設計書8.7章)に必要な入力・手順はGUIがすべて代行する。

```mermaid
sequenceDiagram
    participant U as 利用者
    participant FE as フロントエンド
    participant BE as FastAPIバックエンド
    participant CLI as imgdb config relocate-ssd(subprocess)

    U->>FE: 設定画面で「保存先を移行」をクリック
    FE->>BE: GET /api/config/ssd-size
    BE-->>FE: 現在のssd_root合計サイズ(読み取り専用のファイルサイズ集計、CLI不使用)
    U->>FE: 移行先フォルダを選択(フォルダ選択ダイアログ)
    FE->>BE: GET /api/fs/free-space?path=...
    BE-->>FE: 空き容量。合計サイズ未満なら画面上で警告し「開始」を無効化
    U->>FE: 「移行を開始」をクリック
    FE->>BE: POST /api/config/relocate-ssd {dest}
    BE->>CLI: subprocess起動(Job Objectに紐づけ、3章と同様)
    BE-->>FE: job_id を返す
    loop 1~2秒ごと
        FE->>BE: GET /api/config/relocate-ssd/{job_id}/progress
        BE->>BE: "<dest>\.imgdb_relocating_progress.json"を直接読み取り(詳細設計書10.2章)
        BE-->>FE: 進捗JSON(コピー済み/合計バイト数)
        FE->>FE: プログレスバー更新
    end
    CLI-->>BE: 終了コード
    BE-->>FE: 完了通知
    FE->>FE: 成功(0)ならconfig.yaml再読込を依頼
```

1. **現在の保存先・サイズの表示**: `ssd_root`配下のファイルサイズをGUIが直接集計して表示する(CLIを呼ばない読み取り専用処理。5.4章でサムネイルBLOBを直接読むのと同じ考え方)
2. **移行先フォルダの選択**: フォルダ選択ダイアログ。選んだ時点で空き容量を確認し、現在のサイズより少なければ「開始」ボタンを無効化して警告を表示する(事前チェック自体は`relocate-ssd`本体のRelocationError判定の手前でGUI側が親切のために行う二重チェックであり、安全性の根拠はあくまでCLI側のRelocationError判定にある)
3. **開始**: `config relocate-ssd --dest <path>`を3章と同じWindows Job Object付きサブプロセスとして起動する
4. **進捗表示**: `<dest>\.imgdb_relocating_progress.json`(詳細設計書8.7章・10.2章)を直接ポーリングしてプログレスバーを更新する。標準出力はパースしない(他の操作系コマンドと同じ方針)
5. **中断**: 「中断」ボタンを押すと、まず確認ダイアログ「中断すると次回は最初からコピーをやり直すことになります。中断しますか?」を表示する。「中断する」を選んだ場合のみサブプロセスへ中断信号を送る。CLIを直接ターミナルで使う場合の二段階`Ctrl+C`ガード(CLI取扱説明書5.9章)と同じ安全性を、GUIでは1回の確認ダイアログで実現する(GUIはサブプロセスへの信号送信を自分で制御できるため、CLIのような「誤って1回だけ送ってしまう」心配が無いため)
6. **完了**: 終了コード0ならGUIは`config.yaml`を再読込し、以後の画面(ダッシュボード・検索等)は新しい`ssd_root`を参照する。**ウィンドウを閉じて開き直す操作は不要。** 完了ダイアログに「移行元フォルダ(`<元のパス>`)は内容を確認後、手動で削除してください」と案内する
7. **失敗・中断**: 終了コード1/2/3/6は8章の表に従って表示する。いずれの場合も移行元データは無傷であり、再試行はウィザードを最初から(フォルダ選択から)やり直すだけでよい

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
