#!/usr/bin/env python3
"""Tests for shared source policy checks."""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

from reconstruction_common import ReconstructionError
from source_policy import enforce_no_lfs_pointers, enforce_source_tree_policy
from integration.integrate_source_release import fetch_to_ref
from tests.test_support import git, load_function_tests, require, write_file


def make_repo() -> Path:
    repo = Path(tempfile.mkdtemp(prefix="edk2-cix-source-policy-test."))
    git(repo, "init", "-b", "test")
    git(repo, "config", "user.name", "Source Policy Test")
    git(repo, "config", "user.email", "source-policy-test")
    write_file(repo, "src/component/file.c", "source\n")
    write_file(repo, "custom/overlay/component/file.c", "custom\n")
    git(repo, "add", ".")
    git(repo, "commit", "-m", "initial")
    return repo


def test_changed_overlay_file_is_allowed() -> None:
    repo = make_repo()
    try:
        enforce_source_tree_policy(repo, ref="HEAD")
    finally:
        shutil.rmtree(repo)


def test_remote_tracking_ref_is_resolved() -> None:
    repo = make_repo()
    try:
        commit = git(repo, "rev-parse", "HEAD").stdout.strip()
        git(repo, "update-ref", "refs/remotes/origin/source/unofficial/1.3/current", commit)
        enforce_source_tree_policy(repo, ref="source/unofficial/1.3/current")
    finally:
        shutil.rmtree(repo)


def test_identical_overlay_file_is_rejected_from_ref() -> None:
    repo = make_repo()
    try:
        write_file(repo, "custom/overlay/component/file.c", "source\n")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "make overlay identical")
        try:
            enforce_source_tree_policy(repo, ref="HEAD")
        except ReconstructionError as exc:
            require("byte-identical" in str(exc), str(exc))
        else:
            raise AssertionError("identical overlay file was accepted")
    finally:
        shutil.rmtree(repo)


def test_identical_overlay_file_is_rejected_from_index() -> None:
    repo = make_repo()
    try:
        write_file(repo, "custom/overlay/component/file.c", "source\n")
        git(repo, "add", "custom/overlay/component/file.c")
        try:
            enforce_source_tree_policy(repo, index=True)
        except ReconstructionError as exc:
            require("byte-identical" in str(exc), str(exc))
        else:
            raise AssertionError("identical staged overlay file was accepted")
    finally:
        shutil.rmtree(repo)


def test_matching_overlay_symlink_is_allowed() -> None:
    repo = make_repo()
    try:
        os.remove(repo / "custom/overlay/component/file.c")
        os.symlink("../../../src/component/file.c", repo / "custom/overlay/component/file.c")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "replace overlay with symlink")
        enforce_source_tree_policy(repo, ref="HEAD")
    finally:
        shutil.rmtree(repo)


def test_bad_overlay_symlink_target_is_rejected() -> None:
    repo = make_repo()
    try:
        os.remove(repo / "custom/overlay/component/file.c")
        os.symlink("../wrong/file.c", repo / "custom/overlay/component/file.c")
        git(repo, "add", ".")
        git(repo, "commit", "-m", "bad symlink")
        try:
            enforce_source_tree_policy(repo, ref="HEAD")
        except ReconstructionError as exc:
            require("expected 'src/component/file.c'" in str(exc), str(exc))
        else:
            raise AssertionError("bad symlink target was accepted")
    finally:
        shutil.rmtree(repo)


def test_import_checks_committed_lfs_bytes() -> None:
    repo = make_repo()
    try:
        header = "version https://git-lfs.github.com/spec/v1"
        write_file(repo, "docs.txt", f"Pointer file format example:\n{header}\n")
        git(repo, "add", "docs.txt")
        git(repo, "commit", "-m", "example only")
        enforce_no_lfs_pointers(repo, "HEAD", "docs")
        target = "source/base/example/release"
        fetch_to_ref(repo, ".", "HEAD", target, False, False)
        old = git(repo, "rev-parse", target).stdout
        path = "source/payload with spaces.bin"
        write_file(repo, path, f"{header}\noid sha256:{'a' * 64}\nsize 64\n")
        git(repo, "add", path)
        git(repo, "commit", "-m", "unresolved pointer")
        write_file(repo, path, "apparently hydrated working copy")
        try:
            fetch_to_ref(repo, ".", "HEAD", target, False, True)
        except ReconstructionError as exc:
            require("unresolved Git LFS pointer" in str(exc) and path in str(exc), str(exc))
        else:
            raise AssertionError("committed LFS pointer was accepted")
        require(git(repo, "rev-parse", target).stdout == old, "rejection moved the source ref")
    finally:
        shutil.rmtree(repo)


def test_incremental_audit_checks_literal_new_names_and_survives_rejection() -> None:
    repo = make_repo()
    try:
        label = "firmware/edk2-stable202608"
        enforce_no_lfs_pointers(repo, "HEAD", label)
        git(repo, "mv", "src/component/file.c", "renamed.c")
        git(repo, "commit", "-m", "rename clean source")
        enforce_no_lfs_pointers(repo, "HEAD", label)
        name = ":(exclude)payload[0].bin"
        write_file(repo, name, "version https://git-lfs.github.com/spec/v1\n")
        git(repo, "--literal-pathspecs", "add", "--", name)
        git(repo, "commit", "-m", "add unresolved payload under a literal name")
        for _ in range(2):
            try:
                enforce_no_lfs_pointers(repo, "HEAD", label)
            except ReconstructionError as exc:
                require(name in str(exc), str(exc))
            else:
                raise AssertionError("incremental scan missed a committed pointer")
    finally:
        shutil.rmtree(repo)


def test_fetched_lfs_pointer_never_reaches_source_ref() -> None:
    origin = make_repo()
    repo = make_repo()
    try:
        git(origin, "branch", "upstream")
        target = "source/base/example/release"
        fetch_to_ref(repo, str(origin), "refs/heads/upstream", target, False, False)
        old = git(repo, "rev-parse", target).stdout

        write_file(origin, "payload.bin", "version https://git-lfs.github.com/spec/v1\n"
                   f"oid sha256:{'b' * 64}\nsize 64\n")
        git(origin, "add", "payload.bin")
        git(origin, "commit", "-m", "unresolved vendor payload")
        git(origin, "branch", "-f", "upstream", "HEAD")
        try:
            fetch_to_ref(repo, str(origin), "refs/heads/upstream", target, False, True)
        except ReconstructionError as exc:
            require("unresolved Git LFS pointer" in str(exc), str(exc))
        else:
            raise AssertionError("fetched LFS pointer was accepted")
        require(git(repo, "rev-parse", target).stdout == old, "rejection moved the source ref")
        require(not git(repo, "for-each-ref", "refs/edk2-cix/integration").stdout,
                "temporary integration refs were retained")
    finally:
        shutil.rmtree(repo)
        shutil.rmtree(origin)


def main() -> None:
    test_changed_overlay_file_is_allowed()
    test_remote_tracking_ref_is_resolved()
    test_identical_overlay_file_is_rejected_from_ref()
    test_identical_overlay_file_is_rejected_from_index()
    test_matching_overlay_symlink_is_allowed()
    test_bad_overlay_symlink_target_is_rejected()
    test_import_checks_committed_lfs_bytes()
    test_incremental_audit_checks_literal_new_names_and_survives_rejection()
    test_fetched_lfs_pointer_never_reaches_source_ref()
    print("source_policy tests passed")


def load_tests(loader, tests, pattern):
    return load_function_tests(globals())


if __name__ == "__main__":
    main()
