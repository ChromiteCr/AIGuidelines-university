#!/usr/bin/env python3
"""Publish completed observations as public JSON, without importing the collector."""

import argparse
import difflib
import hashlib
import json
import os
import re
import sqlite3
import sys
import tempfile
import zlib
from collections import Counter, deque
from contextlib import closing
from datetime import UTC, datetime
from itertools import groupby
from pathlib import Path
from urllib.parse import urlsplit

VERSION = "b1a.1"
TEXT_LIMIT = 300 * 1024
KINDS = {"baseline": "initial", "review": "changed", "incomparable": "migrated"}
PLATFORMS = ("Common App", "UC", "UCAS")
# Reviewed admissions routes, cross-checked with commonapp.org/explore/ (2026-12-17).
# Georgetown S1 covers only its own form, not the alternative Common App route.
COMMON_APP_CONTEXT = {
    "01-Stanford", "03-Harvard", "04-Yale", "05-Cornell", "06-Penn", "07-Columbia",
    "08-Duke", "09-Northwestern", "10-UChicago", "11-Princeton", "12-Caltech",
    "13-Johns-Hopkins", "14-Brown", "15-Vanderbilt", "18-Rice", "19-Dartmouth",
    "20-Notre-Dame", "21-Carnegie-Mellon", "22-Michigan", "24-Emory", "25-UNC-Chapel-Hill",
    "26-WashU", "27-UVA", "28-USC", "30-NYU", "32-Swarthmore", "33-Williams", "34-Pomona",
    "35-Boston-University", "36-Wellesley", "37-Barnard", "38-Washington-Seattle",
    "40-Claremont-McKenna", "41-Vassar", "42-Carleton", "43-Georgia-Tech", "47-Boston-College",
}


def build_meta():
    """Only this build-time step needs the research checkout."""
    root = Path(__file__).resolve().parents[1]
    sys.path.insert(0, str(root / "tools"))
    import schools as registry

    policies = json.loads((root / "data/policies.json").read_text(encoding="utf-8"))
    index = json.loads((root / "admissions/application-index.json").read_text(encoding="utf-8"))
    admissions = {s["id"]: s for s in index["schools"]}
    schools, labels = [], {}
    for school in sorted(policies["schools"], key=lambda s: s["num"]):
        sid = school["id"]
        slug, en, zh, _ = registry.SCHOOLS[sid]
        adm = admissions[f'{school["num"]:02d}']
        campus = (root / school["file"]).read_text(encoding="utf-8")
        accessed = re.search(r"^- Accessed: (\d{4}-\d\d-\d\d)", campus, re.M)
        # Shared application routes are context, never evidence of a campus rule.
        platform = None
        if adm["status"] == "uc-system-ai-guidance":
            platform = "UC"
        elif registry.COUNTRY.get(sid, ("", ""))[1] == "UK":
            platform = "UCAS"
        elif sid in COMMON_APP_CONTEXT:
            platform = "Common App"
        schools.append(dict(id=sid, num=school["num"], short=school["short"], slug=slug,
                            en=en, zh=zh, platform=platform,
                            a5b_campus_accessed=accessed[1] if accessed else None,
                            a5b_admissions_accessed=max((s["accessed_at"][:10]
                                                        for s in adm["sources"]), default=None)))
        for source in school["sources"]:
            if source.get("unit"):
                labels[source["url"]] = source["unit"]
    return {"schools": schools, "publishers": labels}


def atomic_json(path, data):
    """Only a fully encoded file becomes visible, even with service UMask=0077."""
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".publish-", delete=False) as f:
            tmp = Path(f.name)
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
            f.write("\n")
            f.flush()
            os.fchmod(f.fileno(), 0o644)
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def platform_name(ref, url):
    code = (ref.get("id") or "").upper()
    host = urlsplit(url).hostname or ""
    if code.startswith("UCAS") or "ucas" in host:
        return "UCAS"
    if code.startswith("UC") or "universityofcalifornia" in host:
        return "UC"
    if code.startswith(("CA", "COMMONAPP")) or "commonapp" in host or "common app" in str(ref).lower():
        return "Common App"
    raise ValueError(f"Unknown application platform: {url}")


def identify(url, refs, meta):
    ref = next((r for r in refs if r["area"] == "platform"), refs[0])
    platform = platform_name(ref, url) if ref["area"] == "platform" else None
    nums = {int(r["school"]) for r in refs if r.get("school")}
    if platform:
        nums.update(s["num"] for s in meta["schools"] if s["platform"] == platform)
    publisher = ref.get("publisher") or meta["publishers"].get(url) or urlsplit(url).hostname
    return dict(source_key=hashlib.sha256(url.encode()).hexdigest()[:16], url=url,
                title=ref.get("title") or publisher or url, publisher=publisher,
                area=ref["area"], scope=ref.get("scope"), platform=platform,
                authority=ref.get("authority"), page_date=ref.get("page_date"),
                shared_platform=bool(platform)), nums


def text_object(db, sha):
    row = db.execute("SELECT compressed FROM objects WHERE sha=?", (sha,)).fetchone()
    if row is None:
        raise ValueError("Missing archived text")
    data = zlib.decompress(row[0])
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("Archive checksum mismatch")
    return data.decode("utf-8")


def line_diff(before, after):
    new = after.splitlines()
    stats = dict(added=0, removed=0, lines=len(new))
    if before is None:
        stats["added"] = len(new)
        return stats, []
    old = before.splitlines()
    hunks = []
    for group in difflib.SequenceMatcher(None, old, new, autojunk=False).get_grouped_opcodes(3):
        _, a, _, b, _ = group[0]
        _, _, x, _, y = group[-1]
        header = f"@@ -{a + (a < x)},{x-a} +{b + (b < y)},{y-b} @@"
        lines = []
        for tag, i, end_i, j, end_j in group:
            if tag == "equal":
                for k in range(end_i - i):
                    lines.append(dict(type="ctx", old_no=i+k+1, new_no=j+k+1, text=old[i+k]))
            else:
                stats["removed"] += end_i - i
                stats["added"] += end_j - j
                for k in range(i, end_i):
                    lines.append(dict(type="del", old_no=k+1, new_no=None, text=old[k]))
                for k in range(j, end_j):
                    lines.append(dict(type="add", old_no=None, new_no=k+1, text=new[k]))
        hunks.append(dict(header=header, lines=lines))
    return stats, hunks


def public_error(error):
    if not error:
        return None
    # Collector exceptions can contain local filenames or transient request URLs.
    error = re.sub(r"https?://\S+|(?:^|\s|['\"])/\S+", " […]", error)
    return " ".join(error.split())[:300]


def record_run(run, row, refs, kind):
    run["counts"][row["result"]] += 1
    if kind == "changed":
        run["changed"] += 1
    if row["result"] != "failed":
        for ref in refs:
            if ref.get("school") and ref["area"] in ("campus", "admissions"):
                run[ref["area"]].add(int(ref["school"]))


def run_summary(run, total):
    counts = run["counts"]
    return dict(run["info"], ok=counts.total()-counts["failed"], failed=counts["failed"],
                baseline=counts["baseline"], changed=run["changed"], incomparable=counts["incomparable"],
                schools_campus_ok=len(run["campus"]), schools_admissions_ok=len(run["admissions"]),
                schools_any_ok=len(run["campus"] | run["admissions"]), total_schools=total)


def source_history(db, url, rows, meta, recent, snapshots):
    commits, checks = [], deque(maxlen=52)
    last_changed = None
    for row in rows:
        sha, result, observed = row["text_sha"], row["result"], row["observed"]
        refs = json.loads(row["refs"])
        error = public_error(row["error"])
        checks.appendleft(dict(run=row["run"], check_id=row["id"], observed=observed,
                               result=result, error=error, short_sha=sha and sha[:8]))
        parent = commits[-1] if commits else None
        kind = KINDS.get(result)
        if result != "failed":
            if not sha:
                raise ValueError(f'Check {row["id"]} has no text')
            if not parent or kind == "initial":
                kind = "initial"
                parent = None
            elif not kind and parent["text_sha"] != sha:
                kind = "changed"
            if kind:
                if sha not in snapshots:
                    snapshots[sha] = text_object(db, sha)
                before = snapshots[parent["text_sha"]] if parent else None
                stats, diff = line_diff(before, snapshots[sha])
                identity, _ = identify(url, refs, meta)
                commits.append(dict(identity, commit_id=f'c{row["id"]}', check_id=row["id"],
                                    run=row["run"], short_sha=sha[:8], text_sha=sha,
                                    parent_check_id=parent and parent["check_id"],
                                    parent_commit_id=parent and parent["commit_id"],
                                    parent_short_sha=parent and parent["short_sha"],
                                    kind=kind, result=result, observed=observed,
                                    observed_date=observed[:10], final_url=row["final_url"] or url,
                                    verified_dates=set(), verified_count=0, stats=stats, diff=diff))
                if kind == "changed":
                    last_changed = observed
            current = commits[-1]
            current["last_verified"] = observed
            current["verified_dates"].add(observed[:10])
            current["verified_count"] += 1
        if row["run"] in recent:
            record_run(recent[row["run"]], row, refs, kind)
    for commit in commits:
        commit["verified_dates"] = sorted(commit["verified_dates"])
    identity, nums = identify(url, refs, meta)
    latest = commits[-1] if commits else None
    text = snapshots[latest["text_sha"]] if latest else None
    if text and len(encoded := text.encode()) > TEXT_LIMIT:
        text = encoded[:TEXT_LIMIT].decode("utf-8", errors="ignore") + "\n[… 截断 / truncated …]"
    source = dict(identity, latest_result=result, latest_error=error, last_checked=observed,
                  changed_this_run=bool(latest and latest["kind"] == "changed"
                                        and latest["check_id"] == row["id"]),
                  active=row["run"] == next(iter(recent)), last_changed=last_changed,
                  final_url=latest["final_url"] if latest else url,
                  last_success=latest and latest["last_verified"],
                  current_commit_id=latest and latest["commit_id"],
                  current_sha=latest and latest["text_sha"], current_text=text,
                  revision_count=len(commits), change_count=sum(c["kind"] == "changed" for c in commits),
                  checks=list(checks))
    return source, commits, nums


def rollup(sources):
    active = [s for s in sources if s["active"]]
    ok = [s for s in active if s["latest_result"] != "failed"]
    status = "current"
    if not ok:
        status = "unreachable"
    elif any(s["changed_this_run"] for s in ok):
        status = "changed"
    elif len(ok) < len(active):
        status = "partial"
    counts = dict(total_sources=len(active), ok_sources=len(ok), failed_sources=len(active)-len(ok),
                  revision_count=sum(s["revision_count"] for s in sources),
                  change_count=sum(s["change_count"] for s in sources), status=status)
    for area in ("campus", "admissions", "platform"):
        counts[area + "_total"] = sum(s["area"] == area for s in active)
        counts[area + "_ok"] = sum(s["area"] == area for s in ok)
    dates = {k: max((s[k] for s in sources if s[k]), default=None)
             for k in ("last_checked", "last_changed")}
    return counts, dates


def excerpt(commit, snapshots):
    if commit["kind"] == "initial":
        return ["+" + line[:240] for line in snapshots[commit["text_sha"]].splitlines()[:12]]
    out = []
    for hunk in commit["diff"]:
        out.append(hunk["header"])
        for line in hunk["lines"]:
            sign = {"add": "+", "del": "-", "ctx": " "}[line["type"]]
            out.append(sign + line["text"][:240])
            if len(out) >= 12:
                return out[:12]
    return out


def newest(commit):
    return commit["observed"], commit["check_id"]


def export(db, out, meta):
    schools = {s["num"]: s for s in meta["schools"]}
    if any(not re.fullmatch(r"[A-Za-z0-9_-]+", s["slug"]) for s in schools.values()):
        raise ValueError("Invalid school slug")
    recent = {r["id"]: dict(info=dict(r), counts=Counter(), changed=0, campus=set(), admissions=set())
              for r in db.execute("SELECT id,started,finished,expected FROM runs "
                                  "WHERE finished IS NOT NULL ORDER BY id DESC LIMIT 20")}
    if not recent:
        raise ValueError("No completed runs to publish")
    base = dict(schema_version=VERSION, generated_at=datetime.now(UTC).isoformat(timespec="seconds"),
                latest_run_id=next(iter(recent)))
    groups = {num: [] for num in schools}
    shared, snapshots, timeline = [], {}, []
    rows = db.execute("""
        SELECT c.id,c.run,c.url,c.refs,c.observed,c.result,c.error,c.final_url,c.text_sha
        FROM checks c JOIN runs r ON c.run=r.id WHERE r.finished IS NOT NULL
        ORDER BY c.url,c.id
    """)
    changes = 0
    for url, history in groupby(rows, lambda r: r["url"]):
        source, commits, nums = source_history(db, url, history, meta, recent, snapshots)
        if not source["active"] and source["revision_count"] == 0:
            continue
        if source["shared_platform"]:
            shared.append((source, commits))
        badges = []
        for num in sorted(nums):
            groups[num].append((source, commits))
            badges.append({k: schools[num][k] for k in ("num", "id", "slug", "short", "zh")})
        timeline.extend((c, badges) for c in commits)
        changes += source["change_count"]

    for folder in (out, out / "schools"):
        if folder.is_symlink():
            raise ValueError("Publish directories must not be symbolic links")
        if not folder.exists():
            folder.mkdir(parents=True)
            folder.chmod(0o755)
    summaries = []
    for num, entries in [*groups.items(), (None, shared)]:
        info = dict(schools[num]) if num else {"slug": "platforms"}
        info.pop("platform", None)
        sources = [s for s, _ in entries]
        counts, dates = rollup(sources)
        commits = sorted((c for _, history in entries for c in history), key=newest, reverse=True)
        objects = {c["text_sha"]: snapshots[c["text_sha"]] for c in commits}
        doc = dict(base, **info, **dates, summary=counts, sources=sources, commits=commits,
                   snapshots=objects)
        atomic_json(out / "schools" / (info["slug"] + ".json"), doc)
        if num:
            summaries.append({**info, **dates, **counts})

    platforms = []
    for name in PLATFORMS:
        counts, dates = rollup([s for s, _ in shared if s["platform"] == name])
        platforms.append(dict(name=name, **counts, **dates))
    runs = [run_summary(r, len(schools)) for r in recent.values()]
    log = []
    timeline.sort(key=lambda pair: newest(pair[0]), reverse=True)
    for commit, badges in timeline[:500]:
        item = {k: v for k, v in commit.items() if k not in (
            "text_sha", "diff", "verified_dates", "authority", "page_date", "scope")}
        log.append(dict(item, schools=badges, excerpt_diff=excerpt(commit, snapshots)))
    totals = dict(total_commits=len(timeline), total_changes=changes)
    atomic_json(out / "timeline.json", dict(base, **totals, commits=log))
    atomic_json(out / "summary.json", dict(base, **totals, latest_run=runs[0], recent_runs=runs,
                                            schools=summaries, platforms=platforms))


def publish(db_path, out, meta):
    if db_path.resolve().is_relative_to(out.resolve()):
        raise ValueError("The private archive must be outside the public directory")
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")  # Consistent across runs, checks and object reads.
        export(db, out, meta)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=Path("/var/lib/aischool/history.sqlite3"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--meta", type=Path, help="school_meta.json (default: derive from checkout)")
    parser.add_argument("--build-meta", type=Path, help="write standalone metadata and exit")
    args = parser.parse_args()
    if args.build_meta:
        atomic_json(args.build_meta, build_meta())
        return
    if not args.out:
        parser.error("--out is required for publication")
    meta = json.loads(args.meta.read_text(encoding="utf-8")) if args.meta else build_meta()
    publish(args.db, args.out, meta)


if __name__ == "__main__":
    main()
