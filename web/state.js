/** 应用状态与查询参数：所有模块共享同一个 state 对象。 */

export const state = {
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

// ---------- 数据加载 ----------
export function queryParams(extra = {}) {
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

/** 当前筛选条件快照（保存方案用，不含分页） */
export function currentQuery() {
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
