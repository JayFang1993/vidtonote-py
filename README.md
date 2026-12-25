# vidtonote

**Zero-dependency, keyless Python CLI for [VideoNote](https://vidtonote.com/)**

Browse public AI video notes, fetch clean Markdown summaries, chapters and transcript previews, and generate one-click prefilled [VideoNote](https://vidtonote.com/) links for **YouTube, Bilibili, TikTok, X / Twitter, Instagram, and Facebook** — using only the Python standard library (`Python >= 3.9`, no API key required).

[Website](https://vidtonote.com/) · [Public Showcase](https://vidtonote.com/cases) · [Chrome Extension](https://chromewebstore.google.com/detail/videonote-%E2%80%94-one-click-ai/nnehjobfdbgjkndkbdhhidbfedblhdnf) · [MCP Server (Node.js)](https://github.com/JayFang1993/videonote-mcp)

---

## Installation

```bash
pip install vidtonote
```

Requires Python 3.9+ with **zero third-party runtime dependencies**.

## Commands

### 1. Browse public video note cases (`vidtonote cases`)

Fetches public notes from [`https://vidtonote.com/cases`](https://vidtonote.com/cases) with graceful fallback when offline:

```bash
# List public cases
vidtonote cases

# Filter by keyword
vidtonote cases --query ai

# Machine-readable JSON output
vidtonote cases --query alphafold --json
```

### 2. Read a public video note as Markdown (`vidtonote note`)

Fetches a public note from `https://vidtonote.com/video/<slug>` and prints the Markdown summary, chapters, and transcript preview. Strictly SSRF-protected: only exact host `vidtonote.com` over `https://` is permitted, and every HTTP redirect hop is manually re-validated.

```bash
# By slug
vidtonote note alphafold-protein-folding-ai

# By full public note URL
vidtonote note https://vidtonote.com/video/alphafold-protein-folding-ai

# Include more transcript lines or emit JSON
vidtonote note alphafold-protein-folding-ai --transcript 40
vidtonote note alphafold-protein-folding-ai --json
```

### 3. Generate a one-click prefilled VideoNote link (`vidtonote link`)

Detects YouTube, Bilibili, TikTok, X / Twitter, Instagram, and Facebook URLs and generates a one-click prefilled VideoNote link (English or Chinese workspace):

```bash
# English workspace (default)
vidtonote link "https://www.youtube.com/watch?v=dQw4w9WgXcQ"

# Chinese workspace
vidtonote link "https://www.bilibili.com/video/BV1xx411c7mD" --lang zh

# JSON output
vidtonote link "https://x.com/vidtonote/status/1234567890" --lang en --json
```

## Security & Privacy

- **Zero API keys, accounts, or telemetry.**
- **Zero third-party runtime dependencies** — pure Python standard library.
- **Strict SSRF protection**: `vidtonote note` only allows `https://vidtonote.com/video/<slug>` with exact host matching (`vidtonote.com`) and a custom `HTTPRedirectHandler` that re-validates every redirect target and blocks internal/private networks and external domains.
- `vidtonote link` makes no network requests at all.

## Ecosystem

- **Web App:** [https://vidtonote.com/](https://vidtonote.com/) — AI video summarizer, timestamped chapters, full transcripts, and interactive mind maps (30 free minutes/month).
- **Chrome Extension:** [VideoNote — One-Click AI Video Notes on Chrome Web Store](https://chromewebstore.google.com/detail/videonote-%E2%80%94-one-click-ai/nnehjobfdbgjkndkbdhhidbfedblhdnf)
- **MCP Server & Agent Skill (Node.js):** [JayFang1993/videonote-mcp](https://github.com/JayFang1993/videonote-mcp)

## Development

```bash
git clone https://github.com/JayFang1993/vidtonote-py.git
cd vidtonote-py
python3 -m unittest discover -s tests -v
```

## License

[MIT](./LICENSE) © JayFang1993
