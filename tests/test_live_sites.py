import unittest
from unittest.mock import patch
from scripts.audit_live_sites import html_drift_details, classify_html_difference, compare_source_and_live, parse_title, probe_service


class LiveProbeTests(unittest.TestCase):
    @patch("scripts.audit_live_sites.urlopen")
    def test_unreachable_service_is_not_a_pass(self, opener):
        from urllib.error import HTTPError
        opener.side_effect = HTTPError("https://pitboard.jrtx.site/", 404, "Not Found", {}, None)
        _, info, error = probe_service({"repo": "pitboard", "domain": "pitboard.jrtx.site",
                                        "health_path": "/health", "title_contains": "PITBOARD"})
        self.assertIsNone(info)
        self.assertIn("404", error)

    def service_response(self, path, body, mime="text/html", status=200, url=None):
        from unittest.mock import MagicMock
        response = MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = url or "https://pitboard.jrtx.site" + path
        response.status = status
        response.headers.get_content_type.return_value = mime
        response.read.return_value = body.encode("utf-8")
        return response

    def service_spec(self):
        return {"repo": "pitboard", "domain": "pitboard.jrtx.site",
                "health_path": "/health", "title_contains": "PITBOARD"}

    @patch("scripts.audit_live_sites.urlopen")
    def test_service_requires_landing_and_health(self, opener):
        opener.side_effect = [
            self.service_response("/", "<title>Pitboard — Journal</title>"),
            self.service_response("/health", "ok\n", "text/plain"),
        ]
        repo, info, error = probe_service(self.service_spec())
        self.assertEqual(repo, "pitboard")
        self.assertIsNone(error)
        self.assertTrue(info["service_health"])
        self.assertEqual([call.args[0].full_url for call in opener.call_args_list],
                         ["https://pitboard.jrtx.site/", "https://pitboard.jrtx.site/health"])

    @patch("scripts.audit_live_sites.urlopen")
    def test_service_rejects_unhealthy_response(self, opener):
        for status, body in [(200, "unhealthy"), (503, "ok")]:
            with self.subTest(status=status, body=body):
                opener.side_effect = [
                    self.service_response("/", "<title>Pitboard</title>"),
                    self.service_response("/health", body, "text/plain", status),
                ]
                _, info, error = probe_service(self.service_spec())
                self.assertIsNone(info)
                self.assertIn("health response mismatch", error)

    @patch("scripts.audit_live_sites.urlopen")
    def test_service_rejects_wrong_landing_identity(self, opener):
        for title, mime in [("Hosting error", "text/html"), ("Pitboard", "text/plain")]:
            with self.subTest(title=title, mime=mime):
                opener.reset_mock()
                opener.side_effect = [self.service_response("/", "<title>" + title + "</title>", mime)]
                _, info, error = probe_service(self.service_spec())
                self.assertIsNone(info)
                self.assertIn("landing page", error)
                self.assertEqual(opener.call_count, 1)

    @patch("scripts.audit_live_sites.urlopen")
    def test_service_rejects_redirect(self, opener):
        opener.side_effect = [
            self.service_response("/", "<title>Pitboard</title>",
                                  url="https://other.jrtx.site/"),
        ]
        _, info, error = probe_service(self.service_spec())
        self.assertIsNone(info)
        self.assertIn("unexpected redirect", error)

    def test_drift_details_reports_inserted_tag_without_content(self):
        source = "<html><body><p>Original</p></body></html>"
        live = source.replace("</body>", '<script nonce="private">injected()</script></body>')
        details = html_drift_details(source, live)
        self.assertEqual(details, {"live-data": 1, "live-end": 1,
                                   "live-start": 1, "live-tag:script": 2})
        self.assertEqual(html_drift_details(source, source), {})
        self.assertNotIn("private", str(details))
        self.assertNotIn("injected()", str(details))

    def test_drift_exact_after_line_endings(self):
        self.assertEqual(classify_html_difference("<p>x</p>\r\n", "<p>x</p>\n"),
                         "exact-normalized")

    def test_drift_markup_spelling_only(self):
        self.assertEqual(classify_html_difference("<P class='hero'>A &amp; B</P>",
                                                  '<p class="hero">A &amp; B</p>'),
                         "same-parser-tokens")

    def test_drift_preserves_text_links_and_code(self):
        pairs = [
            ("<p>Hello world</p>", "<p>Hello  world</p>"),
            ('<a href="/old">Go</a>', '<a href="/new">Go</a>'),
            ("<script>let a = 1;</script>", "<script>let a = 2;</script>"),
            ("<style>p{color:red}</style>", "<style>p{color:blue}</style>"),
            ("<!-- old --><p>x</p>", "<!-- new --><p>x</p>"),
        ]
        for source, live in pairs:
            with self.subTest(source=source, live=live):
                self.assertEqual(classify_html_difference(source, live),
                                 "different-parser-tokens")

    def test_title_with_entities(self):
        self.assertEqual(parse_title("<html><title>Booklight &amp; Notes</title></html>"), "Booklight & Notes")

    def test_identical_normalized_source(self):
        source, live, same = compare_source_and_live(
            "<!doctype html>\r\n<title>App</title>",
            "<!doctype html>\n<title>App</title>"
        )
        self.assertEqual(source, live)
        self.assertTrue(same)

    def test_wrong_site_title_is_detected(self):
        source, live, same = compare_source_and_live(
            "<title>MoveBit</title>", "<title>Hosting error</title>"
        )
        self.assertNotEqual(source, live)
        self.assertFalse(same)


if __name__ == "__main__":
    unittest.main()
