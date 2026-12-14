"""P1a 端到端冒烟：认证 → 元数据 → 资产/汇总/导出 → 价格与调度。

用法：python scripts/smoke.py [base_url]
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import parse_qs, urlparse

import httpx

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8123"
OK = "\u2713"
BAD = "\u2717"
fails: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    print(f"  {OK if condition else BAD} {name}{(' — ' + detail) if detail else ''}")
    if not condition:
        fails.append(name)


def real_mode_checks(c: httpx.Client, expect_callback: str) -> None:
    """MOCK_MODE=0 时能测的部分：未登录保护、授权跳转、回调容错。"""
    print("== 真实 ESI 模式（MOCK_MODE=0）==")
    r = c.get("/api/assets")
    check("未登录受保护", r.status_code == 401, str(r.status_code))

    r = c.get("/auth/login", follow_redirects=False)
    loc = r.headers.get("location", "")
    check("登录跳转", r.status_code == 302 and "login.eveonline.com" in loc)
    q = parse_qs(urlparse(loc).query)
    got = q.get("redirect_uri", [""])[0]
    check("redirect_uri 与注册值一致", got == expect_callback, f"{got}（期望 {expect_callback}）")
    check("PKCE S256", q.get("code_challenge_method") == ["S256"])
    check("scope 含资产", "esi-assets.read_assets.v1" in q.get("scope", [""])[0],
          q.get("scope", [""])[0])
    check("state 随机", len(q.get("state", [""])[0]) >= 24)

    r = c.get("/callback?code=x&state=y", follow_redirects=False)
    check("回调容错", r.status_code == 302 and "login_error" in r.headers.get("location", ""),
          r.headers.get("location", "")[:48])
    r = c.get("/callback?error=access_denied", follow_redirects=False)
    check("拒绝授权可回跳", r.status_code == 302 and "login_error" in r.headers.get("location", ""))


def main() -> int:
    with httpx.Client(base_url=BASE, timeout=30.0, follow_redirects=True) as c:
        print("== 健康检查 ==")
        r = c.get("/healthz")
        check("healthz", r.status_code == 200 and r.json()["ok"], f"版本 {r.json().get('version')}")

        print("== 认证（mock）==")
        r = c.post("/auth/mock")
        if r.status_code == 403 and "邮箱" in (r.text or ""):
            # 邮箱账号启用后演示登录不再免密可用，需要先账号登录。
            # 用环境变量提供测试账号：JEVE_TEST_EMAIL / JEVE_TEST_PASSWORD
            email = os.environ.get("JEVE_TEST_EMAIL", "")
            password = os.environ.get("JEVE_TEST_PASSWORD", "")
            if email and password:
                rr = c.post("/auth/email/login", json={"email": email, "password": password})
                check("邮箱登录", rr.status_code == 200, str(rr.status_code))
                r = c.post("/auth/mock")
        if r.status_code == 403:
            real_mode_checks(c, "http://localhost/callback")
            print()
            if fails:
                print(f"{BAD} 失败 {len(fails)} 项：{', '.join(fails)}")
                return 1
            print(f"{OK} 全部通过（真实模式）")
            return 0
        check("登录", r.status_code in (200, 204), str(r.status_code))
        r = c.get("/api/me")
        me = r.json() if r.status_code == 200 else {}
        check("me", r.status_code == 200 and bool(me.get("user_id")), f"{me.get('display_name')} / {len(me.get('characters', []))} 角色")

        print("== 元数据（中文）==")
        cols = c.get("/api/schema/columns/assets").json()
        check("列定义", len(cols) >= 14, f"{len(cols)} 列")
        labels = {c["key"]: c["label"] for c in cols}
        check("品类列中文", labels.get("category") == "品类", labels.get("category", ""))
        check("显示列映射", any(c.get("display") == "category_label" for c in cols))

        modes = c.get("/api/meta/price-modes").json()
        mode_labels = [m["label"] for m in modes["data"]]
        check("价格模式中文", all(not m.isascii() for m in mode_labels), " / ".join(mode_labels[:3]))
        check("价格模式数量", len(modes["data"]) == 9, f"{len(modes['data'])} 个，默认 {modes['default']}")

        dims = c.get("/api/meta/dimensions").json()
        check("汇总维度中文", [d["label"] for d in dims["data"]][0].startswith("按"))
        srcs = c.get("/api/meta/price-sources").json()
        check("价格源列表", len(srcs["data"]) >= 3 and len(srcs["regions"]) >= 5)

        print("== 资产 ==")
        r = c.get("/api/assets", params={"page_size": 3})
        body = r.json()
        rows = body["data"]
        check("资产分页", r.status_code == 200 and len(rows) == 3, f"共 {body['meta']['total']} 行")
        if rows:
            first = rows[0]
            check("中文品类标签", bool(first.get("category_label")), first.get("category_label", ""))
            check("中文位置标签", "flag_label" in first, first.get("flag_label", ""))
            check("价格来源标签", bool(first.get("price_source_label")), first.get("price_source_label", ""))
            check("安等标签", bool(first.get("security_label")), first.get("security_label", ""))

        r = c.get("/api/assets", params={"page_size": 200, "mode": "sell_avg"})
        sources = {row.get("price_source") for row in r.json()["data"]}
        check("价格来源含市场价", "fuzzwork" in sources, "、".join(sorted(s or "-" for s in sources)))

        print("== 汇总与筛选 ==")
        s = c.get("/api/summary", params={"by": "category"}).json()["data"]
        check("汇总按品类", s["total_value"] > 0, f"{s['total_value']:,.0f} ISK / {len(s['rows'])} 类")
        check("品类中文 label", any(not row["label"].isascii() for row in s["rows"]), s["rows"][0]["label"] if s["rows"] else "")

        f = {"type": "and", "children": [
            {"field": "category", "op": "eq", "value": "Ship"},
            {"field": "quantity", "op": "gte", "value": 1},
        ]}
        r = c.get("/api/assets", params={"filter": json.dumps(f), "page_size": 5})
        check("筛选树", r.status_code == 200, f"{r.json()['meta']['total']} 行")

        facets = c.get("/api/assets/facets").json()["data"]
        cats = facets["categories"]
        check("facets 中文 label", bool(cats) and any(not x["label"].isascii() for x in cats),
              f"{len(cats)} 类，首个 {cats[0]['label'] if cats else '-'}")
        check("facets value 仍是英文", bool(cats) and cats[0]["value"].isascii(), cats[0]["value"] if cats else "")

        r = c.get("/api/exports/assets.csv", params={"filter": json.dumps(f)})
        text = r.text
        check("CSV 中文表头", "品类" in text.splitlines()[0], text.splitlines()[0][:60])
        check("CSV 有数据", len(text.splitlines()) > 1, f"{len(text.splitlines())} 行")

        print("== 价格与调度 ==")
        st = c.get("/api/prices/status").json()["data"]
        check("价格状态", st["rows"] > 0, f"{st['rows']} 行，来源 {[s['source'] for s in st['sources']]}")
        check("价格新鲜度", st["age_seconds"] is not None and st["age_seconds"] >= 0, f"{st['age_seconds']} 秒前")
        check("市场价存在", any(s["source"] == "fuzzwork" for s in st["sources"]))

        sch = c.get("/api/scheduler/status").json()["data"]
        check("调度器启用", sch["enabled"], f"间隔 {sch['interval']}s，任务 {sch['auto_tasks']}")
        check("错误预算可见", "remain" in sch["budget"], str(sch["budget"]))

        r = c.post("/api/prices/refresh", params={"force": True})
        check("手动刷新价格", r.status_code == 200 and r.json()["data"]["job_id"], r.json()["data"].get("job_id", ""))

    print()
    if fails:
        print(f"{BAD} 失败 {len(fails)} 项：{', '.join(fails)}")
        return 1
    print(f"{OK} 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())