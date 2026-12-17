/** HTTP 封装与请求签名。
 *
 * `api()` 负责统一的 401 处理与错误消息，`refreshSignature()` 用来判断并发刷新时
 * 哪个响应已经过期。两者都只依赖 state。
 */

import { currentQuery, state } from "./state.js";

export async function api(path, options = {}) {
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

export function refreshSignature() {
  return JSON.stringify([currentQuery(), state.characterId, state.page, state.pageSize,
    state.trendDays, state.walletDays, state.contractFilter]);
}
