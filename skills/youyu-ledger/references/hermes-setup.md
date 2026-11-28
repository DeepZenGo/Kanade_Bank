# 在部署机上接入 Hermes Agent（GitHub 同步工作流）

本仓库不包含任何机器专属绝对路径，适合在本机开发 → 推送到 GitHub → 在另一台运行 Hermes Agent 的机器上拉取并启用。

## 1. 在部署机拉取代码并跑自检

```sh
git clone <你的仓库地址> Kanade_Bank
cd Kanade_Bank
python3 -m unittest discover -s tests -v
```

## 2. 安装 Hermes Skill（不改动你现有的 `config.yaml`）

运行仓库自带的跨平台安装脚本：

```sh
python3 skills/youyu-ledger/scripts/install_hermes_skill.py
```

- 在 macOS / Linux 上默认使用 `--mode symlink`，将 `~/.hermes/skills/youyu-ledger` 软链到本仓库内的 `skills/youyu-ledger/`。**以后每次 `git pull`，后端代码与 Skill 规则会同步自动更新，无需重新安装。**
- 在 Windows 或不想使用软链的环境下，可显式传 `--mode copy`（`git pull` 后重新执行加 `--force` 即可更新）。
- 可先传 `--dry-run` 预览所有路径和配置片段。

## 3. 将打印出的 MCP 配置粘贴到 `~/.hermes/config.yaml`

安装脚本会自动根据部署机当前路径生成可直接复制的片段，形如：

```yaml
mcp_servers:
  youyu:
    command: "/usr/bin/python3"
    args:
      - "/path/to/Kanade_Bank/youyu_mcp.py"
    env:
      # 默认 on-demand：平时不启动 Web UI 省资源，仅在收到“打开网页”指令时按需启动并在闲置后自动关闭
      # 也可设为 disabled（彻底禁用网页）或 eager（随 MCP 常驻）
      YOUYU_WEB_UI: "on-demand"
      # 可选：将真实账本放到仓库外部目录，避免 git clean 误删且方便独立备份
      YOUYU_DB: "/path/to/your/youyu/ledger.sqlite3"
    enabled: true
    timeout: 60
```

> 提示：如果不设置 `YOUYU_DB`，默认读写仓库内的 `.youyu/ledger.sqlite3`（已被 `.gitignore` 忽略，不会被 `git push` 提交到仓库）。

## 4. 验证 Hermes 与纯文字交互

1. 终端快速验证文字版总览（零改动数据库）：
   ```sh
   python3 youyu.py --format text status
   ```
2. 重启/重载 Hermes Agent 后，在聊天里直接发：
   - “刚买杯瑞幸生椰拿铁 18 减 3 实付 15，微信付的” → 零门槛自动建库、归类 `餐饮/咖啡饮品` 并返回标准回执卡片；
   - “看看这个月的消费统计” → 调用 `stats(include_text=true)` 返回一/二级分类占比、Top 商户、趋势与洞察；
   - “不对，刚才那笔瑞幸算娱乐-下午茶，以后瑞幸都这么算” → 原子改账并记住自学习规则；
   - “看看我的有余账本状态” → 查看当前总览与预算进度；
   - “如果买一台 5999 的电脑，对攒钱目标影响多大？” → 返回买前试算对比表和文字走势节点。
3. 平时 Web UI 默认处于关闭状态（零 HTTP 进程与绘制开销，SQLite 账本持续在后台运行）。哪天想看图形化曲线，可以直接在聊天里说“打开网页看图表”（触发 MCP `web_ui(action="start")`，默认闲置 15 分钟自动关闭），或在部署机终端运行：
   ```sh
   python3 youyu.py --format text web start --port 8765 --idle-timeout 900 --open
   # 看完可随时手动关闭省资源（或等待闲置自动关闭，不影响后台数据库）：
   python3 youyu.py --format text web stop
   ```
   网页与 Hermes 读写同一份 SQLite（已启用 WAL 并发模式），数据实时同步。

## 5. 日常升级（从 GitHub 同步更新）

```sh
cd Kanade_Bank
git pull
python3 -m unittest discover -s tests -v
```

若使用 `--mode copy` 安装过 Skill，额外再运行一次：
```sh
python3 skills/youyu-ledger/scripts/install_hermes_skill.py --mode copy --force
```
