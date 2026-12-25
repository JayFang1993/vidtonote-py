"""Command-line interface for vidtonote."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Optional, Sequence

from .core import (
    VERSION,
    VideoNoteError,
    create_video_note_link,
    format_cases,
    format_link,
    get_video_note,
    list_public_cases,
    video_note_to_markdown,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="vidtonote",
        description=(
            "Zero-dependency, keyless CLI for VideoNote (https://vidtonote.com/) — "
            "browse public video notes, read Markdown summaries/transcripts, and "
            "generate one-click prefilled VideoNote links."
        ),
    )
    parser.add_argument(
        "-v",
        "--version",
        action="version",
        version=f"vidtonote {VERSION}",
    )

    subparsers = parser.add_subparsers(dest="command", metavar="<command>")

    # 1. cases
    cases_parser = subparsers.add_parser(
        "cases",
        help="List public VideoNote cases from https://vidtonote.com/cases",
    )
    cases_parser.add_argument(
        "positional_query",
        nargs="?",
        default=None,
        help="Optional keyword filter (alternative to --query)",
    )
    cases_parser.add_argument(
        "-q",
        "--query",
        dest="query",
        default=None,
        help="Filter public cases by keyword (case-insensitive)",
    )
    cases_parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of cases to return (default: 10, max: 30)",
    )
    cases_parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    # 2. note
    note_parser = subparsers.add_parser(
        "note",
        help="Fetch a public VideoNote page (https://vidtonote.com/video/<slug>) as Markdown",
    )
    note_parser.add_argument(
        "slug_or_url",
        help="Public note slug or https://vidtonote.com/video/<slug> URL",
    )
    note_parser.add_argument(
        "--transcript",
        type=int,
        default=20,
        help="Number of transcript preview lines to include (default: 20)",
    )
    note_parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    # 3. link
    link_parser = subparsers.add_parser(
        "link",
        help="Detect video platform and generate a one-click prefilled vidtonote.com link",
    )
    link_parser.add_argument(
        "video_url",
        help="Source video URL (YouTube, Bilibili, TikTok, X, Instagram, Facebook)",
    )
    link_parser.add_argument(
        "--lang",
        choices=("en", "zh"),
        default="en",
        help="Target VideoNote workspace language: en or zh (default: en)",
    )
    link_parser.add_argument(
        "--json",
        action="store_true",
        help="Output machine-readable JSON",
    )

    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if not args.command:
        parser.print_help()
        return 0

    try:
        if args.command == "cases":
            query = args.query if args.query is not None else args.positional_query
            result = list_public_cases(query=query, limit=args.limit)
            if args.json:
                print(json.dumps(result.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(format_cases(result))
            return 0

        if args.command == "note":
            note = get_video_note(args.slug_or_url, transcript_lines=args.transcript)
            if args.json:
                print(json.dumps(note.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(video_note_to_markdown(note), end="")
            return 0

        if args.command == "link":
            link = create_video_note_link(args.video_url, language=args.lang)
            if args.json:
                print(json.dumps(link.to_dict(), ensure_ascii=False, indent=2))
            else:
                print(format_link(link))
            return 0

        parser.print_help()
        return 2
    except VideoNoteError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
