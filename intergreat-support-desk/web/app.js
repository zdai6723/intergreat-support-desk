"use strict";

const byId = (id) => document.getElementById(id);
const formValue = (form, name) => form.elements.namedItem(name).value;
const safeId = (id) => encodeURIComponent(id);
const all = (selector) => document.querySelectorAll(selector);
const labels = {
  home: "运营概览", inbox: "客服会话", orders: "订单工作台", tasks: "工单与跟单", knowledge: "商品知识库",
  templates: "营销话术", agent: "AI 助手", reports: "数据报表", users: "员工账号", audit: "发送记录", settings: "系统设置",
};
const staffViews = new Set(["home", "inbox", "orders", "tasks"]);
const roleLabels = {admin: "管理员", operator: "运营"};
const kindLabels = {faq: "常见问题", assembly: "安装说明", policy: "售后政策", product: "商品规格", spec: "商品规格", catalog_audit: "来源与待确认项", template: "营销话术", rule: "审核规则"};
const sourceLabels = {tiktok_shop: "TikTok Shop 官方", lingxing: "领星 ERP", history: "历史会话", catalog_review: "商品资料汇编", manual: "人工维护"};
const customerAvatarHosts = new Set(["p16-common-sign.tiktokcdn-us.com", "p19-common-sign.tiktokcdn-us.com"]);
const productStatuses = {ACTIVATE: "在售", DRAFT: "草稿", SELLER_DEACTIVATED: "卖家下架", FREEZE: "冻结", DELETED: "已移除"};
const messageRoleLabels = {CUSTOMER_SERVICE: "客服", SYSTEM: "系统", ROBOT: "机器人", SHOP: "店铺"};
const messageTypes = {IMAGE: "图片", VIDEO: "视频", ORDER_CARD: "订单卡片", PRODUCT_CARD: "商品卡片", LOGISTICS_CARD: "物流信息", RETURN_REFUND_CARD: "售后卡片"};
const orderStatuses = {
  UNPAID: "待支付", ON_HOLD: "订单暂挂", AWAITING_SHIPMENT: "待发货",
  AWAITING_COLLECTION: "待揽收", PARTIALLY_SHIPPING: "部分发货", IN_TRANSIT: "运输中",
  SHIPPED: "已发货", DELIVERED: "已送达", COMPLETED: "已完成", CANCELLED: "已取消",
};
const packageStatuses = {
  PENDING: "处理中", CREATED: "包裹已创建", SHIPPED: "已发货", PICKED_UP: "已揽收",
  IN_TRANSIT: "运输中", IN_DELIVERY: "派送中", OUT_FOR_DELIVERY: "派送中",
  DELIVERED: "已送达", DELIVERY_FAILED: "派送失败", EXCEPTION: "配送异常",
  LOST: "包裹丢失", RETURNING: "退回中", RETURNED: "已退回",
};

const state = {
  session: {},
  view: "home",
  filter: "all",
  conversations: [],
  selected: null,
  detail: null,
  detailSeq: 0,
  sessionSeq: 0,
  drafts: new Map(),
  draftInFlight: new Map(),
  editSending: false,
  knowledge: [],
  products: [],
  knowledgeLimit: 18,
  workspaceSeq: 0,
  knowledgeTab: "product",
  knowledgeEdit: null,
  userEdit: null,
  productEdit: null,
  productChoices: new Map(),
  buyerOrders: null,
  inlineProductOrder: null,
};

const dateAndTime = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const fullDateAndTime = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});
const shortDate = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", month: "numeric", day: "numeric"});
const shortTime = new Intl.DateTimeFormat("zh-CN", {timeZone: "Asia/Shanghai", hour: "2-digit", minute: "2-digit", hourCycle: "h23"});

function node(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined && text !== null) element.textContent = text;
  return element;
}

function button(label, className, action) {
  const element = node("button", className, label);
  element.type = "button";
  element.addEventListener("click", action);
  return element;
}

function parseDate(value) {
  if (!value) return null;
  const date = typeof value === "number" ? new Date(value * 1000) : new Date(value);
  return isNaN(date.valueOf()) ? null : date;
}

function formatDate(value, compact = false) {
  const date = parseDate(value);
  if (!date) return "";
  if (!compact) return dateAndTime.format(date);
  return shortDate.format(date) === shortDate.format(new Date()) ? shortTime.format(date) : shortDate.format(date);
}

function fillAvatar(element, name, imageUrl) {
  for (let tone = 0; tone < 5; tone++) element.classList.remove("tone-" + tone);
  const initials = String(name || "IG").trim();
  const score = [...initials].reduce((total, character) => total + character.codePointAt(0), 0);
  element.classList.add("tone-" + (score % 5));
  element.textContent = [...initials].slice(0, 2).join("").toUpperCase();
  element.setAttribute("aria-hidden", "true");
  const picture = shopImage(imageUrl, "avatar-photo", true);
  if (picture) element.append(picture);
}

function fillPill(element, tone, text) {
  element.className = "pill " + tone;
  element.replaceChildren(node("span", "badge-dot"), document.createTextNode(text));
}

function safeLink(value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    return (url.protocol === "https:" || url.protocol === "http:") && !url.username && !url.password ? url.href : null;
  } catch {
    return null;
  }
}

function linksToNewTab(element, url) {
  element.href = url;
  element.target = "_blank";
  element.rel = "noopener noreferrer";
  element.referrerPolicy = "no-referrer";
}

let toastTimeout;
function toast(message) {
  const element = byId("toast");
  element.textContent = message;
  element.hidden = false;
  clearTimeout(toastTimeout);
  toastTimeout = setTimeout(() => { element.hidden = true; }, 4300);
}

async function api(path, method = "GET", payload) {
  const seq = state.sessionSeq;
  const init = {method, credentials: "same-origin", headers: {Accept: "application/json"}};
  if (payload !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(payload);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch {
    throw new Error("工作台连接中断，请检查网络后重试。");
  }
  let data;
  try {
    data = await response.json();
  } catch {
    throw new Error("工作台未返回可识别的结果。");
  }
  if (!response.ok) {
    if (response.status === 401 && seq === state.sessionSeq && state.session.user && !path.startsWith("/api/login")) {
      resetSession();
      renderSession({user: null, setup_required: false});
      toast("登录已过期，请重新登录。");
    }
    const error = new Error(typeof data.error === "string" ? data.error : "操作失败。");
    error.status = response.status;
    throw error;
  }
  return data;
}

function errorBox(element, message) {
  element.textContent = message;
  element.hidden = !message;
}

function resetSession() {
  closeBuyerOrders();
  closeInlineBuyerOrders();
  clearWorkspaceData();
  clearSupportTasks();
  state.sessionSeq += 1;
  state.detailSeq += 1;
  state.view = "home";
  state.workspaceSeq += 1;
  state.filter = "all";
  state.selected = null;
  state.detail = null;
  state.inlineProductOrder = null;
  state.conversations = [];
  state.drafts.clear();
  state.draftInFlight.clear();
  state.knowledge = [];
  state.products = [];
  state.productChoices.clear();
  state.knowledgeLimit = 18;
  state.knowledgeTab = "product";
  state.editSending = false;
  byId("search-conversations").value = "";
  byId("order-buyer-search").value = "";
  byId("order-buyer-filter").value = "all";
  byId("knowledge-search").value = "";
  byId("product-status-filter").value = "all";
  byId("draft-text").value = "";
  byId("chat-messages").replaceChildren();
  byId("source-list").replaceChildren();
  byId("chat-detail").hidden = true;
  byId("chat-empty").hidden = false;
  byId("chat-empty").textContent = "选择一个会话查看消息。";
  byId("conversation-list").replaceChildren();
  for (const id of ["home-content", "order-buyers-content", "knowledge-content", "templates-content", "agent-content",
    "agent-status", "reports-content", "settings-content", "catalog-detail-content", "users-content", "audit-content"]) byId(id).replaceChildren();
  byId("toast").hidden = true;
  all("dialog[open]").forEach((dialog) => dialog.close());
  setFilter("all");
  setPane("list");
  setInboxContextTab("orders");
  renderInboxContext();
  const firstTab = document.querySelector("[data-knowledge=product]");
  all("[data-knowledge]").forEach((tab) => tab.setAttribute("aria-pressed", String(tab === firstTab)));
}

function renderSession(session) {
  state.session = session;
  const user = session.user;
  const loggedIn = Boolean(user);
  byId("auth-view").hidden = loggedIn;
  byId("app-view").hidden = !loggedIn;
  byId("auth-retry").hidden = true;
  byId("auth-demo").hidden = loggedIn || !session.preview;
  if (!user) {
    const setup = Boolean(session.setup_required);
    byId("auth-form").hidden = false;
    byId("auth-form").reset();
    byId("auth-name-field").hidden = !setup;
    byId("auth-form").elements.display_name.required = setup;
    byId("auth-title").textContent = setup ? "创建管理员账号" : "登录客服工作台";
    byId("auth-note").textContent = setup ? "首次使用，请设置工作台管理员。" : "使用你的员工账号登录。";
    byId("auth-submit").textContent = setup ? "创建并进入工作台" : "登录";
    byId("auth-password").minLength = setup ? 12 : 1;
    byId("auth-password").placeholder = setup ? "至少 12 个字符" : "";
    byId("auth-password").autocomplete = setup ? "new-password" : "current-password";
    errorBox(byId("auth-error"), "");
    return;
  }

  const name = user.display_name || user.username;
  fillAvatar(byId("user-avatar"), name);
  byId("user-name").textContent = name;
  byId("user-role").textContent = roleLabels[user.role] || user.role;
  all("[data-admin]").forEach((element) => { element.hidden = user.role !== "admin"; });
  fillPill(byId("mode-tag"), session.mode === "demo" ? "demo" : "live", session.mode === "demo" ? "演示环境" : "正式店铺");
  showView("home");
}

async function loadSession() {
  try {
    renderSession(await api("/api/session"));
  } catch (error) {
    byId("auth-note").textContent = error.message;
    byId("auth-form").hidden = true;
    byId("auth-demo").hidden = true;
    byId("auth-retry").hidden = false;
  }
}

function showView(view) {
  if (!Object.hasOwn(labels, view) || (!staffViews.has(view) && state.session.user?.role !== "admin")) return;
  if (view !== state.view) closeBuyerOrders();
  state.workspaceSeq += 1;
  state.view = view;
  byId("breadcrumb-current").textContent = labels[view];
  byId("refresh-inbox").hidden = view !== "inbox";
  for (const tab of all("[data-view]")) {
    if (tab.dataset.view === view) tab.setAttribute("aria-current", "page");
    else tab.removeAttribute("aria-current");
  }
  for (const key of Object.keys(labels)) byId("view-" + key).hidden = key !== view;
  syncInlineBuyerOrders();
  if (view === "inbox") refreshInbox();
  if (view === "home" || view === "orders" || view === "reports") refreshWorkspaceData(view);
  if (view === "tasks") refreshSupportTasks();
  if (["knowledge", "templates", "agent"].includes(view)) refreshKnowledge();
  if (view === "agent") renderAgentStatus();
  if (view === "users") refreshUsers();
  if (view === "audit") refreshAudit();
  if (view === "settings") renderSettings();
}

function setPane(pane) {
  byId("inbox-board").dataset.pane = pane;
  all("[data-pane]").forEach((element) => {
    if (element.tagName === "BUTTON") element.setAttribute("aria-pressed", String(element.dataset.pane === pane));
  });
}

function setInboxContextTab(tab) {
  for (const control of all("[data-context-tab]")) {
    const selected = control.dataset.contextTab === tab;
    control.setAttribute("aria-pressed", String(selected));
    byId(control.getAttribute("aria-controls")).hidden = !selected;
  }
  byId("context-scroll").scrollTop = 0;
}

function renderInboxContext() {
  const summary = state.conversations.find((entry) => entry.id === state.selected);
  const conversation = state.detail?.conversation;
  const buyer = conversation?.buyer || summary?.buyer;
  const avatar = byId("context-buyer-avatar");
  avatar.hidden = !buyer;
  if (buyer) fillAvatar(avatar, buyer, conversation?.avatar_url || summary?.avatar_url);
  else avatar.textContent = "";
  byId("context-buyer-name").textContent = buyer || "买家资料";
}

function currentConversationProduct() {
  const manual = state.detail?.conversation.product;
  if (manual?.sku) return manual;
  const context = inlineBuyerOrders;
  return context && orderContextIsCurrent(context) ? context.autoProduct : null;
}

function renderChatProduct() {
  const product = currentConversationProduct();
  const label = product?.source === "order" ? "自动关联" : "";
  byId("product-title").textContent = product?.title || product?.sku || "未关联商品";
  byId("product-meta").textContent = product?.sku
    ? [label, "SKU " + product.sku, product.variant].filter(Boolean).join(" · ")
    : "关联 SKU 后可引用该商品的资料";
  byId("edit-product").textContent = product?.sku ? "更改关联" : "关联商品";
}

function renderInboxProducts(order) {
  if (order !== undefined) state.inlineProductOrder = order ? {conversationId: state.selected, order} : null;
  const active = state.view === "inbox" && Boolean(state.selected);
  const binding = active ? currentConversationProduct() : null;
  const matchingOrder = active && state.inlineProductOrder?.conversationId === state.selected ? state.inlineProductOrder.order : null;
  const target = byId("inline-products");
  target.replaceChildren();
  if (!active) {
    target.append(node("p", "empty", "选择一个会话查看商品。"));
    return;
  }
  target.append(node("h3", "", "会话关联商品"));
  if (binding?.sku) {
    const card = node("article", "context-product-card");
    const label = binding.source === "order" ? "自动关联" : "";
    card.append(node("strong", "", binding.title || binding.sku),
      node("p", "muted", [label, "SKU " + binding.sku, binding.variant].filter(Boolean).join(" · ")));
    target.append(card);
  } else {
    target.append(node("p", "muted", "尚未关联商品，可在聊天区点击「关联商品」。"));
  }
  if (!matchingOrder?.items?.length) return;
  target.append(node("h3", "", "当前订单商品"));
  for (const item of matchingOrder.items) {
    target.append(createOrderItem(item, "article"));
  }
}

function setFilter(filter) {
  state.filter = filter;
  for (const chip of all("[data-filter]")) chip.setAttribute("aria-pressed", String(chip.dataset.filter === filter));
  renderConversationList();
}

function shownConversations() {
  const search = byId("search-conversations").value.trim().toLowerCase();
  return state.conversations.filter((item) => {
    const matchesSearch = !search || String(item.buyer || "").toLowerCase().includes(search);
    const matchesFilter = state.filter === "all"
      || (state.filter === "unread" ? Number(item.unread_count) > 0 : item.status === state.filter);
    return matchesSearch && matchesFilter;
  });
}

function renderConversationList() {
  const list = byId("conversation-list");
  if (list.hidden) return;
  const shown = shownConversations();
  const pendingCount = state.conversations.filter((item) => item.status === "pending").length;
  const unreadCount = state.conversations.filter((item) => Number(item.unread_count) > 0).length;
  byId("conversation-count").textContent = shown.length;
  const navUnread = byId("nav-unread");
  navUnread.hidden = unreadCount === 0;
  navUnread.textContent = unreadCount;
  for (const filter of all("[data-filter]")) {
    const filterName = filter.dataset.filter;
    if (filterName === "pending") filter.textContent = "待回复" + (pendingCount ? " " + pendingCount : "");
    if (filterName === "unread") filter.textContent = "未读" + (unreadCount ? " " + unreadCount : "");
  }
  list.replaceChildren();
  if (!shown.length) {
    list.append(node("p", "empty list-empty", state.conversations.length ? "没有符合条件的会话。" : "暂时没有会话。"));
    return;
  }

  for (const conversation of shown) {
    const label = conversation.buyer || "买家";
    const item = button("", "conversation-item", () => {
      selectConversation(conversation.id);
      setPane("chat");
    });
    if (conversation.id === state.selected) item.setAttribute("aria-current", "true");
    const avatar = node("span", "avatar");
    fillAvatar(avatar, label, conversation.avatar_url);
    const heading = node("div", "conversation-line");
    heading.append(node("strong", "", label), node("time", "", formatDate(conversation.updated_at, true)));
    const preview = node("div", "conversation-line");
    preview.append(node("p", "", conversation.preview || "暂无消息摘要"));
    if (Number(conversation.unread_count) > 0) preview.append(node("span", "unread-mark", conversation.unread_count));
    else if (conversation.status === "pending") {
      const mark = node("span", "pending-mark");
      mark.title = "待回复";
      mark.setAttribute("aria-label", "待回复");
      preview.append(mark);
    }
    const content = node("div", "conversation-data");
    content.append(heading, preview);
    item.append(avatar, content);
    list.append(item);
  }
}

async function refreshInbox() {
  const sessionSeq = state.sessionSeq;
  const control = byId("refresh-inbox");
  control.disabled = true;
  if (!state.conversations.length) byId("conversation-list").replaceChildren(node("p", "empty", "正在加载会话…"));
  try {
    const result = await api("/api/conversations");
    if (sessionSeq !== state.sessionSeq) return;
    state.conversations = result.conversations || [];
    if (!state.selected && state.conversations.length) {
      await selectConversation(state.conversations[0].id);
    } else if (state.selected && !state.conversations.some((item) => item.id === state.selected)) {
      await selectConversation(state.conversations[0]?.id || null);
    } else if (state.selected) {
      await loadDetail(state.selected);
    }
    renderConversationList();
  } catch (error) {
    if (sessionSeq !== state.sessionSeq) return;
    if (!state.conversations.length) byId("conversation-list").replaceChildren(node("p", "empty", error.message));
    else toast(error.message);
  } finally {
    control.disabled = false;
  }
}

async function selectConversation(id) {
  if (id !== state.selected) {
    closeBuyerOrders();
    state.selected = id;
    state.detail = null;
    setInboxContextTab("orders");
    byId("confirm-send").checked = false;
    byId("chat-empty").textContent = id ? "正在加载消息…" : "选择一个会话查看消息。";
    renderChat();
    renderDraft();
  }
  renderConversationList();
  if (id) await loadDetail(id);
}

async function loadDetail(id) {
  const seq = ++state.detailSeq;
  try {
    const result = await api("/api/conversations/" + safeId(id));
    if (state.selected !== id || state.detailSeq !== seq) return false;
    const lastMessage = latestMessageId();
    state.detail = {
      conversation: result.conversation,
      messages: result.messages || [],
    };
    reconcileUnknownDraft(id, state.detail.messages);
    if (lastMessage !== latestMessageId()) byId("confirm-send").checked = false;
    renderChat();
    renderDraft();
    return true;
  } catch (error) {
    if (state.selected !== id || state.detailSeq !== seq) return false;
    if (!state.detail) byId("chat-empty").textContent = error.message;
    else toast(error.message);
    return false;
  }
}

function renderChat() {
  const detail = state.detail;
  renderInboxContext();
  syncInlineBuyerOrders();
  renderInboxProducts();
  byId("chat-empty").hidden = Boolean(detail);
  byId("chat-detail").hidden = !detail;
  if (!detail) return;
  const conversation = detail.conversation || {};
  const label = conversation.buyer || "买家";
  fillAvatar(byId("buyer-avatar"), label, conversation.avatar_url);
  byId("buyer-name").textContent = label;
  byId("buyer-context").textContent = "TikTok Shop 买家 · 北京时间";
  const replied = conversation.status === "replied";
  fillPill(byId("conversation-state"), replied ? "replied" : "pending", replied ? "已回复" : "待回复");
  renderChatProduct();

  const list = byId("chat-messages");
  list.replaceChildren();
  if (!detail.messages.length) list.append(node("p", "empty", "这个会话暂无可显示的消息。"));
  for (const message of detail.messages) {
    const own = message.role === "CUSTOMER_SERVICE" || message.role === "SHOP" || message.role === "ROBOT";
    const system = message.role === "SYSTEM";
    const type = system ? "system" : own ? "own" : "";
    const displayRole = message.role === "BUYER" ? label : messageRoleLabels[message.role] || "消息";
    const article = node("article", "message " + type);
    const messageTime = formatDate(message.time);
    const content = message.text || messageTypes[message.type] || "此消息类型没有可显示的文本";
    article.append(node("div", "message-meta", [displayRole, messageTime].filter(Boolean).join(" · ")), node("p", "message-text", content));
    list.append(article);
  }
  list.scrollTop = list.scrollHeight;
}

function currentDraft() {
  return state.drafts.get(state.selected);
}

function latestMessageId() {
  return state.detail?.messages.at(-1)?.id || "";
}

function draftForEdit() {
  if (!state.selected || !state.detail) return null;
  let draft = currentDraft();
  if (!draft) {
    draft = {text: "", sources: [], expected: latestMessageId()};
    state.drafts.set(state.selected, draft);
  }
  return draft;
}

function updateDraftControls() {
  const text = byId("draft-text").value;
  const draft = currentDraft();
  const session = state.session;
  const hasConversation = Boolean(state.detail);
  const working = state.draftInFlight.get(state.selected);
  const validDraft = draft && draft.expected === latestMessageId();
  const inputLocked = !hasConversation || Boolean(working) || state.editSending || Boolean(draft?.unknown);
  const canSend = session.can_send && hasConversation && state.detail.conversation.can_send !== false
    && latestMessageId() && validDraft && Boolean(text.trim()) && !inputLocked;
  byId("generate-draft").disabled = inputLocked || session.ai_mode === "unavailable";
  byId("generate-label").textContent = working === "generate" ? "正在生成…" : session.ai_mode === "demo" ? "生成示例回复" : "生成 AI 草稿";
  const translate = byId("translate-draft");
  translate.disabled = inputLocked || session.ai_mode !== "local" || !text.trim();
  translate.textContent = working === "translate" ? "正在翻译…" : "翻成英文";
  byId("restore-draft").hidden = draft?.beforeTranslation === undefined;
  byId("restore-draft").disabled = inputLocked;
  byId("draft-text").disabled = inputLocked;
  byId("draft-size").textContent = text.length + " / 2000";
  byId("confirm-send").disabled = !canSend;
  if (!canSend) byId("confirm-send").checked = false;
  byId("send-reply").disabled = !canSend || !byId("confirm-send").checked;
  byId("send-reply").textContent = state.editSending ? "正在发送…" : session.mode === "demo" ? "模拟发送" : "确认发送";
  const status = byId("draft-error");
  status.textContent = draft?.unknown
    ? "发送结果待核实，请刷新会话或查看发送记录。"
    : draft?.reason || (draft?.text && !validDraft ? "会话有新消息，请重新核对并编辑草稿。" : "");

  if (session.mode === "demo") byId("send-note").textContent = "演示发送会写入模拟会话。";
  else if (!session.can_send) byId("send-note").textContent = "当前为只读，请联系管理员。";
  else if (state.detail?.conversation.can_send === false) byId("send-note").textContent = "此会话目前无法发送回复。";
  else if (hasConversation && !text.trim()) byId("send-note").textContent = "填写回复后，即可勾选核对。";
  else byId("send-note").textContent = "";
}

function renderDraft() {
  const draft = currentDraft();
  byId("draft-text").value = draft?.text || "";
  const modes = {
    local: "引用知识库 · 人工审核",
    demo: "示例生成 · 人工审核",
    unavailable: "AI 未配置，可手动编辑",
  };
  byId("draft-mode").textContent = modes[state.session.ai_mode] || "人工审核";
  const list = byId("source-list");
  list.replaceChildren();
  const references = draft?.sources || [];
  byId("source-count").hidden = !references.length;
  byId("source-count").textContent = references.length;
  if (!references.length) list.append(node("p", "", "生成草稿后显示本次引用的商品资料。"));
  for (const reference of references) {
    const url = safeLink(reference.url);
    const row = node(url ? "a" : "div", "source-card");
    if (url) linksToNewTab(row, url);
    row.append(node("strong", "", reference.title), node("small", "", reference.sku ? "SKU " + reference.sku : "店铺知识"));
    list.append(row);
  }
  updateDraftControls();
}

async function generateDraft() {
  const id = state.selected;
  if (!id || !state.detail || state.draftInFlight.has(id) || currentDraft()?.unknown) return;
  const seq = state.sessionSeq;
  const expected = latestMessageId();
  state.draftInFlight.set(id, "generate");
  byId("confirm-send").checked = false;
  updateDraftControls();
  try {
    const response = await api("/api/conversations/" + safeId(id) + "/draft", "POST", {});
    if (state.sessionSeq !== seq) return;
    state.drafts.set(id, {text: response.text || "", sources: response.sources || [], reason: response.reason, expected});
  } catch (error) {
    if (state.sessionSeq !== seq) return;
    toast(error.message);
  } finally {
    if (state.sessionSeq === seq) {
      state.draftInFlight.delete(id);
      if (state.selected === id) renderDraft();
    }
  }
}

async function translateDraft() {
  const id = state.selected;
  const draft = currentDraft();
  if (!id || !draft || byId("translate-draft").disabled) return;
  const seq = state.sessionSeq;
  const original = draft.text;
  const expected = draft.expected;
  state.draftInFlight.set(id, "translate");
  byId("confirm-send").checked = false;
  updateDraftControls();
  try {
    const {text} = await api("/api/translate", "POST", {text: original});
    if (state.sessionSeq !== seq || state.drafts.get(id) !== draft
        || draft.text !== original || draft.expected !== expected) return;
    if (typeof text !== "string" || !text.trim() || text.length > Number(byId("draft-text").maxLength)) {
      throw new Error("翻译未返回可用的英文，请重试。");
    }
    if (text !== original) {
      draft.beforeTranslation = original;
      draft.text = text;
      draft.reason = "";
      delete draft.request_id;
    }
  } catch (error) {
    if (state.sessionSeq === seq && state.selected === id) toast(error.message);
  } finally {
    if (state.sessionSeq === seq) {
      state.draftInFlight.delete(id);
      if (state.selected === id) renderDraft();
    }
  }
}

function restoreDraftText() {
  const draft = currentDraft();
  if (draft?.beforeTranslation === undefined || byId("restore-draft").disabled) return;
  draft.text = draft.beforeTranslation;
  draft.reason = "";
  delete draft.beforeTranslation;
  delete draft.request_id;
  byId("confirm-send").checked = false;
  renderDraft();
}

function requestId() {
  if (globalThis.crypto?.randomUUID) return crypto.randomUUID();
  const numbers = crypto.getRandomValues(new Uint8Array(16));
  numbers[6] = numbers[6] & 15 | 64;
  numbers[8] = numbers[8] & 63 | 128;
  const hex = Array.from(numbers, (value) => value.toString(16).padStart(2, "0")).join("");
  return [hex.slice(0, 8), hex.slice(8, 12), hex.slice(12, 16), hex.slice(16, 20), hex.slice(20)].join("-");
}

function reconcileUnknownDraft(id, messages) {
  const draft = state.drafts.get(id);
  if (!draft?.unknown) return;
  const index = messages.findIndex((message) => message.id === draft.expected);
  if (index < 0) return;
  const matched = messages.slice(index + 1).some((message) =>
    (message.role === "CUSTOMER_SERVICE" || message.role === "SHOP") && message.text === draft.sentText);
  if (matched) {
    state.drafts.delete(id);
    toast("已在会话中核对这条回复。");
  }
}

async function sendReply() {
  const id = state.selected;
  const draft = currentDraft();
  if (state.editSending || byId("send-reply").disabled || !draft || !id) return;
  const text = byId("draft-text").value.trim();
  const expected = latestMessageId();
  const seq = state.sessionSeq;
  draft.request_id ||= requestId();
  const sendId = draft.request_id;
  state.editSending = true;
  byId("confirm-send").checked = false;
  updateDraftControls();
  try {
    const result = await api("/api/conversations/" + safeId(id) + "/send", "POST", {
      text, request_id: sendId, confirmed: true, expected_message_id: expected,
    });
    if (state.sessionSeq !== seq) return;
    if (!result.message_id) throw new Error("服务器未返回消息 ID，请查看发送记录。");
    state.drafts.delete(id);
    toast(state.session.mode === "demo" ? "模拟回复已加入会话。" : "回复已发送。");
    await refreshInbox();
  } catch (error) {
    if (state.sessionSeq !== seq) return;
    draft.reason = error.message;
    const confirmAgain = error.status === 409
      && /会话已有新消息|已被拒绝|已被使用/.test(error.message);
    draft.unknown = !error.status || error.status >= 500 || (error.status === 409 && !confirmAgain);
    if (draft.unknown) draft.sentText = text;
    else delete draft.request_id;
    toast(error.message);
    if (draft.unknown || confirmAgain) await refreshInbox();
  } finally {
    if (state.sessionSeq === seq) {
      state.editSending = false;
      renderDraft();
    }
  }
}

function table(headers, rows) {
  const root = node("table");
  const header = node("thead");
  const headerRow = node("tr");
  for (const title of headers) {
    const th = node("th", "", title);
    th.scope = "col";
    headerRow.append(th);
  }
  header.append(headerRow);
  const body = node("tbody");
  for (const values of rows) {
    const row = node("tr");
    for (const value of values) {
      const cell = node("td");
      if (value instanceof Node) cell.append(value);
      else cell.textContent = value ?? "";
      row.append(cell);
    }
    body.append(row);
  }
  root.append(header, body);
  return root;
}

function formPending(form, pending) {
  form.querySelector("button[type=submit]").disabled = pending;
}

function formError(form, message) {
  errorBox(form.querySelector("[data-form-error]"), message);
}

function openKnowledge(item, product) {
  state.knowledgeEdit = item?.id || null;
  const form = byId("knowledge-form");
  const isReview = Boolean(item?.needs_review);
  const needsAnswer = isReview && item.source === "history";
  const contextKind = state.view === "templates" ? "template" : state.view === "agent" ? "rule" : "faq";
  const isInternal = ["template", "rule"].includes(contextKind);
  const kind = needsAnswer ? "faq" : item?.kind === "product" ? "spec" : item?.kind || contextKind;
  form.reset();
  const fieldLabel = isInternal ? kindLabels[contextKind] : "资料";
  byId("knowledge-dialog-title").textContent = needsAnswer ? "核实并填写答案"
    : isReview ? "审核资料草稿" : (item ? "编辑" : "新建") + fieldLabel;
  form.elements.title.value = item?.title || "";
  form.elements.sku.value = item?.sku || "";
  form.elements.product_id.value = item?.product_id || product?.id || "";
  const kindSelect = form.elements.kind;
  kindSelect.querySelector("[data-imported-kind]")?.remove();
  if (![...kindSelect.options].some((option) => option.value === kind)) {
    const imported = new Option(kindLabels[kind] || kind, kind);
    imported.dataset.importedKind = "true";
    kindSelect.add(imported);
  }
  kindSelect.value = kind;
  form.elements.body.value = needsAnswer ? "" : item?.body || "";
  form.elements.body.required = isReview || isInternal;
  form.elements.url.value = item?.url || "";
  form.elements.active.checked = isReview || item?.active !== false;
  byId("knowledge-product-fields").hidden = isInternal;
  byId("knowledge-reviewed-field").hidden = !isReview;
  form.elements.reviewed.required = isReview;
  const note = byId("knowledge-editor-note");
  note.textContent = kind === "catalog_audit" ? "仅供内部核对。客服 AI 不会引用这项资料。"
    : needsAnswer ? "请根据官方资料或已核实的内部资料填写答案。"
    : isReview ? "请核对商品、适用规格与回复内容。确认后才会启用。" : product?.title || "";
  note.hidden = !note.textContent;
  formError(form, "");
  byId("knowledge-dialog").showModal();
}

function knowledgeCard(item) {
  const card = node("article", "knowledge-card");
  const status = node("span");
  fillPill(status, item.needs_review ? "pending" : item.active ? "active" : "",
    item.needs_review ? "待核实" : item.active ? "已启用" : "已停用");
  const meta = node("div", "knowledge-card-meta");
  meta.append(node("span", "pill", kindLabels[item.kind] || item.kind), status,
    node("span", "pill", sourceLabels[item.source] || sourceLabels.manual));
  if (item.sku) meta.append(node("span", "pill", item.sku));
  if (item.source === "history" && item.source_count) meta.append(node("span", "pill", item.source_count + " 条会话"));
  const actions = node("div", "row-actions");
  const action = item.needs_review ? (item.source === "history" ? "核实并填写答案" : "审核草稿") : "编辑";
  actions.append(button(action, "button small secondary", () => {
    const catalog = byId("catalog-detail-dialog");
    if (catalog.open) catalog.close();
    openKnowledge(item);
  }));
  const url = safeLink(item.url);
  if (url) {
    const anchor = node("a", "", "打开资料来源");
    linksToNewTab(anchor, url);
    actions.append(anchor);
  }
  if (item.kind === "template" && item.active && item.body) {
    actions.append(button("复制话术", "button small soft", async () => {
      try {
        await navigator.clipboard.writeText(item.body);
        toast("话术已复制。");
      } catch {
        toast("无法访问剪贴板。可在编辑窗口选中文字复制。");
      }
    }));
  }
  card.append(node("h3", "", item.title), meta, node("p", "knowledge-summary", item.body), actions);
  return card;
}

function knowledgeGrid(items, emptyMessage) {
  if (!items.length) return node("p", "empty", emptyMessage);
  const grid = node("div", "knowledge-grid");
  grid.append(...items.map(knowledgeCard));
  return grid;
}

function productMatchItems(product, skuOwners) {
  const eligible = new Set(product.skus.map(({sku}) => sku).filter((sku) => skuOwners.get(sku) === 1));
  return state.knowledge.filter((item) => !["template", "rule"].includes(item.kind)
    && (item.product_id === product.id || (!item.product_id && eligible.has(item.sku))));
}

function shopImage(value, className, avatar = false) {
  const url = safeLink(value);
  if (!url) return null;
  const parsed = new URL(url);
  const allowedHost = avatar ? customerAvatarHosts.has(parsed.hostname) : parsed.hostname.endsWith(".ttcdn-us.com");
  if (parsed.protocol !== "https:" || parsed.port || !allowedHost) return null;
  const image = node("img", className);
  image.alt = "";
  image.loading = "lazy";
  image.decoding = "async";
  image.referrerPolicy = "no-referrer";
  image.addEventListener("error", () => image.remove(), {once: true});
  image.src = parsed.href;
  return image;
}

function catalogImage(product) {
  return shopImage(product.image_url, "catalog-photo");
}

function showCatalogDetail(product, items) {
  byId("catalog-detail-title").textContent = product.title;
  byId("catalog-detail-meta").textContent = (productStatuses[product.status] || product.status || "状态未知")
    + " · 商品 ID " + product.id;
  const content = byId("catalog-detail-content");
  const actions = node("div", "catalog-detail-actions");
  actions.append(button("＋ 添加商品资料", "button small primary", () => {
    byId("catalog-detail-dialog").close();
    openKnowledge(null, product);
  }));
  const productUrl = safeLink(product.url);
  if (productUrl) {
    const link = node("a", "button small secondary", "查看商品");
    linksToNewTab(link, productUrl);
    actions.append(link);
  }
  const variants = product.skus.map(({sku, variant}) => [sku, variant || "—"]);
  content.replaceChildren(actions);
  if (variants.length) {
    const panel = node("section", "data-panel catalog-variants");
    panel.append(table(["商品 SKU", "规格"], variants));
    content.append(panel);
  }
  content.append(knowledgeGrid(items, "该档案暂无商品知识。"));
  byId("catalog-detail-dialog").showModal();
}

function catalogCard(product, items) {
  const card = node("article", "catalog-card");
  const body = node("div", "catalog-card-body");
  const thumbnail = catalogImage(product);
  if (thumbnail) body.append(thumbnail);
  const info = node("div", "catalog-card-info");
  const status = node("span");
  fillPill(status, product.status === "ACTIVATE" ? "active" : "", productStatuses[product.status] || product.status || "状态未知");
  const codes = node("div", "catalog-skus");
  for (const {sku} of product.skus.slice(0, 4)) codes.append(node("span", "pill", sku));
  if (product.skus.length > 4) codes.append(node("span", "pill", "+" + (product.skus.length - 4)));
  info.append(node("h3", "", product.title), node("p", "muted", "商品 ID " + product.id), codes);
  body.append(info);
  const footer = node("div", "catalog-card-footer");
  const confirmed = items.filter((item) => item.active && !item.needs_review).length;
  const pending = items.filter((item) => item.needs_review).length;
  const counts = node("span", "muted", confirmed + " 条资料" + (pending ? " · " + pending + " 条待核实" : ""));
  const open = button("查看档案", "button small secondary", () => showCatalogDetail(product, items));
  open.setAttribute("aria-label", "查看档案 " + product.title);
  footer.append(status, counts, open);
  card.append(body, footer);
  return card;
}

function renderKnowledge() {
  const content = byId("knowledge-content");
  const query = byId("knowledge-search").value.trim().toLowerCase();
  const status = byId("product-status-filter");
  status.hidden = state.knowledgeTab !== "product";
  const items = state.knowledge.filter((item) => !["template", "rule"].includes(item.kind));
  const filteredItems = items.filter((item) => [item.title, item.sku, item.body, sourceLabels[item.source]]
    .some((value) => value?.toLowerCase().includes(query)));
  if (state.knowledgeTab === "shop" || state.knowledgeTab === "review") {
    const rows = filteredItems.filter((item) => state.knowledgeTab === "review"
      ? item.needs_review : !item.product_id && !item.sku && !item.needs_review);
    if (state.knowledgeTab === "review" && rows.length) {
      content.replaceChildren(node("p", "catalog-result", "共 " + rows.length + " 条待核实"),
        knowledgeGrid(rows.slice(0, state.knowledgeLimit), "当前分类没有匹配的资料。"));
      if (rows.length > state.knowledgeLimit) {
        content.append(button("显示更多资料", "button secondary", () => {
          state.knowledgeLimit += 18;
          renderKnowledge();
        }));
      }
    } else {
      content.replaceChildren(knowledgeGrid(rows, "当前分类没有匹配的资料。"));
    }
    return;
  }

  const counts = new Map();
  for (const {skus} of state.products) {
    for (const {sku} of new Map(skus.map((variant) => [variant.sku, variant])).values()) {
      counts.set(sku, (counts.get(sku) || 0) + 1);
    }
  }
  const matchingItems = new Set(filteredItems);
  const products = state.products.map((product) => ({product, knowledge: productMatchItems(product, counts)}))
    .filter(({product, knowledge}) => (status.value === "all" || product.status === status.value)
      && ([product.title, product.id, ...product.skus.map(({sku}) => sku)]
        .some((value) => value?.toLowerCase().includes(query)) || knowledge.some((item) => matchingItems.has(item))));
  const legacy = status.value === "all" ? filteredItems.filter((item) => item.sku && !item.product_id
    && !counts.has(item.sku) && !item.needs_review) : [];
  if (!products.length && !legacy.length) {
    content.replaceChildren(node("p", "empty", "未找到符合条件的商品档案。"));
    return;
  }
  const grid = node("div", "catalog-grid");
  for (const {product, knowledge} of products.slice(0, state.knowledgeLimit)) grid.append(catalogCard(product, knowledge));
  content.replaceChildren();
  if (products.length) {
    content.append(node("p", "catalog-result", "共 " + products.length + " 个商品"), grid);
    if (products.length > state.knowledgeLimit) {
      const more = button("显示更多商品", "button secondary", () => {
        state.knowledgeLimit += 18;
        renderKnowledge();
        const next = content.querySelectorAll(".catalog-card button")[state.knowledgeLimit - 18];
        next?.focus();
      });
      content.append(more);
    }
  }
  if (legacy.length) {
    content.append(node("h2", "catalog-result", "按 SKU 保存的资料"), knowledgeGrid(legacy, ""));
  }
}

function renderKnowledgeView(view) {
  if (view === "knowledge") return renderKnowledge();
  const isTemplate = view === "templates";
  if (!isTemplate) renderAgentStatus();
  const target = byId(isTemplate ? "templates-content" : "agent-content");
  const items = state.knowledge.filter((item) => item.kind === (isTemplate ? "template" : "rule"));
  target.replaceChildren(knowledgeGrid(items, isTemplate ? "还没有营销话术。" : "还没有自定义审核规则。"));
}

async function refreshKnowledge() {
  const seq = state.workspaceSeq;
  const view = state.view;
  const target = byId(view + "-content");
  target.replaceChildren(node("p", "empty", "正在加载…"));
  try {
    const [data, catalog] = await Promise.all([api("/api/knowledge"),
      view === "knowledge" ? api("/api/products") : Promise.resolve(null)]);
    if (seq !== state.workspaceSeq) return;
    state.knowledge = data.items || [];
    if (catalog) state.products = catalog.products || [];
    renderKnowledgeView(view);
  } catch (error) {
    if (seq === state.workspaceSeq) target.replaceChildren(node("p", "empty", error.message));
  }
}

function openUser(item) {
  const form = byId("user-form");
  state.userEdit = item?.id || null;
  form.reset();
  byId("user-dialog-title").textContent = item ? "重设 " + (item.display_name || item.username) + " 的密码" : "新建员工账号";
  byId("new-user-fields").hidden = Boolean(item);
  form.elements.display_name.required = !item;
  form.elements.username.required = !item;
  formError(form, "");
  byId("user-dialog").showModal();
}

async function toggleUser(item) {
  if (String(item.id) === String(state.session.user.id)) return;
  const displayName = item.display_name || item.username;
  if (!window.confirm(item.active ? "停用 " + displayName + " 的工作台账号？" : "恢复 " + displayName + " 的工作台账号？")) return;
  try {
    await api("/api/users/" + safeId(item.id), "PATCH", {active: !item.active});
    toast(item.active ? "账号已停用。" : "账号已启用。");
    await refreshUsers();
  } catch (error) {
    toast(error.message);
  }
}

async function refreshUsers() {
  const seq = state.sessionSeq;
  const target = byId("users-content");
  target.replaceChildren(node("p", "empty", "正在加载员工账号…"));
  try {
    const result = await api("/api/users");
    if (seq !== state.sessionSeq) return;
    const rows = (result.users || []).map((item) => {
      const name = node("div");
      name.append(node("strong", "", item.display_name), node("small", "secondary-info", item.username));
      const status = node("span");
      fillPill(status, item.active ? "active" : "", item.active ? "已启用" : "已停用");
      const actions = node("div", "row-actions");
      const self = String(item.id) === String(state.session.user.id);
      actions.append(button("重设密码", "button small secondary", () => openUser(item)));
      if (!self) actions.append(button(item.active ? "停用" : "启用", "button small secondary", () => toggleUser(item)));
      return [name, roleLabels[item.role] || item.role, status, actions];
    });
    target.replaceChildren(rows.length
      ? table(["员工", "权限", "状态", "操作"], rows)
      : node("p", "empty", "暂无员工账号。"));
  } catch (error) {
    if (seq === state.sessionSeq) target.replaceChildren(node("p", "empty", error.message));
  }
}

const auditStatuses = {
  sent: ["active", "已发送"],
  demo: ["demo", "已模拟"],
  simulated: ["demo", "已模拟"],
  failed: ["failed", "失败"],
  unknown: ["pending", "待核实"],
  sending: ["pending", "发送中"],
  pending: ["pending", "发送中"],
  rejected: ["failed", "已拒绝"],
  stale: ["pending", "会话已更新"],
};

async function refreshAudit() {
  const target = byId("audit-content");
  const seq = state.sessionSeq;
  target.replaceChildren(node("p", "empty", "正在加载发送记录…"));
  try {
    const data = await api("/api/audit");
    if (seq !== state.sessionSeq) return;
    const rows = (data.entries || []).map((item) => {
      const status = node("span");
      fillPill(status, ...(auditStatuses[item.status] || ["", item.status || "未记录"]));
      return [formatDate(item.at), item.actor, item.buyer || item.conversation_id, node("div", "audit-text", item.text), status, item.message_id || "—"];
    });
    target.replaceChildren(rows.length
      ? table(["时间（北京）", "操作人", "买家", "发送内容", "结果", "消息 ID"], rows)
      : node("p", "empty", "暂无发送记录。"));
  } catch (error) {
    if (seq === state.sessionSeq) target.replaceChildren(node("p", "empty", error.message));
  }
}

function filterProductChoices(preferred) {
  const form = byId("product-form");
  const select = form.elements.sku;
  const query = byId("product-lookup-search").value.trim().toLowerCase();
  const selected = preferred ?? select.value;
  select.replaceChildren(new Option("未关联", ""));
  for (const [key, item] of state.productChoices) {
    const label = [item.sku, item.title, item.variant].filter(Boolean).join(" · ");
    if (key === selected || label.toLowerCase().includes(query)) select.add(new Option(label, key));
  }
  select.value = [...select.options].some((option) => option.value === selected) ? selected : "";
}

async function openProduct() {
  const id = state.selected;
  if (!id || !state.detail) return;
  const session = state.sessionSeq;
  const form = byId("product-form");
  const current = currentConversationProduct();
  state.productEdit = null;
  state.productChoices = new Map();
  form.reset();
  filterProductChoices("");
  formError(form, "");
  byId("product-dialog-note").textContent = "正在读取商品档案…";
  formPending(form, true);
  byId("product-dialog").showModal();
  try {
    const [catalog, knowledge] = await Promise.all([api("/api/products"), api("/api/knowledge")]);
    if (!byId("product-dialog").open || state.selected !== id || state.sessionSeq !== session) return;
    const products = state.productChoices;
    const catalogSkus = new Set();
    for (const product of catalog.products || []) {
      if (product.status === "DRAFT" && product.id !== current?.product_id) continue;
      for (const variant of product.skus) {
        const key = JSON.stringify([product.id, variant.sku]);
        products.set(key, {...variant, title: product.title, product_id: product.id});
        catalogSkus.add(variant.sku);
      }
    }
    for (const item of knowledge.items || []) {
      if (!item.sku || !item.active || item.product_id || catalogSkus.has(item.sku)) continue;
      const key = JSON.stringify(["", item.sku]);
      if (!products.has(key)) products.set(key, {sku: item.sku, title: item.title, product_id: ""});
    }
    const currentKey = current?.sku ? JSON.stringify([current.product_id || "", current.sku]) : "";
    const matches = [...products].filter(([, item]) => item.sku === current?.sku);
    const preferred = products.has(currentKey) ? currentKey : matches.length === 1 ? matches[0][0] : "";
    filterProductChoices(preferred);
    form.elements.title.value = (current?.title || "").slice(0, 160);
    form.elements.variant.value = current?.variant || "";
    byId("product-dialog-note").textContent = products.size
      ? "选择当前买家的实际型号和规格。"
      : "没有可关联的商品。请联系管理员维护资料。";
    state.productEdit = id;
  } catch (error) {
    if (byId("product-dialog").open && state.sessionSeq === session) formError(form, error.message);
  } finally {
    if (byId("product-dialog").open && state.sessionSeq === session) formPending(form, false);
  }
}

let inlineBuyerOrders = null;
const pendingOrderQueries = new Map();

function orderContextIsCurrent(context) {
  if (context.sessionSeq !== state.sessionSeq || context.source !== state.view) return false;
  if (context.inline) return inlineBuyerOrders === context && context.conversationId === state.selected;
  return state.buyerOrders === context && byId("buyer-orders-dialog").open
    && (context.source === "orders" || context.conversationId === state.selected);
}

function buyerOrderContext(conversationId, source, inline = false) {
  return {
    conversationId, source, inline, sessionSeq: state.sessionSeq,
    loading: false, data: null, selectedOrder: null, autoProduct: null, tracking: new Map(),
  };
}

function buyerOrderElements(context) {
  if (context.inline) return {
    status: byId("inline-orders-status"), content: byId("inline-orders-content"),
    picker: byId("inline-order-picker"), select: byId("inline-order-select"),
    refresh: byId("refresh-inline-orders"),
  };
  return {
    status: byId("buyer-orders-status"), content: byId("buyer-orders-content"),
    picker: byId("buyer-order-picker"), select: byId("buyer-order-select"),
    refresh: byId("refresh-buyer-orders"),
  };
}

function closeInlineBuyerOrders() {
  inlineBuyerOrders = null;
  const {status, content, picker, select, refresh} = buyerOrderElements({inline: true});
  status.classList.remove("loading");
  status.replaceChildren(node("p", "", "选择一个会话查看买家订单。"));
  content.replaceChildren();
  picker.hidden = true;
  select.replaceChildren();
  refresh.disabled = true;
  renderInboxProducts(null);
}

function syncInlineBuyerOrders() {
  if (!state.session.user || state.view !== "inbox" || !state.selected) {
    if (inlineBuyerOrders) closeInlineBuyerOrders();
    return;
  }
  if (inlineBuyerOrders && orderContextIsCurrent(inlineBuyerOrders)) return;
  inlineBuyerOrders = buyerOrderContext(state.selected, "inbox", true);
  loadBuyerOrders(inlineBuyerOrders);
}

function refreshInlineBuyerOrders() {
  if (inlineBuyerOrders) loadBuyerOrders(inlineBuyerOrders);
}

function selectInlineOrder(event) {
  const context = inlineBuyerOrders;
  if (!context || !orderContextIsCurrent(context) || context.loading) return;
  const identifier = event.target.value;
  if (!context.data?.orders?.some((order) => order.id === identifier)) return;
  context.selectedOrder = identifier;
  renderBuyerOrders(context);
}

function readOrderQuery(context, path) {
  // Switching A → B → A while A is loading should reuse A's in-flight query.
  const key = `${context.sessionSeq}:${path}`;
  const pending = pendingOrderQueries.get(key);
  if (pending) return pending;
  const request = api(path).finally(() => pendingOrderQueries.delete(key));
  pendingOrderQueries.set(key, request);
  return request;
}

function clearBuyerOrders() {
  state.buyerOrders = null;
  byId("buyer-orders-buyer").textContent = "";
  byId("buyer-orders-status").textContent = "";
  byId("buyer-orders-content").replaceChildren();
  byId("buyer-order-select").replaceChildren();
}

function closeBuyerOrders() {
  const dialog = byId("buyer-orders-dialog");
  if (dialog.open) dialog.close();
  clearBuyerOrders();
}

function openBuyerOrdersFor(conversation, source) {
  const dialog = byId("buyer-orders-dialog");
  if (dialog.open || !conversation?.id || state.view !== source) return;
  const context = buyerOrderContext(conversation.id, source);
  state.buyerOrders = context;
  byId("buyer-orders-buyer").textContent = conversation.buyer || "TikTok Shop 买家";
  dialog.showModal();
  loadBuyerOrders(context);
}

async function loadBuyerOrders(context) {
  if (!orderContextIsCurrent(context) || context.loading) return;
  context.loading = true;
  context.data = null;
  if (!context.inline) context.tracking.clear();
  renderBuyerOrders(context);
  const path = "/api/conversations/" + safeId(context.conversationId) + "/orders";
  try {
    const data = await readOrderQuery(context, path);
    if (!orderContextIsCurrent(context)) return;
    context.data = data;
    if (context.inline) syncBuyerOrderProduct(context, data.auto_product || null);
    const orders = data.orders || [];
    const orderIds = new Set(orders.map((order) => order.id));
    for (const key of context.tracking.keys()) {
      if (!orderIds.has(key)) context.tracking.delete(key);
    }
    if (!orderIds.has(context.selectedOrder)) {
      context.selectedOrder = orders[0]?.id || null;
    }
  } catch (error) {
    if (!orderContextIsCurrent(context)) return;
    context.data = {state: error.status === 403 ? "permission_required" : "unavailable", note: error.message};
    if (context.inline) syncBuyerOrderProduct(context, null);
  } finally {
    if (orderContextIsCurrent(context)) {
      context.loading = false;
      renderBuyerOrders(context);
    }
  }
}

function syncBuyerOrderProduct(context, product) {
  const previous = context.autoProduct;
  context.autoProduct = product;
  if (!state.detail || state.detail.conversation.product?.sku) return;
  const changed = previous?.sku !== product?.sku || previous?.product_id !== product?.product_id;
  const draft = currentDraft();
  if (previous && changed && draft?.sources?.length) {
    draft.sources = [];
    draft.reason = "关联商品已更新，请重新核对草稿。";
    draft.expected = "";
    byId("confirm-send").checked = false;
    renderDraft();
  }
  renderChatProduct();
}

function buyerOrderStatus(context, orders) {
  if (context.loading) return "正在查询买家订单…";
  const data = context.data || {};
  if (data.state === "permission_required") return "订单接口权限待开通";
  if (data.state === "no_buyer") return "暂时无法核对这个会话的买家身份。";
  if (data.state !== "ready") return "暂时无法读取买家订单，请刷新重试。";
  const windowLabel = Number.isInteger(data.window_days) ? "近 " + data.window_days + " 天" : "";
  if (!orders.length) return windowLabel + "未查到买家订单。";
  if (orders.some((order) => order.reference === true)) {
    const summary = "已找到 " + orders.length + " 笔订单，含会话卡片。";
    return data.more ? summary + "平台还有未显示的结果。" : summary;
  }
  if (data.more) return "当前显示 " + orders.length + " 笔" + windowLabel + "订单，平台还有未显示的结果。";
  return "查到 " + windowLabel + "订单 " + orders.length + " 笔。";
}

function addOrderFacts(section, fields) {
  const facts = node("dl", "buyer-order-facts");
  for (const [label, value, valueClass] of fields) {
    if (!value) continue;
    const fact = node("div", "buyer-order-fact");
    fact.append(node("dt", "", label), node("dd", valueClass, value));
    facts.append(fact);
  }
  if (facts.childElementCount) section.append(facts);
}

function createOrderOverview(order) {
  const overview = node("section", "buyer-order-section buyer-order-overview");
  const heading = node("div", "buyer-order-heading");
  const identity = node("div", "buyer-order-identity");
  identity.append(node("span", "buyer-order-kicker", "订单号"), node("h3", "", order.id));
  heading.append(identity);
  const tags = node("div", "buyer-order-tags");
  if (order.reference === true) tags.append(node("span", "pill", "会话订单卡片"));
  const label = orderStatuses[order.status] || order.status;
  if (label) {
    const done = order.status === "DELIVERED" || order.status === "COMPLETED";
    const tone = done ? "active" : order.status === "CANCELLED" ? "failed" : "pending";
    const pill = node("span");
    fillPill(pill, tone, label);
    tags.append(pill);
  }
  if (tags.childElementCount) heading.append(tags);
  overview.append(heading);
  addOrderFacts(overview, [
    ["下单时间（北京）", formatDate(order.created_at)],
    ["订单更新（北京）", formatDate(order.updated_at)],
  ]);
  return overview;
}

function createOrderPayment(payment) {
  const section = node("section", "buyer-order-section buyer-order-payment");
  section.append(node("h3", "", "付款信息"));
  const paidAt = parseDate(payment.paid_at);
  addOrderFacts(section, [
    ["买家实付金额", payment.amount && payment.currency ? payment.amount + " " + payment.currency : "平台未返回"],
    ["付款方式", payment.method || "平台未返回"],
    ["付款时间（北京）", paidAt ? fullDateAndTime.format(paidAt) : "平台未返回"],
  ]);
  return section;
}

function createOrderItem(item, tag = "li") {
  const line = node(tag, "buyer-order-line");
  const thumbnail = node("span", "buyer-order-thumbnail");
  thumbnail.setAttribute("aria-hidden", "true");
  const image = shopImage(item.image_url, "buyer-order-image");
  if (image) thumbnail.append(image);
  const info = node("div", "buyer-order-item-info");
  const name = node("strong", "buyer-order-item-title", item.name || item.sku || "商品");
  name.title = name.textContent;
  info.append(name);
  if (item.variant) info.append(node("p", "buyer-order-variant", "规格 " + item.variant));
  if (item.sku) info.append(node("p", "buyer-order-sku", "SKU " + item.sku));
  line.append(thumbnail, info);
  if (Number.isInteger(item.quantity) && item.quantity > 0) {
    line.append(node("span", "buyer-order-quantity", "数量 " + item.quantity));
  }
  return line;
}

function createOrderItems(items) {
  const section = node("section", "buyer-order-section buyer-order-items");
  section.append(node("h3", "", "商品明细"));
  if (!items.length) {
    section.append(node("p", "", "暂无商品明细。"));
    return section;
  }
  const products = node("ul", "buyer-order-results");
  for (const item of items) products.append(createOrderItem(item));
  section.append(products);
  return section;
}

function createPackageList(packages, showEvents) {
  const list = node("ul", "buyer-order-results");
  for (const [index, parcel] of packages.entries()) {
    const row = node("li", "buyer-order-package");
    const header = node("div", "buyer-order-package-head");
    header.append(node("strong", "", "包裹 " + (parcel.id || index + 1)));
    const status = packageStatuses[parcel.status] || orderStatuses[parcel.status] || parcel.status;
    if (status) header.append(node("span", "buyer-order-package-status", status));
    row.append(header);
    addOrderFacts(row, [
      ["承运商", parcel.carrier], ["运单号", parcel.tracking_number, "buyer-order-tracking-number"],
      ["最新进度", parcel.latest_event], ["进度时间（北京）", formatDate(parcel.latest_event_at)],
    ]);
    if (showEvents && parcel.events?.length) {
      const events = node("ol", "buyer-order-events");
      events.setAttribute("aria-label", "物流轨迹");
      events.setAttribute("role", "list");
      for (const event of parcel.events) {
        const item = node("li", "", event.description || "物流更新");
        const happened = formatDate(event.at);
        if (happened) {
          const time = node("time", "", happened);
          time.dateTime = event.at;
          item.append(time);
        }
        events.append(item);
      }
      row.append(events);
    }
    list.append(row);
  }
  return list;
}

function createOrderLogistics(context, order) {
  const section = node("section", "buyer-order-section buyer-order-logistics");
  const head = node("div", "buyer-order-track-head");
  const tracking = context.tracking.get(order.id);
  const query = button(tracking && !tracking.loading ? "刷新轨迹" : "查询物流轨迹", "button small soft buyer-order-track-button",
    () => loadBuyerOrderTracking(context, order.id));
  query.disabled = Boolean(tracking?.loading);
  head.append(node("h3", "", "物流信息"), query);
  section.append(head);
  const tracked = tracking?.state === "ready" ? tracking.packages || [] : [];
  const untracked = (order.packages || []).filter((original) => !tracked.some((parcel) =>
    (original.id && original.id === parcel.id)
    || (original.tracking_number && original.tracking_number === parcel.tracking_number)));
  const packages = [...tracked, ...untracked];
  section.append(packages.length ? createPackageList(packages, tracked.length > 0)
    : node("p", "", "订单暂未返回包裹信息。"));
  const result = node("div", "buyer-order-track-result");
  result.setAttribute("role", "status");
  if (tracking?.loading) {
    result.append(node("p", "", "正在查询物流轨迹…"));
  } else if (tracking?.note) {
    result.append(node("p", "", tracking.note));
  } else if (tracking && !tracked.length) {
    const messages = {
      ready: "平台暂未返回物流轨迹。",
      permission_required: "物流轨迹接口权限待开通。",
      not_found: "暂时找不到这笔订单的物流轨迹。",
      unavailable: "暂时无法读取物流轨迹，请重试。",
    };
    result.append(node("p", "", messages[tracking.state] || messages.unavailable));
  }
  section.append(result);
  return section;
}

async function loadBuyerOrderTracking(context, orderId) {
  if (!orderContextIsCurrent(context) || context.selectedOrder !== orderId || context.loading
      || context.tracking.get(orderId)?.loading) return;
  const pending = {loading: true};
  context.tracking.set(orderId, pending);
  renderBuyerOrders(context);
  const path = "/api/conversations/" + safeId(context.conversationId) + "/orders/" + safeId(orderId) + "/tracking";
  let tracking;
  try {
    tracking = await readOrderQuery(context, path);
  } catch (error) {
    tracking = {state: error.status === 403 ? "permission_required" : "unavailable", note: error.message};
  }
  if (!orderContextIsCurrent(context) || context.tracking.get(orderId) !== pending) return;
  context.tracking.set(orderId, tracking);
  if (context.selectedOrder === orderId) renderBuyerOrders(context);
}

function createOrderCardReferences(references) {
  const section = node("section", "buyer-order-section");
  const list = node("ul", "buyer-order-references");
  for (const code of references) list.append(node("li", "", code));
  section.append(node("h3", "", "会话中的订单卡片"), list);
  return section;
}

function renderBuyerOrders(context) {
  if (!orderContextIsCurrent(context)) return;
  const data = context.data || {};
  const orders = data.orders || [];
  const {status, content, picker, select, refresh} = buyerOrderElements(context);
  refresh.disabled = context.loading;
  picker.hidden = orders.length < 2;
  select.replaceChildren();
  if (orders.length > 1) {
    for (const order of orders) {
      const sourceLabel = order.reference === true ? "会话订单卡片" : "";
      const date = context.inline ? "" : formatDate(order.created_at);
      const label = [order.id, orderStatuses[order.status] || order.status, date, sourceLabel]
        .filter(Boolean).join(" · ");
      select.add(new Option(label, order.id));
    }
    select.value = context.selectedOrder;
  }
  status.classList.toggle("loading", context.loading);
  status.replaceChildren(node("p", "", buyerOrderStatus(context, orders)));
  if (data.note) status.append(node("p", "", data.note));
  content.replaceChildren();
  const selected = orders.find((order) => order.id === context.selectedOrder);
  if (selected) {
    content.append(createOrderOverview(selected), createOrderItems(selected.items || []));
    if (selected.payment) content.append(createOrderPayment(selected.payment));
    content.append(createOrderLogistics(context, selected));
  }
  const verifiedReferences = (data.order_references || []).filter((reference) => orders.some((order) => order.id === reference));
  if (verifiedReferences.length) content.append(createOrderCardReferences(verifiedReferences));
  if (context.inline) renderInboxProducts(selected || null);
}

for (const tab of all("[data-view]")) tab.addEventListener("click", () => showView(tab.dataset.view));
for (const tab of all("button[data-pane]")) tab.addEventListener("click", () => setPane(tab.dataset.pane));
for (const tab of all("[data-filter]")) tab.addEventListener("click", () => setFilter(tab.dataset.filter));
for (const tab of all("[data-knowledge]")) tab.addEventListener("click", () => {
  state.knowledgeTab = tab.dataset.knowledge;
  state.knowledgeLimit = 18;
  for (const item of all("[data-knowledge]")) item.setAttribute("aria-pressed", String(item === tab));
  renderKnowledge();
});
byId("knowledge-search").addEventListener("input", () => {
  state.knowledgeLimit = 18;
  renderKnowledge();
});
byId("product-status-filter").addEventListener("change", () => {
  state.knowledgeLimit = 18;
  renderKnowledge();
});
for (const control of all("[data-close]")) control.addEventListener("click", () => control.closest("dialog").close());

byId("auth-retry").addEventListener("click", loadSession);
byId("auth-demo").addEventListener("click", async (event) => {
  const button = event.currentTarget;
  button.disabled = true;
  errorBox(byId("auth-error"), "");
  try {
    renderSession(await api("/api/preview-login", "POST", {}));
  } catch (error) {
    errorBox(byId("auth-error"), error.message);
  } finally {
    button.disabled = false;
  }
});
byId("refresh-inbox").addEventListener("click", refreshInbox);
byId("refresh-audit").addEventListener("click", refreshAudit);
byId("search-conversations").addEventListener("input", renderConversationList);
byId("generate-draft").addEventListener("click", generateDraft);
byId("translate-draft").addEventListener("click", translateDraft);
byId("restore-draft").addEventListener("click", restoreDraftText);
byId("confirm-send").addEventListener("change", updateDraftControls);
byId("send-reply").addEventListener("click", sendReply);
byId("add-knowledge").addEventListener("click", () => openKnowledge(null));
byId("add-template").addEventListener("click", () => openKnowledge(null));
byId("add-rule").addEventListener("click", () => openKnowledge(null));
byId("add-user").addEventListener("click", () => openUser(null));
byId("edit-product").addEventListener("click", openProduct);
for (const tab of all("[data-context-tab]")) {
  tab.addEventListener("click", () => setInboxContextTab(tab.dataset.contextTab));
}
byId("view-buyer-orders").addEventListener("click", () => {
  setInboxContextTab("orders");
  setPane("orders");
});
byId("refresh-inline-orders").addEventListener("click", refreshInlineBuyerOrders);
byId("inline-order-select").addEventListener("change", selectInlineOrder);
byId("buyer-orders-dialog").addEventListener("close", () => {
  if (!byId("buyer-orders-dialog").open) clearBuyerOrders();
});
byId("refresh-buyer-orders").addEventListener("click", () => {
  if (state.buyerOrders) loadBuyerOrders(state.buyerOrders);
});
byId("buyer-order-select").addEventListener("change", (event) => {
  const context = state.buyerOrders;
  if (!context || !orderContextIsCurrent(context)) return;
  if (!context.data?.orders?.some((order) => order.id === event.target.value)) return;
  context.selectedOrder = event.target.value;
  renderBuyerOrders(context);
});
const productForm = byId("product-form");
byId("product-lookup-search").addEventListener("input", () => filterProductChoices());
productForm.elements.sku.addEventListener("change", () => {
  const item = state.productChoices.get(productForm.elements.sku.value);
  productForm.elements.title.value = (item?.title || "").slice(0, 160);
  productForm.elements.variant.value = (item?.variant || "").slice(0, 160);
});

byId("draft-text").addEventListener("input", (event) => {
  const draft = draftForEdit();
  if (!draft) return;
  draft.text = event.target.value;
  if (!draft.unknown) {
    draft.expected = latestMessageId();
    draft.reason = "";
    delete draft.beforeTranslation;
    delete draft.request_id;
  }
  byId("confirm-send").checked = false;
  updateDraftControls();
});

byId("auth-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const setup = state.session.setup_required;
  const payload = {username: formValue(form, "username").trim(), password: formValue(form, "password")};
  if (setup) payload.display_name = formValue(form, "display_name").trim();
  const authError = byId("auth-error");
  errorBox(authError, "");
  formPending(form, true);
  try {
    await api(setup ? "/api/setup" : "/api/login", "POST", payload);
    form.reset();
    await loadSession();
  } catch (error) {
    errorBox(authError, error.message);
  } finally {
    formPending(form, false);
  }
});

byId("logout").addEventListener("click", async () => {
  try {
    await api("/api/logout", "POST", {});
    resetSession();
    await loadSession();
  } catch (error) {
    toast(error.message);
  }
});

byId("knowledge-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const id = state.knowledgeEdit;
  const payload = {};
  for (const field of ["title", "sku", "kind", "body", "url", "product_id"]) payload[field] = formValue(form, field).trim();
  payload.active = form.elements.active.checked;
  payload.reviewed = form.elements.reviewed.checked;
  if (!payload.body && !payload.url) {
    formError(form, "请填写资料正文或链接。");
    return;
  }
  formPending(form, true);
  formError(form, "");
  try {
    await api(id ? "/api/knowledge/" + safeId(id) : "/api/knowledge", id ? "PUT" : "POST", payload);
    byId("knowledge-dialog").close();
    if (state.view === "knowledge" && state.knowledgeTab !== "review") {
      state.knowledgeTab = payload.sku || payload.product_id ? "product" : "shop";
    }
    for (const tab of all("[data-knowledge]")) tab.setAttribute("aria-pressed", String(tab.dataset.knowledge === state.knowledgeTab));
    toast("资料已保存。");
    await refreshKnowledge();
  } catch (error) {
    formError(form, error.message);
  } finally {
    formPending(form, false);
  }
});

byId("user-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const id = state.userEdit;
  const payload = {password: formValue(form, "password")};
  if (!id) for (const field of ["display_name", "username", "role"]) payload[field] = formValue(form, field).trim();
  formPending(form, true);
  formError(form, "");
  try {
    await api(id ? "/api/users/" + safeId(id) : "/api/users", id ? "PATCH" : "POST", payload);
    form.reset();
    byId("user-dialog").close();
    toast(id ? "密码已重设。" : "账号已创建。");
    await refreshUsers();
  } catch (error) {
    formError(form, error.message);
  } finally {
    formPending(form, false);
  }
});

byId("product-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const id = state.productEdit;
  if (!id) return;
  const choice = state.productChoices.get(formValue(form, "sku"));
  const sku = choice?.sku || "";
  const title = formValue(form, "title").trim();
  formPending(form, true);
  formError(form, "");
  try {
    await api("/api/conversations/" + safeId(id) + "/product", "PUT", {
      sku, product_id: choice?.product_id || "", title, variant: formValue(form, "variant").trim(),
    });
    byId("product-dialog").close();
    const draft = state.drafts.get(id);
    if (draft) {
      draft.sources = [];
      draft.reason = "关联商品已更改，请复核草稿。";
      draft.expected = "";
    }
    byId("confirm-send").checked = false;
    toast(sku ? "商品已关联。" : "商品关联已解除。");
    if (state.selected === id) {
      await loadDetail(id);
      if (!sku) refreshInlineBuyerOrders();
    }
  } catch (error) {
    formError(form, error.message);
  } finally {
    formPending(form, false);
  }
});

loadSession();
