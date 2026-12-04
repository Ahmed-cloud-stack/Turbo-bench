#!/usr/bin/env python3
"""Deterministic standalone Harbor verifier rendered from templates/harbor_skeleton."""

from __future__ import annotations

import difflib
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Tuple

if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(0)


def _resolve_paths() -> Tuple[Path, Path, Path]:
    tests_dir = Path("/tests") if Path("/tests/expected_answers.json").is_file() else Path(__file__).resolve().parent
    app_dir = Path("/app") if Path("/app/deployed_program.py").is_file() else Path.cwd()
    program_path = app_dir / "deployed_program.py"
    original_path = tests_dir / "original.py.txt"
    expected_path = tests_dir / "expected_answers.json"
    return program_path, original_path, expected_path


def _count_changed_lines(a_text: str, b_text: str) -> int:
    diff = difflib.unified_diff(a_text.splitlines(), b_text.splitlines(), lineterm="", n=0)
    return sum(
        1
        for line in diff
        if not line.startswith(("---", "+++", "@@")) and line.startswith(("+", "-"))
    )


def _canonical_digest(obj: Any) -> str:
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _family_for_group(group_name: str, expect_error: bool) -> str:
    if expect_error:
        return "semantic"
    if "branching" in group_name:
        return "rollback"
    if "performance" in group_name:
        return "performance"
    if "large" in group_name:
        return "memory"
    return "semantic"


def main() -> int:
    program_path, original_path, expected_path = _resolve_paths()
    if not program_path.is_file():
        print("CHECKS_PASSED=0")
        print("CHECKS_FAILED=1")
        print("PATCH_LINES=0")
        print("FAILED_FAMILIES=environment")
        return 1

    try:
        prog_src = program_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        prog_src = ""

    patch_lines = 0
    if original_path.is_file():
        orig_src = original_path.read_text(encoding="utf-8", errors="replace")
        patch_lines = _count_changed_lines(orig_src, prog_src)

    if patch_lines >= 100:
        print("CHECKS_PASSED=0")
        print("CHECKS_FAILED=1")
        print(f"PATCH_LINES={patch_lines}")
        print("FAILED_FAMILIES=patch_budget")
        return 1

    if not expected_path.is_file():
        print("CHECKS_PASSED=0")
        print("CHECKS_FAILED=1")
        print(f"PATCH_LINES={patch_lines}")
        print("FAILED_FAMILIES=environment")
        return 1

    bundle: Dict[str, List[Dict[str, Any]]] = json.loads(expected_path.read_text(encoding="utf-8"))
    checks_passed = 0
    checks_failed = 0
    failed_families: List[str] = []

    def _record_fail(fam: str, detail: str) -> None:
        nonlocal checks_failed
        checks_failed += 1
        if fam not in failed_families:
            failed_families.append(fam)
        sys.stderr.write(f"[FAIL:{fam}] {detail}\n")

    with tempfile.TemporaryDirectory(prefix="verify_cases_") as tmp_dir:
        tmp_root = Path(tmp_dir)
        case_idx = 0
        for group_name, entries in bundle.items():
            if not isinstance(entries, list):
                continue
            for entry in entries:
                case_idx += 1
                cname = str(entry.get("name") or f"{group_name}_{case_idx}")
                expect_error = bool(entry.get("expect_error", False))
                max_seconds = float(entry.get("max_seconds") or 10.0)
                fam = _family_for_group(group_name, expect_error)

                case_file = tmp_root / f"case_{case_idx}.json"
                case_file.write_text(json.dumps(entry.get("input", {}), sort_keys=True), encoding="utf-8")

                t0 = time.monotonic()
                try:
                    proc = subprocess.run(
                        [sys.executable, "-B", str(program_path), str(case_file)],
                        cwd=str(program_path.parent),
                        capture_output=True,
                        text=True,
                        timeout=max_seconds,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    _record_fail("performance", f"{cname}: exceeded {max_seconds:.1f}s")
                    continue
                elapsed = time.monotonic() - t0
                if elapsed > max_seconds:
                    _record_fail("performance", f"{cname}: runtime {elapsed:.2f}s > {max_seconds:.1f}s")
                    continue

                if expect_error:
                    if proc.returncode != 0:
                        checks_passed += 1
                    else:
                        _record_fail("semantic", f"{cname}: expected non-zero exit on invalid input")
                    continue

                if proc.returncode != 0:
                    _record_fail(fam, f"{cname}: exited {proc.returncode}: {(proc.stderr or proc.stdout).strip()[:180]}")
                    continue

                try:
                    actual_obj = json.loads(proc.stdout)
                except Exception as exc:
                    _record_fail("serialization", f"{cname}: stdout invalid JSON ({exc})")
                    continue

                exp_sha = str(entry.get("sha256") or "")
                actual_sha = _canonical_digest(actual_obj)
                if exp_sha and actual_sha == exp_sha:
                    checks_passed += 1
                elif "expected_output" in entry and actual_obj == entry["expected_output"]:
                    checks_passed += 1
                else:
                    _record_fail(fam, f"{cname}: canonical output mismatch")

    fam_str = ",".join(failed_families) if failed_families else "none"
    print(f"CHECKS_PASSED={checks_passed}")
    print(f"CHECKS_FAILED={checks_failed}")
    print(f"PATCH_LINES={patch_lines}")
    print(f"FAILED_FAMILIES={fam_str}")
    return 0 if (checks_failed == 0 and checks_passed > 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
