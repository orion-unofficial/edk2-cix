#!/usr/bin/env python3

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from integration.promote_unofficial_release import checkpoint_record, main as promote
from reconstruction_common import ReconstructionError, clear_metadata_caches
from integration.source_porting import preserve_conflict_worktree, require_source_port_handoff, resume_source_delta_tree
from tests.test_support import commit_all, git, load_json, write_file


class PromoteUnofficialReleaseTests(unittest.TestCase):
    def fixture(self, radxa="1.3.3"):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.addCleanup(clear_metadata_caches)
        repo = Path(temporary.name)
        git(repo, "init", "-q", "-b", "build")
        git(repo, "config", "user.name", "Promotion Test")
        git(repo, "config", "user.email", "promotion-test")
        write_file(repo, "VERSION", radxa + "\n")
        old = commit_all(repo, "old firmware")
        write_file(repo, "firmware.txt", "new firmware\n")
        candidate = commit_all(repo, "new firmware candidate")
        old_base, new_base = "edk2-stable202608", "edk2-stable202611"
        current = "source/unofficial/1.3/current"
        old_port, new_port = (f"source/port/radxa/{radxa}/{base}" for base in (old_base, new_base))
        old_checkpoint = f"source/unofficial/{radxa}/{old_base}"
        target = f"source/unofficial/{radxa}/{new_base}"
        tree = git(repo, "rev-parse", f"{old}^{{tree}}").stdout.strip()

        write_file(repo, "config/policies.json", json.dumps({
            "unofficial_source_policy": {
                "default_line": "1.3",
                "lines": {"1.3": {
                    "current_edk2_release": "202608",
                    "current_radxa_release": "1.3.3",
                    "current_ref": current,
                }},
            },
        }))
        ports = [{"ref": ref, "object_id": old, "tree_id": tree, "immutable": True}
                 for ref in (old_port, new_port)]
        write_file(repo, "config/refs-radxa.json", json.dumps({"refs": ports}))
        write_file(repo, "config/refs-unofficial.json", json.dumps({"refs": [{
            "ref": old_checkpoint, "object_id": old, "tree_id": tree,
            "radxa_source_ref": old_port, "immutable": True, "type": "unofficial-release-checkpoint",
        }]}))
        for ref in (old_port, new_port, old_checkpoint, current):
            git(repo, "branch", ref, old)
        argv = ["--radxa-release", radxa, "--edk2-base", new_base]
        create = [*argv, "--from-edk2-base", old_base, "--update-current", "0", "--update-policy", "0"]
        select = [*argv, "--promote-existing", "1", "--update-current", "1", "--update-policy", "1"]
        return repo, candidate, old, current, target, create, select

    def test_historical_checkpoint_dry_run_write_and_idempotent_rerun(self):
        repo, candidate, old, current, target, create, _ = self.fixture("1.2.4")
        policy = (repo / "config/policies.json").read_bytes()
        unofficial = repo / "config/refs-unofficial.json"
        manifest = unofficial.read_bytes()
        with (patch("integration.promote_unofficial_release.repo_root", return_value=repo),
              patch("integration.promote_unofficial_release.port_unofficial", return_value=candidate) as port):
            promote(create)
            self.assertEqual(unofficial.read_bytes(), manifest)
            self.assertNotIn(target, git(repo, "for-each-ref", "--format=%(refname:short)").stdout)
            promote([*create, "--write", "1"])
            recorded = unofficial.read_bytes()
            promote([*create, "--write", "1"])
            self.assertEqual(port.call_count, 2)
            self.assertEqual(unofficial.read_bytes(), recorded)
            with self.assertRaisesRegex(ReconstructionError, "incompatible previous_unofficial_object_id"):
                promote([*create, "--from-ref", candidate, "--write", "1"])
        self.assertEqual(git(repo, "rev-parse", current).stdout.strip(), old)
        self.assertEqual(git(repo, "rev-parse", target).stdout.strip(), candidate)
        self.assertEqual((repo / "config/policies.json").read_bytes(), policy)
        self.assertNotIn("source/unofficial/1.2/current", git(repo, "for-each-ref").stdout)

    def test_promotion_preserves_checkpoint_and_guards_current_changes(self):
        repo, candidate, old, current, target, create, select = self.fixture()
        with (patch("integration.promote_unofficial_release.repo_root", return_value=repo),
              patch("integration.promote_unofficial_release.port_unofficial", return_value=candidate) as port):
            promote([*create, "--write", "1"])
            write_file(repo, "additional.txt", "unported change\n")
            git(repo, "add", "additional.txt")
            git(repo, "commit", "-qm", "advance current")
            changed = git(repo, "rev-parse", "HEAD").stdout.strip()
            git(repo, "update-ref", f"refs/heads/{current}", changed)
            clear_metadata_caches()
            with self.assertRaisesRegex(ReconstructionError, "is not included"):
                promote([*select, "--write", "1"])
            self.assertEqual(git(repo, "rev-parse", current).stdout.strip(), changed)
            git(repo, "update-ref", f"refs/heads/{current}", old)
            clear_metadata_caches()
            promote(select)
            self.assertEqual(git(repo, "rev-parse", current).stdout.strip(), old)
            promote([*select, "--write", "1"])
            promote([*select, "--write", "1"])
            port.assert_called_once()
        self.assertEqual(git(repo, "rev-parse", current).stdout.strip(), candidate)
        self.assertEqual(git(repo, "rev-parse", target).stdout.strip(), candidate)
        policy = load_json(repo / "config/policies.json")
        self.assertEqual(policy["unofficial_source_policy"]["lines"]["1.3"]["current_edk2_release"], "202611")

    def test_same_tuple_correction_preserves_ancestry_without_archiving_a_former_line(self):
        repo, candidate, old, current, target, create, select = self.fixture()
        with (patch("integration.promote_unofficial_release.repo_root", return_value=repo),
              patch("integration.promote_unofficial_release.port_unofficial", return_value=candidate)):
            promote([*create, "--write", "1"])
            policy = load_json(repo / "config/policies.json")
            policy["unofficial_source_policy"]["lines"]["1.3"]["current_edk2_release"] = "202611"
            write_file(repo, "config/policies.json", json.dumps(policy))
            clear_metadata_caches()
            promote([*select, "--write", "1"])
        self.assertEqual(git(repo, "rev-parse", current).stdout.strip(), candidate)
        self.assertEqual(git(repo, "rev-parse", target).stdout.strip(), candidate)
        self.assertFalse(git(repo, "for-each-ref", "refs/heads/source/unofficial/history").stdout)
        self.assertEqual(git(repo, "merge-base", old, candidate).stdout.strip(), old)

    def test_handoff_binds_release_and_input_objects(self):
        repo, candidate, old, _, _, _, _ = self.fixture()
        label = "unofficial-1.3-1.3.3-edk2-stable202611"
        tree = git(repo, "rev-parse", f"{candidate}^{{tree}}").stdout.strip()
        worktree = preserve_conflict_worktree(
            repo, tree=tree, label=label, merge_output="", source_ref=old,
            new_base_ref=candidate, resume_variable="RESOLVED_REF", conflict_stage="overlay", verbose=False,
        )
        write_file(worktree, "firmware.txt", "resolved firmware\n")
        resolution = commit_all(worktree, "resolve")
        self.assertEqual(require_source_port_handoff(repo, resolution, label=label, source_ref=old,
                                                     new_base_ref=candidate), "overlay")
        with self.assertRaisesRegex(ReconstructionError, "not a conflict resolution for"):
            require_source_port_handoff(repo, resolution, label=label.replace("1.3.3", "1.3.2"),
                                        source_ref=old, new_base_ref=candidate)
        with self.assertRaisesRegex(ReconstructionError, "selected inputs"):
            require_source_port_handoff(repo, resolution, label=label, source_ref=candidate,
                                        new_base_ref=candidate)

    def test_source_conflict_resume_completes_overlay_rebase(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-q", "-b", "build")
            git(repo, "config", "user.name", "Promotion Test")
            git(repo, "config", "user.email", "promotion-test")
            write_file(repo, "README.md", "build\n")
            commit_all(repo, "build")

            git(repo, "switch", "-q", "-c", "old-source")
            write_file(repo, "src/component/file.c", "old\n")
            write_file(repo, "custom/overlay/component/file.c", "old\n")
            old_source = commit_all(repo, "old unofficial source")

            git(repo, "switch", "-q", "build")
            git(repo, "switch", "-q", "-c", "new-base")
            write_file(repo, "src/component/file.c", "new\n")
            new_base = commit_all(repo, "new port")

            git(repo, "switch", "-q", "-c", "resolved")
            write_file(repo, "custom/overlay/component/file.c", "old\n")
            resolved = commit_all(repo, "resolve source conflict")
            git(repo, "switch", "-q", "build")

            tree = resume_source_delta_tree(
                repo,
                resolved=resolved,
                stage="source",
                source_ref=old_source,
                new_base_ref=new_base,
                label="promotion-resume",
                resume_variable="RESOLVED_REF",
                verbose=False,
            )
            mode = git(
                repo,
                "ls-tree",
                tree,
                "custom/overlay/component/file.c",
            ).stdout.split()[0]
            self.assertEqual(mode, "120000")

    def test_checkpoint_correction_preserves_only_immutable_predecessor(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            git(repo, "init", "-q")
            git(repo, "config", "user.name", "Checkpoint Test")
            git(repo, "config", "user.email", "checkpoint-test")
            write_file(repo, "firmware.txt", "old\n")
            commit_all(repo, "old")
            write_file(repo, "firmware.txt", "corrected\n")
            corrected = commit_all(repo, "corrected")

            target = "source/unofficial/1.3.1/edk2-stable202608"
            manifest = repo / "config" / "refs-unofficial.json"
            manifest.parent.mkdir()
            manifest.write_text(
                json.dumps(
                    {
                        "refs": [
                            {
                                "ref": target,
                                "previous_unofficial_ref": "source/unofficial/1.3.1/edk2-stable202605",
                            }
                        ]
                    }
                )
                + "\n",
                encoding="utf-8",
            )

            with patch(
                "integration.promote_unofficial_release.radxa_source_ref",
                return_value="source/port/radxa/1.3.1/edk2-stable202608",
            ):
                checkpoint_record(
                    repo,
                    ref=target,
                    source_oid=corrected,
                    line="1.3",
                    radxa_release="1.3.1",
                    edk2_base="edk2-stable202608",
                    previous_ref="source/unofficial/1.3/current",
                )

            record = load_json(manifest)["refs"][0]
            self.assertEqual(
                record["previous_unofficial_ref"],
                "source/unofficial/1.3.1/edk2-stable202605",
            )
            self.assertEqual(record["object_id"], corrected)

            record["previous_unofficial_ref"] = "source/unofficial/1.3/current"
            manifest.write_text(
                json.dumps({"refs": [record]}) + "\n",
                encoding="utf-8",
            )
            with patch(
                "integration.promote_unofficial_release.radxa_source_ref",
                return_value="source/port/radxa/1.3.1/edk2-stable202608",
            ):
                checkpoint_record(
                    repo,
                    ref=target,
                    source_oid=corrected,
                    line="1.3",
                    radxa_release="1.3.1",
                    edk2_base="edk2-stable202608",
                    previous_ref="source/unofficial/1.3.1/edk2-stable202605",
                )

            record = load_json(manifest)["refs"][0]
            self.assertEqual(
                record["previous_unofficial_ref"],
                "source/unofficial/1.3.1/edk2-stable202605",
            )


if __name__ == "__main__":
    unittest.main()
