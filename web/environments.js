const editor = document.querySelector("#editor");
const form = document.querySelector("#profile-form");
const fields = form.elements;
const list = document.querySelector("#profiles");
const rowTemplate = document.querySelector("#profile-row");
const pageStatus = document.querySelector("#page-status");
const formStatus = document.querySelector("#form-status");
const activeLabel = document.querySelector("#current");
const add = document.querySelector("#add");
const probe = document.querySelector("#probe");
let editedProfile = null;
let listBusy = false;
let editorBusy = false;

const typeLabels = { ai_suite: "AI 套件", lingee_bearer: "灵基 Bearer" };
// 认证方式固定对应服务端选项，列表同步显示已保存的选择。
const authLabels = { auto: "自动识别", normal: "普通 Token", enhanced: "增强 Token" };
// 字段名称与管理接口一致；密钥在编辑时留空，服务端保留原值。
const editableFields = ["name", "base_url", "environment_type", "data_center", "client_id", "mcp_url", "erp_user", "erp_user_type", "mcp_transport", "auth_mode", "enhanced_username"];
const credentialFields = ["client_secret", "gateway_identity", "bearer_token", "mcp_token"];

function message(element, text = "", kind = "") {
  element.textContent = text;
  element.classList.toggle("error", kind === "error");
  element.classList.toggle("success", kind === "success");
}

async function request(path, method = "GET", data) {
  const response = await fetch(path, {
    method,
    headers: data ? { "Content-Type": "application/json" } : {},
    body: data ? JSON.stringify(data) : undefined,
  });
  if (!response.ok) {
    const result = await response.json().catch(() => null);
    throw new Error(result?.detail || "服务返回 HTTP " + response.status);
  }
  return response.json();
}

function showFields() {
  const ai = fields.environment_type.value === "ai_suite";
  for (const label of form.querySelectorAll("[data-ai], [data-bearer]")) {
    label.hidden = label.hasAttribute("data-ai") ? !ai : ai;
    if (label.hasAttribute("data-enhanced") && fields.auth_mode.value === "normal") label.hidden = true;
    for (const input of label.querySelectorAll("input, select")) input.disabled = label.hidden;
  }
  const retain = editedProfile?.environment_type === fields.environment_type.value &&
    editedProfile.base_url.replace(/\/+$/, "") === fields.base_url.value.trim().replace(/\/+$/, "");
  fields.data_center.required = ai;
  fields.client_id.required = ai;
  fields.client_secret.required = ai && !retain;
  fields.gateway_identity.required = ai && !retain;
  fields.bearer_token.required = !ai && !retain;
  for (const field of credentialFields) {
    fields[field].placeholder = retain && (field !== "bearer_token" || !ai) ? "留空以保留已保存的值" : "请输入";
  }
}

function openEditor(profile = null) {
  editedProfile = profile;
  form.reset();
  for (const field of editableFields) {
    if (profile) fields[field].value = profile[field] ?? (field === "auth_mode" ? "auto" : "");
  }
  fields.enabled.checked = Boolean(profile?.enabled);
  editor.querySelector("details").open = Boolean(profile?.mcp_url);
  document.querySelector("#editor-title").textContent = profile ? "编辑 ERP 环境" : "新增 ERP 环境";
  message(formStatus);
  showFields();
  editor.showModal();
}

function render(profiles) {
  const active = profiles.find(profile => profile.enabled);
  activeLabel.textContent = active ? "当前启用 · " + active.name : "当前没有启用的环境";
  activeLabel.classList.toggle("is-active", Boolean(active));
  list.replaceChildren();
  list.setAttribute("aria-busy", "false");
  if (!profiles.length) {
    const empty = document.createElement("div");
    empty.className = "empty";
    const title = document.createElement("h3");
    title.textContent = "暂无环境";
    const hint = document.createElement("p");
    hint.textContent = "新增环境后，即可从这里切换。";
    empty.append(rowTemplate.content.querySelector(".profile-icon").cloneNode(true), title, hint);
    list.append(empty);
    return;
  }
  for (const profile of profiles) {
    const row = rowTemplate.content.firstElementChild.cloneNode(true);
    row.querySelector("h3").textContent = profile.name;
    row.querySelector(".profile-url").textContent = profile.base_url;
    row.querySelector(".profile-type").textContent = typeLabels[profile.environment_type] +
      (profile.environment_type === "ai_suite" ? " · " + (authLabels[profile.auth_mode] || "自动识别") : "");
    const toggle = row.querySelector(".switch");
    toggle.dataset.profile = profile.id;
    toggle.setAttribute("aria-checked", String(profile.enabled));
    toggle.setAttribute("aria-label", profile.name + "的启用状态");
    toggle.querySelector(".switch-text").textContent = profile.enabled ? "已启用" : "已关闭";
    toggle.addEventListener("click", () => updateList(toggle, async () => {
      const result = await request("/api/profiles/" + profile.id + "/enabled", "PUT", { enabled: !profile.enabled });
      render(result.profiles);
      list.querySelector('[data-profile="' + profile.id + '"]')?.focus();
      message(pageStatus, profile.enabled ? "已关闭 " + profile.name : "已启用 " + profile.name, "success");
    }));
    row.querySelector(".edit").addEventListener("click", () => openEditor(profile));
    const remove = row.querySelector(".delete");
    remove.addEventListener("click", () => updateList(remove, async () => {
      if (!window.confirm("删除环境“" + profile.name + "”？")) return;
      const result = await request("/api/profiles/" + profile.id, "DELETE");
      render(result.profiles);
      add.focus();
      message(pageStatus, "已删除 " + profile.name, "success");
    }));
    list.append(row);
  }
}

async function updateList(button, operation) {
  if (listBusy) return;
  listBusy = true;
  button.disabled = true;
  message(pageStatus);
  try {
    await operation();
  } catch (error) {
    message(pageStatus, error.message, "error");
  } finally {
    button.disabled = false;
    listBusy = false;
  }
}

function setEditorBusy(busy) {
  editorBusy = busy;
  for (const button of editor.querySelectorAll("button")) button.disabled = busy;
}

form.addEventListener("submit", async event => {
  event.preventDefault();
  if (editorBusy) return;
  const data = Object.fromEntries(new FormData(form));
  data.enabled = editedProfile?.enabled === fields.enabled.checked ? null : fields.enabled.checked;
  const url = editedProfile ? "/api/profiles/" + editedProfile.id : "/api/profiles";
  setEditorBusy(true);
  message(formStatus);
  try {
    const result = await request(url, editedProfile ? "PUT" : "POST", data);
    render(result.profiles);
    editor.close();
    add.focus();
    message(pageStatus, "已保存 " + data.name, "success");
  } catch (error) {
    message(formStatus, error.message, "error");
  } finally {
    setEditorBusy(false);
  }
});

probe.addEventListener("click", async () => {
  if (editorBusy || !fields.base_url.reportValidity()) return;
  setEditorBusy(true);
  message(formStatus, "正在验证用户身份和接口权限…");
  try {
    const data = Object.fromEntries(new FormData(form));
    data.enabled = null;
    data.environment_id = editedProfile?.id ?? null;
    const result = await request("/api/probe", "POST", data);
    const description = result.checks.map(item => item.step + "：" + item.message).join("\n");
    message(formStatus, description, result.ok ? "success" : "error");
  } catch (error) {
    message(formStatus, error.message, "error");
  } finally {
    setEditorBusy(false);
  }
});

add.addEventListener("click", () => openEditor());
fields.environment_type.addEventListener("change", showFields);
fields.auth_mode.addEventListener("change", showFields);
fields.base_url.addEventListener("input", () => { message(formStatus); showFields(); });
form.addEventListener("input", () => { if (!editorBusy) message(formStatus); });
document.querySelector("#close").addEventListener("click", () => editor.close());
document.querySelector("#cancel").addEventListener("click", () => editor.close());
editor.addEventListener("cancel", event => {
  if (editorBusy) event.preventDefault();
});
editor.addEventListener("close", () => form.reset());
request("/api/profiles").then(result => render(result.profiles)).catch(error => {
  activeLabel.textContent = "环境列表加载失败";
  list.setAttribute("aria-busy", "false");
  message(pageStatus, error.message, "error");
});
