// imgdb-gui フロントエンド(素のJS、ビルド工程なし。GUIラッパー設計書4章)
// 表示文言はすべてi18n.jsのt(key, vars)経由で取得する(直接埋め込まない)。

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

// file_id・pHashのような桁数が多く手入力に向かない値を、詳細パネルの「コピー」
// ボタンからクリップボードへ渡す(GUI試運転時の要望: 長いpHashを選択してコピーする
// 操作が手間だった)。navigator.clipboard(WebView2のセキュアコンテキストでのみ動く)が
// 使えない場合は、非表示のtextarea+execCommand("copy")にフォールバックする。
async function copyToClipboard(text) {
  try {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      toast(t("common.copied"));
      return;
    }
  } catch (e) { /* 下のフォールバックへ */ }
  try {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    document.execCommand("copy");
    ta.remove();
    toast(t("common.copied"));
  } catch (e) {
    toast(t("common.copy_failed"), "error");
  }
}

// inputDefaultを指定すると入力欄付きモーダルになり、onConfirmにその入力値が渡される
// (表示名変更など、確認だけでなく値の入力も求める操作で使う)。
function showModal(message, { confirmLabel = "OK", cancelLabel = t("common.cancel"), onConfirm, confirmOnly = false,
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

async function pickConfigFile(inputEl) {
  if (window.pywebview && window.pywebview.api) {
    const path = await window.pywebview.api.pick_config_file();
    if (path) inputEl.value = path;
  } else {
    const path = prompt(t("common.folder_prompt"));
    if (path) inputEl.value = path;
  }
}

async function pickFolder(inputEl) {
  if (window.pywebview && window.pywebview.api) {
    const path = await window.pywebview.api.pick_folder();
    if (path) inputEl.value = path;
  } else {
    const path = prompt(t("common.folder_prompt"));
    if (path) inputEl.value = path;
  }
}

// 終了コード -> 表示(GUIラッパー設計書8章)
function describeExitCode(rc) {
  const kinds = { 0: "", 1: "error", 2: "error", 3: "warn", 4: "error", 5: "error", 6: "warn", 7: "warn" };
  if (rc in kinds) {
    return { kind: kinds[rc], msg: t("exit." + rc) };
  }
  return { kind: "error", msg: t("exit.unknown", { rc }) };
}

function fmtBytes(n) {
  if (n == null) return "-";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0, v = n;
  while (v >= 1024 && i < units.length - 1) { v /= 1024; i++; }
  return v.toFixed(1) + " " + units[i];
}

// --- メタデータ検索の横/縦ドット数・ファイルサイズの範囲条件ビルダー ---
// 「以上」「以下」をプルダウンの選択肢として明示し(以前は2つの入力欄の位置で暗黙に
// 区別していたため分かりにくいという指摘を受けた)、「かつ/または」で2つ目の条件を
// 追加できるようにする(例: 72以上かつ144以下=範囲の内側、72以下または144以上=
// 範囲の外側。ANDでは「外側」を表現できないため、ORの選択肢が必要)。
function condRowHtml(prefix, step) {
  const stepAttr = step ? ` step="${step}"` : "";
  const opOptions = `<option value=">=">${t("search.op_ge")}</option><option value="<=">${t("search.op_le")}</option>`;
  return `
    <div class="cond-row">
      <select id="${prefix}-op1">${opOptions}</select>
      <input id="${prefix}-val1" class="no-spin" type="number" min="0"${stepAttr}>
      <select id="${prefix}-logic">
        <option value="">${t("search.logic_none")}</option>
        <option value="and">${t("search.logic_and")}</option>
        <option value="or">${t("search.logic_or")}</option>
      </select>
      <span class="cond-extra" id="${prefix}-extra" style="display:none">
        <select id="${prefix}-op2">${opOptions}</select>
        <input id="${prefix}-val2" class="no-spin" type="number" min="0"${stepAttr}>
      </span>
    </div>`;
}

function wireCondRow(prefix) {
  const logicEl = document.getElementById(`${prefix}-logic`);
  const extraEl = document.getElementById(`${prefix}-extra`);
  logicEl.onchange = () => {
    const show = !!logicEl.value;
    extraEl.style.display = show ? "inline-flex" : "none";
    if (!show) document.getElementById(`${prefix}-val2`).value = "";
  };
}

// cli.pyの_parse_range_exprが受け取れる式文字列(例: ">=72"、">=72 and <=144")を
// 組み立てる。1つ目の条件が未入力ならこの項目自体を指定しない(null)。toBytesは
// ファイルサイズ用(入力はMB、送信はバイト)。
function readRangeExpr(prefix, { toBytes = false } = {}) {
  const raw1 = document.getElementById(`${prefix}-val1`).value;
  if (raw1 === "") return null;
  const num1 = parseFloat(raw1);
  if (isNaN(num1)) return null;
  const op1 = document.getElementById(`${prefix}-op1`).value;
  const val1 = toBytes ? Math.round(num1 * 1024 * 1024) : num1;
  let expr = `${op1}${val1}`;
  const logic = document.getElementById(`${prefix}-logic`).value;
  if (logic) {
    const raw2 = document.getElementById(`${prefix}-val2`).value;
    const num2 = parseFloat(raw2);
    if (raw2 !== "" && !isNaN(num2)) {
      const op2 = document.getElementById(`${prefix}-op2`).value;
      const val2 = toBytes ? Math.round(num2 * 1024 * 1024) : num2;
      expr += ` ${logic} ${op2}${val2}`;
    }
  }
  return expr;
}

// --- 画像ファイルのドラッグ&ドロップ(app.py側のwindow.dom.bodyリスナーから中継される) ---
// ブラウザの標準File APIはセキュリティ上ドロップされたファイルの絶対パスを渡さないため、
// 実際のパス取得(pywebviewFullPath)はPython側(imgdb_gui/app.py)で行い、ここへは
// evaluate_jsで発火されたCustomEventとして届く。画像検索タブを表示している間だけ
// imageDropHandlerが設定され、他のタブ・他の画面を見ている間はnullのまま無視する。
let imageDropHandler = null;
window.addEventListener("imgdb-image-dropped", (e) => {
  if (typeof imageDropHandler === "function") imageDropHandler(e.detail);
});
window.addEventListener("imgdb-image-drop-empty", () => {
  toast(t("search.image_drop_empty"), "warn");
});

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
  imageDropHandler = null; // 画面を離れると画像検索タブのドロップゾーンは存在しなくなる
  currentView = view;
  document.querySelectorAll(".nav-item").forEach((b) => b.classList.toggle("active", b.dataset.view === view));
  const content = document.getElementById("content");
  content.innerHTML = `<p class='muted'>${t("common.loading")}</p>`;
  try {
    await views[view](content);
  } catch (e) {
    content.innerHTML = `<div class="card error-box">${t("common.load_view_failed", { error: e.detail || e })}</div>`;
  }
}

document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
  btn.onclick = () => render(btn.dataset.view);
});

function applyNavLabels() {
  document.querySelectorAll("[data-nav-key]").forEach((el) => {
    el.textContent = t(el.dataset.navKey);
  });
}

// --- プロファイル管理・画面出し分け(GUIラッパー設計書12章) ---

let currentAccessMode = null; // "owner" | "readonly" | "collaborative" | null

function accessBadgeText(mode) {
  if (mode === "readonly") return t("profiles.badge_readonly");
  if (mode === "collaborative") return t("profiles.badge_collaborative");
  return "";
}

// readonly時はスキャン・メンテナンスの画面自体を非表示にする(12.4章)。既にそこを
// 見ていた場合はダッシュボードへ退避する(消えた画面に取り残されないようにする)。
function applyAccessModeGating(mode) {
  currentAccessMode = mode;
  const hiddenViews = mode === "readonly" ? ["scan", "maintenance"] : [];
  document.querySelectorAll(".nav-item[data-view]").forEach((btn) => {
    btn.style.display = hiddenViews.includes(btn.dataset.view) ? "none" : "";
  });
  if (hiddenViews.includes(currentView)) render("dashboard");

  const badge = document.getElementById("profile-badge");
  const text = accessBadgeText(mode);
  badge.textContent = text;
  badge.className = "badge" + (mode ? " " + mode : "");
  badge.style.display = text ? "" : "none";
}

async function loadProfileBar() {
  const select = document.getElementById("profile-select");
  try {
    const data = await api.get("/api/profiles");
    select.innerHTML = data.profiles.map((p) =>
      `<option value="${escapeAttr(p.name)}" ${p.name === data.active ? "selected" : ""}>${escapeHtml(p.name)}</option>`
    ).join("");
  } catch (e) {
    select.innerHTML = "";
  }
}

document.getElementById("profile-select").onchange = async (e) => {
  const name = e.target.value;
  let running = false;
  try {
    running = (await api.get("/api/jobs/running")).running;
  } catch (err) { /* サーバー応答不可時はそのまま切替を試みる */ }
  if (running) {
    toast(t("profiles.switch_job_running"), "warn");
    await loadProfileBar();
    return;
  }
  try {
    const r = await api.post("/api/profiles/switch", { name });
    applyAccessModeGating(r.access_mode);
    await loadProfileBar();
    render("dashboard");
  } catch (err) {
    toast(t("profiles.switch_failed", { error: err.detail || err }), "error");
    await loadProfileBar();
  }
};

function openAddProfileWizard() {
  const area = document.getElementById("modal-area");
  area.innerHTML = `
    <div class="modal-overlay">
      <div class="modal-box" style="max-width:480px">
        <h2 style="margin-top:0">${t("profiles.wizard_title")}</h2>
        <div class="tabs">
          <div class="tab active" id="wizard-tab-new">${t("profiles.wizard_tab_new")}</div>
          <div class="tab" id="wizard-tab-existing">${t("profiles.wizard_tab_existing")}</div>
        </div>
        <div id="wizard-body"></div>
        <div class="actions">
          <button class="btn secondary" id="wizard-cancel">${t("common.cancel")}</button>
          <button class="btn" id="wizard-confirm">${t("profiles.wizard_confirm_btn")}</button>
        </div>
        <div id="wizard-result" class="muted" style="margin-top:8px"></div>
      </div>
    </div>`;
  const close = () => { area.innerHTML = ""; };
  document.getElementById("wizard-cancel").onclick = close;

  let tabMode = "new";
  function renderBody() {
    const body = document.getElementById("wizard-body");
    if (tabMode === "new") {
      body.innerHTML = `
        <label>${t("profiles.name_label")}</label>
        <input id="wizard-name" style="width:100%">
        <label>${t("profiles.folder_label")}</label>
        <div style="display:flex; gap:8px;">
          <input id="wizard-folder" style="flex:1">
          <button class="btn secondary" id="wizard-pick-folder">${t("drives.pick_btn")}</button>
        </div>
        <div class="wizard-type">
          <label><input type="radio" name="wizard-mode" value="owner" checked> ${t("profiles.type_owner")}</label>
          <label><input type="radio" name="wizard-mode" value="readonly"> ${t("profiles.type_readonly")}</label>
          <label><input type="radio" name="wizard-mode" value="collaborative"> ${t("profiles.type_collaborative")}</label>
        </div>
        <div id="wizard-shared-dest-wrap" style="display:none">
          <label>${t("profiles.shared_dest_label")}</label>
          <div style="display:flex; gap:8px;">
            <input id="wizard-shared-dest" style="flex:1">
            <button class="btn secondary" id="wizard-pick-shared-dest">${t("drives.pick_btn")}</button>
          </div>
        </div>`;
      document.getElementById("wizard-pick-folder").onclick = () => pickFolder(document.getElementById("wizard-folder"));
      document.getElementById("wizard-pick-shared-dest").onclick = () => pickFolder(document.getElementById("wizard-shared-dest"));
      body.querySelectorAll('input[name="wizard-mode"]').forEach((r) => {
        r.onchange = () => {
          const checked = document.querySelector('input[name="wizard-mode"]:checked').value;
          document.getElementById("wizard-shared-dest-wrap").style.display = checked === "collaborative" ? "" : "none";
        };
      });
    } else {
      body.innerHTML = `
        <label>${t("profiles.name_label")}</label>
        <input id="wizard-name" style="width:100%">
        <label>${t("profiles.config_path_label")}</label>
        <div style="display:flex; gap:8px;">
          <input id="wizard-config-path" style="flex:1">
          <button class="btn secondary" id="wizard-pick-config-path">${t("drives.pick_btn")}</button>
        </div>`;
      document.getElementById("wizard-pick-config-path").onclick = () => pickConfigFile(document.getElementById("wizard-config-path"));
    }
  }
  renderBody();

  document.getElementById("wizard-tab-new").onclick = () => {
    tabMode = "new";
    document.getElementById("wizard-tab-new").classList.add("active");
    document.getElementById("wizard-tab-existing").classList.remove("active");
    renderBody();
  };
  document.getElementById("wizard-tab-existing").onclick = () => {
    tabMode = "existing";
    document.getElementById("wizard-tab-existing").classList.add("active");
    document.getElementById("wizard-tab-new").classList.remove("active");
    renderBody();
  };

  document.getElementById("wizard-confirm").onclick = async () => {
    const resultEl = document.getElementById("wizard-result");
    const name = document.getElementById("wizard-name").value.trim();
    if (!name) { toast(t("profiles.need_name_warn"), "warn"); return; }

    if (tabMode === "existing") {
      const configPath = document.getElementById("wizard-config-path").value.trim();
      if (!configPath) { toast(t("profiles.need_config_path_warn"), "warn"); return; }
      try {
        await api.post("/api/profiles", { name, config_path: configPath });
        toast(t("profiles.added"));
        close();
        await loadProfileBar();
      } catch (e) {
        resultEl.innerHTML = `<span class="error-box">${t("profiles.add_failed", { error: e.detail || e })}</span>`;
      }
      return;
    }

    const folder = document.getElementById("wizard-folder").value.trim();
    const mode = document.querySelector('input[name="wizard-mode"]:checked').value;
    const sharedDest = document.getElementById("wizard-shared-dest") ? document.getElementById("wizard-shared-dest").value.trim() : "";
    if (!folder) { toast(t("profiles.need_folder_warn"), "warn"); return; }
    if (mode === "collaborative" && !sharedDest) { toast(t("profiles.need_shared_dest_warn"), "warn"); return; }

    try {
      const body = { name, folder, mode };
      if (mode === "collaborative") body.shared_dest = sharedDest;
      const r = await api.post("/api/profiles/new", body);
      if (!r.job_id) {
        toast(t("profiles.added"));
        close();
        await loadProfileBar();
        return;
      }
      resultEl.textContent = t("profiles.checkout_running");
      document.getElementById("wizard-confirm").disabled = true;
      const poll = setInterval(async () => {
        const s = await api.get(`/api/share/checkout/${r.job_id}/status`);
        if (s.job.running) return;
        clearInterval(poll);
        document.getElementById("wizard-confirm").disabled = false;
        if (s.job.returncode === 0) {
          toast(t("profiles.checkout_done"));
          close();
          await loadProfileBar();
        } else if (s.job.returncode === 2) {
          resultEl.innerHTML = `<span class="error-box">${t("profiles.checkout_needs_migration")}</span>`;
        } else {
          const info = describeExitCode(s.job.returncode);
          resultEl.innerHTML = `<span class="error-box">${info.msg}</span>`;
        }
      }, 1500);
    } catch (e) {
      resultEl.innerHTML = `<span class="error-box">${t("profiles.add_failed", { error: e.detail || e })}</span>`;
    }
  };
}

document.getElementById("profile-add-btn").onclick = openAddProfileWizard;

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
  showModal(t("exit.confirm_running"), {
    confirmLabel: t("exit.confirm_label"),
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
      <h1>${t("dashboard.setup_incomplete_title")}</h1>
      <p>${boot.config_error || t("dashboard.config_not_found")}</p>
      <button class="btn" id="go-settings">${t("dashboard.go_to_settings")}</button>
    </div>`;
    document.getElementById("go-settings").onclick = () => render("settings");
    return;
  }
  const status = await api.get("/api/status");
  const badgeText = accessBadgeText(currentAccessMode);
  el.innerHTML = `
    <h1>${t("dashboard.title")} ${badgeText ? `<span class="badge ${currentAccessMode}">${badgeText}</span>` : ""}</h1>
    <div class="card card-grid">
      <div class="stat"><div class="num">${status.drives_count}</div><div class="label">${t("dashboard.drives_count")}</div></div>
      <div class="stat"><div class="num">${status.files_count}</div><div class="label">${t("dashboard.files_count")}</div></div>
      <div class="stat"><div class="num">${status.index.type || "-"}</div><div class="label">${t("dashboard.index_type")}</div></div>
      <div class="stat"><div class="num">${status.index.vector_count}</div><div class="label">${t("dashboard.vector_count")}</div></div>
    </div>
    <div class="card" id="running-card" style="display:none">
      <h2>${t("dashboard.running_scan")}</h2>
      <div class="progress-bar"><div class="progress-bar-fill" style="width:0%"></div></div>
      <div class="muted" id="running-detail"></div>
    </div>`;
  if (status.running_session) {
    const card = document.getElementById("running-card");
    card.style.display = "";
    document.getElementById("running-detail").textContent =
      t("dashboard.processed_count", { n: status.running_session.files_seen });
  }
};

// --- ドライブ管理 ---

views.drives = async (el) => {
  const readonly = currentAccessMode === "readonly";
  const data = await api.get("/api/drives");
  const drives = data.drives || [];
  const rows = drives.map((d) => `
    <tr>
      <td>${d.label}</td>
      <td>${d.subpath ? d.subpath : t("drives.target_whole")}</td>
      <td>${d.last_seen_at || "-"}</td>
      <td>${readonly ? "" : `
        <button class="btn secondary drive-rename" data-id="${d.drive_id}" data-label="${escapeAttr(d.label)}">${t("drives.rename_btn")}</button>
        <button class="btn danger drive-delete" data-id="${d.drive_id}" data-label="${escapeAttr(d.label)}">${t("drives.delete_btn")}</button>`}
      </td>
    </tr>`
  ).join("");
  el.innerHTML = `
    <h1>${t("drives.title")}</h1>
    <div class="card">
      <table><thead><tr><th>${t("drives.col_label")}</th><th>${t("drives.col_target")}</th><th>${t("drives.col_last_seen")}</th><th>${t("drives.col_actions")}</th></tr></thead>
      <tbody>${rows || `<tr><td colspan=4 class='muted'>${t("drives.none_registered")}</td></tr>`}</tbody></table>
    </div>
    ${readonly ? "" : `
    <div class="card">
      <h2>${t("drives.add_section_title")}</h2>
      <label>${t("drives.folder_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="drive-path" style="flex:1" placeholder="${t("drives.folder_placeholder")}">
        <button class="btn secondary" id="pick-drive-path">${t("drives.pick_btn")}</button>
      </div>
      <label>${t("drives.label_label")}</label>
      <input id="drive-label" placeholder="${t("drives.label_placeholder")}">
      <div style="margin-top:12px"><button class="btn" id="register-btn">${t("drives.register_btn")}</button></div>
    </div>`}`;
  if (readonly) return;
  document.getElementById("pick-drive-path").onclick = () => pickFolder(document.getElementById("drive-path"));
  document.getElementById("register-btn").onclick = async () => {
    const path = document.getElementById("drive-path").value;
    const label = document.getElementById("drive-label").value;
    if (!path || !label) { toast(t("drives.need_path_and_label"), "warn"); return; }
    try {
      await api.post("/api/drives/register", { path, label });
      toast(t("drives.registered"));
      render("drives");
    } catch (e) {
      toast(t("drives.register_failed", { error: e.detail || e }), "error");
    }
  };

  document.querySelectorAll(".drive-rename").forEach((btn) => {
    btn.onclick = () => {
      const driveId = Number(btn.dataset.id);
      showModal(t("drives.rename_prompt", { label: btn.dataset.label }), {
        confirmLabel: t("drives.rename_confirm_label"),
        inputDefault: btn.dataset.label,
        onConfirm: async (newLabel) => {
          if (!newLabel || newLabel === btn.dataset.label) return;
          try {
            await api.post("/api/drives/rename", { drive_id: driveId, label: newLabel });
            toast(t("drives.renamed"));
            render("drives");
          } catch (e) {
            toast(t("drives.rename_failed", { error: e.detail || e }), "error");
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
        t("drives.delete_confirm", { label: btn.dataset.label, count: fileCount }),
        {
          confirmLabel: t("drives.delete_confirm_label"),
          onConfirm: async () => {
            try {
              await api.post("/api/drives/delete", { drive_id: driveId });
              toast(t("drives.deleted"));
              render("drives");
            } catch (e) {
              toast(t("drives.delete_failed", { error: e.detail || e }), "error");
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
    <h1>${t("scan.title")}</h1>
    <div class="card">
      <label>${t("scan.drive_label")}</label>
      <select id="scan-drive">${options || `<option disabled>${t("scan.no_drive_registered")}</option>`}</select>
      <label><input type="checkbox" id="scan-full"> ${t("scan.full_scan_label")}</label>
      <div style="margin-top:12px">
        <button class="btn" id="scan-start">${t("scan.start_btn")}</button>
        <button class="btn danger" id="scan-cancel" style="display:none">${t("scan.cancel_btn")}</button>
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
    if (!drive_id) { toast(t("scan.select_drive_warn"), "warn"); return; }
    try {
      const { job_id } = await api.post("/api/scan", { drive_id, full });
      currentJobId = job_id;
      startPolling();
    } catch (e) {
      toast(t("scan.start_failed", { error: e.detail || e }), "error");
    }
  };

  document.getElementById("scan-cancel").onclick = async () => {
    if (!currentJobId) return;
    try {
      await api.post(`/api/jobs/${currentJobId}/cancel`, {});
      toast(t("scan.cancel_sent"));
    } catch (e) {
      toast(t("scan.cancel_failed", { error: e.detail || e }), "error");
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
        document.getElementById("scan-detail").textContent = t("scan.progress_detail", {
          progress, skipped, total: sess.files_total, pct: pct.toFixed(1),
        });
      } else {
        document.getElementById("scan-detail").textContent = t("scan.counting");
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
    <h1>${t("search.title")}</h1>
    <div class="tabs">
      <div class="tab active" data-t="text">${t("search.tab_text")}</div>
      <div class="tab" data-t="image">${t("search.tab_image")}</div>
      <div class="tab" data-t="similar">${t("search.tab_similar")}</div>
      <div class="tab" data-t="dup">${t("search.tab_dup")}</div>
      <div class="tab" data-t="meta">${t("search.tab_meta")}</div>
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
  let driveOptionsHtml = null; // メタデータタブのドライブ選択肢(タブ切替のたびに取り直さない)
  const formEl = document.getElementById("search-form");

  function setImagePath(path) {
    document.getElementById("q").value = path;
    document.getElementById("image-path-display").textContent = path;
  }

  async function renderForm() {
    imageDropHandler = null; // 他タブへ切替えた後はドロップを受け取っても反映先が無い
    if (type === "text") {
      formEl.innerHTML = `<input id="q" placeholder="${t("search.text_placeholder")}" style="width:60%"><button class="btn" id="go">${t("search.go_btn")}</button>
        <p class="muted">${t("search.english_note")}</p>`;
    } else if (type === "image") {
      formEl.innerHTML = `
        <div class="dropzone" id="image-dropzone">
          <p>${t("search.image_drop_hint")}</p>
          <p class="muted">${t("search.image_drop_or")}</p>
          <button class="btn secondary" id="pick-image-file">${t("search.image_pick_btn")}</button>
          <div class="muted" id="image-path-display" style="margin-top:8px; word-break:break-all;">${t("search.image_none_selected")}</div>
        </div>
        <input type="hidden" id="q">
        <div style="margin-top:8px"><button class="btn" id="go">${t("search.go_btn")}</button></div>`;
      document.getElementById("pick-image-file").onclick = async () => {
        if (window.pywebview && window.pywebview.api) {
          const path = await window.pywebview.api.pick_file();
          if (path) { setImagePath(path); currentTopK = PAGE_SIZE; doSearch(); }
        } else {
          const path = prompt(t("search.image_path_prompt"));
          if (path) setImagePath(path);
        }
      };
      // ドロップゾーン自身でもdragover時にpreventDefault+枠線強調する(実際のパス取得は
      // app.py側のwindow.dom.body「drop」リスナーが行い、CustomEvent経由でここへ届く。
      // 通常のHTML5 File APIはブラウザのセキュリティ上、絶対パスを一切渡さないため)。
      const zone = document.getElementById("image-dropzone");
      zone.addEventListener("dragover", (e) => { e.preventDefault(); zone.classList.add("drag-active"); });
      zone.addEventListener("dragleave", () => zone.classList.remove("drag-active"));
      zone.addEventListener("drop", (e) => { e.preventDefault(); zone.classList.remove("drag-active"); });
      imageDropHandler = (detail) => {
        if (detail.multiple) toast(t("search.image_drop_multi_warn"), "warn");
        setImagePath(detail.path);
        currentTopK = PAGE_SIZE;
        doSearch();
      };
    } else if (type === "similar") {
      formEl.innerHTML = `<input id="q" class="no-spin" placeholder="${t("search.similar_placeholder")}" type="number"><button class="btn" id="go">${t("search.go_btn")}</button>
        <p class="muted">${t("search.similar_note")}</p>`;
    } else if (type === "dup") {
      formEl.innerHTML = `
        <label>${t("search.dup_file_id_label")}</label>
        <input id="dup-file-id" class="no-spin" type="number" placeholder="${t("search.dup_file_id_placeholder")}" style="width:100%">
        <label>${t("search.dup_threshold_label")}</label>
        <input id="q" type="number" min="0" max="64" value="6">
        <div style="margin-top:8px"><button class="btn" id="go">${t("search.go_btn")}</button></div>
        <p class="muted">${t("search.dup_note")}</p>`;
    } else {
      if (driveOptionsHtml === null) {
        try {
          const drivesData = await api.get("/api/drives");
          driveOptionsHtml = (drivesData.drives || [])
            .map((dr) => `<option value="${escapeAttr(dr.label)}">${escapeHtml(dr.label)}</option>`).join("");
        } catch (e) {
          driveOptionsHtml = "";
        }
      }
      formEl.innerHTML = `
        <label>${t("search.meta_name_label")}</label>
        <input id="meta-name" placeholder="${t("search.meta_name_placeholder")}">
        <label>${t("search.meta_caption_label")}</label>
        <input id="meta-caption" placeholder="${t("search.meta_caption_placeholder")}">
        <label>${t("search.meta_camera_label")}</label>
        <input id="meta-camera" placeholder="${t("search.meta_camera_placeholder")}">
        <div style="display:flex; gap:12px; flex-wrap:wrap;">
          <div style="flex:1; min-width:140px">
            <label>${t("search.meta_after_label")}</label>
            <input id="meta-after" type="date" style="width:100%">
          </div>
          <div style="flex:1; min-width:140px">
            <label>${t("search.meta_before_label")}</label>
            <input id="meta-before" type="date" style="width:100%">
          </div>
        </div>
        <label>${t("search.meta_drive_label")}</label>
        <select id="meta-drive" style="width:100%"><option value="">${t("search.meta_drive_any")}</option>${driveOptionsHtml}</select>
        <label>${t("search.meta_width_label")}</label>
        ${condRowHtml("meta-width")}
        <label>${t("search.meta_height_label")}</label>
        ${condRowHtml("meta-height")}
        <label>${t("search.meta_size_label")}</label>
        ${condRowHtml("meta-size", "0.1")}
        <div style="margin-top:8px"><button class="btn" id="go">${t("search.meta_show_btn")}</button></div>
        <p class="muted">${t("search.meta_note")}</p>`;
      ["meta-width", "meta-height", "meta-size"].forEach((prefix) => wireCondRow(prefix));
    }
    document.getElementById("go").onclick = () => {
      currentTopK = PAGE_SIZE; // タブ切替・新しい条件での検索は常に1ページ目から
      doSearch();
    };
    // どのタブでもEnterキーで「検索」を実行できるようにする(GUI試運転時の要望)。
    // フォームは<form>要素ではないため、Enterキーの既定動作(フォーム送信)と衝突しない。
    formEl.querySelectorAll("input, select").forEach((inputEl) => {
      inputEl.addEventListener("keydown", (e) => {
        if (e.key === "Enter") {
          e.preventDefault();
          document.getElementById("go").click();
        }
      });
    });
  }

  function captionSectionHtml(d) {
    const body = d.caption_ja
      ? `<p>${escapeHtml(d.caption_ja)}</p><p class="muted">${t("search.caption_model_label")}: ${escapeHtml(d.caption_model || "-")}</p>`
      : `<p class="muted">${t("search.caption_none")}</p>`;
    const btnLabel = d.caption_ja ? t("search.regenerate_caption_btn") : t("search.generate_caption_btn");
    return `<h3>${t("search.caption_title")}</h3>${body}<button class="btn secondary" id="generate-caption">${btnLabel}</button>`;
  }

  function wireCaptionButton(fileId) {
    const btn = document.getElementById("generate-caption");
    if (!btn) return;
    btn.onclick = async () => {
      btn.disabled = true;
      const section = document.getElementById("caption-section");
      const statusEl = document.createElement("p");
      statusEl.className = "muted";
      statusEl.textContent = t("search.caption_generating");
      section.appendChild(statusEl);
      try {
        const { job_id } = await api.post(`/api/files/${fileId}/describe`, {});
        const poll = setInterval(async () => {
          let s;
          try {
            s = await api.get(`/api/jobs/${job_id}/status`);
          } catch (e) {
            clearInterval(poll);
            btn.disabled = false;
            statusEl.remove();
            toast(t("search.caption_failed", { error: e.detail || e }), "error");
            return;
          }
          if (s.running) return;
          clearInterval(poll);
          const info = describeExitCode(s.returncode);
          toast(info.msg, info.kind);
          if (selectedFileId !== fileId) return; // その間に別のサムネイルが選択された
          const d = await api.get(`/api/files/${fileId}/detail`);
          if (selectedFileId !== fileId) return;
          const freshSection = document.getElementById("caption-section");
          if (freshSection) {
            freshSection.innerHTML = captionSectionHtml(d);
            wireCaptionButton(fileId);
          }
        }, 1500);
      } catch (e) {
        btn.disabled = false;
        statusEl.remove();
        toast(t("search.caption_failed", { error: e.detail || e }), "error");
      }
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
    panel.innerHTML = `<p class='muted'>${t("common.loading")}</p>`;
    try {
      const d = await api.get(`/api/files/${fileId}/detail`);
      if (selectedFileId !== fileId) return; // その間に別のサムネイルが選択された
      const dupHtml = d.duplicates.length
        ? `<h3>${t("search.duplicates_title")}</h3><ul>${d.duplicates.map((x) =>
            `<li>${escapeHtml(x.rel_path)}<br><span class="muted">${escapeHtml(x.drive_label)}</span>${x.full_path ? `<br><span class="mono">${escapeHtml(x.full_path)}</span>` : ""}</li>`).join("")}</ul>`
        : `<p class='muted'>${t("search.no_duplicates")}</p>`;
      panel.innerHTML = `
        <h2>${t("search.file_info_title")}</h2>
        <p>${escapeHtml(d.rel_path)}<br><span class="muted">${escapeHtml(d.drive_label)}</span></p>
        <table class="detail-table">
          <tr><td>${t("search.full_path")}</td><td class="mono">${d.full_path ? escapeHtml(d.full_path) : t("search.full_path_unavailable")}</td></tr>
          <tr><td>${t("search.taken_at")}</td><td>${escapeHtml(d.exif_taken_at || "-")}</td></tr>
          <tr><td>${t("search.camera")}</td><td>${escapeHtml(d.exif_camera || "-")}</td></tr>
          <tr><td>${t("search.size")}</td><td>${fmtBytes(d.size_bytes)}${d.width && d.height ? ` (${d.width}x${d.height})` : ""}</td></tr>
          <tr><td>${t("search.detail_file_id")}</td><td class="mono">${d.file_id}
            ${d.file_id != null ? `<button class="btn-icon copy-btn" data-copy="${escapeAttr(String(d.file_id))}">${t("common.copy_btn")}</button>` : ""}</td></tr>
        </table>
        <div style="margin-top:12px; display:flex; gap:8px; flex-wrap:wrap;">
          <button class="btn" id="open-full">${t("search.open_full_btn")}</button>
          <button class="btn secondary" id="download-full">${t("search.download_btn")}</button>
          <button class="btn secondary" id="use-for-similar">${t("search.use_for_similar_btn")}</button>
          <button class="btn secondary" id="use-for-dup">${t("search.use_for_dup_btn")}</button>
        </div>
        <div id="open-full-result" class="muted"></div>
        <div id="caption-section" style="margin-top:12px;">${captionSectionHtml(d)}</div>
        ${dupHtml}`;
      panel.querySelectorAll(".copy-btn").forEach((btn) => {
        btn.onclick = () => copyToClipboard(btn.dataset.copy);
      });
      wireCaptionButton(fileId);
      document.getElementById("use-for-similar").onclick = () => {
        const simTab = document.querySelector('.tab[data-t="similar"]');
        simTab.click();
        document.getElementById("q").value = fileId;
        currentTopK = PAGE_SIZE;
        doSearch();
      };
      document.getElementById("use-for-dup").onclick = () => {
        const dupTab = document.querySelector('.tab[data-t="dup"]');
        dupTab.click();
        document.getElementById("dup-file-id").value = fileId;
        currentTopK = PAGE_SIZE;
        doSearch();
      };
      document.getElementById("open-full").onclick = async () => {
        try {
          await api.post(`/api/files/${fileId}/open`, {});
        } catch (e) {
          document.getElementById("open-full-result").textContent =
            t("search.open_failed", { error: e.detail || e });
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
            t("search.download_failed", { error: e.message || e.detail || e });
        }
      };
    } catch (e) {
      if (selectedFileId !== fileId) return;
      panel.innerHTML = `<p class="error-box">${t("search.detail_failed", { error: escapeHtml(e.detail || e) })}</p>`;
    }
  }

  async function doSearch(isLoadMore) {
    const resultsEl = document.getElementById("search-results");
    const moreEl = document.getElementById("load-more-wrap");
    if (isLoadMore) {
      moreEl.innerHTML = `<p class='muted'>${t("common.loading")}</p>`;
    } else {
      resultsEl.innerHTML = `<p class='muted'>${t("search.searching")}</p>`;
      moreEl.innerHTML = "";
      closeDetail();
    }
    const body = { type, top_k: currentTopK };
    const qEl = document.getElementById("q");
    if (type === "text" || type === "image") body.query = qEl.value;
    if (type === "similar") body.file_id = parseInt(qEl.value, 10);
    if (type === "dup") {
      body.phash_threshold = parseInt(qEl.value, 10) || 6;
      const dupFileIdEl = document.getElementById("dup-file-id");
      const dupFileId = parseInt(dupFileIdEl.value, 10);
      if (!isNaN(dupFileId)) body.file_id = dupFileId;
    }
    if (type === "meta") {
      const name = document.getElementById("meta-name").value.trim();
      const caption = document.getElementById("meta-caption").value.trim();
      const camera = document.getElementById("meta-camera").value.trim();
      const after = document.getElementById("meta-after").value;
      const before = document.getElementById("meta-before").value;
      const driveLabel = document.getElementById("meta-drive").value;
      if (name) body.name = name;
      if (caption) body.caption = caption;
      if (camera) body.camera = camera;
      if (after) body.after = after;
      if (before) body.before = before;
      if (driveLabel) body.drive_label = driveLabel;
      const widthExpr = readRangeExpr("meta-width");
      const heightExpr = readRangeExpr("meta-height");
      const sizeExpr = readRangeExpr("meta-size", { toBytes: true });
      if (widthExpr) body.width = widthExpr;
      if (heightExpr) body.height = heightExpr;
      if (sizeExpr) body.size = sizeExpr;
    }
    try {
      const data = await api.post("/api/search", body);
      const results = data.results || [];
      resultsEl.innerHTML = results.map((r) => `
        <div class="thumb-cell" data-file-id="${r.file_id}" title="${escapeAttr(r.full_path || "")}">
          <img src="/api/thumbnail/${encodeURIComponent(r.content_hash)}" loading="lazy">
          <div class="score">${r.score != null ? r.score.toFixed(3) : ""}</div>
          <div class="meta">${r.rel_path}<br>${r.drive_label}${r.duplicate_count ? t("search.duplicate_count_suffix", { count: r.duplicate_count }) : ""}${r.exif_taken_at ? "<br>" + r.exif_taken_at.slice(0, 10) : ""}</div>
        </div>`).join("") || `<p class='muted'>${t("search.no_results")}</p>`;
      document.querySelectorAll(".thumb-cell").forEach((cell) => {
        cell.onclick = () => openDetail(cell, Number(cell.dataset.fileId));
      });
      // top_kちょうどの件数が返った場合、続きがある可能性がある(件数未満ならそこで
      // 尽きたということなので「次を読み込む」は出さない)。次を押すとtop_kを
      // ページ分増やして検索をやり直す(オフセット/カーソルは持たず、毎回
      // 全件を取り直して描画し直すだけなので、途中でデータが変化しても
      // 不整合な一覧にはならない)。
      moreEl.innerHTML = results.length >= currentTopK
        ? `<button class="btn secondary" id="load-more">${t("search.load_more_btn", { n: PAGE_SIZE })}</button>`
        : "";
      const loadMoreBtn = document.getElementById("load-more");
      if (loadMoreBtn) {
        loadMoreBtn.onclick = () => {
          currentTopK += PAGE_SIZE;
          doSearch(true);
        };
      }
    } catch (e) {
      resultsEl.innerHTML = `<p class="error-box">${t("search.failed", { error: e.detail || e })}</p>`;
      moreEl.innerHTML = "";
    }
  }

  document.querySelectorAll(".tab").forEach((tabEl) => {
    tabEl.onclick = () => {
      document.querySelectorAll(".tab").forEach((x) => x.classList.remove("active"));
      tabEl.classList.add("active");
      type = tabEl.dataset.t;
      renderForm();
    };
  });
  renderForm();
};

// --- メンテナンス ---

views.maintenance = async (el) => {
  let migrateIdsHtml = "";
  try {
    const migStatus = await api.get("/api/maintenance/migrate-ids-status");
    if (!migStatus.migrated) {
      migrateIdsHtml = `
        <div class="card" id="migrate-ids-card">
          <h2>${t("maintenance.migrate_ids_title")}</h2>
          <p class="muted">${t("maintenance.migrate_ids_desc")}</p>
          <button class="btn secondary" id="migrate-ids-btn">${t("maintenance.migrate_ids_btn")}</button>
          <div class="muted" id="migrate-ids-result"></div>
        </div>`;
    }
  } catch (e) { /* 取得に失敗してもメンテナンス画面自体は表示する */ }

  el.innerHTML = `
    <h1>${t("maintenance.title")}</h1>
    ${migrateIdsHtml}
    <div class="card">
      <h2>${t("maintenance.missing_title")}</h2>
      <div id="missing-list" class="muted">${t("common.loading")}</div>
      <div style="margin-top:8px">
        <button class="btn danger" id="delete-selected">${t("maintenance.delete_selected_btn")}</button>
      </div>
    </div>
    <div class="card card-grid">
      <button class="btn secondary" id="check-consistency">${t("maintenance.check_consistency_btn")}</button>
      <button class="btn secondary" id="gc-thumbnails">${t("maintenance.gc_thumbnails_btn")}</button>
    </div>
    <div id="maint-result"></div>`;

  const migrateBtn = document.getElementById("migrate-ids-btn");
  if (migrateBtn) {
    migrateBtn.onclick = async () => {
      migrateBtn.disabled = true;
      document.getElementById("migrate-ids-result").textContent = t("maintenance.migrate_ids_running");
      try {
        const { job_id } = await api.post("/api/maintenance/migrate-ids", {});
        const poll = setInterval(async () => {
          const s = await api.get(`/api/jobs/${job_id}/status`);
          if (s.running) return;
          clearInterval(poll);
          const info = describeExitCode(s.returncode);
          toast(info.msg, info.kind);
          render("maintenance");
        }, 1500);
      } catch (e) {
        migrateBtn.disabled = false;
        document.getElementById("migrate-ids-result").textContent = t("maintenance.migrate_ids_failed", { error: e.detail || e });
      }
    };
  }

  const data = await api.get("/api/maintenance/review-missing");
  const files = data.files || [];
  document.getElementById("missing-list").innerHTML = files.length
    ? `<table><thead><tr><th></th><th>${t("maintenance.col_path")}</th><th>${t("maintenance.col_missing_since")}</th></tr></thead><tbody>${
        files.map((f) => `<tr><td><input type="checkbox" class="mf" value="${f.file_id}"></td><td>${f.rel_path}</td><td>${f.missing_since}</td></tr>`).join("")
      }</tbody></table>`
    : `<p class='muted'>${t("maintenance.none_missing")}</p>`;

  document.getElementById("delete-selected").onclick = () => {
    const ids = [...document.querySelectorAll(".mf:checked")].map((c) => parseInt(c.value, 10));
    if (!ids.length) { toast(t("maintenance.select_target_warn"), "warn"); return; }
    showModal(t("maintenance.delete_confirm", { n: ids.length }), {
      onConfirm: async () => {
        try {
          const r = await api.post("/api/maintenance/confirm-delete", { file_ids: ids, yes: true });
          const info = describeExitCode(r.returncode);
          toast(info.msg, info.kind);
          render("maintenance");
        } catch (e) { toast(t("maintenance.delete_failed", { error: e.detail || e }), "error"); }
      },
    });
  };

  document.getElementById("check-consistency").onclick = async () => {
    const r = await api.post("/api/maintenance/check-consistency", {});
    document.getElementById("maint-result").innerHTML =
      `<div class="card">${r.has_issues ? t("maintenance.issues_found", { detail: JSON.stringify(r.result) }) : t("maintenance.no_issues")}</div>`;
  };
  document.getElementById("gc-thumbnails").onclick = async () => {
    const r = await api.post("/api/maintenance/gc-thumbnails", {});
    toast(describeExitCode(r.returncode).msg);
  };
};

// --- バックアップ ---

function renderConflictModal(conflictingFiles, allConflicted) {
  const list = (conflictingFiles || []).map((f) =>
    `<li>${escapeHtml(f.rel_path)}<br><span class="muted">${escapeHtml(f.drive_label)}</span></li>`
  ).join("");
  const message = `<p>${allConflicted ? t("share.publish_all_conflicted") : t("share.publish_partial_intro")}</p><ul>${list}</ul>`;
  showModal(message, { confirmOnly: true, confirmLabel: "OK" });
}

function pollShareJob(jobId, resultEl, doneKey) {
  return new Promise((resolve) => {
    const poll = setInterval(async () => {
      const s = await api.get(`/api/share/publish/${jobId}/status`);
      if (s.job.running) return;
      clearInterval(poll);
      resultEl.textContent = "";
      const rc = s.job.returncode;
      if (rc === 0) {
        toast(t(doneKey));
      } else if (rc === 3) {
        const result = s.result || {};
        const files = result.conflicting_files || [];
        if (files.length === 0) {
          // 競合ファイルが無いのにnothing_published(新しい更新自体が無かった場合)。
          // 「競合」ではないので、競合ダイアログではなく通常のトーストで伝える。
          toast(t("share.publish_nothing_to_sync"));
        } else {
          renderConflictModal(files, !!result.nothing_published);
        }
      } else {
        const info = describeExitCode(rc);
        toast(info.msg, info.kind);
      }
      resolve();
    }, 1500);
  });
}

views.backup = async (el) => {
  const mode = currentAccessMode;
  el.innerHTML = `
    <h1>${t("backup.title")}</h1>
    <div class="card">
      <label>${t("backup.dest_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="backup-dest" style="flex:1">
        <button class="btn secondary" id="pick-backup-dest">${t("drives.pick_btn")}</button>
      </div>
      <label>${t("backup.tier_label")}</label>
      <select id="backup-tier">
        <option value="1">${t("backup.tier1_label")}</option>
        <option value="2">${t("backup.tier2_label")}</option>
        <option value="all">all</option>
      </select>
      <div style="margin-top:12px"><button class="btn" id="backup-run">${t("backup.run_btn")}</button></div>
      <div class="muted" id="backup-detail"></div>
    </div>
    ${mode === "owner" ? `
    <div class="card">
      <h2>${t("backup.publish_title")}</h2>
      <p class="muted">${t("backup.publish_desc")}</p>
      <label>${t("backup.publish_dest_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="publish-dest" style="flex:1">
        <button class="btn secondary" id="pick-publish-dest">${t("drives.pick_btn")}</button>
      </div>
      <div style="margin-top:12px"><button class="btn" id="publish-run">${t("backup.publish_btn")}</button></div>
      <div class="muted" id="publish-detail"></div>
    </div>` : ""}
    ${mode === "collaborative" ? `
    <div class="card">
      <h2>${t("backup.sync_title")}</h2>
      <p class="muted">${t("backup.sync_desc")}</p>
      <div style="margin-top:12px"><button class="btn" id="sync-run">${t("backup.sync_btn")}</button></div>
      <div class="muted" id="sync-detail"></div>
    </div>` : ""}`;

  document.getElementById("pick-backup-dest").onclick = () => pickFolder(document.getElementById("backup-dest"));
  document.getElementById("backup-run").onclick = async () => {
    const dest = document.getElementById("backup-dest").value;
    const tier = document.getElementById("backup-tier").value;
    if (!dest) { toast(t("backup.need_dest_warn"), "warn"); return; }
    try {
      const { job_id } = await api.post("/api/backup/run", { dest, tier });
      document.getElementById("backup-detail").textContent = t("backup.running");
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
      toast(t("backup.start_failed", { error: e.detail || e }), "error");
    }
  };

  if (mode === "owner") {
    document.getElementById("pick-publish-dest").onclick = () => pickFolder(document.getElementById("publish-dest"));
    document.getElementById("publish-run").onclick = async () => {
      const dest = document.getElementById("publish-dest").value;
      if (!dest) { toast(t("backup.need_dest_warn"), "warn"); return; }
      const resultEl = document.getElementById("publish-detail");
      try {
        const { job_id } = await api.post("/api/share/publish", { dest });
        resultEl.textContent = t("backup.publish_running");
        await pollShareJob(job_id, resultEl, "backup.publish_done");
      } catch (e) {
        toast(t("backup.publish_start_failed", { error: e.detail || e }), "error");
      }
    };
  }

  if (mode === "collaborative") {
    document.getElementById("sync-run").onclick = async () => {
      const resultEl = document.getElementById("sync-detail");
      try {
        const { job_id } = await api.post("/api/share/publish", {});
        resultEl.textContent = t("backup.sync_running");
        await pollShareJob(job_id, resultEl, "backup.sync_done");
      } catch (e) {
        toast(t("backup.publish_start_failed", { error: e.detail || e }), "error");
      }
    };
  }
};

// --- 設定 + SSD移行ウィザード ---

function vlmPresetDetailHtml(preset, quantization) {
  if (!preset) return "";
  const v = preset.vram_gb_estimate || {};
  const vram = v[quantization] ?? v.none;
  const stateText = preset.downloaded
    ? t("settings.vlm_downloaded", { size: `${preset.disk_gb_estimate.toFixed(1)} GB` })
    : t("settings.vlm_not_downloaded");
  return `
    <p class="muted">${escapeHtml(preset.vision_encoder)}</p>
    <p class="muted">${escapeHtml(preset.note)}</p>
    <p>${t("settings.vlm_estimate_disk", { size: `${preset.disk_gb_estimate.toFixed(1)} GB` })}</p>
    ${vram != null ? `<p>${t("settings.vlm_estimate_vram", { quant: quantization, size: `${vram.toFixed(1)} GB` })}</p>` : ""}
    <p id="vlm-state-text">${stateText}${preset.current ? ` (${t("settings.vlm_current_badge")})` : ""}</p>`;
}

function vlmCardHtml(presets) {
  if (!presets) {
    return `<p class="muted">${t("settings.vlm_loading")}</p>`;
  }
  if (presets._error) {
    return `<p class="error-box">${t("settings.vlm_status_failed", { error: presets._error.detail || presets._error })}</p>`;
  }
  const options = presets
    .map((p) => `<option value="${escapeHtml(p.name)}">${escapeHtml(p.label)}${p.current ? ` ★` : ""}</option>`)
    .join("");
  return `
    <label>${t("settings.vlm_select_label")}</label>
    <select id="vlm-select" style="width:100%; margin-bottom:8px;">${options}</select>
    <div id="vlm-detail"></div>
    <div style="display:flex; gap:8px; margin-top:8px;">
      <button class="btn secondary" id="vlm-download">${t("settings.vlm_download_btn")}</button>
      <button class="btn danger" id="vlm-remove">${t("settings.vlm_remove_btn")}</button>
      <button class="btn" id="vlm-use">${t("settings.vlm_use_btn")}</button>
    </div>`;
}

views.settings = async (el) => {
  const boot = await api.get("/api/bootstrap");
  const cfgResp = await api.get("/api/config").catch(() => ({ exists: false, raw: {} }));
  const raw = cfgResp.raw || {};
  const ssdRoot = (raw.paths && raw.paths.ssd_root) || "";
  const sharing = raw.sharing || {};
  const mode = currentAccessMode;
  const vlmQuantization = ((raw.model || {}).vlm || {}).quantization || "int8";
  const vlmPresets = boot.has_config
    ? await api.get("/api/model/vlm/presets").catch((e) => ({ _error: e }))
    : null;

  el.innerHTML = `
    <h1>${t("settings.title")}</h1>
    ${!boot.has_config ? `<div class="card error-box">${boot.config_error || t("settings.setup_incomplete_fallback")}</div>` : ""}
    <div class="card">
      <label>${t("settings.ssd_root_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="cfg-ssd-root" style="flex:1" value="${ssdRoot}">
        <button class="btn secondary" id="pick-ssd-root">${t("drives.pick_btn")}</button>
        ${mode === "readonly" ? "" : `<button class="btn secondary" id="open-relocate">${t("settings.relocate_btn")}</button>`}
      </div>
      <p class="muted">${t("settings.ssd_root_overwrite_note")}</p>
      <div style="margin-top:16px; display:flex; gap:8px;">
        <button class="btn" id="cfg-save">${t("settings.save_btn")}</button>
        <button class="btn secondary" id="save-as-profile">${t("settings.save_as_profile_btn")}</button>
      </div>
      <div id="cfg-result" class="muted"></div>
      <p class="muted">${t("settings.save_as_profile_note")}</p>
    </div>
    ${boot.has_config ? `
    <div class="card">
      <h2>${t("settings.vlm_title")}</h2>
      <p class="muted">${t("settings.vlm_desc")}</p>
      <div id="vlm-card-body">${vlmCardHtml(vlmPresets)}</div>
    </div>` : ""}
    <div class="card" id="relocate-wizard" style="display:none"></div>
    ${mode === "collaborative" ? `
    <div class="card">
      <h2>${t("settings.sharing_title")}</h2>
      <p>${t("settings.shared_dest_readonly", { dest: sharing.shared_dest || "-" })}</p>
    </div>` : ""}
    ${mode === "owner" ? `
    <div class="card">
      <h2>${t("settings.checkout_title")}</h2>
      <p class="muted">${t("settings.checkout_desc")}</p>
      <label>${t("profiles.shared_dest_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="checkout-dest" style="flex:1">
        <button class="btn secondary" id="pick-checkout-dest">${t("drives.pick_btn")}</button>
      </div>
      <div style="margin-top:12px"><button class="btn" id="checkout-run">${t("settings.checkout_btn")}</button></div>
      <div class="muted" id="checkout-result"></div>
    </div>` : ""}`;

  document.getElementById("pick-ssd-root").onclick = () => pickFolder(document.getElementById("cfg-ssd-root"));

  let vlmCurrentPresets = vlmPresets;

  async function refreshVlmCard() {
    const body = document.getElementById("vlm-card-body");
    if (!body) return;
    const selected = document.getElementById("vlm-select")?.value;
    const presets = await api.get("/api/model/vlm/presets").catch((e) => ({ _error: e }));
    vlmCurrentPresets = presets;
    body.innerHTML = vlmCardHtml(presets);
    wireVlmCard();
    if (selected && document.getElementById("vlm-select")) {
      document.getElementById("vlm-select").value = selected;
    }
    updateVlmDetail();
  }

  function selectedVlmPreset() {
    if (!Array.isArray(vlmCurrentPresets)) return null;
    const name = document.getElementById("vlm-select")?.value;
    return vlmCurrentPresets.find((p) => p.name === name) || null;
  }

  function updateVlmDetail() {
    const detailEl = document.getElementById("vlm-detail");
    const preset = selectedVlmPreset();
    if (detailEl) detailEl.innerHTML = vlmPresetDetailHtml(preset, vlmQuantization);
    const downloadBtn = document.getElementById("vlm-download");
    const removeBtn = document.getElementById("vlm-remove");
    const useBtn = document.getElementById("vlm-use");
    if (preset && downloadBtn) downloadBtn.disabled = preset.downloaded;
    if (preset && removeBtn) removeBtn.disabled = !preset.downloaded;
    if (preset && useBtn) useBtn.disabled = preset.current;
  }

  function wireVlmCard() {
    const selectEl = document.getElementById("vlm-select");
    const downloadBtn = document.getElementById("vlm-download");
    const removeBtn = document.getElementById("vlm-remove");
    const useBtn = document.getElementById("vlm-use");
    if (selectEl) {
      selectEl.onchange = updateVlmDetail;
    }
    if (downloadBtn) {
      downloadBtn.onclick = async () => {
        const name = document.getElementById("vlm-select").value;
        downloadBtn.disabled = true;
        const stateEl = document.getElementById("vlm-state-text");
        if (stateEl) stateEl.textContent = t("settings.vlm_downloading");
        try {
          const { job_id } = await api.post("/api/model/vlm/download", { name });
          const poll = setInterval(async () => {
            let s;
            try {
              s = await api.get(`/api/jobs/${job_id}/status`);
            } catch (e) {
              clearInterval(poll);
              toast(t("settings.vlm_download_failed", { error: e.detail || e }), "error");
              await refreshVlmCard();
              return;
            }
            if (s.running) return;
            clearInterval(poll);
            if (s.returncode === 0) {
              toast(t("settings.vlm_download_done"));
            } else {
              toast(t("settings.vlm_download_failed", { error: (s.log_tail || []).slice(-1)[0] || s.returncode }), "error");
            }
            await refreshVlmCard();
          }, 1500);
        } catch (e) {
          toast(t("settings.vlm_download_failed", { error: e.detail || e }), "error");
          await refreshVlmCard();
        }
      };
    }
    if (removeBtn) {
      removeBtn.onclick = async () => {
        const name = document.getElementById("vlm-select").value;
        removeBtn.disabled = true;
        const stateEl = document.getElementById("vlm-state-text");
        if (stateEl) stateEl.textContent = t("settings.vlm_removing");
        try {
          await api.post("/api/model/vlm/remove", { name });
          toast(t("settings.vlm_remove_done"));
        } catch (e) {
          toast(t("settings.vlm_remove_failed", { error: e.detail || e }), "error");
        }
        await refreshVlmCard();
      };
    }
    if (useBtn) {
      useBtn.onclick = async () => {
        const name = document.getElementById("vlm-select").value;
        useBtn.disabled = true;
        try {
          await api.post("/api/model/vlm/use", { name });
          toast(t("settings.vlm_use_done"));
        } catch (e) {
          toast(t("settings.vlm_use_failed", { error: e.detail || e }), "error");
        }
        await refreshVlmCard();
      };
    }
    updateVlmDetail();
  }
  wireVlmCard();

  document.getElementById("save-as-profile").onclick = async () => {
    const folder = document.getElementById("cfg-ssd-root").value.trim();
    if (!folder) { toast(t("profiles.need_folder_warn"), "warn"); return; }
    const name = prompt(t("profiles.save_as_profile_name_prompt"));
    if (!name) return;
    try {
      await api.post("/api/profiles/new", { name, folder, mode: "owner" });
      toast(t("profiles.added"));
      await loadProfileBar();
    } catch (e) {
      toast(t("profiles.add_failed", { error: e.detail || e }), "error");
    }
  };

  if (mode === "owner") {
    document.getElementById("pick-checkout-dest").onclick = () => pickFolder(document.getElementById("checkout-dest"));
    document.getElementById("checkout-run").onclick = async () => {
      const dest = document.getElementById("checkout-dest").value.trim();
      if (!dest) { toast(t("profiles.need_shared_dest_warn"), "warn"); return; }
      const resultEl = document.getElementById("checkout-result");
      const btn = document.getElementById("checkout-run");
      btn.disabled = true;
      resultEl.textContent = t("profiles.checkout_running");
      try {
        const { job_id } = await api.post("/api/share/checkout", { dest });
        const poll = setInterval(async () => {
          const s = await api.get(`/api/share/checkout/${job_id}/status`);
          if (s.job.running) return;
          clearInterval(poll);
          btn.disabled = false;
          if (s.job.returncode === 0) {
            toast(t("profiles.checkout_done"));
            applyAccessModeGating("collaborative");
            render("settings");
          } else if (s.job.returncode === 2) {
            resultEl.innerHTML = `<span class="error-box">${t("profiles.checkout_needs_migration")}</span>`;
          } else {
            const info = describeExitCode(s.job.returncode);
            resultEl.innerHTML = `<span class="error-box">${info.msg}</span>`;
          }
        }, 1500);
      } catch (e) {
        btn.disabled = false;
        resultEl.innerHTML = `<span class="error-box">${t("profiles.add_failed", { error: e.detail || e })}</span>`;
      }
    };
  }

  document.getElementById("cfg-save").onclick = async () => {
    const newRaw = { ...raw };
    newRaw.paths = { ...(raw.paths || {}), ssd_root: document.getElementById("cfg-ssd-root").value };
    try {
      const r = await api.post("/api/config", { raw: newRaw });
      const box = document.getElementById("cfg-result");
      if (r.valid) {
        box.textContent = t("settings.valid_msg");
        toast(t("settings.saved_toast"));
      } else {
        box.innerHTML = `<span class="error-box">${(r.detail && r.detail.error) || t("settings.invalid_fallback")}</span>`;
      }
    } catch (e) {
      toast(t("settings.save_failed", { error: e.detail || e }), "error");
    }
  };

  const openRelocateBtn = document.getElementById("open-relocate");
  if (openRelocateBtn) openRelocateBtn.onclick = () => renderRelocateWizard();

  async function renderRelocateWizard() {
    const wiz = document.getElementById("relocate-wizard");
    wiz.style.display = "";
    let sizeInfo = { size_bytes: 0 };
    try { sizeInfo = await api.get("/api/config/ssd-size"); } catch (e) { /* ignore */ }
    wiz.innerHTML = `
      <h2>${t("settings.relocate_wizard_title")}</h2>
      <p>${t("settings.relocate_current", { path: sizeInfo.ssd_root || ssdRoot, size: fmtBytes(sizeInfo.size_bytes) })}</p>
      <label>${t("settings.relocate_dest_label")}</label>
      <div style="display:flex; gap:8px;">
        <input id="reloc-dest" style="flex:1">
        <button class="btn secondary" id="pick-reloc-dest">${t("drives.pick_btn")}</button>
      </div>
      <div id="reloc-space-warning" class="error-box"></div>
      <div style="margin-top:12px">
        <button class="btn" id="reloc-start">${t("settings.relocate_start_btn")}</button>
        <button class="btn danger" id="reloc-cancel" style="display:none">${t("settings.relocate_cancel_btn")}</button>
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
          warnEl.textContent = t("settings.relocate_insufficient_space", {
            need: fmtBytes(sizeInfo.size_bytes), free: fmtBytes(fs.free_bytes),
          });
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
      if (!dest) { toast(t("settings.relocate_need_dest_warn"), "warn"); return; }
      try {
        const r = await api.post("/api/config/relocate-ssd", { dest });
        jobId = r.job_id;
        document.getElementById("reloc-start").disabled = true;
        document.getElementById("reloc-cancel").style.display = "";
        document.getElementById("reloc-progress-wrap").style.display = "";
        activePoller = setInterval(pollReloc, 1000);
      } catch (e) {
        toast(t("settings.relocate_start_failed", { error: e.detail || e }), "error");
      }
    };

    document.getElementById("reloc-cancel").onclick = () => {
      showModal(t("settings.relocate_cancel_confirm"), {
        confirmLabel: t("settings.relocate_cancel_confirm_label"),
        onConfirm: async () => {
          try {
            await api.post(`/api/config/relocate-ssd/${jobId}/cancel`, {});
            toast(t("settings.relocate_cancel_sent"), "warn");
          } catch (e) {
            toast(t("settings.relocate_cancel_failed", { error: e.detail || e }), "error");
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
          toast(t("settings.relocate_done_toast"));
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
    <h1>${t("info.title")}</h1>
    <div class="card">
      <h2>${t("info.section_title")}</h2>
      <p class="muted">${t("info.description")}</p>
      <div id="license-list" class="muted">${t("common.loading")}</div>
    </div>`;
  try {
    const data = await api.get("/api/licenses");
    const packages = data.packages || [];
    el.querySelector("#license-list").innerHTML = packages.length
      ? `<p class="muted">${t("info.count_suffix", { n: packages.length })}</p>
         <table><thead><tr><th>${t("info.col_name")}</th><th>${t("info.col_version")}</th><th>${t("info.col_license")}</th></tr></thead>
         <tbody>${packages.map((p) => `
           <tr>
             <td>${p.home_page ? `<a href="${escapeAttr(p.home_page)}" target="_blank" rel="noopener">${escapeHtml(p.name)}</a>` : escapeHtml(p.name)}</td>
             <td>${escapeHtml(p.version)}</td>
             <td>${escapeHtml(p.license)}${p.license_source === "license-field-first-line" ? ` <span class="muted">${t("info.estimated")}</span>` : ""}${p.license_source === "unknown" ? ` <span class="muted">${t("info.unknown_review")}</span>` : ""}</td>
           </tr>`).join("")}</tbody></table>`
      : `<p class='muted'>${t("info.fetch_failed")}</p>`;
  } catch (e) {
    el.querySelector("#license-list").innerHTML =
      `<p class="error-box">${t("info.load_failed", { error: escapeHtml(e.detail || e) })}</p>`;
  }
};

// --- 起動 ---
// 言語はサーバー側(--langオプション)が決める。/api/bootstrapから一度だけ受け取り、
// ナビゲーションラベルに反映してから最初の画面を描画する。bootstrap自体に失敗しても
// (config.yaml未設定等)既定の英語表示で起動を続ける。
(async () => {
  try {
    const boot = await api.get("/api/bootstrap");
    if (boot.lang) {
      window.IMGDB_LANG = boot.lang;
      document.documentElement.lang = boot.lang;
    }
    applyAccessModeGating(boot.access_mode);
  } catch (e) { /* 既定言語(英語)のまま続行 */ }
  applyNavLabels();
  await loadProfileBar();
  render("dashboard");
})();
