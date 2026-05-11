# 🌐 Shopify 多语言 AI 翻译与 SEO 优化引擎

自动从 Shopify 拉取产品数据 → 免费 AI 翻译 → 可选 SEO 大词重写 → 写回 Shopify

## 📋 前置要求

- Python 3.10+（[下载](https://www.python.org/downloads/)）
- Shopify Admin API Access Token
- （可选）Gemini API Key：[免费申请](https://aistudio.google.com/apikey) — SEO 重写需要

---

## 🚀 快速开始

### 第一步：安装依赖

```bash
cd d:\个人文档\翻译软件
pip install -r requirements.txt
```

### 第二步：配置 `.env`

打开 `.env` 文件，填入 Gemini API Key（翻译无需任何 Key，SEO 重写才需要）：

```env
GEMINI_API_KEY=你的Gemini免费Key
```

### 第三步：运行

**方式 A：网页控制面板（推荐）**
提供精美的深色玻璃拟态可视化界面：
```bash
python app.py
```
然后打开浏览器访问：`http://localhost:8080`

**方式 B：纯命令行界面**
```bash
# 纯翻译模式（无需 Gemini Key）
python main.py --no-seo

# 翻译 + SEO 重写（需要 Gemini Key）
python main.py --seo

# 测试：只处理 3 个产品，启用 SEO
python main.py --seo --limit 3

# 只翻译西班牙语和法语
python main.py --no-seo --locales es,fr

# 演练模式（不写回 Shopify，用于测试）
python main.py --seo --limit 2 --dry-run
```

---

## 📁 项目结构

```
翻译软件/
├── .env                  ← 你的配置（不要提交到 Git）
├── .env.example          ← 配置模板
├── requirements.txt      ← Python 依赖
├── main.py               ← 命令行入口
├── app.py                ← Web 界面入口 (FastAPI)
├── engine.py             ← 核心翻译调度引擎
├── shopify_sync.py       ← Shopify GraphQL 读写
├── translator.py         ← 翻译引擎（Google/DeepL/MyMemory）
├── seo_optimizer.py      ← SEO 重写（Gemini/Groq）
├── config/
│   └── settings.py       ← 全局配置
├── utils/
│   ├── html_parser.py    ← HTML 标签保全工具
│   ├── rate_limiter.py   ← API 限流控制
│   └── retry.py          ← 重试装饰器
├── web/
│   ├── index.html        ← 网页控制面板前端
│   └── static/           ← 静态资源
└── logs/                 ← 运行日志（自动生成）
```

---

## 🆓 免费 API 资源

| 用途 | 工具 | 免费额度 | 申请地址 |
|------|------|----------|---------|
| **翻译（主力）** | Google Translate | 完全免费，无需 Key | — |
| **SEO 重写（主力）** | Gemini 2.0 Flash | 15次/分钟，免费 | [aistudio.google.com](https://aistudio.google.com) |
| **SEO 重写（备用）** | Groq Llama 3.3 | 14400次/天，免费 | [console.groq.com](https://console.groq.com) |

---

## ⚙️ 命令行参数说明

| 参数 | 说明 |
|------|------|
| `--seo` | 启用 SEO 大词重写 |
| `--no-seo` | 禁用 SEO，仅翻译 |
| `--locales es,fr` | 只处理指定语言 |
| `--product-ids 123,456` | 只翻译指定产品 ID |
| `--limit 10` | 最多处理10个产品（测试用）|
| `--skip-seo-ids 123` | 对指定产品跳过 SEO |
| `--dry-run` | 演练，不写回 Shopify |

---

## ❓ 常见问题

**Q: 翻译质量不好怎么办？**  
A: 默认使用 Google Translate，如需更高质量可在 `.env` 中填入 `DEEPL_API_KEY`（DeepL 免费版50万字符/月）

**Q: SEO 重写很慢？**  
A: Gemini 免费 API 限制 15次/分钟，每次重写间隔 4.5秒。约 900 个产品/小时

**Q: 某个语言翻译失败？**  
A: 查看 `logs/` 目录下的日志文件，失败的语言会保留原文不影响其他语言
