import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import patch

import fetch
import monitor
import sources

URL = "https://university.example/policy"
RULE = "Students must check their course rules before using a tool. " * 3


class Sources(unittest.TestCase):
    def test_shared_platform_and_full_sources(self):
        registry = sources.registry()
        self.assertTrue(any({ref["area"] for ref in refs} == {"admissions", "platform"}
                            for refs in registry.values()))
        self.assertTrue(any(url.startswith("https://tll.mit.edu/") for url in registry))
        self.assertFalse(any("chatgpt.com/share" in url for url in registry))

    def test_main_text_and_block_page(self):
        html = f"<nav>v1</nav><main>{RULE}<script>abc</script></main>"
        self.assertEqual(fetch.extract(html.encode(), "text/html"), RULE.strip())
        with self.assertRaises(ValueError):
            fetch.extract(f"<title>Just a moment...</title>{RULE}".encode(), "text/html")

    def test_robots_denial_and_redirect(self):
        client = fetch.Collector({URL: []})
        origin = client.origins["university.example"]
        with patch.object(origin, "request", return_value=(
                200, {}, b"User-agent: *\nDisallow: /policy")) as request:
            with self.assertRaisesRegex(ValueError, "disallowed"):
                client.fetch(URL, None)
            self.assertEqual(request.call_count, 1)
        with patch.object(origin, "get", return_value=(
                302, {"Location": "https://elsewhere.example/"}, b"")):
            with self.assertRaisesRegex(ValueError, "homepage"):
                client.fetch(URL, None)

    def test_redirected_robots_still_applies(self):
        origin = fetch.Origin()
        with patch.object(origin, "request", side_effect=[
                (301, {"Location": "/static/robots.txt"}, b""),
                (200, {}, b"User-agent: *\nDisallow: /policy")]) as request:
            with self.assertRaisesRegex(ValueError, "disallowed"):
                origin.get(URL, {})
            self.assertEqual(request.call_count, 2)
        with patch.object(fetch.Origin, "request", return_value=(
                302, {"Location": "https://other.example/robots.txt"}, b"")) as request:
            with self.assertRaisesRegex(ValueError, "unregistered"):
                fetch.Origin().get(URL, {})
            self.assertEqual(request.call_count, 1)

    def test_conditional_only_with_prior_validator(self):
        client = fetch.Collector({URL: []})
        with patch.object(fetch.Origin, "get", return_value=(304, Message(), b"")) as get:
            with self.assertRaisesRegex(ValueError, "304"):
                client.fetch(URL, None)
            old = dict(final_url=URL, etag="v1", modified=None, parser=fetch.PARSER)
            self.assertIsNone(client.fetch(URL, old))
            get.assert_called_with(URL, {"If-None-Match": "v1"})


class Archive(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)

    def test_changes_survive_failure_and_reversion(self):
        original = fetch.Document(URL, b"original", RULE, "text/html", "v1")
        markup = fetch.Document(URL, b"redesign", RULE, "text/html", "v2")
        updated = fetch.Document(URL, b"revision", "A new rule.", "text/html", "v3")
        events = [original, markup, None, ValueError("blocked"), updated, original]
        registry = {URL: [{"school": "01", "area": "campus"}]}
        with patch.object(fetch.Collector, "fetch", side_effect=events), redirect_stdout(io.StringIO()):
            for event in events:
                if isinstance(event, Exception):
                    with self.assertRaises(SystemExit):
                        monitor.collect(self.db, Path(self.folder.name), registry)
                else:
                    monitor.collect(self.db, Path(self.folder.name), registry)
        rows = self.db.execute("SELECT * FROM checks ORDER BY id").fetchall()
        self.assertEqual([r["result"] for r in rows], [
            "baseline", "markup_only", "not_modified", "failed", "review", "review"])
        self.assertEqual(rows[4]["previous"], rows[2]["id"])
        self.assertEqual(rows[0]["raw_sha"], rows[5]["raw_sha"])
        self.assertEqual(json.loads(rows[0]["refs"]), registry[URL])
        self.assertEqual(monitor.content(self.db, rows[0]["raw_sha"]), b"original")
        with redirect_stdout(io.StringIO()) as out:
            monitor.show(self.db, "diff", rows[5]["id"])
        self.assertIn("-A new rule.", out.getvalue())
        self.assertIn("+" + RULE.strip(), out.getvalue())

    def test_low_disk_stops_before_network(self):
        with patch("monitor.shutil.disk_usage") as usage, patch.object(fetch.Collector, "fetch") as get:
            usage.return_value.free = 0
            with self.assertRaises(OSError):
                monitor.collect(self.db, Path(self.folder.name), {URL: []})
            get.assert_not_called()
