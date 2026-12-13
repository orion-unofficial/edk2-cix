#!/usr/bin/env python3
"""Release expansion accepts reviewed commits and preserves unresolved conflicts."""
from contextlib import ExitStack
from pathlib import Path
import unittest
from unittest.mock import patch

from integration import release_expansion_source as source
from reconstruction_common import ReconstructionError


class ResolutionTests(unittest.TestCase):
    repo = Path("/unused-private-batch")
    candidate = "a" * 40
    source_ref = "source/unofficial/1.3.1/edk2-stable202302"
    port_ref = "source/port/radxa/1.3.1/edk2-stable202305"

    def prepare(self, resolutions):
        source.prepare(self.repo, "202305", "1.3.1", self.repo / "registration.json", resolutions)

    def test_unsupported_keys_rejected_before_registration(self):
        for key in ("port_source_journal", "unofficial_overlay_journal", "misspelled_ref"):
            with self.subTest(key=key), patch.object(source, "finish_registration") as finish:
                with self.assertRaisesRegex(ReconstructionError, key):
                    self.prepare({key: "review.json", "port_ref": self.candidate})
                finish.assert_not_called()

    def set_up_inputs(self, *, missing_port=False):
        def radxa_ref(_, radxa, base):
            if missing_port and radxa == "1.3.1":
                raise ReconstructionError("vendor port missing")
            return f"source/port/radxa/{radxa}/{base}"

        records = [{"type": "vendor-source", "vendor": "radxa", "radxa_release": "1.2.4"}]
        patches = {
            "finish_registration": {}, "check_immutable_refs": {},
            "ref_exists": {"return_value": False},
            "load_ref_records": {"return_value": records},
            "valid_source": {"side_effect": lambda _, e, r: "nearest-1.2.4" if r == "1.2.4" else None},
            "radxa_source_ref": {"side_effect": radxa_ref},
            "rev_parse": {"side_effect": lambda _, ref: ref},
            "enforce_source_tree_policy": {},
            "unofficial_seed": {"return_value": ("202302", "1.3.1", self.source_ref)},
            "register_new": {"side_effect": RuntimeError("stop after registration")},
            "resume_source_delta_tree": {"side_effect": RuntimeError("stop at reviewed resume")},
            "apply_source_delta_to_base": {"side_effect": ReconstructionError("source conflict")},
        }
        stack = ExitStack()
        self.addCleanup(stack.close)
        return {name: stack.enter_context(patch.object(source, name, **kwargs))
                for name, kwargs in patches.items()}

    def test_manual_port_keeps_actual_provenance(self):
        mocks = self.set_up_inputs(missing_port=True)
        with self.assertRaisesRegex(RuntimeError, "stop after registration"):
            self.prepare({"port_ref": self.candidate})
        args = mocks["register_new"].call_args.args
        self.assertEqual(args[3], self.candidate)
        self.assertEqual(args[4]["ported_from"], "source/port/radxa/1.2.4/edk2-stable202305")
        self.assertNotIn("vendor_delta_from", args[4])

    def test_explicit_overlay_commit_resumes_matching_stage(self):
        mocks = self.set_up_inputs()
        with self.assertRaisesRegex(RuntimeError, "stop at reviewed resume"):
            self.prepare({"unofficial_ref": self.candidate, "unofficial_stage": "overlay"})
        kwargs = mocks["resume_source_delta_tree"].call_args.kwargs
        self.assertEqual(kwargs["stage"], "overlay")
        self.assertEqual(kwargs["resolved"], self.candidate)
        self.assertEqual(kwargs["source_ref"], self.source_ref)
        self.assertEqual(kwargs["new_base_ref"], self.port_ref)
        mocks["apply_source_delta_to_base"].assert_not_called()

    def test_unresolved_conflict_stops_before_registration(self):
        mocks = self.set_up_inputs()
        with self.assertRaisesRegex(ReconstructionError, "source conflict"):
            self.prepare({})
        mocks["resume_source_delta_tree"].assert_not_called()
        mocks["register_new"].assert_not_called()


if __name__ == "__main__":
    unittest.main()
