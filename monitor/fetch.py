"""Polite, bounded retrieval of registered public source documents."""

import re
import subprocess
import sys
import time
from dataclasses import dataclass
from io import BytesIO
from threading import Lock
from urllib.error import HTTPError
from urllib.parse import urldefrag, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bs4 import BeautifulSoup
from protego import Protego

AGENT = "AISchoolObservatory/1.0 (+https://ai.policy.nestudy.cn/)"
PARSER = "b1.1"
MAX_BYTES = 16 * 1024 * 1024
REDIRECTS = (301, 302, 303, 307, 308)
BLOCKED = re.compile(
    r"just a moment\.\.\.|access denied|request (?:rejected|blocked)|captcha|"
    r"page not found|verify (?:that )?you are human|attention required!|"
    r"enable javascript and cookies to continue|sign in to your account", re.I
)


@dataclass
class Document:
    url: str
    raw: bytes
    text: str
    mime: str
    etag: str | None = None
    modified: str | None = None


def extract(raw, mime, charset=None):
    if raw.startswith(b"%PDF-"):
        # Keep PDF parsing out of the long-lived collector and limit its runtime.
        result = subprocess.run([sys.executable, __file__], input=raw, capture_output=True,
                                timeout=45, check=True)
        text = result.stdout.decode("utf-8")
    elif mime in ("text/html", "application/xhtml+xml"):
        soup = BeautifulSoup(raw, "html.parser", from_encoding=charset)
        if soup.title and BLOCKED.search(soup.title.get_text(" ", strip=True)):
            raise ValueError("blocked or unavailable page")
        for tag in soup.select("script, style, noscript, template, nav, footer, [role=navigation]"):
            tag.decompose()
        root = soup.select_one("main, [role=main]") or soup.body or soup
        text = root.get_text("\n", strip=True)
    elif mime == "text/plain":
        text = raw.decode(charset or "utf-8")
    else:
        raise ValueError(f"unsupported content: {mime}")
    text = "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())
    if len(text) < 100 or BLOCKED.search(text[:250]) or "\ufffd" in text[:250]:
        raise ValueError("empty, blocked or unreadable content")
    return text


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None  # Check each destination's provenance and robots rules first.


class Origin:
    def __init__(self):
        self.lock = Lock()
        self.next_request = 0
        self.rules = None
        self.stop = None

    def request(self, url, headers, limit, delay=2):
        time.sleep(max(0, self.next_request - time.monotonic()))
        req = Request(url, headers={"User-Agent": AGENT, "Accept-Encoding": "identity", **headers})
        try:
            try:
                response = build_opener(NoRedirect).open(req, timeout=20)
            except HTTPError as exc:
                response = exc
            with response:
                if response.code == 429 or response.headers.get("Retry-After"):
                    self.stop = f"server requested backoff: HTTP {response.code}"
                    raise ValueError(self.stop)
                body = response.read(limit + 1) if response.code == 200 else b""
                if len(body) > limit:
                    raise ValueError("response too large")
                length = response.headers.get("Content-Length")
                if response.code == 200 and length and len(body) != int(length):
                    raise ValueError("incomplete response")
                return response.code, response.headers, body
        finally:
            self.next_request = time.monotonic() + delay

    def robots(self, url):
        target = urljoin(url, "/robots.txt")
        for _ in range(6):
            status, meta, body = self.request(target, {}, 1024 * 1024)
            if status in REDIRECTS and meta.get("Location"):
                target = urljoin(target, meta["Location"])
                dest = urlsplit(target)
                if dest.scheme != "https" or dest.netloc != urlsplit(url).netloc:
                    raise ValueError("unregistered robots redirect")
                continue
            if status not in (200, 404, 410) or body.lstrip().startswith(b"<"):
                raise ValueError(f"robots unavailable: HTTP {status}")
            return Protego.parse(body.decode("utf-8-sig", errors="replace"))
        raise ValueError("too many robots redirects")

    def get(self, url, headers):
        with self.lock:
            if self.stop:
                raise ValueError(self.stop)
            if self.rules is None:
                self.stop = "robots unavailable"
                self.rules = self.robots(url)
                self.stop = None
            if not self.rules.can_fetch(url, AGENT):
                raise ValueError("disallowed by robots.txt")
            delay = max(2, self.rules.crawl_delay(AGENT) or 0)
            rate = self.rules.request_rate(AGENT)
            if rate and rate.requests:
                delay = max(delay, rate.seconds / rate.requests)
            if delay > 120:
                raise ValueError("crawl delay exceeds collection window")
            self.next_request = max(self.next_request, time.monotonic() + delay - 2)
            return self.request(url, headers, MAX_BYTES, delay)


class Collector:
    def __init__(self, sources):
        self.origins = {urlsplit(url).netloc: Origin() for url in sources}
        self.sources = sources

    def fetch(self, source, previous):
        url = source
        allowed = {urlsplit(source).netloc}
        allowed.update(urlsplit(ref["final_url"]).netloc for ref in self.sources[source]
                       if ref.get("final_url"))
        for _ in range(6):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc not in allowed:
                raise ValueError("unregistered redirect destination")
            headers = {}
            if previous and previous["final_url"] == url and previous["parser"] == PARSER:
                if previous["etag"]:
                    headers["If-None-Match"] = previous["etag"]
                if previous["modified"]:
                    headers["If-Modified-Since"] = previous["modified"]
            origin = self.origins.setdefault(parts.netloc, Origin())
            code, meta, raw = origin.get(url, headers)
            if code in REDIRECTS and meta.get("Location"):
                url = urldefrag(urljoin(url, meta["Location"]))[0]
                if urlsplit(url).path in ("", "/") and parts.path not in ("", "/"):
                    raise ValueError("redirect to homepage")
                continue
            if code == 304 and headers:
                return None
            if code != 200:
                raise ValueError(f"HTTP {code}")
            mime = meta.get_content_type()
            text = extract(raw, mime, meta.get_content_charset())
            return Document(url, raw, text, mime, meta.get("ETag"), meta.get("Last-Modified"))
        raise ValueError("too many redirects")


if __name__ == "__main__":
    from pypdf import PdfReader

    for page in PdfReader(BytesIO(sys.stdin.buffer.read())).pages:
        print(page.extract_text())
