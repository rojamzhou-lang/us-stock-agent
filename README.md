# 📈 美股每日 AI 投研决策 Agent（零收费依赖整合版）

本项目整合了两个开源金融 Agent 项目的核心优势，专为**美股每日盘后自动分析**设计，**100% 零付费数据依赖**：

- 吸收 [**ZhuLinsen/daily_stock_analysis**](https://github.com/ZhuLinsen/daily_stock_analysis)：
  - 「决策仪表盘」结构化输出（操作评级、0-100 评分、理想买点/二次支撑/止损/目标位、盈亏比、交易纪律检查清单、空仓/持仓分场景建议）
  - **硬性交易纪律护栏**（5 日乖离率 `>5%` 或 `RSI(14)>75` 自动触发防追高降级、财报窗口期前 7 天仓位上限锁定、VIX 高波动仓位压降）
  - SQLite 历史决策记忆（自动回溯上次分析价与建议并计算至今涨跌）
  - GitHub Actions 零服务器定时运行 + 美股休市日自动跳过 + 免费多渠道推送
- 吸收 [**TauricResearch/TradingAgents**](https://github.com/TauricResearch/TradingAgents)：
  - 多角色分工架构：**宏观策略师** + **技术与量化分析师** + **基本面与 SEC 文件分析师** + **新闻与舆情分析师**
  - **多空研究辩论 (Bull vs Bear Debate)** + **风控总监与投资组合经理**终审
  - 全程强制附带可追溯的编号引用索引 `[S1], [S2]...`

---

## 📊 在哪里查看每日报告

每次 GitHub Actions 运行成功后，可以通过以下 **4 个入口**直接查看报告：

1. **🌐 在线 HTML 可视化看板（GitHub Pages）**：  
   https://rojamzhou-lang.github.io/us-stock-agent/ （每天跑完自动更新，手机/电脑直接点击渲染，无需下载）。
2. **仓库 `Issues` 标签页**：工作流默认会自动发一条当日完整中文分析报告 Issue（Watch 本仓库即可收邮件/GitHub App 推送）。
3. **仓库最新报告直达**：打开仓库中的 **[reports/latest.md](reports/latest.md)**（或按日期归档 `reports/YYYY-MM-DD/daily_report.md`）。
4. **Actions 运行摘要与 HTML 压缩包**：打开 `Actions → Daily US Stock Analysis → 点击某次运行`：
   - 页面正中 **Summary** 区域会直接渲染决策仪表盘表格；
   - 页面底部 **Artifacts** 可下载 `daily_report.html` 在浏览器打开可视化深色看板。

---

## 🏗️ 整合架构

```text
  [100% 免费美股数据源]
   ├── Yahoo Finance (yfinance): 1年OHLCV、期权Put/Call与IV、分析师一致预期、财报日历、11大SPDR板块ETF
   ├── SEC EDGAR 公开API: CIK映射、10-K/10-Q/8-K 最新公告、XBRL 营收/净利润/现金/负债核验（无需Key）
   ├── FRED 公开CSV: FEDFUNDS利率、CPI同比、失业率、10Y-2Y利差（无需Key）
   └── 免费新闻与舆情: Yahoo News + Google News RSS + SEC 8-K + 尽力抓取 Reddit/StockTwits
            │
            ▼
  [多智能体协同管道 (--mode deep | --mode quick | --no-llm)]
   ├── 宏观策略师 (Macro Strategist) ──► 大盘风险偏好与板块轮动研判
   ├── 3位专家分析师 (Technical / Fundamentals+SEC / News+Sentiment)
   ├── 多空首席研究员辩论 (Bull vs Bear, 可配置 DEBATE_ROUNDS)
   └── 风控总监 & 决策仪表盘合成 ──► 确定性风控护栏 (Guardrails) ──► SQLite 记忆持久化
            │
            ▼
  [多格式输出与免费推送]
   ├── reports/YYYY-MM-DD/daily_report.md (+ latest.md)
   ├── reports/YYYY-MM-DD/daily_report.html (+ latest.html，零外部CDN单文件看板)
   ├── reports/YYYY-MM-DD/daily_report.json
   └── GitHub Step Summary / 飞书 / 企业微信 / Telegram / Discord / 邮件 / GitHub Issue
```

---

## 💡 零收费说明（重要）

1. **零付费数据源**：完全不依赖 Tushare Pro、Polygon、Alpha Vantage 付费版、SerpAPI、Tavily 等收费数据接口。所有行情、SEC 财报、FRED 宏观、Google News RSS 均开箱即用。
2. **关于 Gemini AI 订阅与 API Key**：
   - **消费级网页端订阅**（如 Google AI Pro / Gemini 网页版会员）与 **Gemini Developer API** 属于两套独立体系。
   - 你可以前往 [Google AI Studio](https://aistudio.google.com/apikey) 申请免费的 `GEMINI_API_KEY`（无需绑定昂贵商业订阅即可获得免费开发配额）。
   - 本项目使用最新的 `google-genai` SDK **Interactions API**（默认主模型 `gemini-4-hydrogen`，快速专家模型 `gemini-3.5-flash-lite`）。
   - 如果暂时未配置 `GEMINI_API_KEY`、配额耗尽或使用 `--no-llm`，系统会**无缝使用内置纯本地量化规则引擎**，依然输出完整 Markdown / HTML / JSON 报告、狙击点位、风控护栏与引用索引，**绝不报错中断**。
   - 同时可选兼容 Ollama 本地免费模型或 Groq / OpenRouter 免费层（配置 `OPENAI_BASE_URL` + `OPENAI_MODEL`）。

---

## 🚀 方式一：GitHub Actions 零成本云端自动运行（推荐）

无需个人服务器，利用 GitHub Actions 免费额度在每个美股交易日收盘后自动运行：

1. 将本项目推送到你的 GitHub 仓库（建议设为 Private 私有仓库以保存个人自选股与历史库）。
2. 打开仓库 `Settings` → `Secrets and variables` → `Actions`：
   - **Secrets**（点击 `New repository secret`）：
     - `STOCK_LIST`: 你的美股自选股，例如 `NVDA,AAPL,MSFT,GOOGL,AMZN,META,TSLA`
     - `GEMINI_API_KEY`: 从 Google AI Studio 获取的免费 API Key（留空则自动使用本地量化引擎）
     - 可选免费通知 Secret：`FEISHU_WEBHOOK_URL`、`WECHAT_WEBHOOK_URL`、`TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`、`DISCORD_WEBHOOK_URL` 等
   - **Variables**（可选，点击 `Variables` 标签）：
     - `ANALYSIS_MODE`: `deep`（默认）或 `quick`（单股仅 1 次主模型调用，更省免费额度）
     - `NOTIFY_GITHUB_ISSUE`: 设为 `true` 可每天自动发一条 GitHub Issue 报告通知
3. 进入仓库 `Actions` 标签页启用 Workflow，可随时点击 `Daily US Stock Analysis` → `Run workflow` 手动试跑一次。
4. 默认每个工作日 `UTC 22:00`（美东收盘后 / 北京时间次日 `06:00`）自动触发，程序会依据 `America/New_York` 时区自动跳过周末及所有 NYSE 法定节假日（含元旦、马丁路德金日、总统日、耶稣受难日、阵亡将士纪念日、六月节、独立日、劳动节、感恩节、圣诞节）。

---

## 💻 方式二：本地运行

```bash
# 1. 创建虚拟环境并安装依赖（Python >= 3.11）
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# 2. 复制环境变量配置
cp .env.example .env
# 按需编辑 .env 中的 STOCK_LIST 与 GEMINI_API_KEY

# 3. 运行分析
python main.py --stocks NVDA,AAPL,MSFT --mode deep

# 4. 省配额快速模式
python main.py --stocks NVDA,AAPL,MSFT,GOOGL,AMZN --mode quick

# 5. 零 API Key 纯本地量化引擎试跑（节假日强制运行）
python main.py --stocks NVDA,AAPL --no-llm --force

# 6. 检查今日是否为美股常规交易日
python main.py --check-trading-day
```

---

## 📁 目录结构

```text
├── .github/workflows/daily_us_stock_analysis.yml  # GitHub Actions 定时工作流
├── main.py                                        # 根入口
├── us_stock_agent/
│   ├── calendar_us.py                             # NYSE 节假日与交易日历
│   ├── config.py                                  # 环境变量与配置管理
│   ├── models.py                                  # Pydantic v2 数据模型
│   ├── storage.py                                 # SQLite 历史决策记忆
│   ├── data/                                      # 100% 免费数据源（yfinance / SEC EDGAR / FRED / RSS）
│   ├── llm/                                       # Gemini Interactions API & OpenAI 兼容客户端
│   ├── agents/                                    # 多角色调度、风控护栏、零LLM量化兜底引擎
│   ├── reporting/                                 # Markdown / 零CDN HTML / JSON 报告生成
│   └── notifications/                             # GitHub Summary / 飞书 / 企微 / TG / Discord / 邮件
└── tests/                                         # 单元测试与离线端到端测试
```
