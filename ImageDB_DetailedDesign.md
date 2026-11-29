# 外付けHDD画像管理・類似検索システム 詳細設計書(Rev.16)

基本設計書(Rev.2)承認を受けて確定した詳細設計に対し、技術者レビューで指摘された実装阻害要因・リソース浪費要因を解消。Rev.3では「外部ツールを含めて一貫してCLIとして動作するか」という観点での点検結果を反映。Rev.4では、CLI取扱説明書(ImageDB_CLI_Manual.md)の執筆過程で見つかった3つの未決事項を確定。Rev.5では、GUIラッパー設計書(ImageDB_GUI_Design.md)の設計過程で判明した、CLIの構造化出力(JSON)不足とconfig検証コマンドの欠落を解消。Rev.6では、「強制終了からの再開性・外部ツール利用時のゴミの残留」という観点での点検結果を反映し、多重起動防止の欠落を解消。Rev.7では、SSD未調達のまま試運転を開始し後からSSDを調達した場合の「DB保存先(`ssd_root`)の安全な変更手段」が欠落していることが判明し、これを解消した。Rev.8では、「長時間処理全般について、中断・再開の安全性と、再開できない場合の警告の有無」を点検し、`backup run`の再実行に関する欠陥を解消した。Rev.9では、Phase1実装(imgdbパッケージ)に着手した結果判明した、GUIから書込み系サブプロセスへ「Ctrl+Cと同義の中断信号」を配送する具体的な仕組みを記録した。Rev.10では、試運転でGUIの進捗バーが全く動かないという報告を受けて調査した結果判明した、`scan`の進捗表示が対象ファイルの総数を把握しておらず件数(進行度合いが分からない絶対数)しか出せない、という設計上の抜けを解消した。Rev.11では、試運転でGUIの「中断」ボタンがスキャンを全く止められないという報告を受けて調査した結果判明した、Rev.9で確定した`CTRL_BREAK_EVENT`方式が実機(Python 3.12のvenv環境)では実際には届いていなかったという実装上の欠陥を解消した。Rev.12では、Rev.10で追加した対象ファイル数の計測(scan開始直後に一度ツリー全体を数える)が、計測が終わるまでスキャン本体の開始を待たせてしまうという使い勝手上の問題が見つかり、計測を別スレッドでバックグラウンド化した。Rev.13では、ドライブ全体しか登録できない・登録後の表示名を変更できない・登録を削除できない、という3点の要望を受け、スキャン対象をドライブ配下の任意のフォルダまで拡張し、表示名の変更(`drives rename`)・登録と関連データの削除(`drives delete`)を追加した。Rev.14では、GUIで「検索に失敗しました」という表示が実際には何を意味するのか(該当件数0件か、本当のエラーか)という問い合わせを受けて調査した結果判明した、ファイル名に日本語環境のANSIコードページ(cp932)で表現できない文字(ウムラウト・キリル文字等)が含まれるだけで`--format json`の出力全体がUnicodeEncodeErrorで壊れるという欠陥を解消した。Rev.15では、第三者視点でのコードレビュー(無駄な処理・リソース浪費・レアケースでのエラーの観点)を実施し、`backup run`がシングルクオートを含む移行先パスでSQL構文エラーになる欠陥、検索処理のN+1問い合わせ、pHash総当たり比較が1行ずつ素のPythonループで変換していた非ベクトル化、`config relocate-ssd`の移行先が移行元と同一の場合の分かりにくいエラー、`thumbnail.format`が実際には`imgdb_gui`側の固定値(image/jpeg)としか整合しないにもかかわらず検証されていなかった欠陥、GUIラッパーのJob Objectハンドルが解放されずGUIプロセスの生存中蓄積し続ける欠陥を解消した。レビューで見つかったが対応を見送った項目(チェックポイント頻度・スキャン中の全パス保持・カウンタ更新のDB書込み頻度等、クラッシュ耐性のトレードオフを伴うもの)は記録として残し、対応は見送った。Rev.16では、Rev.15で「あえて見送った」各項目について、「ロバストであること」を基本方針として改めて方針を決め、対応した。チェックポイント頻度は、`every_n_vectors`を固定値のまま使うとインデックスが成長するにつれ累積書込み量がO(N²)で増大する(100万件規模で数百GB相当と推計)ため、`vector_index.checkpoint.growth_ratio`(既定0.02)を新設し、閾値を`max(every_n_vectors, 現在件数×growth_ratio)`として現在の件数に比例させることでO(N)に抑えた(小規模時は`every_n_vectors`を下限として保つ)。スキャン中の全パス保持(`sweep_missing`用の`seen_rel_paths`集合、100万件規模で150〜300MB相当)は、そもそも「歩いたパスの集合」を「まだ存在するか」の代用指標として使っていたこと自体が間接的で、拡張子フィルタでスキップされたファイルを誤って「消失」と判定しうる不正確さも併せ持っていたため、`sweep_missing()`を「DB上activeだった各パスについて、ディスク上に実在するか直接確認する」方式に変更し、集合の保持自体を不要にした(メモリ削減と同時に意味的にも正しくなった)。`drives delete`/`maintenance confirm-delete`の1ファイルごとの個別コミット・個別ベクトル削除は、大量ファイルのドライブで非常に遅くなる非効率を抱えていたが、単純に全件を1トランザクションへまとめると、クラッシュ時の再処理範囲が「全件」まで広がってしまうトレードオフがあった。500件単位のチャンクに分け、チャンク内はDBを1トランザクション・ベクトル削除を1回のバッチ呼び出しにまとめ、チャンクの境界でのみ確定させることで、コミット・FAISS呼び出し回数を大きく減らしつつ、クラッシュ時の再処理範囲を最大1チャンク分に限定した。`_delete_file()`は既に削除済みの行に対しても安全に再実行できる(canonical昇格後はcanonical_file_idが昇格先を指すため、二重処理にならない)ため、チャンクの途中で中断しても同じ削除操作を再実行するだけで安全に完了できる。`model.clip.name`/`pretrained`の誤指定は、`load_config()`では検証されず、scan/search実行中にopen_clip内部の分かりにくい例外として初めて表面化していたが、`load_config()`時点での検証はopen_clip/torchのimportをCLIPを使わない全コマンドに強制する(意図的な遅延import設計、8.1章)ため採用しなかった。代わりに、どのコマンドでも実際にモデルをロードする直前に呼ばれる`load_clip_model()`内で、open_clipを既にimportした直後(追加importコスト無し)に`open_clip.list_pretrained()`との照合を行い、無効な組み合わせを明確な`ConfigError`に変換するよう変更した。軽微な項目として、(1) スキャン開始時のembedding次元数検出が、ウォームアップ推論と全く同じダミー入力に対してもう一度別の推論を行っていた無駄を解消し、ウォームアップの最後の出力から次元数を読み取るだけにした、(2) `iter_reconstruct()`(index migrate時等)がベクトルをid1件ごとにPythonループで`reconstruct()`していた非ベクトル化を、faissの`reconstruct_batch()`によるバッチ処理に変更した(Flat/HNSW/IVF-PQの3バックエンドとも、IDMap2およびDirectMap.Hashtable設定済みのIVF-PQで正しく動作することを確認済み)、(3) GUIラッパー(`imgdb_gui/app.py`)の起動時ポート選定が「空きポートを確認→一旦close→その番号でuvicornが再度bind」という2段階になっており、理論上はその間に他プロセスへポートを奪われる余地があった。uvicornの`fd`(既存ソケットを直接渡す)方式も検討したが、uvicorn側の実装が`socket.AF_UNIX`固定かつ`pragma: py-win32`(Windows対象外)であることを確認し、本プロジェクトの対象OS(Windows)では使えないと判断した。そのため、ポート奪取そのものを防ぐのではなく、起動失敗(ポート競合に限らずどの原因であっても)を`server.started`の確認で検知し、気づかれないまま空白のwebviewウィンドウが開いてしまう事態を避け、明確なエラー表示で終了するよう変更した。

---

## Context

基本設計書([ImageDB_BasicDesign.md](./ImageDB_BasicDesign.md) Rev.2)は承認済み。詳細設計書Rev.1に対し、経験豊富なプログラマ/情報工学技術者の視点での第三者レビューを実施した結果、以下の問題が指摘された。

- **Critical**: thumbnails.dbの書込み順序とfile_id発行タイミングの矛盾(file_idが存在する前に書込みが必要になっていた)
- **Critical**: canonical行が削除されるとまだactiveな重複行が特徴量を失う(資産ロスト)
- **Critical**: `files_fts`(FTS5外部コンテンツ方式)の同期トリガー欠落(検索インデックスが更新されない)
- **High**: `EmbeddedItem`がCLIP入力テンソルを不要に保持し、Writerのキューでメモリを浪費
- **High**: ベクトルインデックス移行処理のピークメモリがRAM予算と矛盾する恐れ
- **Medium**: missing_sinceのクリア漏れ、保持日数のハードコード、missing→active復帰呼び出しの欠落、全行インデックスの無駄
- **Low**: クエリベクトル正規化の明記漏れ、ログローテーション方針の欠落

Rev.2はこれらすべてに対応した。続いて「一貫してCLIとして動作するか」を点検した結果、以下が未確定であることが判明し、Rev.3で解決した。

- **CLIパッケージング未確定**: `imgdb`コマンドのエントリポイントが定義されていなかった(→10.0章)
- **ドライブのvolume_guid解決方法**: 実機でctypes(Win32 API)による解決を検証済み、追加パッケージ・管理者権限は不要と確認(→8.7章)
- **missing→deleted確認フローが対話前提になりうる**: スクリプト実行(無人実行)に対応できる形へ分離(→7章・10章)
- **バックアップ方針がCLIサブコマンド化されていない**: `imgdb backup run`として確定(→10章・基本設計書14章)

Rev.3はこれらに対応した。続いて、CLI取扱説明書([ImageDB_CLI_Manual.md](./ImageDB_CLI_Manual.md))を実際に書いてみたところ、以下の3点が未確定であることが判明し、Rev.4で解決した。

- **config.yamlの探索順序が未定義**: `--config` / 環境変数 / カレントディレクトリの優先順位を確定(→8.1章・10.0.1章)
- **GPU/CUDAが利用できない場合の挙動が未定義**: `device: "cuda"`指定時に利用不可なら即エラーにする遅延チェック方式を確定(→8.1章・9章)
- **長時間実行コマンドの進捗表示形式が未定義**: 人間向けの1行進捗表示と、機械向けには既存の`scan_sessions`テーブルを正データとしてそのまま使う方式を確定(→10章)

Rev.4はこれらに対応した。続いて、GUIラッパー設計書([ImageDB_GUI_Design.md](./ImageDB_GUI_Design.md))を検討したところ、以下の2点でCLIの機能が不足していることが判明し、Rev.5で解決した。

- **読み取り専用コマンドに構造化出力(JSON)が無い**: `maintenance review-missing`以外の参照系コマンドが表形式のテキストしか出力できず、GUIが結果を描画するために標準出力をパースせざるを得なかった。「読み取り専用コマンドは全て`--format table|json`に対応する」という一般原則を確定し、`SearchResult`等の出力スキーマを定義した(→8.6章・10.1章・10.3章)
- **設定ファイルの検証だけを行うコマンドが無い**: GUIの設定画面で保存した内容を、スキャン等を実行せずに検証する手段が無かった。`imgdb config validate`を追加した(→10.1章)

Rev.5はこれらに対応した。続いて、「プロセスがどの時点で強制終了されても中途半端な状態を残さず、次回実行時に未処理分だけを安全に続きから再開できるか」「外部ツールを利用する箇所で強制終了によりゴミ(孤立プロセス・破損ファイル)が残らないか」という観点で全体を再点検した。CLI単体のクラッシュ耐性(チェックポイント+WAL、thumbnails→metadata→faiss+WALの安全側書込み順序、tmp+os.replaceによるアトミック置換)は既存設計(基本設計書8.3章・本書6章・8.5章)で十分に確保されていたが、以下の1点が未対応であることが判明し、Rev.6で解決した。

- **多重起動防止の欠落**: GUIラッパー(ImageDB_GUI_Design.md)はimgdb CLIを`subprocess`として起動する「外部ツール利用」の構図を持つが、GUI自身が(正常終了ではなく)強制終了された場合、起動済みの`imgdb scan`等の子プロセスがOSに孤立したまま残る可能性があり、GUI再起動後もその存在を知る手段が無かった。一方、`scan`/`index migrate`/`maintenance confirm-delete`が直接操作するfaissインデックス・`vectors.wal`はSQLiteと異なり複数プロセスからの同時書込みに対する保護を持たないため、孤立プロセスが残ったまま利用者が気づかずに同じSSDへ新たな書込み操作を開始すると、インデックスが破損する恐れがあった。OSレベルの排他ロック(`ops/lock.py`、8.7章)による多重起動防止を追加し、これを解消した(→8.7章・9章・10.1章・12章)。このロックはOSのファイルハンドルに紐づくため、プロセスがどのように終了しても(正常終了・`Ctrl+C`・強制終了・クラッシュ)OSが自動的に解放し、手動でのゴミ掃除は発生しない。

Rev.6はこれに対応した。続いて、「SSDを未調達のまま試運転を開始し、後からSSDを調達した場合にDB保存先(`ssd_root`)を安全に変更できるか」という観点で点検したところ、以下が未対応であることが判明し、Rev.7で解決した。

- **保存先変更(引っ越し)手段の欠落**: GUIの設定画面(GUIラッパー設計書9章)は`paths.ssd_root`の値を書き換えて検証するだけで、既存のDB・インデックスを新しい場所へコピーする処理を持たなかった。単純にパスだけ変更すると、新しい場所にはデータが無い状態から始まってしまう。`imgdb config relocate-ssd --dest <path>`コマンド(`ops/relocate.py`)を新設し、これを解決した(→8.1章・8.7章・9章・10.1章・12章)。コピーが完了し整合性を検証した後にのみ`config.yaml`をアトミックに切り替える(コピー中は移行元に一切書き込まない)設計のため、コピーの途中で強制終了・クラッシュしても移行元データは無傷のまま残る。コピー自体は再開可能にせず「中断したら次回は最初からやり直し」という単純な設計を採用したが、数十〜数百GB規模のコピーが`Ctrl+C`一回の誤操作で無駄にならないよう、1回目の`Ctrl+C`では警告するだけで中断せず、短時間内の2回目でのみ実際に中断する二段階ガードを設けた。既存の多重起動防止ロック(Rev.6)はこのコマンドにもそのまま適用し、移行中に元の`ssd_root`へ`scan`等が書き込むことを防ぐ。

Rev.7はこれに対応した。続いて、「長時間処理全般について、中断・再開の安全性と、再開できない場合の警告の有無」という観点で全コマンドを横断的に再点検した。`scan`は既存設計通り中断しても続きから再開でき問題なし。`index migrate`は中断すると構築中の新インデックスは最初からやり直しになるが、旧インデックスは無傷で使い続けられ、再構築自体も数分程度(実測速度から500万件規模でも約6分)と短く、実害は小さいと判断した。一方、`backup run`には以下のCriticalな欠陥が判明し、Rev.8で解決した。

- **`backup run`の再実行が常に失敗する**: `VACUUM INTO <dest>`はSQLiteの仕様上、出力先ファイルが既に存在すると即座にエラーになる。従来の実装案は`<dest>`へ直接`VACUUM INTO`していたため、**中断の有無にかかわらず、同じ`--dest`への2回目以降の`backup run`は(1回目が正常終了していても)必ず失敗する**という欠陥があった。これは「対話確認が無いため無人実行可能」(基本設計書14章)というタスクスケジューラでの週次自動バックアップの前提そのものを壊すものであり、かつ警告なく静かに失敗し続けるため無人運用では発覚が遅れる恐れがあった。一時ファイル名へ`VACUUM INTO`し、成功後に`os.replace`で正式名へ切り替える方式(8.7章)に変更し、これを解決した。この方式では中断(どの原因でも)の有無を問わず常に再実行が成功する。

Rev.8はこれに対応した。続いて、Phase1実装(imgdbパッケージ)に着手し、GUIラッパー(imgdb_gui)も試運転できる段階まで実装したところ、「GUIから書込み系サブプロセスへCtrl+Cと同義の中断信号を送る」(GUIラッパー設計書5.3章・9.2章で既に合意していた仕様)を実現する**具体的な手段がWindowsでは自明ではない**ことが判明した。コンソールを持たないサブプロセス(GUIラッパー設計書3章、`CREATE_NO_WINDOW`で起動)に対しては、通常の`Ctrl+C`(`CTRL_C_EVENT`)を外部から送る標準的な方法が無い。実機検証により、サブプロセスを`CREATE_NEW_PROCESS_GROUP`で起動したうえで`CTRL_BREAK_EVENT`を送り、CLI側は起動時に`signal.SIGBREAK`を`signal.default_int_handler`(`Ctrl+C`時と同じ`KeyboardInterrupt`を発生させる標準関数)に割り当てておく、という組み合わせが確実に機能することを確認した。Rev.9ではこの仕組みを8.7章・9章に記録した。

Rev.9に続き、試運転中のGUIで「スキャン画面にもともとあるバーグラフが全く動かない」という報告を受けて調査した。10.2章で確定していた進捗表示方式は、`scan_sessions.files_seen`(処理済み件数の絶対数)を正データとするもので、**対象ファイルの総数(分母)をどこにも保持していなかった**。件数だけでは「全体のどれくらい進んだか」を計算できないため、GUIのバーグラフは実装当初から進捗率を描画する手段を持たず(件数テキストの表示のみ実装され、バー自体は見た目だけ用意されたまま未接続だった)、人間向けの1行進捗表示も同じ理由でプレースホルダのまま止まっていた。`scan`開始直後に`walk_drive`で対象ファイル数を1回数え、`scan_sessions.files_total`として記録することで解決した(→3章・8.3章・10.2章)。この計測はツリー走査をもう一度行うため走査コストは実質2倍になるが、スキャン全体の所要時間はCLIP推論側が支配的なため許容範囲と判断した。計測中に中断(Ctrl+C/CTRL_BREAK_EVENT)されても、以降の処理と同じ中断処理(スレッドの後始末・sessionを`aborted`で記録)が働く。

Rev.10に続き、「試すためにGUIの『中断』ボタンを押したがスキャンが止まらない」という報告を受けて調査したところ、Rev.9で確定した`CTRL_BREAK_EVENT`方式そのものに欠陥が見つかった。原因はPython 3.12のWindows版venvの仕組みにある: `.venv\Scripts\python.exe`は実体のインタプリタではなく、実体(`pyvenv.cfg`の`home`が指す素のPythonインストール)をもう1段子プロセスとして起動するだけの小さな中継バイナリ(venvlauncher)になっている。`subprocess.Popen([sys.executable, "-m", "imgdb.cli", ...])`のように`sys.executable`(常にこの中継バイナリのパスを指す)で起動すると、GUIから見た「直接の子プロセス」は中継バイナリであり、実際に`imgdb.cli`を実行してSIGBREAKハンドラ(Rev.9)を登録しているのは中継バイナリがさらに起動した孫プロセスになる。GUI側のJobManagerは`CREATE_NEW_PROCESS_GROUP`で直接の子プロセス(=中継バイナリ)を起動して`CTRL_BREAK_EVENT`をそこへ送るが、孫プロセスは`CREATE_NEW_PROCESS_GROUP`の対象ではないため信号が届かない。実機のプロセスツリーを確認し、`中断`ボタン操作後も中継バイナリ・孫プロセスのいずれも終了しないことを確認して特定した。`sys._base_executable`(中継バイナリを介さない実体のpython.exeパス。Python 3.11以降で常に利用可能)を直接起動し、`__PYVENV_LAUNCHER__`環境変数(venvlauncher自身が内部で使っているのと同じ、venvのsite-packagesを有効化させる仕組み)を渡すことで、中継無しの直接起動に変更し解決した(`imgdb_gui/pyexec.py`)。これにより`scan`以外の書込み系コマンド(`backup run`・`index migrate`・`maintenance confirm-delete`・`config relocate-ssd`)や、読み取り専用コマンドのsubprocess起動(6章)も同様に中継無しになる。

Rev.11に続き、「対象ファイル数の計測に時間がかかる環境では、計測が終わるまでスキャンそのものの開始が待たされてしまい、画面が止まって見える」という指摘を受けた。Rev.10時点の実装は、計測(`walk_drive`をもう一度辿る)をスキャン本体の処理より前に、同じスレッドで完了させてから処理を始める構成になっており、計測に時間がかかる実データでは起動直後の待ち時間として利用者に見えてしまっていた。計測を別スレッドにし、スキャン本体の処理と並行して進めるよう変更した(`imgdb/scan/walker.py`の`count_files_background()`)。計測スレッドは数え終わるまでの間、約1秒ごとに`scan_sessions.files_total`を更新するため、スキャン開始直後は分母(files_total)が無い「計測しています」表示になり、その後は暫定的な(まだ数え終わっていない)総数で進捗率が表示され、計測が進むにつれて分母が増え、進捗率が一時的に下がって見えることがある(10.2章)。計測スレッドは、スキャン本体が中断・完了・失敗したいずれの場合も停止を指示される(ただし継続中でも daemon スレッドのためプロセス終了時には後始末不要)。

Rev.12に続き、試運転を進める中で「ドライブ全体しか登録できず、フォルダ単位で指定できない」「登録後にラベル(表示名)を変更できない」「登録を削除できない」という3点の要望があった。調査の結果、`drives`テーブルは`volume_guid`に単純なUNIQUE制約があり、同一ボリューム上の複数フォルダを別登録として持てない構造だったこと、`label`がGUI(`<select>`の値)・CLI(`--drive <label>`)・検索結果表示のいずれでも「識別キー」として直接使われており、`drive_id`(既に存在する内部識別子)がGUI層では一度も使われていなかったこと、`get_volume_guid()`(Win32 `GetVolumeNameForVolumeMountPointW`)はボリュームのマウントポイント(ドライブ文字のルート)でなければ失敗し、任意のサブフォルダでは使えないこと、が判明した。Rev.13で以下を解消した。

- **フォルダ単位のスキャン対象**: `drives`に`subpath`(ボリュームルートからの相対パス、空文字=ドライブ全体)を追加し、一意制約を`UNIQUE(volume_guid)`から`UNIQUE(volume_guid, subpath)`に変更した(→3章)。`drives register --path`に渡されたパスがボリュームのルートでない場合、そのパスが属するドライブのルートのvolume_guidと、ルートからの相対パスを求めて保存する(詳細は10.1章)。
- **表示名の変更**: `drives rename --drive-id <id> --label <new-label>`を追加した(→10.1章)。`drive_id`は新設の識別子ではなく、既存の内部キーをそのまま使う。GUIが`scan`を起動する際も(`<select>`の値・`/api/scan`のボディを含め)`drive_id`を使うよう変更し、表示名の変更が内部参照に影響しないようにした(→9章)。DBレベルのUNIQUE制約は張らず、重複ラベルの拒否はアプリ層(`MetadataDB.rename_drive`)で行う。
- **登録の削除**: `drives delete --drive-id <id> --yes`(既定はdry-run)を追加した(→10.1章)。個々のファイルの削除は既存の`ops/maintenance.py`の`_delete_file()`(資産ロスト防止ロジックを含む)にそのまま委譲し、その後`files`・`scan_sessions`・`drives`の当該行を物理的に削除する(「DBから削除する」という要望を文字通り満たすのと、`PRAGMA foreign_keys=ON`下でのFK制約を満たすため、既存の個別ファイル削除(status='deleted'の論理削除)とは異なり物理削除にしている)。他ドライブの重複ファイルが削除対象ドライブのcanonical行を参照していた場合も、`_delete_file()`の既存ロジックがそのまま資産ロストを防ぐ。

Rev.13に続き、「GUIで検索すると『検索に失敗しました』と表示されることがあるが、該当件数0件のときなのか、本当のエラーなのか」という問い合わせを受けて調査した。該当件数0件自体は元から正常終了(終了コード0、`{"results": [], "count": 0, ...}`)であり、GUIは「結果がありません」という別のメッセージを出すため、両者は混同されないはずだった。しかし実際に再現したところ、**実データ(日本語環境以外の言語のファイル名を含む大規模コレクション)で検索するとほぼ確実に失敗する深刻な欠陥**が見つかった。

原因はPythonの標準入出力の文字コード決定ロジックにある。Pythonは`sys.stdout`/`sys.stderr`が実際のコンソールに接続されているかどうかで既定の文字コードを変える。対話的なターミナルから直接`imgdb`を実行した場合はコンソール自体の設定に従う(本件発覚後の再現時、たまたまUTF-8対応のターミナルだったため再現しなかった)。一方、GUIラッパーが`subprocess.run(capture_output=True)`(`cli_bridge.py`)や`subprocess.Popen(stdout=PIPE)`(`jobs.py`)で起動する場合、標準出力は実コンソールではなくOS側のパイプに繋がれるため、Pythonは`locale.getpreferredencoding()`、すなわち日本語環境のOSのANSIコードページ(**cp932**)を既定の文字コードとして使おうとする。`--format json`の出力(`print(json.dumps(obj, ensure_ascii=False))`)はファイルパス等の実データをUnicodeの生の文字として書き出すため、ファイル名にドイツ語のウムラウト(ä等)やキリル文字のようなcp932で表現できない文字が1文字でも含まれていると、その時点で`UnicodeEncodeError`が発生し、JSON出力全体が書き出せずに終了コード1で異常終了する。これはGUI・CLIいずれの検索ロジック自体のバグではなく、検索結果は正しく得られていたにもかかわらず、それを書き出す段階で毎回クラッシュしていたことになる。多言語のファイル名が混在する実データ(本システムが主対象とする、長年蓄積された個人の画像コレクション)では、この問題が発生しない検索はむしろ稀だったと考えられる。

`imgdb/cli.py`の`main()`冒頭で`sys.stdout.reconfigure(encoding="utf-8")`・`sys.stderr.reconfigure(encoding="utf-8", errors="replace")`を呼び、CLIが常にUTF-8で書き込むよう固定して解決した。これに伴い、GUI側でサブプロセスの出力を読み取る`subprocess.run`/`subprocess.Popen`(`cli_bridge.py`・`jobs.py`)にも明示的に`encoding="utf-8"`を指定する必要がある(指定しないと、今度は読み取り側がcp932でデコードしようとして同種のエラーになるため)。

**本書は設計書であり、Phase1のimgdbパッケージ(CLI)は実装済み。imgdb_gui(GUIラッパー)も試運転可能な段階まで実装済み。**

## 1. 目的・適用範囲

対象は基本設計Rev.2の16章で定義したPhase1(単一ドライブ、Flatインデックス、CLI、現状データでの受け入れテスト)。Phase2以降(複数ドライブ、HNSW/IVF-PQ移行)の詳細設計は、Phase1着手後、必要なタイミングで追補する。

## 2. 用語・命名規約

- **canonical行**: 同一content_hashを持つファイル群のうち、サムネイル・pHash・embeddingの実体を保持する代表行(5章参照)
- **孤立レコード**: metadata.dbとthumbnails.dbの一方にのみ存在するレコード(6章参照)
- 命名規約: テーブル名/列名はsnake_case、Pythonモジュール/関数名もPEP8準拠のsnake_case、クラス名はPascalCase

## 3. DDL確定版

基本設計のDDLに対し、5章(重複ファイル処理)・7章(missing→deletedライフサイクル)の決定を反映して列を追加した。さらにRev.2では、技術者レビューで指摘された3つのCritical事項(thumbnailsのキー設計、FTS5トリガー、部分インデックス)を反映している。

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
    content_hash     TEXT NOT NULL,          -- BLAKE3。thumbnails.dbの自然キーとしても使う(Rev.2)
    canonical_file_id INTEGER REFERENCES files(file_id),  -- NULL=自分がcanonical
    phash            TEXT,                   -- canonical行のみ値を持つ
    width            INTEGER,
    height           INTEGER,
    exif_taken_at    TEXT,
    exif_camera      TEXT,
    exif_json        TEXT,
    status           TEXT NOT NULL DEFAULT 'active', -- active/missing/deleted
    missing_since    TEXT,                   -- status='active'への復帰時はNULLに戻す(4.1章, Rev.2で明記)
    vector_synced    INTEGER NOT NULL DEFAULT 0,  -- canonical行のみ意味を持つ
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    UNIQUE(drive_id, rel_path)
);
CREATE INDEX idx_files_content_hash  ON files(content_hash);
CREATE INDEX idx_files_canonical     ON files(canonical_file_id);
CREATE INDEX idx_files_status        ON files(status);
-- [Rev.2] missing_sineは大半の行がNULLのため部分インデックス化(無駄なインデックス肥大化を避ける)
CREATE INDEX idx_files_missing_since ON files(missing_since) WHERE missing_since IS NOT NULL;

CREATE VIRTUAL TABLE files_fts USING fts5(file_name, rel_path,
    content='files', content_rowid='file_id');

-- [Rev.2 追加] files_fts は external-content 方式のため、files側の変更を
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
-- thumbnails.db
-- [Rev.2 変更] キーをfile_id(metadata.db生成)からcontent_hashへ変更。
-- 理由: file_idはmetadata.dbへのINSERT後にしか発行されないため、
-- 6章の書込み順序(thumbnails.db -> metadata.db)が成立しなかった(Critical-1)。
-- content_hashはFeatureWorkerの時点で既に確定しているため、順序上の矛盾が解消する。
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
    missing --> active: 再検出(missing_sinceをNULLへクリア。Rev.2で明記)
    missing --> deleted: 90日超過+手動確認(7章: 事前にcanonical委譲を実施)
    deleted --> [*]: 行はソフトデリートで保持
```

> **[Rev.2]** missing→active復帰時は必ず`missing_since`をNULLへクリアする。クリアしないと、過去にmissingになった古いタイムスタンプが残存し、その後再度missingになった際の90日判定が誤ったタイミングで発生する。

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

> **[Rev.2]** canonical行が7章のライフサイクルでdeletedになる場合、他にactiveな重複行が残っていれば先にcanonicalを委譲する必要がある。具体的な手順は7章を参照。

## 6. metadata.db / thumbnails.db 整合性方針(確定)

2つのSQLiteファイルを跨ぐ厳密なACIDトランザクション(ATTACH DATABASEによる単一トランザクション化)は採用しない。ファイルを分離した目的(バックアップ単位の分割、基本設計14章)が薄れるためである。代わりに**書き込み順序の固定**と**起動時整合性チェック**の組み合わせで実用上十分な一貫性を確保する。

> **[Rev.2で修正]** Rev.1は「①thumbnails.db→②metadata.db」の2段階順序としていたが、thumbnails.dbのキーがfile_id(metadata.dbのAUTOINCREMENTで生成)だったため、file_idが存在する前にthumbnails.dbへ書き込むことができず、順序そのものが成立しなかった(Critical-1)。3章でthumbnails.dbのキーをcontent_hashへ変更したことで、この矛盾を解消し、以下の3段階の順序として確定した。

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
- missingのファイルが再検出された場合、自動的にactiveへ復帰し、missing_sinceをNULLへクリアする(4.1章)。既定の保持期間は**90日**で、`config.yaml`の`lifecycle.missing_retention_days`で変更可能(Rev.2で設定化。8.1章参照)
- 保持期間を超えたものは、`imgdb maintenance review-missing`実行時に一覧表示する(自動削除はしない。ドライブの入れ替え等でfalse-positiveが起きうるため)
- ユーザーが一覧から明示的に確認した行のみdeletedへ遷移する。**[Rev.3]** 確認は対話的なy/n確認プロンプトを設けず、`imgdb maintenance confirm-delete`を明示的に実行した場合のみ遷移する(10章)。これにより対話シェルでもタスクスケジューラ等からの無人実行でも同一の挙動になる

### 削除前のcanonical委譲(Rev.2で追加、Critical-2対応)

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
def delete_file(file_id):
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
            vector_index.remove(np.array([canonical_id]))
    db.set_status(file_id, 'deleted')
```

filesの行自体は削除しない(ソフトデリートのまま保持)。理由: 将来同一content_hashのファイルが再度見つかった場合、deleted行の存在によって「過去に見たことがある画像」という情報を保持できる。

## 8. モジュール別インターフェース定義

以下はPhase1実装の起点となるインターフェース定義(型・docstring相当)。実装本体は本書の範囲外。

### 8.1 config.py

```python
def resolve_config_path(explicit: Path | None) -> Path:
    """[Rev.4 追加] config.yamlの場所を次の優先順位で決定する(10.0.1章):
    1. explicit(--configで明示された場合)
    2. 環境変数 IMGDB_CONFIG
    3. カレントディレクトリの .\\config.yaml
    いずれにも該当しなければ ConfigError(終了コード2)を発生させる。"""

def load_config(path: Path) -> AppConfig:
    """config.yamlを読み込み、HF_HOME/TORCH_HOMEを設定する。
    torch/open_clipをimportする前に呼ぶこと(基本設計7章)。
    検証エラー時は ConfigError を発生させる。"""

def load_clip_model(cfg: ClipConfig):
    """[Rev.4 追加] CLIPモデルを実際にロードする直前に呼ぶ共通ヘルパー。
    cfg.device == "cuda" かつ torch.cuda.is_available() が False の場合は
    GpuNotAvailableError を発生させ、モデルロードを試みずに即座に失敗させる
    (9章)。cfg.device == "cpu" を明示している場合は、速度低下の警告ログを
    出すのみで続行する(オプトイン)。
    pipeline/embedding.py の embedding_worker と search/vector_search.py の
    クエリembedding生成の両方からこの関数を呼び、チェックを一元化する。
    drives/maintenance/backup/index status/statusなど、CLIPを使わない
    コマンドではこの関数は呼ばれないため、GPU有無を問われない。"""

def write_config(path: Path, cfg: AppConfig) -> None:
    """[Rev.7 追加] AppConfigの内容をconfig.yamlへtmp+os.replaceでアトミックに
    書き出す(8.5章のfaissスナップショット保存や9.5章のロックファイルと同じ、
    書込み中の強制終了で中途半端なYAMLが残らないようにするための方式)。
    GUIの設定画面(GUIラッパー設計書9章)が保存ボタンで呼ぶ処理と、
    ops/relocate.py(8.7章)が移行完了時にssd_rootを切り替える処理の
    両方からこの関数を使う(書込み経路を一本化する)。"""

@dataclass
class LifecycleConfig:            # [Rev.2 追加]
    missing_retention_days: int = 90   # 7章。設定化によりマジックナンバーを排除

@dataclass
class AppConfig:
    ssd_root: Path
    clip: ClipConfig          # name, pretrained, device, batch_size, max_wait_ms, warmup_batches
    vector_index: VectorIndexConfig  # backend, flat_max_vectors, hnsw_max_vectors, migrate_chunk_size
    pipeline: PipelineConfig  # reader_threads, feature_backend, feature_workers, queue_sizes
    hashing: HashingConfig    # content_hash_algo='blake3', phash_hash_size
    lifecycle: LifecycleConfig  # [Rev.2 追加]
    drives: list[DriveConfig] # label, volume_guid, root_hint
```

### 8.2 db/metadata.py

```python
class MetadataDB:
    def register_drive(self, volume_guid: str, label: str,
                        capacity_bytes: int) -> int: ...
    def resolve_drive_root(self, volume_guid: str) -> Path | None: ...
    def find_by_content_hash(self, content_hash: str) -> list[FileRecord]: ...
    def find_active_duplicates(self, canonical_file_id: int,
                                exclude_file_id: int) -> list[FileRecord]:
        """[Rev.2 追加] canonical委譲(7章)のために使う。"""
    def promote_canonical(self, new_canonical_file_id: int) -> None:
        """[Rev.2 追加] new_canonical_file_id.canonical_file_id を NULL にし、
        同じグループの他の行のcanonical_file_idをnew_canonical_file_idへ更新する。"""
    def insert_file(self, drive_id: int, rel_path: str, stat: os.stat_result,
                     content_hash: str, canonical_file_id: int | None) -> int: ...
    def update_feature_result(self, file_id: int, phash: str, width: int,
                               height: int, exif: dict) -> None: ...
    def set_status(self, file_id: int, status: str) -> None:
        """status='active'に遷移する場合はmissing_sinceをNULLへクリアする。
        status='missing'に遷移する場合はmissing_sinceを現在時刻で上書きする
        (過去の古い値を残さない。Rev.2で明記)。"""
    def sweep_missing(self, drive_id: int, seen_file_ids: set[int]) -> int:
        """今回のスキャンで検出されなかったactive行をmissingへ。件数を返す。"""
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

def handle_diff(existing: FileRecord | None, stat: os.stat_result,
                 db: MetadataDB) -> DiffResult:
    """[Rev.2 追加] classify()の結果に応じた呼び出し側ロジックを明示する。
    これが抜けていると「一度missingになったファイルが再検出されても
    activeに戻らない」というバグになる(技術者レビューでの指摘)。"""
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
    """[Rev.2 修正] clip_inputを保持しない軽量な構造に変更。
    Writerはclip_input(約600KB/枚のテンソル)を一切使わないため、
    Q4(maxsize=1000)まで運ぶと最大600MB超を無駄に専有していた(High-4)。"""
    raw: RawItem; content_hash: str; thumbnail: bytes
    phash: str; width: int; height: int; exif: dict
    skip_embedding: bool; vector: np.ndarray | None

def reader_loop(q_in: Queue[RawItem], q_out: Queue[bytes]) -> None: ...
def feature_worker(q_in: Queue[bytes], q_out: Queue[FeatureItem]) -> None: ...

def embedding_worker(q_in: Queue[FeatureItem],
                      q_out: Queue[EmbeddedItem], cfg: ClipConfig) -> None:
    """起動時に config.load_clip_model(cfg) でモデルをロードする
    ([Rev.4] GPU不可時はここでGpuNotAvailableErrorが発生し、パイプライン起動前に
    処理全体を中止できる)。ロード後、cfg.warmup_batches回のダミー推論で
    ウォームアップする(基本設計18章: コールドスタートが約150ms/batchと判明したため)。
    [Rev.2] ベクトル計算後、FeatureItem.clip_inputは参照を保持せず破棄し、
    EmbeddedItemには残りのフィールドのみを積んでq_outへ渡す。"""

def writer_loop(q_in: Queue[EmbeddedItem], meta_db: MetadataDB,
                thumb_db: ThumbnailDB, index: VectorIndexBackend,
                session_id: int) -> None:
    """6章の書込順序(① thumbnails.db(content_hashキー) -> ② metadata.db
    -> ③ faiss+WAL)を厳守する。[Rev.4] 併せてscan_sessionsの進捗カウンタ
    (files_seen/files_added/files_updated/files_skipped)を更新する。
    このカウンタが10.2章の進捗表示(人間向け1行表示・機械向けポーリング)の
    唯一のデータソースとなる。"""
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
        """[Rev.2 変更] reconstruct_all()(全件一括)からバッチ単位の
        イテレータへ変更。移行処理のピーク メモリを抑えるため(High-5)。"""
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
    S4 -- Yes --> S5["④ .building として保存→検証<br/>(件数一致・サンプルクエリ比較)"]
    S5 --> S6["⑤ os.replaceでアトミック切替<br/>旧indexは.bakとして1世代保持"]
```

> **[Rev.2]** Rev.1は`reconstruct_all()`で全件を一括メモリ展開していたが、500万件規模(HNSW上限)では旧インデックス常駐分(約12.3GB)+再構築配列(約10GB)+新インデックス構築分が重なり、一時的にRAM32GBの大半を消費する恐れがあった(High-5)。`vector_index.migrate_chunk_size`(config.yaml、既定10万件)単位でチャンク処理することで、ピークメモリを再構築配列1チャンク分(約200MB)程度に抑える。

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
    """[Rev.5 追加] --format jsonで出力する構造化結果の単位(10.3章)。
    GUIラッパー(ImageDB_GUI_Design.md)がサムネイルグリッドを描画する際、
    このまま画面に表示する最小限のフィールドのみ持つ(サムネイル本体のバイト列は
    含まない。GUIはcontent_hashをキーにthumbnails.dbを直接読む、6章参照)。"""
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
    [Rev.2 注記] q.vectorは検索前に必ずL2正規化すること。IndexFlatIP/HNSWは
    内積をコサイン類似度として扱う前提のため、クエリ側が未正規化だとスコアの意味が崩れる
    (インデックス側は投入時に正規化済み。18章の実機検証でも正規化後の値を使用)。"""
def run_phash_search(q: SearchQuery, meta_db: MetadataDB,
                      max_distance: int = 8) -> list[SearchResult]: ...
def run_meta_search(q: SearchQuery, meta_db: MetadataDB) -> list[SearchResult]: ...

def embed_query_text(text: str, cfg: ClipConfig) -> np.ndarray: ...
def embed_query_image(path: Path, cfg: ClipConfig) -> np.ndarray:
    """[Rev.4] いずれもconfig.load_clip_model(cfg)経由でモデルを取得する。
    device="cuda"指定でGPU不可ならここでGpuNotAvailableErrorが発生する
    (9章)。search text/image/similarコマンドでのみ呼ばれ、
    search dup(pHashのみ)・search metaでは呼ばれない。"""
```

### 8.7 ops/*(volume.py, maintenance.py, backup.py)【Rev.3で追加】

「外部ツールを含めて一貫してCLIとして動作するか」の点検(Context参照)で洗い出した、ドライブ識別・保守・バックアップを担うモジュール群。いずれも標準入力を読まず(対話的プロンプトなし)、スクリプト/タスクスケジューラからの無人実行と対話シェルからの実行が完全に同一の挙動になるようにする。

```python
# ops/volume.py
def get_volume_guid(drive_letter: str) -> str | None:
    """ctypes経由でkernel32.GetVolumeNameForVolumeMountPointWを呼び、
    \\\\?\\Volume{GUID}\\ 形式の文字列を返す。
    追加パッケージ(pywin32等)は不要、管理者権限も不要(実機検証済み:
    C:ドライブで \\?\\Volume{830c6b26-...}\\ の取得に成功、非管理者ユーザーで実行)。
    対象ドライブが存在しない場合はNoneを返す。"""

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
    実際にdeletedへ遷移させる。標準入力からの対話確認は行わない。"""
```

```python
# ops/backup.py
def run_backup(cfg: AppConfig, dest: Path,
                tier: Literal[1, 2, "all"] = 1) -> BackupResult:
    """Tier1: metadata.dbを `VACUUM INTO <dest>\\metadata.db.tmp` でコピーし、
    成功後に`os.replace`で`<dest>\\metadata.db`へアトミックに置き換える。
    index/の現行スナップショット(*.faiss、os.replaceで常にアトミックに書かれているため
    コピー時点の状態がそのまま一貫したスナップショットになる)とvectors.walも、
    同様にdest側の`.tmp`名へコピーしてから`os.replace`でdestへ置き換える。
    Tier2(tier=2 または "all"): thumbnails.dbも同様の手順(`.tmp`名へVACUUM INTO→
    os.replace)でコピーする。
    VACUUM INTOはSQLite標準のオンラインバックアップ機構で、排他ロックが不要なため、
    スキャン実行中でも整合性のあるコピーが取れる(基本設計書14章)。

    【Rev.8で追加】VACUUM INTOは出力先ファイルが既に存在すると即座にエラーになる
    仕様のため、直接`<dest>\\metadata.db`等へVACUUM INTOしていた旧実装案では、
    1回目のbackup runが正常終了した後、**2回目以降のbackup runが同じdestに対して
    常に失敗する**という欠陥があった(中断の有無に関係なく発生する)。実行開始時に
    同名の`.tmp`ファイルが残っていれば(前回の中断の痕跡として)無条件に削除してから
    VACUUM INTOし直すことで、どのような理由(正常終了後の再実行・Ctrl+C・クラッシュ・
    タスクスケジューラ実行中のスリープ等)でも次回実行は必ず成功するようにした。
    `os.replace`による置き換えの直前までは、destに残っている前回の正常なバックアップ
    ファイルは一切変更されないため、今回の実行が失敗しても前回分は失われない。"""
```

```python
# ops/lock.py 【Rev.6で追加】
@contextmanager
def acquire_exclusive_lock(ssd_root: Path) -> Iterator[None]:
    """scan / index migrate / maintenance confirm-delete(execute=Trueの時のみ)が
    処理開始前に呼ぶ。<ssd_root>\\imgdb.lock に対しOSレベルの排他ロック
    (Windowsではmsvcrt.locking。ファイルの『存在』ではなくOSが管理する
    ファイルハンドルの状態そのもの)を無待機で取得する。
    既に他プロセスがロックを保持している場合は待たず即座に
    AlreadyRunningErrorを発生させる(9章)。
    with文を抜ける(正常終了・例外のいずれでも)とロックを解放する。
    プロセスが強制終了・クラッシュした場合もOSがプロセス終了時に
    ファイルハンドルを回収してロックを解放するため、手動でのロック解除や
    imgdb.lockファイルの削除は不要(そのファイル自体は常に存在してよい
    無害な0バイトマーカーであり、ロック保持者がいなければ単なる空ファイル)。
    scan/index migrateは実行区間の全体を、maintenance confirm-deleteは
    execute=Trueのときのみ(dry-run実行時は対象を変更しないため不要)
    このロックで囲む。backup run・maintenance gc-thumbnails/check-consistency/
    review-missingはfaissインデックス本体を書き換えない(backup runは
    読み取りコピーのみ、gc-thumbnailsはthumbnails.db側のみ)ため対象外とし、
    scan実行中でも並行実行できる性質(8.7章backup run・基本設計書14章)を
    損なわない。ロック競合時に発生させる例外(AlreadyRunningError)は
    9章で定義する。"""
```

> **[Rev.6 追加]** faissインデックス・`vectors.wal`はSQLiteと異なり複数プロセスからの同時書込みに対する保護を持たない。GUIラッパー(ImageDB_GUI_Design.md)がimgdb CLIを`subprocess`として起動する構成では、GUI自身が強制終了された場合に子プロセスがOSに孤立して残り続け、GUI再起動後にその存在を知る手段が無いまま利用者が新たな書込み操作を開始してしまう恐れがある。本ロックはそのような多重起動を検出してfaissインデックスの破損を防ぐための最終防御であり、GUI側の対策(GUIラッパー設計書3章・6章のWindows Job Object採用)と合わせて二重に保護する。

```python
# ops/relocate.py 【Rev.7で追加】
def relocate_ssd_root(cfg: AppConfig, config_path: Path, dest: Path) -> None:
    """`imgdb config relocate-ssd --dest <dest>`の実体。現在の`cfg.ssd_root`配下
    (db/・index/。imgdb.lockは対象外、移行先で新規に生成されるため)を`dest`へ
    丸ごとコピーし、検証後に`config.yaml`の`paths.ssd_root`を`dest`へアトミックに
    切り替える(config.write_config、8.1章)。処理の全区間、
    acquire_exclusive_lock(cfg.ssd_root)(本章)を保持し、同一ssd_rootへの
    scan/index migrate/maintenance confirm-delete/他のrelocate-ssdの
    多重実行を防ぐ。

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
    ⑤ config.write_config()で`config.yaml`の`paths.ssd_root`をdestへ切り替え、
       `.imgdb_relocated_ok`マーカーを削除する。
    ⑥ ロックを解放して終了する(終了コード0)。移行元フォルダは自動削除しない。
       内容を確認したうえで利用者が手動で削除する想定(CLI取扱説明書8.5章)。

    **中断ガード**: `Ctrl+C`(SIGINT)を1回受けても即座には中断せず、「中断すると
    次回は最初からコピーをやり直すことになります。本当に中断する場合は10秒以内に
    もう一度Ctrl+Cを押してください」という警告を標準エラー出力へ表示するだけで
    処理を継続する。10秒以内に2回目のSIGINTを受けた場合のみ、現在のコピーを
    中止してdestの不完全なコピーを削除し、終了コード3で終了する(例外は使わず
    シグナルハンドラから直接sys.exitする、ConsistencyError等の非致終的ケースと
    同様の扱い)。`taskkill /F`・クラッシュ・電源断など警告を出す機会が無い終了の
    場合は、常に「次回は最初からやり直し」側(②)の挙動になるだけであり、
    手動後始末は不要。GUIから呼ぶ場合はこの二段階SIGINTガードの代わりに、
    GUI自身が「中断すると最初からやり直しになります。中断しますか?」という
    確認ダイアログを一度表示したうえでサブプロセスへ中断信号を送る
    (GUIラッパー設計書9.2章)。"""
```

## 9. エラーハンドリング・ログ仕様

```python
class ImgDBError(Exception): pass
class ConfigError(ImgDBError): pass          # 設定不備、起動時に即終了
class DriveNotFoundError(ImgDBError): pass    # volume_guid未解決、スキャン中止
class CorruptImageError(ImgDBError): pass     # 1ファイル単位、FeatureWorkerが捕捉してスキップ
class IndexMigrationError(ImgDBError): pass   # 移行検証失敗、旧インデックスを維持して中止
class ConsistencyError(ImgDBError): pass      # maintenanceコマンドが検出、非致命的
class GpuNotAvailableError(ImgDBError): pass  # [Rev.4 追加] device="cuda"指定だが利用不可。load_clip_model()が発生させる
class AlreadyRunningError(ImgDBError): pass   # [Rev.6 追加] 同一ssd_rootへのscan/index migrate/
                                               # maintenance confirm-delete/relocate-ssdの多重起動。ops.lock.acquire_exclusive_lock()が発生させる
class RelocationError(ImgDBError): pass       # [Rev.7 追加] config relocate-ssdの移行先検証失敗
                                               # (空でない/空き容量不足)、またはコピー後の整合性検証失敗。ops.relocate.relocate_ssd_root()が発生させる
```

- ロガーはモジュール単位(imgdb.scan, imgdb.pipeline, imgdb.search 等)
- ログファイルはlogs/scan_YYYYMMDD_HHMMSS.log(基本設計7章のディレクトリ構成)、デフォルトINFO、--verboseでDEBUG
- **[Rev.2 追加]** `logging.handlers.RotatingFileHandler`相当でファイルサイズ上限(既定100MB)とバックアップ数(既定3)を設定し、長時間スキャン(累計23〜46時間)でのログ肥大化を防ぐ
- 1ファイル単位の例外(CorruptImageError等)はWARNINGでパスと理由を記録し処理続行
- 致命的例外はERRORでトレースバックを記録し、Writerのバッファをフラッシュしてaborted/failedへ
- **[Rev.4 追加]** `GpuNotAvailableError`はCLIPモデルをロードする直前(load_clip_model()内)でのみ判定する遅延チェック。`drives`/`maintenance`/`backup`/`index status`/`status`等、CLIPを使わないコマンドでは判定自体が行われないため、GPU非搭載機でも支障なく動作する
- **[Rev.6 追加]** `AlreadyRunningError`は処理開始前(パイプライン起動・インデックス移行・削除実行・移行コピー開始のいずれも始める前)に判定するため、ロック競合時はDB・faissインデックスへの書込みが一切発生しない状態で即座に終了する
- **[Rev.7 追加]** `RelocationError`はコピー開始前(移行先検証)またはコピー完了後(整合性検証)のいずれかの境界でのみ判定し、コピーの最中に判定することはない。いずれの場合も移行元のconfig.yaml・DB・faissインデックスには一切書き込みが発生しない(8.7章のops/relocate.py参照)
- **[Rev.9 追加]** `scan`・`config relocate-ssd`はいずれも起動直後に、Windows環境でのみ存在する`signal.SIGBREAK`を`signal.default_int_handler`(`Ctrl+C`=`SIGINT`受信時にPythonが内部で使う、`KeyboardInterrupt`を発生させる標準関数)へ割り当てる。対話シェルから直接実行した場合は何も変わらない(`Ctrl+C`は元からこの経路を通る)。GUIラッパー(`CREATE_NO_WINDOW`+`CREATE_NEW_PROCESS_GROUP`で起動したコンソールを持たないサブプロセス)が`CTRL_BREAK_EVENT`を送った場合も、これにより全く同じ`KeyboardInterrupt`経路(`scan`は8.3章の再開性保証、`config relocate-ssd`は8.7章の二段階ガード)へ合流する。`config relocate-ssd`は`SIGINT`(対話シェルでの誤操作防止、二段階)と`SIGBREAK`(GUIは確認ダイアログを経てから送るため即時)でガードの強さを区別する(8.7章のops/relocate.py参照)
- **[Rev.11 追加]** GUIがCLIサブプロセスを起動する際は、`sys.executable`ではなく`sys._base_executable`(Python 3.12のvenv特有の中継バイナリ=venvlauncherを介さない実体のpython.exe)を直接起動する(`imgdb_gui/pyexec.py`)。`sys.executable`で起動すると中継バイナリがもう1段子プロセスを起動してしまい、`imgdb.cli`本体(≒SIGBREAKハンドラの登録先)が「孫」プロセスになってしまうため、GUIが`CREATE_NEW_PROCESS_GROUP`で直接起動したつもりの「子」プロセスへ`CTRL_BREAK_EVENT`を送っても、実際にSIGBREAKハンドラを持つ孫プロセスには届かない。この経緯の詳細はContextの章を参照

## 10. CLI仕様確定版

### 10.0 パッケージング・エントリポイント【Rev.3で追加】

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

### 10.0.1 config.yamlの探索順序【Rev.4で追加】

全サブコマンドに共通する前処理として、`cli.py`の`main()`は起動直後に`config.resolve_config_path()`(8.1章)を呼び、以下の優先順位でconfig.yamlの場所を決定する。

1. `--config <path>`(グローバルオプション、明示指定)
2. 環境変数`IMGDB_CONFIG`
3. カレントディレクトリの`.\config.yaml`
4. いずれにも該当しなければ`ConfigError`を発生させ、終了コード2で即終了する(「`--config`を指定するか、`IMGDB_CONFIG`を設定するか、config.yamlのあるディレクトリで実行してください」という旨のメッセージを表示)

この規約はCLI取扱説明書(3.3章・4.1章)の記述をそのまま仕様として確定したものである。

### 10.1 サブコマンド一覧

対話的なプロンプト(y/n確認など)は一切使わない。確認が必要な操作(削除・バックアップ)は「一覧表示コマンド」と「実行コマンド(明示フラグ必須)」に分離し、対話シェルからの実行とタスクスケジューラ等からの無人実行が同一の挙動になるようにする【Rev.3】。

**グローバルオプション**(サブコマンドの前に指定): `--config <path>`(10.0.1章)、`--verbose`(DEBUGログ)、`--quiet`(10.2章。進捗の1行表示を抑制)、`--version`、`--help`。

**出力形式の一般原則【Rev.5で追加】**: *読み取り専用の全コマンド*(表に◆で示す)は`--format table|json`を持つ(既定`table`)。操作系コマンド(scan, drives register, maintenance confirm-delete/gc-thumbnails, backup run, index migrate, **config relocate-ssd【Rev.7】**)は結果が成否(終了コード)に尽きるため対象外。JSON出力の具体的なスキーマは10.3章で定義する。この原則はGUIラッパー(ImageDB_GUI_Design.md)が標準出力のテキストをパースせずに結果を描画できるようにするため追加した。

| コマンド | 主な引数 | 終了コード |
|---|---|---|
| drives register | --path(ドライブのルート、または任意のフォルダ**【Rev.13】**), --label | 0=成功, 2=パス不正 |
| drives list ◆ | --format table\|json | 0 |
| **drives rename【Rev.13で追加】** | --drive-id, --label(新しい表示名) | 0=成功, 2=drive_id未登録またはラベル重複 |
| **drives delete【Rev.13で追加】** | --drive-id, --yes(無指定ならdry-runで対象件数のみ表示), --format table\|json(dry-run・実行結果の件数表示用) | 0=成功(dry-run含む), 2=drive_id未登録, **6=--yes指定時のみ、他の書込み操作が実行中** |
| scan --drive &lt;label&gt; または --drive-id &lt;id&gt;**【Rev.13】** | --full(明示フルスキャン), --quiet(進捗1行表示を抑制) | 0=成功, 3=一部スキップあり, 4=ドライブ/フォルダ未接続, 5=GPU利用不可【Rev.4】, **6=他の書込み操作が実行中【Rev.6】** |
| search text/image/similar/dup/meta ◆ | --top-k, --after, --camera, --phash-threshold, --format table\|json | 0, 1, **5=GPU利用不可(text/image/similarのみ。dup/metaはCLIP不使用のため対象外)【Rev.4】** |
| export --query-id --out | (検索結果のHTML出力。**生成されたHTMLをブラウザで開く行為自体は人間が行うものであり、CLI一貫性の対象外とする**【Rev.3で明記】) | 0, 1 |
| maintenance check-consistency ◆ | --format table\|json | 0=問題なし, 3=問題検出(ログ参照) |
| maintenance review-missing ◆ | --retention-days(既定はlifecycle.missing_retention_days), --format table\|json。**読み取り専用**、何も変更しない | 0 |
| maintenance confirm-delete | --file-id(複数指定可) または --all-reviewed のいずれか必須、--yes(無指定ならdry-runで対象一覧のみ表示) | 0=成功(dry-run含む), 1=対象なし, 2=引数不正(--file-id/--all-reviewedどちらも未指定), **6=--yes指定時のみ、他の書込み操作が実行中【Rev.6】** |
| maintenance gc-thumbnails | (孤立サムネイルの削除) | 0 |
| backup run【Rev.8でtmp+os.replace方式に変更】 | --dest(既定はconfig.yamlのbackup.dest), --tier 1\|2\|all(既定1) | 0=成功, 1=コピー失敗, 2=引数不正(--dest未解決) |
| index status ◆ / migrate --to | --format table\|json(statusのみ。migrateは操作系のため対象外)。13章のインデックス移行 | 0, 1, **migrateのみ6=他の書込み操作が実行中【Rev.6】** |
| status ◆ | --format table\|json。**実行中のscan_sessionがあれば進捗も表示する**【Rev.4、10.2章】 | 0 |
| **config validate【Rev.5で追加】** ◆ | --config(省略時は10.0.1章の探索順序)、--format table\|json | **0=有効, 2=ConfigError(詳細をメッセージ表示)** |
| **config relocate-ssd --dest &lt;path&gt;【Rev.7で追加】** | --dest(移行先フォルダ) | 0=成功(切替完了), 1=コピー失敗または整合性検証失敗【RelocationError、destはそのまま残り移行元は無傷】, 2=移行先が不正(空でない/空き容量不足)【RelocationError】, 3=利用者が中断(二段階Ctrl+Cガード、移行元は無傷・次回は最初から), **6=他の書込み操作が実行中【Rev.6】** |

> **[Rev.6 追加]** 終了コード6(`AlreadyRunningError`、8.7章のops/lock.py)は、`scan`/`index migrate`/`maintenance confirm-delete --yes`/`config relocate-ssd`が同一`ssd_root`に対して多重起動された場合に、処理を一切開始せず即座に返す。`backup run`・`maintenance gc-thumbnails`/`check-consistency`/`review-missing`・`drives register`/`list`はこの対象外であり、`scan`実行中に実行しても従来通りブロックされない(8.7章・12.2章)。**【Rev.13追加】** `drives delete --yes`もこのロックを取る(faissインデックスへの一括書込みを他操作と同時に行わないため)。`drives rename`・`drives delete`のdry-run(--yes無し)はDB書込みを一切行わないためロック対象外。
>
> **[Rev.7 追加]** `config relocate-ssd`の終了コード1〜3はいずれも「移行元データは無傷」という点で共通する。1と2はコピー自体が始まらない、または始まってもconfig.yamlを切り替える前に止まるケース、3は利用者自身が明示的に(二段階Ctrl+Cガードを経て)中断したケースである。中断・失敗後にdestへ残った不完全なコピーは、同じ`--dest`で再実行すれば自動的に消去されて最初からやり直される(8.7章のops/relocate.py)。

### 10.2 進捗表示【Rev.4で追加、Rev.10で分母(files_total)を追加、Rev.12で計測を非同期化】

`scan`など長時間かかるコマンドの進捗は、人間向けと機械向けで異なる手段を使い分ける(新しい仕組みは増やさず、既存のscan_sessionsテーブルを正データとする)。

**[Rev.10 追加]** `scan`は対象ファイル数を数え、`scan_sessions.files_total`へ記録する(数え終わるまでは`files_total`がNULLのまま)。これにより`files_seen / files_total`で進捗率(%)を計算できるようになる。

**[Rev.12 変更]** この計測(`walk_drive`での再走査)は、スキャン本体の処理をブロックしないよう別スレッド(`imgdb/scan/walker.py`の`count_files_background()`)で行い、スキャン本体の処理と並行して進める。計測スレッドは数え終わるまでの間、約1秒ごとに`files_total`を更新する。このため、スキャン開始直後は`files_total`が無い状態から始まり、計測が進むにつれて`files_total`が増えていく過程で、進捗率(%)が一時的に下がって見えることがある(計測が追いつくほど`files_seen`に対する実際の分母に近づいていく)。計測より処理の開始を優先するトレードオフとして受け入れる。

- **人間向け**: 標準エラー出力に、2秒ごとに1行の進捗を`[scan] <処理済み>/<対象総数> (<進捗率>%)`の形式で表示する(計測が終わるまでは`対象ファイル数を計測しています...`を表示)。
  TTY(対話ターミナル)接続時は同じ行を上書き表示(`\r`)する。`--quiet`で完全に抑制できる。
- **機械向け(GUIラッパー等)**: 新しい進捗ファイルやAPIは用意しない。Writerが書込みの都度コミットする`scan_sessions`テーブル(metadata.db、WALモード)を直接ポーリングすればよい。SQLiteのWALモードは実行中の書込みと並行した読み取りを許容するため、別プロセスから安全に参照できる。`imgdb status`は、実行中のsession(`status='running'`)があればこのテーブルから同じ情報を整形して表示するだけの薄いラッパーである。GUIラッパー設計書(4.3章)のバーグラフは、この`files_total`を分母にして幅を描画する。

> **[Rev.7 追加]** `config relocate-ssd`だけは例外的に、移行先(`dest`)側に`.imgdb_relocating_progress.json`という進捗ファイルを直接書き出す(8.7章のops/relocate.py)。理由: この処理はmetadata.dbそのものをコピー対象としており、進捗を記録する先として移行元のscan_sessionsテーブル(コピー元として凍結したい)も移行先のmetadata.db(コピー中で未確定)も使えないため。GUIはこのJSONファイルを直接読み取ることで、他コマンドと同じ「標準出力をパースしない」という方針を保ったまま進捗を表示できる。

### 10.3 JSON出力スキーマ【Rev.5で追加】

10.1章の◆印コマンドが`--format json`を指定された場合に標準出力へ出すJSONの形式を定義する。GUIラッパー(ImageDB_GUI_Design.md)はこれを直接パースする。いずれもトップレベルは1個のJSONオブジェクトで、エラー時は代わりに`{"error": {"type": "ConfigError", "message": "..."}}`を出力し、終了コードで成否を示す(標準出力のJSON構造自体で成否判定をさせない)。

**【Rev.14追加】** `--format json`は`print(json.dumps(obj, ensure_ascii=False))`でファイルパス等の実データをUnicodeのまま書き出すため、`imgdb`本体(`cli.py`main()冒頭)・呼び出し側(GUIラッパーの`subprocess.run`/`subprocess.Popen`)の両方で文字コードをUTF-8に明示する必要がある(Context章参照)。これを怠ると、標準出力が実コンソールではなくパイプ/キャプチャに繋がれた場合(GUIラッパー経由は常にこれに該当)、ファイル名にOSのANSIコードページで表現できない文字が含まれるだけで出力全体が書き出せなくなる。

```python
# search text/image/similar/dup/meta --format json
{
    "query": {"type": "text", "value": "海辺で遊ぶ子供", "top_k": 30},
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
{"drives": [{"drive_id": 1, "label": "HDD-01", "volume_guid": "{...}",
             "last_seen_at": "2026-01-05T09:00:00", "capacity_bytes": 2000398934016}]}

# status --format json
{"drives_count": 1, "files_count": 1600000,
 "index": {"type": "flat", "vector_count": 1600000},
 "last_scan": {"drive_label": "HDD-01", "finished_at": "...", "status": "completed"},
 "running_session": null}   # 実行中scanがあればscan_sessions相当のオブジェクト

# index status --format json
{"index_type": "flat", "vector_count": 1600000, "dim": 512,
 "thresholds": {"flat_max_vectors": 1000000, "hnsw_max_vectors": 5000000}}

# maintenance check-consistency --format json
{"orphaned_thumbnails": ["blake3:...", "..."], "orphaned_metadata": [12345, 67890]}

# maintenance review-missing --format json
{"files": [{"file_id": 999, "rel_path": "...", "drive_label": "HDD-01",
            "missing_since": "2025-10-01T00:00:00"}]}

# config validate --format json
{"valid": true}
# 無効な場合(終了コード2、標準出力は以下。標準エラーには詳細ログも出す)
{"valid": false, "error": "vector_index.thresholds.flat_max_vectors must be < hnsw_max_vectors"}
```

## 11. 設定ファイルスキーマ・検証ルール

- paths.ssd_root: 存在するディレクトリであること。無ければ初回起動時に作成を促す
- model.clip.name / pretrained: open_clip.list_pretrained() に含まれる組み合わせであること(起動時に検証、該当なければConfigError)
- model.clip.device は `"cuda"` または `"cpu"` のいずれかであること(それ以外はConfigError。実際のGPU利用可否チェックはload_config()では行わず、load_clip_model()が呼ばれた時点で判定する遅延チェック方式とする。**[Rev.4 追加]**9章参照)
- vector_index.thresholds.flat_max_vectors < hnsw_max_vectors であること
- vector_index.migrate_chunk_size は正の整数であること(既定100,000。**[Rev.2 追加]**)
- pipeline.queue_sizes の各値は正の整数であること
- lifecycle.missing_retention_days は正の整数であること(既定90。**[Rev.2 追加]**)
- drives[].volume_guid は `{xxxxxxxx-xxxx-...}` 形式の正規表現で検証
- backup.dest はCLIの`--dest`未指定時のみ参照する既定値。指定されている場合はssd_rootと異なるドライブ(volume_guidが一致しない)であることを警告レベルで確認する(同一ドライブへのバックアップはSSD故障対策として無意味なため。**[Rev.3 追加]**)

> load_config()内でこれらをpydantic相当のバリデータ(詳細設計では型のみ規定、実装時にpydantic導入かdataclass+手動検証かを選択)で検証し、違反時はConfigErrorとして起動を中止する(サイレントに不正な設定で動かさない)。
>
> **[Rev.5 追加]** `imgdb config validate`(10.1章)は、スキャン等を実行せずこの検証だけを行う薄いコマンドである。cli.py内で`load_config()`を呼び、例外を捕捉してConfigErrorなら終了コード2、成功なら0を返すだけで、config.py自体に新しい関数は不要。

## 12. テスト計画

### 12.1 単体テスト(モジュール単位)

- scan.diff.classify / handle_diff: UNCHANGED/NEW/TOUCHED/MODIFIEDの境界値、**および既存行がmissingだった場合にhandle_diffがactiveへ復帰させ、missing_sinceがNULLになること(Rev.2追加)**
- db.metadata: insert_file + find_by_content_hash による重複検出(5章のロジック)
- db.metadata.sweep_missing: 検出漏れファイルがmissingへ遷移し、missing_sinceが記録されること
- db.metadata.promote_canonical: canonical委譲後、旧canonicalの重複行全てのcanonical_file_idが新canonicalを指すこと(**Rev.2追加**)
- thumbnails.db: 同一content_hashに対する`INSERT OR IGNORE`が冪等であること(再試行シナリオ、**Rev.2追加**)
- files_fts: files へのINSERT/UPDATE/DELETE後、トリガー経由でfiles_ftsの検索結果が整合すること(**Rev.2追加**)
- vectorindex.iter_reconstruct: チャンク単位で全件を漏れなく重複なく返すこと、かつ1チャンクの配列サイズがbatch_sizeを超えないこと(**Rev.2追加、ピークメモリ境界の確認**)
- vectorindex.migrate: 小規模(1000件程度)データでFlat→HNSW→IVF-PQの移行後、全件のサンプルクエリ結果が移行前後で一致すること
- ops.volume.get_volume_guid / list_mounted_drives: 実在するドライブレターに対しては`\\?\Volume{GUID}\`形式の文字列を返し、存在しないレターにはNoneを返すこと(**Rev.3追加**。実機検証結果: 非管理者ユーザーでC:ドライブに対して成功)
- ops.maintenance.confirm_delete: execute=False(既定)の場合、対象を列挙するだけでdb/thumb_db/indexのいずれも変更されないこと(**Rev.3追加、dry-runが既定であることの保証**)
- ops.backup.run_backup: Tier1実行後、dest側のmetadata.dbが元のmetadata.dbと同一内容であること(VACUUM INTO結果の検証)。スキャン実行中(ファイルロック中)でもバックアップが失敗しないこと(**Rev.3追加**)
- ops.backup.run_backup: 同じdestに対して正常終了後に**2回目のbackup runを実行しても成功すること**(1回目の出力を上書きできること)。destに`.tmp`ファイルを事前に作っておいた(前回の中断を模した)状態で実行しても、それを消してから成功すること(**Rev.8追加、VACUUM INTOの「出力先が存在するとエラー」仕様への対策確認**)
- config.resolve_config_path: `--config`指定時はそれを最優先、未指定時は`IMGDB_CONFIG`、さらに未指定時はカレントディレクトリの`.\config.yaml`の順で解決されること。いずれも無ければConfigErrorになること(**Rev.4追加**)
- config.load_clip_model: device="cuda"でtorch.cuda.is_available()をFalseにモックした場合にGpuNotAvailableErrorが発生すること。device="cpu"の場合は同条件でも例外にならず警告ログのみで続行すること(**Rev.4追加**)
- 進捗表示のレート制限: 200件未満の更新間隔、または2秒未満の時間間隔では進捗行が出力されないこと(過剰な出力の防止。**Rev.4追加**)
- 10.1章で◆印が付いた全コマンドについて、`--format json`出力が10.3章のスキーマに合致すること(キーの網羅性・型)。`--format`未指定時は従来のtable形式のままであること(**Rev.5追加**)
- `imgdb config validate`: 正常なconfig.yamlでは終了コード0・`{"valid": true}`、不正な値(例: flat_max_vectors >= hnsw_max_vectors)では終了コード2・エラー内容を含むJSONを返すこと。この検証だけではSSD上のDB・インデックスに一切書込みが発生しないこと(**Rev.5追加**)
- ops.lock.acquire_exclusive_lock: 同一ssd_rootに対し2回目の取得を試みると(別プロセスを模して)待たずに`AlreadyRunningError`が発生すること。1回目のロックを明示的に解放(またはそのプロセスを終了)した後は2回目の取得が成功すること(**Rev.6追加**)
- ops.relocate.relocate_ssd_root: destが空でなく、かつ`.imgdb_relocating`/`.imgdb_relocated_ok`マーカー以外のファイルを含む場合に`RelocationError`が発生し、移行元・destのいずれも変更されないこと。dest側の空き容量を移行元合計サイズより小さくモックした場合も同様に`RelocationError`になること(**Rev.7追加**)
- ops.relocate.relocate_ssd_root: コピー完了後、dest側で`PRAGMA integrity_check`またはvector_count不一致をモックして失敗させると`RelocationError`(終了コード1)になり、config.yamlが書き換わらないこと(**Rev.7追加**)
- config.write_config: 書き出し中に例外を注入しても、tmp側のみが不完全になり既存のconfig.yaml自体は変化しないこと(os.replaceのアトミック性、**Rev.7追加**)

### 12.2 結合テスト

- 合成画像10〜100枚でのフルスキャン→サムネ/embedding生成→検索の一連動作
- 処理中断(プロセスkill)→再起動→増分スキャンでの再開性確認(基本設計8.3章の再開性保証)
- 重複ファイル(同一content_hashを異なるパスに配置)でのスキップ動作確認
- **canonical行をdeletedにする際、他にactiveな重複行が残っている場合に資産(サムネ/embedding)が失われないこと(Rev.2追加、Critical-2の再発防止確認)**
- metadata.db/thumbnails.dbの一方を欠損させた状態でのmaintenance check-consistency動作確認
- **`imgdb maintenance review-missing`→`confirm-delete`(--yesなし)→`confirm-delete --yes`の順に実行し、dry-run時に何も変わらないこと、--yes実行後にのみdeletedへ遷移することを確認(Rev.3追加)**
- **`imgdb backup run --tier all`実行後、別プロセスで同時にscanを実行してもエラーにならないこと(VACUUM INTOの非排他性の確認、Rev.3追加)**
- **合成データで`imgdb backup run --dest <path> --tier all`を2回連続で実行し、2回とも終了コード0で成功すること(Rev.8追加、再実行時に「出力先が既に存在する」で失敗しないことの確認)**
- **`imgdb backup run`実行中のプロセスを`taskkill /F`で終了させ、同じ`--dest`で再実行すると、残っていた`.tmp`ファイルが自動的に消去されたうえで最初からやり直され正常完了すること。直前に存在した前回分の正常なバックアップファイルは、置き換えが完了するまで変更されないこと(Rev.8追加)**
- **GPU無し(またはCUDA無効)の環境で`device: "cuda"`のままscan/search text/image/similarを実行し、終了コード5でGpuNotAvailableErrorのメッセージが表示されること。同環境で`device: "cpu"`に変更すると(低速ながら)正常終了すること(Rev.4追加)**
- **scan実行中に別プロセスから`imgdb status`を実行し、scan_sessionsの進捗(files_seen等)が読み取れること(機械向け進捗ポーリングの確認、Rev.4追加)**
- **`imgdb scan`実行中に別プロセスで同じドライブ(または別ドライブ)に対し`imgdb scan`/`imgdb index migrate`/`imgdb maintenance confirm-delete --yes`を実行すると、即座に終了コード6で終了し、1つ目のscanのfaissインデックス・vectors.walに一切影響しないこと(Rev.6追加、多重起動防止の確認)**
- **`imgdb scan`実行中のプロセスを`taskkill /F`(Ctrl+Cではない強制終了)で終了させた直後に、同じssd_rootへ`imgdb scan`を再実行すると、ロック競合にならず(OSがロックを既に解放済み)正常に増分スキャンとして再開できること(Rev.6追加、強制終了時にロックが残留しないことの確認)**
- 上記と対照して、**`imgdb backup run --tier all`実行中に別プロセスで`imgdb scan`を実行しても従来通りブロックされないこと(Rev.3のテストがRev.6のロック追加後も変わらないことの再確認)**
- **合成データで`imgdb config relocate-ssd --dest <空フォルダ>`を実行し、コピー完了後にdestを新しい`--config`で指定した`imgdb status`が移行前と同じ件数を返すこと。移行元フォルダは変更されず残っていること(Rev.7追加)**
- **`imgdb config relocate-ssd`実行中のプロセスを`taskkill /F`で終了させ、同じ`--dest`で再実行すると、残っていた不完全なコピーが自動的に消去されたうえで最初からやり直され、最終的に正常完了すること。移行元は終始無傷であること(Rev.7追加)**
- **`imgdb config relocate-ssd`実行中に`Ctrl+C`を1回だけ送っても処理が継続すること、短時間内に2回目を送ると終了コード3で安全に中断し、destの不完全なコピーが残らないこと(Rev.7追加、二段階ガードの確認)**
- **`imgdb config relocate-ssd`実行中に別プロセスから同じssd_rootへ`imgdb scan`を実行すると終了コード6で即座に失敗すること。逆に`imgdb scan`実行中に`imgdb config relocate-ssd`を実行しても同様に終了コード6になること(Rev.7追加、ロック対象への追加確認)**

### 12.3 受け入れテスト(基本設計15章の運用化)

- 現状データ(約160万枚)に対しPhase1実装でフルスキャンを実行
- 利用者が選んだ20〜30組の類似画像ペアに対しimgdb search similarを実行し、相手画像が上位20件以内に入るかを記録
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
- ① config.py(resolve_config_path/load_clip_model含む【Rev.4】) + db/schema.sql(トリガー含む) + db/metadata.py + ops/volume.py(基盤。db/metadata.resolve_drive_rootがops/volume.list_mounted_drivesに依存するため同時に実装する)
- ② scan/walker.py + diff.py(handle_diff含む。①に依存。この時点でCLIのscan --dry-run相当が動く)
- ③ pipeline/reader.py + features.py(CLIPなしでサムネ/phash/exifまで動作確認)
- ④ vectorindex/flat_backend.py + pipeline/embedding.py(軽量EmbeddedItem、config.load_clip_model経由でGPUチェック【Rev.4】) + writer.py(①②③の書込み順序込み+scan_sessions進捗カウンタ更新【Rev.4】でGPU推論を統合)
- ⑤ ops/maintenance.py + ops/backup.py + ops/lock.py + ops/relocate.py(④で揃ったdb/thumb_db/vectorindexを対象に実装。ops/lock.py【Rev.6追加】・ops/relocate.py【Rev.7追加】はcli.pyのscan/index migrate/maintenance confirm-delete/config relocate-ssdハンドラから呼ばれる前提のため、CLIサブコマンドとしての結線は⑥でまとめて行う。ops/relocate.pyはconfig.write_config()【Rev.7追加】にも依存するため①のconfig.pyと合わせて実装する)
- ⑥ search/*.py(クエリ正規化込み、SearchResult/--format json出力含む【Rev.5】)+ cli.py(search/export/maintenance/backup/index/status/config validate/config relocate-ssdの全サブコマンドをここで結線、◆印コマンドの--format table|jsonを共通処理として実装【Rev.5】。scan/index migrate/maintenance confirm-delete --yes/config relocate-ssdのハンドラはops/lock.acquire_exclusive_lock()で処理本体を囲む【Rev.6・Rev.7】)
- ⑦ 結合テスト(12.2章)→ 受け入れテスト(12.3章)実施

## 14. 次のステップ

本詳細設計書(Rev.15)の内容に基づき、Phase1の実装(上記①〜⑥)は完了している。残るは⑦結合テスト・受け入れテスト(実データでの試運転)。
