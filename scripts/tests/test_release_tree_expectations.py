#!/usr/bin/env python3
"""Exercise source rendering with stale metadata and no generated cache refs."""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from reconstruction_common import (
    ReconstructionError,
    clear_metadata_caches,
    matrix_release_branches,
    release_entries,
    release_entry,
    rev_parse,
    synthesise_release_entry,
    tree_id,
    show_file,
)
from build.render_release_branch import apply_release_metadata, ensure_worktree, render_from_plan, validate_release_metadata
from tests.test_buildbox_runtime import fake_buildbox_engine
from tests.test_support import commit_all, git, run, write_file
from tests.test_firmware_chain import SignedFirmwareFixture, vendor


ROOT = Path(__file__).resolve().parents[2]
PREFIX = "source/cache/release/custom/"


class ReleaseTreeExpectationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.signed_tmp = tempfile.TemporaryDirectory(prefix="render-signed-fixture-")
        cls.addClassCleanup(cls.signed_tmp.cleanup)
        cls.signed = SignedFirmwareFixture(cls.signed_tmp.name)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="edk2-cix-tree-expectations.")
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / "origin"
        self.repo.mkdir()
        git(self.repo, "init", "-b", "build")
        git(self.repo, "config", "user.name", "Render Test")
        git(self.repo, "config", "user.email", "render-test")
        write_file(self.repo, "VERSION", "1.2.1\n")
        write_file(self.repo, "debian/changelog", "edk2-cix (1.2.1) main; urgency=medium\n")
        write_file(self.repo, "debian/control", "preserve packaging\n")
        write_file(self.repo, "src/payload", "preserve firmware\n")
        # Exercise both real cryptographic gates at the public Make boundary.
        # Only compilation is replaced by a small signed fixture executable.
        package = self.repo / "src/edk2-non-osi/Platform/CIX/Sky1/PackageTool"
        shutil.copytree(self.signed.package, package)
        # The structural preflight inspects actual headers/layouts and all
        # selected vendor runtime payloads, even when compilation is substituted.
        for name in ('sfh_fw.bin', 'ec_fw.bin', 'se_config.bin', 'trustzone_config.bin'):
            (package / 'Firmwares' / name).write_bytes(vendor('1.3.1', 'Firmwares/' + name))
        (package / 'spi_flash_config_ota.json').write_bytes(vendor('1.3.1', 'spi_flash_config_ota.json'))
        for relative in ('src/edk2/MdePkg/Include/Library/DebugLib.h',
                         'src/edk2-platforms/Platform/Radxa/Orion/O6/O6.fdf'):
            dest = self.repo / relative
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(show_file(ROOT, 'source/unofficial/1.3/current', relative))
        bl1 = (package / "Firmwares/bootloader1.img").read_bytes()
        curated = self.repo / "src/cix-v1.2/release-payloads/bootloader1-2026q1.img"
        curated.parent.mkdir(parents=True, exist_ok=True)
        curated.write_bytes(bl1)
        (self.repo / "fixture-flash.bin").write_bytes(self.signed.flash_fixture()[0])
        (self.repo / "config").mkdir(exist_ok=True)
        shutil.copy2(ROOT / "config/firmware-trust.json", self.repo / "config/firmware-trust.json")
        write_file(self.repo, "config/bootloader1-payloads.json", json.dumps({
            "schema_version": 1, "vendor_tool": {"sha256": "0" * 64},
            "payloads": [{"sha256": hashlib.sha256(bl1).hexdigest(), "size": len(bl1),
                          "vendor_signature_qualified": True, "provenance": [{"ref": "fixture"}]}],
        }))
        # Stop at the firmware-build boundary: exercise the real top-level
        # Makefile, renderer, worktree preparation and output mirroring.
        write_file(self.repo, "Makefile", (
            "firmware-build buildbox-firmware-build deterministic-replay:\n"
            "\t@mkdir -p src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_GCC\n"
            "\t@cp fixture-flash.bin src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_GCC/cix_flash_all.bin\n"
            "\t@printf '%s\\n' 'ARTEFACT_MODE=$(ARTEFACT_MODE)' 'ENABLE_FIRMWARE_FIXES=$(ENABLE_FIRMWARE_FIXES)' 'CIX_RELEASE=$(CIX_RELEASE)' > src/Build/$(FIRMWARE_BOARD)/$(FIRMWARE_TARGET)_GCC/BuildOptions\n"
        ))
        write_file(self.repo, "src/Makefile", "# -vw 6084 -vw 6161 -vw 6033 -vw 6049 -vw 6050\n")
        write_file(self.repo, "scripts/ensure_build_deps.sh", "common_packages=(\n    python3\n)\n")
        self.source = commit_all(self.repo, "source with stale package metadata")
        for edk2 in ("202605", "202608"):
            git(self.repo, "branch", f"source/base/edk2/edk2-stable{edk2}", self.source)
            for radxa in ("1.2.4", "1.3.1"):
                git(self.repo, "branch", f"source/unofficial/{radxa}/edk2-stable{edk2}", self.source)
        for component in ("tf-a", "op-tee"):
            git(self.repo, "branch", f"source/vendor/cix/1.2/{component}", self.source)
        for radxa in ("1.2.4", "1.3.1"):
            write_file(self.repo, "debian/changelog", f"edk2-cix ({radxa}) main; urgency=medium\n")
            vendor_commit = commit_all(self.repo, f"Radxa {radxa} metadata")
            git(self.repo, "branch", f"source/vendor/radxa/{radxa}/edk2-stable202208", vendor_commit)
        write_file(self.repo, 'config/refs-unofficial.json', json.dumps({'refs': [
            {'ref': f'source/unofficial/{radxa}/edk2-stable{edk2}',
             'radxa_release': radxa, 'type': 'unofficial-release-checkpoint',
             'object_id': self.source, 'tree_id': tree_id(self.repo, self.source)}
            for edk2 in ('202605', '202608') for radxa in ('1.2.4', '1.3.1')
        ]}))
        write_file(self.repo, "config/policies.json", "{}\n")
        write_file(self.repo, "config/refs-source-target-cache.json", '{"refs": []}\n')
        clear_metadata_caches()
        self.addCleanup(clear_metadata_caches)
        runner = Path(self.temp.name) / 'buildbox-runner.sh'
        runner.write_text('#!/bin/sh\n[ "$1" != --check-workspace ] || exit 0\nmake_command=$1\nshift\nexec "$make_command" -C "$EDK2_CIX_FIRMWARE_ROOT" "$@"\n')
        runner.chmod(0o755)
        self.environment = patch.dict(os.environ, {
            "BUILDBOX_RUNNER": str(runner),
            "EDK2_CIX_TMP_ROOT": str(Path(self.temp.name) / "tmp"),
            "EDK2_CIX_BL1_TOOL": str(Path(self.temp.name) / "unavailable-tool"),
        })
        self.environment.start()
        self.addCleanup(self.environment.stop)

    def assert_render(self, repo: Path, target: str) -> str:
        branch, entry = release_entry(repo, target, require=True)
        before_index = git(repo, "write-tree").stdout
        before_refs = git(repo, "show-ref").stdout
        rendered = render_from_plan(repo, branch, entry, verbose=False)
        self.assertEqual(tree_id(repo, rendered), entry["tree_id"])
        validate_release_metadata(repo, rendered, entry, branch)
        self.assertEqual(git(repo, "show", f"{rendered}:src/payload").stdout, "preserve firmware\n")
        self.assertEqual(git(repo, "show", f"{rendered}:debian/control").stdout, "preserve packaging\n")
        self.assertEqual(git(repo, "write-tree").stdout, before_index)
        self.assertEqual(git(repo, "show-ref").stdout, before_refs)
        return tree_id(repo, rendered)

    def test_every_custom_tuple_and_alias_renders_without_cache_records(self) -> None:
        branches, _ = matrix_release_branches(self.repo)
        custom = sorted(branch for branch in branches if branch.startswith(PREFIX))
        self.assertEqual(len(custom), 17)
        for branch in custom:
            with self.subTest(target=branch):
                self.assert_render(self.repo, branch)

    def test_repeated_render_reuses_worktree_across_wall_clock_changes(self) -> None:
        for target in ("edk2-202605/radxa-1.3.1/unofficial", "edk2-202605/radxa-1.2.4/unofficial"):
            branch, entry = release_entry(self.repo, target, require=True)
            commits = []
            for date in ("2026-09-01T00:00:00Z", "2026-09-17T12:00:00Z"):
                with patch.dict(os.environ, {"GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}):
                    commits.append(render_from_plan(self.repo, branch, entry, verbose=False))
            self.assertEqual(commits[0], commits[1])
            first = ensure_worktree(self.repo, branch, commits[0], verbose=False)
            try:
                self.assertEqual(first, ensure_worktree(self.repo, branch, commits[1], verbose=False))
            finally:
                git(self.repo, "worktree", "remove", "--force", str(first))

    def test_fresh_clone_uses_remote_refs_and_does_not_need_generated_branches(self) -> None:
        commit_all(self.repo, "build metadata")
        clone = Path(self.temp.name) / "clone"
        run(["git", "clone", "--no-local", str(self.repo), str(clone)], cwd=self.repo)
        self.assertEqual(git(clone, "branch", "--format=%(refname:short)").stdout.strip(), "build")
        self.assertEqual(git(clone, "for-each-ref", "refs/remotes/origin/source/cache").stdout, "")
        self.assert_render(clone, "edk2-202605/radxa-1.3.1/unofficial")

    def test_make_build_from_fresh_clone_preserves_the_reported_arguments(self) -> None:
        shutil.copy2(ROOT / "Makefile", self.repo / "Makefile")
        shutil.copytree(ROOT / "scripts", self.repo / "scripts", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        commit_all(self.repo, "real build orchestration")
        clone = Path(self.temp.name) / "make-clone"
        run(["git", "clone", "--no-local", str(self.repo), str(clone)], cwd=self.repo)
        result = run([
            "make", "build",
            "RELEASE=edk2-202605/radxa-1.3.1/unofficial",
            "ARTEFACT_MODE=custom", "FIRMWARE_BOARD=O6", "FIRMWARE_TARGET=RELEASE",
            "FIRMWARE_DISTRO=trixie", "ENABLE_FIRMWARE_FIXES=false", "ENABLE_CORE_ORDER=cix",
            "ENABLE_EXPERIMENTAL_UEFI_SETTINGS=false", "DEBUG_VERBOSE=false", "CIX_RELEASE=",
        ], cwd=clone, check=False)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        outputs = list((clone / "dist").rglob("BuildOptions"))
        self.assertEqual(len(outputs), 1)
        self.assertEqual(outputs[0].read_text(), "ARTEFACT_MODE=custom\nENABLE_FIRMWARE_FIXES=false\nCIX_RELEASE=\n")

    def test_all_user_profiles_reach_firmware_delegation_from_fresh_clone(self) -> None:
        for ref in ("source/base/edk2/edk2-stable202208", "source/unofficial/edk2-stable202208", "source/unofficial/1.3/current"):
            git(self.repo, "branch", ref, self.source)
        policy = json.loads((ROOT / "config/policies.json").read_text())
        # This small fixture provides the 1.3.1 vendor tree. The real
        # default profile and the 1.3.2 replay render are tested separately.
        upstream = policy["firmware_profile_policy"]["profiles"]["upstream"]
        upstream.update(release="edk2-202208/radxa-1.3.1", replay_version="1.3.1")
        policy["unofficial_source_policy"] = {
            "default_line": "1.3",
            "lines": {"1.3": {
                "current_ref": "source/unofficial/1.3/current",
                "current_edk2_release": "202608",
                "current_radxa_release": "1.3.1",
                "current_cix_release": "1.2",
            }},
        }
        write_file(self.repo, "config/policies.json", json.dumps(policy))
        manifest = json.loads((self.repo / 'config/refs-unofficial.json').read_text())
        manifest['refs'].append({'ref': 'source/unofficial/1.3/current', 'radxa_release': '1.3.1',
                                 'type': 'unofficial-line-tip', 'object_id': self.source,
                                 'tree_id': tree_id(self.repo, self.source)})
        write_file(self.repo, 'config/refs-unofficial.json', json.dumps(manifest))
        shutil.copy2(ROOT / "Makefile", self.repo / "Makefile")
        shutil.copytree(ROOT / "scripts", self.repo / "scripts", dirs_exist_ok=True, ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "containers/replay-bookworm", self.repo / "containers/replay-bookworm")
        engine = fake_buildbox_engine(Path(self.temp.name) / "engine")
        commit_all(self.repo, "real profile orchestration")
        for profile in ("", *policy["firmware_profile_policy"]["profiles"]):
            with self.subTest(profile=profile or "default"):
                clone = Path(self.temp.name) / f"profile-{profile or 'default'}"
                run(["git", "clone", "--no-local", str(self.repo), str(clone)], cwd=self.repo)
                args = ["make", "FIRMWARE_BOARD=O6", "REPLAY_DOWNLOAD=0", f"EDK2_CIX_CONTAINER_RUNTIME={engine}"]
                if profile:
                    args.append(f"PROFILE={profile}")
                result = run(args, cwd=clone, check=False)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
                self.assertEqual(len(list((clone / "dist").rglob("BuildOptions"))), 1)

    def test_aligned_metadata_and_missing_metadata_files_render(self) -> None:
        target = PREFIX + "edk2-202605/radxa-1.3.1/unofficial"
        source_ref = "source/unofficial/1.3.1/edk2-stable202605"
        for missing in (False, True):
            with self.subTest(missing=missing):
                if missing:
                    git(self.repo, "rm", "VERSION", "debian/changelog")
                else:
                    write_file(self.repo, "VERSION", "1.3.1\n")
                source = commit_all(self.repo, "metadata fixture")
                git(self.repo, "update-ref", f"refs/heads/{source_ref}", source)
                clear_metadata_caches()
                rendered_tree = self.assert_render(self.repo, target)
                if not missing:
                    self.assertEqual(rendered_tree, tree_id(self.repo, source_ref))

    def test_current_line_manifest_uses_metadata_adjusted_tree(self) -> None:
        git(self.repo, "branch", "source/unofficial/1.3/current", self.source)
        write_file(self.repo, "config/policies.json", json.dumps({
            "unofficial_source_policy": {
                "default_line": "1.3",
                "lines": {"1.3": {
                    "current_ref": "source/unofficial/1.3/current",
                    "current_edk2_release": "202608",
                    "current_radxa_release": "1.3.1",
                    "current_cix_release": "1.2",
                }},
            },
        }))
        target = PREFIX + "edk2-202608/cix-1.2/radxa-1.3.1/unofficial"
        write_file(self.repo, "config/refs-source-target-cache.json", json.dumps({
            "refs": [{"ref": target, "tree_id": "0" * 40}],
        }))
        clear_metadata_caches()
        for suffix in ("", "-1.3.1"):
            with self.subTest(alias=suffix):
                _, entry = release_entry(self.repo, target + suffix, require=True)
                self.assertEqual(entry["source_ref"], "source/unofficial/1.3/current")
                self.assert_render(self.repo, target + suffix)
        explicit = "edk2-202608/radxa-1.3.1/unofficial-checkpoint"
        _, entry = release_entry(self.repo, explicit, require=True)
        self.assertEqual(entry["source_ref"], "source/unofficial/1.3.1/edk2-stable202608")
        self.assertNotIn("alias_of", entry)
        self.assert_render(self.repo, explicit)

    def test_aligned_crlf_version_matches_the_expected_tree(self) -> None:
        (self.repo / "VERSION").write_bytes(b"1.3.1\r\n")
        source = commit_all(self.repo, "aligned version with CRLF")
        source_ref = "source/unofficial/1.3.1/edk2-stable202605"
        git(self.repo, "update-ref", f"refs/heads/{source_ref}", source)
        clear_metadata_caches()
        self.assert_render(self.repo, PREFIX + "edk2-202605/radxa-1.3.1/unofficial")

    def test_manifest_integrity_check_still_rejects_an_incorrect_expected_tree(self) -> None:
        target = PREFIX + "edk2-202605/cix-1.2/radxa-1.3.1/unofficial"
        write_file(self.repo, "config/refs-source-target-cache.json", json.dumps({
            "refs": [{"ref": target, "tree_id": "0" * 40}],
        }))
        clear_metadata_caches()
        entry = synthesise_release_entry(self.repo, target)
        with self.assertRaisesRegex(ReconstructionError, "does not match manifest"):
            render_from_plan(self.repo, target, entry, verbose=False)

    def test_unexpected_firmware_changes_still_fail_the_tree_check(self) -> None:
        target = PREFIX + "edk2-202605/radxa-1.3.1/unofficial"
        entry = synthesise_release_entry(self.repo, target)

        def unexpected_change(repo, worktree, ref, release, verbose):
            apply_release_metadata(repo, worktree, ref, release, verbose)
            write_file(worktree, "src/payload", "unexpected firmware change\n")
            git(worktree, "add", "src/payload")

        with patch("build.render_release_branch.apply_release_metadata", side_effect=unexpected_change):
            with self.assertRaisesRegex(ReconstructionError, "does not match manifest"):
                render_from_plan(self.repo, target, entry, verbose=False)


class SupportedReleaseTreeTests(unittest.TestCase):
    def test_manifested_upstream_replay_renders_from_current_overlay_inputs(self) -> None:
        """A retained tree hash must also work when a fresh clone has no cache."""
        entries = release_entries(ROOT)
        upstream = {ref: entry for ref, entry in entries.items()
                    if ref.startswith("source/cache/release/upstream/") and entry.get("tree_id")}
        self.assertTrue(upstream)
        with tempfile.TemporaryDirectory(prefix="edk2-cix-upstream-tree.") as tmp:
            repo = Path(tmp)
            git(repo, "init", "-b", "test")
            objects = git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "objects").stdout.strip()
            write_file(repo, ".git/objects/info/alternates", objects + "\n")
            shutil.copytree(ROOT / "config", repo / "config")
            # Leave HEAD unborn. Stock replay must use only the declared source refs.
            self.assertNotEqual(git(repo, "rev-parse", "--verify", "HEAD", check=False).returncode, 0)
            rendered = {}
            for ref, entry in upstream.items():
                with self.subTest(target=ref):
                    plan = entry["render"]
                    key = json.dumps(plan, sort_keys=True)
                    if key not in rendered:
                        inputs = [plan["base"]["ref"]]
                        inputs.extend(step["overlay_paths"]["ref"] for step in plan["steps"] if "overlay_paths" in step)
                        for source in inputs:
                            git(repo, "update-ref", f"refs/heads/{source}", rev_parse(ROOT, source))
                        clear_metadata_caches()
                        rendered[key] = tree_id(repo, render_from_plan(repo, ref, entry, verbose=False))
                    self.assertEqual(rendered[key], entry["tree_id"])

    def test_all_supported_custom_expectations_match_git_index_rendering(self) -> None:
        """Check real manifests, including targets with no retained cache ref.

        Use an isolated Git index as an independent oracle for the tree hash;
        apply component trees and release metadata without firmware checkouts.
        """
        entries = release_entries(ROOT)
        custom = {branch: entry for branch, entry in entries.items() if entry.get("unofficial_delta")}
        self.assertTrue(custom)
        with tempfile.TemporaryDirectory(prefix="edk2-cix-matrix-trees.") as tmp:
            repo = Path(tmp)
            git(repo, "init", "-b", "test")
            objects = git(ROOT, "rev-parse", "--path-format=absolute", "--git-path", "objects").stdout.strip()
            write_file(repo, ".git/objects/info/alternates", objects + "\n")
            rendered = {}
            versions = {}
            loaded_tree = None
            for branch, entry in custom.items():
                with self.subTest(target=branch):
                    steps = entry["render"]["steps"]
                    self.assertEqual(list(steps[-1]), ["release_metadata"])
                    self.assertTrue(all(list(step) in (["component"], ["stmm_integration"]) for step in steps[:-1]))
                    components = tuple((step["component"]["path"], tree_id(ROOT, step["component"]["ref"]))
                                       for step in steps[:-1] if "component" in step)
                    feature = tuple(step["stmm_integration"]["ref"] for step in steps if "stmm_integration" in step)
                    metadata = steps[-1]["release_metadata"]
                    source_tree = tree_id(ROOT, entry["source_ref"])
                    metadata_tree = tree_id(ROOT, metadata["ref"])
                    release = metadata["release"]
                    key = (source_tree, metadata_tree, release, components, feature)
                    if key not in rendered:
                        if loaded_tree != (source_tree, components, feature):
                            git(repo, "read-tree", source_tree)
                            git(repo, "update-index", "--force-remove", ".gitmodules")
                            for path, component_tree in components:
                                old_paths = git(repo, "ls-files", "--", path).stdout.splitlines()
                                if old_paths:
                                    git(repo, "update-index", "--force-remove", "--", *old_paths)
                                git(repo, "read-tree", f"--prefix={path}/", component_tree)
                            if feature:
                                from stmm_integration import feature_files
                                for path, (mode, data) in feature_files(ROOT, entry["source_ref"]).items():
                                    oid = subprocess.run(
                                        ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                                        input=data, capture_output=True, check=True,
                                    ).stdout.decode().strip()
                                    git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{oid},{path}")
                            loaded_tree = (source_tree, components, feature)
                        if release not in versions:
                            versions[release] = subprocess.run(
                                ["git", "-C", str(repo), "hash-object", "-w", "--stdin"],
                                input=f"{release}\n", text=True, capture_output=True, check=True,
                            ).stdout.strip()
                        version_info = git(repo, "ls-files", "-s", "--", "VERSION").stdout
                        mode = version_info.split()[0] if version_info else "100644"
                        changelog = git(repo, "ls-tree", metadata_tree, "--", "debian/changelog").stdout
                        changelog_mode, _, changelog_oid = changelog.split("\t", 1)[0].split()
                        git(repo, "update-index", "--add", "--cacheinfo", f"{mode},{versions[release]},VERSION")
                        git(repo, "update-index", "--add", "--cacheinfo", f"{changelog_mode},{changelog_oid},debian/changelog")
                        rendered[key] = git(repo, "write-tree").stdout.strip()
                    self.assertEqual(entry.get("tree_id"), rendered[key])


if __name__ == "__main__":
    unittest.main()
