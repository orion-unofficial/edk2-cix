#!/usr/bin/env python3

from __future__ import annotations

import argparse
import html.parser
import pathlib
import re
import sys
import urllib.parse


REFERENCE_ATTRS = {
    "a": "href",
    "iframe": "src",
    "img": "src",
    "link": "href",
    "script": "src",
    "source": "src",
    "audio": "src",
    "video": "src",
}

SEARCH_INDEX_PATTERN = re.compile(r'path_to_searchindex_js\s*=\s*"([^"]+)"')


class ReferenceParser(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.references: list[tuple[str, str, str]] = []
        self.anchors: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect_reference(tag, attrs)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self._collect_reference(tag, attrs)

    def _collect_reference(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        anchor = attributes.get("id") or (attributes.get("name") if tag == "a" else None)
        if anchor:
            self.anchors.add(anchor)
        attr_name = REFERENCE_ATTRS.get(tag)
        if attr_name:
            ref = attributes.get(attr_name)
            if ref:
                self.references.append((tag, attr_name, ref))


def read_references(html_path: pathlib.Path) -> ReferenceParser:
    source = html_path.read_text(encoding="utf-8")
    parser = ReferenceParser()
    parser.feed(source)
    for match in SEARCH_INDEX_PATTERN.finditer(source):
        parser.references.append(("script-inline", "searchindex", match.group(1)))
    return parser


def resolve_reference(build_root: pathlib.Path, html_path: pathlib.Path, path: str) -> pathlib.Path:
    if not path:
        return html_path
    if path.startswith("/"):
        candidate = build_root / path.lstrip("/")
    else:
        candidate = html_path.parent / path
    candidate = candidate.resolve()
    if candidate.is_dir():
        return candidate / "index.html"
    return candidate


def validate_html_file(
    build_root: pathlib.Path,
    html_path: pathlib.Path,
    pages: dict[pathlib.Path, ReferenceParser],
) -> list[str]:
    errors: list[str] = []
    for tag, attribute, ref in pages[html_path].references:
        parsed = urllib.parse.urlsplit(ref)
        if parsed.scheme or parsed.netloc:
            continue
        target = resolve_reference(build_root, html_path, urllib.parse.unquote(parsed.path))
        location = f"{html_path.relative_to(build_root)}: {tag} {attribute}={ref!r}"
        if not target.is_file():
            errors.append(f"{location} targets a missing file")
        elif tag == "a" and parsed.fragment and target in pages:
            if urllib.parse.unquote(parsed.fragment) not in pages[target].anchors:
                errors.append(f"{location} targets a missing anchor")
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Validate that built mdBook HTML references existing local pages, anchors and assets."
    )
    parser.add_argument("build_dir", help="Path to the built documentation root")
    args = parser.parse_args()

    build_root = pathlib.Path(args.build_dir).resolve()
    if not build_root.is_dir():
        parser.error(f"{build_root} is not a directory")

    html_files = sorted(build_root.rglob("*.html"))
    if not html_files:
        parser.error(f"{build_root} does not contain any HTML files")

    pages = {path: read_references(path) for path in html_files}
    errors = [error for path in pages for error in validate_html_file(build_root, path, pages)]

    if errors:
        print("[docs-validate] Broken local references detected:", file=sys.stderr)
        for error in errors:
            print(f"  - {error}", file=sys.stderr)
        return 1

    print(f"[docs-validate] Validated {len(html_files)} HTML files under {build_root}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
