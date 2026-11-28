<div align="center">

# 有余（Youyu）· Kanade Bank

**完全ローカル・依存ライブラリゼロ・AI ネイティブ個人貯蓄プラン＆購入前シミュレーション家計簿**

*Web 画面を開かなくてもチャット（MCP / Hermes Agent）だけで残高・予算・貯蓄目標を正確に管理。グラフを見たい時はコマンド一つでリアルタイム同期 Web UI を起動できます。*

<p>
  <a href="README.md">简体中文</a> ·
  <a href="README.en.md">English</a> ·
  <strong>日本語</strong>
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
  <a href="#クイックスタート">クイックスタート</a> •
  <a href="#主な機能">主な機能</a> •
  <a href="#テキスト出力プレビュー">出力プレビュー</a> •
  <a href="#アーキテクチャ">アーキテクチャ</a> •
  <a href="#hermes-agent--mcp-連携">Hermes / MCP</a> •
  <a href="PROJECT_GUIDE.md">移行・保守ガイド</a>
</p>

</div>

---

## 「有余（Youyu）」の特徴

一般的な家計簿アプリは過去の集計が中心で、スプレッドシートでの将来試算は継続が大変です。**有余（Kanade Bank）** は、**確定残高・固定費と日次予算・購入前シミュレーション・目標期限の逆算・AI チャット記帳**を単一のローカル SQLite データベースに統合しています。

- **買う前に貯蓄への影響を即比較**：価格と月間回数を入力するだけで「買わない」「今回だけ買う」「毎月買う」の年間差額、12 ヶ月後の予想残高、目標達成の遅れ（ヶ月数）を一覧表示します。
- **ゼロ UI でスマート記帳＆多次元統計**：標準 **stdio MCP サーバー（22 ツール）** と **Hermes Agent Skill v2.0** を同梱。普段の会話から金額・用途・店舗・タグ・支払方法を自動抽出し、2 階層標準カテゴリと自己学習ルールで SQLite に記録（初期設定なしのゼロ開始 `bookkeeping_only` モード対応）。整数「分」単位で厳密計算されたレシート、カテゴリ別予算アラート、多次元統計レポートを返します（**AI の暗算に依存しません**）。
- **完全ローカル・外部依存ゼロ**：Python 3 標準ライブラリと単一 HTML ファイルのみで動作。`pip install` 不要、クラウド送信なし、銀行口座連携不要でプライバシーを守ります。

---

## 3 つの利用モード

| モード | 起動方法 | データ保存先 | おすすめ用途 |
|---|---|---|---|
| **AI 連携 / テキスト CLI** | `youyu_mcp.py`（MCP）または `youyu.py --format text` | ローカル SQLite（WAL） | Hermes Agent での日常記帳、予算確認、テキストでの購入前試算 |
| **ローカル Web リアルタイム版（オンデマンド省資源）** | `youyu.py web start` / MCP `web_ui` / `youyu.py serve` | AI と同一の SQLite | 平時は停止して省資源、コマンド時のみ起動・描画しアイドル自動終了に対応 |
| **単一 HTML / スナップショット** | [work/purchase-impact.html](work/purchase-impact.html) を直接開く / `youyu.py view` | ブラウザ `localStorage` / 読取専用 HTML | Python なしのオフライン試算、スマホ閲覧、月次レポートの保存 |

---

## 主な機能

- **整数単位の厳密な会計処理と分離設計**：すべての金額を最小通貨単位（整数分）で処理。予定収入・固定費・単発予定・購入前試算は実績明細（`transactions`）に自動混入しません。口座残高の照合差額（`reconcile`）は収支に含めない独立テーブルで追跡でき、`delete_adjustment` で安全に取り消せます。
- **6 つのレスポンシブ Web ビュー（PC・スマホ Safari 対応）**：
  1. **購入影響（试买影响）**：単価と月 1〜4 回（個別価格可）の購入による純貯蓄・減少額・貯蓄率・キャッシュフローを比較。
  2. **年間対照（年度对照）**：「買わない」「今回のみ」「毎月購入」の年間減少額・期末残高・目標達成月を同一スケールで比較。
  3. **貯蓄推移（储蓄走势）**：1〜120 ヶ月の無利息ベースライン、日次予算込み比較、目標期限からの毎月必要追加額の逆算（切り上げ・ゼロ除算防止）、独立した年利シナリオ（マイナス利回り対応・マイナス残高への負債利息なし）。
  4. **固定費と詳細プラン（固定开支）**：固定費の項目別ウォーターフォール図に加え、単発収支（ボーナス・引越し費）、月別予定収入の上書き（`monthly_income_overrides`）、月初以外の開始時残余枠（`opening_month_remaining`）を編集可能。
  5. **最低貯蓄ライン（最少储蓄）**：複数の月次貯蓄目標額と固定費控除後の余力を比較。
  6. **明細と予算（账单与预算）**：共有日次予算、カテゴリ別月次予算、カテゴリ構成バーと多条件フィルタ、スマート自動分類ダイアログ、未払い固定費・単発予定のワンクリック消込、過去月の計画スナップショット参照、前月比、バックアップの書き出し・復元。
- **スマート自動分類・自己学習・多次元統計（Schema v3）**：支出 12 / 収入 6 の標準 2 階層カテゴリ体系、同義語正規化、120 以上の組み込み店舗/キーワード辞書、修正時にルールを覚える `category_rules`、SQLite 読取専用統計ビュー、多期間統計 `stats`（今日/今週/今月/先月/直近7・30日/今年/任意期間・公平な前期比・上位店舗・タグ・推移・高頻度少額インサイト・カテゴリ予算警告）を実装。
- **堅牢なデータ保護**：SQLite WAL 同時実行、`expected_revision` 楽観ロック、`expected_original` による編集・削除保護、安定 ID による冪等リトライ、読取専用時の無断 DB 作成防止、インポート前事前検証、v1/v2 → v3 自動スキーマ移行、カスタム正規表現の ReDoS 対策、およびローカル Web のセッショントークン・クリックジャッキング防御（`X-Frame-Options: DENY` / `CSP frame-ancestors 'none'`）。

---

## テキスト出力プレビュー

### 記帳後の標準レシート（`record` + `receipt_mode="compact"`）

```text
已记一笔：支出 ¥18.00 · 餐饮（瑞幸）[2026-11-28]（ID: chat-20261128-02）
· 今日支出：¥46.00（2 笔）｜本月支出：¥1,858.00
· 日常预算：剩余 ¥1,142.00 / ¥3,000.00（剩余 3 天，日均可用 ¥380.66）
· 当前余额：¥42,312.00｜目标：████░░░░ 42.3%（还差 ¥57,688.00）
· 待付固定账单 1 项（共 ¥3,200.00）
```

> 同日・同額・同カテゴリの重複候補警告、未消込の固定費／単発予定への紐付け提案、過去日追記時のサマリー、予算超過アラートを自動出力します。

### 購入前シミュレーションのテキスト推移表（`simulate` + `include_text=true`）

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

## アーキテクチャ

```mermaid
flowchart LR
    CLI["CLI<br/>youyu.py --format text|json"] --> CORE["統一 API & JSON Schema<br/>youyu.py :: execute()"]
    MCP["MCP stdio サーバー<br/>youyu_mcp.py (22 Tools)"] --> CORE
    HERMES["Hermes Agent<br/>skills/youyu-ledger/SKILL.md v2"] -.-> MCP
    WEB["ローカル HTTP サーバー<br/>youyu_web.py (127.0.0.1)"] --> CORE
    UI["単一 HTML Web UI<br/>work/purchase-impact.html"] <--> WEB

    CORE --> CLS["自動分類 & ルール<br/>youyu_classify.py"]
    CORE --> STATS["多次元統計 & 予算<br/>youyu_stats.py"]
    CORE --> STORE["SQLite WAL ストレージ<br/>youyu_store.py (Schema v3)"]
    CORE --> REPORT["計算エンジン & ヒント<br/>youyu_report.py"]
    CORE --> TEXT["テキストレンダラー<br/>youyu_text.py"]
    STORE --> DB[("SQLite 家計簿<br/>$YOUYU_DB または .youyu/ledger.sqlite3")]
```

---

## クイックスタート

### 動作環境

- **Python 3.9+**（標準ライブラリのみ、追加パッケージ不要）

```sh
git clone https://github.com/DeepZenGo/Kanade_Bank.git
cd Kanade_Bank
python3 -m unittest discover -v
```

### 方法 1：オンデマンド省資源ローカル Web 家計簿（AI / CLI と同期）

平時は Web UI を起動せずリソースを節約し、SQLite 家計簿と MCP/CLI のみをバックグラウンドで稼働させます。グラフを見たい時だけコマンドで起動し、見終わったら手動停止またはアイドル自動停止できます：

```sh
# オンデマンドでバックグラウンド起動（デフォルト 900 秒無操作で自動停止、--open でブラウザを開く）
python3 youyu.py --format text web start --port 8765 --idle-timeout 900 --open

# 状態確認・いつでも手動停止（バックグラウンドの SQLite DB には影響しません）
python3 youyu.py --format text web status
python3 youyu.py --format text web stop

# フォアグラウンド起動もアイドル自動停止に対応：
python3 youyu.py serve --port 8765 --idle-timeout 900
```

> MCP（`youyu_mcp.py`）でも `--web-ui on-demand|disabled|eager` または `YOUYU_WEB_UI=on-demand`（デフォルト）を選択可能。`on-demand` では起動時に Web UI を立ち上げず、`web_ui` ツール（`start` / `status` / `stop`）で必要な時だけ起動・描画・終了できます。

### 方法 2：Python 不要の単一 HTML モード

[work/purchase-impact.html](work/purchase-impact.html) をブラウザで直接開くだけで、全 6 画面をオフラインで利用できます（`localStorage` 保存・JSON バックアップ対応）。

### 方法 3：テキスト CLI（`$YOUYU_DB` でリポジトリ外に DB 保存可能）

```sh
export YOUYU_DB="$HOME/Documents/youyu/ledger.sqlite3"

python3 youyu.py --format text status --detail detailed
python3 youyu.py --format text report --month 2026-11 --as-of 2026-11-28
python3 youyu.py --format text simulate --price-cents 20000 --horizon-months 12 --annual-return-percent 3.5
python3 youyu.py --format text entries --order desc --limit 10
python3 youyu.py view --month 2026-11 --as-of 2026-11-28 --output report.html
```

---

## Hermes Agent / MCP 連携

同梱のクロスプラットフォーム導入スクリプトを実行すると、既存の `config.yaml` を書き換えることなく Skill を配置し、貼り付け可能な MCP 設定スニペットを出力します：

```sh
python3 skills/youyu-ledger/scripts/install_hermes_skill.py --db "$HOME/Documents/youyu/ledger.sqlite3"
```

- macOS / Linux はデフォルトで `--mode symlink`（以降の `git pull` でコードと Skill が自動同期）
- Windows はデフォルトで `--mode copy`（`git pull` 後に `--force` を付けて再実行）
- 開発機と運用機の 2 台構成・アップグレード手順は [PROJECT_GUIDE.md](PROJECT_GUIDE.md) および [skills/youyu-ledger/references/hermes-setup.md](skills/youyu-ledger/references/hermes-setup.md) を参照してください。

---

<details>
<summary><strong>全 24 オペレーション一覧（21 家計簿 MCP / Web ツール + web_ui + describe / view）</strong></summary>

| オペレーション | 種別 | MCP / Web | 概要 |
|---|---|---|---|
| `smart_record` | 書込 | あり | スマート記帳（単件 `item`／一括 `items` 1〜50 件）：自動 2 階層分類、自己学習ルール適用、ゼロ設定自動初期化、カテゴリ予算レシート返却 |
| `classify_preview` | 読取 | あり | DB へ書き込まず自動分類結果と固定費消込候補をプレビュー |
| `stats` | 読取 | あり | 多期間・多次元統計（今日/今週/今月/先月/直近7・30日/今年/任意期間・前期比・2 階層カテゴリ・上位店舗・タグ・推移・インサイト・カテゴリ予算） |
| `categories` | 読取 | あり | 支出 12 / 収入 6 標準 2 階層カテゴリ、使用済みカテゴリ、学習ルール、カテゴリ別予算を取得 |
| `manage_rules` | 書込 | あり | 分類ルールの一覧・登録更新・削除（任意で過去明細の一括再分類 `apply_to_existing` 対応） |
| `status` | 読取 | あり | 残高（または記帳モード）・今日／今月支出・日次/カテゴリ予算・未払い固定費・目標進捗・アラートを一括取得 |
| `plan` | 読取 | あり | 現在の計画と楽観ロックバージョン `revision` を取得 |
| `set_plan` | 書込 | あり | 計画の初期化（`expected_revision: 0`）または全体置換（`effective_month` 対応） |
| `patch_plan` | 書込 | あり | 計画の部分更新（基本項目、固定費／単発予定、月別収入上書き、`set_category_budgets`、`bookkeeping_only` からの自動昇格） |
| `record` | 書込 | あり | 確定収支を 1 件記帳（v3 拡張項目・冪等リトライ・`receipt_mode` 対応） |
| `record_batch` | 書込 | あり | 1〜100 件をアトミックに一括記帳し、集約レシートを返却 |
| `correct` | 書込 | あり | `expected_original` 検証付きで既存明細を訂正（任意で `learn_rule` を同時保存） |
| `delete` | 書込 | あり | `expected_original` 検証付きで既存明細を削除 |
| `reconcile` | 書込 | あり | 口座残高を照合し、収支に含めない追跡可能な調整記録を追加 |
| `delete_adjustment` | 書込 | あり | 誤登録した残高照合記録を `expected_original` 検証付きで取消 |
| `entries` | 読取 | あり | 期間・種別・カテゴリ・サブカテゴリ・店舗・タグ・支払方法・要確認・金額範囲・キーワードで明細を検索 |
| `adjustments` | 読取 | あり | 残高照合の調整履歴を取得 |
| `report` | 読取 | あり | 月次収支・2 階層カテゴリ構成・日次/カテゴリ予算・未払い項目・前月比・テキスト月報を生成 |
| `simulate` | 読取 | あり | 1〜120 ヶ月の 3 パターン比較、目標期限逆算、最低貯蓄判定、独立年利シナリオ |
| `export_backup` | 読取 | あり | 完全バックアップ（Schema v3 `youyu-ledger-backup` JSON、`category_rules` 含む）を書き出し |
| `import_backup` | 書込 | あり | 事前検証のうえ v1/v2/v3 バックアップをアトミック復元（上書き時は `replace: true` 必須） |
| `describe` | 読取 | CLI/API | API バージョン・通貨単位・JSON Schema を出力 |
| `view` | 読取 | CLI/API | オフライン閲覧可能な月次スナップショット HTML を生成 |
| `web_ui` | ライフサイクル | MCP / CLI (`web`) | ローカル Web UI のオンデマンド起動・状態確認・停止（アイドル自動終了対応） |

</details>

---

## ドキュメント・テスト

- [PROJECT_GUIDE.md](PROJECT_GUIDE.md)：設計方針・2 台運用 SOP・計算不変条件・保守ガイド（中国語）
- [AGENTS.md](AGENTS.md)：AI エージェント向け操作リファレンス（中国語）
- [youyu-savings-spec.md](youyu-savings-spec.md)：v0.9 製品仕様書・受け入れ基準（中国語）
- [skills/youyu-ledger/](skills/youyu-ledger/SKILL.md)：Hermes Agent 用ポータブル Skill v2.0・分類辞書・返信テンプレート・導入スクリプト
- [tests/](tests/test_smart_bookkeeping.py)：51 件の自動ユニット／仕様受け入れ／スマート記帳／MCP／HTTP／セキュリティ／WAL テスト

## ロードマップ

- [x] **P0 完了**：6 つのレスポンシブ画面、SQLite WAL、v1/v2→v3 自動移行、過去月計画スナップショット、残高照合・取消、完全バックアップ復元
- [x] **スマート記帳・自動分類・多次元統計**：22 MCP ツール、2 階層分類と自己学習ルール、ゼロ設定 `bookkeeping_only` モード、多期間統計とカテゴリ別月次予算、オンデマンド Web UI 統計・フィルタ、Hermes Skill v2.0
- [ ] **P1 予定**：複数目標・複数シナリオ保存、段階的収支計画、独立運用資金プール、CSV エクスポート

## License

[MIT](LICENSE) © 2026 DeepZenGo
