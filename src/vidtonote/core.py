"""Core zero-dependency helpers for VideoNote (https://vidtonote.com/)."""

from __future__ import annotations

import html
import json
import re
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

VERSION = "0.1.0"
ALLOWED_HOST = "vidtonote.com"
BASE_URL = f"https://{ALLOWED_HOST}"
USER_AGENT = f"vidtonote-py/{VERSION} (+https://github.com/JayFang1993/vidtonote-py)"
TIMEOUT_SECONDS = 15.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024
MAX_REDIRECTS = 5

SLUG_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,198}[A-Za-z0-9])?$")
VIDEO_PATH_RE = re.compile(r"^/(?:(?:en|zh|zh-cn|ja|ko)/)?video/([^/]+)/?$", re.IGNORECASE)
NON_CONTENT_RE = re.compile(
    r"<!--[\s\S]*?-->|<(script|style|noscript|svg|template|iframe)\b[\s\S]*?</\1>",
    re.IGNORECASE,
)
TAG_RE = re.compile(r"<[^>]+>")
TOKEN_RE = re.compile(r"</?([a-z0-9]+)\b[^>]*>|[^<]+|<", re.IGNORECASE)
META_TAG_RE = re.compile(r"<meta\b[^>]*>", re.IGNORECASE)
ANCHOR_CASE_RE = re.compile(
    r'<a\b[^>]*href="(?:/(?:en|zh))?/video/([^"?#/]+)"[^>]*>([\s\S]*?)</a>',
    re.IGNORECASE,
)
JSON_LD_RE = re.compile(
    r'<script\b[^>]*type=["\']application/ld\+json["\'][^>]*>([\s\S]*?)</script>',
    re.IGNORECASE,
)
TRANSCRIPT_ROW_RE = re.compile(
    r'transcript-row__time"[^>]*>([^<]*)</span>\s*<span[^>]*transcript-row__text"[^>]*>([\s\S]*?)</span>',
    re.IGNORECASE,
)


class VideoNoteError(Exception):
    """Base error raised by vidtonote."""


class VidtonoteSecurityError(VideoNoteError):
    """Raised when a URL or redirect target violates SSRF host/scheme rules."""


# ---------------------------------------------------------------------------
# HTML utilities
# ---------------------------------------------------------------------------


def strip_non_content(raw_html: str) -> str:
    """Remove HTML comments and non-readable tags."""
    return NON_CONTENT_RE.sub("", raw_html)


def html_to_text(raw_html: str) -> str:
    """Convert an HTML fragment to whitespace-normalized plain text."""
    text = html.unescape(TAG_RE.sub(" ", strip_non_content(raw_html)))
    return re.sub(r"\s+", " ", text).strip()


def _get_attr(tag: str, name: str) -> Optional[str]:
    match = re.search(rf'\s{re.escape(name)}\s*=\s*("([^"]*)"|\'([^\']*)\')', tag, re.IGNORECASE)
    if not match:
        return None
    val = match.group(2) if match.group(2) is not None else (match.group(3) or "")
    return html.unescape(val)


def _get_meta(raw_html: str, key: str) -> Optional[str]:
    target = key.lower()
    for match in META_TAG_RE.finditer(raw_html):
        tag = match.group(0)
        name = _get_attr(tag, "name") or _get_attr(tag, "property")
        if name and name.lower() == target:
            content = _get_attr(tag, "content")
            if content:
                return content.strip()
    return None


def html_to_markdown(raw_html: str) -> str:
    """Convert VideoNote's limited HTML subset into clean Markdown."""
    src = strip_non_content(raw_html)
    out: List[str] = []
    line = ""
    list_stack: List[Dict[str, Any]] = []
    in_blockquote = 0
    heading_level = 0

    def flush() -> None:
        nonlocal line
        text = re.sub(r"[ \t]+", " ", line).strip()
        if text:
            prefix = "> " if in_blockquote > 0 else ""
            out.append(prefix + text)
        line = ""

    def blank() -> None:
        flush()
        if out and out[-1] != "":
            out.append("")

    for match in TOKEN_RE.finditer(src):
        token = match.group(0)
        tag = match.group(1).lower() if match.group(1) else None
        if not tag:
            line += re.sub(r"\s+", " ", html.unescape(token))
            continue

        closing = token.startswith("</")
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            if not closing:
                blank()
                heading_level = int(tag[1])
                line = "#" * min(6, heading_level) + " "
            else:
                heading_level = 0
                blank()
        elif tag in ("p", "div", "section", "article"):
            blank()
        elif tag == "br":
            flush()
        elif tag == "blockquote":
            blank()
            in_blockquote = max(0, in_blockquote + (-1 if closing else 1))
        elif tag in ("ul", "ol"):
            flush()
            if not closing:
                list_stack.append({"ordered": tag == "ol", "index": 0})
            else:
                if list_stack:
                    list_stack.pop()
                if not list_stack:
                    blank()
        elif tag == "li":
            flush()
            if not closing:
                depth = max(0, len(list_stack) - 1)
                top = list_stack[-1] if list_stack else None
                bullet = "- "
                if top and top["ordered"]:
                    top["index"] += 1
                    bullet = f"{top['index']}. "
                line = ("  " * depth) + bullet
        elif tag in ("strong", "b"):
            if heading_level == 0:
                line += "**"
        elif tag in ("em", "i"):
            if heading_level == 0:
                line += "_"

    flush()
    cleaned: List[str] = []
    for item in out:
        item = re.sub(r"\*\*\s*\*\*", "", item)
        item = re.sub(r"^(\s*(?:-|\d+\.)\s*)$", "", item)
        if item == "" and cleaned and cleaned[-1] == "":
            continue
        cleaned.append(item)
    return "\n".join(cleaned).strip()


# ---------------------------------------------------------------------------
# Strict SSRF-safe HTTP validation & redirect handling
# ---------------------------------------------------------------------------


def validate_vidtonote_url(url: str, *, require_video_path: bool = False) -> str:
    """Validate that `url` is strictly https://vidtonote.com (and /video/<slug> if required).

    Raises VidtonoteSecurityError for any non-HTTPS scheme, non-exact host,
    embedded credentials, non-443 port, backslash tricks, or disallowed path.
    """
    raw = (url or "").strip()
    if not raw:
        raise VidtonoteSecurityError("URL must not be empty.")

    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() != "https":
        raise VidtonoteSecurityError(
            f"Only https://{ALLOWED_HOST} URLs are allowed (got scheme {parsed.scheme!r})."
        )
    if "\\" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise VidtonoteSecurityError(f"Disallowed credentials or netloc syntax in URL: {raw}")

    hostname = (parsed.hostname or "").lower()
    if hostname != ALLOWED_HOST:
        raise VidtonoteSecurityError(
            f"Refusing to access host {hostname!r}; only exact host {ALLOWED_HOST!r} is allowed."
        )

    try:
        port = parsed.port
    except ValueError as exc:
        raise VidtonoteSecurityError(f"Invalid port in URL: {raw}") from exc

    if port not in (None, 443):
        raise VidtonoteSecurityError(
            f"Refusing non-standard port {port}; only HTTPS port 443 is allowed."
        )

    if require_video_path:
        match = VIDEO_PATH_RE.match(parsed.path)
        if not match:
            raise VidtonoteSecurityError(
                f"Only https://{ALLOWED_HOST}/video/<slug> URLs are allowed (got path {parsed.path!r})."
            )
        slug = urllib.parse.unquote(match.group(1))
        if not SLUG_RE.match(slug):
            raise VidtonoteSecurityError(f"Invalid VideoNote slug: {slug!r}")

    return raw


class SafeVidtonoteRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Custom HTTPRedirectHandler that validates every redirect hop against vidtonote.com."""

    def __init__(self, *, require_video_path: bool = False, max_redirects: int = MAX_REDIRECTS) -> None:
        super().__init__()
        self.require_video_path = require_video_path
        self.max_redirects = max_redirects

    def redirect_request(  # type: ignore[override]
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> Optional[urllib.request.Request]:
        hops = int(getattr(req, "_vidtonote_redirects", 0)) + 1
        if hops > self.max_redirects:
            raise VidtonoteSecurityError(f"Too many redirects (exceeded {self.max_redirects} hops).")

        target = urllib.parse.urljoin(req.full_url, newurl)
        validate_vidtonote_url(target, require_video_path=self.require_video_path)

        next_req = super().redirect_request(req, fp, code, msg, headers, target)
        if next_req is not None:
            setattr(next_req, "_vidtonote_redirects", hops)
        return next_req


def fetch_vidtonote(
    url: str,
    *,
    require_video_path: bool = False,
    timeout: float = TIMEOUT_SECONDS,
) -> Tuple[str, str]:
    """Fetch a public page strictly from https://vidtonote.com with SSRF-safe redirects."""
    validated = validate_vidtonote_url(url, require_video_path=require_video_path)
    opener = urllib.request.build_opener(
        SafeVidtonoteRedirectHandler(require_video_path=require_video_path, max_redirects=MAX_REDIRECTS)
    )
    request = urllib.request.Request(
        validated,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml",
            "Accept-Language": "en-US,en;q=0.9",
        },
        method="GET",
    )
    try:
        with opener.open(request, timeout=timeout) as response:
            final_url = response.geturl()
            validate_vidtonote_url(final_url, require_video_path=require_video_path)
            raw_bytes = response.read(MAX_RESPONSE_BYTES)
            return final_url, raw_bytes.decode("utf-8", errors="replace")
    except VidtonoteSecurityError:
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            raise VideoNoteError(f"Not found (404): {validated}") from exc
        raise VideoNoteError(f"HTTP {exc.code} fetching {validated}") from exc
    except urllib.error.URLError as exc:
        raise VideoNoteError(f"Network error fetching {validated}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise VideoNoteError(f"Timed out after {timeout}s fetching {validated}") from exc


# ---------------------------------------------------------------------------
# Public cases (`vidtonote cases`)
# ---------------------------------------------------------------------------


@dataclass
class PublicCase:
    slug: str
    title: str
    summary: str
    url: str
    platform: Optional[str] = None
    duration: Optional[str] = None
    date: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


@dataclass
class ListCasesResult:
    source: str
    total: int
    cases: List[PublicCase]
    showcase: str
    query: Optional[str] = None
    warning: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "source": self.source,
            "total": self.total,
            "cases": [c.to_dict() for c in self.cases],
            "showcase": self.showcase,
        }
        if self.query is not None:
            data["query"] = self.query
        if self.warning is not None:
            data["warning"] = self.warning
        return data


FALLBACK_CASES: Tuple[PublicCase, ...] = (
    PublicCase(
        slug="alphafold-protein-folding-ai",
        title="AlphaFold - The Most Useful Thing AI Has Ever Done",
        summary=(
            "How DeepMind's AlphaFold solved biology's 50-year protein folding challenge "
            "and transformed structural science with AI."
        ),
        url=f"{BASE_URL}/video/alphafold-protein-folding-ai",
        platform="YouTube",
    ),
    PublicCase(
        slug="airtable-founder-yc-hyperagent-smb-ai",
        title="Why Airtable's Founder Is Back at YC After a $1B Exit",
        summary=(
            "HyperAgent is a new YC-backed startup offering an operating system for small "
            "businesses to coordinate teams of AI agents."
        ),
        url=f"{BASE_URL}/video/airtable-founder-yc-hyperagent-smb-ai",
        platform="YouTube",
    ),
    PublicCase(
        slug="manus-final-interview-2025-ai-evolution",
        title="Manus final interview 2025: AI evolution",
        summary=(
            "A long-form interview on how the Manus agent evolved during 2025 and where "
            "general AI agents are heading."
        ),
        url=f"{BASE_URL}/video/manus-final-interview-2025-ai-evolution",
        platform="YouTube",
    ),
    PublicCase(
        slug="vibe-coding-twitch-ai-game-development",
        title="Vibe coding on Twitch: AI game development",
        summary=(
            "Building a game live with AI coding tools — what works, what breaks and how "
            "vibe coding changes development."
        ),
        url=f"{BASE_URL}/video/vibe-coding-twitch-ai-game-development",
        platform="YouTube",
    ),
)


def parse_cases(raw_html: str) -> List[PublicCase]:
    """Extract public video cases from VideoNote /cases HTML."""
    results: List[PublicCase] = []
    seen = set()
    for match in ANCHOR_CASE_RE.finditer(raw_html):
        slug = urllib.parse.unquote(match.group(1))
        if not SLUG_RE.match(slug) or slug in seen:
            continue
        full_tag = match.group(0)
        open_tag = full_tag[: full_tag.find(">") + 1]
        inner = match.group(2)

        heading_match = re.search(r"<h[1-6]\b[^>]*>([\s\S]*?)</h[1-6]>", inner, re.IGNORECASE)
        title = (
            (html_to_text(heading_match.group(1)) if heading_match else "")
            or (_get_attr(open_tag, "aria-label") or "")
            or slug.replace("-", " ")
        )

        para_match = re.search(r"<p\b[^>]*>([\s\S]*?)</p>", inner, re.IGNORECASE)
        summary = html_to_text(para_match.group(1)) if para_match else ""
        if len(summary) > 220:
            summary = re.sub(r"\s+\S*$", "", summary[:217]) + "…"

        time_match = re.search(r'<time\b[^>]*dateTime=["\']([^"\']+)["\']', inner, re.IGNORECASE)
        dur_match = re.search(r">(\d{1,2}:\d{2}(?::\d{2})?)<", inner)
        plat_match = re.search(
            r"\b(YouTube|Bilibili|TikTok|X / Twitter|Twitter|Instagram|Facebook|Local)\b",
            html_to_text(inner),
        )

        seen.add(slug)
        results.append(
            PublicCase(
                slug=slug,
                title=title,
                summary=summary,
                url=f"{BASE_URL}/video/{slug}",
                platform=plat_match.group(1) if plat_match else None,
                duration=dur_match.group(1) if dur_match else None,
                date=time_match.group(1)[:10] if time_match else None,
            )
        )
    return results


def list_public_cases(
    *,
    query: Optional[str] = None,
    limit: int = 10,
    fetcher: Optional[Callable[[str], Tuple[str, str]]] = None,
) -> ListCasesResult:
    """Fetch and optionally filter public VideoNote cases, with graceful fallback."""
    clamped_limit = max(1, min(30, int(limit)))
    normalized_query = (query or "").strip() or None
    fetch_fn = fetcher or (lambda u: fetch_vidtonote(u, require_video_path=False))

    collected: List[PublicCase] = []
    seen = set()
    warning: Optional[str] = None

    pages = [f"{BASE_URL}/cases"]
    if normalized_query or clamped_limit > 12:
        pages.append(f"{BASE_URL}/cases/page/2")

    for index, page_url in enumerate(pages):
        try:
            _, page_html = fetch_fn(page_url)
            for case in parse_cases(page_html):
                if case.slug not in seen:
                    seen.add(case.slug)
                    collected.append(case)
        except Exception as exc:  # noqa: BLE001
            if index == 0:
                warning = str(exc)
            break

    source = "live"
    if not collected:
        source = "fallback"
        collected = list(FALLBACK_CASES)

    filtered = collected
    if normalized_query:
        q = normalized_query.lower()
        filtered = [
            c
            for c in collected
            if q in f"{c.title} {c.summary} {c.slug} {c.platform or ''}".lower()
        ]

    return ListCasesResult(
        source=source,
        query=normalized_query,
        total=len(filtered),
        cases=filtered[:clamped_limit],
        showcase=f"{BASE_URL}/cases",
        warning=warning,
    )


def format_cases(result: ListCasesResult) -> str:
    """Format a ListCasesResult for human-readable terminal output."""
    if result.query:
        header = f'VideoNote public cases matching "{result.query}" ({len(result.cases)} of {result.total}):'
    else:
        header = f"VideoNote public cases ({len(result.cases)}):"

    if not result.cases:
        return f"{header}\n\nNo matching cases. Browse the full showcase at {result.showcase}"

    entries: List[str] = []
    for idx, case in enumerate(result.cases, start=1):
        meta_parts = [p for p in (case.platform, case.duration, case.date) if p]
        meta = f"  [{' · '.join(meta_parts)}]" if meta_parts else ""
        lines = [f"{idx}. {case.title}{meta}", f"   {case.url}"]
        if case.summary:
            lines.append(f"   {case.summary}")
        entries.append("\n".join(lines))

    footer = f"\n\nMore: {result.showcase}"
    if result.source == "fallback":
        reason = f": {result.warning}" if result.warning else ""
        footer += f"\n\n(Live showcase unavailable{reason}; showing verified fallback list.)"

    return f"{header}\n\n" + "\n\n".join(entries) + footer


# ---------------------------------------------------------------------------
# Video notes (`vidtonote note`)
# ---------------------------------------------------------------------------


@dataclass
class TranscriptLine:
    time: str
    text: str


@dataclass
class VideoNote:
    slug: str
    url: str
    canonical_url: str
    title: str
    chapters: List[str] = field(default_factory=list)
    transcript_preview: List[TranscriptLine] = field(default_factory=list)
    transcript_total_lines: int = 0
    markdown: str = ""
    description: Optional[str] = None
    source_video_url: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "slug": self.slug,
            "url": self.url,
            "canonical_url": self.canonical_url,
            "title": self.title,
            "chapters": self.chapters,
            "transcript_preview": [asdict(line) for line in self.transcript_preview],
            "transcript_total_lines": self.transcript_total_lines,
            "markdown": self.markdown,
        }
        if self.description is not None:
            data["description"] = self.description
        if self.source_video_url is not None:
            data["source_video_url"] = self.source_video_url
        return data


def resolve_video_note_url(slug_or_url: str) -> Tuple[str, str]:
    """Resolve a slug or strict https://vidtonote.com/video/<slug> URL."""
    raw = (slug_or_url or "").strip()
    if not raw:
        raise VideoNoteError("slug_or_url is required.")

    if "://" in raw or raw.startswith("//") or "/" in raw or ":" in raw:
        if raw.startswith("//"):
            raise VidtonoteSecurityError(
                f"Scheme-relative URLs are not allowed; use https://{ALLOWED_HOST}/video/<slug>."
            )
        validate_vidtonote_url(raw, require_video_path=True)
        parsed = urllib.parse.urlsplit(raw)
        match = VIDEO_PATH_RE.match(parsed.path)
        assert match is not None  # guaranteed by validate_vidtonote_url
        slug = urllib.parse.unquote(match.group(1))
    else:
        slug = raw
        if not SLUG_RE.match(slug):
            raise VideoNoteError(f"Invalid VideoNote slug: {slug!r}")

    canonical = f"{BASE_URL}/video/{urllib.parse.quote(slug, safe='')}"
    return slug, canonical


def _extract_summary_html(raw_html: str) -> Optional[str]:
    match = re.search(r">\s*Full summary\s*</h[1-6]>", raw_html, re.IGNORECASE)
    if not match:
        return None
    after_heading = match.end()
    end = raw_html.find("</article>", after_heading)
    if end > after_heading:
        return raw_html[after_heading:end]
    return None


def _extract_generic_content(raw_html: str) -> str:
    main_match = re.search(r"<main\b[^>]*>([\s\S]*?)</main>", raw_html, re.IGNORECASE)
    if main_match:
        body = main_match.group(1)
    else:
        body_match = re.search(r"<body\b[^>]*>([\s\S]*?)</body>", raw_html, re.IGNORECASE)
        body = body_match.group(1) if body_match else raw_html

    body = strip_non_content(body)
    body = re.sub(r"<(nav|header|footer|button|form|aside)\b[\s\S]*?</\1>", "", body, flags=re.IGNORECASE)
    body = re.sub(r'<li class="transcript-row"[\s\S]*?</li>', "", body, flags=re.IGNORECASE)
    return body


def parse_video_note(raw_html: str, slug: str, url: str) -> VideoNote:
    """Parse a public VideoNote /video/<slug> page into structured note data."""
    h1_match = re.search(r"<h1\b[^>]*>([\s\S]*?)</h1>", raw_html, re.IGNORECASE)
    title_match = re.search(r"<title\b[^>]*>([\s\S]*?)</title>", raw_html, re.IGNORECASE)
    raw_title = (
        (html_to_text(h1_match.group(1)) if h1_match else "")
        or (_get_meta(raw_html, "og:title") or "")
        or (html_to_text(title_match.group(1)) if title_match else "")
        or slug
    )
    title = re.sub(r"\s*[|–-]\s*VideoNote\.?$", "", raw_title, flags=re.IGNORECASE).strip()
    description = _get_meta(raw_html, "description") or _get_meta(raw_html, "og:description")

    canonical = url
    canonical_match = re.search(r'<link\b[^>]*rel=["\']canonical["\'][^>]*>', raw_html, re.IGNORECASE)
    if canonical_match:
        candidate = _get_attr(canonical_match.group(0), "href")
        if candidate:
            try:
                validate_vidtonote_url(candidate, require_video_path=True)
                canonical = candidate
            except VidtonoteSecurityError:
                canonical = url

    source_video: Optional[str] = None
    for block in JSON_LD_RE.finditer(raw_html):
        try:
            payload = json.loads(block.group(1))
        except json.JSONDecodeError:
            continue
        items = payload if isinstance(payload, list) else [payload]
        for item in items:
            if not isinstance(item, dict):
                continue
            about = item.get("about")
            candidate_url: Optional[str] = None
            if isinstance(about, dict) and isinstance(about.get("url"), str):
                candidate_url = about["url"]
            elif isinstance(about, list) and about and isinstance(about[0], dict):
                if isinstance(about[0].get("url"), str):
                    candidate_url = about[0]["url"]
            if candidate_url and re.match(r"^https?://", candidate_url) and ALLOWED_HOST not in candidate_url:
                source_video = candidate_url
                break
        if source_video:
            break

    summary_html = _extract_summary_html(raw_html)
    body_markdown = html_to_markdown(summary_html) if summary_html else html_to_markdown(_extract_generic_content(raw_html))

    chapters = [
        text
        for text in (
            html_to_text(m.group(1))
            for m in re.finditer(r"<h[2-4]\b[^>]*>([\s\S]*?)</h[2-4]>", summary_html or "", re.IGNORECASE)
        )
        if text
    ]

    transcript: List[TranscriptLine] = []
    for row in TRANSCRIPT_ROW_RE.finditer(raw_html):
        text = html_to_text(row.group(2))
        if text:
            transcript.append(TranscriptLine(time=row.group(1).strip(), text=text))

    return VideoNote(
        slug=slug,
        url=url,
        canonical_url=canonical,
        title=title,
        description=description,
        source_video_url=source_video,
        chapters=chapters,
        transcript_preview=transcript,
        transcript_total_lines=len(transcript),
        markdown=body_markdown,
    )


def get_video_note(
    slug_or_url: str,
    *,
    transcript_lines: int = 20,
    fetcher: Optional[Callable[[str], Tuple[str, str]]] = None,
) -> VideoNote:
    """Fetch and parse a public VideoNote page (strictly vidtonote.com/video/<slug>)."""
    slug, url = resolve_video_note_url(slug_or_url)
    fetch_fn = fetcher or (lambda u: fetch_vidtonote(u, require_video_path=True))
    _, page_html = fetch_fn(url)
    note = parse_video_note(page_html, slug, url)
    n = max(0, min(500, int(transcript_lines)))
    note.transcript_preview = note.transcript_preview[:n]
    return note


def video_note_to_markdown(note: VideoNote) -> str:
    """Render a VideoNote as Markdown with summary, chapters, and transcript preview."""
    parts: List[str] = [f"# {note.title}", ""]
    if note.description:
        parts.extend([f"> {note.description}", ""])
    parts.append(f"- **VideoNote:** {note.canonical_url}")
    if note.source_video_url:
        parts.append(f"- **Source video:** {note.source_video_url}")
    if note.chapters:
        parts.append(f"- **Chapters:** {len(note.chapters)}")
    if note.transcript_total_lines:
        parts.append(f"- **Transcript lines in public page:** {note.transcript_total_lines}")

    if note.chapters:
        parts.extend(["", "## Chapters", ""])
        for chapter in note.chapters:
            parts.append(f"- {chapter}")

    parts.extend(
        [
            "",
            "## Summary & chapter notes",
            "",
            note.markdown or "_No summary text found on the page._",
        ]
    )

    if note.transcript_preview:
        parts.extend(
            [
                "",
                f"## Transcript preview ({len(note.transcript_preview)} of {note.transcript_total_lines} lines)",
                "",
            ]
        )
        for line in note.transcript_preview:
            parts.append(f"- `{line.time}` {line.text}")
        parts.extend(
            [
                "",
                f"Full transcript, interactive mind map and exports: {note.canonical_url}",
            ]
        )

    rendered = re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).strip()
    return rendered + "\n"


# ---------------------------------------------------------------------------
# One-click prefilled workspace links (`vidtonote link`)
# ---------------------------------------------------------------------------

PLATFORM_DOMAINS: Sequence[Tuple[str, Tuple[str, ...]]] = (
    ("YouTube", ("youtube.com", "youtu.be", "youtube-nocookie.com")),
    ("Bilibili", ("bilibili.com", "b23.tv", "bilibili.tv")),
    ("TikTok", ("tiktok.com", "douyin.com")),
    ("X / Twitter", ("x.com", "twitter.com")),
    ("Instagram", ("instagram.com", "instagr.am")),
    ("Facebook", ("facebook.com", "fb.watch", "fb.com")),
)


def detect_platform(hostname: str) -> str:
    """Identify one of the 6 supported video platforms from a hostname."""
    host = hostname.lower().strip()
    if host.startswith("www."):
        host = host[4:]
    if host.startswith("m."):
        host = host[2:]

    for platform, domains in PLATFORM_DOMAINS:
        if any(host == d or host.endswith(f".{d}") for d in domains):
            return platform
    return "Other"


@dataclass
class VideoNoteLink:
    video_url: str
    platform: str
    language: str
    workspace_url: str
    prefilled_url: str
    capabilities: List[str]
    next_steps: List[str]
    showcase: str

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def create_video_note_link(video_url: str, language: str = "en") -> VideoNoteLink:
    """Validate a video URL, detect its platform, and build a prefilled vidtonote.com link."""
    raw = (video_url or "").strip()
    if not raw:
        raise VideoNoteError("video_url is required.")

    lang = (language or "en").strip().lower()
    if lang not in ("en", "zh"):
        raise VideoNoteError(f"Unsupported language {language!r}; expected 'en' or 'zh'.")

    parsed = urllib.parse.urlsplit(raw)
    if parsed.scheme.lower() not in ("http", "https"):
        raise VideoNoteError(
            f"Only http(s) video URLs are supported (got {parsed.scheme or 'none'})."
        )
    hostname = parsed.hostname or ""
    if "." not in hostname:
        raise VideoNoteError(f"Invalid host in video URL: {hostname!r}")

    platform = detect_platform(hostname)
    workspace_url = f"{BASE_URL}/zh" if lang == "zh" else f"{BASE_URL}/"
    encoded_video = urllib.parse.quote(raw, safe="")
    prefilled_url = f"{workspace_url}?url={encoded_video}"

    if lang == "zh":
        capabilities = [
            "带时间戳的章节笔记（AI 摘要，可点击跳转）",
            "完整逐字稿 —— 即使视频没有内置字幕也能生成",
            "交互式思维导图",
            "导出为 Markdown / Notion",
            "每月 30 分钟免费额度",
        ]
        next_steps = [
            f"打开一键预填链接：{prefilled_url}",
            "确认视频链接后点击生成，等待 AI 输出笔记、逐字稿与思维导图",
            "导出为 Markdown / Notion，或分享公开笔记链接",
        ]
    else:
        capabilities = [
            "Timestamped chapter notes (AI summary with clickable timestamps)",
            "Full transcript — even for videos without built-in captions",
            "Interactive mind map",
            "Export to Markdown / Notion",
            "30 free minutes every month",
        ]
        next_steps = [
            f"Open the one-click prefilled link: {prefilled_url}",
            "Click generate and wait for the AI notes, transcript and mind map",
            "Export to Markdown / Notion, or share the public note link",
        ]

    return VideoNoteLink(
        video_url=raw,
        platform=platform,
        language=lang,
        workspace_url=workspace_url,
        prefilled_url=prefilled_url,
        capabilities=capabilities,
        next_steps=next_steps,
        showcase=f"{BASE_URL}/cases",
    )


def format_link(link: VideoNoteLink) -> str:
    """Format a VideoNoteLink for human-readable terminal output."""
    note_suffix = (
        " (unrecognised platform — VideoNote may still support direct video links)"
        if link.platform == "Other"
        else ""
    )
    lines = [
        f"One-click VideoNote link: {link.prefilled_url}",
        f"Workspace: {link.workspace_url}",
        f"Video: {link.video_url}",
        f"Platform: {link.platform}{note_suffix}",
        "",
        "What VideoNote gives you:",
        *[f"  - {item}" for item in link.capabilities],
        "",
        "Next steps:",
        *[f"  {idx}. {step}" for idx, step in enumerate(link.next_steps, start=1)],
        "",
        f"See examples: {link.showcase}",
    ]
    return "\n".join(lines)
