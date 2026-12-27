#!/usr/bin/env python3
"""Unit checks for version-pinned GitHub release resolution."""

from __future__ import annotations

import unittest
from unittest.mock import patch

from build.resolve_release_asset import resolve_release_asset


class ResolveReleaseAssetTests(unittest.TestCase):
    @patch("build.resolve_release_asset.github_request")
    def test_exact_versioned_package_is_preferred(self, request) -> None:
        request.return_value = {
            "assets": [
                {"name": "unrelated.deb"},
                {"name": "edk2-cix_1.2.1+test_all.deb", "id": 42},
            ]
        }

        asset = resolve_release_asset("radxa-pkg/edk2-cix", "1.2.1+test", None)

        self.assertEqual(asset["id"], 42)
        self.assertIn("/releases/tags/1.2.1%2Btest", request.call_args.args[0])

    @patch("build.resolve_release_asset.github_request")
    def test_single_debian_package_is_an_unambiguous_fallback(self, request) -> None:
        request.return_value = {
            "assets": [
                {"name": "README.txt"},
                {"name": "vendor-package.deb", "id": 7},
            ]
        }

        asset = resolve_release_asset("radxa-pkg/edk2-cix", "1.2.1", "token")

        self.assertEqual(asset["id"], 7)
        self.assertEqual(request.call_args.args[1], "token")

    @patch("build.resolve_release_asset.github_request")
    def test_ambiguous_debian_packages_are_rejected(self, request) -> None:
        request.return_value = {
            "assets": [{"name": "one.deb"}, {"name": "two.deb"}]
        }

        with self.assertRaisesRegex(RuntimeError, "multiple .deb assets"):
            resolve_release_asset("radxa-pkg/edk2-cix", "1.2.1", None)

    def test_invalid_repository_or_tag_is_rejected_before_network_access(self) -> None:
        with self.assertRaisesRegex(ValueError, "owner/name"):
            resolve_release_asset("https://example.invalid/repo", "1.2.1", None)
        with self.assertRaisesRegex(ValueError, "Invalid release tag"):
            resolve_release_asset("radxa-pkg/edk2-cix", "latest", None)


class ReplayBatchTests(unittest.TestCase):
    repo = "radxa-pkg/edk2-cix"
    rows = [{"version": v, "release": f"edk2-202208/radxa-{v}"} for v in ("1.2.4", "1.3.3")]

    @staticmethod
    def release(tag):
        name = f"edk2-cix_{tag}_all.deb"
        return {"tag_name": tag, "assets": [
            {"name": name, "browser_download_url": f"https://github.com/a/b/releases/download/{tag}/{name}"}
        ]}

    @patch("ci.replay_assets.github_request")
    def test_one_list_preserves_order_and_explicit_sources(self, request):
        from ci.replay_assets import resolve
        request.return_value = [self.release(v) for v in ("1.3.3", "1.4.0", "1.2.4")]
        result = resolve(self.repo, self.rows, "token")
        self.assertEqual([(r["tag"], r["source_target"]) for r in result],
                         [(r["version"], r["release"]) for r in self.rows])
        request.assert_called_once_with(f"https://api.github.com/repos/{self.repo}/releases?per_page=100", "token")

    @patch("build.resolve_release_asset.github_request")
    @patch("ci.replay_assets.github_request")
    def test_only_missing_tag_uses_single_lookup(self, listing, single):
        from ci.replay_assets import resolve
        listing.return_value = [self.release("1.2.4")]
        single.return_value = self.release("1.3.3")
        self.assertEqual(resolve(self.repo, self.rows, None)[1]["asset_name"], "edk2-cix_1.3.3_all.deb")
        single.assert_called_once_with(f"https://api.github.com/repos/{self.repo}/releases/tags/1.3.3", None)
        single.return_value = self.release("1.2.4")
        with self.assertRaises(RuntimeError):
            resolve(self.repo, self.rows, None)

    @patch("ci.replay_assets.github_request")
    def test_duplicates_empty_lists_and_invalid_assets_fail(self, request):
        from ci.replay_assets import resolve
        for rows in ([], self.rows * 2):
            with self.assertRaises(ValueError):
                resolve(self.repo, rows, None)
        request.assert_not_called()
        request.return_value = [self.release("1.2.4")] * 2
        with self.assertRaises(ValueError):
            resolve(self.repo, self.rows, None)
        request.return_value = [self.release("1.2.4")]
        request.return_value[0]["assets"][0]["name"] = "../bad.deb"
        with self.assertRaises(ValueError):
            resolve(self.repo, self.rows, None)


if __name__ == "__main__":
    unittest.main()
