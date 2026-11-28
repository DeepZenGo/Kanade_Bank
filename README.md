<div align="center">

# 有余 · Kanade Bank

**纯本机 · 零第三方依赖 · AI 原生个人储蓄规划与买前试算账本**

*不用打开网页也能在聊天里精确掌控存款、预算与攒钱目标；需要图表时，一条命令打开实时同步的本地网页。*

<p>
  <strong>简体中文</strong> ·
  <a href="README.en.md">English</a> ·
  <a href="README.ja.md">日本語</a>
</p>

<p>
  <a href="https://github.com/DeepZenGo/Kanade_Bank/actions/workflows/test.yml"><img src="https://github.com/DeepZenGo/Kanade_Bank/actions/workflows/test.yml/badge.svg" alt="Tests"></a>
  <img src="https://img.shields.io/badge/Python-3.9%2B-3776AB?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/Dependencies-Zero-087c65" alt="Zero Dependencies">
  <img src="https://img.shields.io/badge/Storage-SQLite%20WAL-003B57?logo=sqlite&logoColor=white" alt="SQLite WAL">
  <img src="https://img.shields.io/badge/MCP-22%20Tools-7c5cbf" alt="MCP 22 Tools">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-blue.svg" alt="MIT License"></a>
</p>

<p>
  <a href="#快速开始">快速开始</a> •
  <a href="#核心特性">核心特性</a> •
  <a href="#纯文字回执与试算效果">效果预览</a> •
  <a href="#系统架构">系统架构</a> •
  <a href="#hermes-agent--mcp-接入">Hermes / MCP</a> •
  <a href="PROJECT_GUIDE.md">移植与维护手册</a>
</p>

</div>

---

## 为什么做「有余」？

大多数记账软件只回答“过去花了多少钱”，而理财表格又过于繁琐。**有余（Youyu）** 把 **真实账面余额 + 固定开支与日常预算 + 买前影响试算 + 目标倒推 + AI 自然语言记账** 放进同一份本机 SQLite 账本里：

- **花钱前一眼看清后果**：输入商品价格与月频次，同时比较「不买」「只买这次」「每月重复买」一年少攒多少钱、12 个月后剩多少、攒钱目标会推迟几个月。
- **聊天里零 UI 智能记账与多维统计**：通过内置 **MCP 服务端（22 个工具）** 与 **Hermes Agent Skill**，说一句“瑞幸生椰拿铁 15 微信付的”“看看本周消费统计”“以后瑞幸算娱乐”，AI 按标准协议提取金额、二级分类、商户、标签与支付方式，后端按「用户自学习规则 > 内置词库 > AI 建议归一化」自动归类写入 SQLite（支持零门槛直接开记），实时返回精确到“分”的回执、分类月子预算进度与多维统计报表——**绝不让 AI 心算账目**。
- **100% 本地隐私与零依赖**：仅需 Python 3 标准库，无任何 `pip` 依赖、不连云端、不绑定银行卡；支持单文件离线 HTML、静态快照报告与本机 `127.0.0.1` 实时网页三种用法。

---

## 三种运行模式对比

| 模式 | 启动方式 | 数据存储 | 适用场景 |
|---|---|---|---|
| **AI 托管 / 终端纯文字** | `youyu_mcp.py`（MCP）或 `youyu.py --format text` | 本机 SQLite（WAL） | Hermes Agent 聊天记账、查预算、买前文字试算、日常复盘 |
| **本机实时网页账本（按需省资源）** | `youyu.py web start` / MCP `web_ui` / `youyu.py serve` | 与 AI 共享同一 SQLite | 平时关闭零占用，收到命令后按需启动并绘制 6 大交互视图，支持闲置自动关闭或一键关闭 |
| **纯静态单文件 / 快照** | 双击 [work/purchase-impact.html](work/purchase-impact.html) 或 `youyu.py view` | 浏览器 `localStorage` / 只读快照 | 无 Python 环境离线试算、手机浏览、归档月度交互报告 |

---

## 核心特性

- **整数“分”精确记账与严格隔离**：全链路以人民币整数分计算与存储；预计工资、固定账单、单次计划、买前试算永不自动混入实际流水；银行卡余额核对（`reconcile`）单独记入可追溯差额表，不污染月度收支统计，误录支持 `delete_adjustment` 撤销。
- **6 大响应式交互视图（桌面 + 手机 Safari）**：
  1. **试买影响**：输入单价与每月 1–4 笔（支持不同价格），直观对比净结余、少攒斜纹条、储蓄率与资金流向。
  2. **年度对照**：同零点刻度横条并列比较「不买」「只买这次」「每月都买」一年少攒金额、期末余额与首次达标月。
  3. **储蓄走势**：1–120 个月零收益基线曲线、可选叠加日常预算、目标截止月倒推（向上取整到分，防除零）与独立假设年化收益情景（支持负收益，负余额不计债息）。
  4. **固定开支与计划扩展**：固定开支逐项扣减瀑布图 + 单次计划款项（奖金/搬家费）+ 逐月收入覆盖（`monthly_income_overrides`）+ 月中建账首月余量（`opening_month_remaining`）。
  5. **最少储蓄**：多档「每月至少存入」可行性对照与 12 个月保底新增。
  6. **账单与预算**：日常共享预算、待付固定账单/单次计划一键核销、历史月度计划快照回查、月度环比与完整备份导入导出。
- **智能记账、自动分类与多维统计（Schema v3）**：统一 12 支出 + 6 收入标准二级分类体系、同义词归一化与 120+ 内置中文商户/场景词库；支持商户、标签、支付方式、原始口述与待复核标记；纠错分类时一步沉淀自学习规则（`category_rules`）；支持零门槛 `bookkeeping_only` 直接开记；提供多周期统计引擎（今日/本周/上周/本月/上月/近 7/30 天/本年/自定义区间、公平环比、Top 商户、标签、日/周/月趋势、大额 Top N、高频小额洞察）与分类月度子预算超支预警，并在 SQLite 内建只读统计视图。
- **生产级数据安全机制**：SQLite WAL 并发模式、`expected_revision` 乐观锁、`expected_original` 改删防冲突、稳定流水 ID 幂等重试、只读操作不建库、坏备份预校验防残留空库、v1/v2 → v3 无损自动迁移、自定义正则 ReDoS 安全拦截与本机 Web 会话令牌 / 防点击劫持（`X-Frame-Options: DENY` + `CSP frame-ancestors 'none'`）保护。

---

## 纯文字回执与试算效果

### 1. 智能记账写后回执（`smart_record`，默认 `receipt_mode="compact"`）

```text
已智能记账：支出 ¥15.00 · 餐饮/咖啡饮品 · 瑞幸咖啡 #拼单（微信）（生椰拿铁（满18减3）） [自动分类] [2026-11-28]（ID: chat-20261128-02）
· 2026-11 餐饮累计：¥428.00（12 笔｜预算 ¥1,500.00，已用 28.5%，剩 ¥1,072.00）
· 今日支出：¥43.00（2 笔）｜本月支出：¥1,858.00
· 日常预算：剩余 ¥1,142.00 / ¥3,000.00（剩余 3 天，日均可用 ¥380.66）
· 当前余额：¥42,312.00｜目标：████░░░░ 42.3%（还差 ¥57,688.00）
· 待付固定账单 1 项（共 ¥3,200.00）
```

> 自动附带后端智能防错提示：同日同金额同分类/同商户**疑似重复提醒**、**分类月度子预算超支/达 80% 预警**、低置信度**待复核提示**、未关联的**待付固定账单/单次计划核销建议**与跨月补记上下文。支持零门槛直接开记（`bookkeeping_only` 模式），以及一句纠错同步记住商户分类规则（`correct(..., learn_rule=...)`）。

### 2. 买前试算文字走势表（`simulate` + `include_text=true`）

```text
【买前试算 · 12 个月】（截止 2026-11-28，起始余额 ¥12,000.00）
· 试算假设：单次 ¥200.00 / 每月重复 ¥200.00｜基线扣除：仅固定开支

| 方案 | 期末余额 | 少攒金额 | 目标达成 | 最低余额 |
|---|---:|---:|---|---:|
| 不买（基线） | ¥48,000.00 | ¥0.00 | 第 6 月（2027-05） | ¥12,000.00 |
| 买一次 | ¥47,800.00 | ¥200.00 | 第 6 月（2027-05） | ¥12,000.00 |
| 每月重复 | ¥45,600.00 | ¥2,400.00 | 第 7 月（2027-06）（延期 1 月） | ¥12,000.00 |
```

---

## 系统架构

```mermaid
flowchart LR
    CLI["终端 CLI<br/>youyu.py --format text|json"] --> CORE["统一入口 & JSON Schema<br/>youyu.py :: execute()"]
    MCP["MCP stdio 服务端<br/>youyu_mcp.py (22 Tools)"] --> CORE
    HERMES["Hermes Agent<br/>skills/youyu-ledger/SKILL.md v2"] -.-> MCP
    WEB["本机实时 Web 服务<br/>youyu_web.py (127.0.0.1)"] --> CORE
    UI["单文件响应式前端<br/>work/purchase-impact.html"] <--> WEB

    CORE --> CLS["自动分类 & 规则引擎<br/>youyu_classify.py"]
    CORE --> STATS["多维统计 & 子预算<br/>youyu_stats.py"]
    CORE --> STORE["SQLite WAL 存储层<br/>youyu_store.py (Schema v3)"]
    CORE --> REPORT["计算引擎 & 防错提示<br/>youyu_report.py"]
    CORE --> TEXT["纯函数中文渲染器<br/>youyu_text.py"]
    STORE --> DB[("SQLite 账本<br/>$YOUYU_DB 或 .youyu/ledger.sqlite3<br/>含统计视图 v_*")]
```

---

## 快速开始

### 环境要求

- **Python 3.9+**（零第三方依赖，无需 `pip install`）

```sh
git clone https://github.com/DeepZenGo/Kanade_Bank.git
cd Kanade_Bank
python3 -m unittest discover -v
```

### 方式 1：按需启停本机实时网页账本（省资源模式，与 AI / CLI 实时同步）

平时无需常驻 Web 服务，SQLite 账本与 MCP/CLI 在后台独立运行；需要看图表时再按需启动，看完可手动关闭或闲置自动关闭：

```sh
# 按需在后台启动 Web UI（默认闲置 900 秒自动关闭省资源，--open 自动打开浏览器）
python3 youyu.py --format text web start --port 8765 --idle-timeout 900 --open

# 查看状态 / 随时手动关闭 Web UI（不影响后台 SQLite 账本）
python3 youyu.py --format text web status
python3 youyu.py --format text web stop

# 如需在前台直接运行，也支持：
python3 youyu.py serve --port 8765 --idle-timeout 900
```

> 在 MCP / Hermes Agent 中同样支持 `YOUYU_WEB_UI=on-demand|disabled|eager`（或 `youyu_mcp.py --web-ui on-demand`）策略：默认 `on-demand` 平时不启动网页，聊天里说“打开网页看图表”才会触发 `web_ui(action="start")`，说“关闭网页”或闲置超时后自动释放资源。

### 方式 2：零依赖纯静态体验

直接用浏览器打开 [work/purchase-impact.html](work/purchase-impact.html)，离线体验全部 6 个视图，支持导出建账 JSON 和完整备份导入/恢复。

### 方式 3：纯文字 CLI（支持 `$YOUYU_DB` 指定仓库外账本）

```sh
export YOUYU_DB="$HOME/Documents/youyu/ledger.sqlite3"

python3 youyu.py --format text smart-record --amount-cents 1500 --merchant "瑞幸咖啡" --purpose "生椰拿铁" --payment-method "微信" --tags "拼单"
python3 youyu.py --format text stats --period month
python3 youyu.py --format text categories
python3 youyu.py --format text status --detail detailed
python3 youyu.py --format text report --month 2026-11 --as-of 2026-11-28
python3 youyu.py --format text simulate --price-cents 20000 --horizon-months 12 --annual-return-percent 3.5
python3 youyu.py --format text entries --order desc --limit 10
python3 youyu.py view --month 2026-11 --as-of 2026-11-28 --output report.html
```

---

## Hermes Agent / MCP 接入

运行仓库自带的跨平台安装脚本（不改写现有 `config.yaml`，自动安装 Skill 并生成可直接粘贴的 MCP 配置片段）：

```sh
python3 skills/youyu-ledger/scripts/install_hermes_skill.py --db "$HOME/Documents/youyu/ledger.sqlite3"
```

- macOS / Linux 默认 `--mode symlink`：后续 `git pull` 自动同步代码与 Skill 规则；
- Windows 默认 `--mode copy`：升级后加 `--force` 重新同步即可；
- 完整双机协作（开发机推送 + 运行机无损升级）与配置说明见 [PROJECT_GUIDE.md](PROJECT_GUIDE.md) 和 [skills/youyu-ledger/references/hermes-setup.md](skills/youyu-ledger/references/hermes-setup.md)。

---

<details>
<summary><strong>展开查看全部 24 个操作（21 个账本 MCP/Web 工具 + web_ui + describe / view）</strong></summary>

| 操作 | 类型 | MCP / Web | 说明 |
|---|---|---|---|
| `smart_record` | 写入 | 是 | **智能记账首选**（单笔 `item` / 批量 `items` 1–50 笔），自动二级分类、归一化、零门槛建库与分类预算回执 |
| `classify_preview` | 只读 | 是 | 试分类与待付固定账单匹配预览（不写库） |
| `stats` | 只读 | 是 | 多维消费统计（今日/本周/本月/上月/近 7/30 天/本年/自定义区间、公平环比、二级分类、Top 商户、标签、走势、洞察、子预算） |
| `categories` | 只读 | 是 | 查询 12 支出 + 6 收入标准二级分类词典、已用分类、自学习规则与分类子预算（不建库） |
| `manage_rules` | 写入 | 是 | 增删查自定义/自学习分类规则，支持可选 `apply_to_existing: true` 历史匹配流水重分类 |
| `status` | 只读 | 是 | 一键总览（余额/记账模式、今日/本月支出、日均预算、分类子预算告警、待付账单、目标进度与中文卡片） |
| `plan` | 只读 | 是 | 读取当前计划文档与乐观锁版本 `revision` |
| `set_plan` | 写入 | 是 | 初始化（`expected_revision: 0`）或整体替换计划，支持 `effective_month` 快照 |
| `patch_plan` | 写入 | 是 | 局部更新计划（标量字段、固定开支/单次款项、逐月收入覆盖、`set_category_budgets` 分类子预算，自动从记账模式升格） |
| `record` | 写入 | 是 | 记单笔结构化实际收支（支持二级分类/商户/标签/支付方式/待复核），支持幂等重试与 `receipt_mode` |
| `record_batch` | 写入 | 是 | 原子批量记账（1–100 笔），全成或全回滚，返回单一汇总回执 |
| `correct` | 写入 | 是 | 按 `expected_original` 更正流水，可选附带 `learn_rule` 同步原子沉淀自学习分类规则 |
| `delete` | 写入 | 是 | 按 `expected_original` 删除流水 |
| `reconcile` | 写入 | 是 | 核对真实银行卡余额，记录可追溯差额（不计入收支） |
| `delete_adjustment` | 写入 | 是 | 按 `expected_original` 撤销误录的余额核对记录 |
| `entries` | 只读 | 是 | 按日期、方向、一级/二级分类、商户、标签、支付方式、待复核、金额区间与关键词检索流水 |
| `adjustments` | 只读 | 是 | 查询余额核对调整记录 |
| `report` | 只读 | 是 | 月度实际收支、二级分类占比、日常与分类子预算、待付账单、环比与中文月报 |
| `simulate` | 只读 | 是 | 1–120 个月三方案对比、目标截止倒推、最少储蓄可行性与独立年化收益情景 |
| `export_backup` | 只读 | 是 | 导出完整 `youyu-ledger-backup` JSON（Schema v3 含 `category_rules` 与 `category_budgets`） |
| `import_backup` | 写入 | 是 | 预校验并原子恢复 v1/v2/v3 备份（覆盖需显式传 `replace: true`） |
| `describe` | 只读 | CLI/API | 输出完整 JSON Schema 与参数规范 |
| `view` | 只读 | CLI/API | 导出独立离线交互式 HTML 月度快照报告 |
| `web_ui` | 生命周期 | MCP / CLI (`web`) | 按需启停本地 Web UI（`start` / `status` / `stop`），支持闲置自动关闭，不影响后台 SQLite 账本 |

</details>

---

## 文档与项目结构

- [PROJECT_GUIDE.md](PROJECT_GUIDE.md)：**完整项目架构、双机移植与维护开发手册**
- [AGENTS.md](AGENTS.md)：AI 助手操作入口与参数规范
- [youyu-savings-spec.md](youyu-savings-spec.md)：v0.9 产品规格书与验收用例
- [skills/youyu-ledger/](skills/youyu-ledger/SKILL.md)：Hermes Agent Skill v2.0、二级分类翻译手册、标准回复模板与安装脚本
- [youyu_classify.py](youyu_classify.py) · [youyu_stats.py](youyu_stats.py) · [youyu_store.py](youyu_store.py) · [youyu_report.py](youyu_report.py) · [youyu_text.py](youyu_text.py) · [youyu.py](youyu.py) · [youyu_mcp.py](youyu_mcp.py) · [youyu_web.py](youyu_web.py) · [work/purchase-impact.html](work/purchase-impact.html)
- [tests/](tests/test_smart_bookkeeping.py)：51 项自动化单元测试与规格验收测试

## 演进路线

- [x] **P0 全量能力**：6 大前端视图、SQLite WAL 账本、v1/v2→v3 无损迁移、跨月计划快照、余额核对与撤销、完整备份恢复
- [x] **智能记账、自动分类与多维统计**：22 个 MCP 工具、标准二级分类与自学习规则引擎、零门槛 `bookkeeping_only` 模式、多周期统计与分类月度子预算、按需 Web UI 分类看板与筛选、Hermes Skill v2.0
- [ ] **P1 规划方向**：多储蓄目标与多情景保存、分阶段收支、独立计息资金池、CSV 导出

## License

[MIT](LICENSE) © 2026 DeepZenGo
