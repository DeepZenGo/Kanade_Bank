---
name: youyu-ledger
description: Text-first personal ledger, daily expense booking, budget tracking, plan patching, and purchase-impact simulation backed by the local Youyu SQLite ledger (MCP or CLI), returning standardized backend-computed receipts without needing a web UI.
triggers:
  - "记账"
  - "记一笔"
  - "花了"
  - "消费"
  - "收入"
  - "工资到账"
  - "核销账单"
  - "查账"
  - "账本状态"
  - "预算还剩"
  - "月报"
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
  version: "1.0.0"
  compatibility: "hermes-agent, mcp-stdio, cli"
---

# 有余 · 纯文字 AI 账本标准化工作流

本 Skill 让你通过自然语言完全掌控本地 SQLite 账本（与网页版实时共享同一份数据库），**无需打开任何 UI 即可完成建账、记账、核销、查账、改删、对账、局部调计划、买前试算与备份恢复**。

## 一、工具入口与总原则

- **优先使用已配置的 MCP 工具**（`status`、`plan`、`set_plan`、`patch_plan`、`record`、`record_batch`、`correct`、`delete`、`reconcile`、`delete_adjustment`、`entries`、`adjustments`、`report`、`simulate`、`export_backup`、`import_backup`、`web_ui`）。
- 若未挂载 MCP，可在项目目录调用 CLI：`python3 youyu.py --format json ...`（人类终端直看可用 `--format text`）。
- **六条硬性铁律**：
  1. **金额单位**：工具参数一律使用**人民币整数分**（`元 × 100`，例如 `28.5` 元传 `2850`）；向用户展示时一律换算为元，且**严禁自行心算统计数字**——余额、今日已花、本月累计、日均预算、目标进度、试算结果必须直接采信工具返回的数据与 `summary_text`。
  2. **写后必带回执**：调用 `record`、`correct`、`delete`、`reconcile`、`delete_adjustment`、`set_plan`、`patch_plan` 时，**默认传 `receipt_mode: "compact"`**；用户要求“详细模式/看明细”时传 `receipt_mode: "detailed"`。`record_batch` 默认即为 `"compact"`。
  3. **试算与计划永不入账**：看到“如果买”“算一下”“预计工资”“计划下月”时只调用 `simulate` 或 `patch_plan` / `set_plan`，绝不调用 `record`。
  4. **稳定流水 ID 与幂等重试**：优先使用外部支付单号或消息 ID；无外部 ID 时使用确定性格式 `chat-YYYYMMDD-HHMMSS-<序号>`（或同日递增编号 `chat-YYYYMMDD-01`）。工具超时/重试时**必须复用同一 `id`**，防止重复入账。
  5. **防误操作确认**：执行 `delete`、`delete_adjustment`、`import_backup(replace=true)`、大额余额 `reconcile` 或修改 `opening_balance_cents` 前，先向用户展示原记录或影响并获得确认；若用户明确说“撤回刚才那笔”，可先用 `entries(order="desc", limit=3)` 核对具体记录后再确认或执行。
  6. **主动转达后端提示**：若返回结果包含 `receipt.hints`（如疑似重复记账、疑似匹配本月待付固定账单/单次计划）或 `status.alerts`（超预算、负余额），必须在回复中清晰提醒用户。

## 二、意图路由表

| 用户意图 | 标准调用流程 |
|---|---|
| 首次使用 / 问“现在多少钱、账本状态” | 调 `status(detail="compact")`；用户要看分类/待付/近期明细则 `detail="detailed"`。若返回 `initialized: false`，按冷启动清单向用户收集必填项后调 `set_plan(expected_revision=0, receipt_mode="compact")`。 |
| 记单笔消费或收入（如“瑞幸 18”“工资到账 12000”） | 调 `record(transaction=..., receipt_mode="compact")`。确认待付固定账单/单次款项/月薪时附上 `linked_plan_item`（`fixed:<id>` / `one_off:<id>` / `income:salary`）。 |
| 一句话记多笔（如“早饭 12、打车 28、买书 65”） | 合并调一次 `record_batch(transactions=[...], receipt_mode="compact")`，只回复一张汇总回执卡片。 |
| 改错或撤回上一笔（如“刚才那笔其实是 22”“撤回上一笔”） | 先调 `entries(order="desc", limit=5)` 找到目标完整记录作为 `expected_original`；修改调 `correct(..., receipt_mode="compact")`，删除经确认后调 `delete(..., receipt_mode="compact")`。 |
| 查某类/某关键词流水（如“这月餐饮花了哪些”“找 199 那笔”） | 调 `entries(start=..., end=..., category=..., keyword=..., order="desc", limit=20)`。 |
| 月度复盘（如“看 11 月月报”“上个月花了多少”） | 调 `report(month="YYYY-MM", as_of="YYYY-MM-DD", include_text=true)`。空白月明确告知暂无已记流水。 |
| 买前试算 / 储蓄走势 / 目标倒推（如“买 5999 电脑影响多大”） | 调 `simulate(price_cents=..., monthly_extra_cents=..., horizon_months=12, include_text=true)`（可叠加 `include_daily_budget`、`annual_return_percent`、`goal_deadline_month`）。直接基于返回的文字对比表和关键节点表解读。 |
| 局部修改计划（如“房租涨到 3500”“下月加 1 万年终奖”“日常预算改 2500”） | 先调 `plan()` 获取当前 `revision` 和现有项 ID，再调 `patch_plan(expected_revision=..., patch=..., effective_month=..., receipt_mode="compact")`。若修改从新月份生效，传 `effective_month` 保留历史月度快照。 |
| 核对真实银行卡余额（如“卡里实际剩 41850”/“撤销刚才那笔对账”） | 调 `reconcile(adjustment={id, date, actual_balance_cents, note}, receipt_mode="compact")`，提醒用户差额不计入收支；若对账输错，先调 `adjustments()` 核对原记录，确认后调 `delete_adjustment(expected_original=..., receipt_mode="compact")`。 |
| 备份与恢复 | 导出调 `export_backup()`；恢复先校验并在覆盖已有账本前明确征求确认，再调 `import_backup(bundle=..., replace=true)`。 |
| 按需启停本地 Web UI（如“打开网页看图表”“网页开着吗”“关闭网页省资源”） | 平时 Web UI 默认关闭（仅后台 SQLite + MCP 运行）；用户明确需要可视化界面时调 `web_ui(action="start", open_browser=true)`（可传 `idle_timeout_seconds`，默认 900 秒闲置自动关闭），查状态调 `web_ui(action="status")`，看完可调 `web_ui(action="stop")` 立即释放资源。 |

## 三、分类与特殊记账约定

- **建议默认分类**（优先复用 `status.known_categories` 中用户已有分类，避免同义拆分）：
  - 支出：`餐饮`、`交通`、`购物`、`日用`、`居住`、`娱乐`、`医疗`、`学习`、`人情`、`其他`
  - 收入：`工资`、`奖金`、`兼职`、`退款/AA`、`理财`、`其他收入`
- **固定账单核销**：当用户说“交房租/缴保险/充月票”等，先结合已知固定开支 ID（不确定可先 `plan` 或 `status(detail="detailed")` 查）传入 `linked_plan_item: "fixed:<id>"`，避免既扣日常预算又残留待付账单。
- **账户间转账**：自己不同银行卡/支付宝/微信之间互转**不记收支**。
- **退款与 AA**：小额退款或朋友 AA 返款可记为 `kind="income", category="退款/AA"`，或按用户要求直接 `correct` 调低原支出净额。
- **模糊输入处理**：若用户只说“花了 35”但未说用途，先按合理默认值或简短追问分类；日期默认今天，若用户提到“昨天/上周五/10 月 20 号”则换算为对应 `YYYY-MM-DD`。

## 四、标准化回复协议与参考文档

- 回复结构、精简/详细卡片样式及异常提醒写法见 `references/reply-templates.md`（优先直接采用或忠实转述工具返回的 `summary_text`，保持简洁克制、数字零误差）。
- 目标机器部署、Hermes `config.yaml` MCP 接入与 GitHub 同步升级流程见 `references/hermes-setup.md`。
