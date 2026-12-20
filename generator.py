#!/usr/bin/env python3
"""AI Radar Feeds generator (Python stdlib only).

Fetches curated AI sources (Trendshift, GitHub Trending, GitHub New Hot AI repos,
Hugging Face Daily Papers, official model blogs, engineering blogs, HN, Reddit),
deduplicates against state/seen.json, calls Magpie GLM-5.3-Flash for a structured
Chinese summary while preserving original content, and emits static RSS 2.0 XML
feeds, OPML, and a landing page under docs/ for GitHub Pages.
"""

from __future__ import annotations

import datetime as dt
import email.utils
import hashlib
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "sources.json"
STATE_PATH = ROOT / "state" / "seen.json"
DOCS_DIR = ROOT / "docs"

UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def now_utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def rfc822(ts: float | dt.datetime) -> str:
    if isinstance(ts, (int, float)):
        d = dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc)
    else:
        d = ts if ts.tzinfo else ts.replace(tzinfo=dt.timezone.utc)
    return email.utils.format_datetime(d)


def parse_date(raw: str | None) -> float:
    if not raw:
        return now_utc().timestamp()
    raw = raw.strip()
    try:
        d = email.utils.parsedate_to_datetime(raw)
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d"):
        try:
            d = dt.datetime.strptime(raw[:25], fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=dt.timezone.utc)
            return d.timestamp()
        except Exception:
            continue
    try:
        d = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=dt.timezone.utc)
        return d.timestamp()
    except Exception:
        return now_utc().timestamp()


def strip_html(text: str, max_len: int = 1200) -> str:
    if not text:
        return ""
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def http_get(url: str, timeout: int = 20, headers: dict[str, str] | None = None) -> str:
    h = {"User-Agent": UA, "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8"}
    if headers:
        h.update(headers)
    req = urllib.request.Request(url, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def item_guid(source_id: str, link: str, title: str) -> str:
    raw = f"{source_id}|{link.strip()}|{title.strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def fetch_trendshift_home(src: dict[str, Any]) -> list[dict[str, Any]]:
    raw = http_get(src["url"])
    # Extract repo cards around "Like owner/repo,"
    repos = list(dict.fromkeys(re.findall(r"Like ([\w\-\.]+/[\w\-\.]+),", raw)))
    items = []
    for repo in repos[: src.get("limit", 8)]:
        desc = ""
        # Try to locate short text snippet right before the Like button
        idx = raw.find(f"Like {repo},")
        if idx != -1:
            snippet = raw[max(0, idx - 900) : idx]
            clean = strip_html(snippet, 500)
            # Keep text after repo name if present
            if repo in clean:
                clean = clean.split(repo, 1)[-1].strip()
            desc = clean[:280]
        link = f"https://github.com/{repo}"
        items.append(
            {
                "guid": item_guid(src["id"], link, repo),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": repo,
                "link": link,
                "original_text": desc or f"Trendshift 实时上升仓库：{repo}",
                "published": now_utc().timestamp(),
            }
        )
    return items


def fetch_trendshift_signal(src: dict[str, Any]) -> list[dict[str, Any]]:
    raw = http_get(src["url"])
    # Pull signal post links and nearby text
    links = re.findall(r'href="(/signal/[^"]+)"', raw)
    seen = set()
    items = []
    for path in links:
        if path in seen:
            continue
        seen.add(path)
        full_url = f"https://trendshift.io{path}"
        idx = raw.find(path)
        snippet = strip_html(raw[idx : idx + 700], 320) if idx != -1 else path
        title = snippet[:110].strip() or f"Trendshift Signal {path.split('/')[-1]}"
        items.append(
            {
                "guid": item_guid(src["id"], full_url, title),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": title,
                "link": full_url,
                "original_text": snippet,
                "published": now_utc().timestamp(),
            }
        )
        if len(items) >= src.get("limit", 5):
            break
    return items


def fetch_github_trending(src: dict[str, Any]) -> list[dict[str, Any]]:
    raw = http_get(src["url"])
    articles = re.findall(r"<article[^>]*>(.*?)</article>", raw, re.S)
    items = []
    for art in articles[: src.get("limit", 8)]:
        m_repo = re.search(r'<h2[^>]*>.*?href="(/[^"/]+/[^"/]+)"', art, re.S)
        if not m_repo:
            continue
        repo = m_repo.group(1).strip("/")
        m_desc = re.search(r'<p[^>]*class="[^"]*col-9[^"]*"[^>]*>(.*?)</p>', art, re.S)
        desc = strip_html(m_desc.group(1), 400) if m_desc else ""
        m_lang = re.search(r'itemprop="programmingLanguage">([^<]+)<', art)
        lang = m_lang.group(1).strip() if m_lang else ""
        m_stars = re.search(r"([\d,]+\s+stars\s+(?:today|this week|this month))", art)
        stars = m_stars.group(1) if m_stars else ""
        meta = " · ".join(x for x in [lang, stars] if x)
        orig = f"{meta} — {desc}" if meta else desc
        link = f"https://github.com/{repo}"
        items.append(
            {
                "guid": item_guid(src["id"], link, repo),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": f"{repo}" + (f" ({meta})" if meta else ""),
                "link": link,
                "original_text": orig or repo,
                "published": now_utc().timestamp(),
            }
        )
    return items


def fetch_github_search(src: dict[str, Any]) -> list[dict[str, Any]]:
    thirty_days_ago = (now_utc() - dt.timedelta(days=30)).strftime("%Y-%m-%d")
    url = src["url"].replace("DAYS_AGO_30", thirty_days_ago)
    headers = {"Accept": "application/vnd.github+json"}
    gh_token = os.environ.get("GITHUB_TOKEN", "").strip()
    if gh_token:
        headers["Authorization"] = f"Bearer {gh_token}"
    data = json.loads(http_get(url, headers=headers))
    items = []
    for r in data.get("items", [])[: src.get("limit", 6)]:
        repo = r["full_name"]
        stars = r.get("stargazers_count", 0)
        lang = r.get("language") or ""
        created = (r.get("created_at") or "")[:10]
        desc = (r.get("description") or "").strip()
        meta = f"★{stars}" + (f" · {lang}" if lang else "") + f" · created {created}"
        link = r.get("html_url") or f"https://github.com/{repo}"
        items.append(
            {
                "guid": item_guid(src["id"], link, repo),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": f"{repo} (★{stars})",
                "link": link,
                "original_text": f"{meta} — {desc}",
                "published": parse_date(r.get("created_at")),
            }
        )
    return items


def fetch_hf_daily_papers(src: dict[str, Any]) -> list[dict[str, Any]]:
    data = json.loads(http_get(src["url"]))
    items = []
    for entry in data[: src.get("limit", 8)]:
        p = entry.get("paper") or {}
        pid = p.get("id") or ""
        title = re.sub(r"\s+", " ", (p.get("title") or "")).strip()
        up = p.get("upvotes", 0)
        summ = re.sub(r"\s+", " ", (p.get("summary") or "")).strip()[:800]
        if not pid or not title:
            continue
        link = f"https://huggingface.co/papers/{pid}"
        items.append(
            {
                "guid": item_guid(src["id"], link, pid),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": f"{title} (↑{up})",
                "link": link,
                "original_text": f"arXiv:{pid} · upvotes={up}\n{summ}",
                "published": parse_date(entry.get("publishedAt") or p.get("publishedAt")),
            }
        )
    return items


def fetch_rss_or_atom(src: dict[str, Any]) -> list[dict[str, Any]]:
    raw = http_get(src["url"], timeout=25)
    root = ET.fromstring(raw.encode("utf-8", errors="replace"))
    tag = root.tag.lower()
    items = []

    if tag.endswith("feed"):
        ns = {"a": "http://www.w3.org/2005/Atom"}
        entries = root.findall("a:entry", ns) or root.findall("entry")
        for e in entries[: src.get("limit", 4)]:
            title = strip_html(e.findtext("a:title", "", ns) or e.findtext("title", "") or "", 200)
            link_el = e.find("a:link[@rel='alternate']", ns)
            if link_el is None:
                link_el = e.find("a:link", ns)
            if link_el is None:
                link_el = e.find("link")
            link = (link_el.attrib.get("href") if link_el is not None else "") or ""
            if not link and link_el is not None and link_el.text:
                link = link_el.text.strip()
            body = (
                e.findtext("a:summary", "", ns)
                or e.findtext("a:content", "", ns)
                or e.findtext("summary", "")
                or e.findtext("content", "")
                or ""
            )
            pub = (
                e.findtext("a:published", "", ns)
                or e.findtext("a:updated", "", ns)
                or e.findtext("published", "")
                or e.findtext("updated", "")
            )
            if not title or not link:
                continue
            items.append(
                {
                    "guid": item_guid(src["id"], link, title),
                    "source_id": src["id"],
                    "source_name": src["name"],
                    "channel": src["channel"],
                    "title": title,
                    "link": link,
                    "original_text": strip_html(body, 900) or title,
                    "published": parse_date(pub),
                }
            )
    else:
        entries = root.findall(".//item")
        for e in entries[: src.get("limit", 4)]:
            title = strip_html(e.findtext("title") or "", 200)
            link = (e.findtext("link") or "").strip()
            desc = e.findtext("description") or ""
            # Check content:encoded if description is tiny
            for child in e:
                if child.tag.endswith("encoded") and (child.text or "") and len(child.text) > len(desc):
                    desc = child.text
            pub = e.findtext("pubDate") or e.findtext("{http://purl.org/dc/elements/1.1/}date")
            if not title or not link:
                continue
            items.append(
                {
                    "guid": item_guid(src["id"], link, title),
                    "source_id": src["id"],
                    "source_name": src["name"],
                    "channel": src["channel"],
                    "title": title,
                    "link": link,
                    "original_text": strip_html(desc, 900) or title,
                    "published": parse_date(pub),
                }
            )
    return items


def fetch_hellogithub_api(src: dict[str, Any]) -> list[dict[str, Any]]:
    data = json.loads(http_get(src["url"]))
    items = []
    for r in (data.get("data") or [])[: src.get("limit", 4)]:
        repo = (r.get("full_name") or "").strip()
        if not repo:
            continue
        title = (r.get("title") or repo).strip()
        summ = (r.get("summary") or "").strip()
        lang = (r.get("primary_lang") or "").strip()
        stars = r.get("stars_str") or r.get("stars") or ""
        link = f"https://github.com/{repo}"
        meta = " · ".join(x for x in [f"★{stars}" if stars else "", lang] if x)
        items.append(
            {
                "guid": item_guid(src["id"], link, repo),
                "source_id": src["id"],
                "source_name": src["name"],
                "channel": src["channel"],
                "title": f"{repo}" + (f" ({meta})" if meta else ""),
                "link": link,
                "original_text": f"{title}\n{summ}".strip(),
                "published": parse_date(r.get("updated_at") or r.get("published_at")),
            }
        )
    return items


FETCHERS = {
    "trendshift_html": fetch_trendshift_home,
    "trendshift_signal": fetch_trendshift_signal,
    "github_trending": fetch_github_trending,
    "github_search": fetch_github_search,
    "hf_daily_papers": fetch_hf_daily_papers,
    "hellogithub_api": fetch_hellogithub_api,
    "rss": fetch_rss_or_atom,
}


def summarize_with_glm(item: dict[str, Any]) -> str:
    api_base = os.environ.get("MAGPIE_API_BASE", "http://127.0.0.1:3425/v1").rstrip("/")
    api_key = os.environ.get("MAGPIE_API_KEY", "").strip()
    model = os.environ.get("MAGPIE_MODEL", "zcode/GLM-5.3-Flash")

    prompt = (
        f"来源：{item['source_name']}\n"
        f"标题：{item['title']}\n"
        f"链接：{item['link']}\n"
        f"原文内容：{item['original_text'][:1000]}\n\n"
        "请用简洁、客观、高信息密度的中文输出 3 行导读（严格按下面格式，不要多余寒暄）：\n"
        "- **意义**：一句话说明这件事/项目的核心意义或为什么值得关注。\n"
        "- **做了什么**：一句话概括主要内容、技术方案或改动点。\n"
        "- **用途**：一句话说明适用场景、怎么用或最值得谁关注。\n"
        "注意：严格基于上面提供的内容，不要编造未提及的数字或功能。"
    )
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": "你是克制、精准的 AI 技术情报编辑。只输出 3 条要点（意义 / 做了什么 / 用途），每条不超过 60 字。",
            },
            {"role": "user", "content": prompt},
        ],
        "max_tokens": 1800,
        "temperature": 0.2,
        "reasoning_effort": "low",
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    req = urllib.request.Request(
        f"{api_base}/chat/completions",
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="replace"))
    msg = data["choices"][0]["message"]
    content = (msg.get("content") or "").strip()
    # Never leak raw chain-of-thought into public RSS feeds
    if "意义" not in content:
        return ""
    return content


def summary_to_html(md_text: str) -> str:
    lines = []
    for line in md_text.splitlines():
        s = line.strip()
        if not s:
            continue
        s = html.escape(s)
        s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
        s = re.sub(r"^-+\s*", "", s)
        lines.append(f"<p style='margin:4px 0'>{s}</p>")
    return "\n".join(lines) if lines else f"<p>{html.escape(md_text)}</p>"


def build_item_html(item: dict[str, Any]) -> str:
    ai_block = ""
    if item.get("ai_summary"):
        ai_block = (
            "<div style='background:#f4f6fb;border-left:4px solid #4f46e5;padding:10px 14px;"
            "border-radius:6px;margin-bottom:12px;'>"
            "<div style='font-size:12px;font-weight:700;color:#4f46e5;margin-bottom:6px;'>"
            "🤖 GLM-5.3-Flash 导读</div>"
            f"{summary_to_html(item['ai_summary'])}"
            "</div>"
        )
    orig_text = html.escape(item.get("original_text") or "")
    src_name = html.escape(item.get("source_name") or "")
    link = html.escape(item.get("link") or "")
    orig_block = (
        "<div style='font-size:13px;color:#374151;line-height:1.6;'>"
        f"<p style='margin:0 0 6px'><strong>原文保留</strong>（来源：{src_name}）· "
        f"<a href='{link}'>查看原文 ↗</a></p>"
        f"<p style='margin:0'>{orig_text}</p>"
        "</div>"
    )
    return ai_block + orig_block


def xml_escape(s: str) -> str:
    return (
        s.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def write_rss(path: Path, title: str, link: str, description: str, items: list[dict[str, Any]]) -> None:
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom">',
        "  <channel>",
        f"    <title>{xml_escape(title)}</title>",
        f"    <link>{xml_escape(link)}</link>",
        f"    <description>{xml_escape(description)}</description>",
        "    <language>zh-CN</language>",
        f"    <lastBuildDate>{rfc822(now_utc())}</lastBuildDate>",
        f'    <atom:link href="{xml_escape(link)}" rel="self" type="application/rss+xml" />',
    ]
    for it in items:
        full_title = f"[{it['source_name']}] {it['title']}"
        desc_html = build_item_html(it)
        lines += [
            "    <item>",
            f"      <title>{xml_escape(full_title)}</title>",
            f"      <link>{xml_escape(it['link'])}</link>",
            f'      <guid isPermaLink="false">{xml_escape(it["guid"])}</guid>',
            f"      <pubDate>{rfc822(it.get('published', now_utc().timestamp()))}</pubDate>",
            f"      <description><![CDATA[{desc_html}]]></description>",
            "    </item>",
        ]
    lines += ["  </channel>", "</rss>", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_opml(path: Path, cfg: dict[str, Any]) -> None:
    base = cfg["site"]["base_url"].rstrip("/")
    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<opml version="2.0">',
        "  <head>",
        f"    <title>{xml_escape(cfg['site']['title'])}</title>",
        "  </head>",
        "  <body>",
        '    <outline text="AI Radar (GLM-5.3-Flash)" title="AI Radar (GLM-5.3-Flash)">',
    ]
    for ch_id, ch in cfg["channels"].items():
        url = f"{base}/{ch_id}.xml"
        lines.append(
            f'      <outline type="rss" text="{xml_escape(ch["title"])}" title="{xml_escape(ch["title"])}" xmlUrl="{xml_escape(url)}" htmlUrl="{xml_escape(base + "/")}" />'
        )
    lines.append(
        f'      <outline type="rss" text="AI Radar · 全部汇总" title="AI Radar · 全部汇总" xmlUrl="{xml_escape(base + "/all-in-one.xml")}" htmlUrl="{xml_escape(base + "/")}" />'
    )
    lines += ["    </outline>", "  </body>", "</opml>", ""]
    path.write_text("\n".join(lines), encoding="utf-8")


def write_index_html(path: Path, cfg: dict[str, Any], stats: dict[str, Any], channel_counts: dict[str, int]) -> None:
    base = cfg["site"]["base_url"].rstrip("/")
    cards = []
    for ch_id, ch in cfg["channels"].items():
        url = f"{base}/{ch_id}.xml"
        cnt = channel_counts.get(ch_id, 0)
        cards.append(
            f"""
      <div class="card">
        <div class="card-head">
          <h2>{html.escape(ch['title'])}</h2>
          <span class="badge">{cnt} 条</span>
        </div>
        <p>{html.escape(ch['description'])}</p>
        <div class="actions">
          <a class="btn" href="{html.escape(ch_id)}.xml">打开 XML</a>
          <code>{html.escape(url)}</code>
        </div>
      </div>"""
        )
    cards.append(
        f"""
      <div class="card accent">
        <div class="card-head">
          <h2>AI Radar · 全部汇总</h2>
          <span class="badge">{channel_counts.get('all-in-one', 0)} 条</span>
        </div>
        <p>上述三个频道的精选合集，适合单一时间线速览。</p>
        <div class="actions">
          <a class="btn" href="all-in-one.xml">打开 XML</a>
          <code>{html.escape(base + '/all-in-one.xml')}</code>
        </div>
      </div>"""
    )
    updated = stats["updated_at"]
    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width,initial-scale=1" />
  <title>{html.escape(cfg['site']['title'])}</title>
  <style>
    :root {{ color-scheme: dark; }}
    body {{
      margin: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
      background: #0b0d12; color: #e5e7eb; line-height: 1.6;
    }}
    main {{ max-width: 920px; margin: 0 auto; padding: 48px 20px; }}
    h1 {{ font-size: 28px; margin: 0 0 8px; letter-spacing: -0.02em; }}
    .sub {{ color: #9ca3af; margin: 0 0 28px; font-size: 15px; }}
    .meta {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 28px; font-size: 13px; color: #9ca3af; }}
    .pill {{ background: #141821; border: 1px solid #262c3a; padding: 6px 12px; border-radius: 999px; }}
    .grid {{ display: grid; gap: 16px; }}
    .card {{
      background: #11151d; border: 1px solid #232a38; border-radius: 14px; padding: 20px;
    }}
    .card.accent {{ border-color: #4f46e5; }}
    .card-head {{ display: flex; justify-content: space-between; align-items: center; gap: 12px; }}
    .card h2 {{ margin: 0; font-size: 18px; }}
    .badge {{ background: #1e293b; color: #93c5fd; font-size: 12px; padding: 3px 10px; border-radius: 999px; }}
    .card p {{ color: #9ca3af; font-size: 14px; margin: 8px 0 14px; }}
    .actions {{ display: flex; flex-wrap: wrap; align-items: center; gap: 10px; }}
    .btn {{
      background: #4f46e5; color: #fff; text-decoration: none; font-size: 13px;
      padding: 6px 12px; border-radius: 8px; font-weight: 600;
    }}
    code {{
      background: #0b0d12; border: 1px solid #232a38; padding: 5px 10px; border-radius: 8px;
      font-size: 12px; color: #cbd5e1; word-break: break-all;
    }}
    footer {{ margin-top: 32px; font-size: 13px; color: #6b7280; }}
    footer a {{ color: #93c5fd; }}
  </style>
</head>
<body>
  <main>
    <h1>AI Radar Feeds</h1>
    <p class="sub">{html.escape(cfg['site']['description'])}</p>
    <div class="meta">
      <span class="pill">最后更新：{html.escape(updated)}</span>
      <span class="pill">本轮新增：{stats['new_items']} 条</span>
      <span class="pill">已 AI 导读：{stats['summarized']} 条</span>
      <span class="pill">成功源：{stats['sources_ok']} / {stats['sources_total']}</span>
      <a class="pill" style="color:#93c5fd;text-decoration:none" href="subscriptions.opml">下载 OPML</a>
    </div>
    <div class="grid">
      {''.join(cards)}
    </div>
    <footer>
      由 N100 定时抓取 + <code>zcode/GLM-5.3-Flash</code> 增量导读（保留原文）·
      源码：<a href="https://github.com/dongmingzjj/ai-radar-feeds">dongmingzjj/ai-radar-feeds</a>
    </footer>
  </main>
</body>
</html>
"""
    path.write_text(page, encoding="utf-8")


def main() -> int:
    cfg = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    DOCS_DIR.mkdir(parents=True, exist_ok=True)

    state: dict[str, dict[str, Any]] = {}
    if STATE_PATH.exists():
        try:
            state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            state = {}

    skip_llm = os.environ.get("SKIP_LLM", "").strip() == "1"
    max_sum = int(os.environ.get("MAX_SUMMARIZE", cfg["site"].get("max_summarize_per_run", 35)))
    max_per_ch = int(cfg["site"].get("max_items_per_channel", 60))

    sources_ok = 0
    new_items: list[dict[str, Any]] = []
    errors: list[str] = []

    for src in cfg["sources"]:
        fn = FETCHERS.get(src["type"])
        if not fn:
            errors.append(f"{src['id']}: unknown type {src['type']}")
            continue
        try:
            fetched = fn(src)
            sources_ok += 1
            added = 0
            for it in fetched:
                g = it["guid"]
                if g not in state:
                    state[g] = it
                    new_items.append(it)
                    added += 1
            print(f"[SRC] {src['id']}: fetched={len(fetched)}, new={added}", flush=True)
        except Exception as e:
            errors.append(f"{src['id']}: {e}")
            print(f"[WARN] {src['id']}: {e}", flush=True)

    # Sort pending summaries newest first
    pending = [v for v in state.values() if not v.get("ai_summary")]
    pending.sort(key=lambda x: x.get("published", 0), reverse=True)

    summarized = 0
    if not skip_llm:
        for it in pending[:max_sum]:
            try:
                t0 = time.time()
                summ = summarize_with_glm(it)
                if summ:
                    it["ai_summary"] = summ
                    summarized += 1
                    print(
                        f"[LLM] ({summarized}/{min(len(pending), max_sum)}) "
                        f"{it['source_name']} | {it['title'][:50]} ({time.time() - t0:.1f}s)",
                        flush=True,
                    )
            except Exception as e:
                print(f"[LLM_ERR] {it['source_name']} | {it['title'][:40]}: {e}", flush=True)

    # Prune state to keep file lean (newest 300 items per channel)
    kept: dict[str, dict[str, Any]] = {}
    for ch_id in cfg["channels"]:
        ch_items = [v for v in state.values() if v.get("channel") == ch_id]
        ch_items.sort(key=lambda x: x.get("published", 0), reverse=True)
        for v in ch_items[:200]:
            kept[v["guid"]] = v

    STATE_PATH.write_text(json.dumps(kept, ensure_ascii=False, indent=2), encoding="utf-8")

    base = cfg["site"]["base_url"].rstrip("/")
    channel_counts: dict[str, int] = {}
    for ch_id, ch in cfg["channels"].items():
        ch_items = [v for v in kept.values() if v.get("channel") == ch_id]
        ch_items.sort(key=lambda x: x.get("published", 0), reverse=True)
        ch_items = ch_items[:max_per_ch]
        channel_counts[ch_id] = len(ch_items)
        write_rss(
            DOCS_DIR / f"{ch_id}.xml",
            ch["title"],
            f"{base}/{ch_id}.xml",
            ch["description"],
            ch_items,
        )

    all_items = sorted(kept.values(), key=lambda x: x.get("published", 0), reverse=True)[:100]
    channel_counts["all-in-one"] = len(all_items)
    write_rss(
        DOCS_DIR / "all-in-one.xml",
        f"{cfg['site']['title']} · 全部汇总",
        f"{base}/all-in-one.xml",
        cfg["site"]["description"],
        all_items,
    )
    write_opml(DOCS_DIR / "subscriptions.opml", cfg)

    stats = {
        "updated_at": now_utc().strftime("%Y-%m-%d %H:%M UTC"),
        "new_items": len(new_items),
        "summarized": summarized,
        "pending_unsummarized": max(0, len(pending) - summarized),
        "sources_ok": sources_ok,
        "sources_total": len(cfg["sources"]),
        "errors": errors,
    }
    (DOCS_DIR / "status.json").write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")
    write_index_html(DOCS_DIR / "index.html", cfg, stats, channel_counts)
    print(f"[DONE] {json.dumps(stats, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
