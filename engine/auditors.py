"""Hardness auditors, verifier fixture matrix, mutation evaluation, and hard QUALIFY gate."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from engine import memory_db

COMMENT_LEAK_RE = re.compile(r"#.*\b(?:BUG|FIXME|TODO|HACK|XXX|DEFECT|INJECTED)\b.*", re.IGNORECASE)
TRICK_HARDNESS_RE = re.compile(r"\b(trailing\s+space|whitespace\s+exact|magic\s+string|secret\s+token)\b", re.IGNORECASE)


def count_changed_lines(a: str, b: str) -> int:
    diff = difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0)
    return sum(
        1
        for line in diff
        if not line.startswith(("---", "+++", "@@")) and line.startswith(("+", "-"))
    )


def validate_harbor_package_layout(package_dir: Path) -> Tuple[bool, List[str]]:
    required_files = [
        "instruction.md",
        "task.toml",
        "environment/Dockerfile",
        "environment/deployed_program.py",
        "solution/reference.py",
        "solution/solve.sh",
        "tests/cases.py",
        "tests/verify.py",
        "tests/test.sh",
        "README.md",
    ]
    errors: List[str] = []
    for rel in required_files:
        if not (package_dir / rel).is_file():
            errors.append(f"Missing required Harbor file: {rel}")
    samples_dir = package_dir / "environment" / "samples"
    if not samples_dir.is_dir():
        errors.append("Missing required directory: environment/samples/")

    task_toml = package_dir / "task.toml"
    if task_toml.is_file():
        toml_txt = task_toml.read_text(encoding="utf-8", errors="replace")
        if "allow_internet = false" not in toml_txt:
            errors.append("task.toml missing `allow_internet = false`")

    dockerfile = package_dir / "environment" / "Dockerfile"
    if dockerfile.is_file():
        df_txt = dockerfile.read_text(encoding="utf-8", errors="replace")
        if "command -v tmux && tmux -V" not in df_txt:
            errors.append("environment/Dockerfile missing tmux verification")
        if "allow_internet" in df_txt.lower():
            errors.append("allow_internet must live only in task.toml")

    verify_py = package_dir / "tests" / "verify.py"
    if verify_py.is_file():
        v_txt = verify_py.read_text(encoding="utf-8", errors="replace")
        if "import reference" in v_txt or "from reference" in v_txt:
            errors.append("tests/verify.py must never import reference.py")

    if os.name != "nt":
        for exe_rel in ("solution/solve.sh", "tests/test.sh"):
            ep = package_dir / exe_rel
            if ep.is_file() and not os.access(ep, os.X_OK):
                errors.append(f"Script not executable: {exe_rel}")

    return len(errors) == 0, errors


def audit_difficulty_clusters(
    *,
    clusters: List[str],
    instruction_md: str,
    reference_py: str,
    deployed_program_py: str,
    min_clusters: int = 3,
) -> Dict[str, Any]:
    cleaned = [c.strip() for c in clusters if isinstance(c, str) and len(c.strip()) >= 6]
    unique = list(dict.fromkeys(cleaned))
    diff_lines = count_changed_lines(deployed_program_py, reference_py)
    errors: List[str] = []
    if len(unique) < min_clusters:
        errors.append(f"Only {len(unique)} validated difficulty clusters (minimum {min_clusters} required)")
    if diff_lines < 12:
        errors.append(f"Starter diff too small ({diff_lines} lines < 12) — lacks multi-axis difficulty")
    if diff_lines >= 100:
        errors.append(f"Starter diff exceeds patch budget ({diff_lines} >= 100)")
    if COMMENT_LEAK_RE.search(deployed_program_py):
        errors.append("Starter deployed_program.py contains spoiler BUG/TODO/DEFECT comments")
    if len(instruction_md.strip()) < 300:
        errors.append("instruction.md too short for rigorous specification")
    return {
        "passed": len(errors) == 0,
        "validated_clusters": unique,
        "cluster_count": len(unique),
        "diff_lines": diff_lines,
        "errors": errors,
    }


def audit_instruction_and_difficulty(
    *,
    instruction_md: str,
    cases_py: str,
    verify_py: str,
    reference_py: str,
    deployed_program_py: str,
    clusters: List[str],
    model_name: str = "",
) -> Dict[str, Any]:
    """
    Combined Instruction-Test Alignment Auditor & Essential-Difficulty Auditor.
    Enforces deterministic structural checks in code plus LLM semantic alignment check.
    """
    cluster_res = audit_difficulty_clusters(
        clusters=clusters,
        instruction_md=instruction_md,
        reference_py=reference_py,
        deployed_program_py=deployed_program_py,
        min_clusters=memory_db.env_int("MIN_DIFFICULTY_CLUSTERS", 3),
    )

    structural_errors = list(cluster_res["errors"])
    ambiguity_failures = 0

    if "import reference" in verify_py or "from reference" in verify_py:
        structural_errors.append("verify.py imports reference.py")
    if "import reference" in cases_py or "from reference" in cases_py:
        structural_errors.append("cases.py imports reference.py")
    if TRICK_HARDNESS_RE.search(instruction_md):
        structural_errors.append("Trick hardness phrasing detected in instruction.md")
    if "deployed_program.py" not in instruction_md:
        structural_errors.append("instruction.md missing explicit /app/deployed_program.py interface")
        ambiguity_failures += 1

    # LLM semantic alignment & essential-difficulty check
    llm_model = model_name or memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are an impartial Terminal-Bench Alignment & Essential-Difficulty Auditor.\n"
        "Verify:\n"
        "1) Every test check in cases.py/verify.py corresponds to a public requirement in instruction.md (0 hidden rules).\n"
        "2) Difficulty comes from domain/algorithmic/state-machine structure, NOT trick formatting or magic strings.\n"
        "Return ONLY compact JSON inside ```json ... ```:\n"
        '{"alignment_passed": true, "ambiguity_failures": 0, "essential_difficulty_passed": true, "notes": "..."}'
    )
    usr_prompt = (
        f"--- INSTRUCTION.MD ---\n{instruction_md[:5000]}\n\n"
        f"--- CASES.PY ---\n{cases_py[:5000]}\n\n"
        f"--- VERIFY.PY ---\n{verify_py[:4000]}"
    )

    llm_align = True
    llm_essential = True
    notes = "Structural audit passed."
    try:
        raw, _ = memory_db.call_llm_raw(
            model_name=llm_model,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt,
            temperature=0.05,
            max_tokens=600,
            role_tag="audit",
        )
        parsed = memory_db.extract_json_fence(raw)
        llm_align = bool(parsed.get("alignment_passed", True))
        llm_essential = bool(parsed.get("essential_difficulty_passed", True))
        ambiguity_failures += int(parsed.get("ambiguity_failures", 0) or 0)
        notes = str(parsed.get("notes") or notes)
        if not llm_align:
            structural_errors.append(f"Alignment auditor failed: {notes}")
        if not llm_essential:
            structural_errors.append(f"Essential-difficulty auditor failed: {notes}")
    except Exception as exc:
        # Keep deterministic structural audit authoritative if LLM returns unparseable audit text
        notes = f"Structural audit only (LLM audit fallback: {exc})"

    passed = len(structural_errors) == 0 and ambiguity_failures == 0 and llm_align and llm_essential
    return {
        "passed": passed,
        "alignment_passed": llm_align and ambiguity_failures == 0,
        "essential_difficulty_passed": llm_essential and cluster_res["passed"],
        "ambiguity_failures": ambiguity_failures,
        "validated_clusters": cluster_res["validated_clusters"],
        "diff_lines": cluster_res["diff_lines"],
        "errors": structural_errors,
        "notes": notes,
    }


def _evaluate_candidate_code_with_verify(
    *,
    package_dir: Path,
    candidate_code: str,
    grade_fn: Optional[Callable[[Path], Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="fixture_eval_") as tmp:
        cand_file = Path(tmp) / "candidate.py"
        cand_file.write_text(candidate_code, encoding="utf-8")
        if grade_fn is not None:
            return grade_fn(cand_file)

        # Standalone fallback execution via local_grader logic
        local_grader = memory_db.ROOT_DIR / "engine" / "local_grader.py"
        proc = subprocess.run(
            [sys.executable, "-B", str(local_grader), str(package_dir), "candidate", str(cand_file)],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        logs = (proc.stdout or "") + "\n" + (proc.stderr or "")
        reward = 1 if proc.returncode == 0 else 0
        return {"reward": reward, "raw_logs": logs[:4000]}


def run_verifier_fixture_matrix(
    *,
    package_dir: Path,
    reference_py: str,
    deployed_program_py: str,
    grade_fn: Optional[Callable[[Path], Dict[str, Any]]] = None,
    max_workers: int = 3,
) -> Dict[str, Any]:
    """
    Verify that tests/verify.py rejects all 4 synthetic flawed fixtures with reward=0:
    1) empty / syntax broken
    2) partial (prints dummy JSON ignoring input)
    3) malformed (writes non-JSON output and exits 0)
    4) near-miss (starter deployed_program or float-corrupted reference)
    """
    near_miss = reference_py.replace("str(val.numerator)", "str(float(val))")
    if near_miss == reference_py:
        near_miss = deployed_program_py

    fixtures = [
        ("fixture_empty", ""),
        (
            "fixture_partial",
            'import json, sys\nprint(json.dumps({"balances": {}, "active_savepoints": [], "applied_count": 0}))\n',
        ),
        ("fixture_malformed", 'import sys\nprint("NOT_JSON_OUTPUT")\n'),
        ("fixture_near_miss", near_miss),
    ]

    def _run_one(item: Tuple[str, str]) -> Dict[str, Any]:
        name, code = item
        try:
            res = _evaluate_candidate_code_with_verify(
                package_dir=package_dir, candidate_code=code, grade_fn=grade_fn
            )
            reward = int(res.get("reward", 0))
        except Exception:
            reward = 0
        return {"name": name, "reward": reward, "rejected": reward == 0}

    workers = max(1, min(len(fixtures), int(max_workers or 1)))
    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_one, fixtures))
    else:
        results = [_run_one(fx) for fx in fixtures]

    all_rejected = all(bool(r["rejected"]) for r in results)
    return {"passed": all_rejected, "fixtures": results}


def evaluate_mutation_suite(
    *,
    package_dir: Path,
    mutants: List[Dict[str, str]],
    kill_floor: float,
    grade_fn: Optional[Callable[[Path], Dict[str, Any]]] = None,
    max_workers: int = 3,
) -> Dict[str, Any]:
    def _run_one(m: Dict[str, str]) -> Dict[str, Any]:
        try:
            res = _evaluate_candidate_code_with_verify(
                package_dir=package_dir, candidate_code=m["code"], grade_fn=grade_fn
            )
            reward = int(res.get("reward", 0))
        except Exception:
            reward = 0
        return {
            "name": m["name"],
            "defect_focus": m.get("defect_focus", ""),
            "reward": reward,
            "killed": reward == 0,
        }

    workers = max(1, min(max(1, len(mutants)), int(max_workers or 1)))
    if workers > 1 and len(mutants) > 1:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(_run_one, mutants))
    else:
        results = [_run_one(m) for m in mutants]

    killed = sum(1 for r in results if r["killed"])
    total = len(results)
    rate = round(killed / total, 3) if total > 0 else 0.0
    return {
        "killed": killed,
        "total": total,
        "kill_rate": rate,
        "kill_floor": kill_floor,
        "passed": total >= 3 and rate >= kill_floor,
        "results": results,
    }


def build_and_validate_qc_evidence(
    *,
    task: Dict[str, Any],
    package_dir: Path,
    model_ids: Dict[str, Any],
    calibration_mode: str,
    oracle_runs: List[Dict[str, Any]],
    nop_runs: List[Dict[str, Any]],
    package_audit: Dict[str, Any],
    frozen_hashes: Dict[str, str],
    current_hashes: Dict[str, str],
    mutation_eval: Dict[str, Any],
    fixture_eval: Dict[str, Any],
    auditor_eval: Dict[str, Any],
    blind_trials: List[Dict[str, Any]],
    blind_pass_threshold: float,
    critic_runs: List[Dict[str, Any]],
    critic_pass_threshold: float,
    step_timings_ms: Dict[str, int],
) -> Dict[str, Any]:
    """
    Exact hard QUALIFY gate from specification. Ranking score is telemetry ONLY.
    Writes and schema-validates qc_evidence.json.
    """
    failed_gates: List[str] = []

    layout_ok, layout_errs = validate_harbor_package_layout(package_dir)
    if not layout_ok:
        failed_gates.append(f"package_layout_invalid: {'; '.join(layout_errs)}")

    if len(oracle_runs) < 2 or not all(int(r.get("reward", 0)) == 1 for r in oracle_runs[:2]):
        failed_gates.append("oracle_double_run_failed (requires reward=1 x2)")

    if len(nop_runs) < 2 or not all(int(r.get("reward", -1)) == 0 for r in nop_runs[:2]):
        failed_gates.append("nop_double_run_failed (requires reward=0 x2)")

    hashes_match = bool(frozen_hashes) and frozen_hashes == current_hashes
    if not package_audit.get("passed") or not hashes_match:
        failed_gates.append("package_audit_or_frozen_hash_mismatch")

    if not mutation_eval.get("passed"):
        failed_gates.append(
            f"mutation_kill_floor_unmet ({mutation_eval.get('killed')}/{mutation_eval.get('total')} < {mutation_eval.get('kill_floor')})"
        )

    if not fixture_eval.get("passed"):
        failed_gates.append("verifier_fixture_matrix_failed")

    if not auditor_eval.get("passed"):
        failed_gates.append("alignment_or_essential_difficulty_auditor_failed")

    ambiguity_failures = int(auditor_eval.get("ambiguity_failures", 0))
    if ambiguity_failures != 0:
        failed_gates.append(f"ambiguity_failures={ambiguity_failures}")

    blind_total = len(blind_trials)
    blind_passes = sum(1 for b in blind_trials if int(b.get("reward", 0)) == 1)
    blind_pass_rate = round(blind_passes / blind_total, 3) if blind_total > 0 else 1.0
    if blind_total == 0 or blind_pass_rate > blind_pass_threshold:
        failed_gates.append(
            f"blind_pass_rate_exceeded ({blind_pass_rate} > {blind_pass_threshold})"
        )

    critic_total = len(critic_runs)
    critic_passes = sum(1 for c in critic_runs if int(c.get("reward", 0)) == 1)
    critic_solve_rate = round(critic_passes / critic_total, 3) if critic_total > 0 else 0.0
    if critic_solve_rate > critic_pass_threshold:
        failed_gates.append(
            f"critic_solve_rate_exceeded ({critic_solve_rate} > {critic_pass_threshold})"
        )

    qualified = len(failed_gates) == 0
    evidence: Dict[str, Any] = {
        "schema_version": "1.0",
        "task_id": str(task.get("task_id", "")),
        "task_name": str(task.get("task_name", "")),
        "version": int(task.get("version", 1)),
        "domain": str(task.get("domain", "Systems")),
        "model_ids": model_ids,
        "calibration_mode": calibration_mode,
        "oracle_runs": [
            {
                "run_index": i + 1,
                "reward": int(r.get("reward", 0)),
                "checks_passed": int(r.get("checks_passed", 0)),
                "checks_failed": int(r.get("checks_failed", 0)),
                "duration_sec": float(r.get("duration_sec", 0.0)),
            }
            for i, r in enumerate(oracle_runs[:2])
        ],
        "nop_runs": [
            {
                "run_index": i + 1,
                "reward": int(r.get("reward", 0)),
                "checks_passed": int(r.get("checks_passed", 0)),
                "checks_failed": int(r.get("checks_failed", 0)),
                "duration_sec": float(r.get("duration_sec", 0.0)),
            }
            for i, r in enumerate(nop_runs[:2])
        ],
        "mutant_results": mutation_eval,
        "fixture_results": fixture_eval,
        "blind_trials": {
            "count": blind_total,
            "passes": blind_passes,
            "pass_rate": blind_pass_rate,
            "threshold": blind_pass_threshold,
            "trials": [
                {
                    "slot": b.get("slot"),
                    "model": b.get("model_name"),
                    "reward": int(b.get("reward", 0)),
                    "patch_lines": int(b.get("patch_lines", 0)),
                }
                for b in blind_trials
            ],
        },
        "critic_results": {
            "count": critic_total,
            "passes": critic_passes,
            "solve_rate": critic_solve_rate,
            "threshold": critic_pass_threshold,
        },
        "auditor_scores": {
            "alignment_passed": bool(auditor_eval.get("alignment_passed")),
            "essential_difficulty_passed": bool(auditor_eval.get("essential_difficulty_passed")),
            "ambiguity_failures": ambiguity_failures,
            "validated_clusters": auditor_eval.get("validated_clusters", []),
            "notes": auditor_eval.get("notes", ""),
        },
        "frozen_hashes": frozen_hashes,
        "step_timings_ms": step_timings_ms,
        "timestamps": {
            "evaluated_at": memory_db.utc_now_iso(),
        },
        "qualify_decision": {
            "qualified": qualified,
            "failed_gates": failed_gates,
            "reason": "ALL_GATES_PASSED" if qualified else "; ".join(failed_gates),
        },
    }

    required_top = {
        "schema_version",
        "task_id",
        "version",
        "model_ids",
        "oracle_runs",
        "nop_runs",
        "mutant_results",
        "fixture_results",
        "blind_trials",
        "auditor_scores",
        "frozen_hashes",
        "timestamps",
        "qualify_decision",
    }
    missing = required_top - set(evidence.keys())
    if missing:
        raise ValueError(f"qc_evidence.json missing required schema fields: {sorted(missing)}")

    (package_dir / "qc_evidence.json").write_text(
        json.dumps(evidence, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return evidence
