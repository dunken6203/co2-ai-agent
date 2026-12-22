"use strict";

const $ = (selector) => document.querySelector(selector);
const ENGINES = {
  cloud: ["雲端 AI", "你的問題和找到的段落會送到 Google Gemini。只會使用一般且可上雲的文件。"],
  local: ["本地 AI", "問題和文件都留在本機或內網。"],
  search: ["只搜尋", "不使用 AI，直接列出相關原文。"],
};
let me = null;

// 一律用 textContent 建立畫面，文件內容不會被當成 HTML 執行
function el(tag, props = {}, ...children) {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
}

async function api(path, options = {}) {
  const headers = { "X-Requested-With": "kb" };
  if (options.json) {
    headers["Content-Type"] = "application/json";
    options.body = JSON.stringify(options.json);
  }
  let response;
  try {
    response = await fetch("/api/" + path, { method: options.method || "GET", headers, body: options.body });
  } catch {
    throw new Error("連不上伺服器，請確認程式仍在執行");
  }
  const data = await response.json().catch(() => ({}));
  if (response.status === 401 && path !== "login") showLogin();
  if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "欄位內容不正確");
  return data;
}

function onSubmit(form, busyText, action) {
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = form.querySelector("button");
    const error = form.querySelector(".error");
    const label = button.textContent;
    error.textContent = "";
    button.disabled = true;
    button.textContent = busyText;
    try {
      await action(new FormData(form));
    } catch (exc) {
      error.textContent = exc.message;
    } finally {
      button.disabled = false;
      button.textContent = label;
    }
  });
}

function showLogin() {
  $("#app").hidden = true;
  $("#login").hidden = false;
  $("#result").replaceChildren();
  $("#doc-rows").replaceChildren();
}

function showView(name) {
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.view === name) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  $("#view-ask").hidden = name !== "ask";
  $("#view-docs").hidden = name !== "docs";
  if (name === "docs") loadDocuments().catch((exc) => { $("#docs-error").textContent = exc.message; });
}

function updateEngineNote() {
  $("#engine-note").textContent = ENGINES[$("#ask-form").engine.value][1];
}

async function start() {
  try {
    me = await api("me");
  } catch {
    showLogin();
    return;
  }
  $("#login").hidden = true;
  $("#app").hidden = false;
  $("#who").textContent = me.username;
  $("#edition").hidden = $("#confirm-row").hidden = me.edition !== "personal";
  $("#upload-form").not_company.required = me.edition === "personal";
  const option = (lib) => new Option(lib.name, lib.id);
  const editable = me.libraries.filter((lib) => lib.can_edit);
  $("#ask-form").library_id.replaceChildren(new Option("全部", ""), ...me.libraries.map(option));
  $("#ask-form").engine.replaceChildren(...me.engines.map((key) => new Option(ENGINES[key][0], key)));
  $("#upload-form").library_id.replaceChildren(...editable.map(option));
  $("#upload-form").doc_type.replaceChildren(...me.doc_types.map((type) => new Option(type)));
  $("#upload-box").hidden = editable.length === 0;
  updateEngineNote();
  showView("ask");
}

function renderResult(result) {
  const box = $("#result");
  box.replaceChildren();
  if (result.answer) box.append(el("h2", { textContent: "回答" }), el("p", { className: "answer", textContent: result.answer }));
  if (result.notice) box.append(el("p", { className: "notice", textContent: result.notice }));
  if (!result.sources.length) return;
  box.append(el("h2", { textContent: result.status === "ok" ? "出處" : "找到的原文" }));
  for (const source of result.sources) {
    const link = el("a", {
      href: `/api/documents/${source.document_id}/file${source.page ? "#page=" + source.page : ""}`,
      target: "_blank", rel: "noopener", textContent: `${source.title}，${source.locator}`,
    });
    const details = [source.library, source.equipment_id && `設備 ${source.equipment_id}`,
      source.customer_id && `客戶 ${source.customer_id}`, `更新 ${source.updated_on}`].filter(Boolean).join("｜");
    box.append(el("div", { className: "source" },
      el("p", {}, `[${source.n}] `, link),
      el("p", { className: "muted", textContent: details }),
      el("blockquote", { textContent: source.text })));
  }
}

async function loadDocuments() {
  const docs = await api("documents");
  const canEdit = new Set(me.libraries.filter((lib) => lib.can_edit).map((lib) => lib.id));
  $("#no-docs").hidden = docs.length > 0;
  $("#docs-error").textContent = "";
  const act = async (path, options) => {
    try {
      await api(path, options);
      await loadDocuments();
    } catch (exc) {
      await loadDocuments().catch(() => {});
      $("#docs-error").textContent = exc.message;
    }
  };
  $("#doc-rows").replaceChildren(...docs.map((doc) => {
    const cloud = el("input", { type: "checkbox", checked: Boolean(doc.cloud_approved_by),
      disabled: !me.is_admin || doc.confidentiality === "機密", ariaLabel: `${doc.title} 可上雲` });
    cloud.addEventListener("change", () =>
      act(`documents/${doc.id}/cloud-approval`, { method: "PUT", json: { approved: cloud.checked } }));
    const actions = el("td");
    if (canEdit.has(doc.library_id)) {
      const remove = el("button", { type: "button", className: "plain", textContent: "刪除", ariaLabel: `刪除 ${doc.title}` });
      remove.addEventListener("click", () => {
        if (confirm(`刪除「${doc.title}」？刪除後無法復原。`)) act(`documents/${doc.id}`, { method: "DELETE" });
      });
      actions.append(remove);
    }
    return el("tr", {},
      el("td", {}, el("a", { href: `/api/documents/${doc.id}/file`, target: "_blank", rel: "noopener", textContent: doc.title })),
      el("td", { textContent: doc.library }),
      el("td", { textContent: [doc.equipment_id, doc.customer_id].filter(Boolean).join("／") || "無" }),
      el("td", { textContent: doc.updated_on }),
      el("td", { textContent: doc.confidentiality }),
      el("td", {}, cloud), actions);
  }));
}

onSubmit($("#login-form"), "登入中…", async (data) => {
  await api("login", { method: "POST", json: Object.fromEntries(data) });
  $("#login-form").reset();
  await start();
});
onSubmit($("#ask-form"), "查詢中…", async (data) => {
  const body = Object.fromEntries(data);
  body.library_id = body.library_id ? Number(body.library_id) : null;
  $("#result").replaceChildren();
  renderResult(await api("ask", { method: "POST", json: body }));
});
onSubmit($("#upload-form"), "上傳中…", async (data) => {
  await api("documents", { method: "POST", body: data });
  $("#upload-form").reset();
  $("#upload-box").open = false;
  await loadDocuments();
});
$("#upload-form").file.addEventListener("change", (event) => {
  const file = event.target.files[0];
  const input = $("#upload-form").querySelector("[name=title]");
  if (file && !input.value) input.value = file.name.replace(/\.[^.]+$/, "");
});
$("#ask-form").engine.addEventListener("change", updateEngineNote);
$("#logout").addEventListener("click", async () => {
  await api("logout", { method: "POST" }).catch(() => {});
  showLogin();
});
for (const button of document.querySelectorAll("nav button")) {
  button.addEventListener("click", () => showView(button.dataset.view));
}
start();
