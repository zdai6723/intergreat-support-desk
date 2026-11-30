"use strict";

const taskCategories = {order: "订单", return: "退款/退货", cancel: "取消", review: "评价", other: "其他"};
const supportTaskState = {rows: [], requestSeq: 0, loaded: false, loading: false, error: "", editing: null, pending: new Set()};

function clearSupportTasks() {
  supportTaskState.requestSeq += 1;
  supportTaskState.rows = [];
  supportTaskState.loaded = false;
  supportTaskState.loading = false;
  supportTaskState.error = "";
  supportTaskState.editing = null;
  supportTaskState.pending.clear();
  byId("support-task-search").value = "";
  byId("support-task-filter").value = "all";
  byId("support-tasks-content").replaceChildren();
  byId("refresh-support-tasks").disabled = false;
  byId("open-support-task").disabled = false;
  formPending(byId("support-task-form"), false);
}

async function refreshSupportTasks() {
  const requestSeq = ++supportTaskState.requestSeq;
  const sessionSeq = state.sessionSeq;
  supportTaskState.loading = true;
  supportTaskState.error = "";
  byId("refresh-support-tasks").disabled = true;
  renderSupportTasks();
  try {
    const result = await api("/api/support-tasks");
    if (requestSeq !== supportTaskState.requestSeq || sessionSeq !== state.sessionSeq) return false;
    supportTaskState.rows = result.tasks || [];
    supportTaskState.loaded = true;
    return true;
  } catch (error) {
    if (requestSeq !== supportTaskState.requestSeq || sessionSeq !== state.sessionSeq) return false;
    supportTaskState.error = error.message;
    return false;
  } finally {
    if (requestSeq === supportTaskState.requestSeq && sessionSeq === state.sessionSeq) {
      supportTaskState.loading = false;
      byId("refresh-support-tasks").disabled = false;
      renderSupportTasks();
    }
  }
}

function renderSupportTasks() {
  const target = byId("support-tasks-content");
  const {rows, loaded, loading, error} = supportTaskState;
  const controls = [];
  if (error) controls.push(node("p", "empty", error));
  if (!loaded) {
    if (loading) controls.push(node("p", "empty", "正在加载工单…"));
    target.replaceChildren(...controls);
    return;
  }
  const search = byId("support-task-search").value.trim().toLocaleLowerCase();
  const filter = byId("support-task-filter").value;
  const matches = rows.filter((task) => (filter === "all" || task.status === filter)
    && [task.buyer, task.note, taskCategories[task.category]].some((value) => (value || "").toLocaleLowerCase().includes(search)));
  if (!matches.length) {
    controls.push(node("p", "empty", rows.length ? "没有符合条件的工单。" : "暂时没有工单。可在买家会话中添加跟单。"));
  } else {
    controls.push(table(["买家", "分类", "状态", "备注", "最近更新", "操作"], matches.map(supportTaskRow)));
  }
  target.replaceChildren(...controls);
}

function supportTaskRow(task) {
  const pill = node("span");
  const completed = task.status === "done";
  fillPill(pill, completed ? "active" : "pending", completed ? "已完成" : "待跟进");
  const updated = node("span", "", formatDate(task.updated_at));
  if (task.actor) updated.append(node("span", "secondary-info", task.actor));
  const actions = node("div", "row-actions");
  const edit = button("编辑", "button small secondary", () => openSupportTask(task.conversation_id, task.buyer, task));
  const change = button(completed ? "重新打开" : "完成", "button small soft", () => updateSupportTaskStatus(task));
  const pending = supportTaskState.pending.has(task.conversation_id);
  edit.disabled = pending;
  change.disabled = pending;
  actions.append(edit, change);
  return [task.buyer, taskCategories[task.category] || "其他", pill,
    node("span", "audit-text", task.note || "—"), updated, actions];
}

function openSupportTask(conversationId, buyer, task) {
  const dialog = byId("support-task-dialog");
  if (dialog.open || supportTaskState.pending.has(conversationId)) return;
  const form = byId("support-task-form");
  supportTaskState.editing = conversationId;
  form.reset();
  formPending(form, false);
  formError(form, "");
  form.elements.category.value = task?.category || "order";
  form.elements.status.value = task?.status || "open";
  form.elements.note.value = task?.note || "";
  byId("support-task-title").textContent = (task ? "编辑工单" : "新增工单") + " · " + buyer;
  dialog.showModal();
}

async function openSupportTaskFromChat() {
  const conversationId = state.selected;
  const buyer = state.detail?.conversation?.buyer;
  if (!conversationId || state.detail?.conversation?.id !== conversationId || !buyer) return;
  const control = byId("open-support-task");
  const sessionSeq = state.sessionSeq;
  control.disabled = true;
  try {
    const result = await api("/api/support-tasks");
    if (sessionSeq !== state.sessionSeq || conversationId !== state.selected || state.view !== "inbox") return;
    const task = (result.tasks || []).find((entry) => entry.conversation_id === conversationId);
    openSupportTask(conversationId, buyer, task);
  } catch (error) {
    if (sessionSeq === state.sessionSeq) toast(error.message);
  } finally {
    if (sessionSeq === state.sessionSeq) control.disabled = false;
  }
}

async function saveSupportTask(conversationId, values) {
  const sessionSeq = state.sessionSeq;
  supportTaskState.pending.add(conversationId);
  renderSupportTasks();
  try {
    const result = await api("/api/support-tasks/" + safeId(conversationId), "PUT", values);
    return sessionSeq === state.sessionSeq ? result.task : null;
  } finally {
    if (sessionSeq === state.sessionSeq) {
      supportTaskState.pending.delete(conversationId);
      renderSupportTasks();
    }
  }
}

async function updateSupportTaskStatus(task) {
  if (supportTaskState.pending.has(task.conversation_id)) return;
  const sessionSeq = state.sessionSeq;
  const status = task.status === "done" ? "open" : "done";
  try {
    const result = await saveSupportTask(task.conversation_id, {status, category: task.category, note: task.note});
    if (!result) return;
    toast(status === "done" ? "工单已完成。" : "工单已重新打开。");
    await refreshSupportTasks();
  } catch (error) {
    if (sessionSeq === state.sessionSeq) toast(error.message);
  }
}

async function submitSupportTask(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const id = supportTaskState.editing;
  const sessionSeq = state.sessionSeq;
  if (!id || supportTaskState.pending.has(id)) return;
  formError(form, "");
  formPending(form, true);
  try {
    const result = await saveSupportTask(id, {status: formValue(form, "status"), category: formValue(form, "category"), note: formValue(form, "note")});
    if (!result) return;
    if (supportTaskState.editing === id) byId("support-task-dialog").close();
    toast("工单已保存。");
    if (state.view === "tasks") await refreshSupportTasks();
  } catch (error) {
    if (sessionSeq === state.sessionSeq && supportTaskState.editing === id) formError(form, error.message);
  } finally {
    if (sessionSeq === state.sessionSeq && supportTaskState.editing === id) formPending(form, false);
  }
}

document.addEventListener("DOMContentLoaded", () => {
  byId("refresh-support-tasks").addEventListener("click", refreshSupportTasks);
  byId("support-task-search").addEventListener("input", renderSupportTasks);
  byId("support-task-filter").addEventListener("change", renderSupportTasks);
  byId("open-support-task").addEventListener("click", openSupportTaskFromChat);
  byId("support-task-form").addEventListener("submit", submitSupportTask);
  byId("support-task-dialog").addEventListener("close", () => { supportTaskState.editing = null; });
});
