"""Find resources from public sources. Preview by default, publish with --post."""
import argparse
import json
import math
import os
import re
import history
import data_lessons
import channel_sources
import sys
import time
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from itertools import zip_longest
from datetime import date
from email.utils import parsedate_to_datetime
from functools import lru_cache
from html import unescape
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit

import requests
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent
TOPICS = (
    "news", "ai-and-ml", "jobs-and-collaboration", "memes", "python",
    "data-science", "data-engineering", "computer-vision", "ai-agents",
    "large-language-models", "datasets", "resources",
)
TAGS = "https://www.freecodecamp.org/news/tag/"
MASTERY = "https://machinelearningmastery.com/feed/"
FREECODE = "https://www.freecodecamp.org/news/tag/artificial-intelligence/rss/"
HF = "https://huggingface.co/blog/feed.xml"
AI_NEWS_TITLE = (r"\b(?:AI|artificial intelligence|machine learning|deep learning|neural networks?|"
                 r"LLMs?|chatbots?|OpenAI|ChatGPT|Anthropic|Claude|Gemini|DeepMind|Grok|"
                 r"Copilot|GPT|generative models?|language models?|DeepSeek)\b")
# Match titles, not the full article or its navigation links.
FEEDS = {
    "news": (["https://techcrunch.com/category/artificial-intelligence/feed/",
              "https://openai.com/news/rss.xml",
              "https://arstechnica.com/ai/feed/",
              "https://www.wired.com/feed/tag/ai/latest/rss",
              "https://blog.google/technology/ai/rss/"], ""),
    "ai-and-ml": ([TAGS + "machine-learning/rss/", TAGS + "deep-learning/rss/"],
                  r"machine learning|deep learning|neural|training|distillation|classification|regression|cnns|unsupervised"),
    "python": (["https://realpython.com/atom.xml"], r"python|django|pandas|fastapi"),
    "data-science": ([TAGS + "data-analysis/rss/", TAGS + "data-science/rss/", "https://www.kdnuggets.com/feed"],
                     r"data science|statistics|pandas|visualization|data analy|numpy|sql|dataset|ggplot|boxplot"),
    "data-engineering": (["https://airflow.apache.org/blog/index.xml", "https://www.databricks.com/feed"],
                         r"airflow|spark|kafka|streaming|pipeline|warehouse|etl|lakehouse|data engineering"),
    "computer-vision": (["https://learnopencv.com/feed/", "https://blog.roboflow.com/rss/"],
                        r"vision|image|detection|annotation|camera|segmentation|opencv|yolo|tracking|video"),
    "ai-agents": ([FREECODE, HF, MASTERY], r"agent|langchain|langgraph|crewai|\bmcp\b"),
    "large-language-models": (["https://sebastianraschka.com/rss_feed.xml", HF],
                              r"\bllms?\b|language model|transformer|fine.tun|tokeniz|gpt|llama|qwen"),
    "resources": ([MASTERY, FREECODE, TAGS + "deep-learning/rss/"],
                  r"course|tutorial|beginner|guide|roadmap|learn|from scratch|explained|how to build"),
}
GREENHOUSE = "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs"
ISSUES = "https://api.github.com/repos/pytorch/pytorch/issues?labels=good%20first%20issue&state=open"
KAGGLE = "https://api.kaggle.com/v1/datasets/list?search=machine+learning&sortBy=updated"


@lru_cache(maxsize=32)
def fetch(url):
    response = requests.get(url, timeout=15)
    response.raise_for_status()
    return response.content


def publication_day(value):
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        try:
            return parsedate_to_datetime(value).date()
        except (TypeError, ValueError, OverflowError):
            return None


def feed_links(url, pattern, news):
    root = ET.fromstring(fetch(url))
    domain = urlsplit(url).hostname.removeprefix("www.").removeprefix("blog.")
    matches = []
    for row in root.findall(".//item") or root.findall("{*}entry"):
        title = " ".join((row.findtext("{*}title") or "").split())
        if not title or re.search(r"sponsored|advertorial|podcast|webinar|marketing|visibility|deliverability|\bseo\b", title, re.I):
            continue
        hits = re.findall(pattern, title, re.I) if pattern else [title]
        if not hits:
            continue
        day = publication_day(row.findtext("pubDate") or row.findtext("{*}published")
                              or row.findtext("{*}updated"))
        if day and day > date.today():
            continue
        if news and (not day or (date.today() - day).days >= 7):
            continue
        for link in row.findall("{*}link"):
            if link.get("rel", "alternate") != "alternate":
                continue
            target = (link.get("href") or link.text or "").strip()
            if not re.fullmatch(r"https://[A-Za-z0-9.-]+/[^\s<>\\]+", target):
                continue
            host = urlsplit(target).hostname
            if host == domain or host.endswith("." + domain):
                matches.append((day or date.min, len(hits), target))
                break
    return [url for _, _, url in sorted(matches, reverse=True)]


def api_links(url):
    data = json.loads(fetch(url))
    if url == GREENHOUSE and not isinstance(data, dict):
        raise ValueError("Expected a jobs object")
    rows = data.get("jobs") if url == GREENHOUSE else data
    if not isinstance(rows, list):
        raise ValueError("Expected a list")
    links = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if url == KAGGLE or url.startswith(KAGGLE + "&"):
            ref = row.get("ref") or row.get("refNullable")
            if isinstance(ref, str) and re.fullmatch(r"[\w-]+/[\w-]+", ref):
                links.append("https://www.kaggle.com/datasets/" + ref)
        elif url == GREENHOUSE:
            job = row.get("absolute_url")
            if (isinstance(job, str) and re.fullmatch(r"https://job-boards\.greenhouse\.io/anthropic/jobs/\d+", job)
                    and re.search(r"machine learning|research engineer|research scientist|inference|model training",
                                  str(row.get("title")), re.I)):
                links.append(job)
        elif "pull_request" not in row and isinstance(row.get("number"), int):
            links.append(f"https://github.com/pytorch/pytorch/issues/{row['number']}")
    return links


COMIC_ARCHIVE = "https://xkcd.com/archive/"
COMIC_AI = r"\bAI\b|machine learning|neural net|chatbot|language model|deep learning"
COMIC_TECH = r"\b(?:data|statistics|algorithms?|programming|software|robots?|robotics|correlation|regression|debugging)\b"
LESSONS = {
    "ai-and-ml": ("https://scikit-learn.org/stable/auto_examples/index.html",
                  r"(?:classification|ensemble|cluster|svm|linear_model|neural_networks)/plot_[\w-]+\.html"),
    "data-science": ("https://pandas.pydata.org/docs/getting_started/intro_tutorials/index.html",
                     r"\d{2}_[\w-]+\.html"),
    "resources": ("https://docs.pytorch.org/tutorials/",
                  r"beginner/(?:[\w-]+/)*[\w-]+\.html"),
}


def comics(pattern=COMIC_AI):
    archive = fetch(COMIC_ARCHIVE).decode()
    rows = re.findall(r'<a href="/(\d+)/"[^>]*>([^<]+)</a>', archive)
    return [f"https://xkcd.com/{number}/" for number, title in rows
            if re.search(pattern, unescape(title), re.I)]


def fallback_links(topic):
    if topic == "memes":
        return comics(COMIC_TECH)
    index, pattern = LESSONS[topic]
    # Accept only relative lesson paths on the selected documentation site.
    paths = re.findall(r'href="([^"]+)"', fetch(index).decode())
    return [urljoin(index, path) for path in paths if re.fullmatch(pattern, path)]


# Rotate queries before advancing to deeper pages. Only use provider-owned links.
ARTICLE_TAGS = {
    "news": ("ai", "machinelearning", "generativeai"),
    "ai-and-ml": ("machinelearning", "deeplearning", "pytorch"),
    "memes": ("memes", "programminghumor", "jokes"),
    "python": ("python", "django", "fastapi"),
    "data-science": ("datascience", "dataanalysis", "pandas"),
    "data-engineering": ("dataengineering", "apachekafka", "apachespark"),
    "computer-vision": ("computervision", "opencv", "yolo"),
    "ai-agents": ("aiagents", "langchain", "mcp"),
    "large-language-models": ("llm", "transformers", "rag"),
    "resources": ("machinelearning", "ai", "deeplearning"),
}
DISCOVERY_PATTERNS = {
    "resources": r"course|tutorial|beginner|guide|roadmap|learn|from scratch|explained|how (?:to|I)|hands.on|step.by.step|practical|build|walkthrough",
    "news": (r"\b(?:announc\w*|releas\w*|launch\w*|introduc\w*|unveil\w*|rolls? out|"
             r"debut\w*|reveal\w*|updates?|upgrades?|adds?|expands?|opens? source|"
             r"acquires?|acquisition|partnership|funding|lawsuit|court filing|ruling|"
             r"regulation|investigation|breach|outage|bans?|new study|researchers find|"
             r"now available|raises? \$\d+\w*)\b"),
    "memes": r"programming|developer|coding|debugging|software|python|machine learning|\bAI\b",
    "ai-and-ml": r"machine learning|deep learning|neural|training|classification|regression|pytorch|\bML\b",
    "large-language-models": r"\bllms?\b|language model|transformer|fine.tun|tokeniz|gpt|llama|qwen|\bRAG\b",
}
_last_article_request = None


def discover(topic, round_index):
    global _last_article_request
    if topic == "datasets":
        page = 2 + round_index % 50
        return api_links(f"{KAGGLE}&page={page}")
    if topic == "jobs-and-collaboration":
        orgs = ("pytorch", "huggingface", "scikit-learn")
        org = orgs[round_index % len(orgs)]
        page = 1 + (round_index // len(orgs)) % 33
        query = f'is:issue is:open label:"good first issue" org:{org}'
        url = "https://api.github.com/search/issues?" + urlencode({"q": query, "page": page})
        data = json.loads(fetch(url))
        rows = data.get("items") if isinstance(data, dict) else None
        if not isinstance(rows, list):
            raise ValueError("Expected issue results")
        return [r["html_url"] for r in rows if isinstance(r, dict)
                and re.fullmatch(rf"https://github.com/{org}/[\w.-]+/issues/\d+", str(r.get("html_url")))]

    tags = ARTICLE_TAGS[topic]
    tag = tags[round_index % len(tags)]
    page = 1 + (round_index // len(tags)) % (3 if topic == "news" else 50)
    if _last_article_request is not None:
        time.sleep(max(0, 1.5 - (time.monotonic() - _last_article_request)))
    _last_article_request = time.monotonic()
    rows = json.loads(fetch(f"https://dev.to/api/articles?tag={tag}&per_page=30&page={page}"))
    if not isinstance(rows, list):
        raise ValueError("Expected article results")
    pattern = DISCOVERY_PATTERNS.get(topic) or FEEDS[topic][1]
    links = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title, url = row.get("title"), row.get("url")
        if not isinstance(url, str) or not re.fullmatch(r"https://dev\.to/[\w-]+/[\w-]+", url):
            continue
        if not isinstance(title, str) or not re.search(pattern, title, re.I):
            continue
        if re.search(r"sponsored|advertorial|webinar|marketing|casino|promo code", title, re.I):
            continue
        if topic == "memes" and re.search(r"how to|tutorial|generator|guide|wallpaper", title, re.I):
            continue
        if topic == "news":
            if re.search(r"^(how (to|I|we)\b|my\b|I\b|we\b)|\b(tutorial|walkthrough|beginner.s guide)\b", title, re.I):
                continue
            day = publication_day(str(row.get("published_at") or ""))
            if not day or not 0 <= (date.today() - day).days < 7:
                continue
        links.append(url)
    return links


def candidate_batches(topic, round_index):
    yield search(topic, round_index)
    if topic == "news":
        try:
            yield channel_sources.publisher_news(round_index, fetch, AI_NEWS_TITLE)
        except (requests.RequestException, ValueError) as error:
            print(f"#news: publisher search {type(error).__name__}", file=sys.stderr)
    if topic in LESSONS or topic == "memes":
        print(f"#{topic}: checking fallback sources.", flush=True)
        try:
            yield dict.fromkeys(fallback_links(topic))
        except (requests.RequestException, ValueError) as error:
            print(f"#{topic}: fallback {type(error).__name__}", file=sys.stderr)
    print(f"#{topic}: searching public indexes (round {round_index + 1}).", flush=True)
    # Search every news tag before sleeping. Each retry advances a page.
    width = len(ARTICLE_TAGS["news"]) if topic == "news" else 1
    batches = []
    for offset in range(width):
        try:
            batches.append(discover(topic, round_index * width + offset))
        except (requests.RequestException, ValueError) as error:
            print(f"#{topic}: search {type(error).__name__}", file=sys.stderr)
            if isinstance(error, requests.HTTPError) and error.response is not None and error.response.status_code == 429:
                break
    yield dict.fromkeys(link for batch in batches for link in batch)


STATQUEST = "https://www.youtube.com/feeds/videos.xml?channel_id=UCtYLUTtgS3k1Fg4y5tAhLbw"
GOOGLE_COURSE = "https://developers.google.com/machine-learning/crash-course"
MEDIUM_DATA = "https://medium.com/feed/towards-data-science"


def statquest_lessons():
    root = ET.fromstring(fetch(STATQUEST))
    links = []
    for entry in root.findall("{*}entry"):
        title = entry.findtext("{*}title") or ""
        video = entry.findtext("{*}videoId") or ""
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", video) and re.search(
                r"analysis|regression|statistics|probability|random forest|bayes|clustering|"
                r"hypothesis|discovery rate|support vector|missing data", title, re.I):
            links.append("https://www.youtube.com/watch?v=" + video)
    return links


def google_data_lessons():
    index = fetch(GOOGLE_COURSE).decode()
    modules = ("numerical-data", "categorical-data", "linear-regression",
               "logistic-regression", "classification", "overfitting")
    return [f"{GOOGLE_COURSE}/{name}" for name in modules
            if f'href="/machine-learning/crash-course/{name}"' in index]


def medium_data_lessons():
    links = feed_links(MEDIUM_DATA, r"regression|statistics|pandas|visualization|support vector|clustering", False)
    results = []
    for link in links[:3]:
        url = link.split("?")[0]
        if not re.fullmatch(r"https://medium\.com/data-science/[\w-]+", url):
            continue
        try:
            if b"og:image" in fetch(url):
                results.append(url)
        except requests.RequestException as error:
            if error.response is not None and error.response.status_code in (403, 429):
                break
    return results


def sources(topic, round_index=0):
    if topic == "datasets":
        yield KAGGLE, api_links, (KAGGLE,)
    elif topic == "memes":
        yield "https://xkcd.com", comics, ()
    elif topic == "jobs-and-collaboration":
        for url in (GREENHOUSE, ISSUES):
            yield url, api_links, (url,)
    else:
        if topic == "data-science":
            indexes = data_lessons.rotation(round_index, date.today().toordinal())
            regular = [
                (STATQUEST, statquest_lessons, ()),
                (GOOGLE_COURSE, google_data_lessons, ()),
                (MEDIUM_DATA, medium_data_lessons, ()),
                ("https://www.youtube.com", lambda: ["https://www.youtube.com/watch?v=xxpc-HPKN28"], ()),
            ]
            for index, reader in zip(indexes, regular):
                yield index, data_lessons.lessons, (index,)
                yield reader
        feeds, pattern = FEEDS[topic]
        for url in feeds:
            mixed = urlsplit(url).hostname in {"arstechnica.com", "www.wired.com"}
            title_filter = AI_NEWS_TITLE if topic == "news" and mixed else pattern
            yield url, feed_links, (url, title_filter, topic == "news")


def search(topic, round_index=0):
    groups = []
    readers = list(sources(topic, round_index))
    if topic in ("jobs-and-collaboration", "datasets"):
        jobs = topic == "jobs-and-collaboration"
        reader = channel_sources.open_issues if jobs else channel_sources.public_datasets
        provider = "https://api.github.com" if jobs else "https://huggingface.co"
        readers.extend((provider, reader, (source, fetch))
                       for source in channel_sources.rotation(topic, round_index))
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = [(url, pool.submit(reader, *args)) for url, reader, args in readers]
    for url, result in results:
        try:
            groups.append(result.result())
        except (requests.RequestException, ValueError, ET.ParseError) as error:
            print(f"{urlsplit(url).hostname}: {type(error).__name__}", file=sys.stderr)
    if topic in channel_sources.CATALOG and topic not in ("news", "jobs-and-collaboration", "datasets"):
        groups.insert(1, channel_sources.projects(topic, round_index))
    # Rotate sources so one prolific publisher cannot take all three slots.
    return dict.fromkeys(link for group in zip_longest(*groups) for link in group if link)


def required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise SystemExit(f"Set {name} in .env or the environment.")
    return value


def webhook_for(topic):
    name = "WEBHOOK_" + topic.upper().replace("-", "_")
    url = required(name)
    if not re.fullmatch(r"https://discord\.com/api/(?:v\d+/)?webhooks/\d+/[\w.-]+", url):
        raise SystemExit("Invalid Discord webhook URL.")
    if int(url.split("/")[-2]) == 1586942679026106591:
        raise SystemExit("The rules webhook cannot be used for topic posts.")
    return url


def resource_key(url):
    """Compare resources across channels without changing the link sent to Discord."""
    key = _legacy_key(url)
    if _legacy_key(key) != key:
        raise history.HistoryError("Unstable URL identity. Reconcile before posting.")
    return key


def _legacy_key(url):
    parts = urlsplit(url)
    # Preserve the historical comparison algorithm only for unambiguous inputs.
    if (parts.scheme not in ("http", "https") or not parts.hostname
            or not re.fullmatch(r"[A-Za-z0-9.-]+", parts.netloc)
            or parts.netloc.endswith(".") or ".." in parts.netloc
            or "%" in parts.path or "\\" in url or re.search(r"[\s\x00-\x1f\x7f]", url)
            or any(segment in (".", "..") for segment in parts.path.split("/"))):
        raise history.HistoryError("Ambiguous URL identity. Reconcile before posting.")
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/")
    if re.search(r"%(?![0-9a-fA-F]{2})", parts.query):
        raise history.HistoryError("Malformed URL query.")
    params = parse_qsl(parts.query, keep_blank_values=True, errors="strict")
    if host in {"youtube.com", "m.youtube.com", "youtu.be", "youtube-nocookie.com"}:
        video = dict(params).get("v") if path == "/watch" else None
        if host == "youtu.be" or path.startswith(("/shorts/", "/embed/", "/live/")):
            video = path.split("/")[-1]
        if video and re.fullmatch(r"[\w-]{11}", video):
            return "https://youtube.com/watch?v=" + video
    tracking = {"fbclid", "gclid", "msclkid", "mc_cid", "mc_eid", "dclid"}
    query = urlencode(sorted((k, v) for k, v in params
                             if not k.lower().startswith("utm_") and k.lower() not in tracking))
    return "https://" + host + path + ("?" + query if query else "")


class Rejected(SystemExit):
    """A definite rejection can safely be retried later."""


class RateLimited(Rejected):
    def __init__(self, reason, response, body):
        super().__init__(reason)
        self.delay = 0
        hints = [response.headers.get("Retry-After"), response.headers.get("X-RateLimit-Reset-After")]
        if isinstance(body, dict):
            hints.append(body.get("retry_after"))
        for hint in hints:
            try:
                seconds = float(hint)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(seconds) and seconds > 0:
                self.delay = max(self.delay, math.ceil(seconds))


def deliver(webhook, url):
    response = requests.post(
        webhook, params={"wait": "true"}, timeout=30, allow_redirects=False,
        headers={"User-Agent": "DiscordBot (https://github.com/Computer-Vision-Africa/discord-bot, 1.0)"},
        json={"content": url, "allowed_mentions": {"parse": []}},
    )
    if response.status_code != 200:
        reason = f"Discord HTTP {response.status_code}"
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict) and type(body.get("code")) is int and 0 <= body["code"] <= 999999:
            reason += f" code {body['code']}"
        if response.status_code == 429:
            error = RateLimited(reason, response, body)
            scope = response.headers.get("X-RateLimit-Scope")
            if (response.headers.get("X-RateLimit-Global", "").lower() == "true"
                    or isinstance(body, dict) and body.get("global") is True):
                scope = "global"
            if scope not in ("global", "user", "shared"):
                scope = "unknown"
            kind = "json" if isinstance(body, dict) else "other"
            print(f"Discord limit scope={scope} format={kind} delay={error.delay}", flush=True)
            raise error
        if response.status_code in {400, 401, 403, 404}:
            raise Rejected(reason)
        raise SystemExit(reason)
    sent = response.json()

    def snowflake(value):
        return (isinstance(value, str) and re.fullmatch(r"[1-9][0-9]{0,19}", value)
                and int(value) < 2**64)

    if (not isinstance(sent, dict)
            or not all(snowflake(sent.get(k)) for k in ("id", "channel_id", "webhook_id"))
            or sent["webhook_id"] != webhook.split("/")[-2]
            or sent.get("content") != url):
        raise SystemExit("Missing or mismatched Discord receipt.")
    print(f"Posted https://discord.com/channels/1325336487570706473/{sent['channel_id']}/{sent['id']}")


def send_once(db, topic, webhook, url, key):
    for attempt in range(4):
        try:
            return _send_attempt(db, topic, webhook, url, key)
        except RateLimited as error:
            # A definite rejection released the claim. Reacquire after sleeping
            # so another worker can safely win the reservation in the meantime.
            delay = max(error.delay, 2 ** attempt if error.delay else 60 * 2 ** attempt)
            if attempt == 3 or delay > 900:
                print(f"Discord cooldown {delay}s", flush=True)
                raise
            print(f"Discord 429 waiting {delay}s before retry {attempt + 1}/3", flush=True)
            time.sleep(delay)
            print("Discord retry resuming", flush=True)


def _send_attempt(db, topic, webhook, url, key):
    # Commit before network I/O. Another process or a restart must see this
    # reservation even if Discord accepts the post and the response gets lost.
    token = history.reserve(db, key, topic)
    if not token:
        return False
    try:
        deliver(webhook, url)
    except Rejected:
        history.finish(db, key, topic, token, False)
        raise
    except (requests.RequestException, ValueError, SystemExit) as error:
        if isinstance(error, SystemExit):
            reason = str(error)
        elif isinstance(error, requests.Timeout):
            reason = "Discord timeout"
        elif isinstance(error, requests.RequestException):
            reason = "Discord connection error"
        else:
            reason = "Invalid Discord receipt"
        raise SystemExit(f"{reason} (delivery unconfirmed, retry blocked)") from None
    history.finish(db, key, topic, token, True)
    return True


def run_topic(topic, post, db, seen, round_index=0):
    if post:
        webhook = webhook_for(topic)
    count = 0
    for links in candidate_batches(topic, round_index):
        duplicates = 0
        for url in links:
            try:
                key = resource_key(url)
            except (history.HistoryError, ValueError):
                # Skip only invalid candidates. Ledger and delivery errors must propagate.
                print(f"#{topic}: skipping an invalid link.", file=sys.stderr)
                continue
            if key in seen:
                duplicates += 1
                continue
            if post:
                if not send_once(db, topic, webhook, url, key):
                    duplicates += 1
                    continue
            else:
                print(url)
            seen.add(key)
            count += 1
            if count == 3:
                break
        if count:
            break
        print(f"#{topic}: {len(links)} candidates, {duplicates} already posted or pending.", flush=True)
    return count


def run(topics, post=False):
    fetch.cache_clear()
    if post:
        load_dotenv(ROOT / ".env")
        for topic in topics:
            webhook_for(topic)
    failed = []
    context = history.connection() if post or os.getenv("HISTORY_IMPORT_ID") else nullcontext()
    try:
        with context as db:
            seen = history.seen_keys(db) if db is not None else set()
            run_topics(topics, post, db, seen, failed)
    except history.HistoryError as error:
        raise SystemExit(str(error)) from None
    print(f"Completed {len(topics) - len(failed)}/{len(topics)} topics.")
    if failed:
        raise SystemExit("Incomplete topics: " + ", ".join(failed))


def run_topics(topics, post, db, seen, failed):
    pending = list(enumerate(topics, 1))
    round_index = 0
    delay = 60
    while pending:
        retry = []
        for index, topic in pending:
            print(f"[{index}/{len(topics)}] #{topic}", flush=True)
            try:
                if not run_topic(topic, post, db, seen, round_index):
                    retry.append((index, topic))
            except RateLimited as error:
                print(f"FAILED #{topic}: {error}", file=sys.stderr)
                raise SystemExit("Batch stopped after Discord rate limit.") from None
            except SystemExit as error:
                print(f"FAILED #{topic}: {error}", file=sys.stderr)
                failed.append(topic)
            except (requests.RequestException, ValueError) as error:
                print(f"FAILED #{topic}: {type(error).__name__}", file=sys.stderr)
                failed.append(topic)
        if not retry:
            return
        names = ", ".join(f"#{topic}" for _, topic in retry)
        print(f"Retrying {names} in {delay}s for fresh links.", flush=True)
        time.sleep(delay)
        fetch.cache_clear()
        delay = min(delay * 2, 900)
        round_index += 1
        pending = retry


def post_all(post=False):
    run(TOPICS, post)


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("topic", choices=[*TOPICS, "all"], nargs="?", default="news")
    parser.add_argument("--post", action="store_true")
    args = parser.parse_args()
    if args.topic == "all":
        post_all(args.post)
    else:
        run([args.topic], args.post)


if __name__ == "__main__":
    main()
