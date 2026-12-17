/** 纯工具函数：格式化、转义、日志、通用弹窗。
 *
 * 这里不读网络、不碰业务，单独拆出来是为了让 skills / main 都能安全引用。
 */

export const $ = (id) => document.getElementById(id);

// ---------- 工具 ----------
export const NUM_KEYS = new Set(["quantity", "volume_total", "unit_price", "value", "security", "depth"]);

export function fmtNum(v) {
  const n = Number(v || 0);
  if (!Number.isFinite(n)) return "—";
  if (Math.abs(n) >= 1e9) return (n / 1e9).toFixed(2) + "B";
  if (Math.abs(n) >= 1e6) return (n / 1e6).toFixed(2) + "M";
  if (Math.abs(n) >= 1e3) return (n / 1e3).toFixed(1) + "K";
  return n.toLocaleString("zh-CN", { maximumFractionDigits: 2 });
}

export function fmtInt(v) {
  return Number(v || 0).toLocaleString("zh-CN");
}

export function fmtSec(v) {
  if (v === null || v === undefined) return "";
  const n = Number(v);
  return n.toFixed(2);
}

/**
 * 网页内弹窗（替代 window.prompt / confirm）。
 *
 * 返回 Promise<boolean>：确认 true，取消/关闭 false。
 * `validate(input)` 返回错误文本时禁用确认按钮，边输边校验。
 * `danger` 把确认按钮画成红色；危险操作点遮罩不关闭（必须显式选一个）。
 */
export function showModal({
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

/** 「3 分钟前」这种相对时间，比绝对时间戳好读。 */
export function fmtAgo(value) {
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

/** 「3 天 4 小时」这种时长，比秒数好读。 */
export function fmtDuration(seconds) {
  if (!seconds || seconds < 60) return `${Math.max(0, Math.round(seconds || 0))} 秒`;
  const d = Math.floor(seconds / 86400);
  const h = Math.floor((seconds % 86400) / 3600);
  const m = Math.floor((seconds % 3600) / 60);
  if (d) return `${d} 天 ${h} 小时`;
  if (h) return `${h} 小时 ${m} 分`;
  return `${m} 分`;
}

export function pushLog(level, message) {
  $("logPanel").hidden = false;
  const body = $("logBody");
  const line = document.createElement("div");
  line.className = level;
  line.textContent = `[${level}] ${message}`;
  body.appendChild(line);
  body.scrollTop = body.scrollHeight;
}

// ---------- 事件绑定 ----------
export function escapeHtml(text) {
  return String(text ?? "").replace(/[&<>"']/g, (c) => (
    { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]
  ));
}

export function truncate(text, n) {
  const s = String(text ?? "");
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}
