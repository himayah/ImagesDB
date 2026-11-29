// imgdb-gui フロントエンド(素のJS、ビルド工程なし。GUIラッパー設計書4章)

const api = {
  async get(url) {
    const r = await fetch(url);
    if (!r.ok) throw await r.json().catch(() => ({ detail: r.statusText }));
    return r.json();
  },
  async post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    if (!r.ok) throw await r.json().catch(() => ({ detail: r.statusText }));
    return r.json();
  },
};

function toast(msg, kind = "") {
  const area = document.getElementById("toast-area");
  const el = document.createElement("div");
  el.className = "toast" + (kind ? " " + kind : "");
  el.textContent = msg;
  area.appendChild(el);
  setTimeout(() => el.remove(), 6000);
}

function escapeAttr(s) {
  return String(s).replace(/&/g, "&amp;").replace(/"/g, "&quot;");
}

// ファイル名・ドライブ名等、利用者のファイルシステムに由来する値をinnerHTMLの
// テキスト内容として埋め込む前に使う(HTMLタグとして解釈されないようにする)。
function escapeHtml(s) {
  return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;");
}

// inputDefaultを指定すると入力欄付きモーダルになり、onConfirmにその入力値が渡される
// (表示名変更など、確認だけでなく値の入力も求める操作で使う)。
function showModal(message, { confirmLabel = "OK", cancelLabel = "キャンセル", onConfirm, confirmOnly = false,
                                inputDefault = null } = {}) {
  const area = document.getElementById("modal-area");
  const inputHtml = inputDefault !== null
    ? `<div style="margin-top:8px"><input id="modal-input" style="width:100%" value="${escapeAttr(inputDefault)}"></div>`
    : "";
  area.innerHTML = `
    <div class="modal-overlay">
      <div class="modal-box">
        <div>${message}</div>
        ${inputHtml}
        <div class="actions">
          ${confirmOnly ? "" : `<button class="btn secondary" id="modal-cancel">${cancelLabel}</button>`}
          <button class="btn" id="modal-confirm">${confirmLabel}</button>
        </div>
      </div>
    </div>`;
  const close = () => { area.innerHTML = ""; };
  document.getElementById("modal-confirm").onclick = () => {
    const inputEl = document.getElementById("modal-input");
    const value = inputEl ? inputEl.value : undefined;
    close();
    if (onConfirm) onConfirm(value);
  };
  const cancelBtn = document.getElementById("modal-cancel");
  if (cancelBtn) cancelBtn.onclick = close;
}

async function pickFolder(inputEl) {
  if (window.pywebview && window.pywebview.api) {
    const path = await window.pywebview.api.pick_folder();
    if (path) inputEl.value = path;
  } else {
    const path = prompt("フォルダのパスを入力してください");
    if (path) inputEl.value = path;
  }
}

// 終了コード -> 表示(GUIラッパー設計書8章)
function describeExitCode(rc) {
  const table = {
    0: { kind: "", msg: "完了しました" },
    1: { kind: "error", msg: "エラーが発生しました(ログを確認してください)" },
    2: { kind: "error", msg: "設定または引数が不正です" },
    3: { kind: "warn", msg: "一部スキップ、または問題が検出されました" },
    4: { kind: "error", msg: "ドライブが見つかりません。接続を確認してください" },
    5: { kind: "error", msg: "GPUが利用できません" },
    6: { kind: "warn", msg: "既に他の操作が実行中です。しばらく待って再試行してください" },
  };
  return table[rc] || { kind: "error", msg: `終了コード ${rc}` };
}

function fmtBytes(n) {
  if (n == null) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + " " + units[i];
}

// --- ルーター ---

const views = {};
let currentView = "dashboard";
// 画面を切り替えると前の画面のポーリング(setInterval)は用済みになる。止め忘れると、
// 切り替え後も古いタイマーがバックグラウンドで動き続け、たまたま同じidの要素が新しい
// 画面にもあると、そこへ古いジョブの進捗を書き込んでしまう(表示と実際のボタン状態が
// 食い違う原因になる)ため、画面を切り替えるたびに必ず止める。
let activePoller = null;

async function render(view) {
  if (activePoller) { clearInterval(activePoller); activePoller = null; }
  currentView = view;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  const content = document.getElementById("content");
  content.innerHTML = "<p class='muted'>読み込み中...</p>";
  try {
    await views[view](content);
  } catch (e) {
    content.innerHTML = `<div class="card error-box">読み込みに失敗しました: ${e.detail || e}</div>`;
  }
}

document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
  btn.onclick = () => render(btn.dataset.view);
});

// --- 終了(サイドバーの「終了」ボタン・ウィンドウ右上のXで共通、GUIラッパー設計書7章) ---

async function requestExit() {
  let running = false;
  try {
    const r = await api.get("/api/jobs/running");
    running = r.running;
  } catch (e) { /* サーバー応答不可時はそのまま終了させる */ }

  if (!running) {
    if (window.pywebview && window.pywebview.api) window.pywebview.api.confirm_and_exit();
    return;
  }
  showModal("スキャンやデータの移行などが実行中です。終了すると中断されます。続行しますか?", {
    confirmLabel: "終了する",
    onConfirm: () => {
      if (window.pywebview && window.pywebview.api) window.pywebview.api.confirm_and_exit();
    },
  });
}

document.getElementById("exit-btn").onclick = requestExit;
// ウィンドウ右上のX(app.pyのon_closing)から呼ばれる。ネイティブの閉じる処理を一旦止めて
// ここで同じ確認ダイアログを出す。
window.confirmExitFromNative = requestExit;

// --- ダッシュボード ---

views.dashboard = async (el) => {
  const boot = await api.get("/api/bootstrap");
  if (!boot.has_config) {
    el.innerHTML = `<div class="card">
      <h1>設定が未完了です</h1>
      <p>${boot.config_error || "config.yamlが見つかりません"}</p>
      <button class="btn" id="go-settings">設定画面へ</button>
    </div>`;
    document.getElementById("go-settings").onclick = () => render("settings");
    return;
  }
  const status = await api.get("/api/status");
  el.innerHTML = `
    <h1>ダッシュボード</h1>
    <div class="card card-grid">
      <div class="stat"><div class="num">${status.drives_count}</div><div class="label">登録ドライブ数</div></div>
      <div class="stat"><div class="num">${status.files_count}</div><div class="label">総ファイル数</div></div>
      <div class="stat"><div class="num">${status.index.type || "-"}</div><div class="label">インデックス種別</div></div>
      <div class="stat"><div class="num">${status.index.vector_count}</div><div class="label">ベクトル件数</div></div>
    </div>
    <div class="card" id="running-card" style="display:none">
      <h2>実行中のスキャン</h2>
      <div class="progress-bar"><div class="progress-bar-fill" style="width:0%"></div></div>
      <div class="muted" id="running-detail"></div>
    </div>`;
  if (status.running_session) {
    const card = document.getElementById("running-card");
    card.style.display = "";
    document.getElementById("running-detail").textContent =
      `${status.running_session.files_seen} 件処理済み`;
  }
};

// --- ドライブ管理 ---

views.drives = async (el) => {
  const data = await api.get("/api/drives");
  const drives = data.drives || [];
  const rows = drives.map((d) => `
    <tr>
      <td>${d.label}</td>
      <td>${d.subpath ? d.subpath : "(ドライブ全体)"}</td>
      <td>${d.last_seen_at || "-"}</td>
      <td>
        <button class="btn secondary drive-rename" data-id="${d.drive_id}" data-label="${escapeAttr(d.label)}">表示名を変更</button>
        <button class="btn danger drive-delete" data-id="${d.drive_id}" data-label="${escapeAttr(d.label)}">削除</button>
      </td>
    </tr>`
  ).join("");
  el.innerHTML = `
    <h1>ドライブ管理</h1>
    <div class="card">
      <table><thead><tr><th>ラベル</th><th>対象</th><th>最終確認</th><th>操作</th></tr></thead>
      <tbody>${rows || "<tr><td colspan=4 class='muted'>登録済みドライブ/フォルダがありません</td></tr>"}</tbody></table>
    </div>
    <div class="card">
      <h2>ドライブ/フォルダを追加</h2>
      <label>フォルダ(ドライブのルート、または任意のフォルダ。配下を再帰的にスキャン対象にする)</label>
      <div style="display:flex; gap:8px;">
        <input id="drive-path" style="flex:1" placeholder="D:\\ または D:\\Photos\\2024">
        <button class="btn secondary" id="pick-drive-path">選択</button>
      </div>
      <label>ラベル</label>
      <input id="drive-label" placeholder="HDD-01">
      <div style="margin-top:12px"><button class="btn" id="register-btn">登録する</button></div>
    </div>`;
  document.getElementById("pick-drive-path").onclick = () => pickFolder(document.getElementById("drive-path"));
  document.getElementById("register-btn").onclick = async () => {
    const path = document.getElementById("drive-path").value;
    const label = document.getElementById("drive-label").value;
    if (!path || !label) { toast("フォルダとラベルを入力してください", "warn"); return; }
    try {
      await api.post("/api/drives/register", { path, label });
      toast("登録しました");
      render("drives");
    } catch (e) {
      toast("登録に失敗しました: " + (e.detail || e), "error");
    }
  };

  document.querySelectorAll(".drive-rename").forEach((btn) => {
    btn.onclick = () => {
      const driveId = Number(btn.dataset.id);
      showModal(`新しい表示名を入力してください(「${btn.dataset.label}」)`, {
        confirmLabel: "変更する",
        inputDefault: btn.dataset.label,
        onConfirm: async (newLabel) => {
          if (!newLabel || newLabel === btn.dataset.label) return;
          try {
            await api.post("/api/drives/rename", { drive_id: driveId, label: newLabel });
            toast("表示名を変更しました");
            render("drives");
          } catch (e) {
            toast("変更に失敗しました: " + (e.detail || e), "error");
          }
        },
      });
    };
  });

  document.querySelectorAll(".drive-delete").forEach((btn) => {
    btn.onclick = async () => {
      const driveId = Number(btn.dataset.id);
      let fileCount = "?";
      try {
        const preview = await api.get(`/api/drives/${driveId}/delete-preview`);
        fileCount = preview.file_count;
      } catch (e) { /* 件数取得に失敗しても確認自体は出す */ }
      showModal(
        `「${btn.dataset.label}」を削除します。これまでスキャンしたデータ(${fileCount}件のファイル分の` +
        `メタデータ・サムネイル・類似検索用データ)がDBから削除されます(元画像のファイルそのものは` +
        `削除されません)。元に戻せません。削除しますか?`,
        {
          confirmLabel: "削除する",
          onConfirm: async () => {
            try {
              await api.post("/api/drives/delete", { drive_id: driveId });
              toast("削除しました");
              render("drives");
            } catch (e) {
              toast("削除に失敗しました: " + (e.detail || e), "error");
            }
          },
        }
      );
    };
  });
};

// --- スキャン ---

views.scan = async (el) => {
  const drivesData = await api.get("/api/drives");
  const options = (drivesData.drives || [])
    .map((d) => `<option value="${d.drive_id}">${d.label}${d.subpath ? ` (${d.subpath})` : ""}</option>`)
    .join("");
  el.innerHTML = `
    <h1>スキャン</h1>
    <div class="card">
      <label>ドライブ</label>
      <select id="scan-drive">${options || "<option disabled>ドライブ未登録</option>"}</select>
      <label><input type="checkbox" id="scan-full"> フルスキャン</label>
      <div style="margin-top:12px">
        <button class="btn" id="scan-start">スキャン開始</button>
        <button class="btn danger" id="scan-cancel" style="display:none">中断</button>
      </div>
      <div class="progress-bar" id="scan-progress-wrap" style="display:none"><div class="progress-bar-fill" id="scan-progress-fill" style="width:0%"></div></div>
      <div class="muted" id="scan-detail"></div>
    </div>`;

  let currentJobId = null;

  function startPolling() {
    document.getElementById("scan-start").disabled = true;
    document.getElementById("scan-cancel").style.display = "";
    document.getElementById("scan-progress-wrap").style.display = "";
    activePoller = setInterval(pollScan, 1500);
    pollScan();
  }

  document.getElementById("scan-start").onclick = async () => {
    const drive_id = Number(document.getElementById("scan-drive").value);
    const full = document.getElementById("scan-full").checked;
    if (!drive_id) { toast("ドライブを選択してください", "warn"); return; }
    try {
      const { job_id } = await api.post("/api/scan", { drive_id, full });
      currentJobId = job_id;
      startPolling();
    } catch (e) {
      toast("スキャン開始に失敗しました: " + (e.detail || e), "error");
    }
  };

  document.getElementById("scan-cancel").onclick = async () => {
    if (!currentJobId) return;
    try {
      await api.post(`/api/jobs/${currentJobId}/cancel`, {});
      toast("中断信号を送りました。安全に停止します(次回は差分から再開できます)");
    } catch (e) {
      toast("中断信号の送信に失敗しました: " + (e.detail || e), "error");
    }
  };

  async function pollScan() {
    if (!currentJobId) return;
    const data = await api.get(`/api/scan/${currentJobId}/progress`);
    const sess = data.session;
    if (sess) {
      if (sess.files_total) {
        // 進捗(開始・再開後に実際に処理した新規/更新件数)とスキップ(再開前に
        // 既にスキャン済みだったため確認だけで済んだ件数)を分けて表示する。
        // 両者の合計を対象総数で割った値を進捗率とする(中断・再開を繰り返した
        // 場合でも、総数の計測自体が壊れていない限り正しい値になる)。
        const progress = sess.files_added + sess.files_updated;
        const skipped = sess.files_skipped;
        const pct = Math.min(100, (100 * (progress + skipped)) / sess.files_total);
        document.getElementById("scan-progress-fill").style.width = pct.toFixed(1) + "%";
        document.getElementById("scan-detail").textContent =
          `進捗 ${progress}件 + スキップ(再開前にスキャン済み) ${skipped}件 `
          + `/ 対象総数 ${sess.files_total}件 (${pct.toFixed(1)}%)`;
      } else {
        document.getElementById("scan-detail").textContent = "対象ファイル数を計測しています...";
      }
    }
    if (!data.job.running) {
      clearInterval(activePoller);
      document.getElementById("scan-start").disabled = false;
      document.getElementById("scan-cancel").style.display = "none";
      document.getElementById("scan-progress-fill").style.width = "0%";
      const info = describeExitCode(data.job.returncode);
      toast(info.msg, info.kind);
      currentJobId = null;
    }
  }

  // 他の画面を見ている間にスキャンが終わっていなければ、ボタン等の状態を復元する
  // (ジョブそのものはサーバ側のサブプロセスとして動き続けているが、進行中かどうかを
  // 示すJS変数は画面を再描画するたびにリセットされてしまうため)。
  const cur = await api.get("/api/scan/current").catch(() => ({ job_id: null }));
  if (cur.job_id) {
    currentJobId = cur.job_id;
    startPolling();
  }
};

// --- 検索 ---

views.search = async (el) => {
  el.innerHTML = `
    <h1>検索</h1>
    <div class="tabs">
      <div class="tab active" data-t="text">テキスト</div>
      <div class="tab" data-t="image">画像</div>
      <div class="tab" data-t="similar">類似</div>
      <div class="tab" data-t="dup">重複</div>
      <div class="tab" data-t="meta">メタデータ</div>
    </div>
    <div class="card" id="search-form"></div>
    <div style="display:flex; gap:16px; align-items:flex-start;">
      <div style="flex:1">
        <div class="grid" id="search-results"></div>
        <div id="load-more-wrap" style="text-align:center; margin-top:16px;"></div>
      </div>
      <div class="card" id="search-detail" style="width:320px; display:none; flex-shrink:0; position:sticky; top:0; max-height:calc(100vh - 48px); overflow-y:auto;"></div>
    </div>`;

  const PAGE_SIZE = 30;
  let currentTopK = PAGE_SIZE;
  let type = "text";
  let selectedFileId = null;
  const formEl = document.getElementById("search-form");

  function renderForm() {
    if (type === "text") {
      formEl.innerHTML = `<input id="q" placeholder="検索したい内容(例: children playing on the beach)" style="width:60%"><button class="btn" id="go">検索</button>
        <p class="muted">検索キーワードは英語を原則とします(日本語では期待通りの結果が得られないことがあります)。</p>`;
    } else if (type === "image") {
      formEl.innerHTML = `<input id="q" placeholder="画像ファイルのパス"><button class="btn" id="go">検索</button>`;
    } else if (type === "similar") {
      formEl.innerHTML = `<input id="q" placeholder="file_id" type="number"><button class="btn" id="go">検索</button>`;
    } else if (type === "dup") {
      formEl.innerHTML = `<input id="q" placeholder="pHash距離の閾値" type="number" value="6"><button class="btn" id="go">検索</button>`;
    } else {
      formEl.innerHTML = `<button class="btn" id="go">一覧を表示</button>`;
    }
    document.getElementById("go").onclick = () => {
      currentTopK = PAGE_SIZE; // タブ切替・新しい条件での検索は常に1ページ目から
      doSearch();
    };
  }

  function closeDetail() {
    selectedFileId = null;
    const panel = document.getElementById("search-detail");
    panel.style.display = "none";
    panel.innerHTML = "";
    document.querySelectorAll(".thumb-cell.selected").forEach((c) => c.classList.remove("selected"));
  }

  async function openDetail(cell, fileId) {
    document.querySelectorAll(".thumb-cell.selected").forEach((c) => c.classList.remove("selected"));
    cell.classList.add("selected");
    selectedFileId = fileId; // 応答が遅れて届いた古いリクエストの結果を無視するための目印
    const panel = document.getElementById("search-detail");
    panel.style.display = "";
    panel.innerHTML = "<p class='muted'>読み込み中...</p>";
    try {
      const d = await api.get(`/api/files/${fileId}/detail`);
      if (selectedFileId !== fileId) return; // その間に別のサムネイルが選択された
      const dupHtml = d.duplicates.length
        ? `<h3>重複しているファイル</h3><ul>${d.duplicates.map((x) =>
            `<li>${escapeHtml(x.rel_path)}<br><span class="muted">${escapeHtml(x.drive_label)}</span></li>`).join("")}</ul>`
        : "<p class='muted'>他に重複はありません</p>";
      panel.innerHTML = `
        <h2>ファイル情報</h2>
        <p>${escapeHtml(d.rel_path)}<br><span class="muted">${escapeHtml(d.drive_label)}</span></p>
        <table>
          <tr><td>撮影日時</td><td>${escapeHtml(d.exif_taken_at || "-")}</td></tr>
          <tr><td>カメラ</td><td>${escapeHtml(d.exif_camera || "-")}</td></tr>
          <tr><td>サイズ</td><td>${fmtBytes(d.size_bytes)}${d.width && d.height ? ` (${d.width}x${d.height})` : ""}</td></tr>
        </table>
        <div style="margin-top:12px; display:flex; gap:8px;">
          <button class="btn" id="open-full">フルサイズを開く</button>
          <button class="btn secondary" id="download-full">ダウンロード</button>
        </div>
        <div id="open-full-result" class="muted"></div>
        ${dupHtml}`;
      document.getElementById("open-full").onclick = async () => {
        try {
          await api.post(`/api/files/${fileId}/open`, {});
        } catch (e) {
          document.getElementById("open-full-result").textContent =
            "開けませんでした: " + (e.detail || e);
        }
      };
      document.getElementById("download-full").onclick = async () => {
        try {
          const r = await fetch(`/api/files/${fileId}/download`);
          if (!r.ok) {
            const body = await r.json().catch(() => ({}));
            throw new Error(body.detail || r.statusText);
          }
          const blob = await r.blob();
          const blobUrl = URL.createObjectURL(blob);
          const a = document.createElement("a");
          a.href = blobUrl;
          a.download = d.rel_path.split(/[\\/]/).pop();
          document.body.appendChild(a);
          a.click();
          a.remove();
          URL.revokeObjectURL(blobUrl);
        } catch (e) {
          document.getElementById("open-full-result").textContent =
            "ダウンロードできませんでした: " + (e.message || e.detail || e);
        }
      };
    } catch (e) {
      if (selectedFileId !== fileId) return;
      panel.innerHTML = `<p class="error-box">詳細の取得に失敗しました: ${escapeHtml(e.detail || e)}</p>`;
    }
  }

  async function doSearch(isLoadMore) {
    const resultsEl = document.getElementById("search-results");
    const moreEl = document.getElementById("load-more-wrap");
    if (isLoadMore) {
      moreEl.innerHTML = "<p class='muted'>読み込み中...</p>";
    } else {
      resultsEl.innerHTML = "<p class='muted'>検索中...</p>";
      moreEl.innerHTML = "";
      closeDetail();
    }
    const body = { type, top_k: currentTopK };
    const qEl = document.getElementById("q");
    if (type === "text" || type === "image") body.query = qEl.value;
    if (type === "similar") body.file_id = parseInt(qEl.value, 10);
    if (type === "dup") body.phash_threshold = parseInt(qEl.value, 10) || 6;
    try {
      const data = await api.post("/api/search", body);
      const results = data.results || [];
      resultsEl.innerHTML = results.map((r) => `
        <div class="thumb-cell" data-file-id="${r.file_id}">
          <img src="/api/thumbnail/${encodeURIComponent(r.content_hash)}" loading="lazy">
          <div class="score">${r.score != null ? r.score.toFixed(3) : ""}</div>
          <div class="meta">${r.rel_path}<br>${r.drive_label}${r.duplicate_count ? " (重複" + r.duplicate_count + ")" : ""}${r.exif_taken_at ? "<br>" + r.exif_taken_at.slice(0, 10) : ""}</div>
        </div>`).join("") || "<p class='muted'>結果がありません</p>";
      document.querySelectorAll(".thumb-cell").forEach((cell) => {
        cell.onclick = () => openDetail(cell, Number(cell.dataset.fileId));
      });
      // top_kちょうどの件数が返った場合、続きがある可能性がある(件数未満ならそこで
      // 尽きたということなので「次を読み込む」は出さない)。次を押すとtop_kを
      // ページ分増やして検索をやり直す(オフセット/カーソルは持たず、毎回
      // 全件を取り直して描画し直すだけなので、途中でデータが変化しても
      // 不整合な一覧にはならない)。
      moreEl.innerHTML = results.length >= currentTopK
        ? `<button class="btn secondary" id="load-more">次の${PAGE_SIZE}件を読み込む</button>`
        : "";
      const loadMoreBtn = document.getElementById("load-more");
      if (loadMoreBtn) {
        loadMoreBtn.onclick = () => {
          currentTopK += PAGE_SIZE;
          doSearch(true);
        };
      }
    } catch (e) {
      resultsEl.innerHTML = `<p class="error-box">検索に失敗しました: ${e.detail || e}</p>`;
      moreEl.innerHTML = "";
    }
  }

  document.querySelectorAll(".tab").forEach((t) => {
    t.onclick = () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      t.classList.add("active");
      type = t.dataset.t;
      renderForm();
    };
  });
  renderForm();
};

// --- メンテナンス ---

views.maintenance = async (el) => {
  el.innerHTML = `
    <h1>メンテナンス</h1>
    <div class="card">
      <h2>見つからないファイル(90日以上)</h2>
      <div id="missing-list" class="muted">読み込み中...</div>
      <div style="margin-top:8px">
        <button class="btn danger" id="delete-selected">選択項目を削除確定</button>
      </div>
    </div>
    <div class="card card-grid">
      <button class="btn secondary" id="check-consistency">整合性チェック実行</button>
      <button class="btn secondary" id="gc-thumbnails">孤立サムネイル削除</button>
    </div>
    <div id="maint-result"></div>`;

  const data = await api.get("/api/maintenance/review-missing");
  const files = data.files || [];
  document.getElementById("missing-list").innerHTML = files.length
    ? `<table><thead><tr><th></th><th>パス</th><th>見つからなくなった日時</th></tr></thead><tbody>${
        files.map((f) => `<tr><td><input type="checkbox" class="mf" value="${f.file_id}"></td><td>${f.rel_path}</td><td>${f.missing_since}</td></tr>`).join("")
      }</tbody></table>`
    : "<p class='muted'>該当するファイルはありません</p>";

  document.getElementById("delete-selected").onclick = () => {
    const ids = [...document.querySelectorAll(".mf:checked")].map((c) => parseInt(c.value, 10));
    if (!ids.length) { toast("対象を選択してください", "warn"); return; }
    showModal(`${ids.length}件を削除します。よろしいですか?`, {
      onConfirm: async () => {
        try {
          const r = await api.post("/api/maintenance/confirm-delete", { file_ids: ids, yes: true });
          const info = describeExitCode(r.returncode);
          toast(info.msg, info.kind);
          render("maintenance");
        } catch (e) { toast("削除に失敗しました: " + (e.detail || e), "error"); }
      },
    });
  };

  document.getElementById("check-consistency").onclick = async () => {
    const r = await api.post("/api/maintenance/check-consistency", {});
    document.getElementById("maint-result").innerHTML =
      `<div class="card">${r.has_issues ? "問題が見つかりました: " + JSON.stringify(r.result) : "問題はありません"}</div>`;
  };
  document.getElementById("gc-thumbnails").onclick = async () => {
    const r = await api.post("/api/maintenance/gc-thumbnails", {});
    toast(describeExitCode(r.returncode).msg);
  };
};

// --- バックアップ ---

views.backup = async (el) => {
  el.innerHTML = `
    <h1>バックアップ</h1>
    <div class="card">
      <label>宛先フォルダ</label>
      <div style="display:flex; gap:8px;">
        <input id="backup-dest" style="flex:1">
        <button class="btn secondary" id="pick-backup-dest">選択</button>
      </div>
      <label>Tier</label>
      <select id="backup-tier">
        <option value="1">1(必須: metadata+インデックス)</option>
        <option value="2">2(サムネイルDBも含む)</option>
        <option value="all">all</option>
      </select>
      <div style="margin-top:12px"><button class="btn" id="backup-run">バックアップ実行</button></div>
      <div class="muted" id="backup-detail"></div>
    </div>`;
  document.getElementById("pick-backup-dest").onclick = () => pickFolder(document.getElementById("backup-dest"));
  document.getElementById("backup-run").onclick = async () => {
    const dest = document.getElementById("backup-dest").value;
    const tier = document.getElementById("backup-tier").value;
    if (!dest) { toast("宛先フォルダを指定してください", "warn"); return; }
    try {
      const { job_id } = await api.post("/api/backup/run", { dest, tier });
      document.getElementById("backup-detail").textContent = "実行中...";
      activePoller = setInterval(async () => {
        const s = await api.get(`/api/jobs/${job_id}/status`);
        if (!s.running) {
          clearInterval(activePoller);
          const info = describeExitCode(s.returncode);
          document.getElementById("backup-detail").textContent = "";
          toast(info.msg, info.kind);
        }
      }, 1500);
    } catch (e) {
      toast("バックアップの開始に失敗しました: " + (e.detail || e), "error");
    }
  };
};

// --- 設定 + SSD移行ウィザード ---

views.settings = async (el) => {
  const boot = await api.get("/api/bootstrap");
  const cfgResp = await api.get("/api/config").catch(() => ({ exists: false, raw: {} }));
  const raw = cfgResp.raw || {};
  const ssdRoot = (raw.paths && raw.paths.ssd_root) || "";

  el.innerHTML = `
    <h1>設定</h1>
    ${!boot.has_config ? `<div class="card error-box">${boot.config_error || "設定が未完了です"}</div>` : ""}
    <div class="card">
      <label>DBの保存先フォルダ(本格運用では外付けSSDを推奨。試運転中はHDD内のフォルダ等でも構いません)</label>
      <div style="display:flex; gap:8px;">
        <input id="cfg-ssd-root" style="flex:1" value="${ssdRoot}">
        <button class="btn secondary" id="pick-ssd-root">選択</button>
        <button class="btn secondary" id="open-relocate">保存先を移行</button>
      </div>
      <div style="margin-top:16px"><button class="btn" id="cfg-save">保存して検証</button></div>
      <div id="cfg-result" class="muted"></div>
    </div>
    <div class="card" id="relocate-wizard" style="display:none"></div>`;

  document.getElementById("pick-ssd-root").onclick = () => pickFolder(document.getElementById("cfg-ssd-root"));

  document.getElementById("cfg-save").onclick = async () => {
    const newRaw = { ...raw };
    newRaw.paths = { ...(raw.paths || {}), ssd_root: document.getElementById("cfg-ssd-root").value };
    try {
      const r = await api.post("/api/config", { raw: newRaw });
      const box = document.getElementById("cfg-result");
      if (r.valid) {
        box.textContent = "設定は有効です";
        toast("設定を保存しました");
      } else {
        box.innerHTML = `<span class="error-box">${(r.detail && r.detail.error) || "設定が無効です"}</span>`;
      }
    } catch (e) {
      toast("保存に失敗しました: " + (e.detail || e), "error");
    }
  };

  document.getElementById("open-relocate").onclick = () => renderRelocateWizard();

  async function renderRelocateWizard() {
    const wiz = document.getElementById("relocate-wizard");
    wiz.style.display = "";
    let sizeInfo = { size_bytes: 0 };
    try { sizeInfo = await api.get("/api/config/ssd-size"); } catch (e) { /* ignore */ }
    wiz.innerHTML = `
      <h2>DB保存先の移行ウィザード</h2>
      <p>現在の保存先: <code>${sizeInfo.ssd_root || ssdRoot}</code>(データ量: ${fmtBytes(sizeInfo.size_bytes)})。試運転用のフォルダから本番用の外付けSSDへ移す場合などに使います。</p>
      <label>移行先フォルダ(空のフォルダを指定)</label>
      <div style="display:flex; gap:8px;">
        <input id="reloc-dest" style="flex:1">
        <button class="btn secondary" id="pick-reloc-dest">選択</button>
      </div>
      <div id="reloc-space-warning" class="error-box"></div>
      <div style="margin-top:12px">
        <button class="btn" id="reloc-start">移行を開始</button>
        <button class="btn danger" id="reloc-cancel" style="display:none">中断</button>
      </div>
      <div class="progress-bar" id="reloc-progress-wrap" style="display:none"><div class="progress-bar-fill" id="reloc-progress-fill" style="width:0%"></div></div>
      <div class="muted" id="reloc-detail"></div>`;

    document.getElementById("pick-reloc-dest").onclick = async () => {
      await pickFolder(document.getElementById("reloc-dest"));
      checkFreeSpace();
    };

    async function checkFreeSpace() {
      const dest = document.getElementById("reloc-dest").value;
      if (!dest) return;
      try {
        const fs = await api.get(`/api/fs/free-space?path=${encodeURIComponent(dest)}`);
        const warnEl = document.getElementById("reloc-space-warning");
        if (fs.free_bytes < sizeInfo.size_bytes) {
          warnEl.textContent = `空き容量が不足しています(必要: ${fmtBytes(sizeInfo.size_bytes)}, 空き: ${fmtBytes(fs.free_bytes)})`;
          document.getElementById("reloc-start").disabled = true;
        } else {
          warnEl.textContent = "";
          document.getElementById("reloc-start").disabled = false;
        }
      } catch (e) { /* フォルダ未作成等は開始時のエラーで案内 */ }
    }

    let jobId = null;

    document.getElementById("reloc-start").onclick = async () => {
      const dest = document.getElementById("reloc-dest").value;
      if (!dest) { toast("移行先フォルダを指定してください", "warn"); return; }
      try {
        const r = await api.post("/api/config/relocate-ssd", { dest });
        jobId = r.job_id;
        document.getElementById("reloc-start").disabled = true;
        document.getElementById("reloc-cancel").style.display = "";
        document.getElementById("reloc-progress-wrap").style.display = "";
        activePoller = setInterval(pollReloc, 1000);
      } catch (e) {
        toast("移行の開始に失敗しました: " + (e.detail || e), "error");
      }
    };

    document.getElementById("reloc-cancel").onclick = () => {
      showModal("中断すると次回は最初からコピーをやり直すことになります。中断しますか?", {
        confirmLabel: "中断する",
        onConfirm: async () => {
          try {
            await api.post(`/api/config/relocate-ssd/${jobId}/cancel`, {});
            toast("中断信号を送りました(移行元データは無事です)", "warn");
          } catch (e) {
            toast("中断信号の送信に失敗しました: " + (e.detail || e), "error");
          }
        },
      });
    };

    async function pollReloc() {
      const data = await api.get(`/api/config/relocate-ssd/${jobId}/progress`);
      if (data.progress) {
        const pct = data.progress.total_bytes ? (100 * data.progress.copied_bytes / data.progress.total_bytes) : 0;
        document.getElementById("reloc-progress-fill").style.width = pct + "%";
        document.getElementById("reloc-detail").textContent =
          `${fmtBytes(data.progress.copied_bytes)} / ${fmtBytes(data.progress.total_bytes)}`;
      }
      if (!data.job.running) {
        clearInterval(activePoller);
        document.getElementById("reloc-start").disabled = false;
        document.getElementById("reloc-cancel").style.display = "none";
        const info = describeExitCode(data.job.returncode);
        if (data.job.returncode === 0) {
          toast("DBの保存先を変更しました。移行元フォルダは内容を確認後、手動で削除してください。");
          render("settings");
        } else {
          toast(info.msg, info.kind);
        }
      }
    }
  }
};

// --- 情報(使用している外部ツールのライセンス一覧) ---

views.info = async (el) => {
  el.innerHTML = `
    <h1>情報</h1>
    <div class="card">
      <h2>使用している外部ツール</h2>
      <p class="muted">imgdbが実際に使用しているPythonパッケージの名前・版数・ライセンスは以下の通りです。</p>
      <div id="license-list" class="muted">読み込み中...</div>
    </div>`;
  try {
    const data = await api.get("/api/licenses");
    const packages = data.packages || [];
    el.querySelector("#license-list").innerHTML = packages.length
      ? `<p class="muted">${packages.length}件</p>
         <table><thead><tr><th>名前</th><th>版数</th><th>ライセンス</th></tr></thead>
         <tbody>${packages.map((p) => `
           <tr>
             <td>${p.home_page ? `<a href="${escapeAttr(p.home_page)}" target="_blank" rel="noopener">${escapeHtml(p.name)}</a>` : escapeHtml(p.name)}</td>
             <td>${escapeHtml(p.version)}</td>
             <td>${escapeHtml(p.license)}${p.license_source === "license-field-first-line" ? " <span class=\"muted\">(推定)</span>" : ""}${p.license_source === "unknown" ? " <span class=\"muted\">(要確認)</span>" : ""}</td>
           </tr>`).join("")}</tbody></table>`
      : "<p class='muted'>取得できませんでした</p>";
  } catch (e) {
    el.querySelector("#license-list").innerHTML =
      `<p class="error-box">ライセンス情報の取得に失敗しました: ${escapeHtml(e.detail || e)}</p>`;
  }
};

render("dashboard");
