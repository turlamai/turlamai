import unittest
from unittest.mock import patch
from scripts.audit_live_sites import compare_source_and_live, parse_title, probe_service


class LiveProbeTests(unittest.TestCase):
    @patch("scripts.audit_live_sites.urlopen")
    def test_unreachable_service_is_not_a_pass(self, opener):
        from urllib.error import HTTPError
        opener.side_effect = HTTPError("https://pitboard.jrtx.site/", 404, "Not Found", {}, None)
        _, info, error = probe_service({"repo": "pitboard", "domain": "pitboard.jrtx.site",
                                        "health_path": "/health", "title_contains": "PITBOARD"})
        self.assertIsNone(info)
        self.assertIn("404", error)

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
