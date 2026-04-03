#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Streamlit web interface for wechat-fetch-research skill."""

import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pandas as pd
import streamlit as st
from openai import OpenAI

st.set_page_config(
    page_title="微信公众号投研素材提取",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded"
)

# ---------------------------
# Session State Initialization
# ---------------------------

if "api_key" not in st.session_state:
    st.session_state.api_key = ""
if "model" not in st.session_state:
    st.session_state.model = "gpt-4.1-mini"
if "stock_map" not in st.session_state:
    st.session_state.stock_map = None
if "code_to_name" not in st.session_state:
    st.session_state.code_to_name = {}
if "name_to_code" not in st.session_state:
    st.session_state.name_to_code = {}
if "raw_material" not in st.session_state:
    st.session_state.raw_material = ""
if "extracted_data" not in st.session_state:
    st.session_state.extracted_data = None

# ---------------------------
# Utility Functions
# ---------------------------

def board_from_code(code_digits: str) -> str:
    if code_digits.startswith("6"):
        return "SH"
    return "SZ"


def normalize_url(url: str) -> str:
    return url.replace("\\_", "_")


def compress_accident(s: str, limit: int = 60) -> str:
    s = re.sub(r"^[\s\d一二三四五六七八九十]+[、\.．)]\s*", "", s.strip())
    s = re.sub(r"[#【】]", "", s)
    s = re.sub(r"\s+", " ", s)
    if len(s) <= limit:
        return s
    return s[:40].rstrip() + "..."


def load_stock_map(xls_path: str) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Return (code_digits->name, name->code_digits)."""
    try:
        df = pd.read_excel(xls_path)
        df = df[["股票代码", "股票简称"]].dropna()

        code_to_name = {}
        name_to_code = {}

        for _, r in df.iterrows():
            code_raw = str(r["股票代码"]).strip()
            name = str(r["股票简称"]).strip()
            if not code_raw or not name:
                continue
            m = re.match(r"^(\d{6})\.(SZ|SH)$", code_raw)
            if m:
                code = m.group(1)
                code_to_name[code] = name
                name_to_code.setdefault(name, code)

        return code_to_name, name_to_code
    except Exception as e:
        st.error(f"加载股票映射文件失败: {e}")
        return {}, {}


def ensure_stock_base(code: str, name: str) -> Dict[str, Any]:
    return {
        "name": name,
        "code": code,
        "board": board_from_code(code),
        "industry": "",
        "concepts": [],
        "products": [],
        "core_business": [],
        "industry_position": [],
        "chain": [],
        "partners": [],
        "mention_count": 0,
        "articles": [],
    }


# ---------------------------
# LLM Functions
# ---------------------------

def llm_json(client: OpenAI, model: str, system: str, user: str) -> Any:
    resp = client.chat.completions.create(
        model=model,
        messages=[
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        temperature=0,
    )
    txt = resp.choices[0].message.content.strip()
    txt = re.sub(r"^```json\s*", "", txt)
    txt = re.sub(r"```\s*$", "", txt)
    return json.loads(txt)


SYSTEM_IDENTIFY = (
    "你是中文金融研报信息抽取助手。任务：从公众号文章正文中识别提到的A股个股名称/代码。\n"
    "约束：\n"
    "- 只输出 JSON（不要解释、不要 markdown）。\n"
    "- 若不确定，宁可不输出。\n"
    "- 允许输出 name 或 code（6位数字），能给 code 优先给 code。\n"
    "输出格式示例：{\"stocks\":[{\"name\":\"新雷能\",\"code\":\"300593\"}]}"
)

SYSTEM_EXTRACT = (
    "你是中文金融研报结构化抽取助手。\n"
    "你会收到：\n"
    "1) 一篇公众号文章（可能包含多只股票内容）\n"
    "2) 需要抽取的股票列表（已经映射到代码）\n"
    "请为每只股票生成一条 article 记录，字段必须符合下列 JSON Schema：\n"
    "{\n"
    "  \"items\": [\n"
    "    {\n"
    "      \"code\": \"6位数字\",\n"
    "      \"name\": \"股票简称\",\n"
    "      \"article\": {\n"
    "        \"title\": \"文章标题（尽量从文中提取/概括，不要空）\",\n"
    "        \"date\": \"YYYY-MM-DD\",\n"
    "        \"source\": \"文章链接\",\n"
    "        \"accidents\": [\"事件/催化剂/行业新闻（短句）\"],\n"
    "        \"insights\": [\"投研观点/逻辑（可长文本）\"],\n"
    "        \"key_metrics\": [\"关键指标/量化信息\"],\n"
    "        \"target_valuation\": [\"估值/目标市值/空间测算\"]\n"
    "      }\n"
    "    }\n"
    "  ]\n"
    "}\n"
    "抽取规则：\n"
    "- accidents：只写事实事件，不写推理；单条尽量<=60字。\n"
    "- insights：保留原文或忠实改写，允许较长。\n"
    "- key_metrics：只放指标/数字/市占率/产能/价格/财务等。\n"
    "- target_valuation：估值、目标价/目标市值、空间测算等。\n"
    "- 如果某字段无信息，输出空数组 []（不要 null）。\n"
    "- 只输出 JSON，不要解释。"
)


def identify_stocks_in_article(client: OpenAI, model: str, article_text: str) -> List[Dict[str, str]]:
    user = f"文章正文如下（用三引号包裹）：\n\n'''\n{article_text}\n'''"
    try:
        obj = llm_json(client, model, SYSTEM_IDENTIFY, user)
        stocks = obj.get("stocks", []) if isinstance(obj, dict) else []
        out = []
        for s in stocks:
            if not isinstance(s, dict):
                continue
            name = str(s.get("name", "")).strip()
            code = str(s.get("code", "")).strip()
            if code and re.fullmatch(r"\d{6}", code):
                out.append({"code": code, "name": name})
            elif name:
                out.append({"code": "", "name": name})
        return out
    except Exception as e:
        st.error(f"识别股票失败: {e}")
        return []


def extract_items(client: OpenAI, model: str, article_text: str, article_url: str, article_date: str, mapped_stocks: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    stock_lines = "\n".join([f"- {s['name']} ({s['code']})" for s in mapped_stocks])
    user = (
        f"股票列表：\n{stock_lines}\n\n"
        f"文章链接：{article_url}\n"
        f"文章日期：{article_date}\n\n"
        f"正文如下（三引号包裹）：\n\n'''\n{article_text}\n'''"
    )
    try:
        obj = llm_json(client, model, SYSTEM_EXTRACT, user)
        items = obj.get("items", []) if isinstance(obj, dict) else []
        return items if isinstance(items, list) else []
    except Exception as e:
        st.error(f"提取结构化信息失败: {e}")
        return []


def merge_into_master(master: Dict[str, Any], items: List[Dict[str, Any]]):
    stocks = master.setdefault("stocks", [])
    by_code = {s.get("code"): s for s in stocks if isinstance(s, dict) and s.get("code")}

    for it in items:
        if not isinstance(it, dict):
            continue
        code = str(it.get("code", "")).strip()
        name = str(it.get("name", "")).strip()
        art = it.get("article", {})
        if not (re.fullmatch(r"\d{6}", code) and isinstance(art, dict)):
            continue

        s = by_code.get(code)
        if not s:
            s = ensure_stock_base(code, name or code)
            stocks.append(s)
            by_code[code] = s

        src = normalize_url(str(art.get("source", "")).strip())
        if not src:
            continue
        existing_sources = {a.get("source") for a in s.get("articles", []) if isinstance(a, dict)}
        if src in existing_sources:
            continue

        for k in ["accidents", "insights", "key_metrics", "target_valuation"]:
            v = art.get(k, [])
            if not isinstance(v, list):
                v = []
            if k == "accidents":
                v = [compress_accident(str(x)) for x in v if str(x).strip()]
            else:
                v = [str(x).strip() for x in v if str(x).strip()]
            art[k] = v

        art["source"] = src
        art["date"] = str(art.get("date") or "").strip() or datetime.now().strftime("%Y-%m-%d")
        art["title"] = str(art.get("title") or "").strip()

        s.setdefault("articles", []).append(
            {
                "title": art["title"],
                "date": art["date"],
                "source": art["source"],
                "accidents": art["accidents"],
                "insights": art["insights"],
                "key_metrics": art["key_metrics"],
                "target_valuation": art["target_valuation"],
            }
        )
        s["mention_count"] = len(s.get("articles", []))


# ---------------------------
# Main UI
# ---------------------------

def main():
    st.title("📊 微信公众号投研素材提取")
    st.markdown("---")

    # Sidebar Configuration
    with st.sidebar:
        st.header("⚙️ 配置")

        # OpenAI API Configuration
        st.subheader("OpenAI API")
        api_key = st.text_input("API Key", type="password", value=st.session_state.api_key)
        model = st.text_input("Model", value=st.session_state.model)
        
        if api_key:
            st.session_state.api_key = api_key
        if model:
            st.session_state.model = model

        # Stock Mapping File
        st.subheader("股票映射文件")
        stock_file = st.file_uploader("上传 全部个股.xls", type=["xls", "xlsx"])
        
        if stock_file:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".xlsx") as tmp:
                tmp.write(stock_file.getvalue())
                tmp_path = tmp.name
            
            try:
                code_to_name, name_to_code = load_stock_map(tmp_path)
                st.session_state.code_to_name = code_to_name
                st.session_state.name_to_code = name_to_code
                st.session_state.stock_map = stock_file.name
                st.success(f"✅ 成功加载 {len(code_to_name)} 只股票")
                os.unlink(tmp_path)
            except Exception as e:
                st.error(f"❌ 加载失败: {e}")

        st.markdown("---")
        st.markdown("### 📋 使用说明")
        st.markdown("""
        1. 配置 OpenAI API Key
        2. 上传股票映射文件
        3. 输入微信公众号文章链接
        4. 点击"提取投研素材"
        5. 查看并下载结果
        """)

    # Main Content
    if not st.session_state.api_key:
        st.warning("⚠️ 请在左侧配置 OpenAI API Key")
        st.info("API Key 将用于调用 LLM 进行股票识别和信息提取")
        return

    if not st.session_state.code_to_name:
        st.warning("⚠️ 请在左侧上传股票映射文件 (全部个股.xls)")
        return

    # Article Input
    st.header("📝 文章输入")
    
    article_url = st.text_input("微信公众号文章链接", placeholder="https://mp.weixin.qq.com/s/...")
    article_date = st.date_input("文章日期", value=datetime.now())
    
    col1, col2 = st.columns([3, 1])
    with col1:
        article_content = st.text_area(
            "文章正文（如果无法自动抓取，请手动粘贴）",
            height=300,
            placeholder="请粘贴微信公众号文章正文..."
        )
    
    with col2:
        st.markdown("### 💡 提示")
        st.markdown("""
        - 支持多个链接批量处理
        - 文章正文可选填
        - 系统会自动识别股票
        - 提取结构化投研信息
        """)

    # Process Button
    if st.button("🚀 提取投研素材", type="primary", use_container_width=True):
        if not article_url:
            st.error("❌ 请输入文章链接")
            return
        
        if not article_content:
            st.warning("⚠️ 未提供文章正文，提取效果可能受影响")

        with st.spinner("正在处理..."):
            try:
                client = OpenAI(api_key=st.session_state.api_key)
                
                # Step 1: Identify stocks
                st.info("🔍 步骤 1/2: 识别文章中的股票...")
                candidates = identify_stocks_in_article(client, st.session_state.model, article_content or "")
                
                if not candidates:
                    st.warning("⚠️ 未识别到任何股票，请检查文章内容")
                    return
                
                # Map stocks
                mapped = []
                for c in candidates:
                    code = c.get("code", "")
                    name = c.get("name", "")
                    
                    if code and code in st.session_state.code_to_name:
                        mapped.append({"code": code, "name": st.session_state.code_to_name[code]})
                    elif name and name in st.session_state.name_to_code:
                        mapped.append({"code": st.session_state.name_to_code[name], "name": name})
                
                # Deduplicate
                uniq = {}
                for s in mapped:
                    uniq[s["code"]] = s
                mapped = list(uniq.values())
                
                if not mapped:
                    st.warning("⚠️ 识别到的股票未在映射表中找到")
                    return
                
                st.success(f"✅ 识别到 {len(mapped)} 只股票: {', '.join([s['name'] for s in mapped])}")
                
                # Step 2: Extract structured info
                st.info("📊 步骤 2/2: 提取结构化投研信息...")
                items = extract_items(
                    client, 
                    st.session_state.model, 
                    article_content or "",
                    article_url,
                    article_date.strftime("%Y-%m-%d"),
                    mapped
                )
                
                if not items:
                    st.warning("⚠️ 未能提取到结构化信息")
                    return
                
                # Merge into master
                master = {"stocks": []}
                merge_into_master(master, items)
                
                st.session_state.extracted_data = master
                st.success(f"✅ 成功提取 {len(items)} 条记录")
                
            except Exception as e:
                st.error(f"❌ 处理失败: {e}")
                return

    # Display Results
    if st.session_state.extracted_data:
        st.header("📊 提取结果")
        
        master = st.session_state.extracted_data
        stocks = master.get("stocks", [])
        
        if stocks:
            for stock in stocks:
                with st.expander(f"📈 {stock['name']} ({stock['code']})", expanded=True):
                    st.markdown(f"**交易所**: {stock['board']}")
                    st.markdown(f"**提及次数**: {stock['mention_count']}")
                    
                    articles = stock.get("articles", [])
                    if articles:
                        st.markdown(f"**文章数**: {len(articles)}")
                        
                        for i, article in enumerate(articles, 1):
                            st.markdown(f"---")
                            st.markdown(f"**文章 {i}**")
                            st.markdown(f"- **标题**: {article.get('title', 'N/A')}")
                            st.markdown(f"- **日期**: {article.get('date', 'N/A')}")
                            st.markdown(f"- **链接**: [{article.get('source', 'N/A')}]({article.get('source', '#')})")
                            
                            if article.get('accidents'):
                                st.markdown(f"- **催化剂/事件**:")
                                for acc in article['accidents']:
                                    st.markdown(f"  - {acc}")
                            
                            if article.get('insights'):
                                st.markdown(f"- **投资洞察**:")
                                for ins in article['insights']:
                                    st.markdown(f"  - {ins}")
                            
                            if article.get('key_metrics'):
                                st.markdown(f"- **关键指标**:")
                                for km in article['key_metrics']:
                                    st.markdown(f"  - {km}")
                            
                            if article.get('target_valuation'):
                                st.markdown(f"- **目标估值**:")
                                for tv in article['target_valuation']:
                                    st.markdown(f"  - {tv}")
        
        # Download buttons
        st.markdown("---")
        col1, col2 = st.columns(2)
        
        with col1:
            json_str = json.dumps(master, ensure_ascii=False, indent=2)
            st.download_button(
                label="📥 下载 JSON",
                data=json_str,
                file_name=f"stocks_master_{datetime.now().strftime('%Y-%m-%d')}.json",
                mime="application/json"
            )
        
        with col2:
            # Create DataFrame for Excel export
            rows = []
            for stock in stocks:
                for article in stock.get('articles', []):
                    rows.append({
                        "股票代码": stock['code'],
                        "股票名称": stock['name'],
                        "交易所": stock['board'],
                        "文章标题": article.get('title', ''),
                        "文章日期": article.get('date', ''),
                        "文章链接": article.get('source', ''),
                        "催化剂/事件": '; '.join(article.get('accidents', [])),
                        "投资洞察": '; '.join(article.get('insights', [])),
                        "关键指标": '; '.join(article.get('key_metrics', [])),
                        "目标估值": '; '.join(article.get('target_valuation', []))
                    })
            
            if rows:
                df = pd.DataFrame(rows)
                st.download_button(
                    label="📥 下载 Excel",
                    data=df.to_excel(index=False, engine='openpyxl'),
                    file_name=f"stocks_master_{datetime.now().strftime('%Y-%m-%d')}.xlsx",
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                )


if __name__ == "__main__":
    main()
