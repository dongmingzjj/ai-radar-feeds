# AI Radar Feeds

精选 AI 一手信源与趋势仓库的 **RSS 订阅源集合**（含 `trendshift.io`、GitHub Trending、近 30 天新热 AI 仓、Hugging Face Daily Papers、模型官方博客与一线工程博客）。

每条更新都会：
1. **保留原文**（标题、链接、原始摘要与来源信息）；
2. **附 `GLM-5.3-Flash` 中文结构化导读**（意义 / 做了什么 / 用途）。

## 订阅地址（GitHub Pages）

- 落地页：<https://dongmingzjj.github.io/ai-radar-feeds/>
- 趋势仓库：`<https://dongmingzjj.github.io/ai-radar-feeds/trending-repos.xml>`
- 论文与模型：`<https://dongmingzjj.github.io/ai-radar-feeds/papers-models.xml>`
- 工程与一手博客：`<https://dongmingzjj.github.io/ai-radar-feeds/ai-engineering.xml>`
- 全部汇总：`<https://dongmingzjj.github.io/ai-radar-feeds/all-in-one.xml>`
- OPML 批量导入：`<https://dongmingzjj.github.io/ai-radar-feeds/subscriptions.opml>`

## 运行方式

纯 Python 标准库实现（零第三方依赖），由 N100 定时任务调用本机 Magpie 网关（`zcode/GLM-5.3-Flash`）增量生成并推送：

```bash
MAGPIE_API_BASE=http://127.0.0.1:3425/v1 \
MAGPIE_API_KEY=<your-magpie-key> \
MAGPIE_MODEL=zcode/GLM-5.3-Flash \
python3 generator.py
```

### 环境变量
- `MAGPIE_API_BASE`：OpenAI 兼容网关地址（默认 `http://127.0.0.1:3425/v1`）
- `MAGPIE_API_KEY`：网关 Key（可选）
- `MAGPIE_MODEL`：默认 `zcode/GLM-5.3-Flash`
- `MAX_SUMMARIZE`：单次最多调用 LLM 导读的新条目数（默认 `35`）
- `SKIP_LLM`：设为 `1` 时仅抓取更新，不调用模型
