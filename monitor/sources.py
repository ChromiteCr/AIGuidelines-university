"""Compile the private monitor's URL registry from the reviewed research sources."""

import json
import re
from pathlib import Path
from urllib.parse import urldefrag, urlsplit

ROOT = Path(__file__).resolve().parents[1]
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


def registry():
    urls = {}

    def add(area, school, source):
        url = urldefrag(source["url"])[0]
        parts = urlsplit(url)
        if parts.scheme != "https" or not parts.hostname or parts.netloc != parts.hostname:
            raise ValueError(f"Check source: {url}")
        ref = {"area": area, "school": school}
        for field in ("id", "title", "file", "publisher", "scope", "authority",
                      "page_date", "final_url"):
            if source.get(field):
                ref[field] = source[field]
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

    for area in ("campus", "admissions"):
        schools = {ref["school"] for refs in urls.values() for ref in refs if ref["area"] == area}
        if schools != {f"{i:02}" for i in range(1, 53)}:
            raise ValueError(f"Incomplete {area} registry: {sorted(schools)}")
    return urls


if __name__ == "__main__":
    print(json.dumps(registry(), ensure_ascii=False, indent=2))
