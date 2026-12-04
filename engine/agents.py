"""Plain-step LLM roles using fenced Markdown/Python I/O (never megabyte JSON-escaped code)."""

from __future__ import annotations

import ast
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List

from engine import auditors, memory_db

DOMAIN_HINTS = {
    "Mixed": "Rotate across Security, Systems, Algorithms, Scientific, Data, and Web backend state engines.",
    "Security": "Capability ACL evaluators, deterministic audit-log verifiers, taint/quota policy engines.",
    "Systems": "Transactional MVCC/WAL engines, consensus/scheduler state machines, branching snapshot stores.",
    "Algorithms": "Symbolic/algebraic DAG evaluators, exact-rational constraint solvers, interval engines.",
    "Scientific": "Exact-rational conservation integrators, dimensional-unit symbolic engines, sparse tensor indexers.",
    "Data": "Columnar compaction engines, temporal join rollups, double-entry exact-decimal ledgers.",
    "Web": "Deterministic rate-limiter/routing compilers, webhook idempotency state machines, AST query planners.",
}


def sanitize_task_name(raw_name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (raw_name or "").lower()).strip("-_")
    return (slug[:44] or "harbor-task")


def strip_leak_comments(python_code: str) -> str:
    lines: List[str] = []
    for line in python_code.splitlines():
        if auditors.COMMENT_LEAK_RE.search(line):
            cleaned = auditors.COMMENT_LEAK_RE.sub("", line).rstrip()
            if cleaned:
                lines.append(cleaned)
            continue
        lines.append(line)
    return "\n".join(lines).strip() + "\n"


def _assert_valid_python(code: str, label: str) -> None:
    try:
        ast.parse(code)
    except SyntaxError as exc:
        raise RuntimeError(f"{label} failed Python syntax check: {exc}") from exc


def run_design_step(*, domain: str, learned_context: str, idea_template: str = "") -> Dict[str, Any]:
    """Steps 1-3: Propose 3 concepts (or lock onto operator Idea Template) and select strongest."""
    model = memory_db.env_str("DESIGN_MODEL", "sensenova-6.8-flash")
    hint = DOMAIN_HINTS.get(domain, DOMAIN_HINTS["Mixed"])
    seed = (idea_template or memory_db.env_str("IDEA_TEMPLATE", "")).strip()
    if seed:
        sys_prompt = (
            "You are a Benchmark Concept Architect. Convert the operator's Task Idea Blueprint directly "
            "into a Harbor task specification plan requiring exact arithmetic, branching rollback, "
            "non-recursive execution (<256 MiB), and <100 changed-line repair.\n"
            "Return ONLY compact JSON inside ```json ... ```:\n"
            '{"selected": {"task_name": "slug", "domain": "...", "concept_summary": "...", '
            '"design_novelty": 0.9, "difficulty_clusters": ["c1", "c2", "c3", "c4"]}, "ranked": []}'
        )
        usr_prompt = (
            f"Target Domain: {domain} ({hint})\n"
            f"Operator Idea Blueprint:\n{seed[:2500]}\n\n"
            f"{learned_context}\n"
            "Format the operator idea into a hard, unambiguous Harbor task."
        )
    else:
        sys_prompt = (
            "You are a Benchmark Concept Architect. Propose 3 distinct Python engineering task concepts "
            "requiring exact arithmetic, branching rollback, non-recursive execution (<256 MiB), and <100 changed-line repair, "
            "then select the strongest.\n"
            "Return ONLY compact JSON inside ```json ... ```:\n"
            '{"selected": {"task_name": "slug", "domain": "...", "concept_summary": "...", '
            '"design_novelty": 0.85, "difficulty_clusters": ["c1", "c2", "c3", "c4"]}, "ranked": []}'
        )
        usr_prompt = f"Target Domain: {domain} ({hint})\n{learned_context}\nPick the hardest realistic concept."
    raw, _ = memory_db.call_llm_raw(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        temperature=0.2 if seed else 0.35,
        max_tokens=1100 if seed else 1400,
        role_tag="design",
    )
    parsed = memory_db.extract_json_fence(raw)
    sel = parsed.get("selected") if isinstance(parsed.get("selected"), dict) else parsed
    clusters = sel.get("difficulty_clusters") if isinstance(sel.get("difficulty_clusters"), list) else []
    clusters = [str(c).strip() for c in clusters if str(c).strip()]
    if len(clusters) < 3:
        clusters = [
            "Exact rational arithmetic normalization",
            "Nested savepoint and branching rollback",
            "Canonical tie-break serialization",
            "Non-recursive 256 MiB execution",
        ]
    return {
        "task_name": sanitize_task_name(str(sel.get("task_name") or "harbor-engine")),
        "domain": str(sel.get("domain") or ("Systems" if domain == "Mixed" else domain)),
        "concept_summary": str(sel.get("concept_summary") or (seed[:280] if seed else "Deterministic state engine with branching rollback.")),
        "design_novelty": max(0.1, min(1.0, float(sel.get("design_novelty") or 0.85))),
        "difficulty_clusters": clusters,
        "concepts_considered": parsed.get("ranked") if isinstance(parsed.get("ranked"), list) else [],
    }


def run_spec_step(*, concept: Dict[str, Any], learned_context: str, hardening_feedback: str = "") -> str:
    """Step 4: Public specification instruction.md (raw Markdown)."""
    model = memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are the Public Specification Architect. Write `instruction.md` in clean Markdown.\n"
        "REQUIREMENTS:\n"
        "1) CLI: `python3 /app/deployed_program.py <input.json>` prints canonical JSON to stdout; exits non-zero on invalid input.\n"
        "2) Samples live in `/app/samples/`.\n"
        "3) Define EVERY semantic rule, tie-breaker, canonical ordering, Fraction formatting (`p` or `p/q`), sparse normalization, and error condition.\n"
        "4) Specify 256 MiB RAM, iterative non-recursive execution, and patch budget <100 changed lines in `/app/deployed_program.py`.\n"
        "5) ZERO SPOILERS: do not name reference algorithms or hidden tests.\n"
        "Keep internal reasoning brief and return ONLY raw Markdown."
    )
    usr_prompt = (
        f"Concept:\n{json.dumps(concept, indent=2)}\n\n{learned_context}\n"
        + (f"\nHardening feedback to specify publicly:\n{hardening_feedback}\n" if hardening_feedback else "")
    )
    md, _ = memory_db.call_llm_raw(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        temperature=0.15,
        max_tokens=4096,
        role_tag="spec",
    )
    cleaned = md.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:markdown|md)?\s*\n?", "", cleaned)
        cleaned = re.sub(r"\n?```$", "", cleaned)
    if len(cleaned) < 350:
        raise RuntimeError("Spec agent returned insufficient instruction.md")
    return cleaned.strip() + "\n"


def run_reference_step(*, concept: Dict[str, Any], instruction_md: str, learned_context: str) -> Dict[str, str]:
    """Step 5: Build reference.py via fenced ```python block + solve.sh."""
    model = memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are the Reference Solution Architect. Implement `solution/reference.py` conforming 100% to `instruction.md`.\n"
        "RULES:\n"
        "- Python 3.11 stdlib only, 100% iterative (no recursion), <256 MiB RAM.\n"
        "- CLI `if __name__ == '__main__':` accepting `sys.argv[1]` and writing canonical JSON to stdout.\n"
        "- Compact modular structure (~100-240 lines) so a surgical <100-line patch can repair a defective starter.\n"
        "Keep internal reasoning brief (<120 words). Output ONLY a single closed ```python ... ``` block. Do NOT wrap Python code inside JSON."
    )
    ctx_note = f"{learned_context[:600]}\n\n" if learned_context else ""
    usr_prompt = f"Concept:\n{json.dumps(concept, indent=2)}\n\n{ctx_note}--- INSTRUCTION.MD ---\n{instruction_md[:6500]}"
    ref_py = memory_db.call_llm_fenced_python(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        role_tag="reference",
        required_markers=["__main__", "sys.argv"],
        min_chars=200,
        temperature=0.1,
        max_tokens=8192,
    )
    _assert_valid_python(ref_py, "reference.py")
    solve_sh = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "cp /solution/reference.py /app/deployed_program.py\n"
        "chmod +x /app/deployed_program.py\n"
    )
    return {"reference_py": ref_py, "solve_sh": solve_sh}


def run_defect_step(
    *,
    concept: Dict[str, Any],
    instruction_md: str,
    reference_py: str,
    learned_context: str,
) -> Dict[str, Any]:
    """Step 6: Derive defective starter deployed_program.py via fenced ```python + tiny ```json samples."""
    model = memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are the Defect Injection Architect. Derive `deployed_program.py` from `reference.py`.\n"
        "RULES:\n"
        "1) Keep structural parity so repairing back to `reference.py` takes 20-85 changed lines (<100).\n"
        "2) Inject subtle interacting defects across semantics/tie-breaking, rollback state, exact Fraction serialization, and efficiency.\n"
        "3) Zero BUG/TODO/FIXME/HACK/DEFECT comments.\n"
        "Output TWO fenced blocks (keep internal reasoning brief <120 words):\n"
        "1) ```python ... ``` containing the complete `deployed_program.py`.\n"
        "2) ```json ... ``` containing ONLY small happy-path samples: {\"samples\": {\"sample_basic.json\": {...}}}.\n"
        "NEVER put Python source code inside JSON."
    )
    ctx_note = f"{learned_context[:500]}\n\n" if learned_context else ""
    usr_prompt = (
        f"Concept:\n{json.dumps(concept, indent=2)}\n\n{ctx_note}"
        f"--- INSTRUCTION.MD (summary) ---\n{instruction_md[:2600]}\n\n"
        f"--- REFERENCE.PY ---\n{reference_py}"
    )
    raw, finish_reason = memory_db.call_llm_raw(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        temperature=0.15,
        max_tokens=8192,
        role_tag="defect",
    )
    code, unclosed = memory_db.extract_fenced_code(raw, "python")
    if finish_reason == "length" or unclosed or len(code.strip()) < 150:
        code = memory_db.call_llm_fenced_python(
            model_name=model,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt + "\n\nKeep deployed_program.py compact and complete in ```python.",
            role_tag="defect",
            min_chars=150,
            temperature=0.1,
            max_tokens=8192,
        )
    starter_py = strip_leak_comments(code)
    _assert_valid_python(starter_py, "deployed_program.py")

    diff_lines = auditors.count_changed_lines(starter_py, reference_py)
    if diff_lines >= 98 or diff_lines < 10:
        tighten_prompt = (
            f"Previous diff had {diff_lines} changed lines vs reference.py. "
            "Emit ONLY ```python ... ``` for deployed_program.py with strictly 15 to 85 changed lines."
        )
        cand = memory_db.call_llm_fenced_python(
            model_name=model,
            system_prompt=sys_prompt,
            user_prompt=usr_prompt + "\n\n" + tighten_prompt,
            role_tag="defect",
            min_chars=150,
            temperature=0.08,
            max_tokens=8192,
        )
        cand_clean = strip_leak_comments(cand)
        _assert_valid_python(cand_clean, "deployed_program.py")
        starter_py = cand_clean
        diff_lines = auditors.count_changed_lines(starter_py, reference_py)

    samples: Dict[str, str] = {}
    try:
        meta = memory_db.extract_json_fence(raw)
        raw_samples = meta.get("samples") if isinstance(meta.get("samples"), dict) else {}
        for k, v in raw_samples.items():
            name = os.path.basename(str(k).strip())
            if name:
                samples[name] = json.dumps(v, indent=2, sort_keys=True) + "\n" if isinstance(v, (dict, list)) else str(v)
    except Exception:
        pass
    if not samples:
        samples["sample_basic.json"] = json.dumps({"ops": []}, indent=2) + "\n"

    return {
        "deployed_program_py": starter_py,
        "samples": samples,
        "reference_diff_lines": diff_lines,
    }


def run_cases_compact_step(*, instruction_md: str, sample_names: List[str], learned_context: str) -> str:
    """
    Step 7 (Pass 1): Compact test cases only (oracle, semantic fixtures, random, branching).
    Zero access to reference.py or deployed_program.py. Uses ```python fence (no JSON-escaped source).
    """
    model = memory_db.env_str("TEST_AGENT_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are the Independent Test Suite Author (Pass 1 Compact). You have ZERO access to reference.py.\n"
        "Build compact `tests/cases.py` (Python 3.11 stdlib only) from `instruction.md` exposing:\n"
        "1) `solve_reference_oracle(case_input: dict) -> dict`\n"
        "2) `generate_small_oracle_cases() -> list[dict]` (>=3 cases)\n"
        "3) `generate_semantic_fixtures() -> list[dict]` (include `expect_error: True` cases)\n"
        "4) `generate_random_cases() -> list[dict]` (>=5 deterministic seeded cases)\n"
        "5) `generate_branching_cases() -> list[dict]` (nested rollback / branching)\n"
        "Keep under 160 lines. Keep internal reasoning brief (<120 words). "
        "Return ONLY a single closed ```python ... ``` block."
    )
    usr_prompt = (
        f"Public samples: {', '.join(sample_names) or 'none'}\n\n"
        f"--- INSTRUCTION.MD ---\n{instruction_md[:6000]}"
    )
    cases_py = memory_db.call_llm_fenced_python(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        role_tag="cases",
        required_markers=["solve_reference_oracle", "generate_small_oracle_cases"],
        min_chars=250,
        temperature=0.1,
        max_tokens=8192,
    )
    _assert_valid_python(cases_py, "cases.py (compact)")
    return cases_py


def run_cases_stress_step(*, instruction_md: str, compact_cases_py: str) -> str:
    """Step 8 (Pass 2): Extend cases.py with analytical large & performance stress cases ONLY after Oracle=1."""
    model = memory_db.env_str("TEST_AGENT_MODEL", "sensenova-6.8-flash")
    sys_prompt = (
        "You are the Analytical Stress Suite Author (Pass 2).\n"
        "Write ONLY two compact Python functions to append to `tests/cases.py`:\n"
        "1) `generate_analytical_large_cases() -> list[dict]` (each dict has `name`, `input`, `expected_output` via `solve_reference_oracle(...)`, `max_seconds`)\n"
        "2) `generate_performance_stress_cases() -> list[dict]` (N>=3000 ops, `max_seconds`, `expected_output` via `solve_reference_oracle(...)`)\n"
        "Keep internal reasoning brief (<120 words). Return ONLY a closed ```python ... ``` block."
    )
    usr_prompt = (
        f"--- INSTRUCTION.MD ---\n{instruction_md[:3500]}\n\n"
        f"--- EXISTING COMPACT CASES.PY ---\n{compact_cases_py[:5000]}"
    )
    ext_py = memory_db.call_llm_fenced_python(
        model_name=model,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        role_tag="stress",
        required_markers=["generate_analytical_large_cases", "generate_performance_stress_cases"],
        min_chars=120,
        temperature=0.1,
        max_tokens=8192,
    )
    combined = compact_cases_py.rstrip() + "\n\n" + ext_py.strip() + "\n"
    _assert_valid_python(combined, "cases.py (with stress)")
    return combined


def run_verifier_step(
    *,
    instruction_md: str,
    cases_py: str,
    sample_names: List[str],
    learned_context: str,
) -> Dict[str, str]:
    """Steps 9-10: Deterministically render standalone tests/verify.py + tests/test.sh from skeleton."""
    tpl_verify = memory_db.ROOT_DIR / "templates" / "harbor_skeleton" / "tests" / "verify.py"
    if tpl_verify.is_file():
        verify_py = tpl_verify.read_text(encoding="utf-8")
    else:
        raise RuntimeError("Missing deterministic verifier template at templates/harbor_skeleton/tests/verify.py")

    if "import reference" in verify_py or "from reference" in verify_py:
        raise RuntimeError("verify.py illegally imported reference.py")
    _assert_valid_python(verify_py, "verify.py")

    test_sh = (
        "#!/usr/bin/env bash\n"
        "set -uo pipefail\n"
        "mkdir -p /logs/verifier\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        "STATUS=1\n"
        'if id -u nobody >/dev/null 2>&1 && [ "$(id -u)" = "0" ]; then\n'
        "  su -s /bin/sh nobody -c 'PYTHONDONTWRITEBYTECODE=1 python3 /tests/verify.py'\n"
        "  STATUS=$?\n"
        "else\n"
        "  python3 /tests/verify.py\n"
        "  STATUS=$?\n"
        "fi\n"
        'if [ "$STATUS" -eq 0 ]; then\n'
        "  echo 1 > /logs/verifier/reward.txt\n"
        "else\n"
        "  echo 0 > /logs/verifier/reward.txt\n"
        "fi\n"
        "exit 0\n"
    )
    return {"verify_py": verify_py, "test_sh": test_sh}


def build_mutation_suite(
    *,
    instruction_md: str,
    reference_py: str,
    deployed_program_py: str,
) -> List[Dict[str, str]]:
    """Build >= 3 realistic near-miss mutants (deterministic fallback guarantees 3+ mutants)."""
    mutants: List[Dict[str, str]] = [
        {
            "name": "mutant_starter_baseline",
            "defect_focus": "Unpatched defective starter",
            "code": deployed_program_py,
        },
        {
            "name": "mutant_float_serialization",
            "defect_focus": "Corrupts exact rational formatting to float",
            "code": reference_py.replace("str(val.numerator)", "str(float(val))")
            if "str(val.numerator)" in reference_py
            else reference_py.replace("Fraction(", "float("),
        },
        {
            "name": "mutant_skip_error_exit",
            "defect_focus": "Returns 0 exit code on semantic errors",
            "code": reference_py.replace("return 1", "return 0"),
        },
    ]
    # Ensure mutant_2 and mutant_3 actually differ from reference_py
    for idx in range(len(mutants)):
        if mutants[idx]["code"] == reference_py:
            mutants[idx]["code"] = reference_py + "\n# broken mutant fallback\nraise SystemExit(1)\n"
    return mutants


def run_blind_solver_trial(
    *,
    model_name: str,
    instruction_md: str,
    deployed_program_py: str,
    samples: Dict[str, str],
) -> str:
    """Strictly isolated blind solver: sees ONLY instruction.md + environment/."""
    sample_preview = "\n\n".join(f"### {k}\n{v[:800]}" for k, v in list(samples.items())[:3])
    sys_prompt = (
        "You are an isolated solver agent inside a Harbor container.\n"
        "You see ONLY instruction.md, /app/deployed_program.py, and /app/samples/.\n"
        "Repair /app/deployed_program.py in strictly <100 changed lines to satisfy instruction.md.\n"
        "Return ONLY the complete repaired Python file inside a single ```python ... ``` block."
    )
    usr_prompt = (
        f"--- INSTRUCTION.MD ---\n{instruction_md[:5500]}\n\n"
        f"--- SAMPLES ---\n{sample_preview}\n\n"
        f"--- /app/deployed_program.py ---\n{deployed_program_py}"
    )
    return memory_db.call_llm_fenced_python(
        model_name=model_name,
        system_prompt=sys_prompt,
        user_prompt=usr_prompt,
        role_tag="blind",
        min_chars=80,
        temperature=0.2,
        max_tokens=8192,
    )
