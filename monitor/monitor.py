"""Weekly observation archive. Only verified research is published by the site builders."""

import argparse
import difflib
import fcntl
import hashlib
import json
import os
import re
import shutil
import sqlite3
import zlib
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import urlsplit

from fetch import Collector, PARSER

SCHEMA = """
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY, started TEXT DEFAULT CURRENT_TIMESTAMP, finished TEXT,
    expected INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS objects (
    sha TEXT PRIMARY KEY, compressed BLOB NOT NULL
);
CREATE TABLE IF NOT EXISTS checks (
    id INTEGER PRIMARY KEY, run INTEGER NOT NULL REFERENCES runs,
    url TEXT NOT NULL, refs TEXT NOT NULL, observed TEXT DEFAULT CURRENT_TIMESTAMP,
    result TEXT NOT NULL, error TEXT, previous INTEGER REFERENCES checks,
    final_url TEXT, mime TEXT, etag TEXT, modified TEXT, parser TEXT,
    raw_sha TEXT REFERENCES objects, text_sha TEXT REFERENCES objects,
    UNIQUE(run, url)
);
CREATE INDEX IF NOT EXISTS by_source ON checks(url, id);
"""


def store(db, data):
    key = hashlib.sha256(data).hexdigest()
    db.execute("INSERT OR IGNORE INTO objects VALUES (?, ?)", (key, zlib.compress(data)))
    return key


def content(db, key):
    row = db.execute("SELECT compressed FROM objects WHERE sha=?", (key,)).fetchone()
    data = zlib.decompress(row[0])
    if hashlib.sha256(data).hexdigest() != key:
        raise ValueError("archive checksum mismatch")
    return data


def latest(db, url):
    return db.execute("SELECT * FROM checks WHERE url=? AND text_sha IS NOT NULL "
                      "ORDER BY id DESC LIMIT 1", (url,)).fetchone()


def record(db, run, url, refs, old, doc=None, error=None):
    fields = (None,) * 7
    if error:
        result = "failed"
    elif doc is None:
        result = "not_modified"
        fields = tuple(old[k] for k in ("final_url", "mime", "etag", "modified", "parser",
                                        "raw_sha", "text_sha"))
    else:
        raw = store(db, doc.raw)
        text = store(db, doc.text.encode())
        fields = (doc.url, doc.mime, doc.etag, doc.modified, PARSER, raw, text)
        if old is None:
            result = "baseline"
        elif old["text_sha"] == text and old["final_url"] == doc.url:
            result = "unchanged" if old["raw_sha"] == raw else "markup_only"
        elif old["parser"] != PARSER or old["final_url"] != doc.url:
            result = "incomparable"
        else:
            result = "review"
    db.execute("""INSERT INTO checks
        (run,url,refs,result,error,previous,final_url,mime,etag,modified,parser,raw_sha,text_sha)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
               (run, url, json.dumps(refs, ensure_ascii=False), result, error,
                old["id"] if old else None, *fields))
    return result


def check_space(folder):
    if shutil.disk_usage(folder).free < 2 * 1024**3:
        raise OSError("Less than 2 GiB free: stopped without pruning any history")


def request_order(sources):
    # A known Retry-After route must not preempt other documents on the same origin.
    return sorted(sources, key=lambda url: any(ref.get("check_last") for ref in sources[url]))


def canary(sources, baseline):
    """Compare a full fresh collection to a previous canary without opening the archive."""
    failed = {row["url"] for row in baseline["failures"]}
    known = failed | {row["url"] for key in ("other_successes", "recovered_and_added")
                      for row in baseline[key]}
    previous = {}
    hosts = {}
    for url in request_order(sources):
        refs = sources[url]
        matches = {url} & known or {ref.get("original_url") for ref in refs} & known
        if len(matches) != 1:
            raise ValueError(f"Ambiguous or missing canary source: {url}")
        previous[url] = matches.pop()
        hosts.setdefault(urlsplit(url).netloc, []).append(url)
    if set(previous.values()) != known or len(known) != len(sources):
        raise ValueError("Canary registry does not cover the complete baseline")

    client = Collector(sources)
    counts = Counter()

    def probe(url):
        old_url = previous[url]
        row = {"url": url, "previous_url": old_url}
        try:
            doc = client.fetch(url, None)
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"[:300]
            row["result"] = "still_failed" if old_url in failed else "regression"
        else:
            row.update(transport=doc.transport, final_url=doc.url, chars=len(doc.text), mime=doc.mime)
            row["result"] = "retained"
            if old_url in failed:
                row["result"] = "canonical" if url != old_url else doc.transport
                match = re.search(r"\b(?:AI|ChatGPT|generative|essay|applicants|integrity)\b|生成AI",
                                  doc.text, re.I)
                start = max(0, match.start() - 45) if match else 0
                row["excerpt"] = doc.text[start:start + 180]
        return row

    def probe_host(urls):
        return [probe(url) for url in urls]

    with ThreadPoolExecutor(max_workers=3) as pool:
        for future in as_completed([pool.submit(probe_host, urls) for urls in hosts.values()]):
            for row in future.result():
                counts[row["result"]] += 1
                print(json.dumps(row, ensure_ascii=False), flush=True)
    errors = counts["still_failed"] + counts["regression"]
    print(json.dumps(dict(urls=len(sources), ok=len(sources) - errors, failed=errors, counts=counts)))
    return counts["regression"]


def collect(db, folder, sources):
    check_space(folder)
    db.executescript(SCHEMA)
    with db:
        run = db.execute("INSERT INTO runs(expected) VALUES (?)", (len(sources),)).lastrowid
    client = Collector(sources)
    failures = 0
    with ThreadPoolExecutor(max_workers=3) as pool:
        pending = {}
        for url in request_order(sources):
            old = latest(db, url)
            pending[pool.submit(client.fetch, url, old)] = url, old
        try:
            for completed in as_completed(pending):
                url, old = pending[completed]
                check_space(folder)
                try:
                    doc = completed.result()
                except Exception as exc:
                    # Network and parser failures must not discard other schools' observations.
                    message = f"{type(exc).__name__}: {exc}"[:300]
                    with db:
                        record(db, run, url, sources[url], old, error=message)
                    failures += 1
                else:
                    with db:
                        record(db, run, url, sources[url], old, doc)
                del pending[completed]
        finally:
            for future in pending:
                future.cancel()
    with db:
        db.execute("UPDATE runs SET finished=CURRENT_TIMESTAMP WHERE id=?", (run,))
    print(f"Run {run}: {len(sources) - failures}/{len(sources)} comparable or archived")
    if failures == len(sources):
        raise SystemExit("No successful observations")


def report(db):
    run = db.execute("SELECT * FROM runs ORDER BY id DESC LIMIT 1").fetchone()
    if not run:
        raise SystemExit("No observations yet")
    print(dict(run))
    schools = {"campus": set(), "admissions": set()}
    counts = {}
    for row in db.execute("SELECT * FROM checks WHERE run=? ORDER BY url", (run["id"],)):
        result = row["result"]
        counts[result] = counts.get(result, 0) + 1
        if result == "failed":
            old = latest(db, row["url"])
            print("failed", row["url"], row["error"], "last success:",
                  old["observed"] if old else "none")
        else:
            for ref in json.loads(row["refs"]):
                if ref["school"]:
                    schools[ref["area"]].add(ref["school"])
    print("checks", counts)
    print("schools with successful observations", {k: len(v) for k, v in schools.items()})
    for row in db.execute("SELECT id, observed, result, url FROM checks "
                          "WHERE result IN ('review','incomparable') ORDER BY id DESC"):
        print(*row)


def show(db, command, number):
    row = db.execute("SELECT * FROM checks WHERE id=?", (number,)).fetchone()
    if not row or not row["text_sha"]:
        raise SystemExit("Observation unavailable")
    text = content(db, row["text_sha"]).decode()
    if command == "text":
        print(text)
        return
    old = db.execute("SELECT * FROM checks WHERE id=?", (row["previous"],)).fetchone()
    if not old:
        raise SystemExit("No earlier successful observation")
    before = content(db, old["text_sha"]).decode()
    print("\n".join(difflib.unified_diff(
        before.splitlines(), text.splitlines(), lineterm="",
        fromfile=f"{old['id']} {old['observed']} {old['final_url']}",
        tofile=f"{row['id']} {row['observed']} {row['final_url']}")))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/aischool/history.sqlite3"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("run").add_argument("registry", type=Path)
    dry = commands.add_parser("canary", help="read-only fresh check against a prior canary JSON")
    dry.add_argument("registry", type=Path)
    dry.add_argument("baseline", type=Path)
    commands.add_parser("report")
    commands.add_parser("history").add_argument("url")
    for action in ("diff", "text"):
        commands.add_parser(action).add_argument("id", type=int)
    args = parser.parse_args()
    os.umask(0o077)
    if args.command == "canary":
        if canary(json.loads(args.registry.read_text(encoding="utf-8")),
                  json.loads(args.baseline.read_text(encoding="utf-8"))):
            raise SystemExit("Canary found regressions")
        return
    if args.command == "run":
        with args.db.with_suffix(".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            db = sqlite3.connect(args.db)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            collect(db, args.db.parent, json.loads(args.registry.read_text(encoding="utf-8")))
        return
    db = sqlite3.connect(args.db.resolve().as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    if args.command == "report":
        report(db)
    elif args.command == "history":
        for row in db.execute("SELECT * FROM checks WHERE url=? ORDER BY id", (args.url,)):
            print(json.dumps({**row, "refs": json.loads(row["refs"])}, ensure_ascii=False))
    else:
        show(db, args.command, args.id)


if __name__ == "__main__":
    main()
