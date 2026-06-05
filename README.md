# 🌐 Shopify 多语言翻译与可选 SEO 优化工具

自动从 Shopify 拉取内容 → 多引擎翻译 → 可选 SEO 重写 → 安全写回 Shopify

## 📋 前置要求

- Python 3.10+（[下载](https://www.python.org/downloads/)）
- Shopify Admin API Access Token
- Web 控制面板首次打开时创建的管理密码（至少 8 位）
- （可选）OpenAI / Gemini / Groq API Key — SEO 重写需要，额度与计费以各服务商控制台为准

---

## 🚀 快速开始

### 第一步：安装依赖

```bash
cd d:\个人文档\翻译软件
python -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
```

### 第二步：配置 `.env`

基于 `.env.example` 配置可选 AI Key。管理密码可在首次打开网页面板时创建，之后也可在“系统配置”中修改；在店铺管理中录入的 Shopify token 将加密保存在本机 `data/` 下：

```env
SHOPIFY_API_VERSION=2026-04
GEMINI_API_KEY=你的可选GeminiKey
OPENAI_API_KEY=你的可选OpenAIKey
OPENAI_MODEL=gpt-5.2
SEO_AI_PROVIDER=auto
ENABLE_SEO_REWRITE=false
```

旧版本写在 `.env` 或 `data/stores.json` 中的店铺 token 会在启动时迁移为加密存储；请保留 `data/.credential_key`，否则无法解密已有凭据。

### 第三步：运行

**方式 A：网页控制面板（推荐）**
提供精美的深色玻璃拟态可视化界面：
```bash
.\.venv\Scripts\python app.py
```
然后打开浏览器访问：`http://localhost:8080`。首次进入会引导你创建管理密码；服务默认只监听本机地址。

**方式 B：纯命令行界面**
```bash
# 默认纯翻译模式（无需 Gemini Key，也不会调用 SEO 引擎）
.\.venv\Scripts\python main.py

# 翻译 + SEO 重写（需要 Gemini Key）
.\.venv\Scripts\python main.py --seo

# 测试：只处理 3 个产品，启用 SEO
.\.venv\Scripts\python main.py --seo --limit 3

# 只翻译西班牙语和法语
.\.venv\Scripts\python main.py --locales es,fr

# 演练模式（不写回 Shopify，用于测试）
.\.venv\Scripts\python main.py --limit 2 --dry-run

# 已有译文也需要重新翻译时显式覆盖
.\.venv\Scripts\python main.py --force-translate --locales es,fr
```

---

## 📁 项目结构

```
翻译软件/
├── .env                  ← 你的配置（不要提交到 Git）
├── .env.example          ← 配置模板
├── requirements.txt      ← Python 依赖
├── requirements-build.txt ← 打包依赖
├── main.py               ← 命令行入口
├── app.py                ← Web 界面入口 (FastAPI)
├── engine.py             ← 核心翻译调度引擎
├── database.py           ← 任务历史与日志
├── translation_memory.py ← 翻译记忆库
├── shopify_sync.py       ← Shopify GraphQL 读写
├── translator.py         ← 翻译引擎（Google/DeepL/MyMemory）
├── seo_optimizer.py      ← SEO 重写（OpenAI/Gemini/Groq + SEO词库）
├── seo_glossary.py       ← SEO 词库（本机 JSON）
├── config/
│   └── settings.py       ← 全局配置
├── utils/
│   ├── html_parser.py    ← HTML 标签保全工具
│   ├── crypto.py         ← 店铺凭据加密
│   ├── rate_limiter.py   ← API 限流控制
│   └── retry.py          ← 重试装饰器
├── web/
│   ├── index.html        ← 网页控制面板前端
│   └── static/           ← 静态资源
├── tests/                ← 安全与正确性回归测试
├── data/                 ← 本机加密凭据/数据库（不要提交）
└── logs/                 ← 运行日志（自动生成）
```

---

## 🌐 外部服务

| 用途 | 工具 | 说明 |
|------|------|------|
| **翻译（主力）** | Google Translate (`deep-translator`) | 无需项目 API Key，可用性受第三方服务影响 |
| **翻译（可选）** | DeepL API | 填写 `DEEPL_API_KEY` 后优先使用，额度以账户计划为准 |
| **SEO 重写（推荐）** | OpenAI Responses API (`openai`) | 填写 `OPENAI_API_KEY` 后可用；`OPENAI_MODEL` 默认 `gpt-5.2`，可在面板修改 |
| **SEO 重写（备用）** | Gemini 3.5 Flash (`google-genai`) | 填写 `GEMINI_API_KEY` 后可用；额度与计费以 Google 控制台为准 |
| **SEO 重写（备用）** | Groq Llama 3.3 | 填写 `GROQ_API_KEY` 后可用；额度与限制以 Groq 控制台为准 |
| **SEO 词库** | 本机 `data/seo_glossary.json` | 面板可维护核心词、品牌词、修饰词、禁用词；SEO 重写会优先参考词库 |

---

## ⚙️ 命令行参数说明

| 参数 | 说明 |
|------|------|
| `--seo` | 启用 SEO 大词重写 |
| `--no-seo` | 兼容旧脚本的显式纯翻译参数；当前默认已为仅翻译 |
| `--locales es,fr` | 只处理指定语言 |
| `--product-ids 123,456` | 只翻译指定产品 ID |
| `--limit 10` | 最多处理10个产品（测试用）|
| `--skip-seo-ids 123` | 对指定产品跳过 SEO |
| `--dry-run` | 演练，不写回 Shopify |
| `--force-translate` | 覆盖 Shopify 中已有且未过期的译文；默认会跳过这些内容 |

---

## ❓ 常见问题

**Q: 翻译质量不好怎么办？**

A: 默认使用 Google Translate，如需更高质量可在 `.env` 中填入 `DEEPL_API_KEY`；可用额度以你的 DeepL 账户计划为准。

**Q: SEO 重写很慢或产生费用？**

A: 可在系统配置中选择 `auto/openai/gemini/groq`。`auto` 会按 OpenAI → Gemini → Groq 的顺序尝试。延迟、额度和价格以对应服务商控制台为准。

**Q: SEO 词库有什么用？**

A: 在面板的“SEO 词库”中维护目标市场核心词、品牌词、修饰词和禁用词。启用 SEO 重写后，AI 会优先使用词库中的可用词，并避免禁用词；任务报告会记录本次实际使用的 SEO 词。

**Q: 某个语言翻译失败？**

A: 查看 `logs/` 目录下的日志文件。若所有翻译提供方都失败，该语言会标记失败且不会把原文误写为译文。

**Q: 为什么任务被提示已有任务运行中？**

A: 为避免同一个店铺同时发生两批写回导致覆盖冲突，Web 面板同一时间只允许该店铺运行一个任务；等待结束或停止当前任务后再启动下一批。

---

## 📦 生成 Windows 程序

```bash
.\.venv\Scripts\python -m pip install -r requirements-build.txt
.\.venv\Scripts\python build_exe.py
```

生成的程序位于 `dist\ShopifyAI-Translator.exe`。双击运行后会在后台启动并自动打开本机管理面板，不再保留命令行窗口；`.env`、加密店铺凭据、任务历史、翻译记忆和诊断日志会保存在程序所在目录下，请将该目录作为整体备份。

面板中的历史任务支持下载 CSV 报告；对于失败、停止或程序异常退出中断的任务，可点击“续跑”。续跑仍遵守增量翻译规则，已有效写入的译文默认不会重复覆盖。

如需以后台服务方式启动而不自动打开浏览器，可在启动前设置 `TRANSLATOR_OPEN_BROWSER=false`。

程序已经运行时再次双击，会直接打开现有面板而不会重复占用 `8080` 端口；如果该端口被其他程序占用，会弹出明确提示。使用完毕可点击面板右上角的“退出软件”，有运行中任务时会要求先停止任务。排错日志位于 `logs\web-panel.log`。
