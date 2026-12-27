"""Bind both board jobs to the same release metadata for each pinned version."""

import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from build.resolve_release_asset import (
    GITHUB_REPOSITORY_RE, TAG_RE, github_request, resolve_release_asset, select_asset,
)


def resolve(repository, rows, token):
    if not GITHUB_REPOSITORY_RE.fullmatch(repository):
        raise ValueError("Invalid upstream repository")
    tags = [row["version"] for row in rows]
    if not tags or len(set(tags)) != len(tags) or not all(TAG_RE.fullmatch(t) for t in tags):
        raise ValueError("Expected distinct, nonempty release tags")
    releases = {}
    if len(tags) > 1:
        # A missing older tag may be beyond the first page. Resolve exactly
        # that tag with the standalone resolver, never a neighbouring release.
        listing = github_request(f"https://api.github.com/repos/{repository}/releases?per_page=100", token)
        if not isinstance(listing, list):
            raise ValueError("Invalid upstream release list")
        for item in listing:
            tag = item["tag_name"]
            if tag in tags and not item.get("draft"):
                if tag in releases:
                    raise ValueError(f"Duplicate upstream release: {tag}")
                releases[tag] = item

    result = []
    for row in rows:
        tag = row["version"]
        asset = (select_asset(releases[tag], tag) if tag in releases
                 else resolve_release_asset(repository, tag, token))
        name, url = asset["name"], asset["browser_download_url"]
        if (not re.fullmatch(r"[A-Za-z0-9_+.~:-]+\.deb", name)
                or urlsplit(url).scheme != "https" or urlsplit(url).netloc != "github.com"
                or not row["release"]):
            raise ValueError(f"Invalid replay inputs for {tag}")
        result.append(dict(tag=tag, source_target=row["release"], asset_name=name, asset_download_url=url))
    return result


if __name__ == "__main__":
    stock = os.environ.get("STOCK_RELEASES")
    if stock:
        rows = json.loads(stock)["include"]
    else:
        version, source = sys.argv[1:]
        rows = [{"version": version, "release": source}]
    assets = resolve(os.environ["UPSTREAM_REPOSITORY"], rows, os.environ.get("GITHUB_TOKEN"))
    print("releases=" + json.dumps(assets, separators=(",", ":")))
