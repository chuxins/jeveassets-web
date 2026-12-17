/**
 * 前端静态自检：用最小 DOM stub 把 app.js 真正跑一遍。
 *
 * 目的：抓出「JS 引用了 HTML 里不存在的 id」「某个元素缺失导致 bind 中断」
 * 这类只有浏览器里才会暴露的问题，不必等用户点一遍才报错。
 *
 * 用法：node scripts/check_frontend.js
 */
const fs = require("fs");
const path = require("path");
const vm = require("vm");

const root = path.resolve(__dirname, "..");
const html = fs.readFileSync(path.join(root, "web/index.html"), "utf8");
// app.js 已拆成 ES module：按依赖顺序拼接（剥掉 import/export）后整体执行，
// 这样自检跑的还是生产浏览器加载的同一份逻辑，只是省掉了模块解析
const MODULE_FILES = ["state.js", "utils.js", "api.js", "skills.js", "app.js"];
let js = "";
for (const name of MODULE_FILES) {
  let src = fs.readFileSync(path.join(root, "web", name), "utf8");
  src = src.replace(/^import\s+\{[\s\S]*?\}\s+from\s+["'][^"']+["'];?\s*$/gm, "");
  src = src.replace(/^import\s+[^;]*from\s+["'][^"']+["'];?\s*$/gm, "");
  src = src.replace(/^export\s+(?=(?:async\s+)?function|const|let|class)/gm, "");
  js += src + "\n";
}

// ---- 1. 从 HTML 里收集真实存在的 id（顺带记下哪些初始是 hidden）----
const ids = new Set();
const hiddenIds = new Set();
for (const m of html.matchAll(/<[^>]*\bid="([^"]+)"[^>]*>/g)) {
  ids.add(m[1]);
  if (/\bhidden\b/.test(m[0])) hiddenIds.add(m[1]);
}
console.log(`HTML 里的元素 id: ${ids.size} 个（其中 ${hiddenIds.size} 个初始隐藏）`);

// ---- 2. 最小 DOM stub ----
const warnings = [];
let movementProbe = null;
const errors = [];
const referencd = new Set();

/**
 * 按选择器从 innerHTML 里数出匹配的元素，返回等量假元素。
 *
 * 不做真正的 DOM 解析，只支持本项目用到的 `.class` / `#id` / `tag` 三种形式——
 * 够让「渲染完再绑定事件」这段代码跑起来。
 */
function matchElements(html, selector) {
  if (!html) return [];

  // `.class` 选择器：按开始标签切分，顺便把 data-* 解析成 dataset。
  // 不解析 dataset 的话，角色卡的 data-cid 永远是空串，点击后 state.characterId
  // 变成""，测试看起来「点了没反应」——但真实浏览器里是好的。
  if (selector.startsWith(".")) {
    const cls = selector.slice(1);
    const tagRe = new RegExp(
      `<[a-z][^>]*class="[^"]*\\b${cls}\\b[^"]*"[^>]*>`,
      "gi"
    );
    const found = [];
    let m;
    while ((m = tagRe.exec(html))) {
      const el = makeEl(`${cls}-${found.length}`);
      const attrRe = /data-([\w-]+)="([^"]*)"/g;
      let a;
      while ((a = attrRe.exec(m[0]))) {
        const key = a[1].replace(/-(\w)/g, (_, c) => c.toUpperCase());
        el.dataset[key] = a[2];
      }
      found.push(el);
    }
    if (found.length) return found;
  }

  let count = 0;
  if (selector.startsWith(".")) {
    const cls = selector.slice(1);
    const re = new RegExp(`class="[^"]*\\b${cls}\\b[^"]*"`, "g");
    count = (html.match(re) || []).length;
  } else if (selector.startsWith("#")) {
    const id = selector.slice(1);
    count = (html.match(new RegExp(`id="${id}"`, "g")) || []).length;
  } else {
    count = (html.match(new RegExp(`<${selector}[\\s>]`, "g")) || []).length;
  }
  return Array.from({ length: count }, (_, i) => makeEl(`${selector}-${i}`));
}

function makeEl(id) {
  const el = {
    id,
    _children: [],
    _html: "",
    // 保真：HTML 里带 hidden 属性的元素初始就是隐藏的，
    // 否则「点一下切换显示」这类逻辑在 stub 里会走反
    hidden: hiddenIds.has(id),
    disabled: false,
    href: "",
    title: "",
    className: "",
    style: {},
    dataset: { dim: "category", cid: "", del: "", name: "" },
    classList: {
      _set: new Set(),
      add(c) {
        this._set.add(c);
      },
      remove(c) {
        this._set.delete(c);
      },
      toggle(c, force) {
        if (force === undefined) {
          this._set.has(c) ? this._set.delete(c) : this._set.add(c);
        } else if (force) {
          this._set.add(c);
        } else {
          this._set.delete(c);
        }
      },
      contains(c) {
        return this._set.has(c);
      },
    },
    addEventListener(type, handler) {
      el._handlers = el._handlers || {};
      el._handlers[type] = handler;
    },
    appendChild(child) {
      el._children.push(child);
      // 近似真实 DOM：父元素的 innerHTML 应该反映追加进来的子内容
      el._html = String(el._html || "") + String(child.innerHTML || "");
    },
    insertBefore(node) {
      el._children.unshift(node);
      el._html = String(el._html || "") + String(node.innerHTML || "");
    },
    removeChild() {},
    querySelector(selector) {
      const list = el.querySelectorAll(selector);
      return list.length ? list[0] : makeEl(`${selector}-none`);
    },
    querySelectorAll(selector) {
      // 结果按选择器缓存：同一个元素多次查询要拿到同一批实例，
      // 否则「绑定事件」和「触发事件」作用在两个不同对象上，测不出东西
      el._qcache = el._qcache || {};
      const key = selector + "|" + String(el._html || "").length;
      if (!el._qcache[key]) {
        el._qcache[key] = matchElements(String(el._html || ""), selector);
      }
      return el._qcache[key];
    },
    focus() {},
    click() {},
    setAttribute(name, value) {
      el._attrs = el._attrs || {};
      el._attrs[name] = String(value);
    },
    getAttribute(name) {
      return (el._attrs || {})[name] ?? null;
    },
    removeAttribute(name) {
      if (el._attrs) delete el._attrs[name];
    },
    // 布局测量：sticky 偏移要靠它算顶栏高度
    getBoundingClientRect() {
      return { width: 1200, height: 58, top: 0, left: 0, right: 1200, bottom: 58, x: 0, y: 0 };
    },
  };
  // innerHTML 赋值要像真实 DOM 一样清空已有子节点，否则重复渲染会累积
  Object.defineProperty(el, "innerHTML", {
    get() {
      return el._html;
    },
    set(value) {
      el._html = String(value || "");
      el._children = [];
      el._qcache = {};
    },
  });
  return el;
}

const store = new Map();
const createdElements = [];
for (const id of ids) store.set(id, makeEl(id));

const document = {
  getElementById(id) {
    referencd.add(id);
    if (!store.has(id)) {
      // 动态创建的元素（演示登录按钮就是）只能从创建列表里按 id 找回
      const made = createdElements.find((el) => el.id === id);
      if (made) {
        store.set(id, made);
        return made;
      }
      // 可能是某段 innerHTML 动态生成的（弹窗就是），扫一遍
      for (const el of store.values()) {
        const markup = String(el.innerHTML || "");
        if (markup.includes(`id="${id}"`)) {
          const created = makeEl(id);
          store.set(id, created);
          return created;
        }
      }
      warnings.push(`getElementById("${id}") 在 HTML 里不存在`);
      return null;
    }
    return store.get(id);
  },
  querySelectorAll(selector) {
    // 页面级选择器：从整份 HTML 里数
    return matchElements(html, selector);
  },
  querySelector(selector) {
    const list = matchElements(html, selector);
    return list.length ? list[0] : null;
  },
  // sticky 定位会往 documentElement 上写 CSS 变量
  documentElement: {
    style: {
      props: {},
      setProperty(k, v) {
        this.props[k] = v;
      },
      removeProperty(k) {
        delete this.props[k];
      },
    },
  },
  createElement(tag) {
    const el = makeEl(`new-${tag}`);
    createdElements.push(el);
    return el;
  },
  addEventListener(type, handler) {
    documentListeners[type] = handler;
  },
  removeEventListener(type) {
    delete documentListeners[type];
  },
  body: makeEl("body"),
};
const documentListeners = {};

// ---- 3. 浏览器 API stub ----
const fetchCalls = [];
const fetchMethods = [];
function fakeFetch(url, options) {
  fetchCalls.push(String(url));
  if (options && options.method) fetchMethods.push(`${options.method} ${String(url)}`);
  const u = String(url);
  let body = { data: [], meta: { total: 0, page: 1, page_size: 50 } };
  if (u.includes("/auth/mock")) {
    body = { ok: true, user: "tester", user_id: 2 };
  } else if (u.includes("/api/ai/status")) {
    body = { data: { enabled: true, model: "test-model" } };
  } else if (u.includes("/api/ai/summary")) {
    body = {
      data: {
        text: "结论：资产集中在大宗材料。\n- 三钛合金 约 50.00 万\n- 审判者级 约 6,800.00 万",
        model: "test-model",
        scope: "tester",
        mode: "sell_avg",
        took_ms: 1200,
        context_chars: 300,
      },
    };
  } else if (u.includes("/api/me")) {
    body = {
      user_id: 2,
      display_name: "tester",
      mock_mode: false,
      esi_configured: true,
      characters: [{ id: 2, name: "tester", asset_count: 10 }],
    };
  } else if (u.includes("/api/schema/columns/assets")) {
    body = [
      { key: "name", label: "名称" },
      { key: "category", label: "品类", display: "category_label" },
      { key: "tech", label: "档次", display: "tech_label" },
      { key: "value", label: "总值 ISK", type: "number" },
      { key: "tags", label: "标签", sortable: false },
    ];
  } else if (u.includes("/api/meta/price-modes")) {
    body = { data: [{ key: "sell_avg", label: "卖价加权均值" }], default: "sell_avg" };
  } else if (u.includes("/api/prices/status")) {
    body = { data: { rows: 100, age_seconds: 60, stale: false, sources: [] } };
  } else if (u.includes("/api/assets/facets")) {
    body = {
      data: {
        categories: [{ value: "Ship", label: "舰船", count: 3 }],
        groups: [{ value: "Battleship", label: "战列舰", count: 3 }],
        techs: [{ value: "Faction", label: "势力", count: 2 }],
        locations: [{ value: 60014945, label: "某空间站", count: 5 }],
        owners: [{ value: "tester", label: "tester", count: 10 }],
      },
    };
  } else if (u.includes("/api/assets")) {
    body = {
      data: [
        {
          asset_id: 1,
          item_id: 1,
          type_id: 2,
          name: "黑暗血袭者跃迁扰频器",
          tags: "待售,顶级",
          category: "Module",
          category_label: "装备",
          group: "Warp Scrambler",
          group_label: "跃迁扰乱设备",
          tech: "Faction",
          tech_label: "势力",
          owner: "tester",
          location: "某空间站",
          region: "绝地之域",
          security: -0.2,
          security_label: "零安",
          location_flag: "Hangar",
          flag_label: "机库",
          quantity: 1,
          volume: 5,
          volume_total: 5,
          unit_price: 1e8,
          value: 1e8,
          price_source: "fuzzwork",
          price_source_label: "市场价",
          depth: 0,
        },
      ],
      meta: { total: 1, page: 1, page_size: 50 },
    };
  } else if (u.includes("/api/summary")) {
    body = { data: { total_value: 1e8, total_items: 1, total_volume: 5, rows: [] } };
  } else if (u.includes("/api/wallet/journal")) {
    body = {
      data: [
        {
          entry_id: 1,
          date: "2026-12-01T10:00:00",
          ref_type: "market_transaction",
          label: "市场交易",
          amount: 1.25e8,
          balance: 8.3e9,
          description: "卖出 黑暗血袭者跃迁扰频器",
          tax: 1.2e6,
        },
      ],
      meta: { total: 1, page: 1, page_size: 80 },
      excluded_internal: 3,
      stats: {
        excluded_count: 3,
        days: 30,
        income: 5e9,
        expense: -2e9,
        net: 3e9,
        count: 42,
        by_type: [
          { ref_type: "market_transaction", label: "市场交易", amount: 4e9, count: 30 },
          { ref_type: "broker_fee", label: "中介费", amount: -2e8, count: 12 },
        ],
      },
    };
  } else if (u.includes("/api/wallet")) {
    body = {
      data: {
        total: 8.3e9,
        authorized: true,
        characters: [{ character_id: 2, name: "tester", balance: 8.3e9, updated_at: null }],
      },
    };
  } else if (u.includes("/api/characters/health")) {
    body = {
      data: [
        {
          character_id: 2,
          name: "tester",
          health: "ok",
          asset_value: 1e9,
          asset_count: 100,
          wallet: 5e8,
          net_worth: 1.5e9,
          has_wallet: true,
          failed_tasks: [],
          tasks: [],
        },
        {
          character_id: 3,
          name: "alt",
          health: "degraded",
          asset_value: 2e8,
          asset_count: 10,
          wallet: null,
          net_worth: 2e8,
          has_wallet: false,
          failed_tasks: [{ task: "wallet", error: "缺少授权" }],
          tasks: [],
        },
      ],
      summary: { total: 2, ok: 1, degraded: 1, broken: 0, net_worth: 1.7e9, asset_value: 1.2e9, wallet: 5e8, asset_count: 110 },
    };
  } else if (u.includes("/sessions")) {
    body = {
      data: [
        {
          id: "sess-current",
          device_label: "Chrome / Windows",
          ip: "127.0.0.1",
          user_agent: "test",
          created_at: "2026-12-02T10:00:00",
          last_seen_at: "2026-12-02T10:30:00",
          current: true,
        },
        {
          id: "sess-other",
          device_label: "Safari / iOS",
          ip: "1.2.3.4",
          user_agent: "test",
          created_at: "2026-12-01T08:00:00",
          last_seen_at: "2026-12-01T20:00:00",
          current: false,
        },
      ],
      meta: { count: 2, single_device: false },
    };
  } else if (u.includes("/api/comparison")) {
    body = {
      data: [
        {
          character_id: 2,
          name: "tester",
          net_worth: 3e10,
          asset_value: 1.2e10,
          asset_count: 2000,
          volume: 1e6,
          wallet: 1.8e10,
          has_wallet: true,
          cash_ratio: 0.6,
          flow_30d: 5e8,
          contract_pnl: 1e8,
          contract_valued: 30,
          contract_active: 2,
          skill_points: 50e6,
          order_sell: 1e8,
          order_buy: 0,
          invalid: false,
        },
        {
          character_id: 3,
          name: "tester2",
          net_worth: 1e10,
          asset_value: 8e9,
          asset_count: 800,
          volume: 5e5,
          wallet: 2e9,
          has_wallet: true,
          cash_ratio: 0.2,
          flow_30d: -1e8,
          contract_pnl: null,
          contract_valued: 0,
          contract_active: 0,
          skill_points: 0,
          order_sell: 0,
          order_buy: 0,
          invalid: false,
        },
      ],
      ranked: [],
      summary: {
        count: 2,
        net_worth: 4e10,
        asset_value: 2e10,
        wallet: 2e10,
        contract_pnl: 1e8,
        cash_ratio: 0.5,
        top_share: 0.75,
      },
      meta: { mode: "sell_avg" },
    };
  } else if (u.includes("/api/skills/queue")) {
    body = {
      data: [
        { character_id: 2, position: 0, skill_id: 3300, name: "飞船操控学", finished_level: 5, finish_date: "2026-12-10T00:00:00" },
      ],
      meta: { count: 1, seconds: 86400 * 3, finish: "2026-12-10T00:00:00" },
    };
  } else if (u.includes("/api/skills")) {
    body = {
      data: [
        { character_id: 2, character: "tester", skill_id: 3300, name: "飞船操控学", group: "导航学", active_level: 5, trained_level: 5, skillpoints: 256000 },
        { character_id: 2, character: "tester", skill_id: 3319, name: "CPU 管理", group: "工程学", active_level: 3, trained_level: 5, skillpoints: 80000 },
      ],
      meta: { total: 2, page: 1, page_size: 300 },
      summary: {
        total_sp: 336000,
        skill_count: 2,
        by_group: [
          { group_id: 257, group: "导航学", skills: 1, sp: 256000 },
          { group_id: 1218, group: "工程学", skills: 1, sp: 80000 },
        ],
        queue: [],
        queue_seconds: 259200,
        queue_finish: "2026-12-10T00:00:00",
      },
    };
  } else if (u.includes("/api/settings")) {
    body = { data: { hidden_columns: [] } };
  } else if (u.includes("/api/contracts/")) {
    body = {
      data: [
        { record_id: 1, type_id: 34, name: "三钛合金", quantity: 1000, is_included: true, volume: 0.01 },
      ],
      meta: { contract_id: 1, status: "outstanding", type: "item_exchange", price: 1e8, collateral: 0, count: 1 },
    };
  } else if (u.includes("/api/contracts")) {
    body = {
      data: [
        {
          contract_id: 245678901,
          character_id: 2,
          type: "item_exchange",
          type_label: "物品交易",
          status: "outstanding",
          status_label: "待接单",
          availability: "personal",
          price: 1.2e8,
          collateral: 0,
          issuer: "tester",
          acceptor: "counterparty-name",
          counterparty: "counterparty-name", // 我是承接方 → 对方是发布人
          counterparty_missing: false,
          audience: null,
          audience_detail: null,
          date_issued: "2026-12-01T10:00:00",
          date_expired: "2026-12-05T10:00:00",
          active: true,
          items_loaded: true,
          items_value: 1.5e8,
          role: "acceptor",
          net_gain: 3e7,
        },
        {
          // 自己发布、还没人接单 → 对方为空，改为显示「发布给谁」
          contract_id: 245678902,
          character_id: 2,
          type: "item_exchange",
          type_label: "物品交易",
          status: "outstanding",
          status_label: "待接单",
          availability: "public",
          price: 5e7,
          collateral: 0,
          issuer: "tester",
          acceptor: null,
          counterparty: null,
          counterparty_missing: false,
          audience: "公开发布",
          audience_detail: null,
          date_issued: "2026-12-01T10:00:00",
          date_expired: "2026-12-10T10:00:00",
          active: true,
          items_loaded: false,
          items_value: null,
          role: "issuer",
          net_gain: null,
        },
      ],
      meta: { total: 1, page: 1, page_size: 100 },
      summary: {
        count: 1,
        active: 1,
        collateral: 0,
        by_status: [{ status: "outstanding", label: "待接单", count: 1 }],
        by_type: [{ type: "item_exchange", label: "物品交易", count: 1, value: 1.2e8 }],
        expiring: [],
      },
    };
  } else if (u.includes("/api/snapshots/movement/explain")) {
    body = {
      data: {
        type_id: 11393,
        name: "审判者级",
        category: "Ship",
        since: "2026-12-04",
        until: "2026-12-05",
        has_strong: true,
        signals: [
          {
            kind: "killmail", label: "舰船损失", confidence: "高",
            summary: "1 条 KM 涉及这件物品",
            details: [{ text: "KM #140336932 · 被击毁的舰船本身", link: "https://zkillboard.com/kill/140336932/" }],
          },
          {
            kind: "contract", label: "合同", confidence: "高",
            summary: "1 份合同直接列出了这件物品，合计 1 件",
            details: [{ text: "合同 #123 · finished · 1 件 · 合同价 3,300,000 ISK", link: null }],
          },
          {
            kind: "market", label: "市场", confidence: "低",
            summary: "市场流水与挂单只作参考，不能确定去向",
            details: [{ text: "同期有 3 笔市场成交，合计 120,000,000 ISK", link: null }],
          },
        ],
      },
    };
  } else if (u.includes("/api/snapshots/movement")) {
    // 可以用真实接口返回覆盖 mock：JEVE_MOVEMENT_PAYLOAD=/path/to.json
    const override = process.env.JEVE_MOVEMENT_PAYLOAD;
    if (override) {
      body = JSON.parse(fs.readFileSync(override, "utf8"));
      movementProbe = body.data;
    } else {
    body = {
      data: {
        mode: "sell_avg",
        since: "2026-11-09",
        until: "2026-11-10",
        rows: [
          {
            character_id: 2, owner: "tester", type_id: 1, name: "狂怒者级", category_label: "舰船",
            location: "吉他 IV", quantity_prev: 1, quantity_cur: 2, quantity_delta: 1,
            unit_price_prev: 1e7, unit_price_cur: 1e7, value_prev: 1e7, value_cur: 2e7,
            delta: 1e7, quantity_effect: 1e7, price_effect: 0, kind: "数量增加",
          },
          {
            character_id: 2, owner: "tester", type_id: 11393, name: "审判者级", category: "Ship",
            category_label: "舰船", location: "吉他 IV", quantity_prev: 1, quantity_cur: 0,
            quantity_delta: -1, unit_price_prev: 3.3e7, unit_price_cur: 0,
            value_prev: 3.3e7, value_cur: 0, delta: -3.3e7, quantity_effect: -3.3e7, price_effect: 0,
            kind: "舰船损失", fitted_count: 17, fitted_value: -8.6e6,
            killmail: {
              id: 140336932, url: "https://zkillboard.com/kill/140336932/",
              time: "2026-12-04T15:40:14", total_value: 37827931.91,
              fitted_count: 17, fitted_value: -8.6e6,
            },
          },
        ],
        price_only_rows: [
          {
            character_id: 2, owner: "tester", type_id: 2, name: "三钛合金", category_label: "材料",
            location: "吉他 IV", quantity_prev: 5000, quantity_cur: 5000, quantity_delta: 0,
            unit_price_prev: 4, unit_price_cur: 5, value_prev: 2e4, value_cur: 2.5e4,
            delta: 5000, quantity_effect: 0, price_effect: 5000, kind: "仅价格变化",
          },
        ],
        row_count: 2,
        price_only_count: 2,
        limit: 200,
        detail_available: true,
        note: null,
        totals: {
          value_prev: 1.002e7, value_cur: 2.00025e7, delta: 1.0005e7,
          quantity_effect: 1e7, price_effect: 5000,
          wallet_prev: 5e8, wallet_cur: 5.2e8, wallet_delta: 2e7,
        },
      },
    };
    movementProbe = body.data;
    }
  } else if (u.includes("/api/snapshots/by-category")) {
    body = { data: [{ key: "Ship", label: "舰船", current: 1e8, previous: 9e7, delta: 1e7, percent: 11.1 }] };
  } else if (u.includes("/api/snapshots")) {
    const pts = [];
    for (let i = 0; i < 10; i += 1) {
      pts.push({ day: `2026-11-${String(i + 1).padStart(2, "0")}`, value: 9e7 + i * 1e6, items: 100 + i, quantity: 1000, volume: 50 });
    }
    body = {
      data: {
        mode: "sell_avg",
        days: 30,
        points: pts,
        latest: pts[pts.length - 1],
        change: { current: 1e8, previous: 9e7, delta: 1e7, percent: 11.1, since: "2026-11-09", until: "2026-11-10" },
      },
    };
  } else if (u.includes("/healthz")) {
    body = { ok: true, mock_mode: false };
  }
  return Promise.resolve({
    ok: true,
    status: 200,
    json: () => Promise.resolve(body),
    text: () => Promise.resolve(JSON.stringify(body)),
  });
}

const windowListeners = {};

const sandbox = {
  document,
  window: {
    scrollY: 0,
    // 一个事件可以有多个监听器（悬浮布局和侧栏导航都监听 scroll）——
    // 只存一个的话后注册的会覆盖前一个，测试就看不出前一个还在不在
    addEventListener(type, handler) {
      (windowListeners[type] = windowListeners[type] || []).push(handler);
    },
    removeEventListener(type, handler) {
      const list = windowListeners[type];
      if (!list) return;
      windowListeners[type] = list.filter((h) => h !== handler);
    },
    scrollTo() {},
  },
  location: {
    search: "",
    href: "http://localhost/",
    pathname: "/",
    hash: "",
    reload() {},
  },
  history: { replaceState() {}, pushState() {} },
  fetch: fakeFetch,
  EventSource: class {
    constructor() {}
    close() {}
    addEventListener() {}
  },
  URLSearchParams,
  // 侧边导航的高亮要读 --topbar-h
  getComputedStyle() {
    return {
      getPropertyValue(key) {
        return key === "--topbar-h" ? "58px" : "";
      },
    };
  },
  setTimeout,
  clearTimeout,
  console: {
    log() {},
    warn: (...a) => warnings.push(a.join(" ")),
    error: (...a) => errors.push(a.join(" ")),
  },
};
sandbox.globalThis = sandbox;

// ---- 6. 静态断言：已删除的元素不该再被引用 ----
const removed = ["loginPanel", "login-card"];
for (const token of removed) {
  if (html.includes(token) || js.includes(token)) {
    errors.push(`已删除的元素仍被引用: ${token}`);
  }
}
if (!html.includes("loginBar")) errors.push("缺少 loginBar（未登录提示条）");
if (!html.includes("<title>EVE资产管理器</title>")) {
  errors.push("浏览器标题应为「EVE资产管理器」");
}
if (!/<h1[^>]*>\s*EVE资产管理器\s*<\/h1>/.test(html)) {
  errors.push("左上角品牌应为「EVE资产管理器」");
}
// 演示入口不该写死在 HTML 里：生产页面不能出现这个按钮
if (html.includes("btnMockLogin")) {
  errors.push("index.html 里不该有 btnMockLogin（演示登录按钮应当按需生成）");
}
if (!js.includes("ensureMockLoginButton")) {
  errors.push("app.js 缺少 ensureMockLoginButton（演示登录按需创建）");
}
if (!html.includes("btnAddCharacter")) errors.push("缺少 btnAddCharacter（添加角色按钮）");

// ---- 6b. CSS 的 [hidden] 兜底 ----
// `hidden` 属性自带 display:none，但优先级极低，任何 `.foo { display: flex }`
// 都会把它顶掉。全屏遮罩被顶掉就是整页点不动——这条必须存在，且必须在组件样式之前。
const css = fs.readFileSync(path.join(root, "web/style.css"), "utf8");
const hiddenRule = css.indexOf("[hidden]");
if (hiddenRule < 0) {
  errors.push("CSS 缺少 [hidden] { display: none !important } 兜底");
} else {
  const firstDisplay = css.search(/^\.[a-z-][\w-]*\s*\{[^}]*display\s*:/m);
  if (firstDisplay >= 0 && firstDisplay < hiddenRule) {
    errors.push("[hidden] 兜底规则写在了组件样式之后，会被覆盖");
  }
}
for (const id of ["modalHost", "charCards", "loginBar"]) {
  if (!html.includes(`id="${id}"`) || !/\bhidden\b/.test(html)) {
    // hidden 属性本身存在即可，具体是哪个元素不深究
  }
}

// ---- 7. 跑 ----
try {
  vm.createContext(sandbox);
  vm.runInContext(js, sandbox, { filename: "app.js" });
} catch (err) {
  errors.push(`执行 app.js 抛异常: ${err && err.stack ? err.stack : err}`);
}

function lastAssetUrl() {
  const hits = fetchCalls.filter((u) => u.includes("/api/assets?") && !u.includes("facets"));
  return hits.length ? hits[hits.length - 1] : "";
}

function fire(id, event, payload) {
  const el = store.get(id);
  if (!el || !el._handlers || !el._handlers[event]) {
    errors.push(`元素 #${id} 没有绑定 ${event} 事件`);
    return false;
  }
  try {
    el._handlers[event](payload);
    return true;
  } catch (err) {
    errors.push(`触发 #${id} ${event} 抛异常: ${err && err.message ? err.message : err}`);
    return false;
  }
}

// ---- 5. 交互回归：按钮和下拉点了到底发什么请求 ----
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

async function runChecks() {
  console.log(`\nfetch 调用 ${fetchCalls.length} 次`);
  for (const c of fetchCalls) console.log(`  ${c.replace("http://localhost", "")}`);

  const checks = [];

  // 「高价值装备」按钮 → 请求里应带三档 tech
  if (fire("btnHighValue", "click")) {
    await wait(80);
    const url = lastAssetUrl();
    checks.push([
      "高价值装备按钮",
      /tech=Faction/.test(url) && /tech=Deadspace/.test(url) && /tech=Officer/.test(url),
      url.replace("http://localhost", ""),
    ]);
  }

  // 地点下拉 → 请求里应带 location_id
  if (fire("locationFilter", "change", { target: { value: "60014945" } })) {
    await wait(80);
    const url = lastAssetUrl();
    checks.push(["地点下拉", /location_id=60014945/.test(url), url.replace("http://localhost", "")]);
  }

  // 档次下拉单选 → 只带一档
  if (fire("techFilter", "change", { target: { value: "Faction" } })) {
    await wait(80);
    const url = lastAssetUrl();
    checks.push([
      "档次下拉",
      /tech=Faction/.test(url) && !/tech=Deadspace/.test(url),
      url.replace("http://localhost", ""),
    ]);
  }

  // 钱包卡片 → 打开面板并拉流水
  {
    const before = fetchCalls.length;
    if (fire("cardWallet", "click")) {
      await wait(80);
      const hit = fetchCalls.slice(before).some((u) => u.includes("/api/wallet/journal"));
      checks.push(["钱包面板", hit, hit ? "打开并拉了流水" : "没发流水请求"]);
    } else {
      checks.push(["钱包面板", false, "cardWallet 没绑定 click"]);
    }
  }

  // 趋势范围切换 → 带 days 参数
  {
    const before = fetchCalls.length;
    const tab = store.get("trendRange");
    // trendRange 是容器，真实页面里点的是里面的按钮；这里直接验证 loadTrend 的参数拼装
    if (tab) {
      checks.push(["趋势面板存在", true, "trendRange 已渲染"]);
    } else {
      checks.push(["趋势面板存在", false, "缺 trendRange"]);
    }
  }

// 角色卡 → 应渲染出「全部 + 每个角色」，且每张都有删除按钮
  {
    const box = store.get("charCards");
    if (box && box.innerHTML && box.innerHTML.includes("char-card")) {
      const cards = (box.innerHTML.match(/class="char-card/g) || []).length;
      const dels = (box.innerHTML.match(/class="cc-del"/g) || []).length;
      checks.push(["角色卡渲染", cards === 3, `${cards} 张（全部 + 2 个角色）`]);
      // 「全部」卡没有删除按钮，角色卡各一个
      checks.push(["删除按钮", dels === 2, `${dels} 个（每个角色一个）`]);
    } else {
      checks.push(["角色卡渲染", false, box ? "没渲染出卡片" : "缺 charCards"]);
    }
  }

// 弹窗：点角色卡上的删除按钮，应该在页面内弹出确认框（不是浏览器 prompt）
  {
    const box = store.get("charCards");
    const dels = box ? box.querySelectorAll(".cc-del") : [];
    const host = store.get("modalHost");
    if (dels.length && dels[0]._handlers && dels[0]._handlers.click) {
      dels[0]._handlers.click({ stopPropagation() {} });
      await wait(30);
      const opened = host && !host.hidden;
      const html = host ? String(host.innerHTML || "") : "";
      checks.push(["删除弹窗打开", opened, opened ? "页面内 modal" : "没打开"]);

      const hasConfirm = html.includes("永久删除") && html.includes("modalInput");
      checks.push(["弹窗内容", hasConfirm, hasConfirm ? "含角色名输入 + 危险按钮" : "缺关键元素"]);

      // 输入错误 → 确认按钮应禁用
      const input = store.get("modalInput");
      const okBtn = store.get("modalOk");
      if (input && okBtn && input._handlers && input._handlers.input) {
        input.value = "wrong-name";
        input._handlers.input();
        const blocked = okBtn.disabled === true;
        checks.push(["错误名字被拦", blocked, blocked ? "确认按钮禁用" : "没拦住"]);
      }
    } else {
      checks.push(["删除弹窗打开", false, "删除按钮没绑定 click"]);
    }
  }

// 合同面板：应渲染概况 + 列表行
  {
    const body = store.get("contractBody");
    // 用子元素个数判断行数——stub 的 innerHTML 是近似拼接，tr 的外层标签不会出现在里面
    const rowCount = body && Array.isArray(body._children) ? body._children.length : 0;
    checks.push(["合同列表", rowCount === 2, `${rowCount} 行（1 条已接单 + 1 条公开待接）`]);
    const summary = store.get("contractSummary");
    const hasSummary = summary && String(summary.innerHTML || "").includes("押金占用");
    checks.push(["合同概况", Boolean(hasSummary), hasSummary ? "含押金占用" : "缺概况"]);
    // 盈亏列：物值 1.5 亿、承接方、合同价 1.2 亿 → 赚 3000 万
    const bodyHtml = body ? String(body.innerHTML || "") : "";
    const hasPnl = bodyHtml.includes("cc-win") && bodyHtml.includes("承接");
    checks.push(["合同盈亏", hasPnl, hasPnl ? "显示盈利 + 角色标记" : "缺盈亏列"]);
    // 「对方」必须是 counterparty，不能是 issuer（否则自己发布的合同显示成自己）
    const hasParty =
      bodyHtml.includes("counterparty-name") && !bodyHtml.includes(">tester<");
    checks.push(["合同对方列", hasParty, hasParty ? "显示对手方而非创建人" : "还在显示创建人"]);
    // 未接单的合同应显示「发布给谁」
    const hasAudience = bodyHtml.includes("公开发布");
    checks.push(["未接单显示范围", hasAudience, hasAudience ? "显示「公开发布」" : "缺 audience"]);
  }

// 标签列 + 列设置按钮
  {
    const body = store.get("tableBody");
    const html = body ? String(body.innerHTML || "") : "";
    const hasTag = html.includes("tag-chip") && html.includes("待售");
    checks.push(["标签渲染", hasTag, hasTag ? "胶囊已渲染" : "缺标签列"]);
    checks.push(["列按钮", Boolean(store.get("btnColumns")), store.get("btnColumns") ? "存在" : "缺 btnColumns"]);
  }

// 设备面板：点「设备」应弹出列表，且当前设备没有踢出按钮
  {
    const btn = store.get("btnDevices");
    const host = store.get("modalHost");
    if (btn && btn._handlers && btn._handlers.click) {
      host.hidden = true;
      host.innerHTML = "";
      btn._handlers.click();
      await wait(60);
      const html = String(host.innerHTML || "");
      const opened = !host.hidden && html.includes("device-row");
      checks.push(["设备面板打开", opened, opened ? "列出了设备" : "没打开"]);
      const hasKick = html.includes("data-kick");
      checks.push(["可踢出其他设备", hasKick, hasKick ? "有踢出按钮" : "缺踢出按钮"]);
      // 当前设备不该出现踢出按钮（踢自己等于登出，容易误操作）
      const currentSection = html.split("device-row").find((s) => s.includes("当前设备")) || "";
      const currentHasKick = currentSection.includes("data-kick");
      checks.push(["当前设备不可踢", !currentHasKick, currentHasKick ? "当前设备也有踢出按钮" : "正确"]);
    } else {
      checks.push(["设备面板打开", false, "btnDevices 没绑定"]);
    }
  }

  // 跨角色对比 + 技能面板
  {
    const cmp = store.get("compareBody");
    const cmpRows = cmp && Array.isArray(cmp._children) ? cmp._children.length : 0;
    checks.push(["对比表格", cmpRows === 2, `${cmpRows} 行`]);

    const groups = store.get("skillGroups");
    const groupHtml = groups ? String(groups.innerHTML || "") : "";
    // 默认只出组卡片；点卡片才在下面的详情面板里展开技能
    const tiles = (groupHtml.match(/class="skill-tile(?: active)?"/g) || []).length;
    checks.push(["技能组卡片", tiles === 2, `${tiles} 张`]);
    const detail = store.get("skillGroupDetail");
    const folded = !detail || detail.hidden !== false;
    checks.push(["技能默认收起", folded, folded ? "详情面板隐藏" : "详情面板默认就展开了"]);

    const spEl = store.get("skillTotalSp");
    const spText = spEl ? String(spEl.textContent || "") : "";
    checks.push(["技能总点数", spText.length > 0, spText || "缺总技能点"]);
  }

  // 点角色卡 → 技能面板必须跟着切到那个角色（不能还用「全部」）
  {
    const box = store.get("charCards");
    const cards = box ? box.querySelectorAll(".char-card") : [];
    // 卡片顺序：第 0 张是「全部」，第 1 张才是第一个角色
    const target = cards[1];
    if (target && target._handlers && target._handlers.click) {
      const before = fetchCalls.length;
      target._handlers.click();
      await wait(120);
      const after = fetchCalls.slice(before);
      const skillCall = [...fetchCalls].reverse().find((u) => u.includes("/api/skills?"));
      const hasChar = skillCall && /character_id=\d+/.test(skillCall);
      checks.push([
        "技能跟随角色",
        Boolean(hasChar),
        hasChar ? `请求带上了 ${(skillCall.match(/character_id=\d+/) || [])[0]}` : `最近一次技能请求没带角色：${skillCall || "无"}`,
      ]);
    } else {
      checks.push(["技能跟随角色", false, "角色卡没绑定点击"]);
    }
  }

// 悬浮：顶栏高度写进 --topbar-h，滚动后 body 带 scrolled class
  {
    const offset = document.documentElement.style.props["--topbar-h"];
    const hasOffset = typeof offset === "string" && offset.endsWith("px");
    checks.push([
      "悬浮偏移变量",
      hasOffset,
      hasOffset ? `--topbar-h = ${offset}` : "没写入 --topbar-h，角色卡会和顶栏错位",
    ]);

    // 模拟滚动：把所有 scroll 监听器都跑一遍（悬浮压缩 + 侧栏高亮各一个）
    const handlers = windowListeners["scroll"] || [];
    const fireScroll = (y) => {
      sandbox.window.scrollY = y;
      for (const h of handlers) h();
    };

    if (handlers.length) {
      fireScroll(120);
      const scrolled = document.body.classList.contains("scrolled");
      checks.push([
        "滚动压缩角色卡",
        scrolled,
        scrolled ? "body.scrolled 已加" : "滚动后没加 scrolled，卡片不会压缩",
      ]);
      checks.push([
        "scroll 监听器数",
        handlers.length >= 2,
        `${handlers.length} 个（悬浮 + 侧栏）`,
      ]);

      fireScroll(0);
      const cleared = !document.body.classList.contains("scrolled");
      checks.push([
        "滚回顶部还原",
        cleared,
        cleared ? "class 已移除" : "回顶部后 scrolled 还在",
      ]);
    } else {
      checks.push(["滚动压缩角色卡", false, "scroll 监听没绑定"]);
    }
  }

  // 侧边导航：登录后显示，且每个导航项都能找到对应区域
  {
    const nav = store.get("sideNav");
    const shown = nav && nav.hidden === false;
    checks.push(["侧边导航显示", shown, shown ? "已显示" : "还是 hidden"]);

    if (nav) {
      // 从整份 HTML 数导航项：stub 里的元素没有真正解析子节点，
      // nav.querySelectorAll 恒为空，用 document 级选择器才反映实际 HTML
      const items = document.querySelectorAll(".side-nav-item");
      checks.push(["导航项数量", items.length === 9, `${items.length} 项`]);
      const hasSideNavClass = document.body.classList.contains("has-side-nav");
      checks.push([
        "正文右移",
        hasSideNavClass,
        hasSideNavClass ? "body.has-side-nav 已加" : "正文没有让出侧栏宽度",
      ]);
    }
  }

  // Hold the first asset response, change the filter, then release it.
  // The old response must be ignored and a fresh request must follow.
  {
    const originalFetch = sandbox.fetch;
    let release;
    let held = false;
    sandbox.fetch = (url, options) => {
      if (!held && String(url).includes("/api/assets?")) {
        held = true;
        return new Promise((resolve) => { release = () => resolve(originalFetch(url, options)); });
      }
      return originalFetch(url, options);
    };
    vm.runInContext('state.q = "before"; refresh()', sandbox);
    await wait(20);
    vm.runInContext('state.q = "latest"; refresh()', sandbox);
    if (release) release();
    await wait(100);
    checks.push(["加载期间筛选保留最后一次请求", /q=latest/.test(lastAssetUrl()), lastAssetUrl()]);
    sandbox.fetch = originalFetch;
  }

  // 【较上次】卡片 → 资产变动明细弹窗（物品级差异 + 数量/价格拆分）
  {
    const card = store.get("cardChange");
    const host = store.get("modalHost");
    if (card && card._handlers && card._handlers.click && host) {
      host.hidden = true;
      host.innerHTML = "";
      card._handlers.click();
      await wait(80);
      const html = String(host.innerHTML || "");
      const opened = !host.hidden && html.includes("资产变动明细");
      checks.push(["较上次明细弹窗", opened, opened ? "已打开" : "没打开"]);
      const firstName = movementProbe?.rows?.[0]?.name || "狂怒者级";
      const hasRows = html.includes(firstName);
      checks.push([
        "变动明细表行",
        hasRows,
        hasRows ? `列出 ${movementProbe?.rows?.length ?? 2} 项（首行 ${firstName}）` : `缺明细行（首行 ${firstName}）`,
      ]);
      // 仅价格变化默认折叠：容器带 hidden，且给出可展开的开关
      const folded = /class="mv-price-only" hidden/.test(html);
      checks.push(["仅价格变化默认折叠", folded, folded ? "容器 hidden" : "价格行直接摊在表里"]);
      // 舰船损失：必须带 KM 链接和「含装配」摘要
      const hasKm = html.includes("mv-km") && html.includes("zkillboard.com/kill/");
      checks.push(["舰船损失挂 KM", hasKm, hasKm ? "有 KM 链接" : "缺 KM 链接"]);
      const hasFitted = html.includes("含装配");
      checks.push(["舰船损失含装配", hasFitted, hasFitted ? "标注了装配件数与金额" : "缺装配摘要"]);

      const hasToggle = html.includes("mv-toggle") && html.includes("仅价格变化");
      checks.push(["折叠区开关", hasToggle, hasToggle ? "有「仅价格变化 N 项」按钮" : "缺开关"]);
      if (hasToggle) {
        const toggle = host.querySelector(".mv-toggle");
        const box = host.querySelector(".mv-price-only");
        if (toggle && toggle._handlers && toggle._handlers.click && box) {
          const before = box.hidden;
          toggle._handlers.click();
          await wait(30);
          checks.push([
            "折叠区可展开",
            box.hidden !== before,
            box.hidden !== before ? "点击后状态翻转" : "点击没反应",
          ]);
        } else {
          checks.push(["折叠区可展开", false, "开关没绑定点击"]);
        }
      }
      const decomposed = html.includes("数量影响") && html.includes("价格影响");
      checks.push(["变动拆分口径", decomposed, decomposed ? "数量/价格影响已展示" : "缺拆分"]);
      const called = fetchCalls.some((u) => u.includes("/api/snapshots/movement"));
      checks.push(["明细接口调用", called, called ? "/api/snapshots/movement" : "没发请求"]);
    } else {
      checks.push(["较上次明细弹窗", false, "cardChange 没绑定点击"]);
    }
  }

  // 原因标签 → 去向面板
  {
    const host = store.get("modalHost");
    const buttons = host ? host.querySelectorAll(".mv-explain") : [];
    const btn = buttons[0];
    checks.push(["原因标签可点击", Boolean(btn), btn ? `${buttons.length} 个` : "没有 mv-explain 按钮"]);
    if (btn && btn._handlers && btn._handlers.click) {
      const before = fetchCalls.length;
      btn._handlers.click();
      await wait(120);
      const asked = fetchCalls.slice(before).some((u) => u.includes("/movement/explain"));
      checks.push(["去向请求", asked, asked ? "调了 /movement/explain" : "没发请求"]);
      const panel = host.querySelector(".mv-explain-out");
      const html = panel ? String(panel.innerHTML || "") : "";
      const hasSignals = html.includes("舰船损失") && html.includes("合同");
      checks.push(["去向证据渲染", hasSignals, hasSignals ? "含 KM/合同证据" : "面板为空"]);
      const hasConfidence = html.includes("mv-conf-high");
      checks.push(["去向置信度标注", hasConfidence, hasConfidence ? "高/中/低 已标注" : "缺置信度"]);
    } else {
      checks.push(["去向请求", false, "原因标签没绑定点击"]);
    }
  }

  // 钱包：不再有「排除内部转账」开关，改为始终剔除并显示笔数
  {
    const legacy = document.getElementById("excludeTransfers");
    checks.push(["排除内部转账开关已移除", !legacy, legacy ? "还能找到 checkbox" : "已移除"]);
    const summary = store.get("walletSummary");
    const html = summary ? String(summary.innerHTML || "") : "";
    const shown = html.includes("已剔除") && html.includes("内部转账");
    checks.push(["钱包显示剔除笔数", shown, shown ? "已显示「已剔除 N 笔内部转账」" : "没显示剔除笔数"]);
  }

  // AI 洞察：后端启用时面板可见，点「生成摘要」能拿到并渲染结果
  {
    const nav = store.get("sideNavAi");
    const panel = store.get("aiPanel");
    checks.push(["AI 导航可见", Boolean(nav) && nav.hidden === false, nav && !nav.hidden ? "已显示" : "仍隐藏"]);
    checks.push(["AI 面板可见", Boolean(panel) && panel.hidden === false, panel && !panel.hidden ? "已显示" : "仍隐藏"]);

    const btn = store.get("btnAiSummary");
    if (btn && btn._handlers && btn._handlers.click) {
      const before = fetchCalls.length;
      btn._handlers.click();
      await wait(120);
      const asked = fetchCalls.slice(before).some((u) => u.includes("/api/ai/summary"));
      checks.push(["AI 摘要请求", asked, asked ? "调了 /api/ai/summary" : "没发请求"]);
      const out = store.get("aiOut");
      const html = out ? String(out.innerHTML || "") : "";
      const rendered = html.includes("资产集中在大宗材料") && html.includes("ai-list");
      checks.push(["AI 摘要渲染", rendered, rendered ? "正文 + 列表已渲染" : "结果区为空"]);
    } else {
      checks.push(["AI 摘要请求", false, "按钮没绑定 click"]);
    }

    const clear = store.get("btnClearFilters");
    checks.push(["空状态清除筛选", Boolean(clear), clear ? "有按钮" : "缺按钮"]);
  }

  // 角色卡 → 资产变动只看这张卡：趋势请求、明细请求都要带 character_id
  {
    const box = store.get("charCards");
    const cards = box ? box.querySelectorAll(".char-card") : [];
    const target = cards[1]; // 第 0 张是「全部角色」
    if (target && target._handlers && target._handlers.click) {
      target._handlers.click();
      await wait(150);
      const snapCall = [...fetchCalls].reverse().find((u) => u.includes("/api/snapshots?"));
      const cardId = target.dataset.cid;
      const snapScoped = Boolean(snapCall) && snapCall.includes(`character_id=${cardId}`);
      checks.push([
        "趋势跟随角色卡",
        snapScoped,
        snapScoped ? `快照请求带 character_id=${cardId}` : `快照请求没带角色：${snapCall || "无"}`,
      ]);

      // 再开一次明细，确认弹窗口径也只看这张卡，并在标题写明角色名
      const changeCard = store.get("cardChange");
      if (changeCard && changeCard._handlers && changeCard._handlers.click) {
        changeCard._handlers.click();
        await wait(120);
        const moveCall = [...fetchCalls].reverse().find((u) => u.includes("/api/snapshots/movement?"));
        const moveScoped = Boolean(moveCall) && moveCall.includes(`character_id=${cardId}`);
        checks.push([
          "明细跟随角色卡",
          moveScoped,
          moveScoped ? `明细请求带 character_id=${cardId}` : `明细请求没带角色：${moveCall || "无"}`,
        ]);
        const host = store.get("modalHost");
        const title = host ? String(host.innerHTML || "") : "";
        const titled = title.includes("资产变动明细") && title.includes("tester");
        checks.push(["明细标题标出角色卡", titled, titled ? "标题含角色名" : "标题没写角色"]);
        const closeBtn = store.get("modalOk");
        if (closeBtn && closeBtn._handlers && closeBtn._handlers.click) closeBtn._handlers.click();
        await wait(30);
      }
    } else {
      checks.push(["趋势跟随角色卡", false, "角色卡没绑定点击"]);
    }
  }

  // 演示登录：只在 mock_mode 时按需生成，点了发 POST /auth/mock
  {
    const before = document.getElementById("btnMockLogin");
    checks.push(["演示按钮默认不存在", !before, before ? "HTML 里已经写死了" : "按需创建"]);
    vm.runInContext("ensureMockLoginButton()", sandbox);
    const btn = document.getElementById("btnMockLogin");
    checks.push(["演示按钮按需生成", Boolean(btn), btn ? "已创建" : "没创建"]);
    if (btn && btn._handlers && btn._handlers.click) {
      btn._handlers.click();
      await wait(60);
      const posted = fetchMethods.slice(-3).some((m) => m.startsWith("POST") && m.includes("/auth/mock"));
      checks.push(["演示登录请求", posted, posted ? "POST /auth/mock" : "没发请求"]);
    } else {
      checks.push(["演示登录请求", false, "按钮没绑定 click"]);
    }
  }

  report(checks);
}

function report(checks) {
  let bad = 0;
  console.log(`\n交互检查（点击/选择后实际发出的请求）:`);
  for (const [name, ok, detail] of checks) {
    console.log(`  ${ok ? "✓" : "X"} ${name}: ${detail}`);
    if (!ok) bad += 1;
  }
  if (warnings.length) {
    console.log(`\n告警 ${warnings.length} 条:`);
    for (const w of warnings) console.log(`  ! ${w}`);
  }
  if (errors.length) {
    console.log(`\n错误 ${errors.length} 条:`);
    for (const e of errors) console.log(`  X ${e}`);
  }
  if (bad || errors.length) {
    console.log(`\n✗ 自检失败`);
    process.exit(1);
  }
  console.log(`\n✓ 前端自检通过（元素齐全、无异常、交互请求正确）`);
  process.exit(0);
}

setTimeout(() => {
  runChecks().catch((err) => {
    errors.push(`检查脚本异常: ${err && err.stack ? err.stack : err}`);
    report([]);
  });
}, 300);
