"""Rotating public learning sources. No credentials or publishing code."""
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlencode, urlsplit

import requests

CATALOG = json.loads(Path(__file__).with_name("channel_sources.json").read_text())


def rotation(topic, round_index):
    sources = CATALOG[topic]
    start = (date.today().toordinal() + round_index) * 4
    return [sources[(start + i) % len(sources)] for i in range(4)]


def open_issues(repo, fetch):
    endpoint = f"https://api.github.com/repos/{repo}/issues?labels=good+first+issue&state=open"
    rows = json.loads(fetch(endpoint))
    if not isinstance(rows, list):
        return []
    return [f"https://github.com/{repo}/issues/{r['number']}" for r in rows
            if isinstance(r, dict) and r.get("state") == "open" and "pull_request" not in r
            and not r.get("locked") and type(r.get("number")) is int and r["number"] > 0]


def public_datasets(author, fetch):
    query = urlencode({"author": author, "sort": "downloads", "limit": 30})
    rows = json.loads(fetch("https://huggingface.co/api/datasets?" + query))
    if not isinstance(rows, list):
        return []
    links = []
    for row in rows:
        if not isinstance(row, dict) or any(row.get(k) for k in ("private", "disabled", "gated")):
            continue
        name = row.get("id")
        if not isinstance(name, str) or not re.fullmatch(re.escape(author) + r"/[\w.-]+", name):
            continue
        if re.search(r"nsfw|adult|toxic|malware|jailbreak|exploit|porn|hate|uncensored", name, re.I):
            continue
        if not any(str(t).startswith("task_categories:") for t in (row.get("tags") or [])):
            continue
        links.append("https://huggingface.co/datasets/" + name)
    return links


def recent_article(url):
    # A recent submission may point at an old story. Check the publisher's date.
    with requests.get(url, stream=True, timeout=(3, 6), allow_redirects=False) as response:
        if response.status_code != 200 or "text/html" not in response.headers.get("Content-Type", ""):
            return False
        head = next(response.iter_content(131072), b"").decode("utf-8", "ignore")
    for stamp in re.findall(r'(?:article:published_time|datePublished)[^<>]{1,80}?(\d{4}-\d{2}-\d{2})', head, re.I):
        try:
            return 0 <= (date.today() - date.fromisoformat(stamp)).days < 7
        except ValueError:
            continue
    return False


def publisher_news(round_index, fetch, pattern):
    # One shared index query for all publishers instead of polling 100 websites.
    terms = ("AI", "OpenAI", "Anthropic", "machine learning", "Gemini", "LLM")
    query = urlencode({"query": terms[round_index % len(terms)], "tags": "story",
                       "hitsPerPage": 500, "page": (round_index // len(terms)) % 2})
    data = json.loads(fetch("https://hn.algolia.com/api/v1/search_by_date?" + query))
    if not isinstance(data, dict):
        return []
    candidates = {}
    for row in data.get("hits") or []:
        if not isinstance(row, dict) or not re.search(pattern, str(row.get("title")), re.I):
            continue
        url = row.get("url")
        if not isinstance(url, str) or not re.fullmatch(r"https://[\w.-]+/[^\s<>\\%#]+", url):
            continue
        domain = urlsplit(url).netloc.removeprefix("www.")
        if domain in CATALOG["news"]:
            candidates.setdefault(domain, url.split("?")[0])
    links = []
    for url in list(candidates.values())[:6]:
        try:
            if recent_article(url):
                links.append(url)
        except requests.RequestException:
            continue
    return links


def projects(topic, round_index):
    selected = rotation(topic, round_index)
    if topic == "memes":
        return selected
    return ["https://github.com/" + repo for repo in selected]
