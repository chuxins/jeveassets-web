# scripts/

辅助脚本。除了 `smoke.py` 和 `deploy.ps1`，其余都是**手动按需执行**的工具，
不参与应用运行时、也不被代码 import。

统一约定：

```powershell
cd D:\dsh\jeveassets-web
$env:PYTHONPATH='D:\dsh\jeveassets-web'
python scripts/<名字>.py [参数]
```

服务器上把 `python` 换成 `.venv/bin/python`，`PYTHONPATH` 换成 `/srv/jeve-web`。

## 核心

| 脚本 | 用途 |
|---|---|
| `smoke.py` | 端到端冒烟：认证 → 元数据 → 资产 → 汇总 → 导出 → 价格 → 调度 |
| `deploy.ps1` | Windows 打包 → GitHub → 服务器部署（唯一入口） |

## 状态查看

| 脚本 | 用途 |
|---|---|
| `status.py` | 全看：表行数、设备→角色、会话、每角色数据量 |
| `status.py devices` | 只看设备绑定 |
| `status.py sessions` | 只看会话与撤销状态 |
| `status.py char <名字>` | 单角色的任务状态和数据量 |

**别把它叫 `inspect.py`**：`typing_extensions` 会 `import inspect`，指向本地文件就变成
循环导入，报 `cannot import name 'func' from partially initialized module 'sqlalchemy'`
—— 报错和真实原因离得很远。

## 验证（需要服务在跑）

这些都建临时会话、打到 `/api`、结束后删掉会话，可以安全地在生产上跑。

| 脚本 | 验证什么 |
|---|---|
| `check_sessions.py` | 会话签发、设备 cookie、撤销、级联删除 |
| `check_device_scope.py` | 角色按设备可见 |
| `check_multi_device.py` | 两台设备各授权一个角色，互不干扰 |
| `check_oauth.py` | EVE 是否接受当前 `redirect_uri` |
| `check_audience.py` | 未接单合同显示「发布给谁」 |
| `check_counterparty.py` | 合同「对方」是相对我的对手方，不是创建人 |
| `check_new_apis.py` | `/api/comparison` 与 `/api/skills` 的返回 |
| `check_skill_scope.py` | 技能按角色过滤（全部 vs 单角色） |
| `check_skills_state.py` | 技能的 scope 与抓取状态 |
| `check_env.py` | `.env` 是否被正确读到 |

带 `--base-url` 参数的脚本默认打 `http://localhost`；服务器上要打
`http://127.0.0.1:5098`（80 端口是 nginx，`server_name` 不匹配 `localhost` 会走到别的站点）。

## 诊断

排查特定问题时用，问题解决后可以删。

| 脚本 | 排查什么 |
|---|---|
| `diag_deploy.py` | 逐步执行启动流程，找出在哪一步静默退出 |
| `diag_fields.py` | 逐字段对比 ESI 与库里的资产数据 |
| `diag_compare.py` | ESI 实际资产数与库里的数量差异 |
| `check_value.py` | 估值分布：哪些行贡献了最大价值，各价格来源占比 |
| `compare_transfer_filter.py` | 「按类型全砍」vs「按对手方判断」的内部转账差异 |

## 数据修复

一次性操作，改完就不用再跑。

| 脚本 | 做什么 |
|---|---|
| `fix_structures.py` | 把被 ESI 标成 item 其实是建筑的地点解析出来 |
| `fix_skill_groups.py` | 补技能组的 `group_id` 和中文组名 |
| `fill_zh_names.py` | 并发补物品中文名 |
| `refetch_skills.py` | 强制重抓所有有技能权限的角色 |
| `merge_users.py` | 把散落在多个 User 下的角色合并到一个账号 |
| `rebind_characters.py` | 清空角色绑定，下次登录重新认领 |
| `unbind_character.py` | 解绑单个角色（数据保留） |

## 种子数据

在没授权 / 没数据时预览界面效果。都支持 `--clear` 清除。

| 脚本 | 造什么 |
|---|---|
| `seed_multichar_demo.py` | 几个假角色，预览多角色界面 |
| `seed_snapshots.py` | 几天历史快照，验证曲线渲染 |
| `seed_wallet_demo.py` | 余额 + 流水，没 wallet 权限时预览钱包面板 |
