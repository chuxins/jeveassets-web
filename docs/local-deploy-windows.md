# Windows 本地部署记录（jeve-web）

本机实际跑通的环境与步骤。仓库：<https://github.com/chuxins/jeveassets-web>
（jEveAssets 的 Web 重写版：Python 3.12 + FastAPI + SQLAlchemy 2 + 零构建 ES Module 前端）

## 部署结果

| 项目 | 值 |
| --- | --- |
| 代码目录 | `D:\dsh\jeveassets-web` |
| 虚拟环境 | `D:\dsh\jeveassets-web\.venv`（Python 3.12.14） |
| 数据库 | `D:\dsh\jeveassets-web\data\jeve.db`（SQLite，约 10 MB） |
| SDE | `D:\dsh\jeveassets-web\_sde\items.xml` + `locations.xml` |
| 访问地址 | <http://127.0.0.1:8000> |
| 运行模式 | `MOCK_MODE=1`（演示数据，无需 EVE 账号） |
| 健康检查 | `GET /healthz` → `{"ok":true,"app":"jeve-web","version":"0.2.0","mock_mode":true,"ai_enabled":false}` |

入库数据：`item_types 38,857` / `locations 15,033` / `prices 11,910`（fuzzwork 市场价 + SDE 兜底价）/ 演示角色 1 个、资产 171 行、总估值约 3,603.8 亿 ISK。

## 步骤

```powershell
cd D:\dsh
git clone https://github.com/chuxins/jeveassets-web.git

# 1) 虚拟环境 + 依赖（本机没有全局 python，用的是 DSH 自带 3.12.14）
& "C:\Users\18499\.dsh\dsh-runtimes\dsh-next-primary-runtime\dependencies\python\python.exe" -m venv D:\dsh\jeveassets-web\.venv
& D:\dsh\jeveassets-web\.venv\Scripts\python.exe -m pip install -r D:\dsh\jeveassets-web\requirements.txt

# 2) 配置：复制 .env.example 为 .env，并把 SECRET_KEY 换成随机 64 位十六进制
Copy-Item D:\dsh\jeveassets-web\.env.example D:\dsh\jeveassets-web\.env

# 3) SDE（上游 jEveAssets 的 data 目录；GitHub raw 直链在本机被掐，用 git sparse clone）
git clone --depth 1 --filter=blob:none --sparse https://github.com/GoldenGnu/jeveassets.git D:\dsh\_sde_src
git -C D:\dsh\_sde_src sparse-checkout set data
Copy-Item D:\dsh\_sde_src\data\items.xml,D:\dsh\_sde_src\data\locations.xml D:\dsh\jeveassets-web\_sde\

# 4) 建库 + 导入 SDE + 演示资产 + 拉真实市价
$env:PYTHONPATH = "D:\dsh\jeveassets-web"
& D:\dsh\jeveassets-web\.venv\Scripts\python.exe -m app.bootstrap --mock --price

# 5) 起服务
& D:\dsh\jeveassets-web\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

`.env` 相对 `.env.example` 只改了两处：

- `SECRET_KEY`：换成随机值（会话签名 + token 加密派生）。
- `SDE_DIR=D:/dsh/jeveassets-web/_sde`。

## 日常管理

`scripts/local.ps1`（纯 ASCII，避免 Windows PowerShell 5.1 按 ANSI 读文件导致解析错误）：

```powershell
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 start
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 stop
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 restart
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 status
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 logs      # tail -f 错误日志
powershell -ExecutionPolicy Bypass -File D:\dsh\jeveassets-web\scripts\local.ps1 bootstrap # 重建演示数据 + 市价
```

日志：`logs/uvicorn.out.log` / `logs/uvicorn.err.log`。进程按端口 8000 定位，不依赖 pid 文件。

## 验证

```powershell
# 自带端到端冒烟（26 项，已全绿）
$env:PYTHONIOENCODING = "utf-8"
& D:\dsh\jeveassets-web\.venv\Scripts\python.exe D:\dsh\jeveassets-web\scripts\smoke.py http://127.0.0.1:8000
```

浏览器打开 <http://127.0.0.1:8000> → 「载入演示数据（Mock）」→ 表格 / 汇总 / 筛选树 / CSV 导出 / 价格面板全部可用。
调度器（60s 一轮）会自动续抓价格，`/api/scheduler/status` 可看游标与 ESI 错误预算。

## 资产快照归属（按邮箱账号保留）

规则和实现：

| 场景 | 行为 |
| --- | --- |
| 角色被删除 | 快照**不删**，只把 `character_id` 解绑成 NULL（`user_id` + `esi_character_id` 还在） |
| 同一个号加回**同一个邮箱** | 授权回调里自动 `rebind`，历史曲线接着画，不是从今天重新开始 |
| 同一个号被加到**另一个邮箱** | 旧账号下的快照整体删除，新账号从零建立（`drop_for_account`） |
| 时间曲线 / 变动明细 | 仍按当前角色行查询，回绑之后历史点自然接上 |

改动：

```text
app/models.py                  AssetSnapshot / AssetSnapshotItem 加 user_id、esi_character_id；
                               character_id 改成可空（角色没了就 NULL，快照本身留着）
app/services/snapshot.py       take() 写入账号与 EVE 角色 ID；新增
                               detach_character / rebind_character / drop_for_account
app/api/routes/characters.py   删角色时先 detach（保留快照），不再级联删除快照
app/api/routes/auth.py         新角色授权 → rebind；角色换账号 → 先 drop 旧快照
migrations/versions/b7d24e91c3af_snapshots_belong_to_account.py
tests/test_snapshot_ownership.py   5 个用例
```

为什么用 `esi_character_id` 而不是 `characters.id`：`characters` 是自增主键，
删掉再加回来会拿到新主键，而快照里记的是旧主键。EVE 角色 ID 才是稳定的身份。

实测（真实库，用完即删）：造角色 → 取快照 → 解绑并删角色 → 快照仍在（`character_id=None`）
→ 重新加回同一邮箱 → `rebind` 回绑 2 条（汇总 + 明细）→ `history` 能查到。

## 邮箱账号与角色隔离（本地增强）

**先说结论**：EVE SSO 回跳的 JWT 里**没有邮箱**（只有 `sub` / `name` / `owner` / `exp` / `scope`），
所以「用邮箱做角色隔离」不可能直接从 EVE 拿到，必须在本服务里加一层本地账号。
已经实现并跑通，规则如下：

| 规则 | 行为 |
| --- | --- |
| 同一邮箱 | 换设备 / 换浏览器登录，看到的还是同一套角色（设备不再是边界） |
| 不同邮箱 | 互相看不见对方的角色，列表、汇总、快照、导出全部按账号过滤 |
| 角色归属 | 独占：已被 A 邮箱绑定的角色，B 邮箱再授权会被拒绝，不改归属 |
| 老账号 | 没有邮箱的历史账号继续按 `device_id` 过滤，升级不会把数据打散 |
| 首次注册 | 库里只有一个无邮箱账号时，第一个注册者接管它的全部角色（`CLAIM_LEGACY_ON_SIGNUP`） |
| 演示登录 | 启用邮箱账号后必须先登录邮箱，`/auth/mock` 不再免密进账号 |

### 改动清单

```text
app/models.py                      users.email / password_hash / last_login_at（email 唯一）
migrations/versions/f3a91c2d7b44   对应迁移（batch_alter_table + 唯一索引）
app/services/accounts.py           邮箱规范化、scrypt 哈希、注册/登录/改密、角色归属校验
app/api/routes/accounts.py         /auth/email/{status,register,login,password}
app/api/deps.py                    user_characters：按账号情况在「邮箱 / 设备」两种作用域间切换
app/api/routes/auth.py             回调按邮箱账号归属；跨邮箱抢角色拒绝；mock 登录适配
app/schemas.py                     /api/me 增加 email、scope_mode
web/index.html / app.js / style.css  登录栏邮箱表单 + 注册切换 + 顶栏显示当前邮箱
tests/test_email_accounts.py       16 个用例：注册/登录/认领/跨设备/跨邮箱/独占/唯一约束
```

密码用标准库 `hashlib.scrypt`（N=2^14, r=8, p=1，16 字节随机盐），不引入新依赖；
格式 `scrypt$n$r$p$salt_b64$hash_b64`，将来换算法能平滑迁移。

### 配置（`.env`）

```ini
SCOPE_MODE=email                 # auto | email | device（当前实例：email）
ALLOW_SIGNUP=1                   # 是否允许自助注册（放公网请设 0）
CLAIM_LEGACY_ON_SIGNUP=1         # 首次注册接管唯一无邮箱老账号
PASSWORD_MIN_LEN=8
```

三种模式的实际差异（都实测过）：

| SCOPE_MODE | 有邮箱的账号 | 没有邮箱的老账号 |
| --- | --- | --- |
| `auto` | 按邮箱（跨设备一致） | 按 `device_id`（换设备看不全） |
| `email`（当前） | 按邮箱 | **也按邮箱/账号**：不再被设备割裂，任何设备看到的都是该账号全部角色 |
| `device` | 按设备（回到旧行为） | 按设备 |

`email` 模式只是取消设备这道闸，**账号边界照旧**：两个账号之间永远互相看不见
（`test_scope_mode_email_never_leaks_across_users` 专门盯这一点）。

### 用法

1. 打开 <http://127.0.0.1:8000>，登录栏填邮箱 + 密码 → 点「注册新账号」（首次会自动接管演示角色）。
2. 想在另一个浏览器/电脑上看同一套角色：用**同一个邮箱**登录即可。
3. 想再要一套互不可见的角色：注册**另一个邮箱**，再在那边点「＋ 添加角色」授权 EVE 角色。
4. 改密：`POST /auth/email/password`（body: `old_password` / `new_password`），改完自动轮换会话。

当前实例已建好一个账号：`pilot@example.com` / `s3cret-pass`（已接管 1 个演示角色、171 件资产）。
把它当成占位账号，改密或删掉重注册都行。

### 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/auth/email/status` | 是否开放注册、已有几个邮箱账号、当前 scope 模式 |
| POST | `/auth/email/register` | `{email,password}` → 建号并登录（首次接管老账号） |
| POST | `/auth/email/login` | `{email,password}` → 登录；10 次/5 分钟失败后 429 |
| POST | `/auth/email/password` | `{old_password,new_password}` → 改密并轮换会话 |
| GET | `/api/me` | 现在会返回 `email` 与 `scope_mode` |

### 验证记录

- `python -m unittest discover -s tests` → **221 项全过**（含 18 项邮箱/作用域用例）。
- `scripts/smoke.py` → 邮箱登录 + 26 项端到端检查全绿。
  ```powershell
  $env:JEVE_TEST_EMAIL="pilot@example.com"; $env:JEVE_TEST_PASSWORD="s3cret-pass"
  & .venv\Scripts\python.exe scripts\smoke.py http://127.0.0.1:8000
  ```
- 手工验证：同邮箱第二台设备登录（新 cookie 容器）→ 看到 `Demo Trader`；
  第二邮箱登录 → 0 个角色；未登录点演示登录 → 403。
- `SCOPE_MODE=email` 验收：临时造一个无邮箱老账号 + 两个不同 `device_id` 的角色，
  在 `box-A` / `box-B` / `box-C` 三个设备上取 `user_characters` 都返回 2 个角色；
  把模式切回 `auto` 对照，立刻退回「每个设备只看 1 个」。验收数据随后删除。
  `/auth/email/status` 与 `/api/me` 的 `scope_mode` 字段都返回 `email`。

> 测试跟部署 `.env` 解耦：`tests/__init__.py` 把 `SCOPE_MODE` 等开关钉成测试期望值，
> 否则本机 `SCOPE_MODE=email` 会让「设备隔离」那批用例全部误报。

## 接真实 EVE 账号

**当前实例已接真实 ESI**（`MOCK_MODE=0`，服务在 80 端口）。要点：

| 项 | 值 |
| --- | --- |
| 应用 Client ID | `19e2a41e20d54591a77708dc0f3455bc` |
| 注册的 Callback | `http://localhost/callback` |
| 服务地址 | <http://localhost>（**80 端口**，不是 8000） |
| 请求的 scope | assets / structures / contracts / skills / skillqueue / wallet（见下） |

```ini
# 16 项：资产 / 建筑 / 钱包 / 市场订单 / 合同 / 技能 / 技能队列 / 蓝图 / 克隆 /
# 植入体 / 工业 / 采矿 / 忠诚点 / 声望 / 位置 / 当前舰船
# 点「＋ 添加角色」时一次性请求全部，不需要再单独授权
ESI_SCOPES=esi-assets.read_assets.v1,esi-universe.read_structures.v1,esi-wallet.read_character_wallet.v1,esi-markets.read_character_orders.v1,esi-contracts.read_character_contracts.v1,esi-skills.read_skills.v1,esi-skills.read_skillqueue.v1,esi-characters.read_blueprints.v1,esi-clones.read_clones.v1,esi-clones.read_implants.v1,esi-industry.read_character_jobs.v1,esi-industry.read_character_mining.v1,esi-characters.read_loyalty.v1,esi-characters.read_standings.v1,esi-location.read_location.v1,esi-location.read_ship_type.v1
```

**这 16 项必须全部在 <https://developers.eveonline.com> 的应用里勾上**。EVE 对「请求了但应用没启用」的
scope 会直接报 `invalid scope`，整个授权失败（不是降级）。只想保留最核心的几项就把列表缩短——
改完 `systemctl restart jeve-web` 即可。

| scope | 覆盖的功能 |
| --- | --- |
| `esi-assets.read_assets.v1` | 资产列表与估值 |
| `esi-universe.read_structures.v1` | 建筑/空间站名称解析 |
| `esi-contracts.read_character_contracts.v1` | 合同面板与合同物品 |
| `esi-skills.read_skills.v1` | 已训练技能 |
| `esi-skills.read_skillqueue.v1` | 技能队列（只授权 skills 拿不到队列） |
| `esi-wallet.read_character_wallet.v1` | 钱包余额、流水 |
| `esi-markets.read_character_orders.v1` | 市场订单（买单/卖单、到期提醒） |

**这些 scope 必须先在 <https://developers.eveonline.com> 的应用里勾上**，
否则 EVE 授权页会报 `invalid scope`，整个登录失败。勾完回来点「＋ 添加角色」
重新授权一次（旧 token 不会自动带上新 scope）；授权成功时后台会自动重置
之前因缺 scope 而失败的任务，然后补抓一遍。


为什么必须搬到 80 端口：EVE 只认应用里逐字节注册过的 `redirect_uri`，注册值是
`http://localhost/callback`（80 端口）。而会话 cookie 是按 origin 隔离的——
在 `127.0.0.1:8000` 登录、回跳到 `localhost:80`，cookie 不会跟着走，会话直接丢。
所以整个应用统一跑在 `http://localhost`，回调别名 `/callback` 早就挂在路由上了。

```powershell
# 用 80 端口启动（local.ps1 支持 JEVE_PORT / JEVE_HOST）
$env:JEVE_PORT = "80"
powershell -ExecutionPolicy Bypass -File scripts\local.ps1 start
# 停止时同样带上，脚本按端口找进程
$env:JEVE_PORT = "80"; powershell -ExecutionPolicy Bypass -File scripts\local.ps1 stop
```

### 登录顺序（重要）

1. 打开 <http://localhost> → 用邮箱账号登录（`pilot@example.com` / `s3cret-pass`）。
2. 点顶部「＋ 添加角色」或登录栏的「使用 EVE 账号登录」→ EVE SSO → 授权。
3. 回跳 `/callback` 后角色自动挂到当前邮箱账号下，并立刻触发一次全量抓取。

角色必须挂在某个邮箱账号下，所以**没登录邮箱就点 EVE 登录会被拦回登录页**
（`/?login_error=请先用邮箱登录…`），这不是故障。

### scope 只能请求应用里勾过的

EVE 对「请求了但应用没勾选」的 scope 直接报 `invalid scope`，整个授权会失败。
当前 `.env` 请求的是六项：资产 / 结构 / 合同 / 技能 / 技能队列 / 钱包（见上面表格）。
要再加市场订单、克隆、蓝图之类：

1. <https://developers.eveonline.com> 打开这个应用，勾上对应 scope；
2. `.env` 的 `ESI_SCOPES` 追加，例如 `esi-markets.read_character_orders.v1`；
3. 重启服务，再走一次「＋ 添加角色」重新授权（旧 token 不会自动带上新 scope）。

缺 scope 的表现是「角色授权回来了，但某些面板一直空、任务状态是 error」。
`/api/meta/scopes` 能看全部 scope 与中文标签，`/api/me` 的 `missing_scopes`
会列出这个角色实际缺了哪些。

### 验证到哪一步

- `/auth/login` → 302，`redirect_uri=http://localhost/callback`、PKCE `S256`、`state` 随机，
  `client_id` 与注册值一致；EVE 侧接受该请求并跳转到 `login.eveonline.com/account/logon`。
- `/callback`（无参数 / `error=access_denied` / 假 code / state 复用）四种情况都回跳
  `/?login_error=…`，不甩 500；state 一次性，复用会被拒。
- `MOCK_MODE=0` 后 `/auth/mock` 返回 404（路由压根没注册），演示登录入口不会出现。
- 剩下最后一步需要人工：在 EVE 页面输入账号密码 + 2FA 完成授权。

### 演示数据要不要清

接入前库里有一个演示角色 `Demo Trader`（171 件假资产）。真实角色授权后会跟它并列出现。
不想留着就在页面的角色卡上直接删掉（`DELETE /characters/<pk>`）；删掉的是角色和它的资产行，
账号本身保留，随时可以再授权。

### 七个任务与技能中文化

重新授权后 `chuxins1` 全部任务 ok：`assets / contracts / journal / market_orders / skills / skillqueue / wallet`
（另有 `item_types / locations / names / type_names / location_names / snapshot`）。

落库量：资产 2154、合同 96、钱包流水 1398、已训练技能 185、技能队列 27、钱包余额 **30.96 亿 ISK**。
`market_orders` 任务成功但 0 行——这个号当前确实没有市场挂单，不是失败。

技能名和技能分组来自 `item_types.name_zh` / `group_name_zh`，由 `type_names` 任务按 ESI 官方译名
（`/universe/types/{id}/?language=zh`、`/universe/groups/{id}/?language=zh`）补齐。

**踩到的坑**：`type_names` 是 24 小时 TTL，`skills` 是 1 小时。全新授权时技能先入库、中文名任务
刚跑过，于是技能面板挂一整天英文名（`Cruise Missiles`）。

**修法**：
1. 一次性补齐：`TypeNamesGetter().run(db, None, force=True)`；
2. 长期：`skills` / `skillqueue` 入库后调用 `type_names.schedule_backfill(db, skill_ids)`——
   只检查**本次涉及**的 type，缺中文名就把全局任务提前到下一轮，补齐后不再反复排期。

实测：补齐 358 个类型 / 20 个组，技能 185/185 全部中文，例如
`巡航导弹概论 [导弹] Lv5`、`艾玛巡洋舰操作 [飞船操控学] Lv5`、`高级武器升级研究 [工程学] Lv4`。

### 首次添加角色就按市场价估值

授权成功后触发的作业链：

```text
assets → prices → wallet → journal → market_orders → contracts → skills → skillqueue → names
```

- `prices` 紧跟在 `assets` 后面：资产一入库就重新定价，不会先用 SDE 底价顶到下一轮调度
- `prices` 是**全局任务**（`requires_character=False`），作业执行器只在第一个角色上跑一次；
  1 小时内命中缓存会直接跳过，所以连加几个角色也不会反复打 Fuzzwork
- 默认估值口径 `sell_avg` = 按量加权的卖价均值，即市场价，不是 SDE `base_price`
- 价格来源 `PRICE_SOURCE=fuzzwork`，是公开聚合接口，**不需要角色授权**；
  `esi-markets.read_character_orders.v1` 只用于「市场订单」面板（个人挂单），两者别混淆

## 坑与对策


- **`node` / `npm` 不存在**：这项目没有前端构建步骤（原生 ES Module + `web/index.html`），不需要 Node。
- **GitHub raw 直连 `items.xml` 断流/超时**：改用 `git sparse clone` 取上游 `data/`，git 协议在本机是通的。
- **`.ps1` 里写中文会解析失败**：Windows PowerShell 5.1 按 ANSI 读取无 BOM 文件。脚本正文保持 ASCII，注释用英文。
- **控制台看 API JSON 出现「è£å¤‡」类乱码**：只是 PowerShell 输出编码问题，UTF-8 数据本身没问题（`$env:PYTHONIOENCODING="utf-8"` 或浏览器里看即正常）。
- **SDE 缺失不致命**：`bootstrap` 只打一行 `未找到 SDE`，表格退化成占位物品；补上 `_sde/` 再跑一次 `local.ps1 bootstrap` 即可。
- **AI 洞察面板**：`AI_BASE_URL` / `AI_API_KEY` / `AI_MODEL` 三项填齐才启用，否则接口回 503、界面不显示。
- **Docker 路线**：`docker-compose.yml` 用 `sqlite:////app/data/jeve.db` + `./data` 挂载，`Dockerfile` 已带 `alembic.ini` 与 `migrations`（启动时 `init_db()` 会自动 `alembic upgrade head`）。

## 代码结构（2026-12 重构后）

```text
web/                     零构建 ES module，浏览器直接加载
  app.js     2286 行     其余业务 + boot + bind（入口）
  skills.js   305 行     技能面板：组卡片、组目录、训练队列
  utils.js    166 行     格式化、转义、日志、通用弹窗
  state.js     68 行     state + currentQuery/queryParams
  api.js       56 行     fetch 封装 + 并发刷新签名
  index.html / style.css

app/services/
  skills.py             未吸收技能书、组目录（从路由层搬出）
  movement.py           变动明细与分品类对比（从 snapshot.py 拆出）
  snapshot.py           快照生成/清理/绑定
app/api/routes/
  auth.py                OAuth 登录/回调/mock + /api/me
  sessions.py            会话与设备管理
```

依赖方向单向：`state ← utils ← api ← skills ← app`；后端 `snapshot → movement`，
`routes → services`，业务 SQL 不再写在路由里。

## 服务器运维（已在 47.108.149.69 配置）

| 项目 | 配置 |
| --- | --- |
| 日志容量 | `/etc/systemd/journald.conf.d/jeve.conf`：SystemMaxUse=200M，保留 30 天 |
| 数据库备份 | `/usr/local/bin/jeve-backup.sh`，cron `10 4 * * *`，保留最近 7 份（`data/backups/`） |
| 健康探测 | `/usr/local/bin/jeve-healthcheck.sh`，cron `*/5 * * * *`，失败写 `logger -t jeve-health` |
| 备份日志 | `journalctl -t jeve-backup` |

手工恢复：`cp data/backups/jeve-YYYYMMDD-HHMMSS.db data/jeve.db && systemctl restart jeve-web`
