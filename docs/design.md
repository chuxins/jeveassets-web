# jEveAssets Web 版 技术设计文档

| 项 | 内容 |
|---|---|
| 项目代号 | jeve-web |
| 版本 | v0.1（P0） |
| 日期 | 2026-11-20 |
| 上游 | [GoldenGnu/jeveassets](https://github.com/GoldenGnu/jeveassets) `main` @ `1751fed`（8.2.4 DEV BUILD 1） |
| 许可 | 上游 GPL-2.0；本衍生项目沿用 GPL-2.0 |
| 状态 | P0 已实现（骨架 + 资产链路），P1/P2 待做 |

---

## 1. 背景与目标

### 1.1 上游是什么

jEveAssets 是 EVE Online 的**离线资产/账务管理器**：通过官方 ESI API 拉取角色与公司的资产、钱包、订单、工业、合同、采矿、技能等数据，落到本地库，提供估值、库存目标（stockpile）、收益追踪（tracker）、市场分析与导出。

上游实况（读码统计，非文档宣传）：

| 指标 | 实测值 |
|---|---|
| Java 源文件 | 666（`src/main` 583 + `src/test` 83） |
| 代码行数 | 约 143,900 |
| 包分布 | `gui` 307 / `io` 122 / `data` 103 / `i18n` 39 |
| 功能页签 | 23 个（assets、stockpile、tracker、orders、journal、industry、contracts、mining、skills、routing…） |
| ESI 拉取器 | 32 个 `Esi*Getter` |
| 更新任务类型 | 27 个 `TaskType` |
| OAuth scope | 30 个（CHARACTER 19 / CORPORATION 10 / PUBLIC 1 类） |
| 本地存储 | Profile 主库 SQLite（旧 XML 自动迁移）+ 设置/库存/追踪 XML |
| 估值价格源 | Fuzzwork（按 region，默认 The Forge 10000002）、Janice（按 station，默认 Jita 4-4，需 API Key） |
| 价格模式 | sell/buy × max/avg/median/percentile + 自定义，共 9 种；普通/复现/制造三套独立配置 |

### 1.2 为什么要 Web 化

| 桌面版的问题 | Web 版的价值 |
|---|---|
| 单机、单人、要装 Java 与安装包 | 浏览器即用，多设备、可多角色/多人共享 |
| 全量数据进内存（10 万行），大账号会卡 | 服务端分页/聚合，前端虚拟表格 |
| 更新靠手动点 + 模态进度条，必须守着 | 后台定时任务 + SSE 实时进度，关页面也照跑 |
| 数据在本地文件，换机要拷 | 集中存储，天然可备份、可分享视图链接 |
| 表格状态不可分享 | 筛选/视图以 URL 承载，直接发链接 |
| 无法做定时报表/告警 | 天然支持 Webhook、日报、BI 导出 |

### 1.3 交付范围

**P0（已完成）**：工程骨架、数据库 schema、ESI OAuth2（PKCE）、`BaseGetter` 抓取框架（expires 缓存 + 错误限流）、Assets / ItemTypes / Locations 三条链路、估值引擎、资产表格页（服务端分页/筛选/排序/汇总）、CSV 导出、Mock 模式（无 EVE 账号也能跑通全链路）、Docker 部署。

**P1a（已完成，本文 §14）**：Fuzzwork 真实市价（一次请求 8 种模式）、5 星域降级链、全量刷新与陈旧清理、全局任务缓存表、串行调度器、ESI 错误预算协调器、作业崩溃恢复、全中文界面。**本阶段第一次让估值数字来自真实市场，而不是 SDE 兜底价。**

**P1b / P1c / P1c-2（已完成，本文 §14bis–§14quinquies）**：资产快照与趋势、保存的筛选方案、钱包余额与流水、市场挂单、合同与物品明细、方向感知的合同估值、标签、自定义列、Alembic 迁移、服务端会话与设备隔离、跨角色对比、技能与训练队列、Windows→GitHub→服务器的部署链路。

**不做**（明确决策，不是遗漏）：React 正式前端、Redis/RQ、多用户、Stockpile、Tracker 历史记录、路线规划。理由见 §16 路线图。

---

## 2. 上游逻辑分析（迁移依据）

数据流一句话：**ESI → Getter（按 expires 缓存）→ SQLite Profile → 内存 `List<MyAsset>` → 表格模型 → 叠加价格引擎 → 筛选/视图/导出**。

### 2.1 认证与授权

- `EsiAuth`：两种回调——内置 `MicroServe` 本地 HTTP（端口监听）或自定义 URL；token 存于 `EsiOwner`。
- `EsiScopes`：枚举 30 个 scope，按 `ScopeType`（CHARACTER / CORPORATION / PUBLIC）分组；`CORPORATION_ROLES` 标记 `forced=true`——没有公司角色就取不到任何公司级数据，必须先要这个 scope。
- 结论：Web 版必须**在授权页显式展示 scope 与"公司数据需要角色"的前置条件**，并把缺 scope 变成可见状态而不是静默失败。

### 2.2 抓取节奏（最关键的一条）

`AbstractEsiGetter` 不自己拍 TTL，而是读 ESI 响应头：

```
setNextUpdateInner(expires)   // 响应头 expires
checkErrors()                 // X-ESI-Error-Limit-Remain / Reset
```

- 每次请求后按 `expires` 写回"下次可更新"时间；
- 剩余错误配额低于阈值时进入冷却（`errorReset`），重试带退避；
- `forceUpdate` 可绕过（用于首次授权、token 失效、手动强刷）。

**这是整个系统的调度心脏，Web 版用 `task_state(character_id, task_type, next_update)` 原样复刻。**

### 2.3 27 个 TaskType（Web 版的抓取任务清单）

`Account Balance、Assets、Blueprints、Contracts、Clones、Contract Items、Contract Prices、Division Names、Industry Jobs、Item Types、Journal、Locations、Market Orders、Mining、Public Market Orders、Account、IDs to Names、Faction Warfare、Planetary Assets、Active Ship、Structures、Transactions、Skills、Manufacturing Prices、Loyalty Points、NPC Standing`

### 2.4 估值

- `MyAsset.getValue() / getValueReprocessed() / getValuePerVolume()`，另有 `priceBuyMax / priceSellMin / priceReprocessedDifference / priceReprocessedPercent`。
- `PriceDataSettings.PriceMode` 九种模式 + 三套用途配置（普通、复现、制造）。
- 价格源抽象成 `PricingFetch`（FUZZWORK / JANICE），Janice 需 `X-ApiKey`。

### 2.5 表格 / 筛选 / 导出

- 每页签一个 `EnumTableColumn` 枚举（资产页含 NAME/NAME_TYPE/NAME_CUSTOM/TAGS/GROUP/CATEGORY/SLOT/CHARGE_SIZE/OWNER/LOCATION/SECURITY/PRICE…）。
- `Filter(column, operator, value)` 树 + `FilterMatcher`/`FilterLogicalMatcher`，可命名保存；再叠加"view"（列集合）——**filter × view 就是可分享的表格状态**。
- `ExportSettings` 支持 CSV / SQL / HTML，列选择、小数/行分隔符、复用 filter/view。

---

## 3. 总体架构

```
                    ┌──────────────────────────────┐
  浏览器 SPA  ──────▶│  FastAPI (api/)              │
  (web/)            │  ├ /auth/*   OAuth2 PKCE     │
                    │  ├ /api/*    查询/导出/元数据 │
                    │  └ /api/update  → job + SSE  │
                    └───────┬──────────────┬───────┘
                            │              │
                 ┌──────────▼───┐   ┌──────▼───────────┐
                 │ services/     │   │ jobs.py 线程池    │
                 │  valuation    │   │  (P1: RQ+Redis)  │
                 │  sde / mock   │   └──────┬───────────┘
                 └──────────┬───┘          │
                            │      ┌───────▼────────────┐
                            │      │ services/esi/      │
                            │      │  client (限流/重试) │
                            │      │  base_getter       │
                            │      │  getters/*         │
                            │      └───────┬────────────┘
                            │              │ HTTPS
                    ┌───────▼──────────────▼───────┐
                    │ SQLAlchemy → SQLite/PG        │
                    └──────────────────────────────┘
                                      │
                              ESI (esi.evetech.net)
```

分层原则：
1. **`services/esi/getters` 只做"取数 + 转换 + 落库"**，不含业务计算；
2. **`services/valuation|stockpile|tracker` 是纯函数域**，输入 ORM 对象/SQL 行，输出值，全部可单测；
3. **`api/routes` 只做参数校验、鉴权、组装响应**，不写业务；
4. 前端只消费 `/api`，不持有业务规则。

---

## 4. 技术选型

| 层 | 选型 | 理由与替代 |
|---|---|---|
| 后端 | Python 3.12 + FastAPI 0.162 | ESI 是纯 REST+OAuth；pydantic 做契约校验最省事。替代：NestJS（同语言全栈但计算类代码更啰嗦） |
| HTTP | httpx 0.28（同步） | 需要精确读响应头（expires、X-Pages、错误限流），httpx 直连最可控 |
| ORM | SQLAlchemy 2.1（同步） | P0 用同步 + FastAPI 线程池；P1 视压测决定是否转 async |
| 迁移 | P0：`Base.metadata.create_all`；P1：Alembic | 表多（30+），一旦上线必须版本化 |
| DB | SQLite（默认，单机） / PostgreSQL 16（生产） | `JSONB`、分区、并发写；P0 同一套 SQL 双跑 |
| 调度 | P0：进程内线程 + `task_state.next_update`；P1：RQ/Celery + Redis | 与上游语义一一对应 |
| 前端 | P0：零构建原生 ES Module SPA；P1：React 18 + TS + TanStack Table/Query + shadcn/ui | P0 先把 API 契约钉死，避免前端返工 |
| 图表 | P1：ECharts | 追踪/估值历史 |
| 认证 | ESI OAuth2 + PKCE，httpOnly Cookie Session | 不引入独立账号体系，EVE 角色即身份 |
| 加密 | AES-GCM（`cryptography`）加密 refresh/access token | 密钥来自环境变量，日志脱敏 |
| 部署 | Docker Compose：`api` (+`worker`/`redis`/`postgres`/`caddy`) | 一条命令起；单容器 SQLite 亦可 |

---

## 5. 模块映射表（Java → Web）

| 上游 | Web 对应 | 说明 |
|---|---|---|
| `Main` / `Program` | `app/main.py`、`core/config.py` | 全局单例 → DI + Settings |
| `io/esi/Esi*Getter`(32) | `services/esi/getters/*.py` | 一一对应，统一继承 `BaseGetter` |
| `io/esi/EsiAuth` + `MicroServe` | `services/esi/oauth.py`、`api/routes/auth.py` | PKCE + state；回调固定 `/auth/callback` |
| `io/esi/EsiScopes` | `services/esi/scopes.py` | 保留 CHARACTER/CORPORATION/PUBLIC 与 forced 依赖 |
| `io/esi/EsiConverter` | `services/esi/convert.py` | ESI DTO → 领域模型（移植重点） |
| `io/shared/AbstractGetter.TaskType` | `services/esi/tasks.py` | 27 个任务枚举 + 默认 TTL 兜底 |
| `data/settings/*`(51) | `models.py: User/Character/PriceRule` | 拆表，不再单文件 XML |
| `data/sde/*` + `data/*.xml` | `services/sde.py` + `data/` | items/locations/agents/jumps 一次性导入 |
| `data/api/my/MyAsset` | `models.py: Asset` + `services/valuation.py` | 计算逻辑抽成纯函数 |
| `gui/tabs/assets/*` | `api/routes/assets.py` + `web/app.js` | 表格 → 服务端分页 + 前端渲染 |
| `gui/shared/table/*` | `api/routes/meta.py` 列定义 + 前端表格组件 | 列 schema 由后端下发 |
| `gui/shared/filter/*` | `services/filter.py` | Filter 树 → SQL 条件（白名单 + 参数化） |
| `io/online/PriceDataGetter` | `services/price.py` | Fuzzwork/Janice 可插拔 provider |
| `io/local/*`(71) | `tools/import_legacy.py`（P1） | 运行时读写 → 一次性迁移 |
| `CliExport` | `api/routes/exports.py` | 同步流式 CSV；大表转异步 job |

---

## 6. 数据库设计

### 6.1 ER 概要

```
users 1─n characters 1─n assets
                │        └─n task_state (UNIQUE character+task)
                ├─1 prices?  （价格按 type×location×mode，全局共享）
                ├─n update_jobs
                └─n tracker_snapshots (P1) ─n tracker_items
item_types 1─n assets        locations 1─n assets
```

### 6.2 核心表 DDL（SQLite 方言，PG 同构）

```sql
CREATE TABLE users (
  id            INTEGER PRIMARY KEY,
  display_name  VARCHAR(64) NOT NULL,
  settings_json TEXT NOT NULL DEFAULT '{}',
  created_at    DATETIME NOT NULL
);

CREATE TABLE characters (
  id               INTEGER PRIMARY KEY,
  user_id          INTEGER NOT NULL REFERENCES users(id),
  character_id     BIGINT  NOT NULL UNIQUE,
  name             VARCHAR(128) NOT NULL,
  corporation_id   BIGINT,
  corporation_name VARCHAR(128),
  is_corp          BOOLEAN NOT NULL DEFAULT 0,
  scopes_json      TEXT NOT NULL DEFAULT '[]',
  missing_scopes   TEXT NOT NULL DEFAULT '[]',
  refresh_token    TEXT,              -- AES-GCM 密文
  access_token     TEXT,              -- AES-GCM 密文
  token_expires    DATETIME,
  invalid          BOOLEAN NOT NULL DEFAULT 0,
  added_at         DATETIME NOT NULL
);

CREATE TABLE task_state (
  id           INTEGER PRIMARY KEY,
  character_id INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  task_type    VARCHAR(32) NOT NULL,
  next_update  DATETIME,
  last_run     DATETIME,
  status       VARCHAR(16) NOT NULL DEFAULT 'idle',  -- idle|running|ok|error|skipped
  error        TEXT,
  UNIQUE (character_id, task_type)
);

CREATE TABLE item_types (
  type_id         BIGINT PRIMARY KEY,
  name            VARCHAR(255) NOT NULL,
  group_name      VARCHAR(128),
  category_name   VARCHAR(128),
  volume          DOUBLE NOT NULL DEFAULT 0,
  packaged_volume DOUBLE NOT NULL DEFAULT 0,
  base_price      DOUBLE NOT NULL DEFAULT 0,
  meta_level      INTEGER NOT NULL DEFAULT 0,
  tech            VARCHAR(16),
  market_group    VARCHAR(64),
  portion_size    INTEGER NOT NULL DEFAULT 1
);
CREATE INDEX ix_item_types_name ON item_types(name);
CREATE INDEX ix_item_types_cat  ON item_types(category_name);

CREATE TABLE locations (
  location_id BIGINT PRIMARY KEY,
  name        VARCHAR(255) NOT NULL,
  system_id   BIGINT, system_name VARCHAR(128),
  region_id   BIGINT, region_name  VARCHAR(128),
  security    DOUBLE,
  kind        VARCHAR(24)     -- station|structure|system|region|other
);

CREATE TABLE assets (
  id             INTEGER PRIMARY KEY,
  character_id   INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  item_id        BIGINT NOT NULL,
  type_id        BIGINT NOT NULL,
  location_id    BIGINT NOT NULL,
  location_flag  VARCHAR(64),
  location_type  VARCHAR(24),
  quantity       BIGINT NOT NULL DEFAULT 1,
  is_singleton   BOOLEAN NOT NULL DEFAULT 0,
  blueprint_copy BOOLEAN NOT NULL DEFAULT 0,
  parent_id      BIGINT,      -- 容器父 item_id
  root_id        BIGINT,      -- 顶层 item_id（资产树根）
  depth          INTEGER NOT NULL DEFAULT 0,
  name_custom    VARCHAR(255),
  tags           VARCHAR(255),
  UNIQUE (character_id, item_id)
);
CREATE INDEX ix_assets_char ON assets(character_id);
CREATE INDEX ix_assets_type ON assets(type_id);
CREATE INDEX ix_assets_loc  ON assets(location_id);
CREATE INDEX ix_assets_root ON assets(root_id);

CREATE TABLE prices (
  id            INTEGER PRIMARY KEY,
  type_id       BIGINT NOT NULL,
  source        VARCHAR(16) NOT NULL,   -- fuzzwork|janice|custom|sde
  location_type VARCHAR(16) NOT NULL,   -- region|station|system|global
  location_id   BIGINT NOT NULL,
  mode          VARCHAR(24) NOT NULL,   -- sell_max|sell_avg|...|custom
  price         DOUBLE NOT NULL,
  updated_at    DATETIME NOT NULL,
  UNIQUE (type_id, source, location_type, location_id, mode)
);

CREATE TABLE update_jobs (
  id           VARCHAR(32) PRIMARY KEY,
  character_id INTEGER REFERENCES characters(id) ON DELETE CASCADE,
  tasks_json   TEXT NOT NULL,
  status       VARCHAR(16) NOT NULL,   -- queued|running|done|error
  log_json     TEXT NOT NULL DEFAULT '[]',
  created_at   DATETIME NOT NULL,
  finished_at  DATETIME
);
```

### 6.2.1 P1a 增量（已落地）

`price` 表补挂单量/单数（Fuzzwork 一次就给），`update_jobs` 补作业所有权，
新增全局任务缓存表：

```sql
ALTER TABLE prices       ADD COLUMN sell_volume BIGINT  DEFAULT 0;
ALTER TABLE prices       ADD COLUMN buy_volume  BIGINT  DEFAULT 0;
ALTER TABLE prices       ADD COLUMN sell_orders INTEGER DEFAULT 0;
ALTER TABLE prices       ADD COLUMN buy_orders  INTEGER DEFAULT 0;

ALTER TABLE update_jobs  ADD COLUMN locked_by    VARCHAR(64);   -- 哪个 worker 在跑
ALTER TABLE update_jobs  ADD COLUMN heartbeat_at DATETIME;      -- 崩溃恢复用
ALTER TABLE update_jobs  ADD COLUMN origin       VARCHAR(16) DEFAULT 'manual';  -- manual / scheduler

CREATE TABLE global_task_state (            -- 见 §14.4
  task_type   VARCHAR(32) PRIMARY KEY,
  next_update DATETIME,
  last_run    DATETIME,
  status      VARCHAR(16) DEFAULT 'idle',
  error       TEXT
);
```

P0→P1a 的升级靠 `app/db.py::_migrate()`（`inspect().get_columns` + `ALTER TABLE`）
兜住，`create_all` 不会改已有表。引入 Alembic 后这段删掉（P1c）。

### 6.3 索引与容量估算

| 表 | 单账号行数量级 | 说明 |
|---|---|---|
| assets | 3k ~ 30k（大工业号 20 万+） | 按 `character_id` 分区；`UNIQUE(character_id,item_id)` 保证幂等 upsert |
| item_types | 4.5 万 | 全量 SDE，只读 |
| locations | 3 千 ~ 5 万 | 含结构（按角色可见性） |
| prices | 4.5 万 × 位置 × 模式 | **只存聚合价，不存订单簿**，否则每区几十万行 |

---

## 7. ESI 集成设计

### 7.1 端点（P0 三条链路）

| 任务 | ESI 端点 | 说明 |
|---|---|---|
| Assets | `GET /characters/{id}/assets/` + `/corporations/{id}/assets/` | 分页（`X-Pages`），响应内含嵌套 `items`，需扁平化 |
| Item Types | SDE `data/items.xml` 本地导入 | 含 name/volume/price/meta/tech/materials |
| Locations | SDE `data/locations.xml` + `POST /universe/names/` | 结构/玩家建筑名需实时解析 |

### 7.2 抓取基类语义（复刻 `AbstractEsiGetter`）

```python
def run(self, db, character, force=False):
    st = self.task_state(db, character)                 # task_state 行
    if not force and st.next_update and st.next_update > now():
        return Skipped(next_update=st.next_update)      # 不发请求
    try:
        payload, headers = self.fetch(character)        # httpx
        rows = self.convert(payload)                    # DTO → 模型
        self.persist(db, character, rows)               # upsert
        st.next_update = parse_expires(headers) or now()+self.default_ttl
        return Ok(rows=len(rows), next_update=st.next_update)
    except EsiErrorLimit as e:
        st.next_update = e.reset_at                     # 进入冷却
        st.status = "error"; raise
```

要点：
- `parse_expires` 读响应头 `expires`（RFC1123），解析失败则退回 `default_ttl`（assets 5 分钟、item_types 24 小时、locations 1 小时）；
- 错误限流：`X-ESI-Error-Limit-Remain < 20` 时停止本次批量，按 `X-ESI-Error-Limit-Reset` 冷却；
- 401 + `invalid_token` → 先 refresh；refresh 失败 → 标记 `character.invalid=1` 并提示重新授权；
- 403 且 body 含 `"expected scope"` → 解析缺失 scope 写入 `missing_scopes`，前端红点提示。

### 7.3 OAuth2（PKCE）

```
GET /auth/login
  → state = urlsafe(32B), code_verifier = urlsafe(48B), challenge = S256(verifier)
  → 302 https://login.eveonline.com/v2/oauth/authorize
        ?response_type=code&redirect_uri=..&client_id=..
        &scope=..&state=..&code_challenge=..&code_challenge_method=S256
GET /auth/callback?code=&state=
  → 校验 state（服务端一次性存储）
  → POST https://login.eveonline.com/v2/oauth/token
        grant_type=authorization_code & code & code_verifier
        Authorization: Basic base64(client_id:client_secret)
  → 解析 access_token(JWT payload, 不验签只读声明)：sub=CHARACTER:EVE:<id>, name, scopes
  → upsert Character（token AES-GCM 加密入库）→ 建 session → 302 /
```

刷新：`grant_type=refresh_token`，提前 60 秒刷新。

---

## 8. 核心算法

### 8.1 估值（纯函数，`services/valuation.py`）

```
price(type_id, location, mode):
    1) prices 表 (source=custom, 匹配 location)      # 用户自定义价最高优先
    2) prices 表 (source=fuzzwork|janice, 匹配 location)
    3) item_types.base_price                          # SDE 兜底
    4) 0
value(asset)          = quantity × price(type_id, …)
value_per_volume      = value / max(1e-9, quantity × volume)
reprocessed_value     = Σ( material.qty × yield(0.906, 精炼效率) / portion_size × 材料价 )
```

- 九个 `PriceMode` 与上游一致，默认 `sell_avg`；
- 三套用途（普通/复现/制造）在 P1 落地为三条独立设置。

### 8.2 资产树扁平化

ESI 响应是嵌套结构（容器内含 `items`）。转换规则：

```
walk(node, parent_id, depth):
    root_id = parent_id or node.item_id      # 顶层即自身
    emit(item_id, type_id, quantity, parent_id, root_id, depth)
    for child in node.items: walk(child, node.item_id, depth+1)
```

保留 `root_id/depth` 后，前端"按容器展开"只需 `WHERE root_id = ?`，无需递归 SQL。

### 8.3 汇总

`summary` 用一条 SQL 完成（避免 Python 侧全表加载）：

```sql
SELECT i.category_name, SUM(a.quantity) AS qty, SUM(a.quantity * p.price) AS value
FROM assets a JOIN item_types i USING(type_id)
LEFT JOIN prices p ON p.type_id=a.type_id AND p.mode='sell_avg' AND p.location_type='region' AND p.location_id=:region
WHERE a.character_id IN (:ids) GROUP BY 1 ORDER BY 3 DESC;
```

（价格缺失时回退 `i.base_price`，用 `COALESCE(p.price, i.base_price)`。）

---

## 9. API 规格

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/auth/login` | 302 到 ESI 授权页（PKCE） |
| GET | `/auth/callback` | 换取 token，建会话，302 `/` |
| POST | `/auth/mock` | 开发用：以 demo 用户登录（仅 `MOCK_MODE=1`） |
| POST | `/auth/logout` | 清 cookie |
| GET | `/api/me` | 当前用户 + 角色列表 + 缺失 scope |
| GET | `/api/characters` | 角色列表（含 token 状态、任务状态） |
| POST | `/api/characters/{id}/refresh-token` | 手动刷新 token |
| DELETE | `/api/characters/{id}` | 移除角色（含全部数据） |
| POST | `/api/update` | `{tasks:[], force:bool, character_id}` → `202 {job_id}` |
| GET | `/api/update/{job_id}` | 作业状态与日志 |
| GET | `/api/update/{job_id}/events` | **SSE** 逐任务进度 |
| GET | `/api/assets` | 查询：`character_id, q, category, group, location_id, min_value, sort, order, page, page_size` |
| GET | `/api/assets/facets` | 筛选器可选值 + 计数（category/group/location） |
| GET | `/api/summary` | `by=category|location|owner|none` 汇总 |
| GET | `/api/schema/columns/assets` | 列定义（key/label/type/width/align/sortable） |
| GET | `/api/exports/assets.csv` | 流式 CSV（复用同一套筛选参数） |
| GET | `/api/prices?type_ids=1,2,3` | 价格读取 |
| POST | `/api/prices/refresh` | 触发价格刷新（P0：SDE 价 + 可插拔 provider） |
| GET | `/healthz` | 健康检查 |

统一响应包装：

```json
{ "data": ..., "meta": { "total": 1234, "page": 1, "page_size": 50, "generated_at": "..." } }
```

错误：`{"error": {"code": "not_authorized", "message": "...", "detail": {...}}}`

---

## 10. 前端设计

### 10.1 P0（零构建 SPA）

- 单文件 `web/app.js` + `web/index.html` + `style.css`；
- 状态全部放 URL（`?character=1&category=Ship&page=2&sort=value`）→ **刷新不丢状态、可分享**；
- 资产表格：服务端分页（默认 50/页），列由 `/api/schema/columns/assets` 动态生成，点表头切换排序；
- 顶部统计卡：总估值、条目数、地点数、最大单笔；
- 更新按钮 → `POST /api/update` → EventSource 订阅 SSE，逐行打印任务进度。

### 10.2 P1（React）

| 页面 | 对应上游页签 | 组件要点 |
|---|---|---|
| 资产 | Assets/Tree/Values/Overview | TanStack Table 虚拟滚动 + 容器树 + 分组汇总条 + 列配置弹窗 |
| 库存目标 | Stockpile | 目标 vs 缺口、进度条、subpile 折叠 |
| 追踪 | Tracker | 快照时间序列 + 差分 + 热力图（ECharts） |
| 市场 | Orders/Prices/Transactions/Journal | 订单簿视图 + ISK 汇总 |
| 工业 | Industry/Materials/Reprocessed/Mining | 作业进度 + BOM 展开 |
| 合同 | Contracts | 状态机 + 明细 |
| 角色 | Skills/Clones/Loyalty/Standing | 纯展示 |
| 路线 | Routing | A* + 安全/跳跃/avoid |
| 设置 | Settings/Accounts/Colors/Proxy | 价格源、主题、别名、Tag |

---

## 11. 安全设计

| 项 | 措施 |
|---|---|
| Token 存储 | AES-GCM（`cryptography`），密钥 `SECRET_KEY` 派生；库里只有密文 |
| 会话 | 签名 Cookie（`itsdangerous`），httpOnly + SameSite=Lax，生产 `Secure` |
| CSRF | 状态变更接口要求 `X-Requested-With: fetch` 头或同源校验（P1 上双提交 token） |
| 注入 | 查询全部 SQLAlchemy 参数化；筛选字段走白名单映射，禁止拼接列名 |
| 越权 | 所有 `/api/*` 按 `user_id → characters` 过滤；`character_id` 必须属于当前用户 |
| 日志 | 不打印 token/authorization；ESI 错误只记 code 与 scope 名 |
| 最小权限 | scope 分档申请（只读资产 / 钱包 / 工业 / 公司），授权页逐项说明 |
| 撤销 | 支持删除角色 → 调 ESI revoke + 清库 |

---

## 12. 部署与运维

```bash
# 单机（SQLite）
cp .env.example .env        # 填 ESI_CLIENT_ID/SECRET
pip install -r requirements.txt
python -m app.bootstrap --mock     # 建库 + 灌 SDE + 造演示数据
uvicorn app.main:app --host 0.0.0.0 --port 8000

# Docker（PG + Redis 预留）
docker compose up -d --build
```

EVE 应用注册（https://developers.eveonline.com）回调填 `<BASE_URL>/auth/callback`，勾选所需 scope。

观测：`/healthz`；结构化日志（`logging` JSON formatter）；P1 加 Prometheus `/metrics` 与抓取失败看板（按 scope 归因）。

---

## 13. 旧数据迁移（P1）

1. 读老 `Default.db`（SQLite）→ 列出表/列 → 映射到新 schema；
2. 读 `settings.xml` / `stockpiles.xml` / tracker XML → 转 JSONB；
3. 优先级：**用户自定义价 > 库存目标 > Tracker 历史 > 别名/Tag > 其余设置**；
4. 验收：同一批资产新旧总估值差 < 0.01 ISK。

`tools/import_legacy.py --profile Default.db --user 1`

---

## 14. P1a：真实市价与自动调度

P0 的价格全部来自 SDE 兜底价，数字能算通但不可信。P1a 补上两件事：**真实市场价**
和**不用点按钮的自动更新**。同时把界面全部中文化。

### 14.1 价格源选型

上游 `jEveAssets` 支持 5 种价格源。Web 版只需要一个能批量、免 key、有聚合值的源：

| 源 | 覆盖 | 批量 | 是否需要 key | 8 种模式 | 采用 |
|---|---|---|---|---|---|
| Fuzzwork `aggregates` | 新伊甸全域 | 一次几百 type | 否 | 一次全给 | ✅ 默认 |
| Janice | 估价接口 | 单个/少量 | 是（付费） | 只给参考价 | ⏸ 预留 |
| EVE-market-history | 历史日线 | 按 type | 否 | 只给日聚合 | ⏸ 预留 |
| ESI `/markets/{region}/history` | 官方 | 按 type 逐个 | OAuth | 只给成交量均价 | ❌ 太慢 |
| SDE `base_price` | 全物品 | 本地 | 否 | 只有 1 个值 | ✅ 兜底 |

关键事实：**Fuzzwork 一次请求就返回 buy/sell × max/weightedAverage/median/percentile**，
也就是上游 8 种可抓模式一次全拿到。这是它能做默认源的真正原因——90 个物品 1 个请求、约 1 秒。

字段映射（`services/price/base.py::MODE_SOURCES`）：

```
sell_max    ← sell.max              buy_max    ← buy.max
sell_avg    ← sell.weightedAverage  buy_avg    ← buy.weightedAverage
sell_median ← sell.median           buy_median ← buy.median
sell_pct    ← sell.percentile       buy_pct    ← buy.percentile
（第 9 种 custom 存在本地 prices 表，用户手填，优先级最高）
```

响应里**所有数值都是字符串**（`"3.4241"`、`"14372704590.0"`），且冷门物品会返回
`{}` 或 `"0.00"`。解析统一走 `_num()/_int()`：非数字、NaN、inf 一律归零，
再用 `RegionQuote.usable()`（任一模式 > 0）过滤，坏数据不会污染价格表。

### 14.2 星域降级链

冷门物品在某个星域没人挂单，就看下一个星域。按用户量排优先级：

```
10000002 The Forge（加达里）→ 10000043 Domain（艾玛）→ 10000032 Sinq Laison（盖伦特）
→ 10000030 Heimatar（米玛塔尔）→ 10000042 Metropolis（塔什蒙贡）
```

规则：

- 每往下一层**只抓还没拿到价的物品**（`remaining = ids - covered`），不是重抓全部；
- 覆盖率 `covered / requested ≥ PRICE_COVERAGE`（默认 0.95）就停；
- 全部区域都试完仍不够就带着当前结果收工，剩下的回落 SDE 兜底价；
- 任何一层抛 `PriceSourceError` 只记警告，不会让整个作业失败。

实测：The Forge 覆盖 73/90（81%），剩下 17 个是过期活动物品/限量版，5 个星域都没有挂单。
**81% 是真实上限，不是 bug**——前端会把这类行标成「兜底价」。

### 14.3 全量刷新与陈旧清理

价格表有 `(type_id, source, location_type, location_id, mode)` 唯一键。每轮刷新：

1. 抓完所有区域，收集全部行；
2. **只有 `covered / requested ≥ 0.5` 才清**该 source 的全部旧行；
3. 写入本轮结果（分批 upsert，2000 行/批）；
4. `report.purged` 记录清了多行。

为什么要「先清后写」：物品一旦没人挂单，旧价会永远留在表里，
表现为「这个物品明明没市场，估值却一直有数」。第一版只做增量 upsert，
结果残留了 16 个 type 的僵尸价格，把 `sell_avg` 从 74 抬到 90——数字看着更好，实际是假的。

为什么门槛是 0.5 而不是 0：如果这轮网络全挂，`covered = 0`，
清表等于把整库价格洗白。宁可留着昨天的旧价，也不要在没数据的时候假装刷新过。

### 14.4 全局任务缓存（`global_task_state`）

P0 的 `task_state` 用 `character_id` 做键，于是 `item_types` / `locations` / `prices`
这三个**不需要角色**的全局任务根本命不中缓存——每次更新都重导 38,651 行 SDE（14 秒）。

P1a 新增：

```sql
CREATE TABLE global_task_state (
  task_type   VARCHAR(32) PRIMARY KEY,   -- item_types / locations / prices
  next_update DATETIME,
  last_run    DATETIME,
  status      VARCHAR(16) DEFAULT 'idle',
  error       TEXT
);
```

`BaseGetter.task_state(db, character=None)` 在 `character is None` 时改用它。
全局任务从此有自己的 TTL 和到期时间，调度器也就有了判断依据。

### 14.5 调度器

`services/scheduler.py` 是一个 asyncio 任务，每 `SCHEDULER_INTERVAL`（默认 60s）跑一次 `tick()`：

```
tick():
  若已有活跃作业 → 直接返回（串行）
  查 global_task_state 到期任务 → 建一个全局作业（item_types+locations+prices）
  否则查各角色 task_state 到期任务 → 建一个角色作业（assets+names）
  本轮只启动一个作业，然后 break
```

**为什么故意串行**：ESI 的错误配额是**按 IP 共享**的，并发抓取只会让配额更快耗尽、
让所有作业一起变慢。串行 + 优先级（全局先于角色）在这个量级下是更好的选择。

作业来源记在 `update_jobs.origin`（`manual` / `scheduler`），前端和日志都能区分，
排查「谁在半夜跑了抓取」时很有用。

### 14.6 ESI 错误预算协调器

ESI 每个响应都带 `X-ESI-Error-Limit-Remain` / `-Reset`。P0 只在 `client.py` 里看了一眼，
没有真正协调。P1a 抽成 `services/esi/budget.py`：

- 全局单例，`Semaphore(1)` 做「单飞」——同一时刻只允许一个 ESI 请求；
- 每次响应后 `note(remain, reset_at)`；
- `remain ≤ FLOOR(20)` 时进入冷却，冷却到 `reset_at`（最多等 `MAX_WAIT=300s`）；
- `wait()` 在拿信号量前后各检查一次，避免排队时配额又被别人吃掉；
- `snapshot()` 给 `/api/scheduler/status` 看当前配额与冷却。

价格抓取走 Fuzzwork，不消耗 ESI 配额，所以两者互不阻塞——这是把价格做成独立
`PriceSource` 而不是 ESI getter 的另一个理由。

### 14.7 作业崩溃恢复

进程内线程做作业，进程一死作业就永远停在 `running`。P1a 用 `heartbeat_at` 补救：

- 每跑完一个任务，`_persist_status` 刷新 `heartbeat_at`（同时写 `locked_by`）；
- 启动时 `resume_pending()`：`status='running'` 且心跳超过 5 分钟 → 标记 `error` 并追加
  「上次进程中断，作业未完成」；`status='queued'` → 重新注册并续跑；
- 返回 `{"interrupted": n, "resumed": n}`，打进启动日志。

没上 Redis/RQ 是刻意的：单进程部署时一个 `heartbeat_at` 就够，多一个中间件就多一处会挂的东西。

### 14.8 SQLite 并发写

调度器线程 + 请求线程 + 作业线程会同时写同一个库。P0 的连接参数只有
`check_same_thread=False`，`busy_timeout` 默认 0 秒，于是 P1a 一上线就报
`database is locked` → `PendingRollbackError`。

修法（`app/db.py`）：

```python
connect_args = {"check_same_thread": False, "timeout": 15}   # 驱动层等锁
PRAGMA journal_mode=WAL
PRAGMA synchronous=NORMAL
PRAGMA busy_timeout=15000                                     # 引擎层等锁
```

WAL 让读不阻塞写，`busy_timeout` 让写排队而不是立即失败。这个量级（单用户、几百行/秒）
不需要更重的方案。

### 14.9 中文化策略

原则：**存储层只存英文标识，只在显示层翻译**。

- 筛选、排序、API 契约、与上游数据互换都不因语言失真；
- 词表集中在 `services/i18n.py`（品类 23 / 位置标记 48 / 价格模式 9 / 维度 4 / scope 38）；
- 带序号槽位按玩家习惯从 1 起（`HiSlot0` → `高槽 1`，`CorpSAG1` → `公司部门 1`）；
- 安等分级：≥0.5 高安 / >0 低安 / ≤0 零安 / 空值未知；
- 专有名词（地点、星域、组名）**不硬翻**。

**物品名与组名的特殊处理**：EVE 有官方译名，手工翻不出来。`item_types` 因此多三列：
`name_zh`、`group_id`、`group_name_zh`，由 `type_names` 任务补齐：

- 物品名走 `GET /universe/types/{id}/?language=zh`；
- **SDE 的 `items.xml` 只给 `group="Plagioclase"` 这种组名，不给组 id**，所以中文组名
  必须先由 type 端点回填 `group_id`，再查 `GET /universe/groups/{id}/?language=zh`。
  `_execute` 里必须先 `persist` 再查组——顺序反了 `select(group_id in ...)` 一条也命中不了
  （这个坑踩过一次，表现是「组名永远不变」）；
- 两类端点都没有批量接口 → 8 线程并发，647 个物品 + 209 个组约 27 秒；
- 任务设 `uses_esi = False`，自己发 HTTP，不占 ESI 错误配额闸门
  （`/universe/types` 与 `/universe/groups` 是只读、带 ETag 的公共端点，串行没有意义）；
- 展示、排序、CSV 走 `COALESCE(name_zh, name)` / `COALESCE(group_name_zh, group_name)`；
- 筛选是**双语**的：`name`、`group`、`location`、`region`、`system` 的
  `eq/contains/starts_with/ends_with` 会同时对中文列和英文列求值再 or 起来，
  玩家看到「战列舰」、脚本写 `Battleship` 都能筛中。

**地点的中文化边界**（`location_names` 任务）：

| 类型 | ESI 端点 | 是否有真中文 | 例 |
|---|---|---|---|
| 星域 | `/universe/regions/{id}/?language=zh` | ✅ 有 | `Delve` → 绝地之域、`The Forge` → 伏尔戈 |
| 星系 | `/universe/systems/{id}/?language=zh` | ⚠️ 部分有 | `Jita` → 吉他；但 `1DH-SX` 这类代号本就没有译名 |
| 空间站 | `/universe/stations/{id}/?language=zh` | ❌ 没有 | 返回的仍是 `Jita IV - Moon 4 - Caldari Navy Assembly Plant` |

空间站名不是固定词条，是客户端按
`{星系} {罗马数字} - Moon {月号} - {所有者} {站点类型}` 拼出来的，所以 ESI 没有
可翻译的整体字符串。**但可以自己拼**（`i18n.zh_station_name`）：

1. 用 `Location.system_name` 的长度切掉开头（不猜正则，避免星系名里的连字符干扰）；
2. 星系换成官方中文（`吉他`）；
3. 查 `/corporations/{owner}` 拿到公司英文名，对 `CORP_ZH` 换成中文；
4. 尾部的站点类型对 `STATION_TYPE_ZH` 换成中文（长串先匹配，防止 `Support` 抢走
   `Logistics Support`）。

结果：`Jita IV - Moon 4 - Caldari Navy Assembly Plant` →
`吉他 IV - Moon 4 - 加达里海军 总装厂`。

两张词表在 `app/services/i18n.py`，未收录的公司/类型保留英文，不会拼出错名。
拼出来和英文完全相同（星系是代号、公司类型都没译名）时 `name_zh` 存空串，
表示「查过、没有更好看的写法」，展示层用 `COALESCE(NULLIF(name_zh, ''), name)` 兜住，
`pending_*` 只看 `IS NULL`，不会每轮重查。

表格列定义用 `display` 字段区分「值列」和「显示列」：

```python
ColumnDef(key="category", label="品类", display="category_label")
```

前端排序用 `row.category`（英文，稳定），渲染用 `row.category_label`（中文）。
facets 同理：`{"value": "Module", "label": "装备"}`——`value` 喂筛选，`label` 上屏。

**这里踩过一个坑**：facets 的 `locations` 曾经把 `value` 填成地点**名称**，
前端拿它当 `location_id` 传回去立刻 422。现在 `top()` 支持 `value_col` 与 `label_col`
分离，地点的 `value` 是 `location_id`（int），`label` 才是中文站名。
凡是「前端会把 value 回传成查询参数」的 facets，都必须保证 value 是后端能吃的类型。

---

## 14bis. P1b：快照、趋势与保存的方案

### 14bis.1 资产快照

价格是真的之后，「这个月赚了还是亏了」才有意义。设计上的关键取舍：

**不存明细**。20 万行资产 × 365 天 = 7300 万行，SQLite 撑不住，也没有人会去看
「2026-03-14 那天的第 18372 行是什么」。所以只存汇总：

```sql
CREATE TABLE asset_snapshots (
  id                INTEGER PRIMARY KEY,
  character_id      INTEGER NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
  day               DATETIME NOT NULL,      -- UTC 00:00，按天去重
  mode              VARCHAR(24) NOT NULL,   -- sell_avg / sell_max / ...
  total_value       REAL NOT NULL DEFAULT 0,
  total_items       INTEGER NOT NULL DEFAULT 0,
  total_quantity    BIGINT  NOT NULL DEFAULT 0,
  total_volume      REAL NOT NULL DEFAULT 0,
  by_category_json  TEXT NOT NULL DEFAULT '[]',  -- [{"key","label","value","items"}]
  created_at        DATETIME NOT NULL,
  UNIQUE (character_id, day, mode)
);
```

三条规则：

1. **同一天覆盖**。`uq_snapshot_char_day_mode` 兜住——用户点几次「更新数据」都只有一条，
   否则曲线会出现一堆同一天的重复点。
2. **没资产的角色不记账**，否则多角色账号的曲线会被一串 0 拉平。
3. **保留 3650 天**，`_prune` 每次写完顺手删超期的。

任务 `snapshot` 是全局任务（`requires_character=False`、`uses_esi=False`），
不发任何网络请求，只读库算汇总。TTL 设 24 小时，并且 `_execute` 返回的 `expires`
是**明天 00:00** 而不是 24 小时后——这样调度器每天零点后跑一次，一天一个点。

### 14bis.2 变化对比

`history()` 返回三块：时间序列 `points`、最新一点 `latest`、与上一次的对比 `change`。
对比算法是「取最近两个有记录的日子」，不是「昨天 vs 今天」——中间断了一天
（比如周末没开机）也能算出正确区间，`since` / `until` 会把实际区间告诉前端。

首日只有一个点时 `delta` 是 `null`，前端显示「还没有历史对比」，不显示 0%。

`category_delta()` 按品类拆开对比最近两天，用 `abs(delta)` 排序，
这样「涨得最多的」和「跌得最狠的」都会浮到前面。

### 14bis.3 前端曲线

零依赖手绘 SVG（`renderTrendChart`）：5 条网格线 + 面积填充 + 折线 + 每个点一个
`<circle>` 带 `<title>` 做 hover 提示。没引 ECharts，因为一条折线不值得多 1 MB 依赖。

Y 轴按数据 min/max 自适应；所有值相等时把区间撑开一格，避免除零。

### 14bis.4 保存的筛选方案

对应上游的「Views」。`saved_views(user_id, name, query_json)`，同名覆盖。

`query_json` 只收白名单键（`ALLOWED_KEYS`），不是把整个 state 原样序列化——
前端将来加字段（比如内部缓存）不会漏进数据库。不含分页，切回方案总从第一页开始。

---

## 14ter. 服务端会话与设备隔离

### 14ter.1 为什么放弃签名 cookie

原实现是 `sign_session({"uid": 2})`：无状态，签发不需要落库。代价是**收不回来**：

- 换设备登录 → 旧 cookie 一直有效
- 手机丢失 / 电脑被人用 → 只能等 14 天自己过期
- cookie 泄露 → 无法主动作废

改成服务端会话表 `user_sessions`，cookie 里只放一个 `secrets.token_urlsafe(32)`：

```
id            随机串（cookie 值）
user_id       归属
device_id     设备指纹（UA hash + 长期 jeve_device cookie）
device_label  "Chrome / Windows"（UA 解析，给人看）
ip / user_agent
created_at / last_seen_at / revoked_at
```

`revoked_at` 非空 = 失效。踢设备就是写这个字段。

### 14ter.2 设备绑定

会话记 `device_id`，校验时会比对 cookie 里的 `jeve_device`（也签名）。所以
**把 `jeve_session` 复制到另一台机器没用**——那台没有对应的 device cookie。

一个有意放宽的点：**缺 device cookie 时放行**。因为用户清浏览器 cookie 后如果严格拒绝，
会被莫名其妙锁在门外。代价是攻击者需要同时拿到两个 cookie，考虑到两者都 `httponly`
且线上 HTTPS，可以接受。

### 14ter.3 角色按设备隔离

`characters.device_id` 记录「这个角色是在哪台设备上授权的」，`user_characters()`
按当前设备过滤。

**关键实现技巧**：`current_user` 把 device_id 挂在 `user` 对象上（临时属性，不入库）：

```python
user._device_id = session.device_id
```

这样 `user_characters(db, user)` 签名不变，**25 个调用点一行都不用改**。

**抓取不受影响**：调度器和快照用 `all_user_characters()`，照旧抓全部角色。数据不会
因为你不看它就变旧。

### 14ter.4 三个踩过的坑

**① 按「会话」踢会误伤**

早期实现是「授权角色时 kick 掉该账号所有会话」。但会话是**账号级**的、可能承载多个角色
——A 上授权 chuxins1，B 上正在用的 chuxins2 也被踢下线。

正确做法：**根本不需要踢**。角色绑到 A 之后 B 就看不到 chuxins1 了，而 B 的会话还在、
还能用它自己那台设备上的角色。独占由角色迁移保证，不是由会话撤销保证。

**② 「连带认领」导致一次登录登了两个号**

授权回调里曾经顺手把同账号所有「无主 / 失联」角色都认领到当前设备。
结果授权 chuxins1 时 chuxins4 也跟着出现。

改成：只设 `character.device_id = 当前设备`，别的一律不猜。

**③ 绑到失联设备 = 角色永久不可见**

`device_id` 指向一台再也不存在的设备（清 cookie、重装浏览器），角色就再也看不见了。
认领逻辑要覆盖这种情况：`device_id` 为空，**或**指向一台从来没出现过的设备，都重新认领。
但「见过但现在没活跃会话」的不认领——那只是那台设备暂时没开。

### 14ter.5 登录后的 401 要带原因

以前所有未登录都返回同一句话，用户被顶下线后莫名回到登录页。现在区分：

| 原因 | 返回给前端 |
|---|---|
| `no_session` | 未登录或会话已失效 |
| `revoked` | 账号已在其他设备登录，此设备已下线 |
| `device_mismatch` | 会话与本设备不匹配，请重新登录 |

---

## 14quater. 合同

### 14quater.1 表结构

```
contracts          contract_id, type, status, availability, price, reward,
                   collateral, buyout, volume, issuer_id, issuer_corporation_id,
                   assignee_id, acceptor_id, for_corporation,
                   date_issued / date_expired / date_accepted / date_completed,
                   days_to_complete, start_location_id, end_location_id, items_loaded

contract_items     contract_id, record_id, type_id, quantity, is_included
```

`is_included=true` 是卖方交付的物品，`false` 是要求买方提供的——**只把前者计入价值**，
后者不是我的成本。

### 14quater.2 物品明细按需抓

ESI 没有批量接口，一个合同一次请求。所以 `items_loaded` 标记是否抓过，
`POST /api/contracts/load-items` 一次补 40 份，前端「补齐估值」按钮连续调用直到没有剩余。

### 14quater.3 方向感知的盈亏

**同一份合同，发布方和承接方的盈亏正好相反**：

```python
if role == "issuer":      # 我卖东西：拿 price，付出物品
    net = price - items_value
else:                     # 我买东西：付 price，得到物品
    net = items_value - price
```

角色靠 `issuer_id` / `acceptor_id` 和角色自己的 ESI id 比对。

**物值拿不到就不算**：没抓明细、物品全是 `is_included=false`、运输合同（本来没物品）
——这几种 `net_gain` 是 `None`，界面显示 `—`。早期版本把它们当 0 算，
一份 7.1 亿的运输合同显示成「亏 7.1 亿」。

### 14quater.4 两个 ESI 字段陷阱

**① `availability` 是 `personal` 不是 `private`**

按 `private` 写映射表 → 120 条 `personal` 一条都命中不了，字段全部为 `None`。
实际枚举：`public` / `personal` / `corporation` / `alliance`。

**② 未接单时 `acceptor_id` 是 `0` 不是 `null`**

```python
if counterparty_id is None:    # ❌ 0 is None → False，整个分支进不来
if not counterparty_id:        # ✅
```

这个尤其阴——从 API 返回的 JSON 上看字段存在、值是 `0`，不打印原始响应根本发现不了。

### 14quater.5 「对方」列的正确含义

「对方」= **相对于我** 的对手方，不是创建人：

- 我是发布方 → 对方是接单人
- 我是承接方 → 对方是发布人

前端早期取 `issuer || acceptor`，自己发布的合同就显示成自己了。

未接单时显示「发布给谁」（可用性）：公开发布 / 指定 · 某人 / 公司内部 / 联盟内部。

---

## 14quinquies. 技能与跨角色对比

### 14quinquies.1 技能名不单独建表

`skill_id` 就是技能书的 `type_id`，所以直接 join `item_types` 拿中英文名和分组，
不维护第二份技能字典。

```
character_skills   skill_id, active_level, trained_level, skillpoints
skill_queue        queue_position, skill_id, finished_level,
                   start_date, finish_date, level_start_sp / level_end_sp
```

`active_level` vs `trained_level`：技能被剥离（clone / 药水）时两者不同，界面标 ⚠。

**队列是整体替换**：改顺序、插队、清空都很常见，增量合并会留垃圾。

### 14quinquies.2 跨角色对比

一条聚合 SQL 算完所有角色的资产估值（不做 N+1），再批量查钱包 / 流水 / 合同 / 技能 / 挂单。

每行给出：净值、资产、现金、**现金占比**、30 天净流、合同盈亏、技能点。

**现金占比**是最有信息量的一个数：

- 高（> 60%）= 在套现
- 低（< 25%）= 在囤货

口径和资产页同一套 `price_scalar`，不会出现两处数字不一致。只看**本设备可见**的角色。

---

## 15. 测试策略

| 层 | 内容 |
|---|---|
| 单元 | `valuation`（价格回退链、复现公式）、`filter`（操作符语义）、`expires` 解析、资产树扁平化 |
| 单元（P1a） | `parse_aggregates`（真实响应夹具、空桶、非法字符串）、`RegionQuote.usable`、`i18n` 槽位/安等分级、`ErrorBudget` 冷却 |
| 单元（P1b） | `snapshot`：汇总计算、同日覆盖、无资产跳过、change 百分比、category_delta |
| 契约 | 每个 getter 用固定 ESI JSON 夹具（`tests/fixtures/`）验证转换，不联网 |
| 集成 | Mock 模式跑全链路：建库 → 灌数 → 查询 → 导出 |
| 端到端 | `scripts/smoke.py`：认证 → 元数据 → 资产/汇总/筛选/导出 → 价格与调度，27 项断言 |
| 前端 | `scripts/check_frontend.js`：DOM stub（含 innerHTML 解析、动态元素解析、事件缓存）实跑 app.js，验证元素齐全 + 点击后请求参数正确 + 弹窗校验行为 |
| 端到端（P1c） | Playwright：登录 → 更新 → 筛选 → 导出 |
| 回归 | 保留上游做"对拍基准"：同一份数据双端算，差异清单化 |

当前基线：**单元 236 项 + 前端自检 59 项**全绿（`python -m unittest discover -s tests -t .`
与 `node scripts/check_frontend.js`）。

单元测试按模块分：

```
test_filter.py            筛选表达式解析与编译
test_valuation.py         估值纯函数（价格优先级、数量、体积）
test_assets.py            资产树扁平化、容器折叠
test_price.py             Fuzzwork 响应解析、星域降级
test_snapshot.py          快照去重、变化对比、basis 降级
test_wallet.py            流水统计、明细分页
test_internal_transfer.py 内部转账按对手方判断（11 项）
test_auth_scope.py        授权 scope 记账、失败任务重置（7 项）
test_sessions.py          会话、设备 cookie、级联删除（16 项）
test_device_scope.py      角色按设备可见（8 项）
test_skills.py            技能点聚合、分组、队列时长（10 项）
test_isolation.py         多角色数据隔离
```

前端自检不是快照测试：`scripts/check_frontend.js` 用 DOM stub **真跑 app.js**，
断言渲染结果和点击后发出的请求参数。它挡过好几次「按钮点了没反应」
「页面被透明遮罩盖住点不动」这类问题。

---

## 16. 路线图与风险

| 阶段 | 内容 | 验收 | 状态 |
|---|---|---|---|
| **P0** | 骨架、schema、OAuth、BaseGetter、Assets/ItemTypes/Locations、估值、资产页、CSV、Mock、Docker | 浏览器可见全部资产与总估值，数字可对账 | ✅ |
| **P1a** | Fuzzwork 真实市价 8 模式、星域降级链、全量刷新、全局任务缓存、调度器、ESI 错误预算、作业崩溃恢复、全中文界面 | 数字来自真实市场；不点按钮也会自己更新 | ✅ |
| **P1b** | 资产快照与历史曲线、分品类变化对比、保存的筛选方案 | 「涨了还是亏了」能回答 | ✅ |
| **P1b-2** | 钱包余额 / 流水 / 挂单、合同 + 物品明细 + 方向感知估值、标签、自定义列 | 商人的钱看得见 | ✅ |
| **P1c** | Alembic 迁移、服务端会话 + 设备隔离、部署链路 | schema 可演进、一台设备一套角色 | ✅ |
| **P1c-2** | 跨角色对比、技能与训练队列 | 横向比较 + 角色成长 | ✅ |
| P1d | 其余 18 种 TaskType（`tasks.py` 共 32 种，`GETTERS` 已实装 14 种；待做：蓝图/工业/采矿/声望/克隆/行星/建筑/派系战争等） | 对标上游核心功能 | 6–8 人日 |
| ~~P1c-React~~ | ~~React 18 + TanStack + ECharts~~ | **已决定不做**：2,386 行零构建 SPA 够用，引入构建链的收益撑不起维护成本 | ❌ |
| ~~P1c-Redis~~ | ~~Redis / RQ~~ | **不做**：单进程线程 + 心跳恢复够用，加外部依赖只增加故障面 | ❌ |
| ~~P1c-多用户~~ | ~~多用户~~ | **不在范围**：单操作者自建工具 | ❌ |
| P2 | 蓝图 / 工业 / 采矿 / 技能页深化、制造 BOM、fitting 折算、Webhook | 增量价值 | 10–14 人日 |
| P3 | 路线、套利扫描、现金流预测、移动端 | 增量价值 | 按需 |

**为什么把 React / Redis / 多用户明确划掉**：这三项在原路线图里各占 3–4 人日，
但它们解决的是「规模化」问题——而当前是单用户、6,500 条资产、5 个角色的规模。
写进路线图是为了留下决策痕迹，避免半年后又把它们当成「待做」。真到需要时再开。

| 风险 | 等级 | 应对 |
|---|---|---|
| ESI 版本漂移 | 高 | pydantic 契约 + 固定夹具 + 订阅 changelog；`X-Compatibility-Date` 固定 |
| Stockpile 规则复杂（上游 106 KB 单文件） | 高 | 拆 6 个子模块 + 与上游对拍 |
| ESI 错误限流导致批量失败 | 中 | 错误预算协调器（单飞 + 冷却）+ 串行调度 + 断点续跑 |
| 大账号性能（20 万行） | 中 | 服务端分页 + 汇总走 SQL + 索引；P1b 压测 |
| Token 泄露 | 高 | 加密入库 + 最小 scope + 撤销通道 + 日志脱敏 |
| 价格数据膨胀 | 中 | 只存聚合价；`prices` 按 location 分区 |
| **Fuzzwork 是单一第三方源** | **高** | 抽象成 `PriceSource`，Janice / EVE-market-history 只需实现 `fetch()` 即可替换；抓不到就回落 SDE 兜底价并标注 |
| **SDE 兜底价失真** | **中** | 如 Hel 的 `base_price` 是 200 亿，现价约 30–80 亿。前端把兜底价标成「兜底价」；P1b 考虑用历史成交均价替代 |
| **聚合价的钓鱼单污染** | **中** | 默认 `sell_avg`（按量加权）而非 `sell_max`；真实数据里见过 144 亿 ISK 的假卖单 |
| **SQLite 并发写** | **低** | WAL + `busy_timeout=15s`；真上多用户时换 PG（`DatabaseUrl` 已是方言无关） |

---

## 17. 附录：代码结构

```
jeveassets-web/
├─ app/
│  ├─ main.py                  FastAPI 装配、静态托管、lifespan（建库/恢复作业/起调度）
│  ├─ bootstrap.py             CLI：--sde / --mock / --reset / --price / --region
│  ├─ db.py                    engine / SessionLocal / Base / 增量列迁移 / WAL+busy_timeout
│  ├─ models.py                ORM（§6），含 GlobalTaskState
│  ├─ schemas.py               pydantic 出入参（AssetRow 带中文显示列）
│  ├─ security.py              AES-GCM + 会话签名
│  ├─ core/config.py           环境配置（调度/价格/区域/覆盖率）
│  ├─ services/
│  │  ├─ sde.py                items.xml / locations.xml 导入
│  │  ├─ valuation.py          估值纯函数（§8.1）
│  │  ├─ filter.py             Filter 树 → SQL 条件
│  │  ├─ assets_query.py       分页/排序/聚合/流式导出（中文显示列）
│  │  ├─ i18n.py               中文词表与分级函数（§14.9）
│  │  ├─ jobs.py               进程内作业 + SSE + 崩溃恢复
│  │  ├─ scheduler.py          asyncio 调度循环（§14.5）
│  │  ├─ mock.py               演示数据生成
│  │  ├─ upsert.py             幂等 upsert / 差额删除（SQLite & PG）
│  │  ├─ price/
│  │  │  ├─ base.py            PriceSource / RegionQuote / 模式→字段映射
│  │  │  ├─ fuzzwork.py        aggregates 客户端（分块/重试/容错解析）
│  │  │  └─ refresh.py         星域降级链 / 覆盖率 / 全量刷新 / 状态统计
│  │  └─ esi/
│  │     ├─ scopes.py          30 scope + 分组/依赖
│  │     ├─ oauth.py           PKCE / 换 token / refresh / JWT 解析
│  │     ├─ client.py          httpx + expires + 限流 + 重试 + 预算闸门
│  │     ├─ budget.py          ESI 错误配额协调器（§14.6）
│  │     ├─ tasks.py           27 TaskType + 默认 TTL + GLOBAL_TASKS
│  │     ├─ base_getter.py     缓存/冷却/落库基类（角色态 & 全局态双分支）
│  │     └─ getters/           assets, item_types, locations, names, prices
│  └─ api/routes/              auth, characters, assets, update, meta, prices
├─ web/                        index.html / app.js / style.css
├─ tests/                      valuation, filter, assets, price
├─ scripts/                    smoke.py（端到端）、check_price*.py / check_value.py（诊断）
├─ docs/design.md
├─ requirements.txt / Dockerfile / docker-compose.yml / .env.example
```
