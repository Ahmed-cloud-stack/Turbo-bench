"""Verifier for the OCI image graph reconciler at /app/reconcile.py."""

import difflib
import json
import os
import resource
import subprocess
import tempfile
from pathlib import Path

import pytest

from cases import chain_case, chain_expected, small_cases, wide_case, wide_expected

HERE = Path(__file__).resolve().parent
APP = Path("/app")
TOOL = APP / "reconcile.py"
ORIGINAL = HERE / "original_reconcile.py.txt"
LINE_BUDGET = 520
TOOL_TIMEOUT = 20
MEMORY_LIMIT = 512 * 1024 * 1024


def _limit_memory():
    resource.setrlimit(resource.RLIMIT_AS, (MEMORY_LIMIT, MEMORY_LIMIT))


def _run(doc):
    with tempfile.TemporaryDirectory() as td:
        work = Path(td)
        ip = work / "i.json"
        op = work / "o.json"
        ip.write_text(json.dumps(doc, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.chmod(work, 0o777)
        os.chmod(ip, 0o644)
        try:
            p = subprocess.run(
                ["python3", "-I", "-S", str(TOOL), str(ip), str(op)],
                cwd=str(work),
                user=65534,
                group=65534,
                preexec_fn=_limit_memory,
                env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(work), "LANG": "C.UTF-8"},
                capture_output=True,
                text=True,
                timeout=TOOL_TIMEOUT,
            )
        except subprocess.TimeoutExpired as exc:
            raise AssertionError(f"timed out after {TOOL_TIMEOUT}s") from exc
        if p.returncode != 0:
            raise AssertionError(f"exit {p.returncode}: {(p.stderr or '')[-300:]}")
        if not op.exists():
            raise AssertionError("output was not written")
        return json.loads(op.read_text(encoding="utf-8"))


def test_patch_budget():
    """Repaired reconcile.py stays within the 520-line change budget."""
    original = ORIGINAL.read_text(encoding="utf-8")
    candidate = TOOL.read_text(encoding="utf-8")
    diff = difflib.unified_diff(original.splitlines(), candidate.splitlines(), n=0)
    changed = sum(
        1
        for line in diff
        if (line.startswith("+") and not line.startswith("+++"))
        or (line.startswith("-") and not line.startswith("---"))
    )
    assert changed <= LINE_BUDGET, f"{changed} changed lines, budget {LINE_BUDGET}"


def test_saved_sample():
    """Agent wrote /app/output/sample.json matching the public sample."""
    sample = json.loads((APP / "sample.json").read_text(encoding="utf-8"))
    expected = small_cases(sample)[0][2]
    saved = APP / "output" / "sample.json"
    assert saved.is_file(), "missing /app/output/sample.json"
    got = json.loads(saved.read_text(encoding="utf-8"))
    assert got == expected, "saved sample output differs"


@pytest.mark.parametrize("name", ["sample", "siblings", "opaque-overlap"])
def test_small_case(name):
    """Held-out small graphs match the authenticated snapshot answers."""
    sample = json.loads((APP / "sample.json").read_text(encoding="utf-8"))
    cases = {n: (doc, exp) for n, doc, exp in small_cases(sample)}
    doc, expected = cases[name]
    os.chmod(HERE, 0o700)
    assert _run(doc) == expected


def test_wide_siblings_24000():
    """Wide sibling history returns the expected authenticated roots."""
    doc = wide_case()
    expected = wide_expected()
    os.chmod(HERE, 0o700)
    assert _run(doc) == expected


def test_chain_35000():
    """Deep parent chain returns the expected authenticated roots."""
    doc = chain_case()
    expected = chain_expected()
    os.chmod(HERE, 0o700)
    assert _run(doc) == expected
