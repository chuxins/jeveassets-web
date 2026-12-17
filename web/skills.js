/** 技能面板：组卡片、组详情目录、训练队列。
 *
 * 数据源两处：已训练技能来自 /api/skills 的分页列表；组详情按需拉 SDE 全量目录。
 * 未吸收（背包里的技能书）与已吸收未训练是两种状态，这里都做区分。
 */

import { currentQuery, state } from "./state.js";
import { $, escapeHtml, fmtDuration, fmtInt, pushLog, showModal } from "./utils.js";
import { api } from "./api.js";

// ---------- 技能（组卡片只做选择器，选中的组在下面单独展开） ----------
/**
 * 技能列表分页拉全。
 *
 * 后端 `/api/skills` 单页上限 500 条，而「全部角色」时一个账号轻松超过 900 条
 * （6 个号 × 150+）。以前只取第一页，组卡片按全量统计显示数量，点进去却没有
 * 对应的技能行——就是「列表不全」的来源。这里循环翻页直到拿满 total。
 */
export async function fetchAllSkillRows(baseParams) {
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

export async function loadSkills() {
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
/** 背包里的技能书 → 技能行（未吸收），两处合并逻辑共用一种形状。 */
export function bookToRow(book) {
  return {
    skill_id: book.type_id,
    name: book.name,
    group: book.group,
    trained_level: 0,
    active_level: 0,
    skillpoints: 0,
    absorbed: false, // 技能书还躺在背包里
    quantity: book.quantity || 0,
  };
}

export function mergedSkillRows() {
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
    rows.push(bookToRow(book));
  }
  return rows;
}

/** 把技能按组归拢一次，卡片和展开面板都用这份结果。 */
export function skillRowsByGroup() {
  const map = new Map();
  for (const s of mergedSkillRows()) {
    const key = s.group || "未分组";
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(s);
  }
  return map;
}

export function skillMatches(s, query) {
  return !query || String(s.name || "").toLowerCase().includes(query);
}

export function renderSkillCards() {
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
export async function loadSkillGroupDetail(group) {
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
export function unabsorbedBooksForGroup(group) {
  const known = new Set((state.skillRows || []).map((r) => String(r.skill_id)));
  const out = [];
  for (const book of state.skillUnabsorbed || []) {
    if (book.group !== group) continue;
    if (known.has(String(book.type_id))) continue;
    out.push(bookToRow(book));
  }
  return out;
}

/** 按钮文案 / 高亮跟着 state.skillShowAll 走，加载和点击两处都用它。 */
export function syncSkillShowAllButton() {
  const btn = $("btnSkillShowAll");
  if (!btn) return;
  btn.textContent = state.skillShowAll ? "只看已训练" : "显示未吸收 / 未训练";
  btn.classList.toggle("primary", Boolean(state.skillShowAll));
}

/** 选中的组在卡片网格下面单独展开，卡片本身不变形。 */
export function renderSkillDetail() {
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
export function selectSkillGroup(group) {
  const next = group || "";
  state.skillGroup = state.skillGroup === next ? "" : next;
  state.skillGroupRows = null;
  renderSkillCards();
  renderSkillDetail();
  if (state.skillGroup) loadSkillGroupDetail(state.skillGroup);
}

export function skillRowHtml(s, queueMap) {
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
export function skillQueueLeft(finishDate) {
  if (!finishDate) return "";
  const ms = new Date(finishDate).getTime() - Date.now();
  if (!Number.isFinite(ms) || ms <= 0) return "";
  return ` · 剩余 ${fmtDuration(ms / 1000)}`;
}

export async function showSkillQueue() {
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
