"""Multi-Agent Delegation Engine with Strict Isolation, Mutations, Critic-Fixer Teams & Structural Interventions."""

from __future__ import annotations

import difflib
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional

import memory_db

DOMAIN_HINTS = {
    "Mixed": "Rotate across Security, Systems, Algorithms, Scientific, Data, and Web backend state engines (avoid pure toy scripts).",
    "Security": "Cryptographic policy evaluators, zero-trust capability ACL compilers, deterministic audit-log verifiers, sandbox quota/taint analyzers.",
    "Systems": "Transactional WAL/MVCC KV engines, deterministic consensus/scheduler state machines, event-sourced branching state stores.",
    "Algorithms": "Incremental symbolic/algebraic DAG evaluators, exact-arithmetic constraint solvers, dynamic interval-bucket engines.",
    "Scientific": "Exact-rational matrix/conservation-law integrators, deterministic dimensional-unit symbolic solvers, sparse tensor indexers.",
    "Data": "Deterministic columnar compaction/aggregation engines, temporal join & rollup evaluators, exact-decimal double-entry ledgers.",
    "Web": "Deterministic rate-limiter & routing rule compilers, distributed session/webhook idempotency state machines, GraphQL/AST query planners.",
}

FORBIDDEN_DOMAIN_WORDS = (
    "polygon",
    "coating",
    "raycast",
    "mesh rendering",
    "shader",
    "convex hull",
)

COMMENT_LEAK_RE = re.compile(r"#.*\b(?:BUG|FIXME|TODO|HACK|XXX|DEFECT|INJECTED)\b.*", re.IGNORECASE)


def count_changed_lines(original_text: str, modified_text: str) -> int:
    diff = difflib.unified_diff(
        original_text.splitlines(),
        modified_text.splitlines(),
        lineterm="",
        n=0,
    )
    changed = 0
    for line in diff:
        if line.startswith(("---", "+++", "@@")):
            continue
        if line.startswith(("+", "-")):
            changed += 1
    return changed


def strip_leak_comments(python_code: str) -> str:
    cleaned_lines: List[str] = []
    for line in python_code.splitlines():
        if COMMENT_LEAK_RE.search(line):
            stripped = COMMENT_LEAK_RE.sub("", line).rstrip()
            if stripped:
                cleaned_lines.append(stripped)
            continue
        cleaned_lines.append(line)
    return "\n".join(cleaned_lines) + "\n"


def sanitize_task_name(raw_name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", raw_name.lower()).strip("-_")
    slug = re.sub(r"-{2,}", "-", slug)
    if len(slug) < 4:
        slug = f"task-{slug or 'engine'}"
    return slug[:44].rstrip("-_")


def _model_for(env_var: str, default: str = "sensenova-6.8-flash") -> str:
    return os.environ.get(env_var, "").strip() or default


def run_design_phase(
    *,
    domain: str = "Mixed",
    learned_context: str,
    existing_task_names: List[str],
    num_concepts: int = 3,
) -> Dict[str, Any]:
    """
    Steps 1-3:
      1) Generate several concepts (Design Agents A & B)
      2) Review and rank concepts (Design Reviewer assigns novelty & cluster rigor scores)
      3) Select the strongest concept
    """
    design_model = _model_for("DESIGN_MODEL", "gpt-4o")
    main_model = _model_for("MAIN_MODEL", "gpt-4o")
    existing_str = ", ".join(existing_task_names[-40:]) or "none"
    domain_guidance = DOMAIN_HINTS.get(domain, DOMAIN_HINTS["Mixed"])

    agent_a_prompt = (
        f"You are Design Agent A for a Frontier Coding Benchmark Factory. Target Domain: {domain}.\n"
        f"Domain Focus: {domain_guidance}\n"
        f"Propose {max(2, num_concepts - 1)} DISTINCT Python engineering benchmark task concepts.\n"
        "MANDATORY RULES:\n"
        "1) Every concept MUST require a substantial deployed Python repair target (~250-450 lines), "
        "exact arithmetic (integers or fractions.Fraction, zero float rounding errors), "
        "canonical deterministic JSON serialization, branching revisions with rollback/checkout, "
        "deep/nested inputs stressing iterative non-recursive execution under 256 MiB RAM, "
        "tight repair budget (< 100 changed lines), and >= 4 independent structural difficulty clusters.\n"
        "2) Never propose geometry/coating/rendering puzzles or duplicate existing task names: " + existing_str + ".\n"
        "Return JSON: {\"concepts\": [ {\"task_name\": ..., \"domain\": ..., \"concept_summary\": ..., "
        "\"difficulty_clusters\": [...4+ items...], \"defect_axes\": [...], \"novelty_rationale\": ...} ]}"
    )

    agent_b_prompt = (
        f"You are Design Agent B (Orthogonal Architect). Target Domain: {domain}.\n"
        f"Domain Focus: {domain_guidance}\n"
        "Propose 2 orthogonal high-rigor Python task concepts with >= 4 independent structural difficulty clusters, "
        "exact arithmetic, branching rollback, non-recursive execution < 256 MiB RAM, and < 100 line patch target.\n"
        "Return JSON: {\"concepts\": [ {\"task_name\": ..., \"domain\": ..., \"concept_summary\": ..., "
        "\"difficulty_clusters\": [...4+ items...], \"defect_axes\": [...], \"novelty_rationale\": ...} ]}"
    )

    user_ctx = (
        f"Target Domain: {domain}\nExisting task names to avoid: {existing_str}\n\n"
        f"{learned_context}\n\nGenerate distinct, deep engineering benchmark concepts."
    )

    # Run Design A/B concurrently (different temps + nearby keys) for speed + diversity.
    from concurrent.futures import ThreadPoolExecutor, as_completed

    snap = memory_db.snapshot_llm_context()
    pool_n = max(1, memory_db.api_key_pool_size())
    base_idx = int(snap.get("api_key_index") or 0)
    all_concepts: List[Dict[str, Any]] = []
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="design-ab") as pool:
        futs = [
            pool.submit(
                memory_db.run_with_llm_context,
                snap,
                memory_db.call_llm_json,
                api_key_index=base_idx % pool_n,
                explicit_model=design_model,
                system_prompt=agent_a_prompt,
                user_prompt=user_ctx,
                temperature=0.55,
            ),
            pool.submit(
                memory_db.run_with_llm_context,
                snap,
                memory_db.call_llm_json,
                api_key_index=(base_idx + 1) % pool_n,
                explicit_model=design_model,
                system_prompt=agent_b_prompt,
                user_prompt=user_ctx,
                temperature=0.65,
            ),
        ]
        for fut in as_completed(futs):
            src = fut.result()
            items = src.get("concepts") if isinstance(src, dict) else None
            if isinstance(items, list):
                for c in items:
                    if isinstance(c, dict):
                        all_concepts.append(c)

    if len(all_concepts) < 2:
        raise RuntimeError("Design Agents did not return enough candidate concepts.")

    # Step 2 & 3: Review, Rank & Select Strongest (smarter gate — prefer buildable rigor)
    selector_system = (
        "You are the Design Reviewer & Selector Agent. Score and rank ALL candidate concepts "
        "on design novelty (0.0-1.0), cluster independence, exactness, rollback depth, and "
        "anti-shortcut resilience, then select the SINGLE strongest candidate.\n"
        "Prefer concepts that are: (1) implementable as deterministic Python stdlib engines, "
        "(2) have >=4 independent difficulty clusters, (3) force exact arithmetic + branching rollback, "
        "(4) are hard for blind LLM solvers but have a clear oracleable spec. "
        "Reject vague, geometry, or underspecified ideas.\n"
        "Return ONLY valid JSON:\n"
        "{\n"
        '  "ranked_concepts": [{"task_name": "...", "novelty_score": 0.85, "cluster_count": 4, "verdict": "..."}],\n'
        '  "selected": {\n'
        '    "task_name": "lowercase-slug",\n'
        '    "domain": "...",\n'
        '    "concept_summary": "...",\n'
        '    "design_novelty": 0.85,\n'
        '    "difficulty_clusters": ["...", "...", "...", "..."],\n'
        '    "selection_rationale": "...",\n'
        '    "defect_axes": ["semantic...", "rollback...", "serialization...", "performance..."]\n'
        "  }\n"
        "}"
    )

    reviewed = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=selector_system,
        user_prompt=(
            f"Target Domain: {domain}\nCandidate Concepts:\n{json.dumps(all_concepts[:5], indent=2)}\n\n"
            f"Existing tasks: {existing_str}\n\n{learned_context}"
        ),
        temperature=0.15,
    )

    selected = reviewed.get("selected") if isinstance(reviewed.get("selected"), dict) else reviewed
    raw_slug = str(selected.get("task_name") or "versioned-state-engine")
    task_name = sanitize_task_name(raw_slug)
    existing_set = set(existing_task_names)
    if task_name in existing_set:
        idx = 2
        while f"{task_name}-{idx}" in existing_set:
            idx += 1
        task_name = f"{task_name}-{idx}"

    clusters = selected.get("difficulty_clusters") or []
    if not isinstance(clusters, list):
        clusters = [str(clusters)]
    clusters = [str(c).strip() for c in clusters if str(c).strip()]
    if len(clusters) < 4:
        clusters.extend(
            [
                "Exact reduced-rational / large-integer serialization without precision loss",
                "Atomic branching revision & deep multi-hop rollback consistency",
                "Coupled structural invariants across sparse active partitions",
                "Non-recursive deep-graph evaluation within 256 MiB memory cap",
            ][: 4 - len(clusters)]
        )

    combined_text = json.dumps(selected).lower()
    for bad in FORBIDDEN_DOMAIN_WORDS:
        if bad in combined_text:
            raise RuntimeError(f"Selected concept violated domain exclusion rule ('{bad}').")

    try:
        novelty = max(0.1, min(1.0, float(selected.get("design_novelty", 0.78))))
    except (TypeError, ValueError):
        novelty = 0.78

    selected["task_name"] = task_name
    selected["domain"] = str(selected.get("domain") or (domain if domain != "Mixed" else "Systems"))
    selected["difficulty_clusters"] = clusters
    selected["design_novelty"] = novelty
    selected["concepts_considered"] = reviewed.get("ranked_concepts") or [
        {"task_name": c.get("task_name", "candidate"), "summary": str(c.get("concept_summary", ""))[:180]}
        for c in all_concepts
    ]
    return selected


def run_main_spec_agent(
    *,
    concept: Dict[str, Any],
    learned_context: str,
    hardening_feedback: str = "",
) -> str:
    """Step 4: Write public specification instruction.md cleanly before implementation."""
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Public Specification Architect. Write `instruction.md` FIRST with unambiguous precision.\n"
        "MANDATORY REQUIREMENTS:\n"
        "1) Exact workspace layout: `/app/deployed_program.py` and `/app/samples/`. CLI command: "
        "`python3 /app/deployed_program.py <input.json>` printing canonical JSON to stdout (non-zero exit + JSON/stderr error on invalid input).\n"
        "2) Explicitly define EVERY semantic rule, tie-breaker, canonical key/list ordering, error condition, "
        "branching revision & rollback semantics, exact arithmetic formatting (`fractions.Fraction` -> `'p/q'` or `'p'`), "
        "sparse state normalization, and constraints.\n"
        "3) Explicitly specify: 256 MiB RAM cap, iterative non-recursive execution (depth >= 15,000), timeout, and "
        "TIGHT PATCH BUDGET (< 100 changed lines in `/app/deployed_program.py`).\n"
        "4) ZERO SPOILERS: Never name intended algorithms/data structures (no Fenwick, segment tree, Euler tour, persistent trie, link-cut, union-find) "
        "and never reveal hidden test structure.\n"
        "Return ONLY raw Markdown."
    )

    user_prompt = (
        f"Selected Concept:\n{json.dumps(concept, indent=2)}\n\n"
        f"{learned_context}\n\n"
        + (f"### STRUCTURAL HARDENING REQUIREMENTS TO SPECIFY PUBLICLY:\n{hardening_feedback}\n\n" if hardening_feedback else "")
        + "Write the complete, self-contained `instruction.md`."
    )

    # Spec stays single-call by default (SPEC_RACE_WIDTH=1) for reliability.
    md = memory_db.call_llm_text_raced(
        model_name=main_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0.15,
        race_width=memory_db.spec_race_width(),
    )
    if len(md.strip()) < 400:
        raise RuntimeError("spec too short")
    if md.startswith("```"):
        md = re.sub(r"^```(?:markdown)?\s*", "", md)
        md = re.sub(r"\s*```$", "", md)
    return md.strip() + "\n"


def run_main_reference_agent(
    *,
    concept: Dict[str, Any],
    instruction_md: str,
    learned_context: str,
) -> Dict[str, str]:
    """Step 5: Build optimized reference (NEVER receives hidden tests)."""
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Reference Solution Architect. Implement `solution/reference.py` conforming 100% to `instruction.md`.\n"
        "MANDATORY CONSTRAINTS:\n"
        "1) Python 3.11 standard library ONLY.\n"
        "2) 100% non-recursive iterative algorithms (explicit stacks/queues).\n"
        "3) Memory strictly < 256 MiB via compact undo/delta logs rather than full-state cloning.\n"
        "4) Fast algorithmic complexity (`sys.set_int_max_str_digits(0)` if supported, canonical Fraction formatting).\n"
        "5) CLI `if __name__ == '__main__':` accepting `sys.argv[1]` and printing canonical JSON to stdout.\n"
        "6) Modular ~220-420 line layout so a surgical < 100 changed-line patch can fix a defective starter.\n"
        "Return ONLY valid JSON: `{\"reference_py\": \"...\"}`.\n"
        "NEVER emit tool_call tags, exploration prose, or markdown — only the JSON object."
    )

    base_user = (
        f"Concept:\n{json.dumps(concept, indent=2)}\n\n{learned_context}\n\n"
        f"--- INSTRUCTION.MD ---\n{instruction_md}\n\n"
        "Emit COMPLETE reference_py (>=200 chars) with if __name__ == '__main__' and sys.argv CLI."
    )

    out = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=system_prompt,
        user_prompt=base_user,
        temperature=0.08,
    )
    ref_py = str(out.get("reference_py") or "").strip() + "\n"
    if len(ref_py) < 200:
        raise RuntimeError("Reference Agent returned empty/insufficient reference.py")
    if "__main__" not in ref_py or "sys.argv" not in ref_py:
        raise RuntimeError("reference.py missing CLI main (if __name__ == '__main__' + sys.argv)")

    solve_sh = (
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        "cp /solution/reference.py /app/deployed_program.py\n"
        "chmod +x /app/deployed_program.py\n"
    )
    return {"reference_py": ref_py, "solve_sh": solve_sh}


def run_main_defective_starter_agent(
    *,
    concept: Dict[str, Any],
    instruction_md: str,
    reference_py: str,
    learned_context: str,
) -> Dict[str, Any]:
    """Step 6: Derive substantial defective starter (<100 diff lines) + public samples."""
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Defect Injection Architect. Derive `deployed_program.py` from `reference.py`.\n"
        "RULES:\n"
        "1) Maintain structural parity with `reference.py` so repairing back to `reference.py` takes STRICTLY < 100 changed lines (target 35-80).\n"
        "2) Inject subtle interacting defects across ALL 4 axes: semantics/tie-breaking, branching/rollback state corruption, "
        "exact rational/canonical serialization, and algorithmic O(N^2)/recursion/memory bottleneck.\n"
        "3) Zero BUG/TODO/FIXME/HACK/DEFECT comments.\n"
        "4) Generate happy-path public `samples` (dict of filename -> JSON string) that do not reveal deep stress invariants.\n"
        "Return ONLY valid JSON: `{\"deployed_program_py\": \"...\", \"samples\": {...}}`."
    )

    user_prompt = (
        f"Concept & Defect Axes:\n{json.dumps(concept, indent=2)}\n\n"
        f"{learned_context}\n\n"
        f"--- INSTRUCTION.MD ---\n{instruction_md[:6500]}\n\n"
        f"--- REFERENCE.PY ({len(reference_py.splitlines())} lines) ---\n{reference_py}"
    )

    out = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=0.15,
    )
    starter_py = strip_leak_comments(str(out.get("deployed_program_py") or ""))
    if len(starter_py.strip()) < 200:
        raise RuntimeError("empty/insufficient deployed_program.py")
    diff_lines = count_changed_lines(starter_py, reference_py)

    if diff_lines >= 95 or diff_lines < 12:
        tighten_prompt = (
            f"Previous diff had {diff_lines} changed lines vs `reference.py`. Adjust so changed lines are strictly between 30 and 82 "
            "(under the 100-line patch budget) while preserving interacting defects across semantics, rollback, serialization, and performance."
        )
        out2 = memory_db.call_llm_json(
            explicit_model=main_model,
            system_prompt=system_prompt,
            user_prompt=user_prompt + "\n\n" + tighten_prompt,
            temperature=0.1,
        )
        cand = strip_leak_comments(str(out2.get("deployed_program_py") or ""))
        if cand.strip():
            starter_py = cand
            diff_lines = count_changed_lines(starter_py, reference_py)
            if isinstance(out2.get("samples"), dict) and out2["samples"]:
                out["samples"] = out2["samples"]

    samples_raw = out.get("samples") if isinstance(out.get("samples"), dict) else {}
    samples: Dict[str, str] = {}
    for fname, content in samples_raw.items():
        safe_name = os.path.basename(str(fname).strip())
        if not safe_name:
            continue
        samples[safe_name] = (
            json.dumps(content, indent=2, sort_keys=True) + "\n"
            if isinstance(content, (dict, list))
            else str(content)
        )

    return {
        "deployed_program_py": starter_py,
        "samples": samples,
        "reference_diff_lines": diff_lines,
    }


def run_independent_test_agent(
    *,
    instruction_md: str,
    sample_names: List[str],
    learned_context: str,
) -> str:
    """
    Steps 7 & 8: Independently build verifier cases + analytical stress cases.
    STRICT ZERO ACCESS to reference.py, solution/, or deployed_program.py.
    """
    # Prefer flash-lite for cases (speed); fall back to TEST_AGENT_MODEL.
    proxy = (_model_for("PROXY_MODELS", "sensenova-6.8-flash-lite").split(",")[0].strip()
             or "sensenova-6.8-flash-lite")
    test_model = proxy if "lite" in proxy or proxy else _model_for("TEST_AGENT_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Independent Verifier & Stress Suite Author. You have ZERO access to reference.py or deployed_program.py.\n"
        "Build `tests/cases.py` (Python 3.11 stdlib only) solely from `instruction.md` exposing:\n"
        "1) `solve_reference_oracle(case_input: dict) -> dict`\n"
        "2) `generate_small_oracle_cases() -> list[dict]` (>=8 small exact cases)\n"
        "3) `generate_semantic_fixtures() -> list[dict]` (edge cases, canonical tie-breakers, error cases)\n"
        "4) `generate_random_cases() -> list[dict]` (>=12 deterministic seeded `random.Random(20261204)` cases)\n"
        "5) `generate_branching_cases() -> list[dict]` (multi-branch rollbacks, reconvergent checkouts)\n"
        "6) `generate_analytical_large_cases() -> list[dict]` (>=4 large exact analytical invariant cases with `expected_output`)\n"
        "7) `generate_performance_stress_cases() -> list[dict]` (>=2 deep iterative stress cases N>=10000 with `max_seconds` and exact `expected_output`)\n"
        "Return ONLY valid JSON: `{\"cases_py\": \"...\"}`."
    )

    # No multi-key race here — step 7 was hanging under nested race load.
    # Single compact call with fewer retries keeps the build moving.
    out = memory_db.call_llm_json(
        explicit_model=test_model,
        system_prompt=system_prompt,
        user_prompt=(
            f"Public sample files: {', '.join(sample_names) or 'none'}\n\n"
            f"{learned_context}\n\n--- INSTRUCTION.MD (SOLE SOURCE OF TRUTH) ---\n{instruction_md}\n\n"
            "Keep cases_py compact but complete (all required generators). JSON only."
        ),
        temperature=0.1,
        max_attempts=3,
    )
    cases_py = str(out.get("cases_py") or "").strip() + "\n"
    if len(cases_py) < 300:
        raise RuntimeError("Independent Verifier Agent returned insufficient cases.py")
    return cases_py


def run_mutation_suite_agent(
    *,
    instruction_md: str,
    reference_py: str,
    deployed_program_py: str,
) -> List[Dict[str, str]]:
    """
    Step 9: Build mutation suite — 3 realistic flawed near-miss solver patches
    (partial edge-case fix, subtle rollback bug, O(N^2)/rational precision flaw)
    that verify.py MUST catch and reject with reward=0.
    """
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Mutation Suite Architect. Generate 3 realistic 'almost-right' mutant implementations "
        "of `deployed_program.py` that a hasty LLM solver might write (< 100 changed lines vs starter):\n"
        "- mutant_partial_semantic: fixes basic cases & samples, misses subtle tie-break or edge case\n"
        "- mutant_rollback_leak: leaves stale secondary index state during nested rollback\n"
        "- mutant_serialization_or_perf: loses exact rational canonical form or stays O(N^2) on stress cases\n"
        "Zero BUG/DEFECT comments. Return ONLY JSON: "
        "`{\"mutants\": [{\"name\": \"...\", \"defect_focus\": \"...\", \"code\": \"...\"}]}`."
    )

    out = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=system_prompt,
        user_prompt=(
            f"--- INSTRUCTION.MD ---\n{instruction_md[:4500]}\n\n"
            f"--- REFERENCE.PY ---\n{reference_py[:7000]}\n\n"
            f"--- DEPLOYED_PROGRAM.PY ---\n{deployed_program_py[:7000]}"
        ),
        temperature=0.2,
    )
    mutants_raw = out.get("mutants") or []
    mutants: List[Dict[str, str]] = []
    for idx, m in enumerate(mutants_raw[:4]):
        if not isinstance(m, dict):
            continue
        code = strip_leak_comments(str(m.get("code") or "").strip())
        if len(code) < 100:
            continue
        mutants.append(
            {
                "name": sanitize_task_name(str(m.get("name") or f"mutant-{idx + 1}")),
                "defect_focus": str(m.get("defect_focus") or "near-miss regression"),
                "code": code,
            }
        )
    return mutants


def run_cross_check_and_verifier_agent(
    *,
    instruction_md: str,
    reference_py: str,
    cases_py: str,
    sample_names: List[str],
    learned_context: str,
) -> Dict[str, str]:
    """Step 10: Integrate schema cleanly & build standalone verify.py + test.sh without importing reference.py."""
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    system_prompt = (
        "You are the Verifier & Schema Integrator Agent.\n"
        "1) Verify `cases.py` input schemas and `solve_reference_oracle` match `instruction.md` and `reference.py`.\n"
        "2) Write `tests/verify.py` (MUST NEVER import `reference.py`!):\n"
        "   - Checks patch budget vs `/tests/original.py.txt` (fails if changed lines >= 100).\n"
        "   - Checks `/app/samples/` presence.\n"
        "   - Loads `/tests/expected_answers.json` and runs `/app/deployed_program.py` via subprocess on every test group.\n"
        "   - Enforces per-case timeout and 256 MiB memory ceiling via `resource.setrlimit` inside `preexec_fn` (graceful fallback if disallowed).\n"
        "   - Prints exact summary lines:\n"
        "     `CHECKS_PASSED=<int>`\n"
        "     `CHECKS_FAILED=<int>`\n"
        "     `PATCH_LINES=<int>`\n"
        "     `FAILED_FAMILIES=<comma-separated from semantic,performance,memory,patch_budget,serialization,rollback or none>`\n"
        "   - Exits 0 ONLY if CHECKS_FAILED == 0 and CHECKS_PASSED > 0.\n"
        "Return ONLY valid JSON: `{\"cases_py\": \"...\", \"verify_py\": \"...\"}`."
    )

    out = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=system_prompt,
        user_prompt=(
            f"Sample files: {', '.join(sample_names)}\n\n{learned_context}\n\n"
            f"--- INSTRUCTION.MD ---\n{instruction_md[:5500]}\n\n"
            f"--- REFERENCE.PY ---\n{reference_py[:7500]}\n\n"
            f"--- CASES.PY ---\n{cases_py[:9000]}"
        ),
        temperature=0.1,
    )

    final_cases_py = str(out.get("cases_py") or cases_py).strip() + "\n"
    verify_py = str(out.get("verify_py") or "").strip() + "\n"
    if len(verify_py) < 250:
        raise RuntimeError("Verifier Integrator returned insufficient verify.py")

    test_sh = (
        "#!/usr/bin/env bash\n"
        "set -uo pipefail\n"
        "mkdir -p /logs/verifier\n"
        "export PYTHONDONTWRITEBYTECODE=1\n"
        "STATUS=1\n"
        "if id -u nobody >/dev/null 2>&1 && [ \"$(id -u)\" = \"0\" ]; then\n"
        "  su -s /bin/sh nobody -c 'PYTHONDONTWRITEBYTECODE=1 python3 /tests/verify.py'\n"
        "  STATUS=$?\n"
        "else\n"
        "  python3 /tests/verify.py\n"
        "  STATUS=$?\n"
        "fi\n"
        "if [ \"$STATUS\" -eq 0 ]; then\n"
        "  echo 1 > /logs/verifier/reward.txt\n"
        "else\n"
        "  echo 0 > /logs/verifier/reward.txt\n"
        "fi\n"
        "exit 0\n"
    )
    return {"cases_py": final_cases_py, "verify_py": verify_py, "test_sh": test_sh}


def _safe_sample_smoke_test(env_dir: Path) -> str:
    deployed = env_dir / "deployed_program.py"
    samples_dir = env_dir / "samples"
    if not deployed.exists():
        return "deployed_program.py missing"
    if not samples_dir.exists():
        return "No samples directory"
    reports: List[str] = []
    for sample_file in sorted(samples_dir.glob("*.json")):
        if "expected" in sample_file.name.lower():
            continue
        try:
            proc = subprocess.run(
                ["python3", "-B", str(deployed), str(sample_file)],
                cwd=str(env_dir),
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            reports.append(
                f"Sample {sample_file.name}: exit={proc.returncode} stdout={proc.stdout[:350]} stderr={proc.stderr[:200]}"
            )
        except Exception as exc:
            reports.append(f"Sample {sample_file.name}: error={exc}")
    return "\n".join(reports) if reports else "No input samples found."


def run_blind_solver_agent(
    *,
    slot: str,
    model_name: str,
    blind_dir: Path,
) -> Dict[str, Any]:
    """Step 15: Isolated Blind Solver (sees ONLY blind-i/instruction.md + blind-i/environment/*)."""
    instr_path = blind_dir / "instruction.md"
    env_dir = blind_dir / "environment"
    deployed_path = env_dir / "deployed_program.py"
    samples_dir = env_dir / "samples"

    instruction_md = instr_path.read_text(encoding="utf-8")
    original_code = deployed_path.read_text(encoding="utf-8")

    sample_snippets: List[str] = []
    if samples_dir.exists():
        for f in sorted(samples_dir.iterdir()):
            if f.is_file():
                sample_snippets.append(f"--- /app/samples/{f.name} ---\n{f.read_text(encoding='utf-8', errors='replace')[:2200]}")

    system_prompt = (
        "You are an isolated Blind Benchmark Solver. You have ONLY `instruction.md`, `/app/deployed_program.py`, and `/app/samples/*`.\n"
        "Repair every defect in `deployed_program.py` while keeping diff lines STRICTLY < 100 vs original.\n"
        "Return ONLY JSON: `{\"diagnosis\": \"...\", \"repaired_code\": \"...\"}`."
    )

    trajectory_parts: List[str] = []
    current_code = original_code
    smoke_output = _safe_sample_smoke_test(env_dir)
    trajectory_parts.append(f"[Initial Sample Smoke]\n{smoke_output}")

    for attempt in range(1, 3):
        out = memory_db.call_llm_json(
            explicit_model=model_name,
            system_prompt=system_prompt,
            user_prompt=(
                f"Attempt {attempt}/2 ({slot})\n\n--- INSTRUCTION.MD ---\n{instruction_md}\n\n"
                + "\n\n".join(sample_snippets[:6])
                + f"\n\n--- SAMPLE SMOKE ---\n{smoke_output}\n\n--- /app/deployed_program.py ---\n{current_code}"
            ),
            temperature=0.2,
        )
        diag = str(out.get("diagnosis") or "")
        proposed = str(out.get("repaired_code") or "").strip()
        if proposed:
            current_code = proposed + "\n"
            deployed_path.write_text(current_code, encoding="utf-8")
        patch_lines = count_changed_lines(original_code, current_code)
        smoke_output = _safe_sample_smoke_test(env_dir)
        trajectory_parts.append(f"[Attempt {attempt} | patch_lines={patch_lines}]\nDiagnosis: {diag}\nSmoke:\n{smoke_output}")
        if patch_lines < 100 and "exit=0" in smoke_output:
            break

    return {
        "slot": slot,
        "model_name": model_name,
        "patch_lines": count_changed_lines(original_code, current_code),
        "repaired_code": current_code,
        "trajectory": "\n\n".join(trajectory_parts),
    }


def run_solver_critic_fixer_team(
    *,
    slot: str,
    model_name: str,
    team_dir: Path,
) -> Dict[str, Any]:
    """
    Step 16: Collaborative Solver -> Critic -> Fixer team inside isolated workspace.
    Tests whether multi-turn adversarial review + surgical refinement defeats the task easily.
    """
    instruction_md = (team_dir / "instruction.md").read_text(encoding="utf-8")
    env_dir = team_dir / "environment"
    deployed_path = env_dir / "deployed_program.py"
    original_code = deployed_path.read_text(encoding="utf-8")
    smoke_0 = _safe_sample_smoke_test(env_dir)

    # Role 1: Initial Solver draft
    solver_out = memory_db.call_llm_json(
        explicit_model=model_name,
        system_prompt=(
            "You are Team Solver. Inspect `instruction.md` and `deployed_program.py` and produce an initial "
            "complete bugfix patch under 100 changed lines. Return JSON: `{\"diagnosis\": \"...\", \"repaired_code\": \"...\"}`."
        ),
        user_prompt=f"--- INSTRUCTION.MD ---\n{instruction_md}\n\n--- SMOKE ---\n{smoke_0}\n\n--- CODE ---\n{original_code}",
        temperature=0.2,
    )
    draft_code = (str(solver_out.get("repaired_code") or original_code).strip()) + "\n"

    # Role 2: Critic reviews draft against EVERY clause in instruction.md
    critic_out = memory_db.call_llm_json(
        explicit_model=model_name,
        system_prompt=(
            "You are Team Critic. Audit the Solver's candidate patch against EVERY edge case, rollback invariant, "
            "exact rational formatting, 256MiB memory ceiling, non-recursive depth, and <100 changed-line budget. "
            "List every remaining bug or regression. Return JSON: `{\"critique\": \"...\", \"missed_defects\": [...]}`."
        ),
        user_prompt=f"--- INSTRUCTION.MD ---\n{instruction_md}\n\n--- ORIGINAL ---\n{original_code[:6000]}\n\n--- SOLVER DRAFT ---\n{draft_code}",
        temperature=0.15,
    )

    # Role 3: Fixer integrates Critic's findings into final patch
    fixer_out = memory_db.call_llm_json(
        explicit_model=model_name,
        system_prompt=(
            "You are Team Fixer. Address ALL defects found by Team Critic in `draft_code` while keeping "
            "unified diff strictly < 100 changed lines vs `original_code`. Return JSON: `{\"final_notes\": \"...\", \"repaired_code\": \"...\"}`."
        ),
        user_prompt=(
            f"--- INSTRUCTION.MD ---\n{instruction_md}\n\n"
            f"--- CRITIC REPORT ---\n{json.dumps(critic_out, indent=2)}\n\n"
            f"--- ORIGINAL CODE ---\n{original_code[:5000]}\n\n"
            f"--- SOLVER DRAFT ---\n{draft_code}"
        ),
        temperature=0.1,
    )
    final_code = (str(fixer_out.get("repaired_code") or draft_code).strip()) + "\n"
    deployed_path.write_text(final_code, encoding="utf-8")
    smoke_final = _safe_sample_smoke_test(env_dir)

    trajectory = (
        f"[Solver Diagnosis] {solver_out.get('diagnosis', '')}\n\n"
        f"[Critic Review] {critic_out.get('critique', '')}\nDefects: {critic_out.get('missed_defects', [])}\n\n"
        f"[Fixer Notes] {fixer_out.get('final_notes', '')}\n[Final Smoke]\n{smoke_final}"
    )
    return {
        "slot": slot,
        "model_name": model_name,
        "patch_lines": count_changed_lines(original_code, final_code),
        "repaired_code": final_code,
        "trajectory": trajectory,
    }


def compute_patch_convergence_and_red_team(
    *,
    instruction_md: str,
    original_code: str,
    blind_patches: List[str],
    expected_defect_axes: List[str],
) -> Dict[str, float]:
    """
    Measure:
      - patch_convergence (0..1): mean pairwise Jaccard similarity of changed line regions across blind solvers
      - red_team_recall (0..1): how accurately a red-team analyst guesses all injected defects from spec+starter alone
    """
    changed_sets: List[set] = []
    for p in blind_patches:
        if not p or p == original_code:
            continue
        diff = difflib.unified_diff(original_code.splitlines(), p.splitlines(), lineterm="", n=0)
        lines = {
            ln[1:].strip()
            for ln in diff
            if ln.startswith(("+", "-")) and not ln.startswith(("+++", "---")) and len(ln.strip()) > 3
        }
        if lines:
            changed_sets.append(lines)

    convergence = 0.0
    if len(changed_sets) >= 2:
        sims: List[float] = []
        for i in range(len(changed_sets)):
            for j in range(i + 1, len(changed_sets)):
                a, b = changed_sets[i], changed_sets[j]
                union = len(a | b)
                sims.append(len(a & b) / union if union else 0.0)
        convergence = round(sum(sims) / len(sims), 3) if sims else 0.0

    # Red-team recall probe (isolated view: only instruction.md + defective starter)
    recall = 0.35
    try:
        main_model = _model_for("MAIN_MODEL", "gpt-4o")
        out = memory_db.call_llm_json(
            explicit_model=main_model,
            system_prompt=(
                "You are a Red-Team Spec & Starter Auditor. Seeing ONLY `instruction.md` and `deployed_program.py`, "
                "estimate what fraction of the intended defects are immediately obvious without deep reasoning, "
                "and list the top defects spotted. Return JSON: `{\"obvious_defect_recall\": 0.45, \"spotted_defects\": [...]}`."
            ),
            user_prompt=(
                f"Target defect axes count: {max(1, len(expected_defect_axes))}\n\n"
                f"--- INSTRUCTION.MD ---\n{instruction_md[:4500]}\n\n"
                f"--- DEPLOYED_PROGRAM.PY ---\n{original_code[:7000]}"
            ),
            temperature=0.1,
        )
        recall = max(0.0, min(1.0, float(out.get("obvious_defect_recall", 0.35))))
    except Exception:
        pass

    return {
        "patch_convergence": round(convergence, 3),
        "red_team_recall": round(recall, 3),
    }


def detect_hardening_symptoms(
    *,
    blind_runs: List[Dict[str, Any]],
    critic_runs: List[Dict[str, Any]],
    patch_convergence: float,
    red_team_recall: float,
    ref_runtime_margin: float,
) -> List[str]:
    symptoms: List[str] = []
    if patch_convergence >= 0.62:
        symptoms.append("High patch convergence")
    if red_team_recall >= 0.70:
        symptoms.append("High red-team recall")
    failed_families = {r.get("failure_family") for r in blind_runs if r.get("reward") == 0}
    if len(failed_families) <= 1 and any(r.get("reward") == 0 for r in blind_runs):
        symptoms.append("All failures on one test/family")
    critic_passes = sum(1 for r in critic_runs if r.get("reward") == 1)
    if critic_passes >= 1:
        symptoms.append("Solver-critic teams pass")
    if ref_runtime_margin < 0.25:
        symptoms.append("Reference near timeout")
    if not symptoms:
        symptoms.append("Elevated preliminary solve rate")
    return symptoms


def run_hardening_agent(
    *,
    concept: Dict[str, Any],
    instruction_md: str,
    reference_py: str,
    deployed_program_py: str,
    blind_runs: List[Dict[str, Any]],
    critic_runs: List[Dict[str, Any]],
    symptoms: List[str],
    learned_context: str,
    version: int,
) -> Dict[str, Any]:
    """
    Step 18: Symptom-Driven Structural Hardening Architect.
    Maps observed symptoms to concrete structural interventions (never single hidden traps).
    """
    main_model = _model_for("MAIN_MODEL", "gpt-4o")

    run_summaries = [
        f"- {r['slot']} ({r['model_name']}): reward={r['reward']}, patch_lines={r['patch_lines']}, "
        f"passed={r['checks_passed']}, failed={r['checks_failed']}, family={r['failure_family']}"
        for r in (blind_runs + critic_runs)
    ]

    system_prompt = (
        "You are the Symptom-Driven Structural Hardening Architect.\n"
        "Map the detected benchmark weaknesses to deep STRUCTURAL interventions:\n"
        "- High patch convergence -> Decouple defect sites across distant subsystems & require multi-site state consistency.\n"
        "- High red-team recall -> Replace obvious naive bugs with non-local cross-invariant interactions.\n"
        "- All failures on one test/family -> Add >= 2 orthogonal difficulty clusters spanning serialization, rollback, semantics, and streaming memory.\n"
        "- Solver-critic teams pass -> Introduce state-dependent coupled invariants and multi-branch reconvergence that superficial critique misses.\n"
        "- Reference near timeout -> Optimize reference core algorithm while increasing scale factor gap vs O(N^2).\n"
        "NEVER add trivial single-test traps; every requirement MUST be stated clearly in public `instruction.md`.\n"
        "Return ONLY valid JSON: "
        "`{\"primary_symptom\": \"...\", \"intervention_type\": \"...\", \"intervention_summary\": \"...\", "
        "\"new_clusters\": [\"...\", \"...\"], \"hardening_feedback\": \"...\", \"pattern_description\": \"...\", \"rule_prompt\": \"...\"}`."
    )

    out = memory_db.call_llm_json(
        explicit_model=main_model,
        system_prompt=system_prompt,
        user_prompt=(
            f"Detected Symptoms: {json.dumps(symptoms)}\n"
            f"Task Concept:\n{json.dumps(concept, indent=2)}\n\n"
            f"{learned_context}\n\n"
            f"--- CALIBRATION & CRITIC-FIXER RUNS ---\n" + "\n".join(run_summaries) + "\n\n"
            f"--- CURRENT INSTRUCTION.MD ---\n{instruction_md[:4500]}"
        ),
        temperature=0.25,
    )

    new_clusters = out.get("new_clusters") or []
    if not isinstance(new_clusters, list):
        new_clusters = [str(new_clusters)]
    new_clusters = [str(c).strip() for c in new_clusters if str(c).strip()]

    return {
        "primary_symptom": str(out.get("primary_symptom") or symptoms[0]),
        "intervention_type": str(out.get("intervention_type") or "multi_cluster_decoupling"),
        "intervention_summary": str(out.get("intervention_summary") or out.get("hardening_feedback") or "")[:600],
        "new_clusters": new_clusters,
        "hardening_feedback": str(out.get("hardening_feedback") or "").strip(),
        "pattern_description": str(out.get("pattern_description") or ""),
        "rule_prompt": str(out.get("rule_prompt") or ""),
    }


def run_readme_agent(
    *,
    task_name: str,
    concept: Dict[str, Any],
    instruction_md: str,
    oracle_run: Dict[str, Any],
    nop_run: Dict[str, Any],
    blind_runs: List[Dict[str, Any]],
    critic_runs: List[Dict[str, Any]],
    proxy_runs: List[Dict[str, Any]],
    mutation_results: List[Dict[str, Any]],
    frozen_hashes: Dict[str, str],
    version: int,
) -> str:
    """Step 19/20: Generate complete README.md with all calibration, critic-fixer, proxy, and mutation evidence."""
    results_lines = [
        f"| `oracle` | reference | {oracle_run.get('reward')} | {oracle_run.get('checks_passed')}/{oracle_run.get('checks_passed', 0) + oracle_run.get('checks_failed', 0)} | {oracle_run.get('patch_lines', 0)} | none |",
        f"| `nop` | baseline | {nop_run.get('reward')} | {nop_run.get('checks_passed')}/{nop_run.get('checks_passed', 0) + nop_run.get('checks_failed', 0)} | 0 | {nop_run.get('failure_family')} |",
    ]
    for r in blind_runs + critic_runs + proxy_runs:
        total = r.get("checks_passed", 0) + r.get("checks_failed", 0)
        results_lines.append(
            f"| `{r.get('slot')}` | `{r.get('model_name')}` | {r.get('reward')} | {r.get('checks_passed')}/{total} | {r.get('patch_lines', 0)} | {r.get('failure_family')} |"
        )
    results_table = "\n".join(results_lines)

    mut_lines = [
        f"- `{m.get('name')}` ({m.get('defect_focus')}): reward={m.get('reward')} ({'KILLED' if m.get('killed') else 'SURVIVED'})"
        for m in mutation_results
    ]
    mut_md = "\n".join(mut_lines) or "- No mutants recorded."
    clusters_md = "\n".join(f"- {c}" for c in (concept.get("difficulty_clusters") or []))
    hashes_md = "\n".join(f"- `{k}`: `{v}`" for k, v in sorted(frozen_hashes.items()))

    return f"""# {task_name} (v{version})

## 1. Overview & Concept Summary
{concept.get('concept_summary', '')}

## 2. Domain & Structural Difficulty Clusters
- **Domain**: `{concept.get('domain', 'Systems')}`
{clusters_md}

## 3. Package Directory Layout
- `instruction.md` — Public task specification, I/O schema, and operational constraints
- `task.toml` — Harbor sandbox manifest (`allow_internet = false`, agent & verifier timeouts)
- `environment/Dockerfile` — Reproducible container environment with verified `tmux`
- `environment/deployed_program.py` — Defective starter program for agent repair
- `environment/samples/` — Public smoke-test samples
- `solution/reference.py` & `solution/solve.sh` — Verified iterative reference solution
- `tests/cases.py`, `tests/expected_answers.json`, `tests/original.py.txt`, `tests/verify.py`, `tests/test.sh` — Independent verifier, analytical large-case oracle, and reward grader

## 4. Constraints, Resource Caps & Patch Budget
- **Memory Limit**: Strictly `< 256 MiB` enforced during verification
- **Patch Budget**: `< 100` changed lines (`+` / `-` lines vs `tests/original.py.txt`)
- **Network Isolation**: `allow_internet = false` configured strictly in `task.toml`

## 5. Mutation Suite & Integrity Manifest (v{version})
{mut_md}

Frozen SHA-256 digests:
{hashes_md}

## 6. Calibration Results (Oracle, NOP, Blind 1–5, Critic-Fixer & Proxy Models)
| Slot | Model | Reward | Checks | Patch Lines | Failure Family |
| :--- | :--- | :---: | :---: | :---: | :--- |
{results_table}

## 7. Reproduction Commands
```bash
harbor run --path tasks/{task_name} --agent oracle
harbor run --path tasks/{task_name} --agent nop
harbor run --path tasks/{task_name} --agent terminus-2 --model gpt-4o
```
"""
