# 有余（Kanade_Bank）· 项目架构、移植与维护手册

> 适用对象：在本机（开发机）持续开发升级、推送至 GitHub，并在另一台电脑（运行机/部署机）稳定运行日常记账、接入 Hermes Agent 与无损拉取升级的开发者或 AI 助手。
> 最后同步时间：2026-11-29（对应 SQLite Schema v3、API v1、MCP 22 工具、智能记账自动分类与多维统计引擎）

---

## 1. 项目一句话定位与核心原则

**有余**是一个**纯本机运行、零第三方依赖**的个人储蓄规划与 AI 记账系统（仅使用 Python 3 标准库 + 单文件 HTML/CSS/JS）。

系统坚持六条底层设计原则：

1. **单一事实源**：命令行（CLI）、MCP 服务端（Hermes 等 AI 客户端）与本机实时网页（`youyu.py serve`）全部读写同一份 SQLite 账本，并共享同一套 `execute()` 入口、校验逻辑与计算引擎。
2. **纯整数“分”记账**：所有金额在存储、API、MCP 中一律使用人民币整数分（`1 元 = 100 分`，上限 `MAX_CENTS = (2**53 - 1) // 1000`），避免浮点误差；展示层再换算为元。
3. **计划 / 试算 / 实际流水严格分离**：预计工资、固定开支、单次计划款项、买前试算永不自动成为实际流水；只有确认发生的真实收支才进入 `transactions`。
4. **余额核对不污染收支**：银行卡对账产生的差额写入独立表 `balance_adjustments`，计入账面余额，不计入月度收入或支出，可追溯且支持乐观锁撤销（`delete_adjustment`）。
5. **并发安全与防误操作**：SQLite 开启 WAL 模式与 `busy_timeout=10000`；计划修改带 `expected_revision` 乐观锁；流水更正/删除与余额调整撤销校验 `expected_original`；重复提交同 ID 流水/对账保持幂等；只读操作与无效写入绝不创建空数据库文件。
6. **零 UI 也能全掌控**：所有写操作支持 `receipt_mode: "compact" | "detailed"`，查账/月报/试算支持 `--format text` 或 `include_text: true`，直接返回后端精确算好的中文回执卡片、进度条和走势关键节点表，避免 AI 心算出错。

---

## 2. 目录结构与模块职责

```text
Kanade_Bank/
├── youyu_classify.py              # 标准分类引擎：12 支出/6 收入二级词典、同义词与支付方式归一化、内置词库与优先级分类
├── youyu_store.py                 # SQLite 存储层：Schema v3、v1/v2→v3 无损迁移、category_rules、只读统计视图、CRUD 与备份
├── youyu_stats.py                 # 多维统计引擎：多周期聚合、公平环比、Top 商户、标签、趋势、大额/高频小额洞察、分类子预算
├── youyu_report.py                # 业务计算层：status 总览、写后回执与防错提示、月报、预算核销、买前试算、倒推与收益情景
├── youyu_text.py                  # 纯函数渲染层：中文状态卡片、智能记账回执、多维统计报表、月报、试算走势表、规则与分类视图
├── youyu.py                       # 统一门面与 CLI：OPERATIONS JSON Schema、execute()、--format json|text、view 快照生成
├── youyu_mcp.py                   # MCP stdio 服务端：暴露 22 个标准工具，严格 JSON-RPC 2.0 协议
├── youyu_web.py                   # 本机 HTTP 服务：仅监听 127.0.0.1，按需启停与闲置自动关闭，同步网页与 SQLite
├── work/
│   └── purchase-impact.html       # 单文件响应式前端：6 大视图 + 分类统计占比、分类子预算、多条件筛选与智能分类弹窗
├── skills/
│   └── youyu-ledger/
│       ├── SKILL.md               # 便携式 Hermes Agent Skill v2.0（智能记账翻译协议 + 意图路由 + 6 条硬性铁律）
│       ├── references/
│       │   ├── category-taxonomy.md # 12 支出/6 收入二级分类速查与 10+ 口语翻译示例
│       │   ├── hermes-setup.md    # 目标机接入 Hermes Agent 与 GitHub 同步升级步骤
│       │   └── reply-templates.md # 标准化文字回执与多维统计模板
│       └── scripts/
│           └── install_hermes_skill.py  # 跨平台 Skill 安装脚本（软链/复制 + 打印 MCP YAML 配置）
├── tests/
│   ├── __init__.py                # 支持直接运行 python3 -m unittest discover -v
│   ├── test_ai_ledger.py          # 幂等写入与实际/预计隔离回归测试
│   ├── test_p0_full.py            # 规格书 P0 全量验收测试（含 v1 迁移、MCP、HTTP、快照）
│   ├── test_conversational_api.py # 纯文字对话接口、回执提示、跨月快照、批处理、WAL、CLI/MCP/Skill 测试
│   ├── test_web_on_demand.py      # 按需 Web UI 启停与闲置自动关闭测试
│   ├── test_code_review_fixes.py  # 安全性、并发与边界回归测试
│   └── test_smart_bookkeeping.py  # 智能记账分类、自学习规则、零门槛模式、多维统计与 v3 迁移测试
├── README.md                      # 项目快速上手入口
├── AGENTS.md                      # AI 助手操作规范与命令速查
├── PROJECT_GUIDE.md               # 本文件（架构、移植与维护总手册）
├── youyu-savings-spec.md          # v0.9 产品规格书与验收用例
└── .gitignore                     # 已忽略 .youyu/、*.sqlite3*、导出备份 JSON、report.html 等隐私文件
```

### 模块依赖关系

```text
CLI / 终端 (youyu.py) ──────┐                                 ┌──► youyu_classify.py (标准二级分类 & 自学习规则)
MCP 客户端 (youyu_mcp.py) ──┼──► youyu.py :: execute() ───────┼──► youyu_stats.py    (多周期统计 / 洞察 / 子预算)
本机网页   (youyu_web.py) ──┘          │                      ├──► youyu_store.py    (SQLite WAL Schema v3 + 视图)
                                       ├──► youyu_report.py (报表 / 试算 / 回执 / 防错提示)
                                       ├──► youyu_text.py   (纯函数中文文本渲染)
                                       └──► work/purchase-impact.html (实时页面 & 静态快照模板)
```

---

## 3. SQLite 数据模型（Schema v3）

- 默认数据库路径解析顺序：
  1. 显式传入 `--db <路径>`
  2. 环境变量 `YOUYU_DB`
  3. 仓库内默认路径 `.youyu/ledger.sqlite3`（已被 `.gitignore` 忽略）
- SQLite 标识头：`PRAGMA application_id = 0x59555955`（ASCII `"YUYU"`），`PRAGMA user_version = 3`。
- 兼容迁移：读取 v1/v2 账本时只读兼容不改表；首次以写模式打开时自动无损升级到 v3（`transactions` 追加 8 列、`category_rules` 规则表、分析索引与 3 个只读统计视图）。

### 五张核心表与三张只读统计视图

| 对象 | 作用 | 关键字段与约束 |
|---|---|---|
| `plan` | 当前生效的储蓄计划（单例） | `singleton=1`, `revision`（乐观锁版本号）, `document`（JSON，含可选 `plan_mode` 与 `category_budgets`） |
| `transactions` | 实际发生的收入与支出流水 | `id`（稳定主键）, `date`（YYYY-MM-DD）, `kind`（`income`/`expense`）, `amount_cents >= 0`, `category`, `subcategory`, `merchant`, `tags_json`, `payment_method`, `occurred_time`, `note`, `raw_input`, `linked_plan_item`, `category_source`, `needs_review` |
| `category_rules` | 用户自定义与纠错自学习分类规则 | `id`, `kind`, `match_type`（`merchant_exact`/`merchant_contains`/`keyword`/`regex`）, `pattern`, `category`, `subcategory`, `tags_json`, `linked_plan_item`, `priority`, `source`, `hit_count` |
| `balance_adjustments` | 可追溯的余额核对差额 | `id`（主键）, `date`, `delta_cents`（可正可负）, `target_balance_cents`, `note` |
| `plan_snapshots` | 按生效月份保留的历史计划快照 | `month`（YYYY-MM 主键）, `revision`, `document`（JSON） |
| `v_daily_expense_summary` / `v_monthly_category_stats` / `v_merchant_stats` | SQLite 只读统计视图 | 分别按自然日、按月×一/二级分类、按月×商户聚合笔数与总额（分） |

### 关键字段约定

- `plan` JSON 必填字段：`opening_date`、`opening_balance_cents`（允许负值）、`monthly_income_cents`（允许 `null` 表示未知/不固定）、`fixed_expenses`（每项含 `id`/`name`/`amount_cents`/`color`）、`minimum_savings_cents`、`goal_cents`（允许 `null`）。
- `plan` JSON 可选字段：`monthly_income_overrides`（`{"YYYY-MM": cents}`）、`goal_deadline_month`（`YYYY-MM` 或 `null`）、`daily_budget_cents`、`annual_return_percent`（`> -100` 且 `<= 10000`，或 `null`）、`one_off_events`（每项含 `id`/`month`/`kind`/`amount_cents`/`name`）、`opening_month_remaining`（月中建账首月手动确认余量）、`plan_mode`（`"full"` 或 `"bookkeeping_only"`，默认 `"full"`）、`category_budgets`（`{"餐饮": 150000, ...}` 分类月度支出子预算）。
- `transactions.linked_plan_item` 规范值：
  - `""`：普通日常收支（支出计入 `daily_spent_cents`，收入抵扣预计月薪）
  - `"fixed:<fixed_expense_id>"`：核销当月对应固定开支（不计入日常消费预算）
  - `"one_off:<one_off_event_id>"`：核销当月对应单次计划（支出不计入日常预算，收入不抵扣预计月薪）
  - `"income:salary"`：标记当月工资已到账（本月剩余预计收入清零）

---

## 4. 全部接口速查（24 个操作：22 个 MCP 工具 + describe / view）

其中 21 个账本操作同时暴露给 **MCP（`youyu_mcp.py`）** 和 **本机 Web（`youyu_web.py`）**，另有 MCP 专属按需生命周期工具 `web_ui`（对应 CLI `web start|status|stop`）；`describe` 与 `view` 仅通过 Python/CLI 调用（出于安全考虑，MCP 和 Web 不开放任意路径写文件）。

| 操作名（CLI 子命令用 `-`） | 读写 | MCP/Web | 用途与关键参数 |
|---|---|---|---|
| `smart_record` | 写入 | 是 | **智能记账核心入口**（单笔 `item` 或批量 `items` 1–50 笔），自动运行分类优先级链、支持零门槛 `bookkeeping_only` 自动建库，默认返回 `compact` 回执与分类月累计/子预算进度 |
| `classify_preview` | 只读 | 是 | 预览后端自动分类、规则命中、置信度与待付固定账单建议（绝不写库/不建库） |
| `stats` | 只读 | 是 | 多维消费统计（`today`/`week`/`last_week`/`month`/`last_month`/`last_7d`/`last_30d`/`year`/`custom`、公平环比、二级分类、Top 商户、标签、支付方式、日/周/月趋势、大额/高频小额洞察、分类子预算预警与 `summary_text`） |
| `categories` | 只读 | 是 | 返回 12 支出 + 6 收入标准二级分类词典、历史已用分类、自学习规则与当前分类子预算（不建库） |
| `manage_rules` | 写入 | 是 | `list`/`upsert`/`delete` 分类规则；`upsert` 支持可选 `apply_to_existing: true` 历史匹配流水重分类 |
| `describe` | 只读 | 仅 CLI/API | 输出完整 API 版本、单位说明与 JSON Schema |
| `status` | 只读 | 是 | 一键总览（余额或记账模式、今日/本月收支、日均预算、分类子预算告警、待付账单、目标进度、`needs_review_count`、`summary_text`）；未建账时不建库 |
| `plan` | 只读 | 是 | 读取当前计划文档与 `revision` |
| `set_plan` | 写入 | 是 | 初始化（`expected_revision: 0`）或整体替换计划；支持 `effective_month`、`receipt_mode`、`as_of` |
| `patch_plan` | 写入 | 是 | 局部更新计划（含 `set_category_budgets` 分类子预算与从 `bookkeeping_only` 自动升格 `full`），需 `expected_revision >= 1` |
| `record` | 写入 | 是 | 记一笔结构化实际收支（支持 v3 扩展字段与可选 `auto_init`），同 ID 同内容幂等 |
| `record_batch` | 写入 | 是 | 原子批量记账（1–100 笔），任一笔校验失败全部回滚，默认返回 `compact` 汇总回执 |
| `correct` | 写入 | 是 | 按 `expected_original` 乐观锁更正流水，支持可选 `learn_rule` 同一事务沉淀自学习规则 |
| `delete` | 写入 | 是 | 按 `expected_original` 乐观锁删除流水 |
| `reconcile` | 写入 | 是 | 核对真实余额并记录可追溯差额（不计入收支），同 ID 同内容幂等 |
| `delete_adjustment` | 写入 | 是 | 按 `expected_original` 乐观锁撤销误录的余额核对记录 |
| `entries` | 只读 | 是 | 按 `start`/`end`/`kind`/`category`/`subcategory`/`merchant`/`tag`/`payment_method`/`needs_review`/`min_amount_cents`/`max_amount_cents`/`keyword`/`limit`/`order` 检索流水 |
| `adjustments` | 只读 | 是 | 按可选 `start`/`end` 查询余额核对记录 |
| `report` | 只读 | 是 | 月度实际收支、一/二级分类占比、日常与分类子预算、待付账单、环比及支持流水 ID；支持 `include_text: true` |
| `simulate` | 只读 | 是 | 基于截止日账面余额，模拟未来 1–120 个完整月「不买 / 只买一次 / 每月重复」、目标截止倒推、最少储蓄可行性与独立收益情景；支持 `include_text: true` |
| `export_backup` | 只读 | 是 | 导出完整 `youyu-ledger-backup` JSON（Schema v3 含 `category_rules`） |
| `import_backup` | 写入 | 是 | 校验并原子恢复 v1/v2/v3 整份备份；覆盖已有账本需显式传 `replace: true` |
| `view` | 只读 | 仅 CLI/API | 生成独立离线 HTML 交互报告快照（含该月实际报告，网页试算不回写数据库） |
| `web_ui` | 生命周期 | MCP / CLI (`web`) | 按需启停本机 Web UI（默认闲置 900 秒自动关闭，不影响后台 SQLite） |

### 网页单文件（`work/purchase-impact.html`）的三种运行模式

1. **实时账本模式**：通过 `python3 youyu.py serve` 启动（默认 `http://127.0.0.1:8765/`），后端注入 `#youyu-live-config`，页面所有操作经 `/api/state` 与 `/api/action` 实时读写 SQLite，并支持点击顶部「刷新本机账本」拉取 Hermes/CLI 的并发修改。
2. **静态快照模式**：通过 `python3 youyu.py view --output report.html` 生成，后端注入 `#youyu-ai-view`，默认打开「储蓄走势」，展示截止日实际月报且所有网页调整仅做当次试算。
3. **纯浏览器离线模式**：直接双击打开 `work/purchase-impact.html`，无需 Python，数据存入当前浏览器 `localStorage`，支持导出建账 JSON / 导出与导入完整备份 JSON / 恢复虚构示例 / 清空数据。

---

## 5. 双机协作：本机开发升级 & 另一台电脑运行维护（SOP）

本项目明确采用 **「开发机改代码 → GitHub 同步 → 运行机只拉取不改代码、真实数据放仓库外」** 的分离架构：

- **本机（开发机）**：负责功能迭代、Bug 修复、自动化测试与 `git push`；不存放真实个人账本（所有测试均在临时目录创建隔离库）。
- **另一台电脑（运行机）**：负责日常记账、运行 Hermes Agent（MCP + Skill）与按需打开 `youyu.py serve`；真实 SQLite 账本通过 `YOUYU_DB` 放在仓库目录之外，代码升级永不触碰用户账本。

### 5.1 环境要求

- **Python 3.9+**（推荐 3.10+，仅用标准库，无需 `pip install` 任何包）
- 现代桌面或手机浏览器（Chrome / Safari / Edge / Firefox，支持 `light-dark()` 与原生 `<dialog>`）
- 若需前端 JS 语法自检，可选安装 Node.js

### 5.2 首次建仓与部署到运行机

1. **在开发机初始化 Git 并推送到 GitHub**（`.gitignore` 已屏蔽 `.youyu/`、`*.sqlite3*` 与导出的备份 JSON，不会泄漏任何个人财务数据）：
   ```sh
   cd /path/to/Kanade_Bank
   git init
   git add .
   git status   # 确认没有 .sqlite3 或个人备份 JSON 被加入
   git commit -m "Initial Youyu ledger commit"
   git remote add origin <你的私有或公开 GitHub 仓库地址>
   git push -u origin main
   ```
2. **在运行机克隆代码并跑自检**：
   ```sh
   git clone <你的仓库地址> Kanade_Bank
   cd Kanade_Bank
   python3 -m unittest discover -v
   ```
   看到 `Ran 51 tests ... OK` 即说明运行机环境就绪。
3. **在运行机接入 Hermes Agent（并将真实账本存放在仓库外）**：
   ```sh
   python3 skills/youyu-ledger/scripts/install_hermes_skill.py --db "$HOME/Documents/youyu/ledger.sqlite3"
   ```
   - macOS / Linux 默认 `--mode symlink`：将 `~/.hermes/skills/youyu-ledger` 软链到仓库内 `skills/youyu-ledger/`，**以后运行机每次 `git pull` 时，后端代码与 Skill 规则自动同步生效，无需重新安装**。
   - Windows 默认 `--mode copy`：以后 `git pull` 后重新执行加 `--force` 即可同步 Skill。
   - 将终端打印的 `mcp_servers.youyu` YAML 片段粘贴到运行机的 `~/.hermes/config.yaml`，重启/重载 Hermes Agent 后发送“看看我的有余账本状态”完成验证。

> 若不使用 GitHub，也支持直接用 U 盘/压缩包将整个 `Kanade_Bank` 目录拷贝到运行机（仓库内零硬编码绝对路径）。

### 5.3 若已有历史账本需要迁到运行机（可选）

如果开发机或其他机器上已经有真实账本数据，推荐用标准 JSON 备份迁移（跨平台、跨 SQLite 版本最稳妥）：

1. 在旧机器导出完整备份：
   ```sh
   python3 youyu.py export-backup > youyu-backup-migration.json
   ```
2. 将该文件私下传到运行机（切勿提交到 GitHub），并在运行机导入到外部 `YOUYU_DB` 路径：
   ```sh
   export YOUYU_DB="$HOME/Documents/youyu/ledger.sqlite3"
   python3 youyu.py import-backup --input youyu-backup-migration.json
   python3 youyu.py --format text status --detail detailed
   ```

### 5.4 日常开发与无损升级流程（开发机 → 运行机）

1. **在开发机迭代与发布**：
   ```sh
   # 修改代码并补充测试后，运行全量自检
   python3 -m unittest discover -v
   git add -A
   git status   # 再次确认仅包含代码、文档与测试
   git commit -m "feat/fix: 说明本次改动"
   git push origin main
   ```
2. **在运行机安全升级（不丢失任何账本数据）**：
   ```sh
   cd /path/to/Kanade_Bank

   # 若本次升级涉及数据库结构变更（SCHEMA_VERSION 升级），建议先备份一份 JSON：
   # YOUYU_DB="$HOME/Documents/youyu/ledger.sqlite3" python3 youyu.py export-backup > "$HOME/Documents/youyu/backup-before-upgrade.json"

   git pull --ff-only
   python3 -m unittest discover -v
   ```
   - 若运行机是 `--mode symlink` 安装的 Hermes Skill，无需重装；若曾用 `--mode copy`，补跑：
     ```sh
     python3 skills/youyu-ledger/scripts/install_hermes_skill.py --mode copy --force
     ```
   - 如正在运行 `youyu.py serve` 或 Hermes MCP 长连接，重启对应进程使新版本 Python 代码生效。
   - 数据库结构升级由 `youyu_store.py` 在首次写操作时自动迁移（只读兼容旧版）；若极少数情况需要回滚代码，可 `git checkout <旧提交>` 并用升级前导出的备份 JSON 恢复。

---

## 6. 核心计算口径与架构不变量（后续维护必读）

修改任何后端或前端逻辑时，请务必守住以下不变量（均有自动化测试覆盖）：

1. **历史月度计划快照解析（`_resolve_month_snapshot`）**：
   - 首次建账按 `opening_date[:7]` 存初始快照；后续改计划若传 `effective_month`，只从该月起生效。
   - 回查某月 `M` 时，若 `M < max(snapshots)`，取所有 `snap_month <= M` 中最晚的一份快照（保证“中间未改计划的月份”不会错用未来新计划）。
2. **待付账单与预计月末余额（`_month_budget_and_bills`）**：
   - `kind == "income"` 且关联 `one_off:<id>`：核销对应单次收入，**不**计入 `regular_income_recorded_cents`，不抵扣当月预计月薪。
   - `kind == "income"` 且关联 `income:salary`：直接将 `remaining_planned_income_cents` 置 `0`。
   - `kind == "expense"` 且关联 `fixed:<id>` 或 `one_off:<id>`：核销对应计划项，**不**计入日常消费 `daily_spent_cents`。
   - `projected_month_end_fixed_only = closing_balance + remaining_income - pending_fixed + pending_one_off_net`。
   - `projected_month_end_with_daily_budget = projected_month_end_fixed_only - max(0, daily_remaining)`。
3. **买前试算与收益情景（`simulate`）**：
   - 永远从截止日账面余额（`opening_balance + tx_net + adj_net`）出发，模拟**下一个完整自然月起**的 1–120 个月，忽略当月剩余未记收支。
   - 月收益率公式：`(1 + r/100)^(1/12) - 1`；模拟收益 = `_round_half_away(max(上月情景余额, 0) * 月收益率)`；**负余额不计利息**，收益率必须 `> -100%`。
   - 首次达标月以零收益基线为主，向上最远查 120 个月；若达标后因单次支出回落，保留首次达标月并额外记录 `fell_below_goal_month`。
   - 截止月倒推每月额外需攒：`ceil(max(0, goal - deadline_baseline_bal) / remaining_months)`（向上取整到分）；截止月在当月或之前（`remaining_months <= 0`）不除以 0。
   - `first_deficit_month` 与 `min_balance_cents` 均统一限定在 `horizon_months` 内，不随是否设置 `goal_cents` 波动。
4. **前后端一致性**：
   - `work/purchase-impact.html` 与 `youyu_report.py` 共享相同计算口径，包括支持 `monthly_income_cents: null`、逐月收入覆盖、单次计划款项、月中首月余量及备份校验。
   - 在 Live 模式下前端保留 `bookkeeping_only` 账本模式（切换预测月数 `horizon` 不误触发 `set_plan`），自动分类弹窗仅提示而不静默改写固定账单核销选项。
5. **智能分类、多维统计与本机安全不变量**：
   - 垂直子品牌（如 `美团单车`、`京东外卖`、`京东PLUS`）优先于通用平台默认类；纯 ASCII 内置词使用词边界匹配；自定义正则拒绝嵌套量词与回溯引用（防 ReDoS）；跨一级分类命中/重分类且规则未设二级分类时清空原不匹配子类。
   - `stats` 按解析后的查询起始月读取历史计划快照，仅在对比窗口完整可观测（`opening_date <= comparison_start`）时输出公平环比，`kind="income"` 不混入支出子预算与支出洞察，趋势跨度与 $O(1)$ 工作日计算防止超大自定义区间耗尽资源。
   - 本机 HTTP 服务对畸形 `Host`/`Origin` fail-closed 返回 403，统一附带 `X-Frame-Options: DENY` 与 `Content-Security-Policy: frame-ancestors 'none'`，并在启动异常路径确保释放已绑定 socket。

---

## 7. 日常维护与扩展指南

### 7.1 修改代码后的标准验证命令

每次改动后执行以下命令即可完成全链路验证：

```sh
# 1. 运行全部 Python 单元测试（51 项）
python3 -m unittest discover -v

# 2. 检查前端 JS 语法与 DOM data-* 绑定（需本机有 node）
python3 - <<'PY'
import re, shutil, subprocess, tempfile
from pathlib import Path
html = Path("work/purchase-impact.html").read_text(encoding="utf-8")
s0, s1 = html.index("<script>") + 8, html.rindex("</script>")
markup, script = html[:s0], html[s0:s1]
fields = sorted(set(re.findall(r'field\("([^"]+)"\)', script)))
assert not [f for f in fields if f'data-{f}' not in markup and f'data-flow-{f}' not in markup and f'data-bridge-{f}' not in markup and f'data-decision-{f}' not in markup]
assert not [a for a in sorted(set(re.findall(r'\ball\("([^"]+)"\)', script))) if f'data-{a}' not in markup]
if shutil.which("node"):
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8") as tf:
        tf.write(script); tf.flush()
        subprocess.run(["node", "--check", tf.name], check=True)
print("Frontend DOM & JS syntax OK")
PY

# 3. 演练 Hermes 安装脚本（零写入）
python3 skills/youyu-ledger/scripts/install_hermes_skill.py --dry-run
```

### 7.2 新增一个账本操作的标准改动清单

如果你将来需要新增工具（例如 P1 的多目标或 CSV 导出），按以下顺序同步改动可确保不遗漏：

1. `youyu_store.py`：新增校验与原子事务读写函数（若改表结构，递增 `SCHEMA_VERSION` 并补充迁移函数）。
2. `youyu_report.py` / `youyu_text.py`：若涉及计算或纯文字展示，补充纯函数计算与中文渲染器。
3. `youyu.py`：在 `OPERATIONS` 中补充 JSON Schema，在 `execute()` 与 `cli()` 中接入。
4. `youyu_mcp.py`：将工具名加入 `TOOLS`，核对 `destructiveHint` / `idempotentHint` 及 `instructions`。
5. `youyu_web.py` & `work/purchase-impact.html`：若网页需调用，加入 `ALLOWED_ACTIONS` 并更新前端交互。
6. `AGENTS.md`、`README.md`、`skills/youyu-ledger/SKILL.md`：同步工具数量、用途与使用规则。
7. `tests/`：补充回归与边界测试。

### 7.3 常见问题排查

| 现象 | 原因与解决方法 |
|---|---|
| 网页端修改计划报 `plan revision conflict` | Hermes/CLI 刚刚改过计划，网页缓存版本号过期。点击顶部「刷新本机账本」按钮重新加载即可。 |
| `youyu.py serve` 启动报端口被占用 | 改用其他端口：`python3 youyu.py serve --port 8766`。 |
| CLI `--format text` 提示未知参数 | `--format text` 和 `--db <路径>` 必须放在**子命令之前**，例如 `python3 youyu.py --format text status`。 |
| 浏览器提示“已禁用本地存储” | 纯静态模式在无痕/受限浏览器下无法写 `localStorage`，改用 `python3 youyu.py serve` 连接 SQLite，或每次手动导出完整备份 JSON。 |
| 多终端同时访问提示 `database is locked` | 默认已启用 WAL + 10 秒 `busy_timeout`；若仍锁库，检查账本是否放在不支持文件锁的网络挂载盘（如部分 NFS/SMB），建议将 `YOUYU_DB` 放到本机磁盘。 |
| 导出快照到 U 盘（FAT32/exFAT） | `write_view` 已内置 `os.link` 失败时的 `O_CREAT \| O_EXCL` 回退，不会覆盖已有同名 HTML 文件；若目标文件已存在请换一个新文件名。 |

---

## 8. 当前完成度与后续规划（P1）

- **已完成（P0 + 智能记账与多维统计 + 按需 Web UI）**：
  - 全部 6 个网页视图 + 「账单与预算」分类占比条形图、分类月度子预算管理、多条件筛选与弹窗智能分类；
  - 本机 SQLite WAL 实时同步、离线 HTML 快照、完整备份导入导出、v1/v2→v3 无损迁移、只读统计视图；
  - CLI（JSON/Text 双模式）、MCP 22 工具、标准二级分类与自学习规则引擎、零门槛 `bookkeeping_only` 模式、按需 Web UI 闲置自动关闭、便携式 Hermes Agent Skill v2.0 与自动化安装脚本；
  - 51 项单元测试全覆盖（含分类边界、ReDoS 保护、历史快照统计、Web 安全头与异常清理等回归测试）。
- **后续可选演进（规格书 P1）**：
  - 多储蓄目标管理或可保存的多套对比情景；
  - 分阶段收支计划与独立计息资金池；
  - 流水 CSV 导出 / 账单导入解析。
