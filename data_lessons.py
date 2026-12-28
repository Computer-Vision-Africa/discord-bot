"""Collect same-site lessons from curated course, book, and documentation indexes."""
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

INDEXES = Path(__file__).with_name("data_science_sources.txt").read_text().splitlines()
TOPIC = re.compile(
    r"data|statistic|analysis|regression|clustering|sampling|probab|inference|distribution|"
    r"visuali[sz]|plot|chart|graph|matrix|matrices|vector|linear|model|predict|classif|"
    r"correlation|hypothesis|uncertainty|random|variance|mean |median|quantile|bayes|"
    r"forecast|time series|missing|outlier|feature|variable|estimati|causal|experiment|"
    r"neural|decision tree|gradient|machine learning|aggregation|tensor|array|pandas|"
    r"numpy|tidy|wrangl|group by|select |\bjoins?\b|subquer|window function|sql |"
    r"training|validation|overfitting|algorithm|spatial|geometr|survival|econometric|"
    r"bootstrap|confidence interval|optimization|factor|analy[sz]|text mining|tables",
    re.I,
)
SKIP = re.compile(
    r"sign (in|up)|pricing|sponsor|donate|privacy|license|terms of|cookie|newsletter|"
    r"download|install|changelog|release notes|contribut|github|copyright|shopping|"
    r"contact|careers|certification|login|register|community|subscribe|advertis|"
    r"^about|^home$|^index$|^search|^next$|^previous$|^edit |^buy |^source code", re.I
)


class Lessons(HTMLParser):
    def __init__(self, base):
        super().__init__()
        self.base = base
        self.links = {}
        self.href = None
        self.label = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.href = dict(attrs).get("href")
            self.label = []

    def handle_data(self, text):
        if self.href:
            self.label.append(text)

    def handle_endtag(self, tag):
        if tag != "a" or not self.href:
            return
        href, self.href = self.href, None
        title = " ".join("".join(self.label).split())
        if not 6 <= len(title) <= 160 or SKIP.search(title) or not TOPIC.search(title):
            return
        if not re.fullmatch(r"[a-zA-Z0-9./_~:-]+", href):
            return
        url = urlsplit(urljoin(self.base, href))
        if url.scheme != "https" or url.netloc != urlsplit(self.base).netloc:
            return
        if not url.path.strip("/") or url.geturl().rstrip("/") == self.base.rstrip("/"):
            return
        if re.search(r"/(about|tags?|categories|author|login|api/reference)/|\.(pdf|zip|exe|js|ipynb|csv|py|r|xml)$", url.path, re.I):
            return
        self.links[url.geturl()] = title


def lessons(index):
    with requests.get(index, timeout=(4, 8), stream=True, allow_redirects=False) as response:
        if response.status_code != 200 or "text/html" not in response.headers.get("Content-Type", ""):
            return []
        parser = Lessons(index)
        for i, chunk in enumerate(response.iter_content(65536)):
            if i >= 32:
                break
            parser.feed(chunk.decode("utf-8", "replace"))
        return list(parser.links)


def rotation(round_index, day):
    # Step by a coprime stride to mix books, courses and reference guides.
    size = len(INDEXES)
    start = (day + round_index) * 4
    return [INDEXES[((start + i) * 37) % size] for i in range(4)]
