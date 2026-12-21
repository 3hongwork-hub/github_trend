#!/usr/bin/env python3
"""Fetch GeekNews RSS feed, summarize weekly top topics via Gemini API, and publish to github_trend."""

import datetime
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

RSS_URLS = [
    "https://news.hada.io/rss/news",
    "https://bsky.app/profile/news.hada.io/rss",
]

KST = datetime.timezone(datetime.timedelta(hours=9))


def strip_html(text: str) -> str:
    text = html.unescape(text or "")
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fetch_rss_items(limit: int = 25) -> list[dict]:
    headers = {"User-Agent": "Mozilla/5.0 (compatible; GitHubTrendBot/1.0)"}
    for url in RSS_URLS:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
            items = []
            # Handle Atom (<entry>) and RSS (<item>)
            ns = {"atom": "http://www.w3.org/2005/Atom"}
            entries = root.findall(".//atom:entry", ns)
            if entries:
                for entry in entries[:limit]:
                    title_el = entry.find("atom:title", ns)
                    link_el = entry.find("atom:link", ns)
                    content_el = entry.find("atom:content", ns)
                    if content_el is None:
                        content_el = entry.find("atom:summary", ns)
                    updated_el = entry.find("atom:updated", ns)
                    if updated_el is None:
                        updated_el = entry.find("atom:published", ns)
                    items.append({
                        "title": strip_html(title_el.text if title_el is not None else ""),
                        "link": link_el.attrib.get("href", "") if link_el is not None else "",
                        "summary": strip_html(content_el.text if content_el is not None else "")[:500],
                        "published": (updated_el.text if updated_el is not None else "")[:10],
                    })
            else:
                for item in root.findall(".//item")[:limit]:
                    title_el = item.find("title")
                    link_el = item.find("link")
                    desc_el = item.find("description")
                    pub_el = item.find("pubDate")
                    items.append({
                        "title": strip_html(title_el.text if title_el is not None else ""),
                        "link": (link_el.text if link_el is not None else "").strip(),
                        "summary": strip_html(desc_el.text if desc_el is not None else "")[:500],
                        "published": (pub_el.text if pub_el is not None else "").strip(),
                    })
            if items:
                print(f"Fetched {len(items)} items from {url}")
                return items
        except Exception as exc:
            print(f"Warning: failed to fetch {url}: {exc}", file=sys.stderr)
    raise RuntimeError("Failed to fetch GeekNews RSS from all sources.")


def discover_gemini_endpoints(api_key: str) -> list[str]:
    preferred = [
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-flash-latest:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-pro-latest:generateContent",
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent",
    ]
    skip_keywords = (
        "tts", "image", "audio", "embedding", "aqa", "imagen", "veo",
        "robotics", "computer-use", "deep-research", "nano-banana",
    )
    try:
        req = urllib.request.Request(
            f"https://generativelanguage.googleapis.com/v1beta/models?key={api_key}"
        )
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        candidates = []
        for m in data.get("models", []):
            name = m.get("name", "")
            lower = name.lower()
            methods = m.get("supportedGenerationMethods", [])
            if "generateContent" not in methods or "gemini" not in lower:
                continue
            if any(bad in lower for bad in skip_keywords):
                continue

            # Score models: prefer newest stable flash/pro models first
            if "flash-latest" in lower:
                score = 0
            elif "gemini-3" in lower and "flash" in lower:
                score = 1
            elif "gemini-3" in lower and "pro" in lower:
                score = 2
            elif "gemini-3" in lower:
                score = 3
            elif "pro-latest" in lower:
                score = 4
            elif "flash" in lower and "lite" not in lower:
                score = 5
            elif "pro" in lower:
                score = 6
            else:
                score = 10
            candidates.append((score, f"https://generativelanguage.googleapis.com/v1beta/{name}:generateContent"))

        candidates.sort(key=lambda x: x[0])
        urls = [u for _, u in candidates]
        for p in preferred:
            if p not in urls:
                urls.append(p)
        print(f"Discovered {len(urls)} candidate Gemini endpoints")
        return urls
    except Exception as exc:
        print(f"Model discovery warning: {exc}", file=sys.stderr)
        return preferred


def call_gemini(api_key: str, prompt: str) -> dict:
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0.4,
        },
    }
    body_bytes = json.dumps(payload).encode("utf-8")
    last_err = None
    for endpoint in discover_gemini_endpoints(api_key):
        url = f"{endpoint}?key={api_key}"
        req = urllib.request.Request(
            url,
            data=body_bytes,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                result = json.loads(resp.read().decode("utf-8"))
            text = result["candidates"][0]["content"]["parts"][0]["text"]
            return json.loads(text)
        except Exception as exc:
            last_err = exc
            print(f"Endpoint {endpoint} failed: {exc}", file=sys.stderr)
    raise RuntimeError(f"All Gemini endpoints failed. Last error: {last_err}")


def build_prompt(today_str: str, week_label: str, items: list[dict]) -> str:
    items_json = json.dumps(items, ensure_ascii=False, indent=2)
    return f"""당신은 한국 개발자 기술 블로그 'GitHub Trend & Tech Insights'의 수석 테크 에디터입니다.
오늘 날짜는 {today_str} ({week_label})입니다.
아래는 최근 GeekNews(news.hada.io) RSS에서 수집한 주요 토픽 목록입니다:

{items_json}

이 토픽들을 주제별(예: AI 에이전트/모델, 인프라/보안, 개발자 툴체인/언어, 엔지니어링 문화/커리어 등)로 묶어 깊이 있고 실무적인 주간 기술 브리핑 JSON을 작성하세요.

반드시 아래 JSON 스키마만 반환하세요:
{{
  "title": "📰 [주간 긱뉴스 브리핑] {week_label}: 핵심 키워드 3~4개 요약 제목",
  "description": "한 문단 요약 (120~180자)",
  "tags": ["GeekNews", "태그2", "태그3", "태그4", "개발트렌드"],
  "readme_summary": "README 목록에 들어갈 1~2문장 핵심 요약",
  "body_markdown": "전체 마크다운 본문 (Front Matter 제외, # H1 제목 제외)"
}}

작성 규칙:
1. `body_markdown` 상단에 인용구 메타 박스 작성:
   > **작성일**: {today_str}  
   > **출처/참고**: [GeekNews (news.hada.io)](https://news.hada.io/)  
   > **태그**: `#GeekNews` ...
2. `## 📌 목차` 아래에 1~5 또는 1~6개의 섹션 링크(`[1. 💡 서론: ...](#section-1)` 등)를 넣고, 본문 각 `##` 헤딩 끝에 반드시 `{{: #section-N }}`을 붙이세요. 소제목 `### 2.1 ... {{: #section-2-1 }}`도 동일하게 명시 ID를 붙이세요.
3. 절대 `## 2. 🤖 1. 제목`처럼 번호를 중복 표기하지 마세요.
4. 각 토픽의 원문 링크나 GeekNews 링크를 자연스럽게 포함하고, 개발자 관점의 실무 인사이트와 결론(액션 플랜)을 포함하세요.
"""


def update_readme(readme_path: str, filename: str, date_str: str, data: dict) -> None:
    with open(readme_path, "r", encoding="utf-8") as f:
        content = f.read()

    # 1. Update total count and latest date in summary table
    count_match = re.search(r"\*\*(\d+)편\*\*", content)
    if count_match:
        new_count = int(count_match.group(1)) + 1
        content = re.sub(r"\*\*\d+편\*\*", f"**{new_count}편**", content, count=1)

    dt = datetime.date.fromisoformat(date_str)
    kr_date = f"{dt.year}년 {dt.month:02d}월 {dt.day:02d}일"
    content = re.sub(
        r"\*\*\d{4}년 \d{1,2}월 \d{1,2}일\*\*",
        f"**{kr_date}**",
        content,
        count=1,
    )

    # 2. Renumber existing list items (### N. -> ### N+1.)
    def bump_num(match: re.Match) -> str:
        return f"### {int(match.group(1)) + 1}. "

    content = re.sub(r"^### (\d+)\. ", bump_num, content, flags=re.MULTILINE)

    # 3. Insert new item #1 right after "## 📝 전체 포스팅 목록 (최신순)"
    tags_md = " ".join(f"`{t.lstrip('#')}`" for t in data["tags"])
    new_entry = (
        f"### 1. 📰 [{data['title'].lstrip('📰 ').strip()}](posts/{filename})\n"
        f"- **발행일**: {date_str} | **태그**: {tags_md}\n"
        f"- **핵심 요약**: {data['readme_summary']}\n"
    )
    marker = "## 📝 전체 포스팅 목록 (최신순)\n\n"
    if marker in content:
        content = content.replace(marker, marker + new_entry + "\n", 1)

    # 4. Add filename to directory tree under posts/
    tree_marker = "├── posts/\n"
    if tree_marker in content:
        content = content.replace(tree_marker, f"{tree_marker}│   ├── {filename}\n", 1)

    with open(readme_path, "w", encoding="utf-8") as f:
        f.write(content)


def main() -> int:
    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        print("Error: GEMINI_API_KEY environment variable is not set.", file=sys.stderr)
        return 1

    now_kst = datetime.datetime.now(KST)
    date_str = now_kst.strftime("%Y-%m-%d")
    week_of_month = (now_kst.day - 1) // 7 + 1
    week_label = f"{now_kst.year}년 {now_kst.month}월 {week_of_month}주차"

    # Skip if a post for today already exists
    for existing in os.listdir("_posts"):
        if existing.startswith(date_str) and "geeknews" in existing:
            print(f"Post for {date_str} already exists ({existing}). Skipping.")
            return 0

    filename = f"{date_str}-geeknews-weekly-trends.md"
    items = fetch_rss_items(limit=25)
    prompt = build_prompt(date_str, week_label, items)
    data = call_gemini(api_key, prompt)

    title_escaped = data["title"].replace('"', '\\"')
    desc_escaped = data["description"].replace('"', '\\"')
    front_matter = (
        "---\n"
        "layout: post\n"
        f'title: "{title_escaped}"\n'
        f'description: "{desc_escaped}"\n'
        f"date: {date_str}\n"
        "categories: [GeekNews, Weekly, Trends]\n"
        "---\n\n"
    )
    full_markdown = front_matter + data["body_markdown"].strip() + "\n"

    for folder in ("_posts", "posts"):
        os.makedirs(folder, exist_ok=True)
        out_path = os.path.join(folder, filename)
        with open(out_path, "w", encoding="utf-8") as f:
            f.write(full_markdown)
        print(f"Wrote {out_path}")

    update_readme("README.md", filename, date_str, data)
    print("Updated README.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
