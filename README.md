# 有余 · 攒钱进度与买前试算

纯本机运行、零第三方依赖的个人储蓄规划与 AI 记账工具（Python 3 标准库 + 单文件 HTML/CSS/JS）。整个目录可直接通过 GitHub 或 U 盘拷贝到另一台装有 Python 3 或浏览器的电脑上使用。

## 快速开始

### 1. 网页实时账本（推荐，与 SQLite / AI 账本实时同步）

```sh
python3 youyu.py serve
```

启动后在浏览器打开 `http://127.0.0.1:8765/`（仅监听本机 `127.0.0.1`，不对外暴露）。网页中的修改计划、「买了，记这一笔」、账单增删改、待付固定账单核销、余额核对调整都会实时写入 `.youyu/ledger.sqlite3`，与命令行和 MCP 客户端共享同一份正式账本。

### 2. 纯静态单文件模式（无需 Python，直接双击打开）

直接在浏览器中打开 [work/purchase-impact.html](work/purchase-impact.html)，即可离线体验全部六个视图（试买影响、年度对照、储蓄走势、固定开支与单次计划款项、最少储蓄、账单与预算），数据自动保存在当前浏览器的 `localStorage`，支持导出建账 JSON 和完整备份导入/恢复。

### 3. 纯文字托管 & Hermes Agent 接入（零 UI 全掌控）

无需打开网页，即可通过 Hermes Agent（MCP + 内置标准 Skill）或终端 `--format text` 完成日常记账、实时预算/目标回执、局部修改计划、买前试算文字走势与余额对账：

```sh
# 终端直接查看人类可读中文卡片
python3 youyu.py --format text status
python3 youyu.py --format text report --month 2026-11 --as-of 2026-11-28
python3 youyu.py --format text simulate --price-cents 20000 --horizon-months 12 --annual-return-percent 3.5

# 在部署机拉取 GitHub 代码后，一键安装 Hermes Skill 并生成 config.yaml MCP 片段
python3 skills/youyu-ledger/scripts/install_hermes_skill.py
```

详细配置与 GitHub 同步升级步骤见 [skills/youyu-ledger/references/hermes-setup.md](skills/youyu-ledger/references/hermes-setup.md) 与 [AGENTS.md](AGENTS.md)。支持通过 `YOUYU_DB` 环境变量将真实 SQLite 账本存放在仓库之外。

### 4. 命令行 JSON 与备份入口

```sh
python3 youyu.py describe
python3 youyu.py status --detail detailed
python3 youyu.py view --month 2026-11 --as-of 2026-11-28 --output report.html
python3 youyu.py export-backup > backup.json
python3 youyu.py import-backup --input backup.json --replace
```

MCP（stdio）客户端启动命令：

```sh
python3 /你的项目路径/youyu_mcp.py
```

## 运行测试

```sh
python3 -m unittest discover -v
```

## 项目结构

- [PROJECT_GUIDE.md](PROJECT_GUIDE.md)：**完整项目说明、跨电脑移植指南与维护开发手册**（含架构图、SQLite Schema、计算口径不变量、迁移 SOP 与扩展清单）
- [youyu_store.py](youyu_store.py)：SQLite 存储层（WAL 并发模式，自动兼容并迁移 v1 → v2 结构，支持计划、局部更新 `patch_plan`、批量原子入账、条件检索、余额核对与撤销 `delete_adjustment`、月度快照与完整备份导入导出）
- [youyu_report.py](youyu_report.py)：总览 `status`、写后回执与智能防错提示（疑似重复/待付账单匹配）、月报、日常预算核销、买前试算、目标截止倒推与收益情景计算引擎
- [youyu_text.py](youyu_text.py)：纯函数标准中文卡片、进度条、流水/调整/计划列表与买前试算文字走势表渲染器
- [youyu.py](youyu.py)：统一 API、JSON Schema、CLI（支持 `--format json|text` 与 `$YOUYU_DB`）与本地 HTML 快照生成
- [youyu_mcp.py](youyu_mcp.py)：本地 stdio MCP 服务端（16 个标准工具）
- [youyu_web.py](youyu_web.py)：本机零依赖 HTTP 服务（`127.0.0.1` + Origin/Host 防护，默认遵循 `$YOUYU_DB`）
- [skills/youyu-ledger/](skills/youyu-ledger/SKILL.md)：便携式 Hermes Agent Skill、标准回复模板、部署文档与安装脚本
- [work/purchase-impact.html](work/purchase-impact.html)：单文件响应式前端（支持纯静态、快照和实时三种模式）
- [tests/test_ai_ledger.py](tests/test_ai_ledger.py)、[tests/test_p0_full.py](tests/test_p0_full.py)、[tests/test_conversational_api.py](tests/test_conversational_api.py)：自动化回归、规格验收与纯文字对话接口测试（共 25 项）
- [youyu-savings-spec.md](youyu-savings-spec.md)：v0.9 产品规格书与验收用例
