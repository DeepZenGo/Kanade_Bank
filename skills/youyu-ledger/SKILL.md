---
name: youyu-ledger
description: Smart bookkeeping & text-first personal ledger backed by local Youyu SQLite (MCP or CLI): translates natural-language expenses into standardized 2-level categories, merchants, tags, and payment methods with self-learning rules, zero-friction bookkeeping, multi-dimensional statistics, category sub-budgets, and purchase-impact simulation.
triggers:
  - "记账"
  - "记一笔"
  - "花了"
  - "买了"
  - "买了个"
  - "吃了"
  - "打车"
  - "外卖"
  - "咖啡"
  - "消费"
  - "收入"
  - "工资到账"
  - "核销账单"
  - "查账"
  - "账本状态"
  - "预算还剩"
  - "分类预算"
  - "统计"
  - "消费分析"
  - "花了多少"
  - "本周支出"
  - "月报"
  - "待复核"
  - "以后算"
  - "分类规则"
  - "买前试算"
  - "如果买"
  - "对账"
  - "撤回上一笔"
  - "改一下计划"
  - "打开网页"
  - "启动网页"
  - "关闭网页"
  - "看图表"
metadata:
  author: youyu
  version: "2.0.0"
  compatibility: "hermes-agent, mcp-stdio, cli"
---

# 有余 · 智能记账与纯文字 AI 账本标准化工作流

本 Skill 将用户的日常口语消费翻译为标准化记账数据，交由本地 SQLite 账本后端完成**确定性自动分类、纠错自学习、多维统计、分类子预算预警与买前储蓄试算**——与按需本地网页实时共享同一份数据库，**无需打开任何 UI 即可全链路掌控账本**。

## 一、工具入口与六条硬性铁律

- **优先使用已配置的 MCP 工具（22 个）**：
  - 智能记账与分类：`smart_record`、`classify_preview`、`categories`、`manage_rules`
  - 多维统计与查询：`stats`、`status`、`report`、`entries`、`adjustments`、`plan`
  - 精准写入与修正：`record`、`record_batch`、`correct`、`delete`、`reconcile`、`delete_adjustment`
  - 储蓄规划与试算：`set_plan`、`patch_plan`、`simulate`
  - 备份与按需网页：`export_backup`、`import_backup`、`web_ui`
- 若未挂载 MCP，可在项目目录调用 CLI：`python3 youyu.py --format json ...`（人类终端直看可用 `--format text`）。
- **六条硬性铁律**：
  1. **整数“分”传参，严禁心算**：所有金额参数一律使用人民币整数分（`元 × 100`，如 `18.5` 元传 `1850`）；展示给用户时一律换算为元，且**余额、今日/本周/本月支出、分类占比、环比、预算剩余、试算结果必须 100% 采信工具返回值与 `summary_text`**。
  2. **先记后纠（极速闭环）**：只要**金额与用途清晰**，翻译成标准字段后立即调用 `smart_record(..., receipt_mode="compact")` 写入并回复回执（不要每次都多余反问确认）。只有**缺少金额**或**仅有金额毫无用途**（如只说“花了 50”）时才简短追问 1 句（若用户不想细说，可标 `needs_review=true` 先记入 `其他/待分类`）。
  3. **零门槛直接开记**：即使账本尚未设置存款/月薪/固定开支，调用 `smart_record` 也会自动以轻量 `bookkeeping_only` 模式建库并开始统计，无需逼用户先填完储蓄计划；待用户想跟踪存款余额或买前试算时再随时 `patch_plan` 补充。
  4. **试算、计划与账户互转永不入账**：看到“如果买”“算一下”“预计工资”“计划下月”时只调 `simulate` / `patch_plan`；自己不同银行卡/微信/支付宝之间互转不记收支。
  5. **稳定流水 ID 与幂等重试**：优先用外部支付单号/消息 ID；无外部 ID 时使用确定性格式 `chat-YYYYMMDD-HHMMSS-<序号>`（或 `chat-YYYYMMDD-01`），重试时复用同一 `id` 防重复入账。
  6. **高风险操作先确认 + 主动转达后端提示**：执行 `delete`、`delete_adjustment`、`import_backup(replace=true)`、`manage_rules(apply_to_existing=true)` 或大额余额 `reconcile` 前先展示影响并确认；若回执包含 `hints`（疑似重复、待付固定账单匹配、分类子预算超支/达 80%、待复核）或 `alerts`，必须在回复中明确转达。

## 二、智能记账标准化翻译协议

每当用户口述一笔或多笔消费/收入时，按以下规则翻译为 `smart_record` 标准结构（完整二级分类词典与 10+ 翻译示例见 `references/category-taxonomy.md`）：

1. **金额（`amount_cents`）**：一律取**实际支付/实际到账净额**。满减/优惠券按实付记（如“18 减 3”传 `1500`）；AA 聚餐只记自己承担的部分；垫付且对方已转回时记净额并在 `note` 写明明细。
2. **日期与时间（`date` / `occurred_time`）**：默认今天；将“昨天/前天/上周五/11 月 20 号”准确换算为 `YYYY-MM-DD`；用户若提及具体时段或时间（如 `08:30`、`中午`）可记录 `occurred_time`（`HH:MM`）或写入 `note`。
3. **商户与用途（`merchant` / `purpose` / `raw_input`）**：
   - 将常见品牌简称规整为标准商户名（如 `瑞幸`→`瑞幸咖啡`，`滴滴`→`滴滴出行`，`盒马`→`盒马鲜生`）；未提及商户则留空，**严禁编造商户**。
   - `purpose` 提炼精炼用途描述，`raw_input` 保留用户原始口述文本便于审计复核。
4. **分类与二级分类（`category` / `subcategory` / `category_locked`）**：
   - 对照 `references/category-taxonomy.md` 中的 **12 支出大类 / 6 收入大类**给出语义建议；**不要随意造同义新大类**（如用 `餐饮` 而非 `吃饭`，用 `日用` 而非 `日常`，用 `居住` 而非 `房租`）。
   - 仅当用户**明确指定分类**（如“这笔帮我算学习类”）时传 `category_locked: true`；其余情况让后端自动应用「用户自学习规则 > 内置词库 > AI 建议归一化 > 待复核兜底」优先级链。
5. **标签与支付方式（`tags` / `payment_method`）**：
   - 提取有统计价值的场景标签（如 `聚餐`、`拼单`、`出差`、`可报销`、`礼物`、`冲动消费`），不带 `#` 号，最多 10 个。
   - 用户提及支付方式（微信/支付宝/信用卡/花呗/现金等）时填入 `payment_method`，未提及留空。
6. **一句话多笔**：单句含多笔消费（如“早饭 12、打车 28、淘宝买书 65”）直接合并调一次 `smart_record(items=[...], receipt_mode="compact")` 原子写入并只回复一张汇总回执卡片。
7. **固定账单核销**：遇到交房租/缴保险/充月票等，可结合已知固定开支 ID 传入 `linked_plan_item: "fixed:<id>"`（或根据后端回执的 `possible_fixed_bill_match` 提示一键更正关联）。

## 三、意图路由表

| 用户意图 | 标准调用流程 |
|---|---|
| 记单笔消费或收入（如“瑞幸生椰拿铁 15 微信付的”） | 调 `smart_record(item={...}, receipt_mode="compact")`，直接基于返回 `summary_text` 回复归类结果、该分类月累计/子预算进度与今日/本月总览。 |
| 一句话记多笔（如“早饭 12、打车 28、买书 65”） | 调一次 `smart_record(items=[...], receipt_mode="compact")`，原子写入并返回单张汇总卡片。 |
| 纠错分类并记住规则（如“不对，刚才瑞幸算娱乐-下午茶，以后都这么算”） | 先用 `entries(order="desc", limit=5)`（或上轮返回的完整记录）拿到 `expected_original`，调 `correct(expected_original=..., replacement={..., category:"娱乐", subcategory:"下午茶", needs_review:false}, learn_rule={match_type:"merchant_contains", pattern:"瑞幸", category:"娱乐", subcategory:"下午茶"}, receipt_mode="compact")` 一步原子完成改账 + 自学习。 |
| 查看/清理待复核账单（如“看看有哪些待复核”） | 调 `entries(needs_review=true, order="desc", limit=20)` 列出明细，按用户确认逐条 `correct(..., needs_review=false, learn_rule=...)`。 |
| 多维消费统计（如“这周花了多少”“本月餐饮/瑞幸花了多少”“看看我的消费统计”） | 调 `stats(period="today\|week\|last_week\|month\|last_month\|last_7d\|last_30d\|year\|custom", kind=..., category=..., merchant=..., tag=..., include_text=true)`，直接展示后端精确统计的 `summary_text`。 |
| 设分类月度子预算（如“给餐饮设个月预算 1500”） | 先 `plan()` 查 `revision`（若尚未建账可先 `set_plan` 或说明），调 `patch_plan(expected_revision=..., patch={"set_category_budgets":{"餐饮":150000}}, receipt_mode="compact")`；传 `null` 可清除某类预算。 |
| 查看/管理分类词典与自学习规则 | 查词典/规则/子预算调 `categories(include_text=true)`；单独增删查规则调 `manage_rules(action="list\|upsert\|delete", include_text=true)`（批量重分类 `apply_to_existing=true` 前先征求确认）。 |
| 问“现在多少钱、账本状态” | 调 `status(detail="compact")`（要看明细则 `detail="detailed"`）。 |
| 查某类/某商户/某标签流水 | 调 `entries(start=..., end=..., category=..., subcategory=..., merchant=..., tag=..., payment_method=..., keyword=..., order="desc", limit=20)`。 |
| 撤回或删除流水 | 先 `entries(order="desc", limit=5)` 核对原记录，经用户确认后调 `delete(expected_original=..., receipt_mode="compact")`。 |
| 月度复盘 / 买前试算 / 局部改计划 / 余额对账 / 备份恢复 | 分别调 `report(include_text=true)`、`simulate(include_text=true)`、`patch_plan`、`reconcile`/`delete_adjustment`、`export_backup`/`import_backup`。 |
| 按需启停本地 Web UI（如“打开网页看图表”“关闭网页”） | 默认关闭省资源；需要看统计图表时调 `web_ui(action="start", open_browser=true)`（闲置默认 900 秒自动关闭），查状态 `web_ui(action="status")`，关闭 `web_ui(action="stop")`。 |

## 四、参考文档

- 标准二级分类词典、同义词归一化与 10+ 口语翻译示例：`references/category-taxonomy.md`
- 标准化文字回执、多维统计报表与异常提示模板：`references/reply-templates.md`
- 目标机器部署、Hermes `config.yaml` MCP 接入与 GitHub 同步升级：`references/hermes-setup.md`
