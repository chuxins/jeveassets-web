"""把 web/app.js 拆成 ES module（一次性脚本，跑完可删）。

策略：
- 按顶层声明（function / const / let）切块，注释跟着块走；
- 指定每个块去哪个模块；
- 模块文件加 import / export，入口 app.js 保留其余代码并 import 新模块。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP = ROOT / "web" / "app.js"
TEXT = APP.read_text(encoding="utf-8")
LINES = TEXT.split("\n")

DECL = re.compile(r"^(?:async )?function\s+([A-Za-z0-9_]+)")
CONST = re.compile(r"^(?:const|let)\s+([A-Za-z0-9_$]+)")


def decl_name(line: str) -> str | None:
    m = DECL.match(line) or CONST.match(line)
    return m.group(1) if m else None


def block_start(idx: int) -> int:
    """把紧贴声明上方的注释也算进块里。"""
    j = idx
    while j > 0:
        prev = LINES[j - 1].strip()
        if not prev:
            break
        if prev.startswith("//") or prev.startswith("*") or prev.startswith("/*") or prev.endswith("*/"):
            j -= 1
            continue
        break
    return j


# 收集所有顶层块：(name, start, end)
blocks: list[tuple[str, int, int]] = []
i = 0
while i < len(LINES):
    name = decl_name(LINES[i])
    if name:
        start = block_start(i)
        j = i + 1
        while j < len(LINES) and not decl_name(LINES[j]):
            j += 1
        end = block_start(j) if j < len(LINES) else len(LINES)
        blocks.append((name, start, end))
        i = end
    else:
        i += 1

found = {name for name, _, _ in blocks}
print("顶层块:", len(blocks))

GROUPS: dict[str, list[str]] = {
    "state": ["state", "currentQuery", "queryParams"],
    "utils": [
        "$",
        "NUM_KEYS",
        "fmtNum",
        "fmtInt",
        "fmtSec",
        "fmtAgo",
        "fmtDuration",
        "escapeHtml",
        "truncate",
        "pushLog",
        "showModal",
    ],
    "api": ["api", "refreshSignature"],
    "skills": [
        "fetchAllSkillRows",
        "loadSkills",
        "bookToRow",
        "mergedSkillRows",
        "skillRowsByGroup",
        "skillMatches",
        "renderSkillCards",
        "loadSkillGroupDetail",
        "unabsorbedBooksForGroup",
        "syncSkillShowAllButton",
        "renderSkillDetail",
        "selectSkillGroup",
        "skillRowHtml",
        "skillQueueLeft",
        "showSkillQueue",
    ],
}

missing = [n for names in GROUPS.values() for n in names if n not in found]
if missing:
    raise SystemExit(f"没找到这些顶层声明，检查名称：{missing}")

HEADERS = {
    "state": "/** 应用状态与查询参数：所有模块共享同一个 state 对象。 */\n\n",
    "utils": "/** 纯工具函数：格式化、转义、日志、通用弹窗。\n *\n * 这里不读网络、不碰业务，单独拆出来是为了让 skills / main 都能安全引用。\n */\n\n",
    "api": "/** HTTP 封装与请求签名。\n *\n * `api()` 负责统一的 401 处理与错误消息，`refreshSignature()` 用来判断并发刷新时\n * 哪个响应已经过期。两者都只依赖 state。\n */\n\n",
    "skills": "/** 技能面板：组卡片、组详情目录、训练队列。\n *\n * 数据源两处：已训练技能来自 /api/skills 的分页列表；组详情按需拉 SDE 全量目录。\n * 未吸收（背包里的技能书）与已吸收未训练是两种状态，这里都做区分。\n */\n\n",
}

IMPORTS = {
    "state": [],
    "utils": [],
    "api": ['import { currentQuery, state } from "./state.js";'],
    "skills": [
        'import { currentQuery, state } from "./state.js";',
        'import { $, escapeHtml, fmtDuration, fmtInt, pushLog, showModal } from "./utils.js";',
        'import { api } from "./api.js";',
    ],
}

out_blocks: dict[str, list[str]] = {k: [] for k in GROUPS}
consumed: set[int] = set()

for name, start, end in blocks:
    for module, names in GROUPS.items():
        if name in names:
            body = LINES[start:end]
            # 去掉块首尾多余空行
            while body and not body[0].strip():
                body.pop(0)
            while body and not body[-1].strip():
                body.pop()
            # 给声明加 export
            patched = []
            for line in body:
                m = DECL.match(line) or CONST.match(line)
                if m and not line.startswith("export"):
                    line = "export " + line
                patched.append(line)
            out_blocks[module].append("\n".join(patched))
            consumed.update(range(start, end))
            break

for module, chunks in out_blocks.items():
    header = HEADERS[module]
    imports = "\n".join(IMPORTS[module])
    body = "\n\n".join(chunks)
    content = header + (imports + "\n\n" if imports else "") + body + "\n"
    (ROOT / "web" / f"{module}.js").write_text(content, encoding="utf-8")
    print(f"写入 web/{module}.js  ({len(content.splitlines())} 行)")

# 从 app.js 删掉已移出的块
remaining = [line for idx, line in enumerate(LINES) if idx not in consumed]
text = "\n".join(remaining)

# 精简空行
text = re.sub(r"\n{4,}", "\n\n\n", text)

# 入口头部加 import
imports_for_main = [
    'import { state } from "./state.js";',
    'import { $, NUM_KEYS, escapeHtml, fmtAgo, fmtDuration, fmtInt, fmtNum, fmtSec, pushLog, showModal, truncate } from "./utils.js";',
    'import { api, refreshSignature } from "./api.js";',
    'import {\n'
    "  fetchAllSkillRows,\n"
    "  loadSkills,\n"
    "  renderSkillCards,\n"
    "  renderSkillDetail,\n"
    "  selectSkillGroup,\n"
    "  showSkillQueue,\n"
    "  syncSkillShowAllButton,\n"
    '} from "./skills.js";',
]
head = "\n".join(imports_for_main) + "\n"
text = head + text

APP.write_text(text, encoding="utf-8")
print(f"app.js 剩余 {len(text.splitlines())} 行")
