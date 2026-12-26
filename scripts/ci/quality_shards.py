"""Partition normal unittest discovery and verify the hosted matrix receipts."""

import hashlib
import json
import os
from pathlib import Path
import sys
import time
import unittest

CHECKOUTS = ("full", "minimised")
UNITS = ("unit1", "unit2", "unit3", "unit4")
GROUPS = ("checks", "inputs", *UNITS)


def shard_for(module):
    # The full supported-tree render alone costs about 4.5 minutes. Keep
    # module and class fixtures together, including new/discovered tests.
    if module == "tests.test_render_compatibility":
        return "unit3"
    if module <= "tests.test_firmware_build_recipe":
        return "unit1"
    if module < "tests.test_render_compatibility":
        return "unit2"
    return "unit4"


def leaves(suite):
    for case in suite:
        if isinstance(case, unittest.TestSuite):
            yield from leaves(case)
        else:
            yield case


def partition(suite):
    groups = {group: [] for group in UNITS}
    seen = set()
    for case in leaves(suite):
        # FunctionTestCase.id() is just the function name (often "main").
        module = case._testFunc.__module__ if isinstance(case, unittest.FunctionTestCase) else type(case).__module__
        key = module, case.id()
        if key in seen:
            raise ValueError(f"duplicate discovered test: {key}")
        seen.add(key)
        groups[shard_for(module)].append(case)
    if not all(groups.values()):
        raise ValueError("empty unit test partition")
    digest = hashlib.sha256(json.dumps(sorted((shard_for(m), m, name) for m, name in seen)).encode()).hexdigest()
    return groups, digest


def run_units(group):
    loader = unittest.TestLoader()
    tests = loader.discover("scripts", pattern="test_*.py")
    if loader.errors:
        raise RuntimeError("\n".join(loader.errors))
    groups, digest = partition(tests)
    total = tests.countTestCases()
    cases = groups[group]
    count = len(cases)
    start = time.monotonic()
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(cases))
    print(f"[quality] {group}: {result.testsRun}/{total} tests in {time.monotonic() - start:.1f}s")
    if not result.wasSuccessful() or result.testsRun != count:
        raise RuntimeError(f"incomplete or failed unit shard {group}")
    return f"{digest}:{total}:{count}"


def verify(rows):
    expected = {f"{checkout}_{group}" for checkout in CHECKOUTS for group in GROUPS}
    if set(rows) != expected:
        raise ValueError(f"missing or unexpected jobs: {sorted(set(rows) ^ expected)}")
    catalogues = set()
    sizes = {}
    for checkout in CHECKOUTS:
        count = 0
        for group in GROUPS:
            key = f"{checkout}_{group}"
            label, payload = rows[key].split("=", 1)
            if label != key:
                raise ValueError(f"misdirected result for {key}")
            if group in UNITS:
                digest, total, ran = payload.split(":")
                if len(bytes.fromhex(digest)) != 32 or int(ran) <= 0:
                    raise ValueError(f"invalid discovery receipt for {key}")
                catalogues.add((digest, int(total)))
                if sizes.setdefault(group, int(ran)) != int(ran):
                    raise ValueError(f"inconsistent shard size for {key}")
                count += int(ran)
            elif payload != "passed":
                raise ValueError(f"missing result for {key}")
        if len(catalogues) != 1 or count != int(total):
            raise ValueError(f"inconsistent test coverage for {checkout}")
        print(f"[quality] {checkout}: all {count} tests accounted for, catalogue {digest}")


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "verify":
        verify(json.loads(os.environ["QUALITY_RESULTS"]))
    elif sys.argv[1:] == ["verify-local"]:
        verify({p.name: f"{p.name}={p.read_text()}" for p in Path(".cache/edk2-cix/quality").iterdir()})
    else:
        group, path = sys.argv[1:]
        Path(path).write_text(run_units(group))
