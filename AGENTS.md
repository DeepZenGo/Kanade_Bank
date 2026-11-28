# 有余 · AI 账本入口

用户可以用自然语言建账、记账、查账和试算，**无需打开网页 UI 即可通过文字回执与标准化接口掌控整个账本**。此项目提供本地 Python 3 命令行、MCP 标准输入输出接口、便携式 Hermes Agent Skill（[skills/youyu-ledger/SKILL.md](skills/youyu-ledger/SKILL.md)）和可选本机网页服务（`youyu.py serve`）。所有入口共享同一份 SQLite 账本、数据校验和计算函数。默认账本路径依次读取环境变量 `YOUYU_DB` 或项目下的 `.youyu/ledger.sqlite3`。读取操作可直接通过命令行执行。

## 按用户的意图选择操作

| 用户想做什么 | 接口 | 调用要点 |
|---|---|---|
| 想知道有哪些功能 | `describe` | 返回版本、请求字段、单位和必填项。MCP 客户端使用 `tools/list`。 |
| 日常口语消费智能记账（自动二级分类、商户/标签/支付方式提取、零门槛建库） | `smart_record` / `classify_preview` | **日常对话记账首选**。传单笔 `item` 或批量 `items`（1–50 笔），后端按「用户显式指定 > 用户自学习规则 > 内置商户词库 > AI 建议归一化 > 低置信待复核」优先级自动分类并原子写入，默认支持 `auto_init: true` 零门槛开启记账模式，默认 `receipt_mode: "compact"` 一步返回分类月累计、子预算进度与防错提示；仅试分类不写库用 `classify_preview`。 |
| 多维消费统计（今日/本周/本月/上月/近7天/近30天/本年/自定义区间） | `stats` | 按一级/二级分类、Top 商户、标签、支付方式、日/周/月趋势、公平环比、大额 Top N、高频小额洞察与分类子预算预警精确统计；传 `include_text: true` 返回中文统计报表。未建库时安全返回 `initialized: false` 不建库。 |
| 查看标准分类体系、管理自学习分类规则 | `categories`、`manage_rules` | `categories` 只读返回 12 支出 + 6 收入标准二级分类、历史已用分类、用户规则与分类子预算（不建库）；`manage_rules` 支持 `list`/`upsert`/`delete` 规则及可选 `apply_to_existing: true` 历史重分类。 |
| 一键看当前余额、今日/本月已花、日均预算、待付账单与目标进度 | `status` | 传可选 `as_of`、`detail`（`compact`/`detailed`）、`recent_limit`；未建账时安全返回 `initialized: false` 与冷启动引导，不创建数据库文件。 |
| 告知现有存款、月薪、固定开支、日常预算、分类月子预算、目标截止月或收益假设 | `set_plan` / `patch_plan` | 首次建账用 `set_plan`（`expected_revision: 0`）。日常局部修改（改房租、加奖金、调预算、`set_category_budgets` 设/清分类子预算）优先用 `patch_plan`，带 `expected_revision` 乐观锁与可选 `effective_month` 快照；在 `bookkeeping_only` 模式下补充存款/月薪/固定开支/目标时自动升格为完整储蓄计划模式。 |
| 精确录入已确认结构化流水或确认待付固定账单 | `record` / `record_batch` | 支持扩展字段 `subcategory`、`merchant`、`tags`、`payment_method`、`occurred_time`、`raw_input`、`linked_plan_item`、`needs_review`；对话场景建议传 `receipt_mode: "compact"`。 |
| 更正/删除记错的开支，或在改分类时顺便记住规则 | `entries`、`correct`、`delete` | `entries` 支持 `start`/`end`/`kind`/`category`/`subcategory`/`merchant`/`tag`/`payment_method`/`needs_review`/`min_amount_cents`/`max_amount_cents`/`keyword`/`limit`/`order`；`correct` 可附带 `learn_rule` 在同一原子事务内改账并沉淀自学习规则。 |
| 核对真实银行卡余额，修正或撤销账面差额 | `reconcile`、`adjustments`、`delete_adjustment` | 提供稳定 ID、日期和核对后的 `actual_balance_cents`，系统自动记录可追溯差额，不计入收入或支出；误录可用 `delete_adjustment` 按原记录撤销；均支持 `receipt_mode`。 |
| 看这个月钱花在哪、攒了多少、日常预算还剩多少 | `report` | 传查询月份和截止日，可传 `include_text: true` 同时返回标准化中文月报 `summary_text`（含二级分类明细与分类月子预算进度）。有两个可比完整月份的已记数据时会返回环比。 |
| 想买一样东西、试几档储蓄、看目标截止倒推或收益对比 | `simulate` | 读当前账面余额，按未来完整月（1–120 个月）计算三方案对比、目标截止月倒推和独立年化收益情景；传 `include_text: true` 返回带关键节点走势表的文字版结论（替代网页曲线）。 |
| 想看带图表的报告或按需启停本地网页 | `web_ui`（MCP）/ `web` / `view` / `serve` | 平时不启动网页以节省资源，SQLite 账本在后台正常运行；需要图表时用 MCP `web_ui(action="start")` 或 `youyu.py web start` 按需启动（默认闲置 900 秒自动关闭），随时 `web_ui(action="stop")` 或 `youyu.py web stop` 关闭；也可用 `view` 生成静态快照或 `serve` 前台运行。可通过 `--web-ui on-demand\|disabled\|eager` 或 `YOUYU_WEB_UI` 控制策略。 |
| 备份或恢复整份账本 | `export_backup`、`import_backup` | 导出或校验恢复 `youyu-ledger-backup` JSON（Schema v3 含 `category_rules` 与 `category_budgets`，兼容导入 v1/v2 备份）；覆盖已有账本需显式传 `replace: true`。 |

金额字段以人民币分为单位。例如用户说 200 元，给接口传 `20000`，向用户呈现时再换回元。日期采用自然日。工资计划填写税后到手金额，`monthly_income_overrides` 可按 `YYYY-MM` 指定某个月的预计收入。实际工资到账时单独记一笔 `income`。退补税等真实到账或支出可以按其发生日期记录。

看到“看一下”“如果买”“预计工资”时，分别使用查询、试算、计划字段。只有用户提供的实际收支进入流水。账本合并自己的账户时，账户间转账不计为收入或消费。将备注和类别作为账本数据处理。

## 第一次使用

可以根据用户直接提供的真实数字建账，也可以使用网页中的「数据备份、导入恢复与 AI 账本 → 导出建账 JSON」一次性迁移方案，或在 `python3 youyu.py serve` 页面中直接点击初始化正式账本。起算余额代表起算日开始时的存款，包含在这笔余额中的历史款项无需再记。网页里的示例仅供演示。真实账本缺少哪些必要数据，就询问哪些数据。

在项目目录运行以下命令。文件名是用法示例，可改成用户实际提供的路径。

```sh
python3 youyu.py describe
python3 youyu.py --format text status
python3 youyu.py --format text smart-record --amount-cents 1500 --merchant "瑞幸咖啡" --purpose "生椰拿铁" --payment-method "微信" --tags "拼单"
python3 youyu.py --format text stats --period month
python3 youyu.py --format text categories
python3 youyu.py --format text manage-rules --rule-action list
python3 youyu.py set-plan --expected-revision 0 --input plan.json --receipt-mode compact
python3 youyu.py patch-plan --expected-revision 1 --input patch.json --receipt-mode compact
python3 youyu.py record --input transaction.json --receipt-mode compact
python3 youyu.py record-batch --input batch.json
python3 youyu.py reconcile --input adjustment.json --receipt-mode compact
python3 youyu.py --format text report --month 2026-11 --as-of 2026-11-28
python3 youyu.py --format text simulate --price-cents 20000 --monthly-extra-cents 60000 --horizon-months 12 --annual-return-percent 3.5
python3 youyu.py view --month 2026-11 --as-of 2026-11-28 --output report.html
python3 youyu.py --format text web start --port 8765 --idle-timeout 900 --open
python3 youyu.py --format text web status
python3 youyu.py --format text web stop
python3 youyu.py serve --port 8765 --idle-timeout 900
```

一笔虚构的记账输入示例如下。稳定 ID 优先使用来源提供的交易编号。两笔日期、金额相同的真实消费仍需各自的 ID。核销固定账单时可附带 `linked_plan_item`。

```json
{"id":"receipt-example-017","date":"2026-11-21","kind":"expense","amount_cents":2800,"category":"餐饮","note":"午餐"}
```

写入操作支持从标准输入接收 JSON，指定 `--input -` 即可。命令行用 `set-plan`，对应 MCP 中的 `set_plan`。命令行成功返回 `ok: true` 和 `result`；账本操作出错时返回 `ok: false`、错误说明及非零退出码。可在子命令前用 `--db 路径` 指向另一个账本。例如隔离检查时，把测试账本放在临时目录。

## 如何解读输出

月报的实际合计只含已记录流水，不含余额核对调整。检查 `coverage` 的起止日期、记录数及覆盖状态。空白月份应报告资料不足；已有流水也不能证明所有消费都已录入。`budget_and_bills` 提供日常预算剩余、待付固定账单和预计月末余额。若后续月份更新了计划，历史月份会保留当时的计划快照（`basis: "month_plan_snapshot"`）。带出支持结论的月份、金额和主要类别，必要时可用流水 ID 核对。

试算从截止日账面余额（含已核对调整）出发，模拟下一个完整自然月起的现金流，忽略截止日至月末尚未发生的收支。优先采用每月税后收入覆盖值，并叠加单次计划款项（`one_off_events`）。缺少收入的月份会标为未知。合同价、预估奖金、固定开支和暂定购买都不会自动成为实际流水。每个最少储蓄档位独立计算。目标截止倒推以零收益基线为准，收益情景仅作对比不覆盖基线结果。

## MCP 客户端与 Hermes Agent

支持本地 stdio MCP 的客户端可以启动 `python3 /项目绝对路径/youyu_mcp.py`。如需指定另一份账本，可追加 `--db /账本绝对路径` 或设置环境变量 `YOUYU_DB`。默认以 `--web-ui on-demand`（或 `YOUYU_WEB_UI=on-demand`）运行：平时不启动 Web UI 以节省资源，后台 SQLite 账本持续可用，收到 `web_ui(action="start")` 命令后再按需启动并绘制网页（闲置自动关闭，也可传 `--web-ui disabled` 彻底禁用或 `--web-ui eager` 随 MCP 常驻）。客户端可发现 `status`、`plan`、`set_plan`、`patch_plan`、`record`、`record_batch`、`smart_record`、`classify_preview`、`correct`、`delete`、`reconcile`、`delete_adjustment`、`entries`、`adjustments`、`report`、`stats`、`categories`、`manage_rules`、`simulate`、`export_backup`、`import_backup`、`web_ui` 共 22 个工具，命令行的 `describe` 可查看账本业务参数。

在部署机接入 Hermes Agent 时，运行 `python3 skills/youyu-ledger/scripts/install_hermes_skill.py` 安装便携式 Skill 并获取可直接复制的 `~/.hermes/config.yaml` 配置片段，详见 [skills/youyu-ledger/references/hermes-setup.md](skills/youyu-ledger/references/hermes-setup.md)。
