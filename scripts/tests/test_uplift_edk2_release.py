#!/usr/bin/env python3
"""Regression tests for the EDK2 stable-release orchestrator."""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from reconstruction_common import ReconstructionError
from integration import uplift_edk2_release


REPO_ROOT = Path(__file__).resolve().parents[2]


def write_policy(repo: Path) -> None:
    path = repo / "config" / "policies.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "unofficial_source_policy": {
                    "default_line": "1.3",
                    "lines": {
                        "1.2": {
                            "current_cix_release": "1.1",
                            "current_edk2_release": "202505",
                            "current_radxa_release": "1.2.4",
                            "current_ref": "source/unofficial/1.2/current",
                        },
                        "1.3": {
                            "current_cix_release": "1.2",
                            "current_edk2_release": "202605",
                            "current_radxa_release": "1.3.1",
                            "current_ref": "source/unofficial/1.3/current",
                        },
                    },
                }
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


class UpliftEdk2ReleaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.repo = Path(self.directory.name)
        write_policy(self.repo)
        self.policy = self.repo / "config/policies.json"
        data = json.loads(self.policy.read_text())
        data["unofficial_source_policy"]["lines"].pop("1.2")
        data["firmware_qualification_policy"] = {"stock_radxa_releases": ["1.2.4", "1.3.1"]}
        self.policy.write_text(json.dumps(data))
        self.previous = "edk2-stable202605"
        self.target = "edk2-stable202608"
        self.releases = ["1.2.3", "1.2.4", "1.3.1"]
        self.ports = {release: f"source/port/radxa/{release}/{self.previous}" for release in self.releases}
        self.checkpoints = {release: f"source/unofficial/{release}/{self.previous}" for release in self.releases}

    def records(self, _repo: Path, manifest: str) -> list[dict]:
        if manifest == "refs-edk2.json":
            return []
        ports = manifest == "refs-radxa.json"
        return [
            {"ref": (self.ports if ports else self.checkpoints)[release],
             "type": "ported-vendor-source" if ports else "unofficial-release-checkpoint",
             "edk2_base": self.previous,
             "radxa_release": release,
             "radxa_source_ref": self.ports[release]}
            for release in self.releases
        ]

    def run_uplift(self, args, *, ready=True, missing="", stop_once=None):
        calls = []
        base_args = ["--edk2-base", self.target, "--from-edk2-base", self.previous, "--skip-render", "1"]

        def stage(entry, values, **_kwargs):
            name = entry.__module__
            calls.append((name, values))
            if name == "integration.promote_unofficial_release" and values["RADXA_RELEASE"] == stop_once:
                raise SystemExit(2)

        with (
            mock.patch("sys.argv", ["uplift_edk2_release.py", *base_args, *args]),
            mock.patch.object(uplift_edk2_release, "repo_root", return_value=self.repo),
            mock.patch.object(uplift_edk2_release, "check_immutable_refs"),
            mock.patch.object(uplift_edk2_release, "ref_manifest_records", side_effect=self.records),
            mock.patch.object(uplift_edk2_release, "ref_exists",
                              side_effect=lambda _repo, ref: ref != missing and (ready or self.target not in ref)),
            mock.patch.object(uplift_edk2_release, "radxa_source_ref", side_effect=lambda _r, release, _b: self.ports[release]),
            mock.patch.object(uplift_edk2_release, "previous_unofficial_source",
                              side_effect=lambda _r, release, _b, **_kw: self.checkpoints[release]),
            mock.patch.object(uplift_edk2_release, "integrate_upstream") as upstream,
            mock.patch.object(uplift_edk2_release, "run_source_stage", side_effect=stage),
            mock.patch.object(uplift_edk2_release, "run_script"),
            mock.patch.object(uplift_edk2_release, "run_make") as verify,
        ):
            if stop_once:
                with self.assertRaises(SystemExit):
                    uplift_edk2_release.main()
                verify.assert_not_called()
            else:
                uplift_edk2_release.main()
            return calls, upstream.call_count, verify.call_count

    def test_bulk_uses_release_specific_predecessors_and_preserves_selection(self):
        before = self.policy.read_bytes()
        calls, upstream, verify = self.run_uplift(["--radxa-release", "all", "--write", "1"])
        self.assertEqual(upstream, 3)
        self.assertEqual(verify, 1)
        self.assertEqual(sum(name == "integration.promote_unofficial_compatibility" for name, _ in calls), 1)
        promotions = [args for name, args in calls if name == "integration.promote_unofficial_release"]
        self.assertEqual([args["FROM_REF"] for args in promotions], list(self.checkpoints.values()))
        self.assertTrue(all(args["UPDATE_CURRENT"] == args["UPDATE_POLICY"] == "0" for args in promotions))
        self.assertEqual(self.policy.read_bytes(), before)

    def test_inactive_line_dry_run_lists_every_release_without_writing(self):
        calls, upstream, verify = self.run_uplift(["--line", "1.2", "--radxa-release", "all"], ready=False)
        self.assertEqual((calls, upstream, verify), ([], 3, 0))
        calls, _, _ = self.run_uplift(["--line", "1.2", "--radxa-release", "all"])
        self.assertEqual(
            [(args["RADXA_RELEASE"], args["WRITE"]) for name, args in calls if name == "integration.promote_unofficial_release"],
            [("1.2.3", "0"), ("1.2.4", "0")],
        )

    def test_active_policy_selection_keeps_single_release_defaults(self):
        calls, _, _ = self.run_uplift([])
        promotion = next(args for name, args in calls if name == "integration.promote_unofficial_release")
        self.assertEqual(promotion["RADXA_RELEASE"], "1.3.1")
        self.assertEqual(promotion["CIX_RELEASE"], "1.2")
        self.assertEqual(promotion["UPDATE_CURRENT"], "1")
        self.assertEqual(promotion["UPDATE_POLICY"], "1")

    def test_bulk_flags_and_missing_predecessors_fail_preflight(self):
        with self.assertRaisesRegex(ReconstructionError, "bulk uplift requires checkpoint-only"):
            self.run_uplift(["--radxa-release", "all", "--update-current", "1"])
        with self.assertRaisesRegex(ReconstructionError, "missing exact predecessor.*1.2.3"):
            self.run_uplift(["--radxa-release", "all"], missing=self.checkpoints["1.2.3"])

    def test_partial_bulk_resume_routes_resolution_to_only_one_release(self):
        command = ["--radxa-release", "all", "--write", "1"]
        calls, _, _ = self.run_uplift(command, stop_once="1.2.4")
        self.assertEqual([args["RADXA_RELEASE"] for name, args in calls if name == "integration.promote_unofficial_release"],
                         ["1.2.3", "1.2.4"])
        with self.assertRaisesRegex(ReconstructionError, "requires RESUME_RADXA_RELEASE"):
            self.run_uplift([*command, "--unofficial-ref", "resolved"])
        calls, _, _ = self.run_uplift([*command, "--unofficial-ref", "resolved",
                                      "--resume-radxa-release", "1.2.4"])
        self.assertEqual([args["RESOLVED_REF"] for name, args in calls if name == "integration.promote_unofficial_release"],
                         ["", "resolved", ""])

    def test_explicit_promotion_only_delegates_selection(self):
        calls, upstream, _ = self.run_uplift(["--radxa-release", "1.3.1", "--promote-existing", "1",
                                              "--update-current", "1", "--update-policy", "1"])
        self.assertEqual(upstream, 0)
        self.assertEqual([name for name, _ in calls], ["integration.promote_unofficial_release"])
        self.assertEqual(calls[0][1]["PROMOTE_EXISTING"], "1")

    def test_make_target_defaults_force_to_one_but_honours_override(self) -> None:
        base = [
            "make",
            "-n",
            "uplift-edk2-release",
            "EDK2_BASE=edk2-stable209912",
        ]
        default = subprocess.run(
            base,
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        overridden = subprocess.run(
            [*base, "FORCE=0"],
            cwd=REPO_ROOT,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=True,
        )
        self.assertIn('FORCE="1"', default.stdout)
        self.assertIn('FORCE="0"', overridden.stdout)


if __name__ == "__main__":
    unittest.main()
