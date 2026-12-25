"""Unit tests for vidtonote (cases, note parsing & SSRF/redirect defense, link routing, CLI)."""

from __future__ import annotations

import io
import json
import unittest
import urllib.request
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import patch

from vidtonote import cli
from vidtonote.core import (
    FALLBACK_CASES,
    SafeVidtonoteRedirectHandler,
    VideoNoteError,
    VidtonoteSecurityError,
    create_video_note_link,
    detect_platform,
    format_cases,
    format_link,
    get_video_note,
    list_public_cases,
    parse_cases,
    parse_video_note,
    resolve_video_note_url,
    validate_vidtonote_url,
    video_note_to_markdown,
)

SAMPLE_CASES_HTML = """
<!doctype html>
<html>
<body>
  <main>
    <a href="/video/alphafold-protein-folding-ai" aria-label="AlphaFold">
      <h2>AlphaFold: Protein Folding Breakthrough</h2>
      <p>How DeepMind solved the 50-year protein folding problem using AI.</p>
      <span>YouTube</span>
      <span>08:07</span>
      <time dateTime="2026-03-10T00:00:00Z">2026-03-10</time>
    </a>
    <a href="/video/bilibili-ai-agent-demo">
      <h3>Bilibili AI Agent Deep Dive</h3>
      <p>Exploring autonomous coding workflows on Bilibili.</p>
      <span>Bilibili</span>
      <span>12:34</span>
      <time dateTime="2026-03-12T00:00:00Z">2026-03-12</time>
    </a>
    <a href="/video/alphafold-protein-folding-ai">
      <h2>Duplicate should be ignored</h2>
    </a>
  </main>
</body>
</html>
"""

SAMPLE_NOTE_HTML = """
<!doctype html>
<html>
<head>
  <title>AlphaFold: The making of a breakthrough | VideoNote</title>
  <meta name="description" content="DeepMind AlphaFold overview." />
  <link rel="canonical" href="https://vidtonote.com/video/alphafold-protein-folding-ai" />
  <script type="application/ld+json">
    {"@context":"https://schema.org","about":{"url":"https://www.youtube.com/watch?v=gg7WjuFs8F4"}}
  </script>
</head>
<body>
  <main>
    <h1>AlphaFold: The making of a breakthrough</h1>
    <article>
      <h2>Full summary</h2>
      <p>DeepMind's <strong>AlphaFold</strong> solved protein structure prediction.</p>
      <h3>1. The folding challenge</h3>
      <ul>
        <li>Proteins fold into complex 3D shapes.</li>
        <li>Predicting structure took decades experimentally.</li>
      </ul>
      <h3>2. CASP14 breakthrough</h3>
      <p>AlphaFold reached atomic accuracy.</p>
    </article>
    <ol>
      <li class="transcript-row">
        <span class="transcript-row__time">00:00</span>
        <span class="transcript-row__text">Proteins are the machines of life.</span>
      </li>
      <li class="transcript-row">
        <span class="transcript-row__time">01:05</span>
        <span class="transcript-row__text">AlphaFold won CASP14 with atomic accuracy.</span>
      </li>
    </ol>
  </main>
</body>
</html>
"""


class TestCases(unittest.TestCase):
    def test_parse_cases_deduplicates_and_extracts_metadata(self) -> None:
        cases = parse_cases(SAMPLE_CASES_HTML)
        self.assertEqual(len(cases), 2)
        self.assertEqual(cases[0].slug, "alphafold-protein-folding-ai")
        self.assertEqual(cases[0].title, "AlphaFold: Protein Folding Breakthrough")
        self.assertEqual(cases[0].platform, "YouTube")
        self.assertEqual(cases[0].duration, "08:07")
        self.assertEqual(cases[0].date, "2026-03-10")
        self.assertEqual(cases[0].url, "https://vidtonote.com/video/alphafold-protein-folding-ai")

        self.assertEqual(cases[1].slug, "bilibili-ai-agent-demo")
        self.assertEqual(cases[1].platform, "Bilibili")

    def test_list_public_cases_live_and_query_filter(self) -> None:
        def fake_fetcher(url: str) -> tuple[str, str]:
            if url == "https://vidtonote.com/cases":
                return url, SAMPLE_CASES_HTML
            raise VideoNoteError("Not found (404)")

        result = list_public_cases(query="bilibili", fetcher=fake_fetcher)
        self.assertEqual(result.source, "live")
        self.assertEqual(result.total, 1)
        self.assertEqual(result.cases[0].slug, "bilibili-ai-agent-demo")

    def test_list_public_cases_graceful_fallback_on_network_failure(self) -> None:
        def broken_fetcher(url: str) -> tuple[str, str]:
            raise VideoNoteError("Network error: DNS failure")

        result = list_public_cases(fetcher=broken_fetcher)
        self.assertEqual(result.source, "fallback")
        self.assertEqual(result.total, len(FALLBACK_CASES))
        self.assertIsNotNone(result.warning)
        rendered = format_cases(result)
        self.assertIn("verified fallback list", rendered)


class TestNoteSSRFAndParsing(unittest.TestCase):
    def test_resolve_video_note_url_accepts_slug_and_strict_https_url(self) -> None:
        slug, url = resolve_video_note_url("alphafold-protein-folding-ai")
        self.assertEqual(slug, "alphafold-protein-folding-ai")
        self.assertEqual(url, "https://vidtonote.com/video/alphafold-protein-folding-ai")

        slug2, url2 = resolve_video_note_url("https://vidtonote.com/video/alphafold-protein-folding-ai")
        self.assertEqual(slug2, "alphafold-protein-folding-ai")
        self.assertEqual(url2, "https://vidtonote.com/video/alphafold-protein-folding-ai")

    def test_ssrf_rejects_non_https_other_hosts_and_internal_ips(self) -> None:
        disallowed = [
            "http://vidtonote.com/video/alphafold-protein-folding-ai",
            "https://www.vidtonote.com/video/alphafold-protein-folding-ai",
            "https://sub.vidtonote.com/video/alphafold-protein-folding-ai",
            "https://vidtonote.com.evil.com/video/alphafold-protein-folding-ai",
            "https://127.0.0.1/video/alphafold-protein-folding-ai",
            "https://169.254.169.254/latest/meta-data/",
            "https://localhost/video/alphafold-protein-folding-ai",
            "https://[::1]/video/alphafold-protein-folding-ai",
            "https://user@vidtonote.com/video/alphafold-protein-folding-ai",
            "https://vidtonote.com:8443/video/alphafold-protein-folding-ai",
            "https://vidtonote.com/api/internal",
            "file:///etc/passwd",
            "//evil.com/video/test",
        ]
        for bad_url in disallowed:
            with self.subTest(bad_url=bad_url):
                with self.assertRaises(VidtonoteSecurityError):
                    resolve_video_note_url(bad_url)

    def test_redirect_handler_blocks_external_and_internal_redirects(self) -> None:
        handler = SafeVidtonoteRedirectHandler(require_video_path=True, max_redirects=3)
        req = urllib.request.Request("https://vidtonote.com/video/alphafold-protein-folding-ai")

        for target in (
            "http://vidtonote.com/video/alphafold-protein-folding-ai",
            "https://evil.example/video/alphafold-protein-folding-ai",
            "https://127.0.0.1/video/alphafold-protein-folding-ai",
            "https://169.254.169.254/latest/meta-data/",
            "https://vidtonote.com/admin",
        ):
            with self.subTest(target=target):
                with self.assertRaises(VidtonoteSecurityError):
                    handler.redirect_request(req, None, 302, "Found", {}, target)

    def test_redirect_handler_allows_same_host_video_redirect_and_caps_hops(self) -> None:
        handler = SafeVidtonoteRedirectHandler(require_video_path=True, max_redirects=2)
        req1 = urllib.request.Request("https://vidtonote.com/video/old-slug")
        req2 = handler.redirect_request(req1, None, 301, "Moved", {}, "/video/new-slug")
        self.assertIsNotNone(req2)
        assert req2 is not None
        self.assertEqual(req2.full_url, "https://vidtonote.com/video/new-slug")

        req3 = handler.redirect_request(req2, None, 301, "Moved", {}, "https://vidtonote.com/video/final-slug")
        self.assertIsNotNone(req3)
        assert req3 is not None

        with self.assertRaises(VidtonoteSecurityError):
            handler.redirect_request(req3, None, 301, "Moved", {}, "https://vidtonote.com/video/too-many")

    def test_parse_video_note_and_markdown_output(self) -> None:
        note = parse_video_note(
            SAMPLE_NOTE_HTML,
            "alphafold-protein-folding-ai",
            "https://vidtonote.com/video/alphafold-protein-folding-ai",
        )
        self.assertEqual(note.title, "AlphaFold: The making of a breakthrough")
        self.assertEqual(note.description, "DeepMind AlphaFold overview.")
        self.assertEqual(note.source_video_url, "https://www.youtube.com/watch?v=gg7WjuFs8F4")
        self.assertEqual(note.chapters, ["1. The folding challenge", "2. CASP14 breakthrough"])
        self.assertEqual(note.transcript_total_lines, 2)
        self.assertEqual(note.transcript_preview[0].time, "00:00")
        self.assertIn("**AlphaFold**", note.markdown)

        md = video_note_to_markdown(note)
        self.assertIn("# AlphaFold: The making of a breakthrough", md)
        self.assertIn("## Chapters", md)
        self.assertIn("## Transcript preview (2 of 2 lines)", md)
        self.assertIn("`01:05` AlphaFold won CASP14 with atomic accuracy.", md)

    def test_get_video_note_respects_transcript_limit(self) -> None:
        note = get_video_note(
            "alphafold-protein-folding-ai",
            transcript_lines=1,
            fetcher=lambda u: (u, SAMPLE_NOTE_HTML),
        )
        self.assertEqual(note.transcript_total_lines, 2)
        self.assertEqual(len(note.transcript_preview), 1)


class TestLinkGeneration(unittest.TestCase):
    def test_detect_all_six_platforms_and_other(self) -> None:
        cases = [
            ("https://www.youtube.com/watch?v=dQw4w9WgXcQ", "YouTube"),
            ("https://youtu.be/dQw4w9WgXcQ", "YouTube"),
            ("https://www.bilibili.com/video/BV1xx411c7mD", "Bilibili"),
            ("https://b23.tv/abc123", "Bilibili"),
            ("https://www.tiktok.com/@creator/video/123456", "TikTok"),
            ("https://x.com/vidtonote/status/123456", "X / Twitter"),
            ("https://twitter.com/vidtonote/status/123456", "X / Twitter"),
            ("https://www.instagram.com/reel/abc123/", "Instagram"),
            ("https://www.facebook.com/watch/?v=123456", "Facebook"),
            ("https://fb.watch/xyz/", "Facebook"),
            ("https://vimeo.com/123456", "Other"),
        ]
        for video_url, expected in cases:
            with self.subTest(video_url=video_url):
                link = create_video_note_link(video_url)
                self.assertEqual(link.platform, expected)
                self.assertTrue(link.prefilled_url.startswith("https://vidtonote.com/?url="))

    def test_en_and_zh_routing(self) -> None:
        en_link = create_video_note_link("https://www.youtube.com/watch?v=abc", language="en")
        self.assertEqual(en_link.workspace_url, "https://vidtonote.com/")
        self.assertEqual(
            en_link.prefilled_url,
            "https://vidtonote.com/?url=https%3A%2F%2Fwww.youtube.com%2Fwatch%3Fv%3Dabc",
        )

        zh_link = create_video_note_link("https://www.bilibili.com/video/BV1xx411c7mD", language="zh")
        self.assertEqual(zh_link.workspace_url, "https://vidtonote.com/zh")
        self.assertEqual(
            zh_link.prefilled_url,
            "https://vidtonote.com/zh?url=https%3A%2F%2Fwww.bilibili.com%2Fvideo%2FBV1xx411c7mD",
        )
        self.assertIn("一键预填链接", "\n".join(zh_link.next_steps))
        self.assertIn("One-click VideoNote link:", format_link(zh_link))

    def test_invalid_link_inputs(self) -> None:
        with self.assertRaises(VideoNoteError):
            create_video_note_link("ftp://example.com/video.mp4")
        with self.assertRaises(VideoNoteError):
            create_video_note_link("https://localhost/video")
        with self.assertRaises(VideoNoteError):
            create_video_note_link("https://youtube.com/watch?v=1", language="fr")


class TestCLI(unittest.TestCase):
    def test_cli_link_json(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf):
            code = cli.main(["link", "https://youtu.be/dQw4w9WgXcQ", "--lang", "zh", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["platform"], "YouTube")
        self.assertEqual(payload["language"], "zh")
        self.assertTrue(payload["prefilled_url"].startswith("https://vidtonote.com/zh?url="))

    def test_cli_cases_json_with_mocked_fetch(self) -> None:
        buf = io.StringIO()
        with patch("vidtonote.core.fetch_vidtonote", return_value=("https://vidtonote.com/cases", SAMPLE_CASES_HTML)):
            with redirect_stdout(buf):
                code = cli.main(["cases", "--query", "AlphaFold", "--json"])
        self.assertEqual(code, 0)
        payload = json.loads(buf.getvalue())
        self.assertEqual(payload["source"], "live")
        self.assertEqual(payload["total"], 1)

    def test_cli_note_blocks_ssrf(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["note", "https://127.0.0.1/video/test"])
        self.assertEqual(code, 1)
        self.assertIn("Refusing to access host", err.getvalue())

    def test_detect_platform_strips_www_and_mobile(self) -> None:
        self.assertEqual(detect_platform("m.youtube.com"), "YouTube")
        self.assertEqual(detect_platform("www.tiktok.com"), "TikTok")


if __name__ == "__main__":
    unittest.main()
