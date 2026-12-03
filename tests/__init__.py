"""测试包的公共夹具。

**在这里统一清掉代理环境变量。**

httpx 默认 `trust_env=True`，会读 `HTTP_PROXY` / `NO_PROXY` 这类变量。
这台开发机的 `NO_PROXY` 里带 `[::1]`，httpx 把它当 URL pattern 解析，
直接抛 `Invalid port: ':1]'`：

    File "httpx/_urlparse.py", line 411, in normalize_port
    httpx.InvalidURL: Invalid port: ':1]'

表现是一堆和网络无关的测试（任务退避、错误处理）莫名其妙全红，
但代码本身没问题——只看报错完全看不出跟代理有关。

测试不该依赖外部代理设置，所以这里统一清掉。
"""
import os

for _proxy_key in (
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "NO_PROXY",
    "http_proxy",
    "https_proxy",
    "all_proxy",
    "no_proxy",
):
    os.environ.pop(_proxy_key, None)
