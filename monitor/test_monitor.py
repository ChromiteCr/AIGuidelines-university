import io
import json
import sqlite3
import unittest
from contextlib import redirect_stdout
from email.message import Message
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlsplit

import fetch
import monitor
import sources

URL = "https://university.example/policy"
RULE = "Students must check their course rules before using a tool. " * 3


def page_data(path, **records):
    return json.dumps({"path": path, "result": {"data": records}}).encode()


class Sources(unittest.TestCase):
    def test_shared_platform_and_full_sources(self):
        registry = sources.registry()
        self.assertTrue(any({ref["area"] for ref in refs} == {"admissions", "platform"}
                            for refs in registry.values()))
        self.assertTrue(any(url.startswith("https://tll.mit.edu/") for url in registry))
        self.assertFalse(any("chatgpt.com/share" in url for url in registry))

    def test_audited_registry(self):
        registry = sources.registry()
        audit = json.loads(sources.OVERRIDES.read_text(encoding="utf-8"))
        self.assertTrue(registry.keys().isdisjoint(audit["retired"]))
        for area in ("campus", "admissions"):
            self.assertEqual({r["school"] for refs in registry.values() for r in refs if r["area"] == area},
                             {f"{i:02}" for i in range(1, 53)})
        for url, refs in registry.items():
            self.assertEqual(urlsplit(url).scheme, "https")
            for ref in refs:
                self.assertEqual(urlsplit(ref.get("final_url", url)).scheme, "https")
        for original, change in audit["overrides"].items():
            url = change.get("canonical_url", original)
            if url != original:
                self.assertNotIn(original, registry)
            ref = next(r for r in registry[url] if r["original_url"] == original)
            self.assertTrue(ref["migration_note"])
            if "data_url" in change:
                self.assertEqual(urlsplit(ref["data_url"]).netloc, urlsplit(url).netloc)
                self.assertEqual(ref["expected_path"].rstrip("/"), urlsplit(url).path.rstrip("/"))
                self.assertEqual(ref["data_format"], change["data_format"])
            else:
                self.assertEqual(ref["final_url"], change.get("final_url", url))
        graduate, = registry["https://www.ox.ac.uk/admissions/graduate/application-guide/"
                             "starting-your-application/using-artificial-intelligence-in-your-graduate-application"]
        self.assertEqual(graduate["scope"], "graduate")
        self.assertNotIn("page_date", graduate)
        for source in audit["additions"]:
            refs = registry[source["url"]]
            self.assertIn({k: v for k, v in source.items() if k != "url"}, refs)
            if source["authority"].startswith("official-") and "partner" in source["authority"]:
                self.assertEqual({(r["area"], r["school"]) for r in refs},
                                 {("admissions", source["school"])})

    def test_supplemental_source_requires_scope_and_publisher(self):
        audit = json.loads(sources.OVERRIDES.read_text(encoding="utf-8"))
        with patch.object(sources, "OVERRIDES") as file:
            for field in ("publisher", "scope", "authority", "migration_note"):
                with self.subTest(field=field):
                    extra = dict(audit["additions"][0], **{field: ""})
                    file.read_text.return_value = json.dumps({**audit, "additions": [extra]})
                    with self.assertRaisesRegex(ValueError, "Incomplete supplemental"):
                        sources.registry()

    def test_reject_wrong_origin_scheme_and_path_in_registry(self):
        audit = json.loads(sources.OVERRIDES.read_text(encoding="utf-8"))
        route = audit["overrides"]["https://www.commonapp.org/fraud-policy/"]
        with patch.object(sources, "OVERRIDES") as file:
            for prefix in ("https://other.example", "http://www.commonapp.org", "https://www.commonapp.org/wrong"):
                route["data_url"] = prefix + "/page-data/fraud-policy/page-data.json"
                file.read_text.return_value = json.dumps(audit)
                with self.subTest(prefix=prefix), self.assertRaises(ValueError):
                    sources.registry()

    def test_robots_review_rejects_other_origins_and_changed_redirects(self):
        audit = json.loads(sources.OVERRIDES.read_text(encoding="utf-8"))
        origin, review = next(iter(audit["robots_reviews"].items()))
        with patch.object(sources, "OVERRIDES") as file:
            for host, entry in [("https://other.example", review),
                                (origin, dict(review, redirects={})),
                                (origin, dict(review, paths=["/*"]))]:
                file.read_text.return_value = json.dumps({**audit, "robots_reviews": {host: entry}})
                with self.subTest(host=host), self.assertRaisesRegex(ValueError, "review"):
                    sources.registry()

    def test_main_text_and_block_page(self):
        html = f"<nav>v1</nav><main>{RULE}<script>abc</script></main>"
        self.assertEqual(fetch.extract(html.encode(), "text/html"), RULE.strip())
        with self.assertRaises(ValueError):
            fetch.extract(f"<title>Just a moment...</title>{RULE}".encode(), "text/html")

    def test_libguides_preserves_tabpanels_but_not_menus(self):
        html = f"""<body><div role="banner">brand</div><main>
            <section id="s-lib-ctabs-32990471" role="navigation">
              <ul class="nav nav-tabs"><li>menu</li></ul><div role="tablist">tabs</div>
              <div role="tabpanel">MLA citations: {RULE}</div>
            </section>
            <div role="navigation"><ul class="nav">control</ul><div class="tab-content">APA examples</div></div>
            <div role="navigation">links</div><div class="breadcrumb">trail</div>
            <div aria-label="Breadcrumb">home</div></main><div role="contentinfo">end</div></body>"""
        self.assertEqual(fetch.extract(html.encode(), "text/html"), f"MLA citations: {RULE.strip()}\nAPA examples")

    def test_orphaned_swarthmore_sections(self):
        html = f"""<html><body><main>Schedule {RULE * 4}</main></body>
            <div class="sect1">Academic honesty {RULE * 7}</div>
            <div class="sect1">Generative AI prohibited</div></html>"""
        self.assertIn("Generative AI prohibited", fetch.extract(html.encode(), "text/html"))

    def test_cornell_title_only_main_and_normal_outer_main(self):
        html = f"""<body>branding<main>Application help</main>
            <div class="layout-content">{RULE * 4}</div></body>"""
        self.assertEqual(fetch.extract(html.encode(), "text/html"), (RULE * 4).strip())
        html = f"<body>branding<main>Outer text<section role='main'>{RULE * 4}</section></main></body>"
        self.assertEqual(fetch.extract(html.encode(), "text/html"), "Outer text\n" + (RULE * 4).strip())

    def test_commonapp_scoped_processed_html_and_path(self):
        item = dict(field_title="Disclosure", field_text={"processed":
                    f"<p>Keep <strong>your</strong> work.</p><style>noise</style><p>{RULE}</p><script>bad()</script>"})
        component = dict(field_heading="Fraud", relationships={"field_items": [item]},
                         field_text={"processed": "<p>Policy overview</p>"})
        raw = page_data("/fraud-policy", nodeTextPage=dict(title="Policy",
                        relationships={"field_components": [component]}), other=item)
        text = fetch.extract_json(raw, "commonapp_gatsby", "/fraud-policy/")
        self.assertEqual(text, "Policy\nFraud\nPolicy overview\nDisclosure\nKeep your work.\n" + RULE.strip())
        with self.assertRaisesRegex(ValueError, "path"):
            fetch.extract_json(raw, "commonapp_gatsby", "/other/")
        with self.assertRaisesRegex(ValueError, "empty"):
            fetch.extract_json(page_data("/p", nodeTextPage={"title": "Shell"}), "commonapp_gatsby", "/p")

    def test_contentful_rich_text_excludes_other_pages_and_metadata(self):
        def leaf(text):
            return dict(nodeType="text", value=text)
        doc = dict(nodeType="document", content=[
            dict(nodeType="heading-2", content=[leaf("Own voice")]),
            dict(nodeType="paragraph", content=[leaf("Write "), dict(nodeType="hyperlink",
                 data={"uri": "https://bad.example"}, content=[leaf("independently.")])]),
            dict(nodeType="unordered-list", content=[dict(nodeType="list-item", content=[leaf(RULE)])])])
        qa = dict(question="What is allowed?", answer={"raw": json.dumps(doc)})
        page = dict(pageTitle="FAQ", gridSystem=[{"rightColumn": [
                    {"contentTitle": "Essays", "questionsAndAnswers": [qa]}]}],
                    slug="private-slug", metadata={"title": "Unrelated"})
        raw = page_data("/faq/", contentfulCaPage=page, allContentfulCaPage={"title": "Sibling", "raw": "invalid"})
        self.assertEqual(fetch.extract_json(raw, "uchicago_contentful", "/faq"),
                         "FAQ\nEssays\nWhat is allowed?\nOwn voice\nWrite independently.\n" + RULE.strip())
        with self.assertRaisesRegex(ValueError, "path"):
            fetch.extract_json(raw, "uchicago_contentful", "/faq/subpage")
        with self.assertRaisesRegex(ValueError, "contentfulCaPage"):
            fetch.extract_json(page_data("/faq", allContentfulCaPage=page), "uchicago_contentful", "/faq")
        with self.assertRaisesRegex(ValueError, "blocked"):
            fetch.extract_json(page_data("/faq", contentfulCaPage=dict(title="Access Denied " + RULE)),
                               "uchicago_contentful", "/faq")

    def test_json_robots_and_archive_identity(self):
        url = "https://www.commonapp.org/fraud-policy/"
        refs = sources.registry()[url]
        data_url = refs[0]["data_url"]
        for path in ("/fraud-policy/", "/page-data/"):
            client = fetch.Collector({url: refs})
            with self.subTest(path=path), patch.object(fetch.Origin, "request", return_value=(
                    200, {}, f"User-agent: *\nDisallow: {path}".encode())) as request:
                with self.assertRaisesRegex(ValueError, "disallowed"):
                    client.fetch(url, None)
                request.assert_called_once_with("https://www.commonapp.org/robots.txt",
                                                {"Accept": "text/plain, */*;q=0.1"}, 1024 * 1024)
        client = fetch.Collector({url: refs})
        meta = Message()
        meta["Content-Type"] = "application/json; charset=utf-8"
        raw = page_data("/fraud-policy", nodeTextPage=dict(title="Fraud", field_text={"processed": RULE}))
        with patch.object(fetch.Origin, "request", side_effect=[
                (200, {}, b"User-agent: *\nAllow: /"), (200, meta, raw), (304, meta, b"")]) as request:
            doc = client.fetch(url, None)
            self.assertEqual((doc.url, doc.mime, doc.raw, doc.text), (url, "application/json", raw, "Fraud\n" + RULE.strip()))
            self.assertEqual(request.call_args.args[:2], (data_url, {"Accept": "application/json"}))
            with self.assertRaisesRegex(ValueError, "304"):
                client.fetch(url, None)
        old = dict(final_url=url, parser=fetch.PARSER, etag='"same"', modified=None,
                   refs=json.dumps([dict(data_url="https://www.commonapp.org/previous.json")]))
        with patch.object(fetch.Origin, "request", return_value=(304, Message(), b"")) as request:
            with self.assertRaisesRegex(ValueError, "304"):
                client.fetch(url, old)
            old["refs"] = json.dumps(refs)
            self.assertIsNone(client.fetch(url, old))
            self.assertEqual(request.call_args.args[1]["If-None-Match"], '"same"')
        refs[0]["data_url"] = "https://different.example/page-data.json"
        with patch.object(fetch.Origin, "request") as request, self.assertRaisesRegex(ValueError, "route"):
            client.fetch(url, None)
        request.assert_not_called()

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

    def test_tisch_plain_robots_with_html_mime_still_enforces_rules(self):
        url = "https://tisch.nyu.edu/grad-film/policy"
        plain = b"User-agent: *\r\nDisallow: /search\r\nDisallow: /grad-film/private"
        headers = {"Content-Type": "text/html;charset=utf-8"}
        origin = fetch.Origin()
        with patch.object(origin, "request", side_effect=[(200, headers, plain), (200, {}, b"page")]) as get:
            self.assertEqual(origin.get(url, {})[2], b"page")
            self.assertEqual(get.call_args_list[0].args[1], {"Accept": "text/plain, */*;q=0.1"})
            with self.assertRaisesRegex(ValueError, "disallowed"):
                origin.get("https://tisch.nyu.edu/grad-film/private", {})
            self.assertEqual(get.call_count, 2)
        for target, body in [(URL, plain), (url, plain + b"\n<html>Denied</html>"),
                             (url, b"User-agent: *\nDisallow:\n403 Forbidden")]:
            with self.subTest(target=target), patch.object(fetch.Origin, "request", return_value=(200, headers, body)):
                with self.assertRaisesRegex(ValueError, "robots unavailable"):
                    fetch.Origin().robots(target)

    def test_blogger_challenge_is_not_a_canonical_redirect(self):
        url = "https://uvaapplication.blogspot.com/p/about-this-blog.html"
        client = fetch.Collector({url: []})
        with patch.object(fetch.Origin, "get", return_value=(
                302, {"Location": "https://www.google.com/sorry/index?continue=redacted"}, b"")) as get:
            with self.assertRaisesRegex(ValueError, "^publisher redirected to Google verification$"):
                client.fetch(url, None)
            get.assert_called_once()

    def test_optional_transport_handles_unavailable_curl_and_keeps_request_single_attempt(self):
        with patch("fetch.subprocess.Popen", side_effect=FileNotFoundError), patch(
                "fetch.cffi_request", return_value=(200, Message(), b"User-agent: *")) as fallback:
            fetch.Origin().robots(URL)
            self.assertEqual(fallback.call_args.args[1]["Accept"], "text/plain, */*;q=0.1")
        with patch("fetch.subprocess.Popen", side_effect=FileNotFoundError), patch.dict(
                "sys.modules", {"curl_cffi": None}):
            with self.assertRaisesRegex(ValueError, "curl_cffi not installed"):
                fetch.Origin().request(URL, {}, 512)
        with patch("fetch.subprocess.Popen") as popen, patch("fetch.cffi_request") as fallback:
            proc = popen.return_value.__enter__.return_value
            proc.wait.return_value = 0
            for code in (403, 405, 406, 202):
                proc.stdout = io.BytesIO(f"HTTP/2 {code}\r\n\r\n".encode())
                self.assertEqual(fetch.Origin().request(URL, {}, 512)[0], code)
            fallback.assert_not_called()

    def test_optional_transport_honors_host_backoff(self):
        origin = fetch.Origin()
        with patch("fetch.subprocess.Popen", side_effect=FileNotFoundError), patch(
                "fetch.cffi_request", return_value=(503, {"Retry-After": "0"}, b"")) as fallback:
            with self.assertRaisesRegex(ValueError, "server requested backoff"):
                origin.get(URL, {})
            with self.assertRaisesRegex(ValueError, "skipped after host backoff"):
                origin.get(URL + "/second", {})
            self.assertEqual(fallback.call_count, 1)

    def test_optional_client_limits_decoded_chunks_and_closes_handle(self):
        library = MagicMock()
        options = {}
        client = library.Curl.return_value
        client.setopt.side_effect = options.__setitem__

        def perform():
            options[library.CurlOpt.HEADERDATA].write(b"HTTP/2 200\r\nContent-Encoding: gzip\r\n\r\n")
            write = options[library.CurlOpt.WRITEFUNCTION]
            write(b"abc")
            write(b"def")

        client.perform.side_effect = perform
        with patch.dict("sys.modules", {"curl_cffi": library}):
            self.assertEqual(fetch.cffi_request(URL, {}, 6)[2], b"abcdef")
            with self.assertRaisesRegex(ValueError, "response too large"):
                fetch.cffi_request(URL, {}, 5)
        self.assertEqual(client.close.call_count, 2)
        self.assertEqual(options[library.CurlOpt.FOLLOWLOCATION], 0)
        self.assertEqual(options[library.CurlOpt.USERAGENT], fetch.AGENT.encode())

    def test_chrome_profile_has_same_limits_and_declares_collector(self):
        library = MagicMock()
        profile = MagicMock(DEFAULT_CHROME="chrome-test")
        client = library.Curl.return_value
        client.impersonate.return_value = 0
        options = {}
        client.setopt.side_effect = options.__setitem__
        client.perform.side_effect = lambda: options[library.CurlOpt.HEADERDATA].write(b"HTTP/2 200\r\n\r\n")
        with patch.dict("sys.modules", {"curl_cffi": library, "curl_cffi.requests.impersonate": profile}):
            fetch.cffi_request(URL, {}, 1024, chrome=True)
        client.impersonate.assert_called_once_with("chrome-test")
        self.assertIn(f"X-Observatory: {fetch.AGENT}".encode(), options[library.CurlOpt.HTTPHEADER])
        self.assertEqual(options[library.CurlOpt.FOLLOWLOCATION], 0)
        self.assertEqual(options[library.CurlOpt.MAXFILESIZE_LARGE], 1024)
        client.close.assert_called_once()

    @patch("fetch.time.sleep")
    def test_fallback_rechecks_robots_and_preserves_stricter_rule_and_rate(self, sleep):
        for blocked in [(status, {}, b"") for status in (202, 403, 405, 406)] + [
                (200, {}, b"<title>Just a moment...</title>"),
                (200, {}, b"<script>window.gokuProps = {};</script>")]:
            client = fetch.Collector({URL: []})
            origin = client.origins["university.example"]
            meta = Message()
            meta["Content-Type"] = "text/plain"
            with self.subTest(blocked=blocked), patch.object(origin, "curl", side_effect=[
                    (200, {}, b"User-agent: *\nDisallow: /other\nRequest-rate: 2/30"), blocked]), patch(
                    "fetch.cffi_request", side_effect=[
                        (200, {}, b"User-agent: *\nCrawl-delay: 5"), (200, meta, RULE.encode())]) as alt:
                doc = client.fetch(URL, None)
                self.assertEqual((doc.transport, doc.text), ("curl_cffi", RULE.strip()))
                self.assertEqual([call.args[0] for call in alt.call_args_list],
                                 ["https://university.example/robots.txt", URL])
                self.assertTrue(all(call.kwargs["chrome"] for call in alt.call_args_list))
                self.assertGreater(sleep.call_args.args[0], 14)
                with self.assertRaisesRegex(ValueError, "disallowed"):
                    origin.get("https://university.example/other", {})
                self.assertEqual(alt.call_count, 2)

    @patch("fetch.time.sleep")
    def test_explicit_denial_from_either_transport_stops_before_document(self, _sleep):
        deny = (200, {}, b"User-agent: AISchoolObservatory\nDisallow: /policy")
        refused = (403, {}, b"")
        for plain, expected_calls in [([deny], 0), ([refused], 1),
                                      ([(200, {}, b"User-agent: *\nAllow: /"), refused], 1)]:
            with self.subTest(plain=plain), patch.object(fetch.Origin, "curl", side_effect=plain), patch(
                    "fetch.cffi_request", return_value=deny) as alt:
                with self.assertRaisesRegex(ValueError, "disallowed"):
                    fetch.Origin().get(URL, {})
                self.assertEqual(alt.call_count, expected_calls)
                if expected_calls:
                    self.assertEqual(alt.call_args.args[0], "https://university.example/robots.txt")

    @patch("fetch.time.sleep")
    def test_unc_review_never_overrides_robots_or_host_backoff(self, _sleep):
        url = "https://admissions.unc.edu/application-prompts-for-2025-2026/"
        registry = {url: sources.registry()[url]}
        robots = "https://admissions.unc.edu/robots.txt"
        allow = (200, {}, b"User-agent: *\nCrawl-delay: 10")
        with patch.object(fetch.Origin, "curl", return_value=allow) as plain, patch(
                "fetch.cffi_request", side_effect=[allow, (403, {"Retry-After": "60"}, b"")]) as alt:
            client = fetch.Collector(registry)
            with self.assertRaisesRegex(ValueError, "server requested backoff"):
                client.fetch(url, None)
            with self.assertRaisesRegex(ValueError, "skipped after host backoff"):
                client.fetch(url, None)
            self.assertEqual([c.args[0] for c in plain.call_args_list], [robots])
            self.assertEqual([c.args[0] for c in alt.call_args_list], [robots, url])
        with patch.object(fetch.Origin, "curl", return_value=(
                200, {}, b"User-agent: *\nDisallow: /")), patch("fetch.cffi_request") as alt:
            with self.assertRaisesRegex(ValueError, "disallowed"):
                fetch.Collector(registry).fetch(url, None)
            alt.assert_not_called()

    @patch("fetch.time.sleep")
    def test_interactive_backoff_and_repeated_challenge_fail_closed(self, _sleep):
        for status, headers, body in [(405, {}, b"<title>Human Verification</title>"),
                                      (403, {"x-amzn-waf-action": "captcha"}, b""),
                                      (200, {}, b'<div class="cf-turnstile">'),
                                      (403, {"Retry-After": "30"}, b""),
                                      (403, {}, b"User-agent: *\nDisallow: /")]:
            with self.subTest(body=body), patch.object(fetch.Origin, "curl", return_value=(
                    status, headers, body)), patch("fetch.cffi_request") as alt:
                with self.assertRaises(ValueError):
                    fetch.Origin().get(URL, {})
                alt.assert_not_called()
        with patch.object(fetch.Origin, "curl", return_value=(202, {}, b"")), patch(
                "fetch.cffi_request", return_value=(200, {}, b"Access Denied")) as alt:
            origin = fetch.Origin()
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "robots unavailable"):
                    origin.get(URL, {})
            alt.assert_called_once()

    @patch("fetch.time.sleep")
    def test_reviewed_waseda_robots_only_permits_exact_routes_and_live_rules_win(self, _sleep):
        url = "https://www.waseda.jp/inst/weekly/features/specialissue-ai?lng=en"
        registry = {url: sources.registry()[url]}
        final = registry[url][0]["final_url"]
        body = b'<html><title>Attention Required! | Cloudflare</title><div id="cf-error-details">'
        refusal = (403, {"Server": "cloudflare"}, body)
        meta = Message()
        meta["Content-Type"] = "text/plain"
        client = fetch.Collector(registry)
        with patch.object(fetch.Origin, "curl", return_value=refusal), patch("fetch.cffi_request", side_effect=[
                refusal, (301, {"Location": final}, b""), (200, meta, RULE.encode())]) as alt:
            self.assertEqual(client.fetch(url, None).url, final)
            with self.assertRaisesRegex(ValueError, "outside reviewed"):
                client.origins["www.waseda.jp"].get(final + "&unreviewed", {})
            self.assertEqual(alt.call_count, 3)
        with patch.object(fetch.Origin, "curl", return_value=(403, {}, b"Forbidden")), patch(
                "fetch.cffi_request", return_value=refusal):
            with self.assertRaisesRegex(ValueError, "robots unavailable"):
                fetch.Collector(registry).fetch(url, None)
        for reply in [(200, {}, b"User-agent: *\nDisallow: /inst/"),
                      (403, {}, body), (403, refusal[1], body + b"\nDisallow: /"),
                      (403, refusal[1], body + b'<div class="cf-turnstile">')]:
            with self.subTest(reply=reply), patch.object(fetch.Origin, "curl", return_value=refusal), patch(
                    "fetch.cffi_request", return_value=reply) as alt:
                with self.assertRaises(ValueError):
                    fetch.Collector(registry).fetch(url, None)
                alt.assert_called_once()

    @patch("fetch.time.sleep")
    def test_vanderbilt_s3_forbidden_body_is_not_a_missing_key(self, _sleep):
        url = "https://admissions.vanderbilt.edu/apply/first-year-process"
        reply = (200, {"Server": "AmazonS3", "Content-Type": "text/plain"},
                 b"<html>\r\n<head><title>403 Forbidden</title></head>\r\n<body>\r\n"
                 b"<center><h1>403 Forbidden</h1></center>\r\n</body>\r\n</html>\r\n")
        with patch.object(fetch.Origin, "curl", return_value=reply) as plain, patch(
                "fetch.cffi_request", return_value=reply) as alt:
            with self.assertRaisesRegex(ValueError, "robots unavailable"):
                fetch.Collector({url: []}).fetch(url, None)
            for transport in (plain, alt):
                self.assertEqual(transport.call_args.args[0], "https://admissions.vanderbilt.edu/robots.txt")

    def test_exact_reviewed_robots_404s(self):
        for host in ("online.college.emory.edu", "writingprogram.emory.edu", "admission.gatech.edu"):
            url = f"https://{host}/policy"
            if host == "admission.gatech.edu":
                hops = ["/robots.txt/", "/404page.php", "/404page"]
                html = b"<title>Blow the Whistle! (404 error: page not found) | Undergraduate Admission</title>"
            else:
                hops = ["https://emory-wm-whsc-admin.s3.amazonaws.com/error-page/404.html"]
                html = b"<title>Error 404 | Emory University | Atlanta GA</title>"
            steps = [(302, {"Location": dest}, b"") for dest in hops] + [(200, {}, html)]
            with self.subTest(host=host), patch.object(fetch.Origin, "request", side_effect=steps):
                self.assertTrue(fetch.Origin().robots(url).can_fetch(url, fetch.AGENT))
            for marker in (b"403", b"Forbidden", b"Access Denied", b"Just a moment...", b"CAPTCHA",
                           b"<script>window._cf_chl_opt={}</script>"):
                with self.subTest(host=host, marker=marker), patch.object(
                        fetch.Origin, "request", side_effect=steps[:-1] + [(200, {}, html + marker)]):
                    with self.assertRaisesRegex(ValueError, "robots unavailable"):
                        fetch.Origin().robots(url)

    def test_no_robots_waiver_for_other_hosts_or_unreviewed_redirects(self):
        for host, reply in [
            ("admissions.vanderbilt.edu", (200, {}, b"<html><title>403 Forbidden</title></html>")),
            ("imagine.jhu.edu", (301, {"Location": "https://illd.jhu.edu/"}, b"")),
            ("illd.jhu.edu", (403, {}, b"<html>Attention Required!</html>")),
            ("online.college.emory.edu", (301, {"Location": fetch.EMORY_404 + "?other"}, b"")),
            ("other.example", (301, {"Location": fetch.EMORY_404}, b"")),
            ("writingprogram.emory.edu", (200, {}, b"<html>Error 404</html>")),
            ("admission.gatech.edu", (301, {"Location": "https://other.example/404page"}, b"")),
        ]:
            with self.subTest(host=host), patch.object(fetch.Origin, "request", return_value=reply) as get:
                with self.assertRaisesRegex(ValueError, "robots"):
                    fetch.Origin().get(f"https://{host}/policy", {})
                self.assertLessEqual(get.call_count, 2)
                self.assertEqual({c.args[0] for c in get.call_args_list}, {f"https://{host}/robots.txt"})

    def test_curl_headers_http2_http11_and_decoded_limit(self):
        responses = [b"HTTP/2 103\r\nLink: </css>\r\n\r\nHTTP/2 200", b"HTTP/1.1 200 OK"]
        for status in responses:
            with self.subTest(status=status), patch("fetch.subprocess.Popen") as popen:
                proc = popen.return_value.__enter__.return_value
                proc.wait.return_value = 0
                proc.stdout = io.BytesIO(status + b"\r\ncontent-type: text/html; charset=UTF-8\r\n"
                                         b"EtAg: abc\r\nContent-Encoding: gzip\r\nContent-Length: 3\r\n\r\nbody")
                code, meta, body = fetch.Origin().request(URL, {}, 4)
                self.assertEqual((code, meta.get_content_type(), meta["ETag"], body), (200, "text/html", "abc", b"body"))
                args, = popen.call_args.args
                self.assertEqual(args[:2], ["curl", "-q"])
                self.assertIn("--http2", args)
                self.assertIn("--compressed", args)
                self.assertIn(fetch.AGENT, args)
                self.assertNotIn("-L", args)
                self.assertNotIn("--insecure", args)
        with patch("fetch.subprocess.Popen") as popen:
            proc = popen.return_value.__enter__.return_value
            proc.stdout = io.BytesIO(b"HTTP/2 200\r\nContent-Encoding: gzip\r\n\r\n123456789")
            with self.assertRaisesRegex(ValueError, "too large"):
                fetch.Origin().request(URL, {}, 4)
            self.assertEqual(proc.stdout.read(), b"6789")
            proc.kill.assert_called_once()

    def test_retry_after_and_429_stop_siblings(self):
        for response in (b"HTTP/2 429", b"HTTP/2 403\r\nretry-after: 0",
                         b"HTTP/1.1 503 Unavailable\r\nRetry-After: Fri, 18 Dec 2026 01:00:00 GMT"):
            origin = fetch.Origin()
            with self.subTest(response=response), patch("fetch.subprocess.Popen") as popen:
                proc = popen.return_value.__enter__.return_value
                proc.stdout = io.BytesIO(response + b"\r\n\r\n")
                with self.assertRaisesRegex(ValueError, "server requested backoff: HTTP"):
                    origin.get(URL, {})
                with self.assertRaisesRegex(ValueError, "^skipped after host backoff$"):
                    origin.get(URL + "/sibling", {})
                self.assertEqual(popen.call_count, 1)

    def test_rate_and_delay_are_both_enforced(self):
        with patch.object(fetch.Origin, "request", side_effect=[
                (200, {}, b"User-agent: *\nCrawl-delay: 10\nRequest-rate: 3/60"), (200, {}, b"")]) as request:
            fetch.Origin().get(URL, {})
            request.assert_called_with(URL, {}, fetch.MAX_BYTES, 20)
        with patch.object(fetch.Origin, "request", return_value=(
                200, {}, b"User-agent: *\nCrawl-delay: 121")) as request:
            with self.assertRaisesRegex(ValueError, "crawl delay"):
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


class Canary(unittest.TestCase):
    @patch("fetch.time.sleep")
    def test_volatile_route_runs_after_siblings_without_retrying_backoff(self, _sleep):
        registry = {u: refs for u, refs in sources.registry().items()
                    if u.startswith("https://admissions.unc.edu/")}
        prompts = next(u for u in registry if "prompts" in u)
        before = {"failures": [{"url": u} for u in registry], "other_successes": [],
                  "recovered_and_added": []}
        allowed = (200, {}, b"User-agent: *\nCrawl-delay: 10")
        meta = Message()
        meta["Content-Type"] = "text/plain"

        def reply(url, *args, **kwargs):
            if url.endswith("/robots.txt"):
                return allowed
            if url == prompts:
                return 403, {"Retry-After": "0"}, b""
            return 200, meta, RULE.encode()

        with patch.object(fetch.Origin, "curl", return_value=allowed), patch(
                "fetch.cffi_request", side_effect=reply), redirect_stdout(io.StringIO()) as out:
            monitor.canary(registry, before)
        *rows, summary = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(summary["counts"], {"curl_cffi": 2, "still_failed": 1})
        self.assertEqual(rows[-1]["url"], prompts)
        self.assertIn("backoff", rows[-1]["error"])

    def test_read_only_comparison_separates_canonical_and_transport_recoveries(self):
        new = URL + "/new"
        registry = {new: [{"original_url": URL}], URL + "/alt": [], URL + "/prior": []}
        before = {"failures": [{"url": URL}, {"url": URL + "/alt"}],
                  "other_successes": [{"url": URL + "/prior"}], "recovered_and_added": []}

        def fetch_doc(url, previous):
            self.assertIsNone(previous)
            if url.endswith("/prior"):
                raise ValueError("unavailable")
            return fetch.Document(url, b"body", RULE, "text/plain", transport="curl_cffi")

        with patch.object(fetch.Collector, "fetch", side_effect=fetch_doc), redirect_stdout(io.StringIO()) as out:
            self.assertEqual(monitor.canary(registry, before), 1)
        *rows, summary = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(summary, {"urls": 3, "ok": 2, "failed": 1, "counts": {
            "regression": 1, "canonical": 1, "curl_cffi": 1}})
        canonical = next(row for row in rows if row["url"] == new)
        self.assertEqual(canonical["previous_url"], URL)
        self.assertEqual(canonical["chars"], len(RULE))
        self.assertIn("course rules", canonical["excerpt"])
        with patch.object(fetch.Collector, "fetch") as request:
            with self.assertRaisesRegex(ValueError, "complete baseline"):
                monitor.canary({new: registry[new]}, before)
            request.assert_not_called()


class Archive(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA foreign_keys=ON")

    def test_parser_upgrade_compares_text_and_final_url_before_version(self):
        self.db.executescript(monitor.SCHEMA)
        original = fetch.Document(URL, b"original", RULE, "text/html")
        self.db.execute("INSERT INTO runs(expected) VALUES (1)")
        with patch.object(monitor, "PARSER", "b1.1"):
            monitor.record(self.db, 1, URL, [], None, original)
        old = monitor.latest(self.db, URL)
        for doc, expected in [
            (original, "unchanged"),
            (fetch.Document(URL, b"redesign", RULE, "text/html"), "markup_only"),
            (fetch.Document(URL, b"original", RULE + "Recovered panel.", "text/html"), "incomparable"),
            (fetch.Document(URL + "/new", b"original", RULE, "text/html"), "incomparable"),
        ]:
            run = self.db.execute("INSERT INTO runs(expected) VALUES (1)").lastrowid
            self.assertEqual(monitor.record(self.db, run, URL, [], old, doc), expected)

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
                        monitor.collect(self.db, Path("."), registry)
                else:
                    monitor.collect(self.db, Path("."), registry)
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
                monitor.collect(self.db, Path("."), {URL: []})
            get.assert_not_called()
