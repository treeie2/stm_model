---
name: wechat-fetch-research
description: 把微信公众号文章链接转成可结构化投研素材并沉淀到 JSON 数据库的工作流技能。适用场景：你给出一个或多个 mp.weixin.qq.com 链接，需要（1）用 linkreaderplugin（MCP）或备用抓取方式把正文落盘到 raw_material 文档；（2）从 raw_material 里识别提到的个股（映射到《全部个股.xls》）；（3）按《数据结构规范_v2》抽取每只个股在该文章中的 accidents/insights/key_metrics/target_valuation，并追加写入 stocks_master_*.json。
---

# wechat-fetch-research

## 快速开始（推荐工作流）

**输入**：微信公众号文章 URL（单篇或多篇）

**输出**：
- `raw_material/raw_material_YYYY-MM-DD.md`（原始正文沉淀）
- `data/stocks_master_YYYY-MM-DD.json`（按规范聚合后的结构化数据，可增量追加）

> 数据结构以 `references/数据结构规范_v2.md` 为准。

### Step 1：抓取公众号正文 → 写入 raw_material

优先使用 **MCP 的 linkreaderplugin**（通常能比直接抓网页更稳定）。

1. **确认 MCP 服务器与工具名**（每次环境不同，先查再用）：
   - `anygen-mcp-cli tool server list`
   - `anygen-mcp-cli tool list --server <server_name>`
   - `anygen-mcp-cli tool get <tool_name> --server <server_name>`

2. 抓取并落盘（脚本会把正文追加到 raw_material 文件，并记录 source URL）：
   - `python scripts/fetch_wechat_to_raw_material.py --url "<mp_url>" --out "raw_material/raw_material_2026-04-03.md" --mcp_server <server_name> --mcp_tool <tool_name>`

> **备用方案**：如果 MCP 不可用/没有配置，脚本会尝试 `get_web_page_contents` 等方式往往会失败（公众号反爬常见）。此时优先让用户补齐 MCP 配置，或手动把正文粘贴进 raw_material，再执行 Step 2。

### Step 2：从 raw_material 抽取个股结构化信息 → 追加写入 JSON

- `python scripts/extract_stocks_from_raw_material.py \
  --raw "raw_material/raw_material_2026-04-03.md" \
  --stock_xls "/home/user/workspace/upload/全部个股 (1).xls" \
  --out_json "data/stocks_master_2026-04-03.json" \
  --mode merge`

抽取规则（核心点）：
- **先识别个股**：从 raw_material 中抽取“候选个股名/代码” → 映射到《全部个股.xls》（代码+简称）。
- **再按文章维度抽字段**：对每篇文章、每只股票，抽取：
  - `accidents`：事件/催化剂/行业新闻（短句，超 60 字需压缩）
  - `insights`：投研观点/逻辑
  - `key_metrics`：量化指标/市占率/财务/产能等
  - `target_valuation`：估值/目标市值/空间/测算
- **结构化输出**：组织成 `stocks[].articles[]`，并按 `source`（URL）去重追加。

## 目录约定

建议在项目根目录使用如下结构（脚本默认会自动创建目录）：

- `raw_material/`：原始文章正文沉淀（Markdown）
- `data/`：结构化 JSON 输出

## 关键资源

- **数据结构规范**：`references/数据结构规范_v2.md`
- **脚本**：
  - `scripts/fetch_wechat_to_raw_material.py`：抓取公众号正文并追加 raw_material
  - `scripts/extract_stocks_from_raw_material.py`：LLM 抽取并合并到 stocks_master JSON

## 常见坑（务必看）

1. **MCP 未配置**：`anygen-mcp-cli tool server list` 返回空数组时，说明当前环境没有 MCP server；需要先配置 linkreaderplugin 服务器。
2. **公众号反爬**：直接抓 HTML 常失败或内容不全；优先走 linkreaderplugin。
3. **股票简称歧义**：抽取到的简称可能是同名词/简称重叠，脚本会优先用“代码”确定；只有简称时会给出置信度并尽量匹配。
4. **增量合并**：`--mode merge` 会保留既有 stocks 并追加新文章；同一 `source` 不重复写入。
