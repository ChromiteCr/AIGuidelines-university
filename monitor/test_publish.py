import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest.mock import patch

import publish


URL = "https://school.example/policy"
REFS = [{"area": "campus", "school": "02", "title": "Course rules", "publisher": "Academic office"}]
ORIGINAL = "\n".join(["Keep a record.", "Discuss all use."] +
                     [f"Section {n}: cite your sources." for n in range(12)] + ["Ask first."])
UPDATED = ORIGINAL.replace("Discuss all use.", "Disclose AI.\nInclude prompts.").replace("Ask first.", "Ask in writing.")


class Publication(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta = publish.build_meta()

    def setUp(self):
        folder = tempfile.TemporaryDirectory(dir=".")
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "archive #1.sqlite3"
        self.out = self.path.parent / "live"
        self.db = sqlite3.connect(self.path)
        self.addCleanup(self.db.close)
        # No collector dependencies: a public export must not even select raw objects.
        self.db.executescript("""
            CREATE TABLE runs(id INTEGER PRIMARY KEY, started TEXT, finished TEXT, expected INTEGER);
            CREATE TABLE objects(sha TEXT PRIMARY KEY, compressed BLOB);
            CREATE TABLE checks(id INTEGER PRIMARY KEY, run INTEGER, url TEXT, refs TEXT,
                observed TEXT, result TEXT, error TEXT, final_url TEXT, text_sha TEXT,
                raw_sha TEXT DEFAULT 'PRIVATE', etag TEXT DEFAULT 'SECRET');
        """)

    def check(self, run, result, text=ORIGINAL, url=URL, refs=REFS, final=None, day=None):
        stamp = f"2026-12-{day or run:02d} 08:00:00"
        sha = error = None
        if result != "failed":
            sha = hashlib.sha256(text.encode()).hexdigest()
            self.db.execute("INSERT OR IGNORE INTO objects VALUES(?,?)", (sha, zlib.compress(text.encode())))
        else:
            error = "HTTP 503: service unavailable"
        self.db.execute("INSERT OR IGNORE INTO runs VALUES(?,?,?,0)", (run, stamp, stamp))
        self.db.execute("UPDATE runs SET expected=expected+1 WHERE id=?", (run,))
        self.db.execute("""INSERT INTO checks(run,url,refs,observed,result,error,final_url,text_sha)
                           VALUES(?,?,?,?,?,?,?,?)""",
                        (run, url, json.dumps(refs), stamp, result, error, final or url, sha))

    def read(self, path):
        return json.loads((self.out / path).read_text(encoding="utf-8"))

    def export(self):
        self.db.commit()
        publish.publish(self.path, self.out, self.meta)
        return self.read("schools/MIT.json")

    def test_verifications_and_failure(self):
        for run, result in enumerate(("baseline", "unchanged", "not_modified", "markup_only", "failed"), 1):
            self.check(run, result, day=2 if run == 3 else None)
        school = self.export()
        commit, = school["commits"]
        self.assertEqual(commit["kind"], "initial")
        self.assertEqual(commit["stats"], {"added": 15, "removed": 0, "lines": 15})
        self.assertEqual(commit["diff"], [])
        self.assertEqual(commit["verified_count"], 4)
        self.assertEqual(commit["verified_dates"], ["2026-12-01", "2026-12-02", "2026-12-04"])
        source, = school["sources"]
        self.assertEqual(source["current_commit_id"], "c1")
        self.assertEqual(source["current_text"], ORIGINAL)
        self.assertEqual(source["last_success"], commit["last_verified"])
        self.assertEqual(source["checks"][0]["error"], "HTTP 503: service unavailable")
        self.assertEqual(source["latest_error"], source["checks"][0]["error"])
        self.assertEqual([c["run"] for c in source["checks"]], [5, 4, 3, 2, 1])
        self.assertEqual(school["summary"]["status"], "unreachable")
        self.assertIsNone(school["last_changed"])

    def test_multi_hunk_revert_and_migration(self):
        self.check(1, "baseline")
        self.check(2, "unchanged")
        self.check(3, "failed")
        self.check(4, "review", UPDATED)
        self.check(5, "review")
        self.check(6, "incomparable", final=URL + "/v2")
        school = self.export()
        migration, revert, change, initial = school["commits"]
        self.assertEqual(migration["kind"], "migrated")
        self.assertEqual(migration["diff"], [])
        self.assertEqual(migration["parent_commit_id"], "c5")
        self.assertEqual(revert["short_sha"], initial["short_sha"])
        self.assertEqual(revert["parent_short_sha"], change["short_sha"])
        self.assertEqual(change["parent_commit_id"], "c1")
        self.assertEqual(change["stats"], dict(added=3, removed=2, lines=16))
        first, second = change["diff"]
        self.assertEqual(first["header"], "@@ -1,5 +1,6 @@")
        self.assertEqual(first["lines"][1], dict(type="del", old_no=2, new_no=None, text="Discuss all use."))
        self.assertEqual(first["lines"][2], dict(type="add", old_no=None, new_no=2, text="Disclose AI."))
        self.assertEqual(second["lines"][-1]["new_no"], 16)
        self.assertEqual(school["snapshots"], {initial["text_sha"]: ORIGINAL, change["text_sha"]: UPDATED})
        self.assertEqual(school["last_changed"], revert["observed"])
        self.assertEqual(school["summary"]["change_count"], 2)
        log = self.read("timeline.json")
        self.assertEqual(log["total_commits"], 4)
        self.assertEqual(log["commits"][2]["parent_check_id"], 1)
        self.assertIn("+Disclose AI.", log["commits"][2]["excerpt_diff"])
        self.assertEqual(self.read("summary.json")["latest_run"]["incomparable"], 1)

    def test_new_hash_and_unfinished_run(self):
        self.check(1, "baseline")
        self.check(2, "unchanged", UPDATED)
        self.check(3, "review")
        self.db.execute("UPDATE runs SET finished=NULL WHERE id=3")
        school = self.export()
        self.assertEqual(school["latest_run_id"], 2)
        self.assertEqual(school["summary"]["status"], "changed")
        self.assertEqual(school["commits"][0]["kind"], "changed")
        self.assertEqual(self.read("summary.json")["latest_run"]["changed"], 1)

    def test_same_second_and_large_unicode_text(self):
        text = "制度" * 60000
        self.check(1, "baseline")
        self.check(2, "review", text)
        self.check(3, "not_modified", text, day=2)
        school = self.export()
        source, = school["sources"]
        self.assertEqual(school["summary"]["status"], "current")
        self.assertTrue(source["current_text"].endswith("truncated …]"))
        self.assertEqual(school["snapshots"][source["current_sha"]], text)

    def test_retired_source_keeps_history_without_claiming_current_reachability(self):
        self.check(1, "baseline")
        self.check(2, "failed", url=URL + "/replacement")
        school = self.export()
        self.assertEqual(school["summary"]["total_sources"], 1)
        self.assertEqual(school["summary"]["status"], "unreachable")
        self.assertEqual(school["commits"][0]["url"], URL)
        self.assertFalse(school["sources"][0]["active"])

    def test_hide_only_retired_sources_without_a_snapshot(self):
        self.check(1, "failed", url=URL + "/gone")
        self.check(1, "baseline", url=URL + "/archived")
        self.check(2, "failed", url=URL + "/current")
        school = self.export()
        self.assertEqual({s["url"] for s in school["sources"]}, {URL + "/archived", URL + "/current"})
        self.assertEqual(school["commits"][0]["url"], URL + "/archived")
        self.assertEqual(self.read("summary.json")["recent_runs"][1]["failed"], 1)

    def test_exchange_channel_does_not_become_shared_uc_policy(self):
        url = "https://uceap.universityofcalifornia.edu/programs/waseda-university/how-apply"
        refs = [dict(school="49", area="admissions", scope="UC exchange applicants only",
                     authority="official-exchange-partner-guidance")]
        self.check(1, "baseline", refs=refs, url=url)
        self.export()
        school = self.read("schools/Waseda.json")
        self.assertEqual(school["sources"][0]["scope"], refs[0]["scope"])
        self.assertEqual(school["commits"][0]["scope"], refs[0]["scope"])
        self.assertEqual(school["summary"]["admissions_ok"], 1)
        self.assertEqual(self.read("schools/platforms.json")["sources"], [])
        self.assertEqual(self.read("schools/Berkeley.json")["sources"], [])

    def test_changed_takes_priority_over_partial_without_hiding_failures(self):
        self.check(1, "baseline")
        self.check(2, "review", UPDATED)
        self.check(2, "baseline", url=URL + "/second")
        self.check(2, "baseline", url=URL + "/third")
        self.check(2, "failed", url=URL + "/fourth")
        school = self.export()
        card = next(s for s in self.read("summary.json")["schools"] if s["slug"] == "MIT")
        for counts in (school["summary"], card):
            self.assertEqual(counts["status"], "changed")
            self.assertEqual((counts["ok_sources"], counts["total_sources"], counts["failed_sources"]),
                             (3, 4, 1))
        self.check(3, "unchanged", UPDATED)
        self.check(3, "failed", url=URL + "/fourth")
        self.assertEqual(self.export()["summary"]["status"], "partial")

    def test_georgetown_standalone_form_does_not_inherit_common_app(self):
        form = "https://uapply.georgetown.edu/register/firstyearapplication"
        self.check(1, "baseline", url=form, refs=[dict(school="23", area="admissions")])
        self.check(1, "baseline", url=URL + "/common", refs=[dict(id="CA1", school=None, area="platform")])
        self.export()
        school = self.read("schools/Georgetown.json")
        self.assertEqual([s["url"] for s in school["sources"]], [form])
        common = next(c for c in self.read("timeline.json")["commits"] if c["area"] == "platform")
        linked = {s["slug"] for s in common["schools"]}
        self.assertIn("Stanford", linked)
        self.assertFalse(linked & {"Georgetown", "MIT", "Berkeley", "Oxford"})

    def test_shared_and_direct_references_count_once(self):
        self.check(1, "baseline")
        self.check(1, "failed", url=URL + "/application", refs=[dict(school="02", area="admissions")])
        for code in ("UC1", "UCAS-S1", "CA1"):
            refs = [dict(id=code, school=None, area="platform")]
            if code == "UC1":
                refs.insert(0, dict(school="16", area="admissions"))
            self.check(1, "baseline", url=URL + "/" + code, refs=refs)
        school = self.export()
        self.assertEqual(school["summary"]["status"], "partial")
        self.assertEqual(school["summary"]["total_sources"], 2)
        self.assertIsNone(school["sources"][1]["current_text"])
        self.assertEqual(len(self.read("schools/platforms.json")["commits"]), 3)
        for slug, platform in (("Berkeley", "UC"), ("UCI", "UC"), ("LSE", "UCAS"), ("Yale", "Common App")):
            source, = self.read(f"schools/{slug}.json")["sources"]
            self.assertTrue(source["shared_platform"])
            self.assertEqual(source["platform"], platform)
        summary = self.read("summary.json")
        self.assertEqual(len(summary["schools"]), 52)
        self.assertEqual(summary["latest_run"]["ok"], 4)
        self.assertEqual(summary["latest_run"]["schools_any_ok"], 2)
        self.assertEqual(self.read("timeline.json")["total_commits"], 4)
        self.assertEqual([s["revision_count"] for s in summary["platforms"]], [1, 1, 1])

    def test_limits_and_atomic_output(self):
        for run in range(1, 56):
            self.check(run, "baseline" if run == 1 else "not_modified", day=1)
        old_mask = os.umask(0o077)
        try:
            school = self.export()
        finally:
            os.umask(old_mask)
        self.assertEqual(len(school["sources"][0]["checks"]), 52)
        self.assertEqual(school["commits"][0]["verified_count"], 55)
        self.assertEqual(len(self.read("summary.json")["recent_runs"]), 20)
        self.assertEqual(len(list(self.out.rglob("*.json"))), 55)
        for path in self.out.rglob("*"):
            self.assertEqual(path.stat().st_mode & 0o777, 0o755 if path.is_dir() else 0o644)
            if path.is_file():
                self.assertNotRegex(path.read_text(), "PRIVATE|SECRET|raw_sha|compressed")
        target = self.out / "summary.json"
        before = target.read_bytes()
        with patch.object(os, "replace", side_effect=OSError("write failed")), self.assertRaises(OSError):
            publish.atomic_json(target, {"partial": True})
        self.assertEqual(target.read_bytes(), before)
        self.assertFalse(list(self.out.glob(".publish-*")))

    def test_no_database_creation_or_corrupt_publication(self):
        missing = self.path.with_name("missing.sqlite3")
        with self.assertRaises(sqlite3.OperationalError):
            publish.publish(missing, self.out, self.meta)
        self.assertFalse(missing.exists())
        self.check(1, "baseline")
        self.db.execute("UPDATE objects SET compressed=?", (zlib.compress(b"wrong"),))
        with self.assertRaisesRegex(ValueError, "checksum"):
            self.export()
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
