# jeve-web

[jEveAssets](https://github.com/GoldenGnu/jeveassets) 的 Web 重写版。

- **P0**：ESI 授权 → 资产抓取 → 入库 → 估值 → 筛选/排序 → 汇总 → CSV 导出
- **P1a**：真实市场价（Fuzzwork 聚合接口）+ 自动调度器 + 全中文界面

- 上游：Java 8 + Swing 桌面程序（GPL-2.0，143,900 行 / 666 个类）
- 本仓库：Python 3.12 + FastAPI + SQLAlchemy 2 + 零构建 ES Module 前端
- 设计文档：[docs/design.md](docs/design.md)
- 许可证：GPL-2.0（跟随上游 jEveAssets）

## 快速开始

```powershell
# 1) 装依赖
python -m pip install -r requirements.txt

# 2) 配置（.env 已在仓库里给了一份开发用默认值）
copy .env.example .env

# 3) 建库 + 导入 SDE + 生成演示数据 + 拉真实市价
$env:PYTHONPATH = (Get-Location).Path
python -m app.bootstrap --mock --price

# 4) 起服务
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

打开 <http://127.0.0.1:8000> → 点「载入演示数据（Mock）」→ 表格、汇总、导出全部可用。
起服务时调度器会自己按 TTL 续抓价格，不需要手动点。

### 接真实 EVE 账号

1. 在 <https://developers.eveonline.com> 建一个 application，callback 填
   `http://127.0.0.1:8000/auth/callback`，勾选 `esi-assets.read_assets.v1`、
   `esi-universe.read_structures.v1`（公司资产再加 `esi-assets.read_corporation_assets.v1`
   与 `esi-characters.read_corporation_roles.v1`）。
2. `.env` 填 `ESI_CLIENT_ID` / `ESI_CLIENT_SECRET`，把 `MOCK_MODE` 设 0。
3. 首页点「使用 EVE 账号登录」→ 授权 → 回跳后自动写入角色。
4. 点「更新数据」触发抓取，右下角面板实时滚日志。

## SDE 从哪来

P0 直接复用上游仓库自带的 `data/items.xml`（11.5 MB / 38,651 行）与
`data/locations.xml`（2.1 MB / 15,032 行），由 `.env` 的 `SDE_DIR` 指向。
生产环境建议改用 Fuzzwork 的 SDE CSV 导出或 ESI `/universe/types` 增量补齐。

## 价格从哪来

一次 `GET /aggregates/?region=<id>&types=<csv>` 就拿到某个星域下**所有 8 种**可抓模式
（buy / sell × max / weightedAverage / median / percentile），外加挂单量与单数，
所以 90 个物品只要 1 个请求、约 1 秒。

| 配置项 | 默认 | 说明 |
| --- | --- | --- |
| `PRICE_SOURCE` | `fuzzwork` | 价格源；`janice` 需要 API key |
| `PRICE_REGIONS` | `10000002,10000043,10000032,10000030,10000042` | 降级链：加达里 → 艾玛 → 盖伦特 → 米玛塔尔 → 塔什蒙贡 |
| `PRICE_COVERAGE` | `0.95` | 覆盖率到多少就停止降级 |
| `PRICE_TTL` | `3600` | 价格多久算过期（秒） |

几个现实约束，别当成 bug：

- **不是所有物品都有市价**。过期活动物品、QA 物品、限量版（`Expired ...`、`Festival-only ...`）
  常年没人挂单，覆盖率 80–90% 是正常的；抓不到就回落到 SDE 兜底价，并在前端标出「兜底价」。
- **全量刷新语义**：每轮抓完先清掉该源的全部旧行再写入。只有覆盖率过半才清，
  避免一次网络抖动把整库价格洗白。
- **默认模式是 `sell_avg`（按量加权的卖价均值）**，不是 `sell_max`。
  最高价很容易被 1 ISK 或天价钓鱼单污染——真实数据里见过 144 亿 ISK 的卖单挂在一个普通物品上。
- 降级链每往下一层只重抓「还没拿到价的物品」，不是重抓全部。

## 找高价值装备

`item_types.tech` 是 SDE 的装备档次（等价于 `invMetaGroups`），玩家口语里的
「势力装备」「死亡空间装备」「官员装备」就是它，不需要额外抓取：

| 档次 | 说明 | 典型物品 |
|---|---|---|
| `Faction` | 势力 | 黑暗血袭者跃迁扰频器、帝国海军立体炸弹 |
| `Deadspace` | 死亡空间 | 科波斯电磁装甲增强器 X型、科马克改装件 |
| `Officer` | 官员 | 埃斯塔梅尔改装件 |
| `Tech II` / `Tech III` | T2 / T3 | — |
| `Storyline` / `Abyssal` | 故事线 / 深渊 | — |

界面上工具栏有「档次」下拉，还有一键「高价值装备」按钮（势力 + 死亡空间 + 官员，按价值降序）。
API 侧是多值参数：

```
GET /api/assets?tech=Faction&tech=Deadspace&tech=Officer&sort=value&order=desc
```

`tech` 同时是筛选树里的字段，可以和其他条件组合：

```json
{"type":"and","children":[
  {"field":"tech","op":"in","value":["Faction","Deadspace"]},
  {"field":"value","op":"gte","value":100000000}
]}
```

## 折叠：舰船 / 容器里的东西

资产是树形结构（舰船里装着装备、货柜里堆着物资），但平铺成表就很难看出
「这艘船里到底有什么」。默认视图**只显示顶层**，父行后面跟一个摘要：

```
台风级舰队型    势力   421,870,213   ▸ +80 件 · 589,129,939
```

点 `▸` 展开：前端单独发一次 `?root_id=<item_id>&collapse=false`，把子项插在父行下面。
再点收起。工具栏的「折叠」勾选框可以关掉，回到全平铺（2116 行）。

API：

| 参数 | 说明 |
|---|---|
| `collapse=true`（默认） | 只返回 `depth=0` 的顶层行，附加 `children_count` / `children_value` |
| `collapse=false` | 全平铺，父子行都在 |
| `root_id=<item_id>` | 只返回这艘船/这个容器的子项 |

实现上要注意：子项聚合是独立的子查询，必须显式 `join` 自己那份 `item_types`
别名，并把价格标量指向该别名。否则 SQLAlchemy 会把主查询的 `ItemType` 塞进子查询的
FROM，变成 1961 × 38651 的笛卡尔积——查询从 0.02 秒变成 60 秒超时。

## 资产快照与趋势

价格是真的之后，「这个月赚了还是亏了」才有意义。

**只存汇总，不存明细**：20 万行 × 365 天 = 7300 万行，SQLite 撑不住也没人看。
`asset_snapshots` 每个「角色 × 天 × 估值模式」一行，带总估值、钱包余额、条目数、
数量、体积，以及按品类拆的明细 JSON。

**净值 = 资产 + 现金**。只比资产会漏掉「卖装备换现金」——资产掉了但现金涨了，
净值其实没变。所以图上是三条线：

| 线 | 含义 |
|---|---|
| 净值（实线） | 资产 + 钱包余额，这是「我到底有多少钱」 |
| 资产（虚线） | 只算物品估值 |
| 现金（黄线） | 钱包余额 |

**口径必须一致才能比**。某天还没授权钱包时 `wallet_balance IS NULL`，那天的「净值」
其实只是资产，直接和今天相减会凭空多出一天的量——实测出现过 `+188 亿 / +128%` 的假信号。
所以 `_change()` 会检查两天的钱包数据是否都存在：

```python
comparable = bool(cur_rows) and bool(prev_rows)
basis = "net" if comparable else "asset"
```

退化成资产口径时前端显示「缺现金数据」，不冒充净值。

- 调度器每天跑一次（`snapshot` 任务，TTL 24 小时）；
- 点「更新数据」也会顺带记一笔，点完刷新就能看到今天这个点；
- 同一天重跑是**覆盖**（`uq_snapshot_char_day_mode`），点几次都不会长出多条；
- 保留 3650 天，再久的自动删。

界面：统计卡多一张「较上次」（净值变化，资产和净值方向不一致时会额外提示），
下面一条 SVG 折线，可切 7 / 30 / 90 / 365 天，附「记一笔」按钮。

接口：

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/snapshots?days=30&mode=` | 时间序列（资产/现金/净值）+ 与上一次的对比 |
| GET | `/api/snapshots/by-category` | 分品类对比最近两天：谁涨得最多、谁亏了 |
| POST | `/api/snapshots` | 立刻记一份（同日覆盖） |

> 想快速看到曲线效果：`python scripts/seed_snapshots.py --days 30` 会造 30 天**演示数据**，
> `--clear` 只删今天之前的，保留真实记录。

### 资产变动明细（点【较上次】卡片）

汇总只能回答「涨了还是亏了」，回答不了「涨的是哪几件东西」。所以快照同时记一份
**物品级明细**：`asset_snapshot_items` 按「角色 × 天 × 估值模式 × 物品 × 地点」聚合，
同一件装备散在几个货柜里会合并成一行——逐 `item_id` 存的话 20 万行 × 365 天根本放不下。

点统计区的【较上次】卡片弹明细表，列是「物品 / 地点 / 数量前→后 / 估值前→后 / 变动 / 原因」，
每条变动再拆成两段，相加严格等于卡片上的总额差：

```
delta = (数量后 - 数量前) × 单价前  +  (单价后 - 单价前) × 数量后
        └────── 数量影响 ──────┘      └────── 价格影响 ──────┘
```

于是「是囤货了还是行情涨了」一眼能看出来。比较的两天与卡片完全一致
（最近两个**有快照**的日子），明细加总对不上卡片就是算错了。

**舰船损失合并 + KM**：船被打爆时，船和它的装配会同时从资产里消失，而快照明细
是按「物品 × 地点」聚合的，看不出这些装备是同一条船上的。所以检测到舰船行数量减少时，
去 zKillboard 找这条船当天的损失，再拉 ESI 明细（`victim.items`）取装配清单：

- 只认**槽位**里的东西（HiSlot / MedSlot / LoSlot / RigSlot / SubSystemSlot / DroneBay / FighterBay），
  货舱（Cargo）和机库（Hangar）不算装配，不参与合并；
- 装配按 `type_id` 在同角色、**同地点**的负变动行里吸收，金额搬进舰船行、原行删掉，
  只是搬家，**合计不变**（所以明细加总仍然等于卡片）；
- 船的「数量」列保持自己的件数，装备件数只体现在「含装配 N 件 · 金额」上——
  两边不是同一个计量单位，混着加会出现「25→5」这种像丢了 20 条船的数字；
- 行上挂 `killmail` 字段，界面显示成 `KM` 链接（zKillboard）；
- 结果缓存进 `killmail_losses` 表（1 小时），网络失败只记日志、少一个链接，**数字不受影响**；
- `KILLMAIL_ENABLED=0` 或接口 `killmails=0` 可整段关掉（不打网络）。

```
GET /api/snapshots/movement?mode=sell_avg&killmails=1
→ rows[].killmail = {id, url, time, total_value, fitted_count, fitted_value}
```

### 哪些东西不给 SDE 底价兜底

估值链是「自定义价 → 市场价 → SDE 底价 → 0」。最后一档对**蓝图、深渊突变件、皮肤/杂项**
是有害的：它们的 `base_price` 是理论值或早已失真，而公开市场根本取不到价，兜底会把估值抬到
离谱的程度（实例：蓝图类底价合计 9.44 万亿，某角色 89% 的估值来自 3 张无市价蓝图）。

所以这些品类/档次**没有市价就记「无市价」、按 0 计**，不拿底价凑数：

| 配置 | 默认值 | 说明 |
| --- | --- | --- |
| `NO_FALLBACK_CATEGORIES` | `Blueprint,SKINs,Apparel,Accessories,Personalization,Special Edition Assets,Placeables,Lights,Celestial,Entity,Starbase,Structure,Structure Module,Infrastructure Upgrades,Sovereignty Structures,Reaction,Ancient Relics,Decryptors,Expert Systems,Colony Resources,Planetary Resources,Planetary Commodities,Orbitals,Abstract,Owner,Station,WorldSpace` | 按 SDE 品类判定 |
| `NO_FALLBACK_TECHS` | `Abyssal` | 深渊突变件（`tech=Abyssal`），每件属性都不同，没有可比市价 |

判断顺序：**先按品类，再按档次**；命中就走「只认市价」分支（自定义价仍然有效）。
普通装备/材料/舰船不受影响，没有市价时照旧用 SDE 底价兜底。

> 影响示例（上线前实测）：全库估值 2.68 万亿 → 0.79 万亿，其中蓝图类 1.91 万亿 → 0.17 万亿。
> 历史快照是按旧口径记的，所以切换当天会看到一次「断崖」，不是真的亏了。

**点【原因】看去向**：原因标签是按钮，点开在表格下方展开这件物品的去向证据，
每条都标置信度——因为不同数据源能证明的强度差很多：

| 证据 | 置信度 | 依据 |
| --- | --- | --- |
| 舰船损失 | 高 | KM 的 `victim.items` 直接记了装配清单 |
| 合同 | 高 | `contract_items` 直接记了 `type_id`、数量和合同价 |
| 同账号内其它角色 | 中 | 另一个角色同期正好多了同样的东西，但证明不了是同一批 |
| 市场 / 钱包流水 | 低 | **ESI 钱包流水不带物品类型**，只能说明同期有成交、有挂单 |

「低」不是「猜的」，而是「同时在发生」——界面会写明这一点，不会把同时发生
当成原因。没有任何记录能对上时，面板直说「可能还没结算、被丢弃、或相关数据没抓到」。

```
GET /api/snapshots/movement/explain?type_id=<类型>&character_id=&mode=
→ {name, since, until, has_strong, signals: [{kind, label, confidence, summary, details[]}]}
```

**仅价格变化的行默认折叠**：持仓没动、纯行情波动的那几百行会盖住真正的买卖操作，
所以主表只留「数量增减 / 新增 / 清空」，价格波动收进一条可展开的折叠区（带合计）。
折叠只影响展示，`totals` 仍按**全部**行统计，所以展开前后都能和卡片对上。

| 项 | 说明 |
| --- | --- |
| `GET /api/snapshots/movement?character_id=&mode=&limit=` | 明细行 + 汇总（含现金变动） |
| `detail_available` | 两天的快照是否有明细；旧快照只有汇总，返回 `false` 并在 `note` 里说明 |
| `rows` | **持仓真的变了**的行（数量增减 / 新增 / 清空），界面主表 |
| `price_only_rows` | 数量没变、只有估值随行情变的行；界面**默认折叠**，点「仅价格变化 N 项」展开 |
| `price_only_count` / `row_count` | 两类各自的项数 / 全部有变化的项数（两栏合计） |
| 保留期 | 汇总 3650 天，明细 `DETAIL_KEEP_DAYS = 180` 天（明细只用来解释近期变动） |

> 明细是随快照一起写的，**从本版本开始积累**：升级前已有的历史快照没有明细，
> 弹窗会明确提示「再记一笔快照之后就能对比了」，不会拿空数据冒充「没有变动」。

## 技能数据的新鲜度

技能点在训练中**每小时都在增长**，所以 `skills` / `skillqueue` 两个任务必须在
`AUTO_TASKS` 白名单里，否则调度器永远不会跑它们，页面会一直显示授权那天的旧值
（实际踩过：站点显示 2,901 万，游戏里已经 2,944 万）。

| 项 | 值 | 说明 |
| --- | --- | --- |
| `AUTO_TASKS` | 含 `skills,skillqueue` | 漏掉就是「页面数字一直不动」 |
| `SkillsGetter.default_ttl` | 3600s | ESI 有 `expires` 头时以头为准 |
| `SkillQueueGetter.default_ttl` | 1800s | 队列会随时插队/清空，刷得更勤 |

`GET /api/skills` 的摘要里带 `updated_at`，界面显示「总技能点 · X 前更新」，
数据陈旧一眼可见。

## 钱包统计口径

钱包的收入 / 支出 / 净额**始终剔除本设备已登录角色之间的相互转账**（`player_donation`、
`player_trading`、公司账户调拨等，且对手方也是自己人）——自己几个号倒钱不是经营收支，
留着会把收入和支出同时放大。页面上会显示「已剔除 N 笔内部转账」。

判据是**对手方是不是自己人**，不是按类型一刀切：`player_donation` 既可能是小号搬钱，
也可能是朋友转给你的真收入，后者必须保留。

> 早期版本有个「排除内部转账」勾选框；现在默认永远剔除，开关已移除。
> 想拿含内部转账的原始数据，直接查库或用 `journal_stats(..., exclude_transfers=False)`。

## AI 洞察（可选）

界面上的「AI 洞察」面板：一条按钮生成当前角色卡的资产摘要，一个输入框可以直接提问。

**接入方式**（OpenAI 兼容接口，留空即关闭）：

```
AI_BASE_URL=https://your-gateway/v1
AI_API_KEY=sk-...
AI_MODEL=deepseek-v4.1-flash
AI_TIMEOUT=60
```

三项都配好时 `/healthz` 返回 `ai_enabled: true`、侧栏出现入口；没配就**完全不显示**，
接口也一律 503，不影响任何既有功能。

**为什么模型不会算错账**：它看不到资产明细，只看到系统算好的聚合事实——

| 送进提示词的东西 | 出处 |
| --- | --- |
| 总估值、行数、统计角色 | 与表格同一套 `value_expr` |
| 品类构成 Top5、单件估值 Top5 | SQL 聚合 |
| 价格来源分布（市价/底价/无市价占比） | `price_source_scalar` |
| 较上次变动的 Top5（数量/价格影响） | `snapshot.movement` |

外加硬截断（`AI_CONTEXT_LIMIT`，默认 6000 字）与系统提示词约束「只能使用给定数据、
数据里没有就说没有」。模型调用失败会被归类成「超时 / 连不上 / 返回异常」并回 502，
前端直接显示原因，不会假装成功。

```
GET  /api/ai/status            → {enabled, model}
POST /api/ai/summary   {character_id?, mode?}
POST /api/ai/ask       {question, character_id?, mode?}
```

## 界面细节

- **表格**：表头吸顶、行悬停高亮、数字列等宽；请求期间表格进入加载态（底部扫光 + 旧内容淡出），
  翻页按钮同时禁用以避免连点竞态。
- **空状态**：没有符合筛选的资产时给出「清除筛选」按钮，一键回到默认视图。
- **弹窗**：打开时锁背景滚动，Esc / 点遮罩关闭逻辑不变。
- **键盘可达性**：按钮、输入框、导航、标签页统一 `:focus-visible` 轮廓。
- **窄屏（≤980px）**：左侧竖向导航变成横向可滚动条，工具栏与 AI 输入自动换行。

## 保存的筛选方案

工具栏「保存方案」把当前筛选/排序/价格模式存下来，下拉一键切回。

- 同名即覆盖，不会攒出一堆「方案 1、方案 2」；
- 后端只收白名单键（`ALLOWED_KEYS`），前端多传字段不会漏进库；
- 不含分页——切回方案总从第一页开始。

## 合同（需要额外授权）

商人的钱主要走合同——流水里 `contract_price` 一笔就是几亿，资产表完全看不到这部分。

需要 `esi-contracts.read_character_contracts.v1`（已在 `.env` 的 `ESI_SCOPES` 里），
老角色要**重新授权一次**才生效。

面板显示：进行中 N 单、押金占用多少、48 小时内到期的单子，以及按类型分布
（物品交易 / 拍卖 / 运输 / 贷款）。点「查看」拉该合同的物品明细——
ESI 没有批量接口，所以是**按需拉**，第一次会慢一点，之后走本地缓存。

```
状态：outstanding（待接单）→ in_progress（进行中）→ finished / failed / expired / rejected
```

`collateral` 只在运输合同里有意义（押金），`price` 是交易价，`reward` 是运费。

### 合同估值

每份合同算出「值不值」：合同价 vs 物品市价。

**方向决定结论**。同一份合同，发布方和承接方的盈亏正好相反：

```python
if role == "issuer":      # 我卖东西：拿 price，付出物品
    net = price - items_value
else:                     # 我买东西：付 price，得到物品
    net = items_value - price
```

角色由 `issuer_id` / `acceptor_id` 和角色自己的 ESI id 比对得出，界面上标 `发布` / `承接`。

**物品价值拿不到就不算**。以下情况 `net_gain` 是 `None`，界面显示 `—`：

- 还没抓物品明细（点「补齐估值」）
- 物品全是 `is_included=false`（要求**对方**提供，不是我的成本）
- 运输合同（本来就没有物品）

这条很重要：早期版本把「物值为 0」当成 `0` 去算，结果一份 7.1 亿的运输合同显示成「亏 7.1 亿」。

单价口径和资产完全一致（`price_scalar`：自定义价 > 市场价 > SDE 底价），
不会出现「同一个物品在资产表和合同里两个价」。

**物品明细是按需抓的**：ESI 没有批量接口，一个合同一次请求。点「补齐估值」
会连续拉（每次 40 份），直到没有未加载的合同为止。

## 钱包与挂单（需要额外授权）

`esi-wallet.read_character_wallet.v1` 和 `esi-markets.read_character_orders.v1`
不在默认授权里，要在 [EVE 开发者站点](https://developers.eveonline.com) 给应用勾上，
然后**重新授权一次**。没授权时接口返回 `authorized: false`，界面上钱包卡片自动隐藏，
不会显示成 0 骗人。

三个任务（同一个 wallet scope）：

| 任务 | TTL | 内容 |
|---|---|---|
| `wallet` | 5 分钟 | 余额，一个角色一行 |
| `journal` | 15 分钟 | 流水，只留最近 90 天 |
| `market_orders` | 15 分钟 | 挂单，全量替换 |

界面上点「钱包」卡片展开面板：总收入/支出/净额/笔数，按类型（市场交易、中介费、
交易税、合同收款…）聚合，下面是可滚动的流水明细，带**对手方**列。范围可切 7/30/90 天。

`ref_type` 的中文词表（41 项）是照真实账号的流水逐个补齐的，不是从文档抄的。

**对手方解析**：流水里只有 `first_party_id` / `second_party_id` 这样的数字。
`_resolve_parties()` 先查本地 `entity_names` 缓存，缺的再批量 `POST /universe/names`，
一次能解 1000 个。方向判断不能只看金额符号——要先把「自己」排除：

```python
if first in own and second:   return names[second], "second"   # 钱是我转出去的
if second in own and first:   return names[first], "first"     # 钱是别人转进来的
```

否则转出也会显示成「来自」，语义正好反了。

`orders_summary()` 算卖单压货价值、买单锁定的保证金、2 天内到期的订单。

### 排除内部转账

小号搬钱、和公司账户之间来回挪，这些不是「赚到的钱」。

**判据是对手方，不是流水类型**。这四类流水既有内部腾挪也有外部往来：

```
player_donation                 角色转账      ← 朋友转你也是这个类型
player_trading                  玩家交易
corporation_account_withdrawal  公司提款
corporation_account_deposit     公司存款
```

勾上「排除内部转账」时，只有**对手方也是本设备已登录角色**的才算内部、才剔除。
给陌生人转的钱、朋友转来的钱，都算真实收支。

**按类型一刀切会错得很离谱**。线上实测（30 天，三个角色）：

| 口径 | 笔数 | 净额 |
|---|---|---|
| 不过滤 | 2475 | **+18,467,122,414** |
| 旧：按类型全砍 | 2149 | **−2,940,215,146** ← 把盈利显示成亏损 |
| 新：按对手方 | 2391 | **+18,467,122,414**（只剔 84 笔内部转账） |

差的这 214 亿全是「非内部往来但类型长得像转账」的流水，被旧逻辑当内部腾挪砍了。

**「本设备」这三个字很关键**：`resolve_character_scope` 已经按设备过滤过，
所以 `own_esi_ids` 里只有这台设备看得到的角色。别的设备上的号转来的钱算外部收入——
那台设备的账本里看不到它，这里也不该当内部腾挪。

认不出对手方（两边都对不上自己）时**保守保留**，宁可少剔也不要吞掉流水。

**这里还修过一个隐蔽的副作用**：以前任何 `EsiAuthError` 都会把 `character.invalid = True`，
于是「没授权钱包」会把整个角色标成失效——连资产都抓不动了。
现在按错误文本区分：只提到 `scope` / `forbidden` 的算「这个接口权限不够」，
不污染角色状态；只有 token 本身坏了才标 invalid。

> 想在授权前先看界面效果：`python scripts/seed_wallet_demo.py` 注入 30 天演示流水，
> `--clear` 清除。

## 会话与设备隔离

### 为什么不用签名 cookie

原来的做法是 `sign_session({"uid": 2})`，无状态、签发不需要落库。代价是**收不回来**：

- 换设备登录 → 旧 cookie 一直有效
- 手机丢/电脑被人用 → 只能等 14 天自己过期
- cookie 泄露 → 无法主动作废

现在会话存在 `user_sessions` 表里，cookie 只放一个随机 id。

### 设备绑定

会话记录 `device_id`，它由两部分组成：服务端生成的随机值（存在长期
`jeve_device` cookie 里）+ UA。cookie 里的 `jeve_device` 也是签过名的。

于是**把 `jeve_session` 抄到另一台机器没用**——那台机器没有对应的
`jeve_device`，会话校验直接判 401。

实测（`scripts/check_sessions.py`）：

```
1) 建会话 … device cookie 有
2) 完整 cookie        → /api/me 200
3) 缺 device cookie   → 200   （等同浏览器清 cookie，放行否则会莫名登出）
4) device 不匹配      → 401   ← cookie 被抄走时的拦截点
5) 设备列表           → 200
6) 登出后旧 cookie    → 401
7) 伪造 session id    → 401
```

第 3 条是有意放宽的：用户清了浏览器 cookie 后如果严格拒绝，会被莫名其妙锁在门外。
代价是攻击者需要**同时**拿到两个 cookie 才能冒用。

### 设备管理

顶部工具栏「设备」按钮：

```
已登录设备（2）
  Chrome / Windows   · 127.0.0.1 · 刚刚        [当前设备]
  Safari / iOS       · 1.2.3.4   · 2 小时前    [踢出]

  [踢出其他所有设备]
```

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/sessions` | 当前账号的活跃会话 |
| DELETE | `/sessions/{id}` | 踢掉指定设备 |
| DELETE | `/sessions` | 踢掉除当前设备外的所有 |

踢出 = 把 `revoked_at` 写上，那台设备下次请求就 401，不用等过期。

### 角色按设备隔离

角色绑定**授权它的那台设备**，换个设备就看不到：

```
设备 A（家里的电脑）        设备 B（手机）
  chuxins1  ✓                （空）
  chuxins2  ✓                这台设备还没有角色
  chuxins7  ✓
```

实现只有三处：

1. `characters.device_id` —— 授权回调里写入当前设备 id；
2. `user_characters()` 按它过滤；
3. `current_user` 把 `device_id` 挂到 `user` 对象上（临时属性），
   所以 25 个调用点**一行都不用改**。

**抓取不受影响**。调度器和快照用 `all_user_characters()`，照旧抓全部角色——
数据不会因为你不看它就变旧，切回那台设备时还是新的。

`/api/me` 之前是直接查表的，绕过了过滤——那才是「能看到别的设备的角色」的真正来源。
现在也走 `user_characters()`。批量打标签同理：看不见的角色也不允许改。

**无主角色**（设备隔离上线之前加的，`device_id` 为空）在下次登录时认领给当时的设备。
所以升级后要**重新授权一次**，之后那些角色就归这台设备了。

反过来：如果你先在手机上登录，那些角色会全归到手机，电脑就看不到了。
想两台设备各看一部分，就在各自设备上分别授权。

### 两台设备各管各的角色，互不踢

授权角色**不会**踢掉其他设备。独占靠「角色绑到授权它的设备」实现：

```
设备 A 授权 chuxins1        → chuxins1 绑到 A
设备 B 授权 chuxins2        → chuxins2 绑到 B

A 看到：[chuxins1]          B 看到：[chuxins2]
两个会话都活着，各用各的
```

实测（`scripts/check_multi_device.py`）：

```
SINGLE_DEVICE = False
1) 设备 A 登录并授权 chuxins1
2) 设备 B 登录并授权 chuxins2
3) 检查两个会话是否都还活着
   A /api/me → 200    A 看到: ['chuxins1']
   B /api/me → 200    B 看到: ['chuxins2']
结果: 通过——两台设备各看各的，互不踢
```

**早先的实现是错的**：授权时 `kick_others=True`，把该账号**所有**会话都撤销。
结果是 A 上授权 chuxins1，B 上正在用的 chuxins2 也被踢下线——
两个不相干的角色互相干扰。

根因是把「会话」当成了「角色」：会话是**账号级**的，一个会话可能承载多个角色，
按会话踢就会误伤。而「角色绑设备」已经能保证独占（A 授权后 B 就看不到 chuxins1 了），
根本不需要动会话。

需要「一台设备在线」的老式行为时，把 `SINGLE_DEVICE=1` 打开。

**401 会带原因**。以前所有未登录都返回同一句话，用户被顶下线后
莫名其妙回到登录页，不知道发生了什么。现在 `_resolve` 会区分：

| 原因 | 返回给前端 |
|---|---|
| `no_session` | 未登录或会话已失效 |
| `revoked` | 账号已在其他设备登录，此设备已下线 |
| `device_mismatch` | 会话与本设备不匹配，请重新登录 |

### 单设备模式

`.env` 里 `SINGLE_DEVICE=1` 打开后，新设备登录会把该账号**其他会话全部作废**——
同一时间只有一台设备在线。

默认关闭。开了之后多开浏览器标签没事（同一个 session），换浏览器就要重新登录。

## 标签与自定义列

### 标签

给资产打本地标记，ESI 不知道也不管这个——纯粹是给自己看的。

```
名称                        标签
黑暗血袭者跃迁扰频器        [待售] [顶级]
Zirnitra                    +
```

点标签格子变成输入框，逗号分隔，回车保存、Esc 取消。空标签显示淡色 `+`。

后端做了规范化：

```python
# 中文逗号也认；去空白、去空项、去重、保序
"待售, 顶级 ，待售"  →  "待售,顶级"
```

限制：单个标签 ≤ 32 字，最多 20 个。超了返回 400 而不是静默截断。

批量接口 `POST /api/assets/tags` 支持 `mode=add`（追加）/ `mode=replace`（覆盖），
返回实际改动行数——批量操作最容易手滑，得让调用方知道改了多少。

**为什么用 `asset_id` 而不是 `item_id`**：`item_id` 在不同角色之间会重复
（唯一约束是 `character_id + item_id`），光靠它定位不到唯一一行。

### 自定义列

工具栏「列」按钮弹出勾选面板，取消勾选就隐藏。

设置存在 `users.settings_json`：

```json
{ "hidden_columns": ["depth", "price_source"] }
```

**换角色也生效**——这是账号级偏好，不是角色级的。

至少保留一列，全取消会被拦住（表格变空壳没有意义）。

不可排序列（价格来源、标签）在表头没有排序箭头，点了也不会发请求。

## 数据库迁移（Alembic）

P1c 之前靠 `app/db.py::_migrate()` 手写 `ALTER TABLE` 撑着 14 个补丁列。现在
schema 演进交给 Alembic。

### 日常改表流程

```powershell
# 1) 改 app/models.py
# 2) 生成迁移草稿
python -m alembic revision --autogenerate -m "add xxx column"
# 3) 人工审一遍（autogenerate 只是草稿，见下）
# 4) 应用
python -m alembic upgrade head
```

`init_db()` 会在启动时自动 `upgrade head`，所以正常部署不用手动跑第 4 步。

### 为什么要人工审

本次加索引时，autogenerate 抓到了三处**不是这次改动**的漂移，全是
`_migrate()` 手写 ALTER 留下的：

```
- 模型有 assets.ix_assets_root_loc，库里没有（_migrate 只加列不加索引）
- prices.sell_volume / buy_volume / sell_orders / buy_orders
  当初是 ADD COLUMN ... DEFAULT 0，留下了 server_default，模型定义没有
- update_jobs.origin 同样
```

如果直接 `upgrade`，`alter_column(nullable=False)` 遇到 NULL 行会失败。
所以迁移里先做数据兜底：

```python
op.execute("UPDATE prices SET sell_volume = 0 WHERE sell_volume IS NULL")
op.execute("UPDATE update_jobs SET origin = 'manual' WHERE origin IS NULL")
```

**规则**：`alter_column` 收紧约束前，先 `UPDATE` 把 NULL 补掉。

### 三种库的处理

`init_db()` 会区分：

| 库状态 | 行为 |
|---|---|
| 有 `alembic_version` | `upgrade head` |
| 空库（全新部署 / 测试） | `upgrade head`，基线迁移建出 17 张表 |
| 有表但没版本表（P1c 之前的库） | 先 `create_all` + `_migrate()` 补列，再 `stamp head` |

第三种是过渡路径，跑过一次就不会再进。`_migrate()` 保留仅为兼容，**不要往
`_ADDED_COLUMNS` 里加新列**。

### 常用命令

```powershell
python -m alembic current      # 当前版本
python -m alembic history      # 迁移历史
python -m alembic check        # 模型和库有没有漂移（CI 用）
python -m alembic downgrade -1 # 回滚一步
```

### 三个 Windows 坑

**① `alembic.ini` 必须纯 ASCII**

alembic 用 `configparser` 读 ini，编码取 locale（Windows 中文系统是 GBK）。
一个 UTF-8 中文注释就会：

```
UnicodeDecodeError: 'gbk' codec can't decode byte 0xb1 in position 3606
```

想加说明就写在 `migrations/env.py` 里，那边是 UTF-8。

**② SQLite 改表靠 batch 模式**

`migrations/env.py` 里设了 `render_as_batch=settings.is_sqlite`。
SQLite 不支持大部分 `ALTER`，batch 模式会「建新表 → 拷数据 → 换名」。

**③ 启动时的插件日志要压两层**

alembic 每次启动刷 7 行 `setup plugin ...`。试过三种方式才压住：

| 方式 | 结果 |
|---|---|
| `env.py` 里 `setLevel` | 无效——插件日志在 env.py 之前打 |
| `env.py` 里 `disabled = True` | 无效——同样时机太晚 |
| **`main.py` 里 `disabled = True`** | **有效**——在 `basicConfig` 之后、一切 alembic 调用之前 |

还有个陷阱：`fileConfig()` 内部会 `logger.disabled = 0`（见 `logging/config.py`
的 `_install_loggers`），所以在它之前设的静音会失效——必须设在外层。

## 部署（Ubuntu + systemd + nginx）

线上：**https://eve-toolsbot.com**，服务器 `47.108.149.69`。

### 目录与服务

```
/srv/jeve-web/            代码（git archive 解压）
/srv/jeve-web/.venv/      Python venv
/srv/jeve-web/.env        生产配置（600 权限，不入库）
/srv/jeve-web/data/
  jeve.db                 SQLite
  sde/items.xml           38,651 个类型
  sde/locations.xml       15,032 个地点
```

```bash
systemctl status jeve-web      # active (running)
systemctl restart jeve-web
journalctl -u jeve-web -f      # 跟日志
```

端口 `127.0.0.1:5098`，nginx 反代到 `eve-toolsbot.com`，证书复用
`/etc/letsencrypt/live/eve-toolsbot.com/`（覆盖主域名，2027-02 到期）。

### 首次部署踩的坑

**① SQLite 上的迁移必须幂等**

`alter_column` 在 batch 模式下要「建新表 → 拷数据 → 换名」，而 **DDL 不参与事务**
（alembic 自己也打 "Will assume non-transactional DDL"）。中途失败会留下
「索引已建、版本未记」的半应用状态，之后每次启动都撞：

```
sqlite3.OperationalError: index ix_assets_root_loc already exists
```

表现是进程静默退出、`systemctl` 显示 `status=3/NOTIMPLEMENTED`、日志里**没有 traceback**。

现在迁移只用 `CREATE INDEX IF NOT EXISTS`，重跑多少次都安全。

**② 服务器缺 `python3.14-venv`**

```bash
apt install -y python3.14-venv
```

**③ `.env` 里漏了 `MOCK_MODE=0`**

不设的话默认 `True`，`/healthz` 返回 `"mock_mode": true`，OAuth 相关行为不对。

**④ EVE 开发者站点要改回调地址**

注册值必须和请求值逐字节一致，生产是：

```
https://eve-toolsbot.com/callback
```

改之前 `/auth/login` 会 302 到 EVE，然后 EVE 报 redirect_uri 不匹配。

### 更新部署：一条命令

```powershell
.\scripts\deploy.ps1
```

它依次做：

```
1. 工作区检查      有未提交改动就拦下来（或用 -Message 顺带提交）
2. push 到 GitHub  自动绕开失效的 127.0.0.1:7877 代理
3. 打包            git archive → 校验包里没有 .env / data/
4. 上传            scp 到 /tmp/jeve-web.tar.gz
5. 服务器部署      解压 → 依赖比对 → 迁移 → 重启 → 健康检查
6. 外网确认        https://eve-toolsbot.com/healthz
```

实测一遍的完整输出：

```
[deploy] 本地版本 e55b45d
[deploy] 推送到 GitHub ...
       28f3c76..e55b45d  main -> main
[deploy] 打包完成 234.4 KB（e55b45d）
[deploy] 上传到服务器 ... 上传完成
[deploy] 服务器执行 deploy.sh ...
    [deploy] 回滚备份：/tmp/jeve-web.backup.181926
    [deploy] 依赖未变，跳过 pip
    [deploy] 应用数据库迁移 ...
    [deploy] 重启 jeve-web ...
    [deploy] 健康检查通过
[deploy] 外网检查 200
```

有用的参数：

```powershell
.\scripts\deploy.ps1 -Message "feat: xxx"   # 顺带提交
.\scripts\deploy.ps1 -SkipPush              # 本地已推过，只部署
```

### 为什么服务器不直接 `git pull`

**这台服务器连不上 github.com**。诊断结果：

```
DNS        github.com → 20.205.243.166   ✓ 能解析
TCP 443    handshake 超时                 ✗ 不通
curl       Host resolved, Trying ... 卡住  ✗
```

DNS 正常但 TCP 握手被阻断，属于网络层限制，服务器侧没有解法。

所以链路是「Windows 打包 → scp → 服务器解压」，GitHub 只承担代码备份与协作，
不参与服务器部署路径。

### 服务器侧脚本做什么

`deploy.sh`（接收 tar 包）：

```
0. 前置检查    包存在、venv 在、包里没有 .env / data/
1. 记指纹      requirements.txt 的 sha256（判断要不要 pip）
2. 备份        app/ migrations/ requirements.txt alembic.ini → /tmp/jeve-web.backup.HHMMSS
3. 解压        写 .deployed-commit 方便下次比对
4. 依赖        指纹变了才 pip install
5. 迁移        alembic upgrade head（失败就停，不让 systemd 反复重启）
6. 重启        systemctl restart jeve-web
7. 健康检查    5 次重试，失败打印 journal 和回滚命令
```

失败时会打印：

```
回滚：cp -a /tmp/jeve-web.backup.181926/* /srv/jeve-web/ && systemctl restart jeve-web
```

`.env` 和 `data/` 不在包里（在 `.gitignore` 里），解压不会覆盖配置和数据库。

### 两个 Windows 坑

**① `.ps1` 必须带 UTF-8 BOM**

PowerShell 5.1 读无 BOM 的 UTF-8 脚本会按 GBK 解析，中文字符串变成乱码，
**脚本前半段会被解析破坏而静默跳过**——表现是「只有最后两行输出，中间什么都没执行」。

**② `$ErrorActionPreference` 不能设 `Stop`**

`git push` / `scp` / `ssh` 都往 stderr 写正常进度（`To https://...`、传输统计）。
在 `Stop` 模式下 PS 5.1 把这些当致命错误，脚本会中途断在 push 那一步。

现在用 `Continue`，每个外部命令自己检查 `$LASTEXITCODE`。

## 点「更新数据」会发生什么

一个作业里按顺序跑完**所有角色**的完整任务链，然后界面自动重载——不需要手动 F5。

```
任务链（11 个）：
  item_types → locations → assets → type_names → location_names → prices
  → wallet → journal → market_orders → contracts → snapshot
```

四个容易踩的点，都已修过：

**① 前端不该写死任务列表**

以前写死 `["item_types","locations","assets"]`，后端加了新任务（钱包、合同）
前端不会跟着跑。现在留空，由后端 `DEFAULT_CHAIN` 决定。

**② `UpdateRequest.tasks` 的默认值不能是 `["assets"]`**

pydantic 默认值曾是 `default_factory=lambda: ["assets"]`，于是「不传 tasks」
等于「只跑资产」——钱包合同永远不会更新。现在默认空列表，空 = 用完整链。

**③ 一个作业要覆盖所有角色**

以前只处理 `characters[0]`，选了「全部角色」也只更新第一个。现在
`JobHandle.character_ids` 存角色列表，`_run` 逐个跑；**全局任务只在第一个角色上跑一次**
（否则 5 个角色会把同一批 SDE 重导 5 遍）。

**④ 作业完成后要重载整个界面**

以前只 `loadFacets().then(refresh)`，新加的角色不会出现在卡片里，得手动 F5。
现在 `reloadAfterJob()` 依次重拉 `/api/me`（角色列表可能变了）→ 健康度 → 筛选方案 →
facets → 完整 `refresh()`（含角色卡、趋势、钱包、合同）。

## 多角色与故障隔离

一个账号挂多个角色（小号）时，最怕的是「一个角色出问题把其他角色拖死」。实测踩过三个坑：

**① 失败任务没有 `next_update` → 永久到期 → 饿死其他角色**

`EsiError` / 鉴权失败时原来只记 `status=error`，`next_update` 停在旧值（通常是过去）。
调度器看到「已到期」就每轮都先跑它，加上 `break`（一轮只放一个角色），
**其他角色永远轮不到**。

修法：所有失败分支都写退避：

```python
ERROR_BACKOFF = 600   # 失败后 10 分钟再试
state.next_update = utcnow() + timedelta(seconds=ERROR_BACKOFF)
```

**② 角色选择固定按 id 顺序 → 同样会饿死**

现在 `Scheduler._cursor` 记住上一轮跑过谁，下一轮从它的下一个开始绕一圈：

```python
start = self._cursor % len(characters)
ordered = characters[start:] + characters[:start]
...
self._cursor = (characters.index(character) + 1) % len(characters)
```

**③ 一个任务抛未捕获异常 → 同角色后面的任务全不跑了**

`_run` 里每个任务单独 try/except，异常时 `db.rollback()` 再继续：

```python
try:
    result = getter.run(...)
except Exception as exc:
    db.rollback()
    handle.append({"level": "error", "message": f"{label}：异常 {exc}"})
```

### 登录入口

没有独立的登录页。未登录时主区域顶上是一条提示：

```
未登录 · 需要 EVE 角色授权        [ 使用 EVE 账号登录 ]
```

登录后这条消失，顶部工具栏出现「＋ 添加角色」——同一个 `/auth/login`，
再授权一次就多挂一个角色到当前账号下。

原来那个大号登录卡片已经移除：单用户自建工具不需要一整屏的欢迎页，
而且它有「使用 EVE 账号登录」和「载入演示数据」两个入口，真实模式下后者只会报 403。

### 角色卡

主区域最上方一排卡片（原来是登录面板的位置），每个角色一张：

```
● chuxins1                        ● chuxins2              ◐ chuxins3
33,613,475,781                    618,608,000             232,460,000
资产 14.7 亿  现金 188.9 亿        资产 6.2 亿  现金 5 万     资产 2.3 亿  现金 未授权
2164 行                           3 行                    2 行 · 1 个任务失败
```

- **顶部工具栏的「＋ 添加角色」** 走 `/auth/login`，再授权一个角色挂到同一账号下；
  未授权过 ESI 时这个按钮不显示；
- 每张角色卡右上角有 `×`，悬停才显形（避免误点）。点它弹出**页面内确认框**：
  上半部列出这个角色的净值、资产行数、现金，红色条说明将删除什么，
  要求**手打角色名**；输错时确认按钮禁用并给出提示。确认后彻底删除
  资产、钱包、流水、挂单、快照、任务状态、作业记录，以及本地保存的
  access/refresh token。不可撤销；
- 多角色时多一张「全部角色」总览卡（单角色时它是重复信息，不显示）；
- 点卡片切换角色，会重拉 facets / 汇总 / 趋势 / 钱包，不会残留上一个角色的数据；
- 状态点：`●` 正常 / `◐` 有任务失败 / `○` 需要重新授权；按净值降序排；
- 卡片数据来自 `GET /api/characters/health`，资产估值用一条聚合 SQL 批量算，不做 N+1。

> 想先看多角色效果：`python scripts/seed_multichar_demo.py` 造两个临时角色，
> `--clear` 清掉。

### 新角色怎么拿到钱包授权

**不需要在 EVE 开发者站点勾任何 scope。** scope 是通过 authorize URL 传的，不走应用配置页：

```
https://login.eveonline.com/v2/oauth/authorize?
  client_id=...
  &scope=esi-assets.read_assets.v1 esi-universe.read_structures.v1
         esi-wallet.read_character_wallet.v1 esi-markets.read_character_orders.v1
  &redirect_uri=http://localhost/callback&...
```

`scope=` 来自 `.env` 的 `ESI_SCOPES`，所以**新角色点「＋ 添加角色」时一次性请求全部权限**。

老角色（在你加新 scope 之前授权的）不会自动获得新权限，用同一个「＋ 添加角色」再用它登录一次即可——
回调会走「已有角色」分支更新 token 和 scope，不会重复建角色。

**授权成功后会自动触发一次抓取**（`_kickoff_refresh`），几秒内资产、钱包、流水、挂单就齐了。
不加这个的话，新角色要排在调度器队尾——实测加第四个号时，前三个跑完之前它一直显示
「钱包未授权」，看起来像授权失败。

### 授权里的两个坑

**① 库里记的 scope 必须是「实际授予」的**

`store_tokens` 以前写的是：

```python
granted = token.get("scopes") or claims.get("scp") or scopes
```

`token` 响应里根本没有 `scopes` 字段，所以只要 JWT 缺 `scp` 就会把**我们请求的**
当成**实际授予的**记进库——库里显示有权、实际调用 401，非常难查。

现在只认 `claims["scp"]`（EVE 真正发的权限），`requested` 仅在没有 `scp` 时兜底。
并且返回实际授予列表，回调用它算出「请求了但没授予」的，写进 `missing_scopes`：

```python
granted = oauth.store_tokens(character, token, pending.scopes)
absent = [s for s in pending.scopes if s not in set(granted)]
```

日志里也会警告：`角色 chuxins4 授权少了 esi-contracts...（多半是在授权页取消了）`。

**② 授权后要重置失败任务的退避**

失败任务会被推到 10 分钟后（`ERROR_BACKOFF`）。刚授权完正好在这个窗口里，
调度器会跳过它——表现成「明明授权了却一直没有数据」，实测踩过。
所以 `_kickoff_refresh` 先做一次：

```python
update(TaskState).where(
    character_id == ..., status == "error"
).values(next_update=utcnow() - timedelta(seconds=1), error=None)
```

再起作用抓。授权完几秒内数据就齐。

### 三个容易踩的配置坑

**① 加进任务链 ≠ 会自动跑**

调度器判断是否到期时，先查 `AUTO_TASKS` 白名单：

```python
def _due_character(self, db, character):
    for task in CHARACTER_CHAIN:
        if task not in settings.auto_task_list:   # ← 白名单过滤
            continue
```

`CHARACTER_CHAIN` 里写了 `wallet`，但 `AUTO_TASKS` 没列它，结果就是**永远不抓**，
表现成「授权了但钱包一直没有数据」。三处必须同时改：

```
AUTO_TASKS=...,prices,wallet,journal,market_orders,snapshot
CHARACTER_CHAIN=("assets","wallet","journal","market_orders","names")
DEFAULT_CHAIN=(...,"prices","wallet","journal","market_orders","snapshot")
```

**② `.env` 会覆盖 `config.py` 的默认值**

改了 `config.py` 的 `auto_tasks` 默认值但没改 `.env`，实际生效的还是 `.env` 里那行。
`settings` 是 `lru_cache` 单例，改完必须重启进程。

**③ 调度器一轮只跑一个角色**

`tick()` 里 `break` 掉，靠 `_cursor` 轮转。这是为了不让多个角色的请求同时打
ESI 错误配额（按 IP 共享）。代价是 N 个角色要 N 轮才轮到一遍，
所以新角色靠授权后的自动抓取，而不是等调度器。

### 数据隔离

删除角色时靠外键 `ON DELETE CASCADE` 清理关联表（`app/db.py` 里 `PRAGMA foreign_keys=ON` 已开）。
实测验证过：删掉一个角色后，另一角色的资产、钱包、快照完好，被删角色的
`assets / wallet_balances / wallet_journal / market_orders / asset_snapshots` 全部归零。

### 健康度

`GET /api/characters/health` 给每个角色算一个状态：

| 状态 | 含义 |
|---|---|
| `ok` | 所有任务正常 |
| `degraded` | 有任务失败，但角色还能用 |
| `broken` | token 失效，需要重新授权 |

前端把它标在角色下拉里（`⚠` / `⛔`），多角色时不用挨个点开看日志。

### 关于 ESI 配额「隔离」

实测确认：**只有错误请求消耗配额**（成功请求返回 `100` 或不返回头），窗口 100 次错误 / 60 秒，
且**按 IP 共享**——不是按 token。所以 `esi/budget.py` 的全局单例是正确设计，
按角色拆开反而会让总配额被重复计算。

真正能做的隔离是上面三条：失败退避、轮转公平、任务级异常隔离。
ESI 配额本身无法按角色隔离，这是 CCP 的设计。

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| GET | `/healthz` | 健康检查 |
| GET | `/auth/login` → `/auth/callback` | ESI OAuth2 + PKCE(S256) |
| POST | `/auth/mock` | 演示登录（仅 `MOCK_MODE=1`） |
| POST | `/auth/logout` | 清会话 |
| GET | `/api/me` | 当前用户 + 角色 + 资产数 |
| GET | `/api/characters` | 角色列表 |
| GET | `/api/characters/health?mode=` | 各角色卡片数据：净值/资产/现金/健康度/失败任务 |
| POST | `/api/characters/{id}/refresh-token` | 手动刷新 token |
| DELETE | `/api/characters/{id}` | 删除角色：全部业务数据 + 本地 token |
| GET | `/api/assets` | 分页资产（`q/category/group/tech/location_id/min_value/max_value/mode/sort/order/filter/collapse/root_id`） |
| GET | `/api/assets/facets` | 品类/组/档次/地点/角色聚合（`value` 英文、`label` 中文） |
| GET | `/api/summary?by=category\|group\|tech\|location\|owner` | 汇总 |
| GET | `/api/exports/assets.csv` | 流式 CSV（与筛选条件同源，表头中文） |
| POST | `/api/update` | 建抓取作业 |
| GET | `/api/update/{id}` | 作业状态 + 日志 + `origin`（manual/scheduler） |
| GET | `/api/update/{id}/events` | SSE 实时进度 |
| **GET** | **`/api/prices/status`** | 价格健康度：行数、来源、最新/最旧时间、是否过期 |
| **POST** | **`/api/prices/refresh`** | 立刻刷一次市价（可 `force=true` 忽略 TTL） |
| **GET** | **`/api/scheduler/status`** | 调度器状态 + ESI 错误预算 |
| **POST** | **`/api/scheduler/tick`** | 手动催一次调度扫描（调试） |
| GET | `/api/schema/columns/assets` | 表格列定义（含 `display` 中文显示列映射） |
| GET | `/api/schema/filters/assets` | 可筛选字段与算子白名单（带中文名） |
| GET | `/api/meta/price-modes` | 9 种价格模式 + 中文名 |
| GET | `/api/meta/dimensions` | 汇总维度 + 中文名 |
| GET | `/api/meta/price-sources` | 价格源与星域列表 |
| GET | `/api/meta/scopes` | ESI scope 中文对照 |
| GET | `/api/snapshots?days=30` | 资产快照时间序列 + 变化对比 |
| GET | `/api/snapshots/by-category` | 分品类两日对比 |
| POST | `/api/snapshots` | 立刻记一份快照 |
| GET/POST | `/api/views` | 保存的筛选方案列表 / 新建（同名覆盖） |
| DELETE | `/api/views/{id}` | 删除方案 |
| GET | `/api/wallet` | 角色钱包余额（未授权时 `authorized: false`） |
| GET | `/api/wallet/journal?days=30&exclude_transfers=true` | 流水：收支统计 + 按类型聚合 + 明细分页 |
| GET | `/api/orders?is_buy=` | 挂单列表 + 概况（卖单价值 / 买单占用资金 / 即将到期） |
| GET | `/api/contracts?active_only=&status=&type=` | 合同列表 + 概况（进行中 / 押金 / 即将到期） |
| GET | `/api/settings` | 界面偏好（当前只有 `hidden_columns`） |
| PATCH | `/api/settings` | 浅合并更新偏好 |
| PATCH | `/api/assets/{asset_id}` | 改标签 / 自定义名 |
| POST | `/api/assets/tags` | 批量打标签（add / replace） |
| GET | `/api/contracts/{id}/items` | 合同物品明细 + 估值（首次访问自动从 ESI 拉） |
| POST | `/api/contracts/load-items` | 批量补齐未加载的合同物品（每次最多 40 份） |

统一响应信封：`{"data": …, "meta": {"total","page","page_size","generated_at"}}`，
错误：`{"error": {"code","message","detail"}}` 或 FastAPI 的 `{"detail": …}`。
（`/api/me`、`/api/schema/columns/assets` 不带信封，直接返回对象/数组。）

## 中文策略

**存储层只存英文标识**（`Ship`、`HiSlot0`、`sell_avg`、`The Forge`），
**只在显示层翻译**，翻译词表集中在 `app/services/i18n.py`：

- 品类、位置标记、价格模式、汇总维度、ESI scope 全部走词表；
- 带序号槽位按玩家习惯从 1 起数（`HiSlot0` → `高槽 1`）；
- 安等分级：≥0.5 高安 / >0 低安 / ≤0 零安；
- 专有名词（地点、星域、组名）**不硬翻**，避免译名歧义。

**物品名和组名是唯一例外**：它们有官方译名（「三钛合金」「战列舰」「寒锥级」），
手工翻不出准的。所以 `item_types` 多了三列：`name_zh`、`group_id`、`group_name_zh`，
由 `type_names` 任务按 ESI 的 `?language=zh` 补齐：

- ESI 没有批量端点，只能逐个查，所以用 8 线程并发——647 个物品 + 209 个组约 27 秒；
- 只补「被资产引用且还缺的」，之后每次只跑新增的几十个；
- **SDE 的 `items.xml` 只给组名不给组 id**，所以组中文名必须先由 type 端点回填 `group_id`，
  再查 `/universe/groups/{id}/?language=zh`。这一步顺序错了会一条都写不进去；
- 展示、排序、CSV 全部走 `COALESCE(name_zh, name)` / `COALESCE(group_name_zh, group_name)`；
- **星域名、星系名可以中文化**：`Delve → 绝地之域`、`Jita → 吉他`，
  由 `location_names` 任务按 `/universe/regions|systems/{id}/?language=zh` 补；
- **空间站名是拼出来的**：EVE 的站名格式是 `星系 罗马 - Moon 月 - 所有者 站点类型`，
  ESI 的 `?language=zh` 对这一整串不做翻译（返回的仍是英文）。
  所以自己拼：星系用官方中文，所有者查 `/corporations/{id}` 后对 `CORP_ZH` 词表，
  站点类型尾缀对 `STATION_TYPE_ZH` 词表。`Jita IV - Moon 4 - Caldari Navy Assembly Plant`
  → `吉他 IV - Moon 4 - 加达里海军 总装厂`。词表在 `app/services/i18n.py`，
  遇到没收录的公司或站点类型会保留英文，不会拼出错名；
- **建筑名要单独查**：`/universe/structures/{id}`（必须带角色 token，且角色在那栋建筑里有资产）。
  这里有个陷阱——ESI 会把「建筑个人机库里的物品」的 `location_type` 标成 `item`，
  如果照着 `location_type` 过滤，整栋建筑就会被当成看不见的容器，界面显示
  `外部容器 #1055164044511`。**判断依据要用 id 范围（≥1e12 就是建筑），不要信 location_type**；
- 筛选是**双语**的：`name` / `group` / `location` / `region` / `system` 的
  `eq/contains/starts_with/ends_with` 会同时对中文列和英文列求值再 or 起来。

这样筛选条件、API 契约、与上游数据互换都不会因为语言而失真。

## 目录

```
app/
  core/config.py           pydantic-settings 配置
  db.py                    引擎/会话/建表/增量列迁移（WAL + busy_timeout）
  models.py                User Character TaskState GlobalTaskState ItemType Location Asset Price UpdateJob
  security.py              AES-GCM token 加密 + itsdangerous 会话签名
  schemas.py               Pydantic 出入参
  bootstrap.py             CLI：建库 / 导入 SDE / 造演示数据 / 拉市价
  api/
    deps.py                会话与角色归属校验
    routes/{auth,characters,assets,update,meta,prices}.py
  services/
    sde.py                 items.xml / locations.xml 流式导入
    valuation.py           9 种价格模式、复现价值、占比
    filter.py              条件树 → 参数化 SQL（字段/算子白名单）
    assets_query.py        分页/排序/聚合/流式导出（带中文显示列）
    i18n.py                中文词表与分级函数
    jobs.py                进程内作业 + SSE + 崩溃恢复
    scheduler.py           asyncio 调度循环（串行，全局/角色两级）
    mock.py                演示数据（真实 SDE 物品，数量按品类分层）
    upsert.py              幂等 upsert / 差额删除（SQLite & PG 双 dialect）
    price/
      base.py              PriceSource / RegionQuote / 模式→字段映射
      fuzzwork.py          aggregates 客户端（分块、重试、容错解析）
      refresh.py           星域降级链、覆盖率判定、全量刷新、状态统计
    esi/
      scopes.py            30 个 scope 定义
      oauth.py             PKCE 授权、换 token、JWT 解析
      client.py            重试/限流/分页/304 + 错误预算闸门
      budget.py            ESI 错误配额协调器（单飞 + 冷却）
      base_getter.py       缓存 TTL + 错误分支 + task_state（全局/角色）
      tasks.py             32 种 TaskType（已实装 14 种）
      getters/             assets, contracts, item_types, locations, location_names,
                           names, prices, skills, snapshot, type_names, wallet
web/                       零构建前端（index.html / app.js / style.css）
tests/                     valuation / filter / assets 扁平化 / price 解析与 i18n
scripts/                   smoke.py 端到端冒烟、check_price*.py / check_value.py 诊断
docs/design.md             技术设计文档
```

## 已验证

- 单元测试 236 项全绿：`python -m unittest discover -s tests -t .`
- 端到端 27 项检查全绿：`python scripts/smoke.py http://127.0.0.1:8123`
- SDE 导入：38,651 物品 / 15,032 地点 / 11,286 兜底价
- 演示数据：170 条资产、100 条自定义价，含装配船父子层级
- 真实市价：Fuzzwork 单次请求拿 8 种模式，The Forge 覆盖 73/90（81%），
  降级到其余 4 个星域后仍抓不到的 17 个是过期活动/限量物品，回落 SDE 兜底价
- 调度器：`ticks` 自增，到期自动建 `origin=scheduler` 的作业，
  全局链 `item_types → locations → prices` 2.6s 跑完，日志中文可读
- 中文界面：14 列表头、品类/位置/安等/价格来源全部中文化，
  facets 同时给 `value`（英文，筛选用）和 `label`（中文，展示用）
- 并发：调度器线程 + 请求线程抢写锁不再报 `database is locked`（busy_timeout=15s）

## 已实现（P1b / P1c 之后）

- 资产快照与历史曲线、分品类变化对比
- 保存的筛选方案、标签、自定义列、隐藏列偏好
- 钱包余额 / 流水 / 挂单、合同 + 物品明细 + 方向感知估值
- 跨角色对比、技能与训练队列
- Alembic 迁移（启动时自动 `upgrade head`）
- 服务端会话 + 设备隔离
- 多角色故障隔离：失败退避、游标轮转、任务级异常隔离
- Windows → GitHub → 服务器部署链路

## 尚未实现

P1d（路线图见 `docs/design.md` §16）：

- 其余 18 种 TaskType：`account_balance`、`blueprints`、`contract_items`、`contract_prices`、`clones`、`divisions`、`industry_jobs`、`mining`、`public_market_orders`、`owner`、`faction_warfare`、`planetary`、`ship`、`structures`、`transactions`、`manufacturing_prices`、`loyalty`、`npc_standing`
  （当前 `GETTERS` 已实装 14 种，`tasks.py` 共定义 32 种）

P2：

- 蓝图 / 工业 / 采矿 / 技能页深化、制造 BOM、fitting 折算、Webhook

P3（按需）：

- 路线规划、套利扫描、现金流预测、移动端

明确不做（已决策，不是遗漏）：React 18 + TanStack + ECharts 前端替换、Redis/RQ 作业队列、多用户、Stockpile、Tracker 历史记录。

不在范围：多用户协作、Parquet/DuckDB 冷存储、跨区套利计算。
