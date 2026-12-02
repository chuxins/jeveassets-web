"""验证 EVE 是否接受了当前配置的 redirect_uri。

EVE 的 authorize 端点如果发现 redirect_uri 没在应用里注册，会直接返回
400 + 错误说明，不会跳到登录页。所以这里看状态码和正文就能判断。
"""
import sys

import httpx

BASE = "http://127.0.0.1:5098"

with httpx.Client(follow_redirects=False, timeout=20) as c:
    r = c.get(f"{BASE}/auth/login")
    loc = r.headers.get("location")
    if not loc:
        print(f"FAIL: /auth/login 没返回 location（HTTP {r.status_code}）")
        sys.exit(1)
    print(f"authorize URL 长度 {len(loc)}")

    # 只看关键的几个参数
    from urllib.parse import parse_qs, urlparse

    q = parse_qs(urlparse(loc).query)
    print("  client_id    =", q.get("client_id", ["?"])[0])
    print("  redirect_uri =", q.get("redirect_uri", ["?"])[0])
    print("  scope 个数   =", len(q.get("scope", [""])[0].split()) if q.get("scope") else 0)

    print("--- 请求 EVE authorize ---")
    try:
        r2 = c.get(loc)
    except Exception as exc:  # noqa: BLE001
        print("请求失败：", exc)
        sys.exit(1)

    print("HTTP", r2.status_code)
    body = r2.text[:600]
    low = body.lower()

    if r2.status_code in (301, 302, 303) and r2.headers.get("location"):
        print("跳转到：", r2.headers["location"][:100])
        print("结论：redirect_uri 已被接受")
    elif "invalid" in low and "redirect" in low:
        print("正文：", body[:300])
        print("结论：redirect_uri 还没在开发者站点注册")
        sys.exit(2)
    elif r2.status_code == 200:
        # 正常是登录页
        has_login = ("login" in low) or ("sign in" in low) or ("eve online" in low)
        print("正文特征含登录字样：", has_login)
        print("结论：redirect_uri 已被接受，停在登录页")
    else:
        print("正文：", body[:300])
        print("结论：未知响应，需要人工看")
