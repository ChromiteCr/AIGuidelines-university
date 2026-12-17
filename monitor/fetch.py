"""Polite, bounded retrieval of registered public source documents."""

import json
import re
import subprocess
import sys
import time
from contextlib import closing
from dataclasses import dataclass
from http.client import parse_headers
from io import BytesIO
from threading import Lock
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup
from protego import Protego

AGENT = "AISchoolObservatory/1.0 (+https://ai.policy.nestudy.cn/)"
ACCEPT = "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf;q=0.8,*/*;q=0.7"
ROBOTS_ACCEPT = "text/plain, */*;q=0.1"
PARSER = "b1a.1"
MAX_BYTES = 16 * 1024 * 1024
REDIRECTS = (301, 302, 303, 307, 308)
EMORY_404 = "https://emory-wm-whsc-admin.s3.amazonaws.com/error-page/404.html"
ROBOTS_SOFT_404 = {
    "online.college.emory.edu": EMORY_404,
    "writingprogram.emory.edu": EMORY_404,
    "admission.gatech.edu": "https://admission.gatech.edu/404page",
}
BLOCKED = re.compile(
    r"just a moment(?:\.\.\.)?|access denied|request (?:rejected|blocked)|captcha|human verification|"
    r"page not found|403 forbidden|verify (?:that )?you are human|attention required!|"
    r"enable javascript and cookies to continue|sign in to your account", re.I
)
ROBOTS_DIRECTIVE = re.compile(
    rb"(?:user-agent|disallow|allow|crawl-delay|request-rate)\s*:", re.I
)
INTERACTIVE = re.compile(
    rb"<title[^>]*>\s*(?:human verification|verify (?:that )?you are human|captcha|sign in|log in)\b|"
    rb"class=[\"'](?:cf-turnstile|g-recaptcha|h-captcha)[\"']", re.I
)
CHALLENGE = re.compile(
    rb"(?:^\s*|<title[^>]*>\s*)(?:just a moment|access denied|attention required!|403 forbidden|"
    rb"request (?:blocked|rejected)|error: the request could not be satisfied)|"
    rb"window\.(?:_cf_chl_opt|gokuProps)\s*=|awswaf(?:integration)?\.gettoken\(", re.I
)


def blocked(code, meta, body):
    if code in (202, 403, 405, 406):
        return True
    if code != 200 or body.startswith(b"%PDF-"):
        return False
    return bool(meta.get("cf-mitigated") == "challenge"
                or meta.get("x-amzn-waf-action") in ("challenge", "captcha")
                or CHALLENGE.search(body[:16384]) or INTERACTIVE.search(body[:16384]))


def interactive(meta, body):
    return ("WWW-Authenticate" in meta or meta.get("x-amzn-waf-action") == "captcha"
            or INTERACTIVE.search(body[:16384]))


def refusal(code, meta, body):
    server = meta.get("Server", "").lower()
    if meta.get("x-amzn-waf-action") in ("challenge", "captcha"):
        reason = "AWS WAF"
    elif b"errors.edgesuite.net" in body[:4096]:
        reason = "Akamai"
    elif server == "amazons3" and b"<title>403 Forbidden</title>" in body:
        reason = "Amazon S3: 403 Forbidden"
    else:
        reason = {"cloudflare": "Cloudflare", "cloudfront": "CloudFront"}.get(server)
    return f"HTTP {code}" + (f" ({reason})" if reason else "")


def waseda_error(url, code, meta, body):
    return (url == "https://www.waseda.jp/robots.txt" and code == 403
            and meta.get("Server", "").lower() == "cloudflare"
            and b"<title>Attention Required! | Cloudflare</title>" in body
            and b' id="cf-error-details"' in body
            and not ROBOTS_DIRECTIVE.search(body) and not interactive(meta, body))


@dataclass
class Document:
    url: str
    raw: bytes
    text: str
    mime: str
    etag: str | None = None
    modified: str | None = None
    transport: str = "curl"


def normalized(text):
    return "\n".join(" ".join(line.split()) for line in text.splitlines() if line.strip())


def checked(text):
    text = normalized(text)
    if len(text) < 100 or BLOCKED.search(text[:250]) or "\ufffd" in text[:250]:
        raise ValueError("empty, blocked or unreadable content")
    return text


def html_text(soup):
    if soup.title and BLOCKED.search(soup.title.get_text(" ", strip=True)):
        raise ValueError("blocked or unavailable page")
    for tag in soup.select('script, style, noscript, template, nav, footer, [role=banner], '
                           '[role=contentinfo], .breadcrumb, [aria-label="Breadcrumb"]'):
        tag.decompose()
    for nav in reversed(soup.select("[role=navigation]")):
        if nav.select_one("[role=tabpanel], .tab-content"):
            for menu in nav.select(".nav-tabs, [role=tablist], ul.nav"):
                menu.decompose()
        else:
            nav.decompose()

    def prose(root):
        return normalized(root.get_text("\n", strip=True))

    def longest(selector):
        return max((prose(root) for root in soup.select(selector)), key=len, default="")

    full = prose(soup)
    body = prose(soup.body) if soup.body else full
    # Malformed course pages can leave entire policy sections outside </body>.
    if len(full) > len(body) * 1.4 and len(full) - len(body) > 1000:
        return full
    main = longest("main, [role=main]")
    if len(main) >= 400 and len(main) >= len(body) * .35:
        return main
    layout = longest(".layout-content, article")
    if len(layout) > len(main) and len(layout) >= max(100, len(body) * .35):
        return layout
    return body


def extract(raw, mime, charset=None):
    if raw.startswith(b"%PDF-"):
        # Keep PDF parsing out of the long-lived collector and limit its runtime.
        result = subprocess.run([sys.executable, __file__], input=raw, capture_output=True,
                                timeout=45, check=True)
        text = result.stdout.decode("utf-8")
    elif mime in ("text/html", "application/xhtml+xml"):
        text = html_text(BeautifulSoup(raw, "html.parser", from_encoding=charset))
    elif mime == "text/plain":
        text = raw.decode(charset or "utf-8")
    else:
        raise ValueError(f"unsupported content: {mime}")
    return checked(text)


def commonapp_components(node):
    for field in ("field_heading", "field_title"):
        if isinstance(node.get(field), str):
            yield node[field]
    field = node.get("field_text")
    if isinstance(field, dict) and isinstance(field.get("processed"), str):
        fragment = BeautifulSoup(field["processed"], "html.parser")
        for tag in fragment.select("script, style, noscript, template"):
            tag.decompose()
        for tag in fragment.select("p, div, br, li, h1, h2, h3, h4, h5, h6"):
            tag.insert_after("\n")
        yield fragment.get_text()
    relationships = node.get("relationships")
    if isinstance(relationships, dict):
        for key in ("field_components", "field_items"):
            for child in relationships.get(key) or []:
                if isinstance(child, dict):
                    yield from commonapp_components(child)


def rich_text(node):
    if not isinstance(node, dict) or not isinstance(node.get("nodeType"), str):
        raise ValueError("invalid Contentful node")
    kind = node["nodeType"]
    if kind == "text":
        if not isinstance(node.get("value"), str):
            raise ValueError("invalid Contentful text")
        return node["value"]
    text = "".join(rich_text(child) for child in node.get("content", []))
    if kind in ("paragraph", "list-item", "table-cell") or kind.startswith("heading-"):
        text += "\n"
    return text


def contentful_fields(node):
    if isinstance(node, list):
        for child in node:
            yield from contentful_fields(child)
    elif isinstance(node, dict):
        for key, value in node.items():
            if key.startswith("allContentful") or key in (
                    "sys", "metadata", "internal", "references", "url", "slug", "seo"):
                continue
            if key == "raw" and isinstance(value, str):
                document = json.loads(value)
                if not isinstance(document, dict) or document.get("nodeType") != "document":
                    raise ValueError("invalid Contentful rich text")
                yield rich_text(document)
            elif isinstance(value, str) and key in (
                    "title", "pageTitle", "contentTitle", "cardTitle", "modalTitle",
                    "subtitle", "modalSubtitle", "heading", "subheading", "headline", "question"):
                yield value
            else:
                yield from contentful_fields(value)


def extract_json(raw, data_format, expected_path):
    data = json.loads(raw)
    if (not isinstance(data, dict) or not isinstance(data.get("path"), str)
            or data["path"].rstrip("/") != expected_path.rstrip("/")):
        raise ValueError("page-data path mismatch")
    result = data.get("result")
    records = result.get("data") if isinstance(result, dict) else None
    if not isinstance(records, dict):
        raise ValueError("invalid page-data result")
    if data_format == "commonapp_gatsby":
        page = records.get("nodeTextPage")
        if not isinstance(page, dict) or not isinstance(page.get("title"), str):
            raise ValueError("invalid nodeTextPage")
        lines = [page["title"], *commonapp_components(page)]
    elif data_format == "uchicago_contentful":
        page = records.get("contentfulCaPage")
        if not isinstance(page, dict):
            raise ValueError("invalid contentfulCaPage")
        lines = contentful_fields(page)
    else:
        raise ValueError("unknown page-data format")
    return checked("\n".join(lines))


def response_headers(stream):
    while True:
        line = stream.readline(8192)
        if not line:
            raise EOFError("no HTTP response from curl")
        status = re.fullmatch(rb"HTTP/(?:2|1\.[01]) (\d{3})(?: [^\r\n]*)?\r?\n", line)
        if not status:
            raise ValueError("missing or malformed HTTP status")
        code, headers = int(status[1]), parse_headers(stream)
        if code >= 200:  # Ignore interim responses such as 103 Early Hints.
            return code, headers


def cffi_request(url, headers, limit, *, chrome=False):
    """One bounded transfer. The caller owns redirects, pacing and robots policy."""
    try:
        from curl_cffi import Curl, CurlHttpVersion, CurlOpt
        if chrome:
            from curl_cffi.requests.impersonate import DEFAULT_CHROME
    except ImportError as exc:
        raise ValueError("curl_cffi not installed; alternate HTTP/2 transport unavailable") from exc
    head, body = BytesIO(), BytesIO()

    def write(chunk):
        if body.tell() + len(chunk) > limit:
            raise ValueError("response too large")
        return body.write(chunk)

    with closing(Curl()) as client:
        client.setopt(CurlOpt.URL, url.encode())
        if chrome:
            # The low-level API needs the resolved target, not the alias "chrome".
            if client.impersonate(DEFAULT_CHROME):
                raise ValueError("curl_cffi Chrome profile unavailable")
            headers = {**headers, "X-Observatory": AGENT}
        else:
            client.setopt(CurlOpt.HTTP_VERSION, CurlHttpVersion.V2TLS)
            client.setopt(CurlOpt.USERAGENT, AGENT.encode())
        client.setopt(CurlOpt.HTTPHEADER, [f"{k}: {v}".encode() for k, v in headers.items()])
        client.setopt(CurlOpt.ACCEPT_ENCODING, b"")
        client.setopt(CurlOpt.CONNECTTIMEOUT, 10)
        client.setopt(CurlOpt.TIMEOUT, 25)
        client.setopt(CurlOpt.FOLLOWLOCATION, 0)
        client.setopt(CurlOpt.SUPPRESS_CONNECT_HEADERS, 1)
        client.setopt(CurlOpt.MAXFILESIZE_LARGE, limit)
        client.setopt(CurlOpt.HEADERDATA, head)
        client.setopt(CurlOpt.WRITEFUNCTION, write)
        client.perform()
    head.seek(0)
    code, meta = response_headers(head)
    return code, meta, body.getvalue()


def mislabeled_robots(url, body):
    if url != "https://tisch.nyu.edu/robots.txt" or b"<" in body:
        return False
    # This endpoint sends literal robots directives with Content-Type: text/html.
    lines = [line.partition(b"#")[0].strip().lower() for line in body.splitlines()]
    return (any(line.startswith(b"user-agent:") for line in lines)
            and any(line.startswith((b"allow:", b"disallow:")) for line in lines)
            and all(not line or line.startswith((b"user-agent:", b"allow:", b"disallow:",
                                                 b"crawl-delay:", b"request-rate:", b"sitemap:"))
                    for line in lines))


def reviewed_missing(target, body):
    text = BeautifulSoup(body, "html.parser").get_text(" ", strip=True)
    if (re.search(r"\b403\b|forbidden|access\s*denied|challenge", text, re.I)
            or BLOCKED.search(re.sub("page not found", "", text, flags=re.I))
            or re.search(rb"challenge-platform|cf[-_]chl|captcha", body, re.I)):
        return False
    if target == EMORY_404:
        return bool(re.search(r"\berror 404\b", text, re.I))
    return bool(re.search(r"\b404\b", text) and re.search(r"page not found|404 error", text, re.I))


class Origin:
    def __init__(self, robots_peer=None):
        self.lock = Lock()
        self.next_request = 0
        self.rules = []
        self.delay = 2
        self.chrome = False
        self.chrome_documents = set()
        self.reviewed_urls = set()
        self.review_only = False
        self.stop = None
        self.robots_peer = robots_peer

    def check_backoff(self, code, meta):
        if code == 429 or "Retry-After" in meta:
            self.stop = "skipped after host backoff"
            retry = meta.get("Retry-After", "")
            delay = f" (Retry-After: {retry}s)" if retry.isdecimal() else ""
            raise ValueError(f"server requested backoff: HTTP {code}{delay}")

    def request(self, url, headers, limit, delay=2):
        if urlsplit(url).scheme != "https":
            raise ValueError("HTTPS required")
        headers = {"Accept": ACCEPT, "Accept-Language": "en-US,en;q=0.9", **headers}
        if any("\n" in value or "\r" in value for value in headers.values()):
            raise ValueError("invalid request header")
        time.sleep(max(0, self.next_request - time.monotonic()))
        try:
            if self.chrome:
                code, meta, body = cffi_request(url, headers, limit, chrome=True)
            else:
                try:
                    code, meta, body = self.curl(url, headers, limit)
                except (FileNotFoundError, NotImplementedError):
                    code, meta, body = cffi_request(url, headers, limit)
            self.check_backoff(code, meta)
            length = meta.get("Content-Length")
            if code == 200 and length and not meta.get("Content-Encoding") and len(body) != int(length):
                raise ValueError("incomplete response")
            return code, meta, body
        finally:
            self.next_request = time.monotonic() + max(delay, self.delay)

    def curl(self, url, headers, limit):
        args = ["curl", "-q", "-sS", "--http2", "--compressed", "--max-time", "25",
                "--connect-timeout", "10", "--max-filesize", str(limit), "--globoff",
                "--proto", "=https", "--suppress-connect-headers", "-D", "-", "-A", AGENT]
        for key, value in headers.items():
            args.extend(["-H", f"{key}: {value}"])
        with subprocess.Popen([*args, "--", url], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL) as process:
            try:
                code, meta = response_headers(process.stdout)
                self.check_backoff(code, meta)
                # curl's size check can apply to compressed bytes, not the decoded stream.
                body = process.stdout.read(limit + 1)
                if len(body) > limit:
                    raise ValueError("response too large")
            except EOFError as exc:
                result = process.wait()
                if result in (2, 4):  # Unsupported option / feature in the installed binary.
                    raise NotImplementedError("curl lacks required features") from exc
                raise ValueError(f"no HTTP response: curl exit {result}") from exc
            except Exception:
                process.kill()
                raise
            result = process.wait()
            if result == 63:
                raise ValueError("response too large")
            if result:
                raise ValueError(f"curl failed: exit {result}")
            return code, meta, body

    def robots(self, url):
        host = urlsplit(url).netloc
        reviewed = ROBOTS_SOFT_404.get(host)
        target = urljoin(url, "/robots.txt")
        headers = {"Accept": ROBOTS_ACCEPT}
        chain = []
        for _ in range(6):
            reviewed_error = False
            if urlsplit(target).netloc != host and self.robots_peer:
                # Both Emory sites use one S3 endpoint; serialize its requests too.
                with self.robots_peer.lock:
                    if self.robots_peer.stop:
                        raise ValueError(self.robots_peer.stop)
                    status, meta, body = self.robots_peer.request(target, headers, 1024 * 1024)
            else:
                status, meta, body = self.request(target, headers, 1024 * 1024)
                if (target != reviewed and not self.chrome and blocked(status, meta, body)
                        and not interactive(meta, body) and not ROBOTS_DIRECTIVE.search(body)):
                    reviewed_error = (not chain and self.reviewed_urls
                                      and waseda_error(target, status, meta, body))
                    self.chrome = True
                    status, meta, body = self.request(target, headers, 1024 * 1024)
            html = (meta.get("Content-Type", "").lower().startswith(("text/html", "application/xhtml+xml"))
                    or body.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"<"))
            if ROBOTS_DIRECTIVE.search(body) and (status != 200 or target == reviewed):
                raise ValueError(f"robots unavailable: HTTP {status} with directives")
            if blocked(status, meta, body):
                if reviewed_error and waseda_error(target, status, meta, body):
                    self.review_only = True
                    return Protego.parse("User-agent: *\nCrawl-delay: 5")
                raise ValueError(f"robots unavailable: {refusal(status, meta, body)}")
            if target == reviewed:
                if status == 200 and html and reviewed_missing(target, body):
                    return Protego.parse("")
                raise ValueError(f"robots unavailable: HTTP {status}")
            if status in REDIRECTS and meta.get("Location"):
                target = urljoin(target, meta["Location"])
                dest = urlsplit(target)
                if dest.scheme != "https" or (dest.netloc != host and target != reviewed):
                    raise ValueError("unregistered robots redirect")
                if target == reviewed:
                    expected = [] if target == EMORY_404 else [
                        "https://admission.gatech.edu/robots.txt/",
                        "https://admission.gatech.edu/404page.php",
                    ]
                    if chain != expected:
                        raise ValueError("unregistered robots redirect chain")
                chain.append(target)
                continue
            if status in (404, 410):
                return Protego.parse("")
            if status != 200 or (html and not mislabeled_robots(target, body)):
                raise ValueError(f"robots unavailable: HTTP {status}")
            text = body.decode("utf-8-sig", errors="replace")
            # Older Protego drops the last digit of bare seconds (3/60 becomes 3/6).
            text = re.sub(r"(?im)^([ \t]*request-rate[ \t]*:[ \t]*\d+/\d+)(?=[\s#]|$)", r"\1s", text)
            return Protego.parse(text)
        raise ValueError("too many robots redirects")

    def load_rules(self, url):
        self.stop = "robots unavailable"
        policy = self.robots(url)
        self.rules.append(policy)
        self.delay = max(self.delay, policy.crawl_delay(AGENT) or 0)
        rate = policy.request_rate(AGENT)
        if rate and rate.requests:
            self.delay = max(self.delay, rate.seconds / rate.requests)
        if self.delay > 120:
            raise ValueError("crawl delay exceeds collection window")
        self.next_request = time.monotonic() + self.delay
        self.stop = None

    def get(self, url, headers, page_url=None):
        with self.lock:
            if self.stop:
                raise ValueError(self.stop)
            if not self.rules:
                self.load_rules(url)
            while True:
                for path in (url, page_url):
                    if path and self.review_only and path not in self.reviewed_urls:
                        raise ValueError("outside reviewed robots exception")
                    if path and not all(r.can_fetch(path, AGENT) for r in self.rules):
                        raise ValueError("disallowed by robots.txt")
                if self.chrome or url not in self.chrome_documents:
                    code, meta, body = self.request(url, headers, MAX_BYTES, self.delay)
                    if not blocked(code, meta, body):
                        return code, meta, body
                    if self.chrome or interactive(meta, body):
                        raise ValueError(f"blocked document: {refusal(code, meta, body)}")
                # A new transport must also check robots; neither policy can relax the other.
                self.chrome = True
                self.load_rules(url)


class Collector:
    def __init__(self, sources):
        self.origins = {}
        emory = Origin()
        for url, refs in sources.items():
            host = urlsplit(url).netloc
            origin = self.origins.setdefault(host, Origin(
                emory if ROBOTS_SOFT_404.get(host) == EMORY_404 else None))
            for ref in refs:
                if ref.get("document_transport") == "curl_cffi":
                    origin.chrome_documents.add(url)
                if ref.get("robots_review") == "waseda-cloudflare-403":
                    origin.reviewed_urls.add(url)
                    if ref.get("final_url"):
                        origin.reviewed_urls.add(ref["final_url"])
        self.sources = sources

    def fetch(self, source, previous):
        refs = self.sources[source]
        data = next((ref for ref in refs if ref.get("data_url")), None)
        url = data["data_url"] if data else source
        page = urlsplit(source)
        if data and (page.scheme != "https" or urlsplit(url).scheme != "https"
                     or urlsplit(url).netloc != page.netloc
                     or data["expected_path"].rstrip("/") != page.path.rstrip("/")):
            raise ValueError("invalid page-data route")
        # JSON validators belong to the data endpoint, not the public link stored in final_url.
        if previous and "refs" in previous.keys():
            old_refs = json.loads(previous["refs"])
            old_route = next((ref["data_url"] for ref in old_refs if ref.get("data_url")), None)
            if old_route != (data and data["data_url"]):
                previous = None
        allowed = {page.netloc}
        allowed.update(urlsplit(ref["final_url"]).netloc for ref in refs if ref.get("final_url"))
        for _ in range(6):
            parts = urlsplit(url)
            if parts.scheme != "https" or parts.netloc not in allowed:
                raise ValueError("unregistered redirect destination")
            headers = {}
            final_url = source if data else url
            if previous and previous["final_url"] == final_url and previous["parser"] == PARSER:
                if previous["etag"]:
                    headers["If-None-Match"] = previous["etag"]
                if previous["modified"]:
                    headers["If-Modified-Since"] = previous["modified"]
            origin = self.origins.setdefault(parts.netloc, Origin())
            if data:
                code, meta, raw = origin.get(url, {**headers, "Accept": "application/json"}, source)
            else:
                code, meta, raw = origin.get(url, headers)
            if not data and code in REDIRECTS and meta.get("Location"):
                url = urldefrag(urljoin(url, meta["Location"]))[0]
                if url.startswith("https://www.google.com/sorry/"):
                    raise ValueError("publisher redirected to Google verification")
                if urlsplit(url).path in ("", "/") and parts.path not in ("", "/"):
                    raise ValueError("redirect to homepage")
                continue
            if code == 304 and headers:
                return None
            if code != 200:
                raise ValueError(f"HTTP {code}")
            mime = meta.get_content_type()
            if data:
                if mime != "application/json":
                    raise ValueError(f"unsupported page-data content: {mime}")
                text = extract_json(raw, data["data_format"], data["expected_path"])
            else:
                text = extract(raw, mime, meta.get_content_charset())
            return Document(final_url, raw, text, mime, meta.get("ETag"), meta.get("Last-Modified"),
                            "curl_cffi" if origin.chrome else "curl")
        raise ValueError("too many redirects")


if __name__ == "__main__":
    from pypdf import PdfReader

    for page in PdfReader(BytesIO(sys.stdin.buffer.read())).pages:
        print(page.extract_text())
