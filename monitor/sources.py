"""Compile the private monitor's URL registry from the reviewed research sources."""

import json
import re
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

ROOT = Path(__file__).resolve().parents[1]
OVERRIDES = Path(__file__).with_name("overrides.json")
SOURCE = re.compile(
    r"- (?:Official (?:source|policy source|student-policy source|Columbia College context|"
    r"HTML|PDF|university summary)|Additional official source|Implementation announcement|"
    r"Linked policy page|Clarification source|Departmental example|Current official hub): (https://\S+)"
)


def campus_sources(path):
    publisher = scope = None
    in_list = False
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("- Scope note: "):
            scope = line.split(": ", 1)[1]
        if line.startswith("## "):
            publisher = None
        if line.startswith("- Publishing unit: "):
            publisher = line.split(": ", 1)[1]
        if line == "- Additional official sources:":
            in_list = True
            continue
        match = SOURCE.fullmatch(line)
        if in_list and re.fullmatch(r"- https://\S+", line):
            url = line[2:]
        else:
            in_list = False
            if not match:
                continue
            url = match[1]
        yield {"url": url, "publisher": publisher, "scope": scope,
               "file": str(path.relative_to(ROOT))}
        if not in_list:
            publisher = None


def checked_url(url):
    parts = urlsplit(url)
    if (parts.scheme != "https" or not parts.hostname or parts.netloc != parts.hostname
            or parts.fragment or re.search(r"[\s\\]", url)):
        raise ValueError(f"Check source: {url}")
    return parts


def registry():
    audit = json.loads(OVERRIDES.read_text(encoding="utf-8"))
    overrides, retired = audit["overrides"], audit["retired"]
    originals = set()
    urls = {}

    def add(area, school, source):
        original = urldefrag(source["url"])[0]
        originals.add(original)
        if original in retired:
            return
        change = overrides.get(original, {})
        url = change.get("canonical_url", original)
        parts = checked_url(url)
        ref = {"area": area, "school": school}
        if change:
            ref["original_url"] = original
            source = {**source, **change}
            if url != original:
                source["final_url"] = url  # Never approve a stale redirect from the old index.
        for field in ("id", "title", "file", "publisher", "scope", "authority",
                      "page_date", "final_url", "migration_note", "data_url",
                      "data_format", "expected_path"):
            if source.get(field):
                ref[field] = source[field]
        if "final_url" in ref:
            checked_url(ref["final_url"])
        if "document_transport" in change:
            if change["document_transport"] != "curl_cffi" or parts.netloc != "admissions.unc.edu":
                raise ValueError(f"Unknown document transport review: {url}")
            ref["document_transport"] = change["document_transport"]
        if change.get("check_last") is True:
            ref["check_last"] = True
        if {"data_url", "data_format", "expected_path"} & ref.keys():
            data = checked_url(ref.get("data_url", ""))
            if (data.netloc != parts.netloc or data.query
                    or data.path != f"/page-data{parts.path.rstrip('/')}/page-data.json"
                    or ref.get("expected_path", "").rstrip("/") != parts.path.rstrip("/")
                    or ref.get("data_format") not in ("commonapp_gatsby", "uchicago_contentful")):
                raise ValueError(f"Invalid page-data route: {url}")
        urls.setdefault(url, []).append(ref)

    for path in sorted((ROOT / "univ").glob("[0-9][0-9]-*.md")):
        if int(path.name[:2]) <= 30:
            full = path.parent / "full" / path.name
            for source in campus_sources(full if full.is_file() else path):
                add("campus", path.name[:2], source)

    for area, filename in [("campus", "expansion/academic-index.json"),
                           ("admissions", "admissions/application-index.json")]:
        data = json.loads((ROOT / filename).read_text(encoding="utf-8"))
        for school in data["schools"]:
            for source in school["sources"]:
                add(area, school["id"], source)
        for source in data.get("platform_sources", []):
            add("platform", None, source)

    for source in audit["additions"]:
        required = ("url", "school", "title", "publisher", "scope", "authority", "migration_note")
        if (source.get("area") not in ("campus", "admissions")
                or not all(isinstance(source.get(k), str) and source[k].strip() for k in required)):
            raise ValueError(f"Incomplete supplemental source: {source.get('url')}")
        add(source["area"], source["school"], source)
    unmatched = (overrides.keys() | retired.keys()) - originals
    conflicts = retired.keys() & (overrides.keys() | urls.keys())
    if unmatched or conflicts:
        raise ValueError(f"Check unmatched or conflicting overrides: {sorted(unmatched | conflicts)}")

    for origin, review in audit.get("robots_reviews", {}).items():
        if (origin != "https://www.waseda.jp" or review["signature"] != "waseda-cloudflare-403"
                or not review["reason"].strip() or not review["reviewed"] or not review["paths"]):
            raise ValueError(f"Invalid robots review: {origin}")
        for path in review["paths"]:
            url = origin + path
            if not path.startswith("/") or url not in urls:
                raise ValueError(f"Unregistered robots review: {url}")
            expected = origin + review["redirects"].get(path, path)
            for ref in urls[url]:
                if ref.get("data_url") or ref.get("final_url", url) != expected:
                    raise ValueError(f"Invalid reviewed route: {url}")
                ref["robots_review"] = review["signature"]

    for area in ("campus", "admissions"):
        schools = {ref["school"] for refs in urls.values() for ref in refs if ref["area"] == area}
        if schools != {f"{i:02}" for i in range(1, 53)}:
            raise ValueError(f"Incomplete {area} registry: {sorted(schools)}")
    return urls


if __name__ == "__main__":
    print(json.dumps(registry(), ensure_ascii=False, indent=2))
