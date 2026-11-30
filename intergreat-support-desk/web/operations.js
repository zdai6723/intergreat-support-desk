"use strict";

const workspaceDataTargets = {
  home: ["home-content", "refresh-home"],
  orders: ["order-buyers-content", "refresh-order-buyers"],
  reports: ["reports-content", "refresh-reports"],
};
const workspaceSnapshots = new Map();
const officialOrderTabs = {returns: "退货退款", cancellations: "取消订单"};
const orderDeskStatuses = {
  RETURN_OR_REFUND_REQUEST_PENDING: ["pending", "待审核"],
  REFUND_OR_RETURN_REQUEST_REJECT: ["failed", "申请已拒绝"],
  AWAITING_BUYER_SHIP: ["pending", "待买家寄回"],
  BUYER_SHIPPED_ITEM: ["live", "买家已寄回"],
  REJECT_RECEIVE_PACKAGE: ["failed", "退货验收未通过"],
  RETURN_OR_REFUND_REQUEST_SUCCESS: ["live", "已通过，待退款"],
  RETURN_OR_REFUND_REQUEST_CANCEL: ["", "申请已取消"],
  RETURN_OR_REFUND_REQUEST_COMPLETE: ["active", "已退款"],
  CANCELLATION_REQUEST_PENDING: ["pending", "待审核"],
  CANCELLATION_REQUEST_SUCCESS: ["live", "取消申请已通过"],
  CANCELLATION_REQUEST_COMPLETE: ["active", "取消流程已完成"],
  CANCELLATION_REQUEST_REJECT: ["failed", "取消申请已拒绝"],
};
const orderSnapshotFilters = new Map();
let orderDeskTab = "buyers";
let officialSnapshot = null;

function clearWorkspaceData() {
  workspaceSnapshots.clear();
  orderSnapshotFilters.clear();
  orderDeskTab = "buyers";
  officialSnapshot = null;
  for (const [, control] of Object.values(workspaceDataTargets)) byId(control).disabled = false;
}

function workspaceSnapshot(view) {
  const snapshot = workspaceSnapshots.get(view);
  return snapshot?.sessionSeq === state.sessionSeq ? snapshot : null;
}

function readArray(result, field) {
  if (!Array.isArray(result[field])) throw new Error("工作台返回的数据格式有误。");
  return result[field];
}

async function refreshWorkspaceData(view, force = false) {
  if (!Object.hasOwn(workspaceDataTargets, view) || !state.session.user) return;
  if (view === "reports" && state.session.user.role !== "admin") return;
  if (view === "orders" && Object.hasOwn(officialOrderTabs, orderDeskTab)) {
    renderOperationsView(view);
    return refreshOfficialSnapshot(force);
  }
  if (view === "reports") refreshOfficialSnapshot(force);
  const [, controlId] = workspaceDataTargets[view];
  const control = byId(controlId);
  const previous = workspaceSnapshot(view);
  const snapshot = {
    sessionSeq: state.sessionSeq, viewSeq: state.workspaceSeq, loading: true,
    conversations: previous?.conversations, entries: previous?.entries,
  };
  workspaceSnapshots.set(view, snapshot);
  control.disabled = true;
  renderOperationsView(view);

  const conversations = api("/api/conversations").then((result) => readArray(result, "conversations"));
  const requests = [conversations];
  if (view === "reports") requests.push(api("/api/audit").then((result) => readArray(result, "entries")));
  const [inbox, audit] = await Promise.allSettled(requests);
  if (workspaceSnapshots.get(view) !== snapshot) return;
  if (snapshot.sessionSeq !== state.sessionSeq) return;
  snapshot.loading = false;
  if (inbox.status === "fulfilled") snapshot.conversations = inbox.value;
  else snapshot.inboxError = inbox.reason?.message || "暂时无法读取会话。";
  if (audit?.status === "fulfilled") snapshot.entries = audit.value;
  else if (audit) snapshot.auditError = audit.reason?.message || "暂时无法读取发送记录。";
  if (view !== "orders") control.disabled = false;
  if (state.view === view && state.workspaceSeq === snapshot.viewSeq) renderOperationsView(view);
}

async function refreshOfficialSnapshot(force) {
  if (state.session.user?.role !== "admin" || state.session.mode !== "live") return;
  const previous = currentOfficialSnapshot();
  if (previous && (!force || previous.loading)) return;
  const load = {sessionSeq: state.sessionSeq, loading: true, data: previous?.data};
  officialSnapshot = load;
  renderOfficialSnapshotView();
  try {
    const data = await api("/api/operations-snapshot");
    if (!data || typeof data !== "object" || Array.isArray(data)) throw new Error("快照格式有误。");
    load.data = data;
  } catch (error) {
    load.error = error.message || "暂时无法读取 TikTok Shop 快照。";
  } finally {
    load.loading = false;
    if (load === currentOfficialSnapshot()) renderOfficialSnapshotView();
  }
}

function currentOfficialSnapshot() {
  return officialSnapshot?.sessionSeq === state.sessionSeq ? officialSnapshot : null;
}

function renderOfficialSnapshotView() {
  if (state.view === "reports" || (state.view === "orders" && Object.hasOwn(officialOrderTabs, orderDeskTab))) {
    renderOperationsView(state.view);
  }
}

function metricCards(metrics) {
  const grid = node("div", "metrics-grid");
  for (const [label, value, detail] of metrics) {
    const card = node("article", "metric-card");
    card.append(node("h2", "metric-label", label), node("strong", "metric-value", value));
    if (detail) card.append(node("p", "metric-detail", detail));
    grid.append(card);
  }
  return grid;
}

function inboxMetrics(conversations) {
  const pending = conversations.filter((entry) => entry.status === "pending").length;
  const replied = conversations.filter((entry) => entry.status === "replied").length;
  const unread = conversations.filter((entry) => entry.unread_count > 0).length;
  return [
    ["会话总数", conversations.length, "当前同步范围"],
    ["待回复会话", pending],
    ["未读会话", unread],
    ["已回复会话", replied],
  ];
}

function operationsSection(title, content) {
  const section = node("section", "dashboard-section");
  section.append(node("h2", "dashboard-heading", title), content);
  return section;
}

function operationsNotice(message) {
  return node("p", "empty", message);
}

function conversationStatus(entry) {
  const status = node("span");
  const label = {
    pending: ["pending", "待回复"],
    replied: ["active", "已回复"],
  }[entry.status] || ["", "未知"];
  fillPill(status, ...label);
  return status;
}

function operationalBuyerRows(conversations, includeAction = false) {
  return conversations.map((entry) => {
    const buyer = node("div", "orders-buyer-name");
    buyer.append(node("strong", "", entry.buyer || "TikTok Shop 买家"));
    if (includeAction && entry.preview) buyer.append(node("small", "secondary-info orders-preview", entry.preview.slice(0, 120)));
    const unread = Number.isInteger(entry.unread_count) ? entry.unread_count : "—";
    const values = [buyer, conversationStatus(entry), unread, formatDate(entry.updated_at) || "—"];
    if (includeAction) {
      const open = button("查看订单", "button small soft", () => openBuyerOrdersFor(entry, "orders"));
      open.setAttribute("aria-haspopup", "dialog");
      values.push(open);
    }
    return values;
  });
}

function homeContent(snapshot) {
  const actions = node("div", "workspace-actions");
  actions.append(
    button("进入客服会话", "button primary", () => showView("inbox")),
    button("查买家订单", "button secondary", () => showView("orders")),
  );
  if (state.session.user.role === "admin") {
    actions.append(button("管理商品知识库", "button secondary", () => showView("knowledge")));
  }
  const blocks = [];
  const entries = snapshot?.conversations;
  if (snapshot?.inboxError) blocks.push(operationsNotice(snapshot.inboxError));
  if (entries) blocks.push(metricCards(inboxMetrics(entries)));
  else if (!snapshot?.inboxError) blocks.push(operationsNotice("正在加载会话概览…"));
  blocks.push(actions);
  if (entries?.length) {
    const panel = node("div", "data-panel");
    panel.append(table(["买家", "状态", "未读消息", "最近更新（北京时间）"], operationalBuyerRows(entries.slice(0, 6))));
    blocks.push(operationsSection("最近会话", panel));
  } else if (entries) {
    blocks.push(operationsNotice("当前没有可用会话。"));
  }
  return blocks;
}

function orderBuyerContent(snapshot) {
  const blocks = [];
  if (snapshot?.inboxError) blocks.push(operationsNotice(snapshot.inboxError));
  if (!snapshot?.conversations) {
    if (!snapshot?.inboxError) blocks.push(operationsNotice("正在加载买家会话…"));
    return blocks;
  }
  const search = byId("order-buyer-search").value.trim().toLocaleLowerCase();
  const filter = byId("order-buyer-filter").value;
  const matches = snapshot.conversations.filter((entry) => {
    const buyerMatches = (entry.buyer || "").toLocaleLowerCase().includes(search);
    const followupMatches = orderDeskTab !== "followup" || entry.status === "pending";
    const statusMatches = filter === "all" || (filter === "unread" ? entry.unread_count > 0 : entry.status === filter);
    return buyerMatches && followupMatches && statusMatches;
  });
  if (!matches.length) {
    blocks.push(operationsNotice(snapshot.conversations.length ? "没有符合搜索或筛选条件的买家。" : "暂时没有买家会话。"));
    return blocks;
  }
  const results = table(
    ["买家会话", "状态", "未读消息", "最近更新（北京时间）", "订单"],
    operationalBuyerRows(matches, true),
  );
  blocks.push(results);
  return blocks;
}

function updateOrderDeskControls() {
  const isOfficial = Object.hasOwn(officialOrderTabs, orderDeskTab);
  const toolbar = byId("order-buyer-toolbar");
  if (toolbar) toolbar.hidden = isOfficial;
  const refresh = byId("refresh-order-buyers");
  refresh.textContent = isOfficial ? "重新读取快照" : "刷新会话";
  refresh.disabled = Boolean(isOfficial ? currentOfficialSnapshot()?.loading : workspaceSnapshot("orders")?.loading);
  for (const tab of document.querySelectorAll("[data-order-tab]")) {
    const selected = tab.dataset.orderTab === orderDeskTab;
    tab.setAttribute(tab.getAttribute("role") === "tab" ? "aria-selected" : "aria-pressed", String(selected));
  }
}

function selectOrderDeskTab(tab) {
  const isOfficial = Object.hasOwn(officialOrderTabs, tab);
  if (isOfficial ? state.session.user?.role !== "admin" : !["buyers", "followup"].includes(tab)) return;
  orderDeskTab = tab;
  renderOperationsView("orders");
  if (isOfficial) refreshOfficialSnapshot(false);
  else if (!workspaceSnapshot("orders")) refreshWorkspaceData("orders");
}

function platformDateRange(start, end) {
  const datePattern = /^\d{4}-\d{2}-\d{2}$/;
  return datePattern.test(start) && datePattern.test(end) ? `${start} 至 ${end} 前` : "";
}

function orderSnapshotMeta(data, rows, kind) {
  const stats = data.stats || {};
  const collected = formatDate(data.collected_at);
  const range = platformDateRange(stats.operations_window_start, stats.operations_window_end_exclusive);
  const count = stats[kind + "_total"];
  const scope = Number.isInteger(count) ? `范围内共 ${count} 条，快照载入最新 ${rows.length} 条` : `快照载入 ${rows.length} 条`;
  return [
    "TikTok Shop 官方快照",
    collected ? `采集于 ${collected}（北京时间）` : "",
    range ? `查询范围 ${range}` : "",
    scope,
  ].filter(Boolean).join(" · ");
}

function orderSnapshotRecordStatus(value) {
  return Object.hasOwn(orderDeskStatuses, value) ? orderDeskStatuses[value] : ["", value || "状态未知"];
}

function orderSnapshotTable(rows, kind) {
  const filter = orderSnapshotFilters.get(kind) || {search: "", status: ""};
  orderSnapshotFilters.set(kind, filter);
  const toolbar = node("div", "managed-toolbar");
  const searchLabel = node("label", "search managed-search");
  const search = node("input");
  search.type = "search";
  search.placeholder = "搜索订单号、申请编号或 SKU";
  search.setAttribute("aria-label", search.placeholder);
  search.value = filter.search;
  searchLabel.append(search);
  const status = node("select");
  status.setAttribute("aria-label", "按申请状态筛选");
  status.add(new Option("全部状态", ""));
  for (const value of [...new Set(rows.map((row) => row.status).filter(Boolean))].sort()) {
    status.add(new Option(orderSnapshotRecordStatus(value)[1], value));
  }
  status.value = filter.status;
  if (!status.value) filter.status = "";
  toolbar.append(searchLabel, status);
  const result = node("div");
  const sorted = [...rows].sort((a, b) => (parseDate(b.updated_at)?.valueOf() || 0) - (parseDate(a.updated_at)?.valueOf() || 0));
  const paint = () => {
    const term = filter.search.trim().toLowerCase();
    const matched = sorted.filter((row) => (!filter.status || row.status === filter.status)
      && (!term || [row.order_id, row.id, row.sku].some((value) => String(value || "").toLowerCase().includes(term))));
    if (!matched.length) {
      result.replaceChildren(operationsNotice("没有符合筛选条件的记录。"));
      return;
    }
    const records = matched.map((row) => {
      const pill = node("span");
      fillPill(pill, ...orderSnapshotRecordStatus(row.status));
      return [row.order_id || "—", row.id || "—", row.sku || "—", pill, row.reason || "—", formatDate(row.updated_at) || "—"];
    });
    result.replaceChildren(table(["订单号", "申请编号", "SKU", "平台状态", "原因", "更新（北京时间）"], records));
  };
  search.addEventListener("input", () => { filter.search = search.value; paint(); });
  status.addEventListener("change", () => { filter.status = status.value; paint(); });
  paint();
  return [toolbar, result];
}

function officialOrderContent(kind) {
  if (state.session.user?.role !== "admin") return [operationsNotice("需管理员权限查看。")];
  if (state.session.mode !== "live") return [operationsNotice("演示环境暂无 TikTok Shop 快照。")];
  const snapshot = currentOfficialSnapshot();
  const data = snapshot?.data;
  const items = [];
  if (snapshot?.error) items.push(operationsNotice(snapshot.error));
  if (!data) {
    if (!items.length) items.push(operationsNotice("正在加载 TikTok Shop 快照…"));
    return items;
  }
  if (data.failures?.[kind] || !Array.isArray(data[kind])) {
    items.push(operationsNotice(`${officialOrderTabs[kind]}快照暂不可用。`));
    return items;
  }
  const rows = data[kind];
  items.push(node("p", "buyer-orders-status muted", orderSnapshotMeta(data, rows, kind)));
  if (rows.length) items.push(...orderSnapshotTable(rows, kind));
  else items.push(operationsNotice("这个快照范围内暂无记录。"));
  return items;
}

function sendReportMetrics(entries) {
  const now = Date.now();
  const start = now - 7 * 24 * 60 * 60 * 1000;
  const recent = entries.filter((entry) => {
    const when = parseDate(entry.at)?.valueOf();
    return entry.mode === state.session.mode && when >= start && when <= now;
  });
  const count = (...statuses) => recent.filter((entry) => statuses.includes(entry.status)).length;
  const demo = state.session.mode === "demo";
  return [
    ["发送尝试", recent.length, "工作台日志 · 最近 7 天"],
    [demo ? "已模拟发送" : "已发送", demo ? count("simulated", "demo") : count("sent")],
    ["进行中或待核实", count("unknown", "pending", "sending")],
    ["已拒绝或失败", count("rejected", "failed")],
  ];
}

function reportsContent(snapshot) {
  const blocks = [];
  if (snapshot?.inboxError) blocks.push(operationsNotice(snapshot.inboxError));
  if (snapshot?.conversations) {
    blocks.push(operationsSection("会话概览", metricCards(inboxMetrics(snapshot.conversations))));
  }
  if (snapshot?.auditError) blocks.push(operationsNotice(snapshot.auditError));
  if (snapshot?.entries) blocks.push(operationsSection("近 7 天发送记录", metricCards(sendReportMetrics(snapshot.entries))));
  const official = officialSupportReport();
  if (official) blocks.push(official);
  if (!blocks.length) blocks.push(operationsNotice("正在加载报表…"));
  return blocks;
}

function officialSupportReport() {
  if (state.session.mode !== "live") return null;
  const official = currentOfficialSnapshot();
  const stats = official?.data?.stats;
  if (official?.loading && !stats) return operationsSection("TikTok Shop 官方客服表现", operationsNotice("正在加载快照…"));
  if (official?.error && !stats) return operationsSection("TikTok Shop 官方客服表现", operationsNotice(official.error));
  if (!official?.data) return null;
  if (!stats) return operationsSection("TikTok Shop 官方客服表现", operationsNotice("本次快照暂无客服表现指标。"));
  const rows = [
    ["support_session_count", "会话数", ""],
    ["response_percentage", "回复率", "%"],
    ["response_time_mins", "平均回复时长", " 分钟"],
    ["satisfaction_percentage", "满意度", "%"],
    ["conversion_rate", "转化率", "%"],
  ];
  const metrics = rows.filter(([key]) => Number.isFinite(stats[key]))
    .map(([key, label, unit]) => [label, stats[key].toLocaleString("zh-CN", {maximumFractionDigits: 2}) + unit]);
  if (!metrics.length) return operationsSection("TikTok Shop 官方客服表现", operationsNotice("本次快照暂无客服表现指标。"));
  const range = platformDateRange(stats.support_date_ge, stats.support_date_lt);
  const collected = formatDate(official.data.collected_at);
  const details = [
    range ? `统计范围 ${range}` : "",
    collected ? `采集于 ${collected}（北京时间）` : "",
  ].filter(Boolean).join(" · ");
  const body = node("div");
  if (official.error) body.append(operationsNotice(official.error));
  if (details) body.append(node("p", "muted", details));
  body.append(metricCards(metrics));
  return operationsSection("TikTok Shop 官方客服表现", body);
}

function renderOperationsView(view) {
  const [target] = workspaceDataTargets[view];
  const render = {home: homeContent, orders: orderBuyerContent, reports: reportsContent}[view];
  if (view === "orders") updateOrderDeskControls();
  const content = view === "orders" && Object.hasOwn(officialOrderTabs, orderDeskTab)
    ? officialOrderContent(orderDeskTab)
    : render(workspaceSnapshot(view));
  byId(target).replaceChildren(...content);
}

function settingsRows(rows) {
  const list = node("dl");
  for (const [key, value] of rows) {
    const row = node("div", "settings-row");
    row.append(node("dt", "settings-label", key), node("dd", "settings-value", value));
    list.append(row);
  }
  return list;
}

function workspaceAiStatus(session) {
  return {local: "本地 AI 草稿", demo: "示例草稿", unavailable: "未配置 AI 模型"}[session.ai_mode] || "状态未知";
}

function renderSettings() {
  const session = state.session;
  if (!session.user || state.view !== "settings") return;
  const modeText = session.mode === "demo" ? "演示环境" : "正式店铺";
  const sendText = !session.can_send ? "只读" : session.mode === "demo" ? "可模拟发送" : "人工确认后可发送";
  byId("settings-content").replaceChildren(settingsRows([
    ["店铺与市场", "TikTok Shop · INTERGREAT 美国店"],
    ["运行环境", modeText],
    ["AI 草稿", workspaceAiStatus(session)],
    ["消息发送", sendText],
    ["账号权限", roleLabels[session.user.role] || session.user.role],
  ]));
}

function renderAgentStatus() {
  if (!state.session.user || state.view !== "agent") return;
  byId("agent-status").replaceChildren(settingsRows([
    ["草稿模式", workspaceAiStatus(state.session)],
    ["发送流程", state.session.can_send ? "人工核对并确认" : "当前为只读"],
  ]));
}

document.addEventListener("DOMContentLoaded", () => {
  for (const [view, [, control]] of Object.entries(workspaceDataTargets)) {
    byId(control).addEventListener("click", () => refreshWorkspaceData(view, true));
  }
  for (const tab of document.querySelectorAll("[data-order-tab]")) {
    tab.addEventListener("click", () => selectOrderDeskTab(tab.dataset.orderTab));
  }
  byId("order-buyer-search").addEventListener("input", () => renderOperationsView("orders"));
  byId("order-buyer-filter").addEventListener("change", () => renderOperationsView("orders"));
});
