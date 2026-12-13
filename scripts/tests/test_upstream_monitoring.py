#!/usr/bin/env python3
"""Regression checks for complete and date-coupled upstream monitoring."""

import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from ci.check_upstream_versions import (
    LocalState,
    RemoteRef,
    comparison_items,
    evaluate_comparison,
    should_fail,
    write_github_summary,
    stable_tag_differences,
    remote_selected_at_or_before,
    validate_remote_monitoring,
)
from ci.orion_upstream_discovery import (
    cix_publication,
    github_history,
    github_tree,
    odp_adoption,
    radxa_supports_board,
    select_publication,
)
from reconstruction_common import ReconstructionError


ROOT = Path(__file__).resolve().parents[2]
CHECKS = {item["id"]: item for item in json.loads(
    (ROOT / "config/upstream-versions.json").read_text(encoding="utf-8")
)["checks"]}


def config(check: str, group: str) -> dict:
    return dict(comparison_items(CHECKS[check]))[group]


class UpstreamMonitoringTests(unittest.TestCase):
    def write_json(self, path: Path, payload: dict) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload), encoding="utf-8")

    def test_source_remote_requires_a_check_or_reasoned_opt_out(self) -> None:
        with tempfile.TemporaryDirectory(
            prefix="upstream-monitoring-test-"
        ) as tmp:
            root = Path(tmp)
            remotes_path = root / "config" / "remotes.json"
            self.write_json(
                remotes_path,
                {
                    "remotes": {
                        "source": {
                            "type": "upstream",
                            "url": "https://example.invalid/source",
                        }
                    }
                },
            )
            self.write_json(
                root / "config" / "refs-source.json",
                {
                    "refs": [
                        {
                            "ref": "source/base/example/v1",
                            "remote": "source",
                        }
                    ]
                },
            )

            with self.assertRaisesRegex(
                ReconstructionError,
                "source remotes lack",
            ):
                validate_remote_monitoring(root, [])

            self.write_json(
                remotes_path,
                {
                    "remotes": {
                        "source": {
                            "type": "upstream",
                            "monitor": False,
                        }
                    }
                },
            )
            with self.assertRaisesRegex(
                ReconstructionError,
                "source remotes lack",
            ):
                validate_remote_monitoring(root, [])

            self.write_json(
                remotes_path,
                {
                    "remotes": {
                        "source": {
                            "type": "upstream",
                            "monitor": False,
                            "monitor_reason": (
                                "upstream no longer publishes this "
                                "retained input"
                            ),
                        }
                    }
                },
            )
            validate_remote_monitoring(root, [])

    def test_stable_tag_inventory_checks_point_tags_and_peeled_objects(self) -> None:
        refs = [RemoteRef("older", "refs/tags/edk2-stable202205"),
                RemoteRef("base", "refs/tags/edk2-stable202508"),
                RemoteRef("tag", "refs/tags/edk2-stable202508.01"),
                RemoteRef("fix", "refs/tags/edk2-stable202508.01^{}")]
        recorded = {"edk2-stable202508": "base"}
        self.assertEqual(stable_tag_differences(recorded, refs), ["missing local edk2-stable202508.01"])
        recorded["edk2-stable202508.01"] = "fix"
        self.assertEqual(stable_tag_differences(recorded, refs), [])
        recorded["edk2-stable202508"] = "unexpected"
        self.assertEqual(stable_tag_differences(recorded, refs), ["upstream object differs for edk2-stable202508"])

    def test_date_coupled_snapshot_selects_the_expected_commit(self) -> None:
        timestamp = "2026-08-12T12:34:56Z"
        snapshot_ref = f"refs/heads/master@{{{timestamp}}}"
        selected = remote_selected_at_or_before(
            Path("."),
            "edk2-platforms",
            "refs/heads/master",
            timestamp,
            {"edk2-platforms": [RemoteRef("selected-object", snapshot_ref)]},
            False,
        )

        self.assertIsNotNone(selected)
        self.assertEqual(selected.object_id, "selected-object")
        self.assertEqual(selected.label, snapshot_ref)


class OrionPublicationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bios = config("cix-bios", "commits")
        self.anchor = self.bios["observed_release"]
        self.stable = (self.anchor["object_id"], self.anchor["subject"])
        self.links = {key: item["object_id"] for key, item in self.bios["components"].items()}

    def test_cix_history_ranks_quarter_and_dotted_release_candidates(self) -> None:
        higher_rc = "CIX P1 BIOS 2026Q3 RC2.10 RELEASE"
        older_rc = "CIX P1 BIOS 2026Q2 RC4 RELEASE"
        self.assertEqual(select_publication([self.stable], self.anchor)[0], "published-rc")
        self.assertEqual(select_publication([("1" * 40, higher_rc), self.stable], self.anchor)[:3],
                         ("new-release", "1" * 40, higher_rc))
        self.assertEqual(select_publication([("2" * 40, older_rc), self.stable], self.anchor)[0],
                         "changed")
        self.assertEqual(select_publication([("3" * 40, "general maintenance"), self.stable], self.anchor)[0],
                         "published-rc")

    def test_cix_history_does_not_hide_unknown_releases_or_anchor_movement(self) -> None:
        for head, expected in (
            (("1" * 40, self.stable[1]), "changed"),
            (("2" * 40, "CIX P1 BIOS 2026Q4 PREVIEW RELEASE"), "unknown-release"),
        ):
            with self.subTest(head=head):
                self.assertEqual(select_publication([head, self.stable], self.anchor)[0], expected)
        self.assertEqual(select_publication([("3" * 40, "initial commit")], self.anchor)[0],
                         "history-unverified")

    def test_cix_rc_publication_proves_actual_gitlinks_despite_shared_core(self) -> None:
        def history(_repo, remote, _branch):
            if remote == "cix-bios":
                return [self.stable]
            key = next(key for key, component in self.bios["components"].items()
                       if component["remote"] == remote)
            stage = "CIX P1 2026Q2 RC4 RELEASE" if key == "edk2" else "CIX P1 2026Q3 RC2.3 RELEASE"
            entries = [(self.links[key], stage)]
            if key != "edk2":
                entries.append((self.bios["components"][key]["previous"], "CIX P1 2026Q2 RC4 RELEASE"))
            return entries

        with patch("ci.orion_upstream_discovery.github_history", side_effect=history), patch(
            "ci.orion_upstream_discovery.gitlinks", return_value=self.links,
        ):
            status, label, detail = cix_publication(ROOT, self.bios, "cix-1.2/bios")
        self.assertEqual(status, "published-rc")
        self.assertIn("2026Q3 RC2.3", label)
        self.assertIn(self.links["edk2"] + " (CIX P1 2026Q2 RC4 RELEASE; unchanged from Q2 RC4)", detail)
        self.assertIn("edk2-platforms " + self.links["edk2-platforms"], detail)
        self.assertIn("edk2-non-osi " + self.links["edk2-non-osi"], detail)

    def test_component_drift_or_missing_history_are_visible(self) -> None:
        def history(_repo, remote, _branch):
            if remote == "cix-bios":
                return [self.stable]
            key = next(key for key, component in self.bios["components"].items()
                       if component["remote"] == remote)
            prior = (self.bios["components"][key]["previous"], "CIX P1 2026Q2 RC4 RELEASE")
            if key == "edk2":
                return [("f" * 40, "development head"), prior]
            return [(self.links[key], "component release"), prior]

        with patch("ci.orion_upstream_discovery.github_history", side_effect=history), patch(
            "ci.orion_upstream_discovery.gitlinks", return_value=self.links,
        ):
            result = cix_publication(ROOT, self.bios, "bios")
        self.assertEqual(result[0], "component-drift")
        self.assertIn("f" * 40, result[2])
        with patch("ci.orion_upstream_discovery.github_history", return_value=[self.stable]), patch(
            "ci.orion_upstream_discovery.gitlinks", return_value=self.links,
        ):
            self.assertEqual(cix_publication(ROOT, self.bios, "bios")[0], "history-unverified")
            changed = dict(self.links, edk2="f" * 40)
            with patch("ci.orion_upstream_discovery.gitlinks", return_value=changed):
                self.assertEqual(cix_publication(ROOT, self.bios, "bios")[0], "changed")

    def test_bootloader_ga_and_rc_have_different_statuses(self) -> None:
        ga = config("cix-bootloader1", "release")
        rc = config("cix-bootloader1", "discovery")
        observed = rc["observed_release"]
        previous = rc["previous_release"]
        history = [(observed["object_id"], observed["subject"]),
                   (previous["object_id"], previous["subject"]),
                   ("a" * 40, "CIX P1 GA 2026Q1 RELEASE")]
        check = CHECKS["cix-bootloader1"]
        with patch("ci.check_upstream_versions.local_state", return_value=LocalState("BL1", "1.2", "a" * 40)), patch(
            "ci.check_upstream_versions.github_history", return_value=history,
        ), patch("ci.orion_upstream_discovery.github_history", return_value=history):
            release = evaluate_comparison(ROOT, check, "release", ga, {}, False)
            candidate = evaluate_comparison(ROOT, check, "discovery", rc, {}, False)
            self.assertEqual(release.status, "current")
            self.assertIn("GA baseline", release.detail)
            self.assertEqual(candidate.status, "published-rc")
            self.assertFalse(should_fail(candidate, "policy"))
            history.insert(0, ("c" * 40, "CIX P1 GA 2026Q4 RELEASE"))
            newer_ga = evaluate_comparison(ROOT, check, "release", ga, {}, False)
            self.assertEqual(newer_ga.status, "stale")
            self.assertTrue(should_fail(newer_ga, "policy"))
            history[0] = ("c" * 40, "CIX P1 GA 2026Q4 HOTFIX RELEASE")
            unknown = evaluate_comparison(ROOT, check, "release", ga, {}, False)
            self.assertEqual(unknown.status, "unavailable")
            self.assertIn("unrecognised production release marker", unknown.detail)
            self.assertTrue(should_fail(unknown, "policy"))

    def test_coverage_errors_have_distinct_mandatory_and_advisory_outcomes(self) -> None:
        check = CHECKS["cix-bios"]
        unavailable = ReconstructionError("remote branch inaccessible")
        with patch("ci.check_upstream_versions.local_state", return_value=LocalState("BIOS", "1.2", "a" * 40)), patch(
            "ci.check_upstream_versions.github_history", side_effect=unavailable,
        ), patch("ci.orion_upstream_discovery.github_history", side_effect=unavailable):
            release = evaluate_comparison(ROOT, check, "release", config("cix-bios", "release"), {}, False)
            candidate = evaluate_comparison(ROOT, check, "commits", self.bios, {}, False)
        self.assertEqual((release.status, candidate.status), ("unavailable", "unavailable"))
        self.assertTrue(should_fail(release, "policy"))
        self.assertFalse(should_fail(candidate, "policy"))
        with tempfile.TemporaryDirectory() as tmp:
            report = Path(tmp) / "summary.md"
            write_github_summary([release, candidate], report)
            text = report.read_text()
        self.assertIn("Mandatory checks (1) with failures: 1.", text)
        self.assertIn("Advisory coverage is incomplete", text)

    def test_missing_or_moved_radxa_recorded_tag_fails_even_with_newer_tag(self) -> None:
        check = CHECKS["radxa"]
        remote = {"radxa-edk2-cix": [RemoteRef("a" * 40, "refs/tags/1.3.4")]}
        with patch("ci.check_upstream_versions.local_state", return_value=LocalState("1.3.3", "1.3.3", "c" * 40)):
            for expected, record in (
                ("unavailable", []),
                ("changed", [RemoteRef("b" * 40, "refs/tags/1.3.3")]),
                ("stale", [RemoteRef("c" * 40, "refs/tags/1.3.3")]),
            ):
                with self.subTest(expected=expected):
                    refs = {key: newer + record for key, newer in remote.items()}
                    result = evaluate_comparison(ROOT, check, "release", config("radxa", "release"), refs, False)
                    self.assertEqual(result.status, expected)
                    self.assertTrue(should_fail(result, "policy"))

    def test_radxa_board_support_checks_exact_tagged_platforms(self) -> None:
        with patch("ci.orion_upstream_discovery.github_tree") as tree:
            tree.side_effect = [
                {"src/edk2-platforms": ("160000", "a" * 40)},
                {name: ("100644", "b" * 40)
                 for name in ("Platform/Radxa/Orion/O6/O6.dsc", "Platform/Radxa/Orion/O6/O6.fdf")},
            ] * 2
            self.assertTrue(radxa_supports_board(ROOT, "radxa", "platforms", "c" * 40, "O6"))
            self.assertFalse(radxa_supports_board(ROOT, "radxa", "platforms", "c" * 40, "O6N"))
            tree.assert_any_call(ROOT, "platforms", "a" * 40)

    def test_odp_adoption_checks_merge_presence_and_exact_live_gitlinks(self) -> None:
        odp = config("odp-o6", "discovery")
        head, merge = "f" * 40, odp["merge_commit"]
        histories = {odp["remote"]: [(head, "update"), (merge, "PR #108")], "cix-bios": [self.stable]}
        with patch("ci.orion_upstream_discovery.github_history", side_effect=lambda _repo, key, _ref: histories[key]), patch(
            "ci.orion_upstream_discovery.github_json", return_value={"merged": True, "merge_commit_sha": merge},
        ), patch("ci.orion_upstream_discovery.gitlinks", side_effect=[self.links, self.links, self.links]):
            self.assertEqual(odp_adoption(ROOT, odp)[0], "adopted")
        with patch("ci.orion_upstream_discovery.github_history", side_effect=lambda _repo, key, _ref: histories[key]), patch(
            "ci.orion_upstream_discovery.github_json", return_value={"merged": True, "merge_commit_sha": merge},
        ), patch("ci.orion_upstream_discovery.gitlinks", side_effect=[
            self.links, dict(self.links, edk2="d" * 40), self.links,
        ]):
            self.assertEqual(odp_adoption(ROOT, odp)[0], "adoption-drift")
        with patch("ci.orion_upstream_discovery.github_history", return_value=[(head, "rewrite")]), patch(
            "ci.orion_upstream_discovery.github_json", return_value={"merged": True, "merge_commit_sha": merge},
        ):
            self.assertEqual(odp_adoption(ROOT, odp)[0], "history-unverified")

    def test_incomplete_public_api_responses_fail_closed(self) -> None:
        for response in ({}, [], [{"sha": "not a commit"}]):
            with self.subTest(response=response), patch(
                "ci.orion_upstream_discovery.github_json", return_value=response,
            ), self.assertRaises(ReconstructionError):
                github_history(ROOT, "vendor", "refs/heads/main")
        with patch("ci.orion_upstream_discovery.github_json", return_value={"truncated": True, "tree": []}):
            with self.assertRaisesRegex(ReconstructionError, "truncated"):
                github_tree(ROOT, "vendor", "a" * 40)


if __name__ == "__main__":
    unittest.main()
