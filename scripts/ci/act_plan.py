"""Give act serial matrices in a disposable, bound workspace only."""

from pathlib import Path
import re
import sys


PLAN = ".cache/edk2-cix/act-plan"


def render(text):
    # act runs a second executor for each matrix, independent of the
    # --concurrent-jobs executor. Also redirect nested workflow calls.
    if re.search(r"(?m)^\s*max-parallel:", text):
        raise ValueError("review hosted matrix policy before adapting it to act")
    text, count = re.subn(r"(?m)^    strategy: *$", "    strategy:\n      max-parallel: 1", text)
    if count != len(re.findall(r"(?m)^\s*strategy:", text)):
        raise ValueError("unexpected workflow strategy layout")
    text = text.replace("uses: ./.github/workflows/", f"uses: ./{PLAN}/")
    # act does not combine matrix outputs. Use the very same receipts
    # from this run's fresh, shared --bind checkout instead.
    return text.replace("python3 scripts/ci/quality_shards.py verify\n",
                        "python3 scripts/ci/quality_shards.py verify-local\n")


def prepare(root, workflow):
    source = root / ".github/workflows"
    if Path(workflow).parent != Path(".github/workflows") or not (root / workflow).is_file():
        raise ValueError("select a workflow in .github/workflows")
    destination = root / PLAN
    destination.mkdir(parents=True)
    for path in source.glob("*.y*ml"):
        (destination / path.name).write_text(render(path.read_text()))
    return f"{PLAN}/{Path(workflow).name}"


if __name__ == "__main__":
    print(prepare(Path(sys.argv[1]), sys.argv[2]))
