// EVE资产管理器前端：零构建 ES Module SPA。
// 表头/筛选项/汇总维度全部由服务端元数据驱动（/api/schema/columns/assets 等）。

const state = {
  me: null,
  columns: [],
  visibleColumns: [],
  settings: {},
  facets: { categories: [], groups: [], techs: [], locations: [], owners: [] },
  characterId: "",
  q: "",
  category: "",
  tech: [], // 装备档次：Faction / Deadspace / Officer / Tech II ...
  collapse: true, // 折叠舰船/容器里的子项
  locationId: "",
  mode: "sell_avg",
  sort: "value",
  order: "desc",
  page: 1,
  pageSize: 50,
  total: 0,
  summaryDim: "category",
  trendDays: 30,
  trend: null,
  walletDays: 30,
  health: {},
  charRows: [],
  contractFilter: "active",
  loading: false,
  // 技能面板：当前选中的组（同一时刻只有一个）、是否连未吸收技能一起列、搜索词
  skillGroup: "",
  skillShowAll: false,
  skillQuery: "",
  skillGroups: [],
  skillRows: [],
  skillQueue: [],
  skillUnabsorbed: [],
  skillGroupRows: null,   // { group, rows } 当前组的完整目录缓存
  skillGroupSeq: 0,
};

const $ = (id) => document.getElementById(id);

// ---------- 工具 ----------
const NUM_KEYS = new Set(["quantity", "volume_total", "unit_price", "value", "security", "depth"]);

function fmtNum(v) {
  const n = Number(v || 0);
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return n.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

function fmtInt(v) {
  return Number(v || 0).toLocaleString("zh-CN");
}

function fmtSec(v) {
  if (v === null || v === undefined) return "";
  const n = Number(v);
  return n.toFixed(2);
}

async function api(path, options = {}) {
  const scope = state.loading && (!options.method || options.method === "GET")
    ? refreshSignature() : null;
  const resp = await fetch(path, { credentials: "same-origin", ...options });
  if (resp.status === 401) {
    // 401 分两种：没登录，和「在别处登录被顶下线」。
    // 后端把原因写在 detail 里，透出来用户才知道发生了什么。
    let detail = "";
    try {
      const body = await resp.json();
      detail = typeof body.detail === "string" ? body.detail : "";
    } catch (_) {
      /* 没 body 就按默认处理 */
    }
    showLogin(detail && detail !== "未登录或会话已失效" ? detail : "");
    throw new Error(detail || "unauthorized");
  }
  if (!resp.ok) {
    let detail = resp.statusText;
    try {
      const body = await resp.json();
      if (Array.isArray(body.detail)) {
        // FastAPI 校验错误：[{loc:["query","page"], msg:"..."}] → "page: 必须 ≥ 1"
        detail = body.detail
          .map((d) => `${(d.loc || []).slice(1).join(".") || "参数"}: ${d.msg || ""}`)
          .join("；");
      } else if (body.detail) {
        detail = body.detail;
      } else if (body?.error?.message) {
        detail = body.error.message;
      } else {
        detail = JSON.stringify(body).slice(0, 200);
      }
    } catch (_) {
      /* 非 JSON 响应，保留 statusText */
    }
    throw new Error(`${resp.status} ${detail}`);
  }
  const body = await resp.json();
  if (scope !== null && scope !== refreshSignature()) {
    const error = new Error("stale refresh");
    error.staleRefresh = true;
    throw error;
  }
  return body;
}

// ---------- 登录 ----------
function showLogin(hint = "") {
  $("loginBar").hidden = false;
  $("app").hidden = true;
  $("charCards").hidden = true;
  $("btnAddCharacter").hidden = true;
  // 演示登录按钮按需创建：没创建过就没有可隐藏的元素
  const mockBtn = $("btnMockLogin");
  if (mockBtn) mockBtn.hidden = true;
  if (hint) $("loginHint").textContent = hint;
  setEmailHint("");
}

/**
 * 未登录时探测一下后端状态，把提示写得更具体。
 * 真实 ESI 模式下直接引导去授权；Mock 模式下额外提示可以用 /auth/mock。
 */
async function probeLoginOptions() {
  try {
    const health = await api("/healthz");
    state.health = health;
    // Mock 模式下提示可以用演示数据；真实模式由 loadEmailStatus 的卡片说明负责，
    // 这里不再写「未登录 · …」，否则卡片里会冒出两行重复的状态文字
    if (health.mock_mode) setEmailHint("Mock 模式：也可以直接用演示数据登录", "");
    // 后端开了 MOCK_MODE 才生成「演示登录」；生产环境连按钮都不会出现
    if (health.mock_mode) ensureMockLoginButton();
  } catch (_) {
    /* 探测失败就按默认显示 */
  }
}

/**
 * 演示登录按钮：**按需创建**，不在 index.html 里。
 *
 * 生产（MOCK_MODE=0）后端不注册 /auth/mock，页面也不会渲染这个入口——
 * 否则任何人打开首页都能看到一个「演示登录」按钮，哪怕点了没用。
 */
function ensureMockLoginButton() {
  if ($("btnMockLogin")) return;
  // 挂到卡片底部（切换区后面），不然会飘在卡片外面破坏居中布局
  const host = document.querySelector("#emailForm .login-switch") || $("loginBar");
  if (!host) return;
  const btn = document.createElement("button");
  btn.id = "btnMockLogin";
  btn.type = "button";
  btn.className = "btn ghost tiny";
  btn.style.marginLeft = "6px";
  btn.title = "用演示数据登录（不需要 EVE 授权）";
  btn.textContent = "演示登录";
  btn.addEventListener("click", () =>
    doMockLogin().catch((err) => pushLog("error", String(err.message || err)))
  );
  host.appendChild(btn);
}

/**
 * 演示登录：POST /auth/mock 建一个本地会话，然后重载页面走正常 boot。
 *
 * 只在后端 MOCK_MODE=1 时可用（否则 403）。它跟真实授权的区别仅仅是
 * 不经过 EVE SSO——会话、设备绑定、角色过滤走的都是同一套代码，所以
 * 本地点出来的界面和线上一致。
 */
async function doMockLogin() {
  const btn = $("btnMockLogin");
  if (btn) btn.disabled = true;
  try {
    await api("/auth/mock", { method: "POST" });
    // 会话是 cookie，重载后由 boot() 重新拉 /api/me，比手工补状态干净
    if (typeof location.reload === "function") location.reload();
  } catch (err) {
    if (btn) btn.disabled = false;
    $("loginHint").textContent = `演示登录失败：${err.message || err}`;
  }
}

async function doLogout() {
  await api("/auth/logout", { method: "POST" });
  state.me = null;
  $("btnAddCharacter").hidden = true;
  showLogin();
}

// ---------- 邮箱账号（角色隔离的边界） ----------
// 一个邮箱 = 一套角色视图：同一个邮箱在任何设备登录都看到同样的号；
// 不同邮箱互相看不见，也抢不走对方授权过的角色。
let emailMode = "login"; // login | register

// 前端还没有改密界面（后端接口在，只是没做入口），登录/注册成功后统一提醒一次
const PASSWORD_NOTICE = "暂无修改密码功能，请记住你的账号和密码";

function setEmailHint(text, kind = "") {
  const hint = $("emailHint");
  if (!hint) return;
  hint.textContent = text || "";
  hint.className = "login-hint" + (kind ? ` ${kind}` : "");
}

function setEmailMode(mode) {
  emailMode = mode === "register" ? "register" : "login";
  const isRegister = emailMode === "register";
  const minLen = state.emailMinLen || 8;

  const title = $("loginTitle");
  const sub = $("loginSub");
  const submit = $("btnEmailSubmit");
  const switchHint = $("loginSwitchHint");
  const toggle = $("btnEmailMode");
  const pwd = $("passwordInput");

  if (title) title.textContent = isRegister ? "创建账号" : "登录";
  if (sub) {
    sub.textContent = isRegister
      ? "一个邮箱就是一套角色视图。注册后回到页面，点「＋ 添加角色」授权 EVE 角色。"
      : "同一个邮箱在任何设备登录，看到的都是同一套角色。";
  }
  if (submit) submit.textContent = isRegister ? "注册并登录" : "登录";
  if (switchHint) switchHint.textContent = isRegister ? "已经有账号了？" : "还没有账号？";
  if (toggle) toggle.textContent = isRegister ? "返回登录" : "立即注册";
  if (pwd) {
    // 一律 new-password：登录模式下用 current-password 会被浏览器当场自动填充，
    // 用户看到的就是「输入框里带着默认值」
    pwd.autocomplete = "new-password";
    pwd.minLength = isRegister ? minLen : 1;
    pwd.placeholder = isRegister ? `至少 ${minLen} 位` : "密码";
  }
  setEmailHint("");
}

async function submitEmailForm(ev) {
  if (ev) ev.preventDefault();
  const email = ($("emailInput")?.value || "").trim();
  const password = $("passwordInput")?.value || "";
  if (!email || !password) {
    setEmailHint("邮箱和密码都要填", "bad");
    ($("emailInput") || $("passwordInput"))?.focus();
    return;
  }
  const minLen = state.emailMinLen || 8;
  if (emailMode === "register" && password.length < minLen) {
    setEmailHint(`密码至少要 ${minLen} 位`, "bad");
    $("passwordInput")?.focus();
    return;
  }
  const submit = $("btnEmailSubmit");
  const idleLabel = emailMode === "login" ? "登录" : "注册并登录";
  if (submit) {
    submit.disabled = true;
    submit.textContent = emailMode === "login" ? "登录中…" : "创建中…";
  }
  setEmailHint("");
  try {
    const path = emailMode === "login" ? "/auth/email/login" : "/auth/email/register";
    // 不用 api()：它把 401 一律当「会话失效」跳登录页，这里要拿到后端原话
    const resp = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ email, password }),
    });
    let body = {};
    try {
      body = await resp.json();
    } catch (_) {
      /* 非 JSON */
    }
    if (!resp.ok) {
      setEmailHint(body.detail ? String(body.detail) : `${resp.status} 操作失败`, "bad");
      if (resp.status === 401) $("passwordInput")?.focus();
      return;
    }
    const who = body.email || email;
    const adopted = body.adopted
      ? `（已接管历史账号的 ${body.adopted_characters || 0} 个角色）`
      : "";
    setEmailHint(`已登录 ${who}${adopted}`, "ok");
    // 用站内弹窗（和删除确认、明细弹窗同一套 .modal 样式），原生 alert 太突兀。
    // showModal 返回 Promise：用户点「我记住了」之后才 resolve，接着才进主界面。
    await showModal({
      title: emailMode === "register" ? "账号已创建" : "登录成功",
      html: `<p>${escapeHtml(PASSWORD_NOTICE)}</p>
             <p class="modal-account">${escapeHtml(who)}</p>`,
      confirmText: "我记住了",
      cancelText: "",
    });
    if (typeof location.reload === "function") location.reload();
  } catch (err) {
    setEmailHint(String(err.message || err), "bad");
  } finally {
    if (submit) {
      submit.disabled = false;
      submit.textContent = idleLabel;
    }
  }
}

let credentialsCleared = false;

function clearCredentialFields() {
  for (const id of ["emailInput", "passwordInput"]) {
    const el = $(id);
    if (el) el.value = "";
  }
}

/**
 * 清掉浏览器自动填进来的「默认值」。
 *
 * 典型场景：Chrome 把上次登录的站点地址/旧密码直接填进框里（我这边实测邮箱框
 * 被填成 `https://eve-toolsbot.com`），用户以为那是默认值。input 已经设了
 * autocomplete=off，但 Chrome 不一定听；渲染后是异步填充的，所以清两次。
 * 只在页面初始化时清一次，登录失败重试时不会把用户刚输入的内容抹掉。
 */
function clearAutofilledCredentials() {
  if (credentialsCleared) return;
  credentialsCleared = true;
  clearCredentialFields();
  setTimeout(clearCredentialFields, 60);
  setTimeout(clearCredentialFields, 300);
}

async function loadEmailStatus() {
  clearAutofilledCredentials();
  try {
    const body = await fetch("/auth/email/status", { credentials: "same-origin" }).then((r) => r.json());
    const data = body.data || {};
    state.emailMinLen = data.password_min_len || 8;
    state.signupOpen = !!data.signup_open;
    state.esiConfigured = !!data.esi_configured;

    // 没开放注册就没什么可切换的，把入口收掉，免得点了只报错
    const toggle = $("btnEmailMode");
    if (toggle) toggle.hidden = !state.signupOpen;
    const switchHint = $("loginSwitchHint");
    if (switchHint) switchHint.hidden = !state.signupOpen;

    if (!data.email_accounts && state.signupOpen) {
      // 全新实例：直接把表单切到「创建账号」，省得用户先登录再发现没有账号
      setEmailMode("register");
      setEmailHint("首次使用：填邮箱和密码创建第一个账号", "");
      return;
    }
    setEmailMode(emailMode);
    if (!data.email_accounts) {
      setEmailHint("还没有账号，需要管理员在服务器上创建", "");
    } else if (!state.esiConfigured) {
      setEmailHint("未配置 ESI，登录后暂时拿不到角色数据", "");
    }
  } catch (_) {
    /* 探测失败不影响手动填表 */
  }
}

function togglePasswordVisible() {
  const pwd = $("passwordInput");
  const btn = $("btnTogglePwd");
  if (!pwd || !btn) return;
  const show = pwd.type === "password";
  pwd.type = show ? "text" : "password";
  btn.textContent = show ? "隐藏" : "显示";
  btn.title = show ? "隐藏密码" : "显示密码";
}

// ---------- 启动 ----------
async function boot() {
  const params = new URLSearchParams(location.search);
  const loginError = params.get("login_error");
  const focusCharacter = params.get("character");

  try {
    state.me = await api("/api/me");
  } catch (_) {
    showLogin(loginError ? `登录失败：${loginError}` : "");
    await probeLoginOptions();
    await loadEmailStatus();
  }

  // 授权回调带回 ?character=<pk>：直接聚焦刚登录的那个号。
  // 多角色时按净值排序，不聚焦的话用户登录小号却看到大号排在最前面，
  // 会以为登错了。
  if (focusCharacter) {
    const exists = (state.me?.characters || []).some(
      (c) => String(c.id) === String(focusCharacter)
    );
    if (exists) {
      state.characterId = String(focusCharacter);
      pushLog("ok", `已登录角色：${state.me.characters.find((c) => String(c.id) === String(focusCharacter)).name}`);
    }
    // 清掉地址栏参数，刷新后不该再聚焦一次
    const url = new URL(location.href);
    url.searchParams.delete("character");
    url.searchParams.delete("login_error");
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  } else if (loginError) {
    const url = new URL(location.href);
    url.searchParams.delete("login_error");
    history.replaceState(null, "", url.pathname + url.search + url.hash);
  }

  if (!state.me) return;
  $("loginBar").hidden = true;
  $("app").hidden = false;
  $("btnLogout").hidden = false;
  $("btnDevices").hidden = false;
  // 已登录时顶部显示「＋ 添加角色」，走同一个 /auth/login（会再授权一个角色）
  $("btnAddCharacter").hidden = !state.me.esi_configured;
  // 账号标识放最前面：邮箱就是角色隔离的边界，用户得先看清自己是谁
  const who = state.me.email || state.me.display_name;
  $("brandSub").textContent = state.me.mock_mode
    ? `${who} · 演示模式（Mock 数据，未连接 ESI）`
    : `${who} · 已连接 ESI · ${state.me.characters.length} 个角色`;

  // 「＋ 添加角色」是唯一进 EVE 授权的入口（登录页不再放 EVE 登录按钮：
  // 角色必须挂在某个邮箱账号下，先授权会变成没人认领的孤儿）
  $("btnAddCharacter").hidden = !state.me.esi_configured;
  if (!state.me.esi_configured && state.me.characters.length === 0) {
    $("loginHint").textContent = "未配置 ESI_CLIENT_ID/SECRET，暂时拿不到角色数据。";
  }

  state.columns = await api("/api/schema/columns/assets");
  await loadSettings(); // 先拿界面偏好，才有 visibleColumns
  await loadPriceModes();
  await loadPriceHealth();
  await loadViews();
  await loadHealth();
  await loadFacets();
  await loadAiStatus();
  renderOwnerSelect();
  renderHead();
  bindStickyLayout(); // 顶栏 / 角色卡的悬浮定位
  bindSideNav(); // 侧边导航
  await refresh();
  if (!state.me.characters.length) {
    pushLog("warn", "还没有角色，点「更新数据」或先载入演示数据。");
  }
}

function renderOwnerSelect() {
  const select = $("ownerSelect");
  const characters = state.me?.characters || [];
  select.innerHTML = "";
  const all = document.createElement("option");
  all.value = "";
  all.textContent = `全部（${characters.length}）`;
  select.appendChild(all);
  const health = state.health || {};
  for (const c of characters) {
    const opt = document.createElement("option");
    opt.value = String(c.id);
    const h = health[c.id];
    // 有角色出问题时在名字后面标一下，多角色时不用挨个点开看
    const mark = h === "broken" ? " ⛔" : h === "degraded" ? " ⚠" : "";
    opt.textContent = `${c.name} · ${fmtInt(c.asset_count)} 项${mark}`;
    if (h === "degraded" || h === "broken") opt.title = "这个角色有任务失败，点开看日志";
    select.appendChild(opt);
  }
  select.value = state.characterId;
}

/** 拉各角色健康状态，喂给角色下拉做标记。失败就当全都正常。 */
async function loadHealth() {
  try {
    const body = await api("/api/characters/health");
    const map = {};
    for (const row of body.data || []) map[row.character_id] = row.health;
    state.health = map;
  } catch (_) {
    state.health = {};
  }
}

// ---------- 元数据 ----------
async function loadPriceModes() {
  const sel = $("priceMode");
  try {
    const body = await api("/api/meta/price-modes");
    sel.innerHTML = "";
    for (const m of body.data) {
      const opt = document.createElement("option");
      opt.value = m.key;
      opt.textContent = m.label;
      sel.appendChild(opt);
    }
    if (!body.data.some((m) => m.key === state.mode)) state.mode = body.default;
  } catch (_) {
    // 元数据拿不到就退回最小集合，别让下拉空着
    sel.innerHTML = '<option value="sell_avg">卖价均值</option><option value="sell_max">卖价最高</option>';
  }
  sel.value = state.mode;
}

async function loadPriceHealth() {
  try {
    const body = await api("/api/prices/status");
    state.priceHealth = body.data;
    const d = body.data;
    if (!d || !d.rows) {
      $("brandSub").textContent += " · 尚无市场价，全部按底价估值";
      return;
    }
    const age = d.age_seconds;
    const ageText = age === null || age === undefined
      ? "未知"
      : age < 3600 ? `${Math.round(age / 60)} 分钟前` : `${(age / 3600).toFixed(1)} 小时前`;
    $("brandSub").textContent += ` · 市价更新于 ${ageText}${d.stale ? "（已过期）" : ""}`;
  } catch (_) {
    /* 价格状态拿不到不影响主流程 */
  }
}

async function loadFacets() {
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  try {
    const body = await api("/api/assets/facets?" + params.toString());
    state.facets = body.data;
  } catch (_) {
    state.facets = { categories: [], groups: [], locations: [], owners: [] };
  }
  renderCategoryList();
  renderLocationSelect();
  renderTechSelect();
}

function renderCategoryList() {
  const ul = $("categoryList");
  ul.innerHTML = "";
  const items = [{ value: "", label: "全部类别", count: state.total }, ...state.facets.categories.slice(0, 14)];
  for (const item of items) {
    const li = document.createElement("li");
    if ((item.value || "") === state.category) li.classList.add("active");
    li.innerHTML = `<span>${escapeHtml(item.label || "（未知）")}</span><span class="val">${fmtInt(item.count)}</span>`;
    li.addEventListener("click", () => {
      state.category = item.value || "";
      state.page = 1;
      refresh();
    });
    ul.appendChild(li);
  }
}

function renderLocationSelect() {
  const select = $("locationFilter");
  const current = select.value;
  select.innerHTML = `<option value="">全部地点</option>`;
  for (const loc of state.facets.locations.slice(0, 60)) {
    const opt = document.createElement("option");
    opt.value = String(loc.value ?? "");
    opt.textContent = `${loc.label} (${fmtInt(loc.count)})`;
    select.appendChild(opt);
  }
  select.value = current || state.locationId;
}

/** 装备档次下拉：势力 / 死亡空间 / 官员 / T2…… 挑高价值装备用。 */
function renderTechSelect() {
  const select = $("techFilter");
  if (!select) return; // 旧缓存页面可能没有这个元素
  select.innerHTML = `<option value="">全部档次</option>`;
  for (const t of state.facets.techs || []) {
    const opt = document.createElement("option");
    opt.value = String(t.value);
    opt.textContent = `${t.label} (${fmtInt(t.count)})`;
    select.appendChild(opt);
  }
  select.value = state.tech.length === 1 ? state.tech[0] : "";
  const btn = $("btnHighValue");
  if (btn) btn.classList.toggle("active", state.tech.length > 1);
}

// ---------- 表格 ----------
function renderHead() {
  const tr = $("tableHead");
  tr.innerHTML = "";
  // 用可见列而不是全部列——用户可以在「列」里隐藏不关心的
  for (const col of state.visibleColumns || state.columns) {
    const th = document.createElement("th");
    th.textContent = col.label;
    if (NUM_KEYS.has(col.key)) th.classList.add("num");
    if (col.width) th.style.width = col.width + "px";
    const sortKey = sortKeyOf(col.key);
    if (col.sortable === false) th.classList.add("nosort");
    if (sortKey && sortKey === state.sort) {
      th.classList.add("sorted");
      th.textContent = col.label + (state.order === "desc" ? " ↓" : " ↑");
    }
    th.addEventListener("click", () => {
      if (!sortKey || col.sortable === false) return;
      if (state.sort === sortKey) {
        state.order = state.order === "desc" ? "asc" : "desc";
      } else {
        state.sort = sortKey;
        state.order = "desc";
      }
      state.page = 1;
      refresh();
    });
    tr.appendChild(th);
  }
}

const SORT_KEY_MAP = { volume_total: "volume", location_flag: "flag", custom_name: "name" };
function sortKeyOf(key) {
  if (SORT_KEY_MAP[key]) return SORT_KEY_MAP[key];
  return ["name", "category", "group", "owner", "location", "region", "security", "quantity", "value", "type_id", "item_id", "flag"].includes(key)
    ? key
    : null;
}

/** 折叠状态：item_id → 已插入的子行元素数组 */
const expandedRoots = new Map();

/** 单元格格式化：按列 key 查表，避免一长串 if/else。
 *
 * 没有条目的列走默认：`String(value)`。加新列只要在这里加一行，
 * 不用去改渲染逻辑；以前加一个带格式的列要往 if 链里插一段。
 */
const CELL_FORMATTERS = {
  volume_total: fmtNum,
  unit_price: fmtNum,
  value: fmtNum,
  quantity: fmtInt,
  security: fmtSec,
  // 缩进深度是整数，但 0 也要显示成 "0"（不能像别的数字列那样留空）
  depth: (v) => String(v ?? 0),
};

/** 算出一个单元格该显示什么文本。 */
function cellText(col, showKey, value) {
  if (value === null || value === undefined) return "";
  // 显示列存英文标识、展示走 *_label（比如 category → category_label），原样输出
  if (showKey !== col.key) return String(value);
  const fmt = CELL_FORMATTERS[col.key];
  return fmt ? fmt(value) : String(value);
}

function renderRow(row) {
  const tr = document.createElement("tr");
  if (row.depth > 0) tr.classList.add("child");
  for (const col of state.visibleColumns || state.columns) {
    const td = document.createElement("td");
    const showKey =
      col.display && row[col.display] !== undefined && row[col.display] !== ""
        ? col.display
        : col.key;
    const value = row[showKey];

    if (NUM_KEYS.has(col.key)) td.classList.add("num");
    if (col.key === "name") td.classList.add("name");
    if (col.key === "value") td.classList.add("value");

    if (col.key === "tags") {
      // 标签是本地可编辑数据，单独渲染成可点的胶囊
      renderTagCell(td, row);
      tr.appendChild(td);
      continue;
    }

    td.textContent = cellText(col, showKey, value);
    td.title = td.textContent;
    tr.appendChild(td);
  }
  return tr;
}

/** 标签单元格：平时显示胶囊，点一下变输入框，回车或失焦保存。 */
function renderTagCell(td, row) {
  td.classList.add("tags-cell");
  const tags = String(row.tags || "").split(",").filter(Boolean);
  td.innerHTML = tags.length
    ? tags.map((t) => `<span class="tag-chip">${escapeHtml(t)}</span>`).join("")
    : `<span class="tag-empty">+</span>`;
  td.title = tags.length ? `点击编辑：${tags.join(", ")}` : "点击添加标签";
  td.addEventListener("click", (e) => {
    e.stopPropagation();
    startTagEdit(td, row);
  });
}

function startTagEdit(td, row) {
  if (td.querySelector("input")) return;
  const original = String(row.tags || "");
  td.innerHTML = "";
  const input = document.createElement("input");
  input.type = "text";
  input.className = "tag-input";
  input.value = original;
  input.placeholder = "用逗号分隔，如：待售,顶级";
  td.appendChild(input);
  input.focus();
  input.select();

  let done = false;
  const finish = async (commit) => {
    if (done) return;
    done = true;
    const next = commit ? input.value.trim() : original;
    if (next === original) {
      renderTagCell(td, row);
      return;
    }
    try {
      const body = await api(`/api/assets/${row.asset_id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ tags: next || null }),
      });
      row.tags = body.data.tags || "";
      renderTagCell(td, row);
      // 标签变了要重拉 facets，否则左边的标签筛选条件还是旧的
      loadFacets().catch(() => {});
    } catch (err) {
      pushLog("error", `保存标签失败：${err.message || err}`);
      renderTagCell(td, row);
    }
  };

  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      finish(true);
    } else if (e.key === "Escape") {
      e.preventDefault();
      finish(false);
    }
  });
  input.addEventListener("blur", () => finish(true));
  input.addEventListener("click", (e) => e.stopPropagation());
}

/** 给「里面有东西」的行（舰船/容器）加一个展开按钮。 */
function attachExpander(tr, row) {
  const td = tr.querySelector("td.name");
  if (!td) return;
  const btn = document.createElement("button");
  btn.type = "button";
  btn.className = "expander";
  btn.textContent = expandedRoots.has(row.item_id) ? "▾" : "▸";
  btn.title = `里面装了 ${row.children_count} 件，合计 ${fmtNum(row.children_value)} ISK`;
  btn.addEventListener("click", (e) => {
    e.stopPropagation();
    toggleRoot(row, tr, btn);
  });
  td.insertBefore(btn, td.firstChild);
  // 摘要挂在名字后面，折叠时也能看出里面值多少钱
  const hint = document.createElement("small");
  hint.className = "child-hint";
  hint.textContent = ` +${fmtInt(row.children_count)} 件 · ${fmtNum(row.children_value)}`;
  hint.title = hint.textContent;
  td.appendChild(hint);
}

async function toggleRoot(row, tr, btn) {
  const id = row.item_id;
  if (expandedRoots.has(id)) {
    for (const el of expandedRoots.get(id)) el.remove();
    expandedRoots.delete(id);
    btn.textContent = "▸";
    return;
  }
  btn.textContent = "…";
  btn.disabled = true;
  try {
    const params = queryParams({ root_id: id, collapse: "false", page: 1, page_size: 500 });
    const body = await api("/api/assets?" + params.toString());
    const made = [];
    let anchor = tr;
    for (const child of body.data) {
      const ctr = renderRow(child);
      ctr.classList.add("child", "expanded-child");
      for (const td of ctr.children) td.style.paddingLeft = "26px";
      anchor.parentNode.insertBefore(ctr, anchor.nextSibling);
      anchor = ctr;
      made.push(ctr);
    }
    expandedRoots.set(id, made);
    btn.textContent = "▾";
  } catch (err) {
    btn.textContent = "▸";
    pushLog("error", `展开失败：${err.message || err}`);
  } finally {
    btn.disabled = false;
  }
}

function renderRows(rows) {
  const tbody = $("tableBody");
  tbody.innerHTML = "";
  expandedRoots.clear();
  $("emptyState").hidden = rows.length > 0;
  for (const row of rows) {
    const tr = renderRow(row);
    if (row.children_count > 0) attachExpander(tr, row);
    tbody.appendChild(tr);
  }
}

// ---------- 自定义列 ----------
async function loadSettings() {
  try {
    const body = await api("/api/settings");
    state.settings = body.data || {};
  } catch (_) {
    state.settings = {};
  }
  applyColumnVisibility();
}

/** 按用户的隐藏列表过滤 state.columns，再重建表头。 */
function applyColumnVisibility() {
  const hidden = new Set((state.settings && state.settings.hidden_columns) || []);
  state.visibleColumns = state.columns.filter((c) => !hidden.has(c.key));
  renderHead();
}

async function editColumns() {
  const hidden = new Set((state.settings && state.settings.hidden_columns) || []);
  const boxes = state.columns
    .map(
      (c) => `
      <label class="col-option">
        <input type="checkbox" data-col="${c.key}" ${hidden.has(c.key) ? "" : "checked"} />
        <span>${escapeHtml(c.label)}</span>
      </label>`
    )
    .join("");

  const picked = await showModal({
    title: "显示哪些列",
    html: `
      <p class="modal-note">取消勾选就隐藏。设置保存在你自己的账号上，换角色也生效。</p>
      <div class="col-grid">${boxes}</div>`,
    confirmText: "应用",
    collect: (host) => {
      const result = [];
      for (const box of host.querySelectorAll("input[data-col]")) {
        if (!box.checked) result.push(box.dataset.col);
      }
      return result;
    },
  });
  if (!picked) return;

  // 至少要留一列，否则表格会变成空壳
  if (picked.length >= state.columns.length) {
    pushLog("warn", "至少保留一列");
    return;
  }
  try {
    const body = await api("/api/settings", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ hidden_columns: picked }),
    });
    state.settings = body.data || {};
    applyColumnVisibility();
    // 表头变了，行也要按新列重画
    refresh();
    pushLog("ok", picked.length ? `已隐藏 ${picked.length} 列` : "已显示全部列");
  } catch (err) {
    pushLog("error", `保存列设置失败：${err.message || err}`);
  }
}

// ---------- 汇总 ----------
async function loadSummary() {
  const params = new URLSearchParams({ by: state.summaryDim, mode: state.mode });
  if (state.characterId) params.set("character_id", state.characterId);
  const body = await api("/api/summary?" + params.toString());
  const data = body.data;

  $("statValue").textContent = fmtNum(data.total_value);
  $("statItems").textContent = fmtInt(data.total_items);
  $("statVolume").textContent = fmtNum(data.total_volume);
  const top = data.rows[0];
  $("statTop").textContent = top ? top.label : "—";
  $("statTopShare").textContent = top ? `${(top.share * 100).toFixed(1)}%` : "";

  const ul = $("summaryList");
  ul.innerHTML = "";
  const max = Math.max(...data.rows.map((r) => r.value), 1);
  for (const row of data.rows.slice(0, 12)) {
    const li = document.createElement("li");
    const pct = Math.max(2, (row.value / max) * 100);
    li.innerHTML = `
      <span title="${escapeHtml(row.label)}">${escapeHtml(truncate(row.label, 18))}</span>
      <span class="val">${fmtNum(row.value)}</span>
      <span class="bar"><i style="width:${pct}%"></i></span>`;
    li.addEventListener("click", () => {
      if (state.summaryDim === "category") {
        state.category = row.key;
        state.page = 1;
        refresh();
      }
    });
    ul.appendChild(li);
  }
}

// ---------- 数据加载 ----------
function queryParams(extra = {}) {
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  if (state.q) params.set("q", state.q);
  if (state.category) params.set("category", state.category);
  // tech 是多值：tech=Faction&tech=Deadspace
  for (const t of state.tech || []) params.append("tech", t);
  if (state.locationId) params.set("location_id", state.locationId);
  if (!state.collapse) params.set("collapse", "false");
  params.set("mode", state.mode);
  params.set("sort", state.sort);
  params.set("order", state.order);
  for (const [k, v] of Object.entries(extra)) params.set(k, v);
  return params;
}

async function loadAssets() {
  // 分页参数先钳制：HTML 里 select 空值 / URL 里缺参数都可能算出 0 或 NaN
  state.page = Math.max(1, Number(state.page) || 1);
  state.pageSize = Math.min(500, Math.max(1, Number(state.pageSize) || 50));
  const params = queryParams({ page: state.page, page_size: state.pageSize });
  const table = $("assetTable");
  // 加载态：请求期间给表加遮罩，翻页按钮先禁用，避免连点产生竞态
  if (table) {
    table.classList.add("is-loading");
    table.setAttribute("aria-busy", "true");
  }
  if ($("btnPrev")) $("btnPrev").disabled = true;
  if ($("btnNext")) $("btnNext").disabled = true;
  let body;
  try {
    body = await api("/api/assets?" + params.toString());
  } finally {
    if (table) {
      table.classList.remove("is-loading");
      table.removeAttribute("aria-busy");
    }
  }
  state.total = body.meta.total;
  renderRows(body.data);
  const pages = Math.max(1, Math.ceil(state.total / state.pageSize));
  $("pageInfo").textContent = `第 ${state.page} / ${pages} 页 · 共 ${fmtInt(state.total)} 行`;
  $("btnPrev").disabled = state.page <= 1;
  $("btnNext").disabled = state.page >= pages;
  $("btnExport").href = "/api/exports/assets.csv?" + queryParams().toString();
}

function refreshSignature() {
  return JSON.stringify([currentQuery(), state.characterId, state.page, state.pageSize,
    state.trendDays, state.walletDays, state.contractFilter]);
}

let refreshPending = false;

async function refresh() {
  if (state.loading) {
    refreshPending = true;
    return;
  }
  refreshPending = false;
  state.loading = true;
  try {
    renderHead();
    // 用 allSettled：汇总挂了也要让表格正常显示，别一个请求失败拖垮整页
    const results = await Promise.allSettled([
      loadAssets(),
      loadSummary(),
      loadTrend(),
      loadWallet(),
      loadCharacterCards(),
      loadContracts(),
      loadComparison(),
      loadSkills(),
    ]);
    const failed = results.find((r) => r.status === "rejected");
    if (failed) throw failed.reason;
    syncUrl();
  } catch (err) {
    if (err.staleRefresh) return;
    const msg = String(err.message || err);
    pushLog("error", msg);
    // 别让失败静默：表格不动的时候用户得知道为什么
    $("pageInfo").textContent = `加载失败：${msg}`;
  } finally {
    state.loading = false;
    if (refreshPending) await refresh();
  }
}

/** 当前筛选条件快照（保存方案用，不含分页） */
function currentQuery() {
  return {
    q: state.q,
    category: state.category,
    tech: state.tech,
    locationId: state.locationId,
    mode: state.mode,
    sort: state.sort,
    order: state.order,
    collapse: state.collapse,
    summaryDim: state.summaryDim,
  };
}

/** 用方案覆盖当前状态 */
function applyQuery(q) {
  if (!q) return;
  state.q = q.q || "";
  state.category = q.category || "";
  state.tech = Array.isArray(q.tech) ? q.tech : [];
  state.locationId = q.locationId || "";
  state.mode = q.mode || state.mode;
  state.sort = q.sort || "value";
  state.order = q.order || "desc";
  state.collapse = q.collapse !== false;
  if (q.summaryDim) state.summaryDim = q.summaryDim;

  const search = $("search");
  if (search) search.value = state.q;
  const loc = $("locationFilter");
  if (loc) loc.value = state.locationId;
  const tech = $("techFilter");
  if (tech) tech.value = state.tech.length === 1 ? state.tech[0] : "";
  const priceMode = $("priceMode");
  if (priceMode) priceMode.value = state.mode;
  const collapse = $("collapseToggle");
  if (collapse) collapse.checked = state.collapse;
  for (const tab of document.querySelectorAll("#summaryDims .tab")) {
    tab.classList.toggle("active", tab.dataset.dim === state.summaryDim);
  }
  $("btnHighValue").classList.toggle("active", state.tech.length > 1);
  state.page = 1;
}

async function loadViews() {
  const select = $("viewSelect");
  if (!select) return;
  let items = [];
  try {
    const body = await api("/api/views");
    items = body.data || [];
  } catch (_) {
    items = [];
  }
  state.views = items;
  const current = select.value;
  select.innerHTML = `<option value="">筛选方案…</option>`;
  for (const v of items) {
    const opt = document.createElement("option");
    opt.value = String(v.id);
    opt.textContent = v.name;
    select.appendChild(opt);
  }
  if (current) select.value = current;
}

async function saveCurrentView() {
  const name = (window.prompt("方案名（同名会覆盖）", state.q || "我的筛选") || "").trim();
  if (!name) return;
  try {
    const body = await api("/api/views", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name, query: currentQuery() }),
    });
    pushLog("ok", `已保存方案「${name}」${body.data.created ? "" : "（覆盖）"}`);
    await loadViews();
    const select = $("viewSelect");
    if (select) select.value = String(body.data.id);
  } catch (err) {
    pushLog("error", `保存方案失败：${err.message || err}`);
  }
}

async function applyView(viewId) {
  const view = (state.views || []).find((v) => String(v.id) === String(viewId));
  if (!view) return;
  applyQuery(view.query);
  pushLog("ok", `已切换到方案「${view.name}」`);
  refresh();
}

async function deleteCurrentView() {
  const viewId = $("viewSelect").value;
  if (!viewId) return;
  const view = (state.views || []).find((v) => String(v.id) === String(viewId));
  if (!view) return;
  if (!window.confirm(`删除方案「${view.name}」？`)) return;
  try {
    await api(`/api/views/${viewId}`, { method: "DELETE" });
    pushLog("ok", `已删除方案「${view.name}」`);
    await loadViews();
  } catch (err) {
    pushLog("error", `删除失败：${err.message || err}`);
  }
}

/** 钱包余额：没授权时整张卡隐藏，不显示 0 误导人。 */
async function loadWallet() {
  const card = $("cardWallet");
  if (!card) return;
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  let body;
  try {
    body = await api("/api/wallet?" + params.toString());
  } catch (_) {
    card.hidden = true;
    return;
  }
  const data = body.data || {};
  if (!data.authorized) {
    card.hidden = true; // 没有 esi-wallet 授权
    return;
  }
  card.hidden = false;
  $("statWallet").textContent = fmtNum(data.total);
  $("statWallet").title = (data.characters || [])
    .map((c) => `${c.name}: ${c.balance === null ? "未授权" : fmtNum(c.balance)}`)
    .join("\n");
}

/** 钱包详情面板：余额 + 收支统计 + 流水明细。 */
async function loadWalletDetail() {
  const days = state.walletDays || 30;
  const params = new URLSearchParams({ days: String(days), page: "1", page_size: "80" });
  if (state.characterId) params.set("character_id", state.characterId);
  let body;
  try {
    body = await api("/api/wallet/journal?" + params.toString());
  } catch (err) {
    pushLog("error", `流水加载失败：${err.message || err}`);
    return;
  }
  const stats = body.stats || {};
  const rows = body.data || [];

  // 内部转账现在是「始终剔除」，所以直接显示剔掉了多少笔，而不是让用户以为有个开关
  const excludedCount = Number(body.excluded_internal || stats.excluded_count || 0);
  $("walletSummary").innerHTML = `
    <div class="ws-item"><span>收入</span><strong class="up">+${fmtNum(stats.income || 0)}</strong></div>
    <div class="ws-item"><span>支出</span><strong class="down">${fmtNum(stats.expense || 0)}</strong></div>
    <div class="ws-item"><span>净额</span><strong class="${(stats.net || 0) >= 0 ? "up" : "down"}">${(stats.net || 0) >= 0 ? "+" : ""}${fmtNum(stats.net || 0)}</strong></div>
    <div class="ws-item"><span>笔数</span><strong>${fmtInt(stats.count || 0)}</strong></div>
    ${excludedCount ? `<div class="ws-item"><span>已剔除</span><strong class="muted">${fmtInt(excludedCount)} 笔内部转账</strong></div>` : ""}
  `;

  const types = stats.by_type || [];
  $("walletTypes").innerHTML = types.length
    ? `<h4>按类型</h4>` +
      types
        .map(
          (t) => `<div class="wt-row">
            <span title="${escapeHtml(t.ref_type)}">${escapeHtml(t.label)}</span>
            <strong class="${t.amount >= 0 ? "up" : "down"}">${t.amount >= 0 ? "+" : ""}${fmtNum(t.amount)}</strong>
          </div>`
        )
        .join("")
    : `<h4>按类型</h4><div class="hint small">暂无数据</div>`;

  const tbody = $("journalBody");
  tbody.innerHTML = "";
  $("journalEmpty").hidden = rows.length > 0;
  for (const r of rows) {
    const tr = document.createElement("tr");
    const when = r.date ? String(r.date).replace("T", " ").slice(0, 16) : "";
    const up = (r.amount || 0) >= 0;
    tr.innerHTML = `
      <td class="mono">${escapeHtml(when)}</td>
      <td title="${escapeHtml(r.ref_type || "")}">${escapeHtml(r.label || "")}</td>
      <td class="num ${up ? "up" : "down"}">${up ? "+" : ""}${fmtNum(r.amount)}</td>
      <td class="num mono">${fmtNum(r.balance)}</td>
      <td class="party">${escapeHtml(r.counterparty || "")}</td>
      <td class="desc" title="${escapeHtml(r.description || "")}">${escapeHtml(truncate(r.description || "", 34))}</td>`;
    tbody.appendChild(tr);
  }
}

function toggleWalletPanel(show) {
  const panel = $("walletPanel");
  if (!panel) return;
  panel.hidden = show === undefined ? !panel.hidden : !show;
  if (!panel.hidden) {
    loadWalletDetail().catch((err) => pushLog("error", String(err.message || err)));
  }
}

/** 多角色卡：每个角色一张，点一下切过去。 */
async function loadCharacterCards() {
  const box = $("charCards");
  if (!box) return;
  let body;
  try {
    body = await api("/api/characters/health?mode=" + encodeURIComponent(state.mode));
  } catch (_) {
    box.hidden = true;
    return;
  }
  const rows = body.data || [];
  const summary = body.summary || {};
  state.charRows = rows; // 删除弹窗要拿净值/条目数做上下文
  if (!rows.length) {
    // 角色是按设备隔离的：这台设备没授权过就什么都看不到，
    // 所以这里不是「没数据」而是「还没添加角色」，得把话说清楚
    box.hidden = false;
    box.innerHTML = `
      <div class="char-empty">
        <p>这台设备还没有角色。</p>
        <p class="hint">
          角色绑在<b>授权它的那台设备</b>上——别的设备授权过的号，这里看不到。
          要在这台设备上用，点右上角「＋ 添加角色」授权一次即可。
        </p>
      </div>`;
    return;
  }
  box.hidden = false;

  const HEALTH = {
    ok: { dot: "●", cls: "ok", label: "正常" },
    degraded: { dot: "◐", cls: "warn", label: "有任务失败" },
    broken: { dot: "○", cls: "bad", label: "需要重新授权" },
  };

  // 「全部」总览卡只在多角色时才有意义，单角色时它和角色卡完全重复
  const allActive = !state.characterId;
  const cards = [];
  if (rows.length > 1) {
    cards.push(
      `<article class="char-card ${allActive ? "active" : ""}" data-cid="">
         <header>
           <span class="cc-name">全部角色</span>
           <span class="cc-dot ok">●</span>
         </header>
         <div class="cc-net">${fmtNum(summary.net_worth || 0)}</div>
         <div class="cc-split">
           <span>资产 ${fmtNum(summary.asset_value || 0)}</span>
           <span>现金 ${fmtNum(summary.wallet || 0)}</span>
         </div>
         <footer>
           <span>${fmtInt(summary.total || 0)} 个角色 · ${fmtInt(summary.asset_count || 0)} 行</span>
         </footer>
       </article>`
    );
  }

  for (const r of rows) {
    const h = HEALTH[r.health] || HEALTH.ok;
    const active = String(state.characterId) === String(r.character_id);
    const failed = (r.failed_tasks || []).length
      ? `<span class="cc-warn" title="${escapeHtml((r.failed_tasks || []).map((t) => `${t.task}: ${t.error}`).join("\n"))}">${r.failed_tasks.length} 个任务失败</span>`
      : "";
    cards.push(
      `<article class="char-card ${active ? "active" : ""}" data-cid="${r.character_id}">
         <button class="cc-del" data-del="${r.character_id}" data-name="${escapeHtml(r.name)}"
                 title="删除这个角色（连同 token 与全部数据）">×</button>
         <header>
           <span class="cc-name" title="${escapeHtml(r.name)}">${escapeHtml(r.name)}</span>
           <span class="cc-dot ${h.cls}" title="${h.label}">${h.dot}</span>
         </header>
         <div class="cc-net">${fmtNum(r.net_worth)}</div>
         <div class="cc-split">
           <span>资产 ${fmtNum(r.asset_value)}</span>
           <span>${r.has_wallet ? `现金 ${fmtNum(r.wallet)}` : "现金 未授权"}</span>
         </div>
         <footer>
           <span>${fmtInt(r.asset_count)} 行</span>
           ${failed}
         </footer>
       </article>`
    );
  }

  box.innerHTML = cards.join("");
  for (const card of box.querySelectorAll(".char-card")) {
    card.addEventListener("click", () => {
      const cid = card.dataset.cid || "";
      if (String(state.characterId) === String(cid)) return;
      state.characterId = cid;
      state.page = 1;
      // 换角色要重算 facets / 汇总 / 趋势 / 钱包，不然残留上一个角色的数据
      loadFacets()
        .then(() => {
          renderOwnerSelect();
          return refresh();
        })
        .catch((err) => pushLog("error", String(err.message || err)));
    });
  }

  // 删除按钮：点击不能冒泡到卡片（否则会先切过去再弹窗）
  for (const btn of box.querySelectorAll(".cc-del")) {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = btn.dataset.del;
      const name = btn.dataset.name || "";
      deleteCharacter(id, name).catch((err) => pushLog("error", String(err.message || err)));
    });
  }
}

/**
 * 网页内弹窗（替代 window.prompt / confirm）。
 *
 * 返回 Promise<boolean>：确认 true，取消/关闭 false。
 * `validate(input)` 返回错误文本时禁用确认按钮，边输边校验。
 * `danger` 把确认按钮画成红色；危险操作点遮罩不关闭（必须显式选一个）。
 */
function showModal({
  title = "",
  html = "",
  input = null, // {placeholder, label}
  confirmText = "确认",
  cancelText = "取消",
  danger = false,
  wide = false, // 明细表这类宽内容用宽弹窗
  validate = null,
  collect = null, // 确认时调用，返回值作为 Promise 的结果
  onOpen = null, // 弹窗渲染完、还没关闭时调用，用来绑内部按钮
} = {}) {
  return new Promise((resolve) => {
    const host = $("modalHost");
    const prevFocus = document.activeElement;

    host.innerHTML = `
      <div class="modal-mask"></div>
      <div class="modal${wide ? " wide" : ""}" role="dialog" aria-modal="true">
        <h3 class="modal-title">${escapeHtml(title)}</h3>
        <div class="modal-body">${html}</div>
        ${
          input
            ? `<label class="modal-field">
                 <span>${escapeHtml(input.label || "")}</span>
                 <input id="modalInput" type="text" autocomplete="off" spellcheck="false"
                        placeholder="${escapeHtml(input.placeholder || "")}" />
                 <em class="modal-error" id="modalError"></em>
               </label>`
            : ""
        }
        <div class="modal-actions">
          ${cancelText ? `<button id="modalCancel" class="btn ghost">${escapeHtml(cancelText)}</button>` : ""}
          <button id="modalOk" class="btn ${danger ? "danger" : "primary"}">${escapeHtml(confirmText)}</button>
        </div>
      </div>`;
    host.hidden = false;
    document.body.classList.add("modal-open");

    const okBtn = $("modalOk");
    const cancelBtn = $("modalCancel");
    const field = $("modalInput");
    const error = $("modalError");

    const check = () => {
      if (!validate) return true;
      const msg = validate(field ? field.value : "");
      if (error) error.textContent = msg || "";
      okBtn.disabled = Boolean(msg);
      return !msg;
    };

    const close = (value) => {
      host.hidden = true;
      host.innerHTML = "";
      document.body.classList.remove("modal-open");
      document.removeEventListener("keydown", onKey);
      if (prevFocus && typeof prevFocus.focus === "function") prevFocus.focus();
      resolve(value);
    };

    const confirm = () => {
      // 输入框还有错就点不动；这里再兜一次，防 Enter 绕过
      if (validate && !check()) return;
      // collect 让调用方从弹窗里取多选/复选结果，而不是只拿 true/false
      close(collect ? collect(host) : true);
    };

    const onKey = (e) => {
      if (e.key === "Escape") {
        e.preventDefault();
        close(false);
      } else if (e.key === "Enter") {
        e.preventDefault();
        confirm();
      }
    };

    okBtn.addEventListener("click", confirm);
    if (cancelBtn) cancelBtn.addEventListener("click", () => close(false));
    // 危险操作不给「点外面就关」的逃生口，避免误以为已经删了
    host.querySelector(".modal-mask").addEventListener("click", () => {
      if (!danger) close(false);
    });
    if (field) {
      field.addEventListener("input", check);
      field.focus();
    } else {
      okBtn.focus();
    }
    check();
    document.addEventListener("keydown", onKey);
    if (onOpen) {
      try {
        onOpen(host);
      } catch (err) {
        pushLog("error", String(err.message || err));
      }
    }
  });
}

// ---------- 设备管理 ----------
async function openDevices() {
  let body;
  try {
    body = await api("/sessions");
  } catch (err) {
    pushLog("error", `读取设备失败：${err.message || err}`);
    return;
  }
  const rows = body.data || [];
  const meta = body.meta || {};

  const html = `
    <p class="modal-note">
      一个账号可以有多台设备登录。会话存在服务端，
      踢掉之后那台设备的 cookie 立刻作废——不用等它自己过期。
    </p>
    ${meta.single_device ? `<p class="modal-warn">当前开启了「单设备模式」：新设备登录会把其他设备踢下线。</p>` : ""}
    <div class="device-list">
      ${rows
        .map(
          (s) => `
        <div class="device-row ${s.current ? "current" : ""}">
          <div class="device-main">
            <span class="device-name">${escapeHtml(s.device_label || "未知设备")}</span>
            ${s.current ? `<span class="device-tag">当前设备</span>` : ""}
            <span class="device-meta">${escapeHtml(s.ip || "-")} · ${fmtAgo(s.last_seen_at)}</span>
          </div>
          ${
            s.current
              ? ""
              : `<button class="btn ghost tiny" data-kick="${s.id}"
                   data-label="${escapeHtml(s.device_label || "")}">踢出</button>`
          }
        </div>`
        )
        .join("")}
    </div>
    ${
      rows.length > 1
        ? `<button class="btn ghost" id="kickOthers" style="margin-top:10px">踢出其他所有设备</button>`
        : ""
    }`;

  const closed = await showModal({
    title: `已登录设备（${rows.length}）`,
    html,
    confirmText: "关闭",
    cancelText: "",
    onOpen: (host) => {
      const refresh = () => {
        // 先关掉当前弹窗再重开，省得手写局部刷新
        const okBtn = host.querySelector("#modalOk");
        if (okBtn) okBtn.click();
        setTimeout(openDevices, 80);
      };
      for (const btn of host.querySelectorAll("[data-kick]")) {
        btn.addEventListener("click", async () => {
          btn.disabled = true;
          try {
            await api(`/sessions/${btn.dataset.kick}`, { method: "DELETE" });
            pushLog("ok", `已踢出「${btn.dataset.label || "设备"}」`);
            refresh();
          } catch (err) {
            pushLog("error", `踢出失败：${err.message || err}`);
            btn.disabled = false;
          }
        });
      }
      const all = host.querySelector("#kickOthers");
      if (all) {
        all.addEventListener("click", async () => {
          all.disabled = true;
          try {
            const r = await api("/sessions", { method: "DELETE" });
            pushLog("ok", `已踢出 ${r.revoked} 台其他设备`);
            refresh();
          } catch (err) {
            pushLog("error", `操作失败：${err.message || err}`);
            all.disabled = false;
          }
        });
      }
    },
  });
  return closed;
}

/** 「3 分钟前」这种相对时间，比绝对时间戳好读。 */
function fmtAgo(value) {
  if (!value) return "未知";
  const t = new Date(String(value).endsWith("Z") ? value : value + "Z").getTime();
  if (Number.isNaN(t)) return String(value);
  const diff = Math.max(0, Date.now() - t);
  const min = Math.floor(diff / 60000);
  if (min < 1) return "刚刚";
  if (min < 60) return `${min} 分钟前`;
  const hour = Math.floor(min / 60);
  if (hour < 24) return `${hour} 小时前`;
  return `${Math.floor(hour / 24)} 天前`;
}

/** 删除角色：网页内弹窗 + 输入角色名确认。 */
async function deleteCharacter(characterId, name) {
  const row = (state.charRows || []).find((x) => String(x.character_id) === String(characterId));
  const facts = row
    ? `<ul class="modal-facts">
         <li><span>净值</span><b>${fmtNum(row.net_worth)} ISK</b></li>
         <li><span>资产</span><b>${fmtInt(row.asset_count)} 行 / ${fmtNum(row.asset_value)} ISK</b></li>
         <li><span>现金</span><b>${row.has_wallet ? fmtNum(row.wallet) + " ISK" : "未授权"}</b></li>
       </ul>`
    : "";

  const ok = await showModal({
    title: `删除角色「${name}」`,
    html: `
      ${facts}
      <p class="modal-warn">
        将永久删除：资产、钱包、流水、挂单、快照、任务状态、作业记录，
        以及本地保存的 <b>access / refresh token</b>。
      </p>
      <p class="modal-note">这个操作不可撤销，本地的 EVE 授权凭证会一并销毁。</p>
    `,
    input: { label: `输入角色名确认`, placeholder: name },
    confirmText: "永久删除",
    danger: true,
    validate: (value) =>
      value.trim() === name ? "" : `角色名不匹配（当前输入「${value.trim() || "空"}」）`,
  });
  if (!ok) return;

  try {
    const body = await api(`/api/characters/${characterId}`, { method: "DELETE" });
    const detail = Object.entries(body.removed || {})
      .map(([k, v]) => `${k} ${v}`)
      .join("、");
    pushLog("ok", `已删除角色「${name}」${detail ? `（清理 ${detail}）` : ""}`);
    if (String(state.characterId) === String(characterId)) state.characterId = "";
    state.me = await api("/api/me");
    await loadHealth();
    await loadFacets();
    renderOwnerSelect();
    await refresh();
  } catch (err) {
    pushLog("error", `删除失败：${err.message || err}`);
  }
}

/** 让角色卡的 sticky 位置跟着顶栏实际高度走。
 *
 * 写死像素值在字体加载完、窗口缩放、或者品牌副标题换行时会错位，
 * 表现为卡片和顶栏之间露出一条缝、滚动的字从缝里穿过去。
 */
function syncStickyOffset() {
  const topbar = document.querySelector(".topbar");
  if (!topbar) return;
  const h = Math.round(topbar.getBoundingClientRect().height);
  if (h > 0) {
    document.documentElement.style.setProperty("--topbar-h", `${h}px`);
  }
}

/** 滚动到一定程度就把角色卡压扁，省垂直空间。 */
function syncScrollState() {
  document.body.classList.toggle("scrolled", window.scrollY > 40);
}

function bindStickyLayout() {
  syncStickyOffset();
  syncScrollState();
  window.addEventListener("resize", syncStickyOffset);
  // 顶栏里的角色下拉会变宽（角色多时），高度也可能变，观察更可靠
  if (typeof ResizeObserver !== "undefined") {
    const topbar = document.querySelector(".topbar");
    if (topbar) new ResizeObserver(syncStickyOffset).observe(topbar);
  }
  window.addEventListener("scroll", syncScrollState, { passive: true });
}

/** 侧边导航：显示、点击跳转、当前区域高亮。
 *
 * 高亮不用 IntersectionObserver：面板有的是 `hidden` 的，有的高度差异很大，
 * 观察器要处理「刚显示出来」的边界情况。直接算「最后一个顶部越过参考线的
 * 区域」更简单，也不会因为频繁 toggle 抖动。
 */
function bindSideNav() {
  const nav = $("sideNav");
  if (!nav) return;

  nav.hidden = false;
  document.body.classList.add("has-side-nav");

  const items = [...nav.querySelectorAll(".side-nav-item")];
  const targets = items
    .map((a) => document.getElementById(a.dataset.target))
    .filter(Boolean);

  const onScroll = () => {
    const topbarH =
      parseFloat(
        getComputedStyle(document.documentElement).getPropertyValue("--topbar-h")
      ) || 58;
    // 参考线放在顶栏 + 角色卡下方一点，这样「当前区域」和视觉上一致
    const line = topbarH + 90;

    let current = null;
    for (const el of targets) {
      if (el.hidden) continue;
      const rect = el.getBoundingClientRect();
      if (rect.top <= line && rect.bottom > line) current = el.id;
      else if (rect.top <= line) current = el.id; // 已经滚过去的也算
    }

    for (const a of items) {
      a.classList.toggle("active", a.dataset.target === current);
    }
  };

  window.addEventListener("scroll", onScroll, { passive: true });
  window.addEventListener("resize", onScroll);
  onScroll();

  // 面板是异步加载的（hidden 会变），加载完重算一次
  setTimeout(onScroll, 800);

  // 不用外层的 on() 辅助函数：它是 const 定义在文件靠后位置，
  // boot() 早于它执行时会撞上 TDZ（自检里就崩在这）。直接绑更省事。
  const btnTop = $("btnTop");
  if (btnTop) {
    btnTop.addEventListener("click", () =>
      window.scrollTo({ top: 0, behavior: "smooth" })
    );
  }
}

// ---------- 跨角色对比 ----------
async function loadComparison() {
  const panel = $("comparePanel");
  let body;
  try {
    body = await api(`/api/comparison?mode=${encodeURIComponent(state.mode || "sell_avg")}`);
  } catch (_) {
    panel.hidden = true;
    return;
  }
  const rows = body.data || [];
  const sum = body.summary || {};
  if (rows.length < 2) {
    panel.hidden = true; // 单角色没什么可比的
    return;
  }
  panel.hidden = false;

  $("compareSummary").innerHTML = `
    <div class="ws-item"><span>角色</span><strong>${fmtInt(sum.count || 0)} 个</strong></div>
    <div class="ws-item"><span>合计净值</span><strong>${fmtNum(sum.net_worth || 0)}</strong></div>
    <div class="ws-item"><span>现金占比</span><strong>${sum.cash_ratio == null ? "—" : (sum.cash_ratio * 100).toFixed(1) + "%"}</strong></div>
    <div class="ws-item"><span>最大号占</span><strong>${sum.top_share == null ? "—" : (sum.top_share * 100).toFixed(1) + "%"}</strong></div>
    <div class="ws-item"><span>合同盈亏</span><strong class="${(sum.contract_pnl || 0) >= 0 ? "cc-win" : "cc-lose"}">${fmtNum(sum.contract_pnl || 0)}</strong></div>
  `;
  $("compareHint").textContent = "只看本设备可见的角色";

  const tbody = $("compareBody");
  tbody.innerHTML = "";
  rows.forEach((r, i) => {
    const tr = document.createElement("tr");
    // 现金占比高 = 在套现，低 = 在囤货；用颜色提示一眼能看出分布
    const ratio = r.cash_ratio;
    const ratioCls = ratio == null ? "" : ratio > 0.6 ? "cc-win" : ratio < 0.25 ? "cc-lose" : "";
    tr.innerHTML = `
      <td class="mono">${i + 1}</td>
      <td>${escapeHtml(r.name)}${r.invalid ? ` <span class="muted">未授权</span>` : ""}</td>
      <td class="num">${fmtNum(r.net_worth)}</td>
      <td class="num">${fmtNum(r.asset_value)}</td>
      <td class="num">${r.has_wallet ? fmtNum(r.wallet) : `<span class="muted">未授权</span>`}</td>
      <td class="num ${ratioCls}">${ratio == null ? "—" : (ratio * 100).toFixed(0) + "%"}</td>
      <td class="num ${r.flow_30d >= 0 ? "cc-win" : "cc-lose"}">${fmtNum(r.flow_30d)}</td>
      <td class="num">${
        r.contract_pnl == null
          ? `<span class="muted">—</span>`
          : `<span class="${r.contract_pnl >= 0 ? "cc-win" : "cc-lose"}">${fmtNum(r.contract_pnl)}</span>`
      }</td>
      <td class="num">${r.skill_points ? fmtInt(r.skill_points) : `<span class="muted">—</span>`}</td>`;
    tbody.appendChild(tr);
  });
}

// ---------- 技能（组卡片只做选择器，选中的组在下面单独展开） ----------
/**
 * 技能列表分页拉全。
 *
 * 后端 `/api/skills` 单页上限 500 条，而「全部角色」时一个账号轻松超过 900 条
 * （6 个号 × 150+）。以前只取第一页，组卡片按全量统计显示数量，点进去却没有
 * 对应的技能行——就是「列表不全」的来源。这里循环翻页直到拿满 total。
 */
async function fetchAllSkillRows(baseParams) {
  const rows = [];
  let summary = null;
  let page = 1;
  while (page <= 20) {
    const params = new URLSearchParams(baseParams);
    params.set("page", String(page));
    params.set("page_size", "500");
    const body = await api("/api/skills?" + params.toString());
    if (!summary) summary = body.summary || {};   // 统计/队列/未吸收都是全量的，取第一份即可
    const chunk = body.data || [];
    rows.push(...chunk);
    const total = Number(body.meta?.total ?? rows.length);
    if (!chunk.length || rows.length >= total) break;
    page += 1;
  }
  return { rows, summary: summary || {} };
}

async function loadSkills() {
  const panel = $("skillPanel");
  // 跟随全局角色选择（顶部下拉 / 点角色卡），两处各管各的会让人以为「点了卡片没反应」
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  // 默认只拉训练过的；点「显示未吸收技能」才把 0 级的也拉回来
  params.set("only_trained", state.skillShowAll ? "false" : "true");

  let rows;
  let sum;
  try {
    const fetched = await fetchAllSkillRows(params);
    rows = fetched.rows;
    sum = fetched.summary;
  } catch (_) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;

  state.skillGroups = sum.by_group || [];
  state.skillRows = rows;
  state.skillQueue = sum.queue || [];
  // 背包里还没吸收的技能书（ESI 的 /skills/ 不会返回它们）
  state.skillUnabsorbed = sum.unabsorbed || [];

  // 顶部：大标题 + 总技能点，和游戏里一样
  // 游戏内的「总技能点」= 各技能点数和 + 未分配技能点（技能提取器提取出来的那块）
  const totalSp = (sum.total_sp || 0) + (sum.unallocated_sp || 0);
  $("skillTotalSp").textContent = fmtInt(totalSp);
  const who = state.characterId
    ? (state.me?.characters || []).find((c) => String(c.id) === String(state.characterId))?.name || ""
    : "";
  $("skillScope").textContent = [
    who ? `当前角色：${who}` : "全部角色合计",
    `${fmtInt(sum.skill_count || 0)} 项已训练`,
    sum.updated_at ? `${fmtAgo(sum.updated_at)}更新` : "",
    sum.unallocated_sp ? `含未分配 ${fmtInt(sum.unallocated_sp)}` : "",
    sum.queue_seconds ? `队列剩余 ${fmtDuration(sum.queue_seconds)}` : "训练队列为空",
  ]
    .filter(Boolean)
    .join(" · ");

  syncSkillShowAllButton();

  renderSkillCards();
  renderSkillDetail();
}

/** 已训练技能 + （开关打开时）背包里还没吸收的技能书。 */
function mergedSkillRows() {
  const rows = [...(state.skillRows || [])];
  if (!state.skillShowAll) return rows;
  const seen = new Set(rows.map((r) => String(r.skill_id)));
  const books = new Map();
  for (const book of state.skillUnabsorbed || []) {
    const key = String(book.type_id);
    if (seen.has(key)) continue; // 这个号已经吸收过了
    const prev = books.get(key);
    if (prev) prev.quantity += book.quantity || 0;
    else books.set(key, { ...book, quantity: book.quantity || 0 });
  }
  for (const book of books.values()) {
    rows.push({
      skill_id: book.type_id,
      name: book.name,
      group: book.group,
      trained_level: 0,
      active_level: 0,
      skillpoints: 0,
      absorbed: false, // 技能书还躺在背包里
      quantity: book.quantity,
    });
  }
  return rows;
}

/** 把技能按组归拢一次，卡片和展开面板都用这份结果。 */
function skillRowsByGroup() {
  const map = new Map();
  for (const s of mergedSkillRows()) {
    const key = s.group || "未分组";
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(s);
  }
  return map;
}

function skillMatches(s, query) {
  return !query || String(s.name || "").toLowerCase().includes(query);
}

function renderSkillCards() {
  const host = $("skillGroups");
  const groups = state.skillGroups || [];
  const byGroup = skillRowsByGroup();
  // 「显示未吸收技能」时，可能出现整组都没学过的技能：by_group 里没有这个组，
  // 但 data 里有它的技能。补出卡片，否则那些技能根本看不到。
  const known = new Set(groups.map((g) => g.group || "未分组"));
  const extras = [...byGroup.keys()]
    .filter((key) => !known.has(key))
    .map((key) => ({ group: key, skills: 0, sp: 0 }));
  const allGroups = [...groups, ...extras];
  const query = (state.skillQuery || "").trim().toLowerCase();
  const selected = state.skillGroup || "";

  const cards = [];
  for (const g of allGroups) {
    const key = g.group || "未分组";
    const skills = byGroup.get(key) || [];
    // 搜索：组名命中，或组里任一技能名命中
    const hit = !query || key.toLowerCase().includes(query) || skills.some((s) => skillMatches(s, query));
    if (!hit) continue;
    const on = key === selected;
    cards.push(`<button type="button" class="skill-tile${on ? " active" : ""}" data-group="${escapeHtml(key)}"
              title="${escapeHtml(key)} · ${fmtInt(g.sp)} SP · ${fmtInt(g.skills || 0)} 项已训练">
      <span class="skill-tile-icon">${escapeHtml(key.slice(0, 1))}</span>
      <span class="skill-tile-name">${escapeHtml(key)}</span>
      <span class="skill-tile-count">${fmtInt(g.skills || 0)}${g.total && g.total > g.skills ? ` / ${fmtInt(g.total)}` : ""}</span>
      <span class="skill-tile-caret">${on ? "▼" : "▶"}</span>
    </button>`);
  }

  host.innerHTML = cards.join("");
  $("skillEmpty").hidden = cards.length > 0;
}

/** 当前选中组的完整目录（SDE 全量 + 角色训练状态 + 背包未吸收书）。 */
async function loadSkillGroupDetail(group) {
  const seq = ++state.skillGroupSeq;
  const params = new URLSearchParams({ group, only_trained: "false" });
  if (state.characterId) params.set("character_id", state.characterId);
  try {
    const { rows } = await fetchAllSkillRows(params);
    if (seq !== state.skillGroupSeq) return; // 期间又点了别的组，丢弃这次结果
    state.skillGroupRows = { group, rows };
  } catch (_) {
    if (seq !== state.skillGroupSeq) return;
    state.skillGroupRows = { group, rows: [] };
  }
  renderSkillDetail();
}

/** 该组里还躺在背包、没吸收的技能书（和「已吸收未训练」不是一回事）。 */
function unabsorbedBooksForGroup(group) {
  const known = new Set((state.skillRows || []).map((r) => String(r.skill_id)));
  const out = [];
  for (const book of state.skillUnabsorbed || []) {
    if (book.group !== group) continue;
    if (known.has(String(book.type_id))) continue;
    out.push({
      skill_id: book.type_id,
      name: book.name,
      group: book.group,
      trained_level: 0,
      active_level: 0,
      skillpoints: 0,
      absorbed: false,
      quantity: book.quantity,
    });
  }
  return out;
}

/** 按钮文案 / 高亮跟着 state.skillShowAll 走，加载和点击两处都用它。 */
function syncSkillShowAllButton() {
  const btn = $("btnSkillShowAll");
  if (!btn) return;
  btn.textContent = state.skillShowAll ? "只看已训练" : "显示未吸收 / 未训练";
  btn.classList.toggle("primary", Boolean(state.skillShowAll));
}

/** 选中的组在卡片网格下面单独展开，卡片本身不变形。 */
function renderSkillDetail() {
  const host = $("skillGroupDetail");
  if (!host) return;
  const key = state.skillGroup || "";
  if (!key) {
    host.hidden = true;
    host.innerHTML = "";
    return;
  }

  const cache = state.skillGroupRows;
  const loaded = cache && cache.group === key ? cache.rows : null;
  const queueMap = new Map((state.skillQueue || []).map((q) => [String(q.skill_id), q]));
  const query = (state.skillQuery || "").trim().toLowerCase();

  const all = loaded ? [...loaded, ...unabsorbedBooksForGroup(key)] : [];
  // 默认只列训练过的；按钮打开才把「已吸收未训练 / 未吸收」一起列出来
  const visible = state.skillShowAll
    ? all
    : all.filter((s) => (s.trained_level || 0) > 0);
  const shown = query ? visible.filter((s) => skillMatches(s, query)) : visible;
  const countText = loaded
    ? `${fmtInt(shown.length)} 项${shown.length !== all.length ? ` / 共 ${fmtInt(all.length)} 项` : ""}`
    : "加载中…";

  host.hidden = false;
  host.innerHTML = `<div class="skill-detail-head">
      <b>${escapeHtml(key)}</b>
      <span class="hint small">${countText}</span>
      <button class="btn ghost tiny" type="button" data-close="1">收起</button>
    </div>
    ${
      loaded
        ? shown.length
          ? shown.map((s) => skillRowHtml(s, queueMap)).join("")
          : `<div class="skill-row"><span class="skill-name muted">这一组没有匹配的技能</span></div>`
        : `<div class="skill-row"><span class="skill-name muted">正在加载该组技能…</span></div>`
    }`;
}

/** 点卡片 = 选中 / 取消选中；同一时刻只有一个组展开。 */
function selectSkillGroup(group) {
  const next = group || "";
  state.skillGroup = state.skillGroup === next ? "" : next;
  state.skillGroupRows = null;
  renderSkillCards();
  renderSkillDetail();
  if (state.skillGroup) loadSkillGroupDetail(state.skillGroup);
}

function skillRowHtml(s, queueMap) {
  const trained = s.trained_level || 0;
  const queued = queueMap.get(String(s.skill_id));
  const levels = [1, 2, 3, 4, 5]
    .map((n) => `<i class="${n <= trained ? "on" : ""}"></i>`)
    .join("");
  let text = `Lv${s.active_level || 0}`;
  let cls = "";
  if (queued) {
    text = `训练中 → ${queued.finished_level}${skillQueueLeft(queued.finish_date)}`;
    cls = "queue";
  } else if (s.absorbed === false) {
    // 技能书还躺在背包里：ESI 的 /skills/ 根本不会返回这条，所以跟下面那种不是一回事
    text = s.quantity ? `未吸收 ×${fmtInt(s.quantity)}` : "未吸收";
    cls = "absent";
  } else if (trained <= 0) {
    // 书吃了但一级没练：技能列表里有记录，只是 trained/active 都是 0
    text = "已吸收 · 未训练";
    cls = "off";
  } else if ((s.active_level || 0) < trained) {
    // 训练过但当前没生效（被剥离、没重新分配等）
    text = `未生效 · 已训练 ${trained} 级`;
    cls = "warn";
  } else if (trained >= 5) {
    text = "✓ 已满级";
    cls = "done";
  }
  const flag =
    !queued && trained > 0 && (s.active_level || 0) < trained
      ? `<span class="flag" title="已训练 ${trained} 级，当前只生效 ${s.active_level} 级">⚠</span>`
      : "";
  const sp = s.skillpoints ? ` · ${fmtInt(s.skillpoints)} SP` : "";
  return `<div class="skill-row">
    <span class="skill-name" title="${escapeHtml(s.name)}${sp}">${escapeHtml(s.name)}${flag}</span>
    <span class="skill-levels" title="已训练 ${trained} / 5">${levels}</span>
    <span class="skill-state ${cls}">${text}</span>
  </div>`;
}

/** 队列里这一项的剩余时间，游戏里就写在技能名后面。 */
function skillQueueLeft(finishDate) {
  if (!finishDate) return "";
  const ms = new Date(finishDate).getTime() - Date.now();
  if (!Number.isFinite(ms) || ms <= 0) return "";
  return ` · 剩余 ${fmtDuration(ms / 1000)}`;
}

/** 「3 天 4 小时」这种时长，比秒数好读。 */
function fmtDuration(seconds) {
  if (!seconds || seconds < 60) return `${Math.max(0, Math.round(seconds || 0))} 秒`;
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${m} 分`;
}

async function showSkillQueue() {
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  const body = await api("/api/skills/queue?" + params.toString());
  const rows = body.data || [];
  const meta = body.meta || {};
  const list = rows.length
    ? `<table class="journal-table">
         <thead><tr><th>#</th><th>技能</th><th class="num">目标等级</th><th>完成时间</th></tr></thead>
         <tbody>${rows
           .map(
             (r) => `<tr>
               <td class="mono">${r.position + 1}</td>
               <td>${escapeHtml(r.name)}</td>
               <td class="num">${r.finished_level}</td>
               <td class="mono">${String(r.finish_date || "").replace("T", " ").slice(5, 16)}</td>
             </tr>`
           )
           .join("")}</tbody>
       </table>`
    : `<p class="modal-note">训练队列是空的。</p>`;
  await showModal({
    title: `训练队列（${rows.length}）`,
    html: `${meta.seconds ? `<p class="modal-note">全部练完还要 ${fmtDuration(meta.seconds)}</p>` : ""}${list}`,
    confirmText: "关闭",
    cancelText: "",
  });
}

/** 合同面板：进行中优先，押金和即将到期单独拎出来。 */
async function loadContracts() {
  const panel = $("contractPanel");
  if (!panel) return;
  const filter = state.contractFilter || "active";
  const params = new URLSearchParams({ page_size: "100" });
  if (state.characterId) params.set("character_id", state.characterId);
  if (filter === "active") params.set("active_only", "true");

  let body;
  try {
    body = await api("/api/contracts?" + params.toString());
  } catch (_) {
    panel.hidden = true;
    return;
  }
  panel.hidden = false;
  const rows = body.data || [];
  const sum = body.summary || {};

  // 一条合同都没有 = 还没授权，直接给提示，不显示空表格
  if (!sum.count) {
    $("contractSummary").innerHTML = `
      <div class="contract-empty-hint">
        还没有合同数据。若这个角色有合同，需要用「＋ 添加角色」重新授权一次，
        让 <code>esi-contracts.read_character_contracts.v1</code> 生效。
      </div>`;
    $("contractBody").innerHTML = "";
    $("contractEmpty").hidden = true;
    return;
  }

  const expiring = (sum.expiring || []).length;
  // 盈亏汇总（只统计有物值的）
  const valued = rows.filter((r) => r.net_gain !== null && r.net_gain !== undefined);
  const win = valued.filter((r) => r.net_gain > 0).reduce((a, r) => a + r.net_gain, 0);
  const lose = valued.filter((r) => r.net_gain < 0).reduce((a, r) => a + r.net_gain, 0);
  const pnlTotal = win + lose;

  $("contractSummary").innerHTML = `
    <div class="ws-item"><span>进行中</span><strong>${fmtInt(sum.active || 0)} 单</strong></div>
    <div class="ws-item"><span>押金占用</span><strong class="warn">${fmtNum(sum.collateral || 0)}</strong></div>
    <div class="ws-item"><span>总计</span><strong>${fmtInt(sum.count || 0)} 单</strong></div>
    ${valued.length ? `<div class="ws-item"><span>已估值 ${valued.length} 单盈亏</span>
        <strong class="${pnlTotal >= 0 ? "cc-win" : "cc-lose"}">${pnlTotal >= 0 ? "+" : ""}${fmtNum(pnlTotal)}</strong></div>` : ""}
    ${expiring ? `<div class="ws-item"><span>48 小时内到期</span><strong class="down">${expiring} 单</strong></div>` : ""}
    <div class="ws-item contract-types">
      ${(sum.by_type || [])
        .slice(0, 4)
        .map((t) => `<span class="ct-chip">${escapeHtml(t.label)} ${t.count}</span>`)
        .join("")}
    </div>
  `;

  const tbody = $("contractBody");
  tbody.innerHTML = "";
  $("contractEmpty").hidden = rows.length > 0;
  for (const r of rows) {
    const tr = document.createElement("tr");
    if (r.active) tr.classList.add("contract-active");

    // 盈亏：拿不到物值（没抓明细 / 全是「要求对方提供」）就显示 —，不猜
    let pnl = `<span class="muted">—</span>`;
    let valueCell = `<span class="muted">未估值</span>`;
    if (r.items_value) {
      valueCell = fmtNum(r.items_value);
      if (r.net_gain !== null && r.net_gain !== undefined) {
        const win = r.net_gain >= 0;
        pnl = `<span class="${win ? "cc-win" : "cc-lose"}">${win ? "+" : ""}${fmtNum(r.net_gain)}</span>`;
      }
    }
    const when = r.date_expired
      ? String(r.date_expired).replace("T", " ").slice(5, 16)
      : String(r.date_issued || "").replace("T", " ").slice(5, 16);
    const roleTag = r.role === "issuer" ? "发布" : r.role === "acceptor" ? "承接" : "";

    tr.innerHTML = `
      <td class="mono">${r.contract_id}</td>
      <td>${escapeHtml(r.type_label)}${roleTag ? `<small class="ct-role">${roleTag}</small>` : ""}</td>
      <td class="${r.active ? "ct-status-active" : ""}">${escapeHtml(r.status_label)}</td>
      <td class="num">${fmtNum(r.price)}</td>
      <td class="num">${valueCell}</td>
      <td class="num">${pnl}</td>
      <td class="party" title="${r.issuer ? `发布人：${escapeHtml(r.issuer)}` : ""}${r.acceptor ? `　接单人：${escapeHtml(r.acceptor)}` : ""}${r.audience ? `　范围：${escapeHtml(r.audience)}${r.audience_detail ? " " + escapeHtml(r.audience_detail) : ""}` : ""}">${
        r.counterparty
          ? escapeHtml(r.counterparty)
          : r.counterparty_missing
            ? `<span class="muted">未知</span>`
            : r.audience
              ? // 还没人接单：显示「发布给谁」，公开就是「公开」
                `<span class="audience">${escapeHtml(r.audience)}${
                  r.audience_detail ? ` · ${escapeHtml(r.audience_detail)}` : ""
                }</span>`
              : `<span class="muted">—</span>`
      }</td>
      <td class="mono">${when}</td>
      <td><button class="btn ghost tiny" data-items="${r.contract_id}">查看</button></td>`;
    tbody.appendChild(tr);
  }

  for (const btn of tbody.querySelectorAll("[data-items]")) {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      const id = btn.dataset.items;
      showContractItems(id).catch((err) => pushLog("error", String(err.message || err)));
    });
  }
}

/** 合同物品：第一次点会去 ESI 拉，之后走缓存。 */
async function showContractItems(contractId) {
  const params = new URLSearchParams();
  if (state.characterId) params.set("character_id", state.characterId);
  pushLog("info", `拉取合同 ${contractId} 的物品…`);
  const body = await api(`/api/contracts/${contractId}/items?` + params.toString());
  const rows = body.data || [];
  const meta = body.meta || {};

  const list = rows.length
    ? `<table class="journal-table">
         <thead><tr><th>物品</th><th class="num">数量</th><th class="num">体积</th><th>方向</th></tr></thead>
         <tbody>${rows
           .slice(0, 60)
           .map(
             (i) => `<tr>
               <td>${escapeHtml(i.name)}</td>
               <td class="num">${fmtInt(i.quantity)}</td>
               <td class="num">${fmtNum(i.volume)}</td>
               <td>${i.is_included ? "交付" : "要求"}</td>
             </tr>`
           )
           .join("")}</tbody>
       </table>
       ${rows.length > 60 ? `<p class="modal-note">只显示前 60 件（共 ${rows.length} 件）</p>` : ""}`
    : `<p class="modal-note">这份合同没有物品明细（运输合同通常为空）。</p>`;

  await showModal({
    title: `合同 #${contractId} · ${meta.type_label || ""} ${meta.status_label || ""}`,
    html: `
      <ul class="modal-facts">
        <li><span>价格</span><b>${fmtNum(meta.price || 0)} ISK</b></li>
        <li><span>押金</span><b>${fmtNum(meta.collateral || 0)} ISK</b></li>
        <li><span>物品</span><b>${fmtInt(meta.count || 0)} 件</b></li>
      </ul>
      ${list}`,
    confirmText: "关闭",
    cancelText: "",
  });
}

/** 当前角色卡的名字：「全部角色」或具体角色名，用于把口径写清楚 */
function currentCardLabel() {
  if (!state.characterId) return "全部角色";
  const hit = (state.me?.characters || []).find(
    (c) => String(c.id) === String(state.characterId)
  );
  return hit ? hit.name : "当前角色";
}

// ---------- AI 洞察 ----------
/** 后端配了模型才显示入口：没配就完全不出现，不给「点了没反应」的按钮 */
async function loadAiStatus() {
  const nav = $("sideNavAi");
  const panel = $("aiPanel");
  let enabled = false;
  try {
    const body = await api("/api/ai/status");
    enabled = Boolean(body.data && body.data.enabled);
    state.aiModel = (body.data && body.data.model) || "";
  } catch (_) {
    enabled = false;
  }
  state.aiEnabled = enabled;
  if (nav) nav.hidden = !enabled;
  if (panel) panel.hidden = !enabled;
  if (enabled) updateAiScope();
}

function updateAiScope() {
  const scope = $("aiScope");
  if (scope) {
    scope.textContent = `${currentCardLabel()} · ${state.aiModel || "模型"}`;
  }
}

/** 极简排版：把模型输出的段落 / 列表渲染成人能读的结构，不引入 markdown 库 */
function renderAiText(text) {
  const lines = String(text || "").split(/\r?\n/);
  const html = [];
  let inList = false;
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) { html.push("</ul>"); inList = false; }
      continue;
    }
    if (/^([-*•]|\d+[.、])\s+/.test(line)) {
      if (!inList) { html.push('<ul class="ai-list">'); inList = true; }
      html.push(`<li>${escapeHtml(line.replace(/^([-*•]|\d+[.、])\s+/, ""))}</li>`);
      continue;
    }
    if (inList) { html.push("</ul>"); inList = false; }
    if (/^#{1,4}\s+/.test(line)) {
      html.push(`<h4>${escapeHtml(line.replace(/^#{1,4}\s+/, ""))}</h4>`);
    } else {
      html.push(`<p>${escapeHtml(line)}</p>`);
    }
  }
  if (inList) html.push("</ul>");
  return html.join("");
}

async function runAiSummary() {
  const out = $("aiOut");
  const btn = $("btnAiSummary");
  if (!out) return;
  out.hidden = false;
  out.innerHTML = '<p class="ai-loading">正在分析当前角色卡的资产…</p>';
  if (btn) btn.disabled = true;
  const params = new URLSearchParams({ mode: state.mode });
  if (state.characterId) params.set("character_id", state.characterId);
  try {
    const body = await api("/api/ai/summary?" + params.toString(), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ character_id: state.characterId ? Number(state.characterId) : null, mode: state.mode }),
    });
    const data = body.data || {};
    out.innerHTML = `${renderAiText(data.text)}
      <p class="ai-meta">${escapeHtml(data.scope || currentCardLabel())} · ${escapeHtml(data.model || "")}
      · ${fmtInt(Math.round((data.took_ms || 0) / 1000))} 秒</p>`;
  } catch (err) {
    out.innerHTML = `<p class="ai-error">生成失败：${escapeHtml(String(err.message || err))}</p>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

async function runAiAsk() {
  const input = $("aiQuestion");
  const out = $("aiOut");
  const btn = $("btnAiAsk");
  if (!input || !out) return;
  const question = input.value.trim();
  if (!question) {
    input.focus();
    return;
  }
  out.hidden = false;
  out.innerHTML = '<p class="ai-loading">正在根据资产数据回答…</p>';
  if (btn) btn.disabled = true;
  try {
    const body = await api("/api/ai/ask", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        question,
        character_id: state.characterId ? Number(state.characterId) : null,
        mode: state.mode,
      }),
    });
    const data = body.data || {};
    out.innerHTML = `<p class="ai-q">Q：${escapeHtml(data.question || question)}</p>
      ${renderAiText(data.text)}
      <p class="ai-meta">${escapeHtml(data.scope || currentCardLabel())} · ${escapeHtml(data.model || "")}
      · ${fmtInt(Math.round((data.took_ms || 0) / 1000))} 秒</p>`;
  } catch (err) {
    out.innerHTML = `<p class="ai-error">回答失败：${escapeHtml(String(err.message || err))}</p>`;
  } finally {
    if (btn) btn.disabled = false;
  }
}

/** 空状态里的「清除筛选」：把筛选条件一次清干净 */
function clearFilters() {
  state.q = "";
  state.category = "";
  state.tech = [];
  state.locationId = "";
  state.page = 1;
  const search = $("search");
  if (search) search.value = "";
  const category = $("categoryFilter");
  if (category) category.value = "";
  const tech = $("techFilter");
  if (tech) tech.value = "";
  const location = $("locationFilter");
  if (location) location.value = "";
  loadFacets().then(refresh);
}

// ---------- 趋势 ----------
async function loadTrend() {
  const params = new URLSearchParams({ days: String(state.trendDays), mode: state.mode });
  if (state.characterId) params.set("character_id", state.characterId);
  let body;
  try {
    body = await api("/api/snapshots?" + params.toString());
  } catch (err) {
    $("trendPanel").hidden = true;
    // 关键：切了角色卡之后这个请求失败，绝不能把上一个角色的数字留在卡片上
    state.trend = null;
    $("statChange").textContent = "—";
    $("statChange").className = "";
    $("statChangeSub").textContent = `${currentCardLabel()} · 趋势加载失败`;
    $("cardChange").classList.remove("up");
    $("cardChange").classList.remove("down");
    pushLog("error", `趋势加载失败：${err.message || err}`);
    return;
  }
  const data = body.data || {};
  state.trend = data;
  renderTrendChange(data.change);
  renderTrendChart(data.points || []);
}

function renderTrendChange(change) {
  if (!change || change.delta === null || change.delta === undefined) {
    $("statChange").textContent = "—";
    $("statChangeSub").textContent = "还没有历史对比";
    return;
  }
  const up = change.delta >= 0;
  $("statChange").textContent = `${up ? "+" : ""}${fmtNum(change.delta)}`;
  $("statChange").className = up ? "up" : "down";
  const pct = change.percent === null || change.percent === undefined
    ? ""
    : ` (${up ? "+" : ""}${change.percent.toFixed(2)}%)`;
  let sub = `${change.since} 起${change.basis === "asset" ? "资产" : "净值"}${pct}`;
  // 口径退化时说明原因：那天还没有钱包数据，净值其实只是资产
  if (change.basis === "asset" && change.asset_delta !== null) {
    sub += " · 缺现金数据";
  } else if (change.asset_delta !== null && change.asset_delta !== undefined) {
    const assetUp = change.asset_delta >= 0;
    if (assetUp !== up) {
      sub += ` · 资产 ${assetUp ? "+" : ""}${fmtNum(change.asset_delta)}`;
    }
  }
  $("statChangeSub").textContent = sub;
  $("cardChange").classList.toggle("up", up);
  $("cardChange").classList.toggle("down", !up);
}

/**
 * 【较上次】卡片点开：资产变动明细。
 *
 * 后端口径与卡片上的总额差完全一致（最近两个快照日），所以明细加总对得上卡片；
 * 每行的变动再拆成「数量影响 + 价格影响」，一眼看出是囤货还是行情涨了。
 */
async function openMovement() {
  const params = new URLSearchParams({ mode: state.mode });
  if (state.characterId) params.set("character_id", state.characterId);
  let body;
  try {
    body = await api("/api/snapshots/movement?" + params.toString());
  } catch (err) {
    pushLog("error", `读取变动明细失败：${err.message || err}`);
    return;
  }
  const data = body.data || {};
  const totals = data.totals || {};
  const rows = data.rows || [];
  // 持仓没变、只有行情变动的行单独一栏，默认折叠
  const priceRows = data.price_only_rows || [];

  const signed = (v) => `${v >= 0 ? "+" : ""}${fmtNum(v)}`;
  const tone = (v) => (v >= 0 ? "mv-up" : "mv-down");
  const cell = (v, text) => `<span class="${tone(v)}">${text}</span>`;

  // 多角色才需要「角色」列；单角色时这一列全是同一个名字，纯占地方
  const owners = new Set([...rows, ...priceRows].map((r) => r.owner).filter(Boolean));
  const showOwner = owners.size > 1;

  const facts = data.detail_available
    ? `<ul class="modal-facts">
         <li><span>资产变动</span><b class="${totals.delta >= 0 ? "mv-up" : "mv-down"}">${signed(totals.delta || 0)} ISK</b></li>
         <li><span>数量影响</span><b>${signed(totals.quantity_effect || 0)}</b></li>
         <li><span>价格影响</span><b>${signed(totals.price_effect || 0)}</b></li>
         <li><span>现金变动</span><b>${
           totals.wallet_delta === null || totals.wallet_delta === undefined
             ? "—"
             : signed(totals.wallet_delta)
         }</b></li>
       </ul>`
    : "";

  const note = data.note
    ? `<p class="modal-note">${escapeHtml(data.note)}</p>`
    : "";

  // 舰船损失：名字后面挂 KM 链接，原因里补一句「含装配 N 件」
  const kmCell = (r) =>
    r.killmail && r.killmail.url
      ? ` <a class="mv-km" href="${escapeHtml(r.killmail.url)}" target="_blank" rel="noreferrer noopener"
             title="killmail #${r.killmail.id}${r.killmail.time ? ` · ${r.killmail.time}` : ""}">KM</a>`
      : "";
  const fittedNote = (r) =>
    r.killmail && r.killmail.fitted_count
      ? `<small class="muted">含装配 ${r.killmail.fitted_count} 件 · ${signed(r.killmail.fitted_value || 0)}</small>`
      : "";

  const rowHtml = (r, withOwner) => `<tr>
                   <td>${escapeHtml(r.name)}${
                     r.category_label ? `<small class="mv-kind">${escapeHtml(r.category_label)}</small>` : ""
                   }${kmCell(r)}</td>
                   ${withOwner ? `<td>${escapeHtml(r.owner || "—")}</td>` : ""}
                   <td class="muted">${escapeHtml(r.location || "—")}</td>
                   <td class="num">${
                     r.quantity_delta
                       ? `${fmtInt(r.quantity_prev)} → <b>${fmtInt(r.quantity_cur)}</b>`
                       : fmtInt(r.quantity_cur)
                   }</td>
                   <td class="num">${
                     r.value_prev
                       ? `${fmtNum(r.value_prev)} → <b>${fmtNum(r.value_cur)}</b>`
                       : fmtNum(r.value_cur)
                   }</td>
                   <td class="num">${cell(r.delta, signed(r.delta))}</td>
                   <td><button type="button" class="mv-kind mv-explain"
                               data-type="${r.type_id}" data-char="${r.character_id}"
                               title="点击查看这件物品的去向">${escapeHtml(r.kind)}</button>${
                     r.kind === "仅价格变化" ? "" : ` <small class="muted">价 ${signed(r.price_effect)}</small>`
                   }${fittedNote(r)}</td>
                 </tr>`;

  const tableHead = (withOwner) => `<thead>
             <tr>
               <th>物品</th>
               ${withOwner ? "<th>角色</th>" : ""}
               <th>地点</th>
               <th class="num">数量</th>
               <th class="num">估值</th>
               <th class="num">变动</th>
               <th>原因</th>
             </tr>
           </thead>`;

  // 主表：持仓真的动了（数量增减 / 新增 / 清空）
  const table = rows.length
    ? `<div class="modal-scroll">
         <table class="journal-table">
           ${tableHead(showOwner)}
           <tbody>${rows.map((r) => rowHtml(r, showOwner)).join("")}</tbody>
         </table>
       </div>
       ${
         data.row_count > rows.length + priceRows.length
           ? `<p class="modal-note">只显示变动最大的 ${rows.length + priceRows.length} 项（共 ${data.row_count} 项）</p>`
           : ""
       }`
    : "";

  // 折叠区：持仓没动、纯粹行情变动的行。默认收起，避免把真正的买卖操作淹掉。
  const priceTotal = priceRows.reduce((sum, r) => sum + (r.delta || 0), 0);
  const priceBox = priceRows.length
    ? `<button class="mv-toggle" type="button">
         ${data.price_only_count > priceRows.length
           ? `仅价格变化 ${priceRows.length} / ${data.price_only_count} 项`
           : `仅价格变化 ${priceRows.length} 项`}
         · 合计 <span class="${tone(priceTotal)}">${signed(priceTotal)}</span>
       </button>
       <div class="mv-price-only" hidden>
         <div class="modal-scroll">
           <table class="journal-table">
             ${tableHead(showOwner)}
             <tbody>${priceRows.map((r) => rowHtml(r, showOwner)).join("")}</tbody>
           </table>
         </div>
         <p class="modal-note">这些物品持仓数量没变，估值变化来自行情；已计入上方的资产变动合计。</p>
       </div>`
    : "";

  const emptyHint =
    !rows.length && priceRows.length
      ? `<p class="modal-note">这段时间持仓没有增减，资产变动全部来自价格波动。</p>`
      : "";

  await showModal({
    title:
      data.since && data.until
        ? `资产变动明细 · ${currentCardLabel()} · ${data.since} → ${data.until}`
        : `资产变动明细 · ${currentCardLabel()}`,
    html: `${facts}${note}${emptyHint}${table}${priceBox}
      <div class="mv-explain-out" hidden></div>`,
    confirmText: "关闭",
    cancelText: "",
    wide: true,
    // 折叠区自己管开关：不重新拉接口，就地展开/收起
    onOpen: (host) => {
      const toggle = host.querySelector(".mv-toggle");
      const box = host.querySelector(".mv-price-only");
      if (toggle && box) {
        toggle.addEventListener("click", () => {
          box.hidden = !box.hidden;
          toggle.classList.toggle("open", !box.hidden);
        });
      }
      // 原因标签：点开在下方展开这件物品的去向证据
      const panel = host.querySelector(".mv-explain-out");
      for (const btn of host.querySelectorAll(".mv-explain")) {
        btn.addEventListener("click", () => {
          loadExplain(panel, btn.dataset.type, btn.dataset.char).catch((err) =>
            pushLog("error", String(err.message || err))
          );
        });
      }
    },
  });
}

/** 去向证据的置信度配色 */
const EXPLAIN_TONE = { 高: "high", 中: "mid", 低: "low" };

function renderExplain(panel, data) {
  if (!panel) return;
  const signals = data.signals || [];
  const head = `<h4 class="mv-explain-title">去向 · ${escapeHtml(data.name || "")}
      <small class="muted">${escapeHtml(data.since || "")} → ${escapeHtml(data.until || "")}</small></h4>`;
  if (!signals.length) {
    panel.innerHTML = `${head}<p class="modal-note">
      没有任何记录能对上这件物品：可能还没结算、被丢弃、或者相关数据（合同/流水）还没抓到。
    </p>`;
    return;
  }
  panel.innerHTML = `${head}<ul class="mv-signals">${signals
    .map(
      (signal) => `<li>
        <span class="mv-conf mv-conf-${EXPLAIN_TONE[signal.confidence] || "low"}">${escapeHtml(signal.confidence)}</span>
        <b>${escapeHtml(signal.label)}</b>
        <span class="muted">${escapeHtml(signal.summary)}</span>
        ${
          signal.details && signal.details.length
            ? `<ul class="mv-signal-detail">${signal.details
                .map(
                  (row) => `<li>${
                    row.link
                      ? `<a href="${escapeHtml(row.link)}" target="_blank" rel="noreferrer noopener">${escapeHtml(row.text)}</a>`
                      : escapeHtml(row.text)
                  }</li>`
                )
                .join("")}</ul>`
            : ""
        }
      </li>`
    )
    .join("")}</ul>
    <p class="modal-note">「高」= 数据里直接写了这件物品；「中」/「低」只是同期发生，不能当成原因。</p>`;
}

/** 点【原因】标签：拉这件物品的去向证据 */
async function loadExplain(panel, typeId, characterId) {
  if (!panel) return;
  panel.hidden = false;
  panel.innerHTML = `<p class="modal-note">正在查这件物品的去向…</p>`;
  const params = new URLSearchParams({ type_id: String(typeId), mode: state.mode });
  if (characterId) params.set("character_id", String(characterId));
  const body = await api("/api/snapshots/movement/explain?" + params.toString());
  renderExplain(panel, body.data || {});
}

/** 用 SVG 手绘折线：净值主图 + 资产/现金辅助线。零依赖，hover 提示挂 <title>。 */
function renderTrendChart(points) {
  const box = $("trendChart");
  if (!points || points.length < 2) {
    $("trendPanel").hidden = false;
    box.innerHTML = `<div class="trend-empty">${
      points && points.length === 1
        ? "只有今天一个点，明天开始就能看到曲线了 · 也可以点「记一笔」多存几天"
        : "还没有快照数据。点「记一笔」开始记账。"
    }</div>`;
    return;
  }
  $("trendPanel").hidden = false;

  const W = 900;
  const H = 240;
  const PAD = { l: 74, r: 14, t: 14, b: 26 };
  const hasWallet = points.some((p) => p.has_wallet);

  // 三条序列都参与 min/max，否则净值线会跑出画布
  const series = points.map((p) => (hasWallet ? p.net_worth : p.value));
  const assets = points.map((p) => p.value);
  const wallets = points.map((p) => p.wallet || 0);
  let min = Math.min(...series, ...assets);
  let max = Math.max(...series, ...assets);
  if (max === min) {
    max = min + 1;
    min = Math.max(0, min - 1);
  }
  const span = max - min;
  const innerW = W - PAD.l - PAD.r;
  const innerH = H - PAD.t - PAD.b;
  const x = (i) => PAD.l + (i / (points.length - 1)) * innerW;
  const y = (v) => PAD.t + innerH - ((v - min) / span) * innerH;

  const path = (vals) =>
    vals.map((v, i) => `${i === 0 ? "M" : "L"}${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");

  const netLine = path(series);
  const assetLine = path(assets);
  const area = `${netLine} L${x(points.length - 1).toFixed(1)},${(PAD.t + innerH).toFixed(1)} L${PAD.l},${(PAD.t + innerH).toFixed(1)} Z`;

  const grid = [0, 0.25, 0.5, 0.75, 1]
    .map((ratio) => {
      const gy = PAD.t + innerH * ratio;
      const gv = max - span * ratio;
      return `<line x1="${PAD.l}" y1="${gy.toFixed(1)}" x2="${W - PAD.r}" y2="${gy.toFixed(1)}" class="grid"/>
              <text x="${PAD.l - 8}" y="${(gy + 3).toFixed(1)}" class="axis" text-anchor="end">${fmtNum(gv)}</text>`;
    })
    .join("");

  const dots = points
    .map((p, i) => {
      const tip = hasWallet
        ? `${p.day} · 净值 ${fmtNum(p.net_worth)} · 现金 ${fmtNum(p.wallet || 0)} · 资产 ${fmtNum(p.value)}`
        : `${p.day} · ${fmtNum(p.value)} ISK · ${fmtInt(p.items)} 行`;
      return `<circle cx="${x(i).toFixed(1)}" cy="${y(series[i]).toFixed(1)}" r="3" class="dot">
                <title>${tip}</title>
              </circle>`;
    })
    .join("");

  const first = points[0];
  const last = points[points.length - 1];
  const labels = `<text x="${PAD.l}" y="${H - 6}" class="axis">${first.day}</text>
                  <text x="${W - PAD.r}" y="${H - 6}" class="axis" text-anchor="end">${last.day}</text>`;

  const legend = hasWallet
    ? `<div class="trend-legend">
         <span><i class="sw net"></i>净值</span>
         <span><i class="sw asset"></i>资产</span>
         <span><i class="sw cash"></i>现金</span>
       </div>`
    : "";

  box.innerHTML = `${legend}<svg viewBox="0 0 ${W} ${H}" class="trend-svg" preserveAspectRatio="none">
    ${grid}
    <path d="${area}" class="area"/>
    ${hasWallet ? `<path d="${assetLine}" class="line asset"/>` : ""}
    <path d="${netLine}" class="line"/>
    ${hasWallet ? `<path d="${path(wallets)}" class="line cash"/>` : ""}
    ${dots}
    ${labels}
  </svg>`;
}

function syncUrl() {
  const params = queryParams({ page: state.page, page_size: state.pageSize });
  history.replaceState(null, "", "/?" + params.toString());
}

function readUrl() {
  const params = new URLSearchParams(location.search);
  state.characterId = params.get("character_id") || "";
  state.q = params.get("q") || "";
  state.category = params.get("category") || "";
  state.tech = params.getAll("tech");
  state.locationId = params.get("location_id") || "";
  state.mode = params.get("mode") || "sell_avg";
  state.sort = params.get("sort") || "value";
  state.order = params.get("order") || "desc";
  state.page = Math.max(1, Number(params.get("page") || 1) || 1);
  state.pageSize = Math.min(500, Math.max(1, Number(params.get("page_size") || 50) || 50));
}

// ---------- 更新作业 ----------
let logSource = null;

function pushLog(level, message) {
  $("logPanel").hidden = false;
  const body = $("logBody");
  const line = document.createElement("div");
  line.className = level;
  line.textContent = `[${level}] ${message}`;
  body.appendChild(line);
  body.scrollTop = body.scrollHeight;
}

async function triggerUpdate() {
  try {
    $("btnUpdate").disabled = true;
    $("logBody").textContent = "";
    $("logPanel").hidden = false;
    // 不传 tasks：让后端用 DEFAULT_CHAIN（含 wallet/journal/contracts/snapshot），
    // 前端写死任务列表的话，后端加了新任务这里不会跟着跑。
    const body = await api("/api/update", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        character_id: state.characterId ? Number(state.characterId) : null,
        force: $("forceUpdate").checked,
      }),
    });
    watchJob(body.id);
  } catch (err) {
    pushLog("error", String(err.message || err));
    $("btnUpdate").disabled = false;
  }
}

/** 作业结束后把界面上所有依赖数据的部分重新拉一遍。 */
async function reloadAfterJob() {
  try {
    // 角色列表可能变了（新授权 / 被删），先重拉
    state.me = await api("/api/me");
    await loadHealth();
    await loadViews();
    await loadFacets();
    renderOwnerSelect();
    await refresh(); // 里面包含 assets / summary / trend / wallet / charCards / contracts
    pushLog("ok", "界面已刷新");
  } catch (err) {
    pushLog("error", `刷新界面失败：${err.message || err}`);
  }
}

function watchJob(jobId) {
  if (logSource) logSource.close();
  logSource = new EventSource(`/api/update/${jobId}/events`);
  logSource.onmessage = (event) => {
    let payload;
    try { payload = JSON.parse(event.data); } catch (_) { return; }
    if (payload.status) {
      if (payload.status === "done" || payload.status === "error") {
        pushLog(payload.status === "done" ? "ok" : "error", `作业${payload.status === "done" ? "完成" : "失败"}`);
        logSource.close();
        logSource = null;
        $("btnUpdate").disabled = false;
        $("forceUpdate").checked = false;
        // 全部重载，不只是 facets——新角色进来后角色卡/合同/钱包都要更新
        reloadAfterJob();
      }
      return;
    }
    pushLog(payload.level || "info", (payload.message || "") + (payload.rows ? ` （${payload.rows} 行）` : ""));
  };
  logSource.onerror = () => {
    if (logSource) logSource.close();
    logSource = null;
    $("btnUpdate").disabled = false;
  };
}

// ---------- 事件绑定 ----------
function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}
function truncate(text, n) {
  const s = String(text ?? "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

let searchTimer = null;
function bind() {
  // 容错绑定：某个元素缺失只告警，不让整段初始化中断
  // （以前一个 null 会让后面所有按钮都失去响应，很难查）
  const on = (id, event, handler) => {
    const el = $(id);
    if (!el) {
      console.warn("[bind] 页面上找不到元素:", id);
      return;
    }
    el.addEventListener(event, handler);
  };

  // 技能面板跟随全局角色，不再单独维护下拉（见 loadSkills 的注释）

  on("btnDevices", "click", () =>
    openDevices().catch((err) => pushLog("error", String(err.message || err)))
  );
  on("btnLogout", "click", doLogout);
  // 邮箱账号：登录 / 注册切换
  on("emailForm", "submit", (e) => submitEmailForm(e));
  on("btnEmailMode", "click", () => setEmailMode(emailMode === "login" ? "register" : "login"));
  on("btnTogglePwd", "click", togglePasswordVisible);
  on("btnUpdate", "click", triggerUpdate);
  on("btnCloseLog", "click", () => {
    $("logPanel").hidden = true;
  });

  on("ownerSelect", "change", (e) => {
    state.characterId = e.target.value;
    state.page = 1; // 换角色必须回第一页，否则可能落在不存在的页码上
    loadFacets().then(refresh);
  });
  on("search", "input", (e) => {
    state.q = e.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(() => { state.page = 1; refresh(); }, 300);
  });
  on("locationFilter", "change", (e) => {
    state.locationId = e.target.value;
    state.page = 1;
    refresh();
  });
  on("techFilter", "change", (e) => {
    state.tech = e.target.value ? [e.target.value] : [];
    state.page = 1;
    refresh();
  });
  // 一键找高价值装备：势力 / 死亡空间 / 官员，按价值降序
  on("btnHighValue", "click", () => {
    const active = state.tech.length > 1;
    state.tech = active ? [] : ["Faction", "Deadspace", "Officer"];
    state.page = 1;
    state.sort = "value";
    state.order = "desc";
    const sel = $("techFilter");
    if (sel) sel.value = "";
    $("btnHighValue").classList.toggle("active", !active);
    refresh();
  });
  on("priceMode", "change", (e) => {
    state.mode = e.target.value;
    state.page = 1;
    refresh();
  });
  on("pageSize", "change", (e) => {
    state.pageSize = Number(e.target.value);
    state.page = 1;
    refresh();
  });
  const collapseBox = $("collapseToggle");
  if (collapseBox) {
    collapseBox.checked = state.collapse;
    collapseBox.addEventListener("change", (e) => {
      state.collapse = e.target.checked;
      state.page = 1;
      refresh();
    });
  }
  on("btnPrev", "click", () => {
    if (state.page > 1) { state.page -= 1; refresh(); }
  });
  on("btnNext", "click", () => {
    const pages = Math.max(1, Math.ceil(state.total / state.pageSize));
    if (state.page < pages) { state.page += 1; refresh(); }
  });
  for (const tab of document.querySelectorAll("#summaryDims .tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll("#summaryDims .tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.summaryDim = tab.dataset.dim;
      loadSummary();
    });
  }

  // 保存的筛选方案
  on("viewSelect", "change", (e) => {
    const id = e.target.value;
    const del = $("btnDeleteView");
    if (del) del.hidden = !id;
    if (id) applyView(id);
  });
  on("btnSaveView", "click", () => {
    saveCurrentView().catch((err) => pushLog("error", String(err.message || err)));
  });
  on("btnDeleteView", "click", () => {
    deleteCurrentView().catch((err) => pushLog("error", String(err.message || err)));
  });

  // 钱包详情
  on("cardWallet", "click", () => toggleWalletPanel());
  // 【较上次】卡片：点开物品级变动明细（口径与卡片上的总额差一致）
  on("cardChange", "click", () =>
    openMovement().catch((err) => pushLog("error", String(err.message || err)))
  );
  on("btnAiSummary", "click", () =>
    runAiSummary().catch((err) => pushLog("error", String(err.message || err)))
  );
  on("btnAiAsk", "click", () =>
    runAiAsk().catch((err) => pushLog("error", String(err.message || err)))
  );
  const aiInput = $("aiQuestion");
  if (aiInput) {
    aiInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        runAiAsk().catch((err) => pushLog("error", String(err.message || err)));
      }
    });
  }
  on("btnClearFilters", "click", () => clearFilters());
  on("btnWalletClose", "click", () => toggleWalletPanel(false));

  for (const tab of document.querySelectorAll("#walletRange .tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll("#walletRange .tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.walletDays = Number(tab.dataset.days) || 30;
      loadWalletDetail().catch((err) => pushLog("error", String(err.message || err)));
    });
  }

  on("btnColumns", "click", () =>
    editColumns().catch((err) => pushLog("error", String(err.message || err)))
  );

  // 合同：筛选切换 + 手动刷新
  for (const tab of document.querySelectorAll("#contractFilter .tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll("#contractFilter .tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.contractFilter = tab.dataset.filter || "active";
      loadContracts().catch((err) => pushLog("error", String(err.message || err)));
    });
  }
  on("btnSkillQueue", "click", () =>
    showSkillQueue().catch((err) => pushLog("error", String(err.message || err)))
  );

  // 技能：默认只看组卡片，点卡片展开/收起该组技能（网格是 innerHTML 重建的，用事件委托）
  on("skillGroups", "click", (e) => {
    const tile = e.target && e.target.closest ? e.target.closest(".skill-tile") : null;
    if (!tile) return;
    selectSkillGroup(tile.dataset.group || "");
  });
  on("skillSearch", "input", (e) => {
    state.skillQuery = e.target.value;
    renderSkillCards();
    renderSkillDetail();
  });
  on("skillGroupDetail", "click", (e) => {
    const btn = e.target && e.target.closest ? e.target.closest("[data-close]") : null;
    if (btn) selectSkillGroup("");
  });
  on("btnSkillShowAll", "click", () => {
    state.skillShowAll = !state.skillShowAll;
    syncSkillShowAllButton();
    // 组详情已经拉了全量目录，这里只做本地过滤，不重新请求
    renderSkillDetail();
  });

  on("btnContractValuate", "click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    const original = btn.textContent;
    try {
      let round = 0;
      while (round < 12) {
        round += 1;
        btn.textContent = `补齐中…(${round})`;
        const params = new URLSearchParams({ limit: "40" });
        if (state.characterId) params.set("character_id", state.characterId);
        const body = await api("/api/contracts/load-items?" + params.toString(), { method: "POST" });
        const d = body.data || {};
        pushLog("info", `第 ${round} 轮：加载 ${d.loaded} 件物品，剩余 ${d.pending} 份合同`);
        if (!d.pending) break;
      }
      await loadContracts();
      pushLog("ok", "合同估值已更新");
    } catch (err) {
      pushLog("error", `补齐失败：${err.message || err}`);
    } finally {
      btn.disabled = false;
      btn.textContent = original;
    }
  });

  on("btnContractRefresh", "click", async () => {
    const params = new URLSearchParams({ tasks: "contracts" });
    if (state.characterId) params.set("character_id", state.characterId);
    try {
      pushLog("info", "重新抓取合同…");
      await api("/api/update?" + params.toString(), { method: "POST" });
      await loadContracts();
    } catch (err) {
      pushLog("error", `刷新失败：${err.message || err}`);
    }
  });

  // 趋势：时间范围切换
  for (const tab of document.querySelectorAll("#trendRange .tab")) {
    tab.addEventListener("click", () => {
      document.querySelectorAll("#trendRange .tab").forEach((t) => t.classList.remove("active"));
      tab.classList.add("active");
      state.trendDays = Number(tab.dataset.days) || 30;
      loadTrend().catch((err) => pushLog("error", String(err.message || err)));
    });
  }

  // 立刻记一笔快照
  on("btnSnapshotNow", "click", async (e) => {
    const btn = e.currentTarget;
    btn.disabled = true;
    btn.textContent = "记录中…";
    try {
      const params = new URLSearchParams({ mode: state.mode });
      if (state.characterId) params.set("character_id", state.characterId);
      const body = await api("/api/snapshots?" + params.toString(), { method: "POST" });
      const made = body.data || [];
      pushLog(
        "ok",
        made.length
          ? `已记下 ${made[0].day}：${fmtNum(made[0].total_value)} ISK（${made[0].created ? "新建" : "覆盖今天"}）`
          : "没有可记账的资产"
      );
      await loadTrend();
    } catch (err) {
      pushLog("error", `记账失败：${err.message || err}`);
    } finally {
      btn.disabled = false;
      btn.textContent = "记一笔";
    }
  });
}

// ---------- 入口 ----------
readUrl();
bind();
$("search").value = state.q;
$("priceMode").value = state.mode;
$("pageSize").value = String(state.pageSize);
boot();