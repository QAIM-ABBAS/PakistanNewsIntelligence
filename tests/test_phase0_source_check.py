"""Unit tests for the Phase 0 source-check probe (stdlib only, no network)."""

from __future__ import annotations

import importlib.util
import pathlib
import unittest

_MODULE_PATH = pathlib.Path(__file__).resolve().parents[1] / "scripts" / "phase0_source_check.py"
_spec = importlib.util.spec_from_file_location("phase0_source_check", _MODULE_PATH)
p0 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(p0)


class TextHelpersTest(unittest.TestCase):
    def test_html_to_text_strips_tags_entities_and_whitespace(self):
        self.assertEqual(p0.html_to_text("<p>A &amp; B</p>\n <b>C</b>"), "A & B C")
        self.assertEqual(p0.html_to_text(None), "")

    def test_parse_datetime_utc_handles_rfc822_iso_and_garbage(self):
        self.assertEqual(
            p0.parse_datetime_utc("Sat, 26 Dec 2026 17:00:00 GMT"), "2026-12-26T17:00:00Z"
        )
        self.assertEqual(p0.parse_datetime_utc("2026-12-26T20:30:00+03:30"), "2026-12-26T17:00:00Z")
        self.assertIsNone(p0.parse_datetime_utc("not a date"))
        self.assertIsNone(p0.parse_datetime_utc(""))


RSS_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>Demo</title>
    <item>
      <title>Item &amp; one</title>
      <link>https://example.com/news/1</link>
      <description><![CDATA[<p>Short summary.</p>]]></description>
      <content:encoded><![CDATA[<p>Full body text here.</p>]]></content:encoded>
      <pubDate>Sat, 26 Dec 2026 17:00:00 GMT</pubDate>
      <source url="https://publisher.example">Publisher X</source>
    </item>
    <item>
      <title>Item two</title>
      <link>https://example.com/news/2</link>
      <description><![CDATA[<p>Only a summary.</p>]]></description>
    </item>
  </channel>
</rss>
"""

ATOM_SAMPLE = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <entry>
    <title>Atom entry</title>
    <link rel="self" href="https://example.com/self"/>
    <link rel="alternate" href="https://example.com/atom/1"/>
    <summary>Atom summary</summary>
    <updated>2026-12-26T17:00:00Z</updated>
  </entry>
</feed>
"""


class FeedParsingTest(unittest.TestCase):
    def test_rss_reads_link_content_encoded_pubdate_and_source(self):
        entries = p0.parse_feed(RSS_SAMPLE)
        self.assertEqual(len(entries), 2)
        first = entries[0]
        self.assertEqual(first["title_text"], "Item & one")
        self.assertEqual(first["link"], "https://example.com/news/1")
        self.assertEqual(first["summary_text_len"], len("Short summary."))
        self.assertEqual(first["content_text_len"], len("Full body text here."))
        self.assertEqual(first["source"], "Publisher X")
        self.assertEqual(first["source_url"], "https://publisher.example")
        self.assertEqual(p0.parse_datetime_utc(first["published"]), "2026-12-26T17:00:00Z")

    def test_atom_prefers_alternate_link(self):
        entries = p0.parse_feed(ATOM_SAMPLE)
        self.assertEqual(len(entries), 1)
        self.assertEqual(entries[0]["link"], "https://example.com/atom/1")
        self.assertEqual(entries[0]["summary_text_len"], len("Atom summary"))
        self.assertEqual(p0.parse_datetime_utc(entries[0]["published"]), "2026-12-26T17:00:00Z")

    def test_media_content_does_not_overwrite_encoded_content(self):
        xml = RSS_SAMPLE.replace(
            "</item>",
            '<media:content xmlns:media="http://search.yahoo.com/mrss/" '
            'url="https://img.example/1.jpg" medium="image"/>'
            "</item>",
            1,
        )
        first = p0.parse_feed(xml)[0]
        self.assertEqual(first["content_text_len"], len("Full body text here."))

    def test_parse_feed_rejects_html_page(self):
        with self.assertRaises(ValueError):
            p0.parse_feed("<!DOCTYPE html><html><body>not a feed</body></html>")

    def test_feed_stats_uses_larger_of_content_and_summary(self):
        stats = p0.feed_stats(p0.parse_feed(RSS_SAMPLE))
        self.assertEqual(stats["items_count"], 2)
        self.assertEqual(stats["items_with_content_encoded"], 1)
        self.assertEqual(stats["max_text_len"], len("Full body text here."))
        self.assertEqual(stats["feed_text_kind"], "headline/short")
        self.assertEqual(stats["newest_published"], "2026-12-26T17:00:00Z")

    def test_feed_stats_classifies_summary_and_full(self):
        full_feed = p0.parse_feed(
            RSS_SAMPLE.replace("Full body text here.", "x" * 900)
            .replace("Short summary.", "y" * 900)
            .replace("Only a summary.", "z" * 900)
        )
        self.assertEqual(p0.feed_stats(full_feed)["feed_text_kind"], "full")
        short_feed = p0.parse_feed(
            RSS_SAMPLE.replace("Full body text here.", "x" * 150)
            .replace("Short summary.", "y" * 150)
            .replace("Only a summary.", "z" * 150)
        )
        self.assertEqual(p0.feed_stats(short_feed)["feed_text_kind"], "summary")


class RobotsTest(unittest.TestCase):
    def test_parse_robots_groups_multiple_agents_and_rules(self):
        groups = p0.parse_robots(
            "User-agent: a\nUser-agent: b\nDisallow: /private\n\n"
            "User-agent: *\nDisallow: /admin\nAllow: /admin/public\nCrawl-delay: 5\n"
        )
        self.assertEqual(len(groups), 2)
        self.assertEqual(groups[0]["agents"], ["a", "b"])
        self.assertEqual(groups[1]["agents"], ["*"])
        self.assertEqual(groups[1]["rules"], [(False, "/admin"), (True, "/admin/public")])
        self.assertEqual(groups[1]["crawl_delay"], "5")

    def test_robots_longest_match_and_wildcards(self):
        rules = [
            (False, "/"),
            (True, "/$"),
            (True, "/rss/top"),
            (False, "/*/search"),
            (False, "/x$"),
        ]
        self.assertTrue(p0.robots_allows(rules, "/"))
        self.assertTrue(p0.robots_allows(rules, "/rss/top"))
        self.assertFalse(p0.robots_allows(rules, "/rss/other"))
        self.assertFalse(p0.robots_allows(rules, "/en/search/foo"))
        self.assertFalse(p0.robots_allows(rules, "/x/y"))  # caught by the global Disallow: /
        self.assertTrue(p0.robots_allows([(False, "/x$"), (True, "/")], "/x/y"))
        self.assertFalse(p0.robots_allows([(False, "/x$"), (True, "/")], "/x"))

    def test_robots_empty_rules_allow_everything(self):
        self.assertTrue(p0.robots_allows([], "/anything"))


class PageMarkersTest(unittest.TestCase):
    def test_full_article_detected(self):
        para = "<p>" + ("word " * 200) + "</p>"
        a = p0.analyse_html(
            f"<html><body><article>{para}<p>Second paragraph.</p></article></body></html>"
        )
        self.assertEqual(a["p_count"], 2)
        self.assertGreaterEqual(a["p_text_len"], 800)
        self.assertEqual(a["markers"], [])

    def test_js_interstitial_detected(self):
        a = p0.analyse_html(
            "<html><body><h2>Transferring to the website...</h2>"
            "<p>Please enable JavaScript and cookies to continue</p></body></html>"
        )
        self.assertIn("js_required", a["markers"])
        self.assertLess(a["p_text_len"], 800)

    def test_paywall_marker_detected(self):
        a = p0.analyse_html(
            "<html><body><p>Subscribe to continue reading this article.</p></body></html>"
        )
        self.assertIn("paywall", a["markers"])

    def test_marker_inside_script_is_ignored(self):
        a = p0.analyse_html(
            "<html><head><script>var x = 'subscribe to continue';</script></head>"
            "<body><p>Hello.</p></body></html>"
        )
        self.assertEqual(a["markers"], [])


if __name__ == "__main__":
    unittest.main()
