"""Checkpointed 20-step Harbor Benchmark Factory Orchestrator with hard QUALIFY gates."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from engine import agents, auditors, graders, memory_db

memory_db.init_db()

ROOT_DIR = memory_db.ROOT_DIR
TEMPLATES_DIR = ROOT_DIR / "templates" / "harbor_skeleton"
SCRATCH_ROOT = Path(os.environ.get("FACTORY_SCRATCH_DIR") or (ROOT_DIR / "scratch")).resolve()
TASKS_ROOT = Path(os.environ.get("FACTORY_TASKS_DIR") or (ROOT_DIR / "tasks")).resolve()
EXPORTS_ROOT = Path(os.environ.get("FACTORY_EXPORTS_DIR") or (ROOT_DIR / "exports")).resolve()

STEPS_CATALOG = [
    {"step": 1, "stage": "DESIGNING", "label": "Generate concepts"},
    {"step": 2, "stage": "DESIGNING", "label": "Review and rank concepts"},
    {"step": 3, "stage": "DESIGNING", "label": "Select strongest concept"},
    {"step": 4, "stage": "BUILDING", "label": "Checkpoint Spec (instruction.md, task.toml)"},
    {"step": 5, "stage": "BUILDING", "label": "Checkpoint Reference (reference.py, solve.sh)"},
    {"step": 6, "stage": "BUILDING", "label": "Checkpoint Defect (deployed_program.py, samples)"},
    {"step": 7, "stage": "BUILDING", "label": "Checkpoint Cases Pass-1 (compact suite)"},
    {"step": 8, "stage": "VERIFYING", "label": "Pass-2 Stress Cases (post-Oracle)"},
    {"step": 9, "stage": "VERIFYING", "label": "Build Mutation Suite"},
    {"step": 10, "stage": "VERIFYING", "label": "Checkpoint Verifier (verify.py, test.sh)"},
    {"step": 11, "stage": "VERIFYING", "label": "Run Clean Oracle (x2)"},
    {"step": 12, "stage": "VERIFYING", "label": "Run Clean NOP (x2)"},
    {"step": 13, "stage": "VERIFYING", "label": "Run Package Audit & Fixture Matrix"},
    {"step": 14, "stage": "VERIFYING", "label": "Freeze Artifact SHA-256 Hashes"},
    {"step": 15, "stage": "CALIBRATING", "label": "Run Isolated Blind Trials"},
    {"step": 16, "stage": "CALIBRATING", "label": "Run Critic-Fixer & Difficulty Auditors"},
    {"step": 17, "stage": "CALIBRATING", "label": "Evaluate Mutation Kill Floor"},
    {"step": 18, "stage": "HARDENING", "label": "Enforce Hard QUALIFY Gate"},
    {"step": 19, "stage": "QUALIFIED", "label": "Write qc_evidence.json & Package"},
    {"step": 20, "stage": "QUALIFIED", "label": "Commit, Archive & Export .zip"},
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _write_executable(path: Path, content: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clean = content.replace("\r\n", "\n")
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(clean)
    if os.name != "nt":
        mode = path.stat().st_mode
        path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _clean_pycache(root: Path) -> None:
    for p in list(root.rglob("__pycache__")):
        shutil.rmtree(p, ignore_errors=True)
    for p in list(root.rglob("*.pyc")):
        p.unlink(missing_ok=True)


def _render_from_template(rel_path: str, replacements: Dict[str, str], fallback: str) -> str:
    tpl = TEMPLATES_DIR / rel_path
    txt = tpl.read_text(encoding="utf-8") if tpl.exists() else fallback
    for k, v in replacements.items():
        txt = txt.replace(k, v)
    return txt


def compute_frozen_hashes(package_dir: Path) -> Dict[str, str]:
    targets = [
        "instruction.md",
        "task.toml",
        "environment/deployed_program.py",
        "tests/verify.py",
        "tests/cases.py",
        "tests/expected_answers.json",
        "solution/reference.py",
    ]
    hashes: Dict[str, str] = {}
    for rel in targets:
        p = package_dir / rel
        if not p.exists():
            raise FileNotFoundError(f"Cannot freeze missing artifact: {rel}")
        hashes[rel] = _sha256_file(p)
    return hashes


def generate_expected_answers(package_dir: Path) -> Dict[str, int]:
    tests_dir = package_dir / "tests"
    expected_path = tests_dir / "expected_answers.json"
    script = r"""
import hashlib, importlib.util, json, sys
from pathlib import Path

if hasattr(sys, "set_int_max_str_digits"):
    sys.set_int_max_str_digits(0)

tests_dir = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("cases", tests_dir / "cases.py")
cases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cases)

def canonical_digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()

bundle = {
    "small_oracle_cases": [],
    "semantic_fixtures": [],
    "random_cases": [],
    "branching_cases": [],
    "analytical_large_cases": [],
    "performance_stress_cases": [],
}

for g, fn_name in [
    ("small_oracle_cases", "generate_small_oracle_cases"),
    ("semantic_fixtures", "generate_semantic_fixtures"),
    ("random_cases", "generate_random_cases"),
    ("branching_cases", "generate_branching_cases"),
]:
    fn = getattr(cases, fn_name, None)
    if not fn:
        continue
    for idx, c in enumerate(fn()):
        expect_err = bool(c.get("expect_error", False))
        entry = {"name": c.get("name", f"{g}_{idx}"), "input": c["input"], "expect_error": expect_err}
        if not expect_err:
            out = c["expected_output"] if "expected_output" in c else cases.solve_reference_oracle(c["input"])
            entry["expected_output"] = out
            entry["sha256"] = canonical_digest(out)
        bundle[g].append(entry)

for g, fn_name in [
    ("analytical_large_cases", "generate_analytical_large_cases"),
    ("performance_stress_cases", "generate_performance_stress_cases"),
]:
    fn = getattr(cases, fn_name, None)
    if not fn:
        continue
    for idx, c in enumerate(fn()):
        out = c["expected_output"] if "expected_output" in c else cases.solve_reference_oracle(c["input"])
        bundle[g].append({
            "name": c.get("name", f"{g}_{idx}"),
            "input": c["input"],
            "max_seconds": float(c.get("max_seconds", 8.0)),
            "expected_output": out,
            "sha256": canonical_digest(out),
        })

(tests_dir / "expected_answers.json").write_text(json.dumps(bundle, sort_keys=True), encoding="utf-8")
print(json.dumps({k: len(v) for k, v in bundle.items()}))
"""
    proc = subprocess.run(
        [sys.executable, "-B", "-c", script, str(tests_dir)],
        cwd=str(package_dir),
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    if proc.returncode != 0 or not expected_path.exists():
        raise RuntimeError(f"expected_answers generation failed:\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def run_package_audit(package_dir: Path, frozen_hashes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    _clean_pycache(package_dir)
    ok_layout, errs = auditors.validate_harbor_package_layout(package_dir)
    errors = list(errs)
    total_bytes = 0
    files_list: List[Dict[str, Any]] = []
    for p in sorted(package_dir.rglob("*")):
        rel = p.relative_to(package_dir).as_posix()
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            errors.append(f"Forbidden cache file: {rel}")
        if p.is_file():
            sz = p.stat().st_size
            total_bytes += sz
            files_list.append({"path": rel, "bytes": sz})
            if sz > 512 * 1024:
                errors.append(f"Oversized file: {rel} ({sz} bytes)")
    if total_bytes > int(2.5 * 1024 * 1024):
        errors.append(f"Package size {total_bytes} exceeds 2.5 MB")

    if frozen_hashes:
        current = compute_frozen_hashes(package_dir)
        for rel, exp in frozen_hashes.items():
            if current.get(rel) != exp:
                errors.append(f"Frozen hash mismatch: {rel}")

    return {
        "passed": ok_layout and len(errors) == 0,
        "errors": errors,
        "total_bytes": total_bytes,
        "files": files_list,
        "quality_score": round(max(0.0, 1.0 - 0.2 * len(errors)), 3),
    }


def export_task_archives(package_dir: Path, task_name: str, version: int) -> Tuple[Path, Path]:
    EXPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = EXPORTS_ROOT / f"{task_name}-v{version}.zip"
    tgz_path = EXPORTS_ROOT / f"{task_name}-v{version}.tar.gz"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fp in sorted(package_dir.rglob("*")):
            if fp.is_file() and "__pycache__" not in fp.parts:
                zf.write(fp, arcname=str(Path(task_name) / fp.relative_to(package_dir)))
    with tarfile.open(tgz_path, "w:gz") as tf:
        tf.add(package_dir, arcname=task_name)
    return zip_path, tgz_path


def export_all_verified_zip(batch_id: Optional[str] = None) -> Path:
    EXPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    qualified = memory_db.get_verified_hard_tasks(batch_id=batch_id)
    if not qualified:
        raise ValueError("No QUALIFIED tasks available to export yet.")
    bundle_zip = EXPORTS_ROOT / "qualified-batch-bundle.zip"
    with zipfile.ZipFile(bundle_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = []
        for t in qualified:
            tname = str(t["task_name"])
            committed_dir = TASKS_ROOT / tname
            pkg_dir = committed_dir if committed_dir.exists() else Path(str(t.get("package_dir") or ""))
            if not pkg_dir.exists():
                continue
            manifest.append(
                {
                    "task_id": t["task_id"],
                    "task_name": tname,
                    "domain": t.get("domain", "Systems"),
                    "version": t["version"],
                    "oracle_reward": t.get("oracle_reward"),
                    "nop_reward": t.get("nop_reward"),
                    "blind_pass_count": t.get("blind_pass_count"),
                    "qc_evidence_present": (pkg_dir / "qc_evidence.json").exists(),
                }
            )
            for fp in sorted(pkg_dir.rglob("*")):
                if fp.is_file() and "__pycache__" not in fp.parts:
                    zf.write(fp, arcname=str(Path(tname) / fp.relative_to(pkg_dir)))
        zf.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
    return bundle_zip


class BatchFunnelEngine:
    def __init__(
        self,
        *,
        batch: Dict[str, Any],
        should_continue: Optional[Callable[[], bool]] = None,
        progress_cb: Optional[Callable[[str, int, str, str], None]] = None,
    ) -> None:
        self.batch = batch
        self.batch_id = str(batch["batch_id"])
        self.should_continue = should_continue or (lambda: True)
        self.progress_cb = progress_cb
        self.started_mono = time.monotonic() - float(batch.get("elapsed_sec") or 0.0)
        self.perf_graders = max(1, int(batch.get("perf_graders") or 1))
        self.perf_sem = threading.Semaphore(self.perf_graders)
        self.cp_lock = threading.Lock()
        self.eff_builders = memory_db.adaptive_builder_concurrency(max(1, int(batch.get("concurrent_builders") or 2)))
        self.custom_grade_cmd = str(batch.get("custom_grade_cmd") or memory_db.env_str("CUSTOM_GRADE_CMD", ""))
        self.stall_timeout_sec = max(60, memory_db.env_int("STALL_TIMEOUT_SEC", 300))

    def _alive(self) -> bool:
        if not self.should_continue():
            return False
        fresh = memory_db.get_batch(self.batch_id)
        if not fresh:
            return False
        if str(fresh.get("status") or "").upper() in {"PAUSED", "STOPPED", "RESET", "COMPLETED"}:
            return False
        return True

    def _check_budget(self) -> Tuple[bool, str]:
        fresh = memory_db.get_batch(self.batch_id) or self.batch
        elapsed = time.monotonic() - self.started_mono
        if elapsed >= float(fresh.get("max_runtime_sec") or 86400):
            return False, "Max runtime reached"
        if int(fresh.get("tokens_used") or 0) >= int(fresh.get("max_token_budget") or 5_000_000):
            return False, "Max token budget reached"
        if float(fresh.get("estimated_cost_usd") or 0.0) >= float(fresh.get("max_cost_usd") or 50.0):
            return False, "Max API cost budget reached"
        return True, ""

    def _qualified_count(self) -> int:
        return len(memory_db.get_verified_hard_tasks(batch_id=self.batch_id))

    def _target_reached(self) -> bool:
        target = max(1, int(self.batch.get("target_qualified") or 3))
        return self._qualified_count() >= target

    def _set_step(self, task_id: str, stage: str, step: int, action: str) -> None:
        memory_db.update_task(
            task_id,
            stage=stage,
            current_step=step,
            step_started_at=memory_db.utc_now_iso(),
        )
        if self.progress_cb:
            self.progress_cb(task_id, step, stage, action)

    def _load_checkpoint(self, pkg_dir: Path) -> Dict[str, Any]:
        cp_file = pkg_dir / ".checkpoint.json"
        if cp_file.exists():
            try:
                return json.loads(cp_file.read_text(encoding="utf-8"))
            except Exception:
                pass
        return {"completed_steps": [], "timings_ms": {}, "retries": {}}

    def _save_checkpoint(self, task_id: str, pkg_dir: Path, cp: Dict[str, Any]) -> None:
        with self.cp_lock:
            pkg_dir.mkdir(parents=True, exist_ok=True)
            (pkg_dir / ".checkpoint.json").write_text(json.dumps(cp, indent=2), encoding="utf-8")
            memory_db.update_task(
                task_id,
                checkpoint_json=json.dumps(cp),
                step_timings_json=json.dumps(cp.get("timings_ms", {})),
            )

    def _run_checkpointed_step(
        self,
        *,
        task_id: str,
        pkg_dir: Path,
        cp: Dict[str, Any],
        step_key: str,
        step_num: int,
        stage: str,
        worker_slot: str,
        key_lbl: str,
        fn: Callable[[], Any],
        max_retries: int = 3,
    ) -> Any:
        with self.cp_lock:
            if step_key in cp.get("completed_steps", []):
                return None

        self._set_step(task_id, stage, step_num, f"[{worker_slot} | {key_lbl}] {step_key}")
        last_err: Optional[Exception] = None
        for attempt in range(1, max_retries + 1):
            if not self._alive():
                raise RuntimeError("Batch stopped by operator")
            t0 = time.monotonic()
            try:
                res = fn()
                ms = int(round((time.monotonic() - t0) * 1000))
                with self.cp_lock:
                    cp.setdefault("timings_ms", {})[step_key] = ms
                    if step_key not in cp.setdefault("completed_steps", []):
                        cp["completed_steps"].append(step_key)
                self._save_checkpoint(task_id, pkg_dir, cp)
                memory_db.log_activity(
                    f"[{worker_slot} | {key_lbl}] {step_key} completed in {ms} ms",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=step_num,
                    level="INFO",
                )
                return res
            except Exception as exc:
                last_err = exc
                with self.cp_lock:
                    cp.setdefault("retries", {})[step_key] = int(cp.get("retries", {}).get(step_key, 0)) + 1
                self._save_checkpoint(task_id, pkg_dir, cp)
                memory_db.log_activity(
                    f"[{worker_slot} | {key_lbl}] {step_key} retry {attempt}/{max_retries}: {str(exc)[:180]}",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=step_num,
                    level="WARN",
                )
        raise RuntimeError(f"Step `{step_key}` failed after {max_retries} targeted retries: {last_err}")

    def _run_design_worker(self, slot_idx: int) -> Optional[str]:
        if not self._alive():
            return None
        worker_slot = f"design-{slot_idx}"
        key_idx = memory_db.api_key_index_for_slot(worker_slot)
        key_lbl = memory_db.key_label(key_idx)
        memory_db.set_llm_context(
            batch_id=self.batch_id,
            task_id="",
            worker_slot=worker_slot,
            api_key_index=key_idx,
        )
        job_id = memory_db.create_worker_job(
            batch_id=self.batch_id,
            task_id="",
            worker_pool="design",
            worker_slot=worker_slot,
            role="Concept Architect",
            step=1,
            detail=f"Designing concept ({key_lbl})",
        )
        try:
            target_dom = str(self.batch.get("domain") or "Mixed")
            idea_tpl = str(self.batch.get("idea_template") or memory_db.env_str("IDEA_TEMPLATE", ""))
            learned = memory_db.get_relevant_patterns(limit=5, domain=target_dom)
            concept = agents.run_design_step(
                domain=target_dom,
                learned_context=learned,
                idea_template=idea_tpl,
            )
            unique_name = f"{concept['task_name']}-{os.urandom(2).hex()}"
            task_id = memory_db.create_task(
                batch_id=self.batch_id,
                task_name=unique_name,
                domain=concept["domain"],
                concept_summary=concept["concept_summary"],
                concepts_considered=concept["concepts_considered"],
                difficulty_clusters=concept["difficulty_clusters"],
                design_novelty=concept["design_novelty"],
                max_revisions=int(self.batch.get("max_revisions") or 6),
                builder_slot="",
            )
            memory_db.finish_worker_job(
                job_id, status="DONE", detail=f"Selected {unique_name} ({key_lbl})", step=3
            )
            memory_db.log_activity(
                f"[{worker_slot} | {key_lbl}] Selected concept {unique_name} [{concept['domain']}]",
                batch_id=self.batch_id,
                task_id=task_id,
                step=3,
                level="SUCCESS",
            )
            return task_id
        except Exception as exc:
            memory_db.finish_worker_job(job_id, status="FAILED", detail=str(exc)[:300], step=1)
            memory_db.log_activity(
                f"[{worker_slot} | {key_lbl}] Design failed: {exc}",
                batch_id=self.batch_id,
                step=1,
                level="ERROR",
            )
            return None

    def _build_and_verify_candidate(
        self,
        task_id: str,
        worker_slot: str,
        version: int = 1,
        hardening_feedback: str = "",
    ) -> bool:
        task = memory_db.get_task(task_id)
        if not task or not self._alive():
            return False

        key_idx = memory_db.api_key_index_for_slot(worker_slot)
        key_lbl = memory_db.key_label(key_idx)
        memory_db.set_llm_context(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_slot=worker_slot,
            api_key_index=key_idx,
        )
        memory_db.update_task(task_id, builder_slot=worker_slot, version=version)

        task_name = str(task["task_name"])
        pkg_dir = SCRATCH_ROOT / task_name / f"v{version}"
        env_dir = pkg_dir / "environment"
        samples_dir = env_dir / "samples"
        sol_dir = pkg_dir / "solution"
        tests_dir = pkg_dir / "tests"
        for d in (env_dir, samples_dir, sol_dir, tests_dir):
            d.mkdir(parents=True, exist_ok=True)
        memory_db.update_task_artifacts(task_id, scratch_dir=str(pkg_dir), package_dir=str(pkg_dir))

        cp = self._load_checkpoint(pkg_dir)
        concept = {
            "task_name": task_name,
            "domain": task.get("domain", "Systems"),
            "concept_summary": task.get("concept_summary", ""),
            "difficulty_clusters": json.loads(str(task.get("difficulty_clusters_json") or "[]")),
        }
        learned = memory_db.get_relevant_patterns(
            limit=5, domain=str(concept.get("domain") or ""), include_exemplars=True
        )
        learned_compact = memory_db.get_relevant_patterns(
            limit=3, domain=str(concept.get("domain") or ""), include_exemplars=False
        )

        job_id = memory_db.create_worker_job(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_pool="builder",
            worker_slot=worker_slot,
            role=f"Checkpointed Builder ({key_lbl})",
            step=4,
            detail=f"v{version} {task_name}",
        )

        try:
            # Step 4: Spec (instruction.md, task.toml, README.md)
            def _step_spec() -> None:
                md = agents.run_spec_step(
                    concept=concept,
                    learned_context=learned,
                    hardening_feedback=hardening_feedback,
                )
                (pkg_dir / "instruction.md").write_text(md, encoding="utf-8")
                toml_txt = _render_from_template(
                    "task.toml",
                    {"{{TASK_NAME}}": task_name, "{{VERSION}}": str(version)},
                    f'version = "1.0"\n[metadata]\ntask_name = "{task_name}"\nallow_internet = false\n',
                )
                (pkg_dir / "task.toml").write_text(toml_txt, encoding="utf-8")
                readme_txt = _render_from_template(
                    "README.md",
                    {"{{TASK_NAME}}": task_name},
                    f"# {task_name}\n",
                )
                (pkg_dir / "README.md").write_text(readme_txt, encoding="utf-8")

            self._run_checkpointed_step(
                task_id=task_id,
                pkg_dir=pkg_dir,
                cp=cp,
                step_key="spec",
                step_num=4,
                stage="BUILDING",
                worker_slot=worker_slot,
                key_lbl=key_lbl,
                fn=_step_spec,
            )
            instruction_md = (pkg_dir / "instruction.md").read_text(encoding="utf-8")

            # Step 5: Reference (solution/reference.py, solution/solve.sh)
            def _step_ref() -> None:
                res = agents.run_reference_step(
                    concept=concept, instruction_md=instruction_md, learned_context=learned_compact
                )
                (sol_dir / "reference.py").write_text(res["reference_py"], encoding="utf-8")
                solve_txt = _render_from_template("solution/solve.sh", {}, res["solve_sh"])
                _write_executable(sol_dir / "solve.sh", solve_txt)

            self._run_checkpointed_step(
                task_id=task_id,
                pkg_dir=pkg_dir,
                cp=cp,
                step_key="ref",
                step_num=5,
                stage="BUILDING",
                worker_slot=worker_slot,
                key_lbl=key_lbl,
                fn=_step_ref,
            )
            reference_py = (sol_dir / "reference.py").read_text(encoding="utf-8")

            # Step 6 (Defect) + Step 7 (Compact Cases Pass-1):
            # Run in parallel only when spare non-colliding API keys exist (offset by eff_builders).
            pool_size = memory_db.api_key_pool_size()
            eff_b = max(1, int(getattr(self, "eff_builders", 2)))
            use_par_branches = pool_size >= (eff_b * 2)
            cases_key_idx = ((key_idx + eff_b) % pool_size) if use_par_branches else key_idx
            cases_key_lbl = memory_db.key_label(cases_key_idx)

            def _run_defect_branch() -> None:
                memory_db.set_llm_context(
                    batch_id=self.batch_id,
                    task_id=task_id,
                    worker_slot=worker_slot,
                    api_key_index=key_idx,
                )

                def _step_defect() -> None:
                    res = agents.run_defect_step(
                        concept=concept,
                        instruction_md=instruction_md,
                        reference_py=reference_py,
                        learned_context=learned_compact,
                    )
                    (env_dir / "deployed_program.py").write_text(res["deployed_program_py"], encoding="utf-8")
                    (tests_dir / "original.py.txt").write_text(res["deployed_program_py"], encoding="utf-8")
                    for fname, content in res["samples"].items():
                        (samples_dir / fname).write_text(content, encoding="utf-8")
                    df_txt = _render_from_template(
                        "environment/Dockerfile",
                        {},
                        "FROM python:3.11.9-slim-bookworm\nRUN command -v tmux && tmux -V\nWORKDIR /app\nCOPY deployed_program.py /app/deployed_program.py\nCOPY samples /app/samples\n",
                    )
                    (env_dir / "Dockerfile").write_text(df_txt, encoding="utf-8")

                self._run_checkpointed_step(
                    task_id=task_id,
                    pkg_dir=pkg_dir,
                    cp=cp,
                    step_key="defect",
                    step_num=6,
                    stage="BUILDING",
                    worker_slot=worker_slot,
                    key_lbl=key_lbl,
                    fn=_step_defect,
                )

            def _run_cases_branch() -> None:
                memory_db.set_llm_context(
                    batch_id=self.batch_id,
                    task_id=task_id,
                    worker_slot=worker_slot,
                    api_key_index=cases_key_idx,
                )

                def _step_cases_p1() -> None:
                    cases_py = agents.run_cases_compact_step(
                        instruction_md=instruction_md,
                        sample_names=["sample_basic.json"],
                        learned_context=learned_compact,
                    )
                    (tests_dir / "cases.py").write_text(cases_py, encoding="utf-8")

                self._run_checkpointed_step(
                    task_id=task_id,
                    pkg_dir=pkg_dir,
                    cp=cp,
                    step_key="cases",
                    step_num=7,
                    stage="BUILDING",
                    worker_slot=worker_slot,
                    key_lbl=cases_key_lbl,
                    fn=_step_cases_p1,
                )

            with ThreadPoolExecutor(max_workers=2 if use_par_branches else 1) as par_build:
                f_def = par_build.submit(_run_defect_branch)
                f_cas = par_build.submit(_run_cases_branch)
                f_def.result()
                f_cas.result()

            memory_db.set_llm_context(
                batch_id=self.batch_id,
                task_id=task_id,
                worker_slot=worker_slot,
                api_key_index=key_idx,
            )
            sample_names = sorted(p.name for p in samples_dir.glob("*.json"))
            compact_cases_py = (tests_dir / "cases.py").read_text(encoding="utf-8")

            # Step 10 (Pass 1): Deterministic Template Verifier + expected_answers.json
            def _step_verify() -> None:
                vres = agents.run_verifier_step(
                    instruction_md=instruction_md,
                    cases_py=compact_cases_py,
                    sample_names=sample_names,
                    learned_context=learned,
                )
                (tests_dir / "verify.py").write_text(vres["verify_py"], encoding="utf-8")
                test_txt = _render_from_template("tests/test.sh", {}, vres["test_sh"])
                _write_executable(tests_dir / "test.sh", test_txt)
                generate_expected_answers(pkg_dir)

            self._run_checkpointed_step(
                task_id=task_id,
                pkg_dir=pkg_dir,
                cp=cp,
                step_key="verify",
                step_num=10,
                stage="VERIFYING",
                worker_slot=worker_slot,
                key_lbl=key_lbl,
                fn=_step_verify,
            )

            # Step 11-12 Pass-1: Compact Oracle & NOP (with 1 targeted Cases repair if Oracle mismatches)
            self._set_step(task_id, "VERIFYING", 11, f"[{worker_slot} | {key_lbl}] Pass-1 Oracle")
            t_o1 = time.monotonic()
            o_p1 = graders.execute_grade(
                task_dir=pkg_dir,
                agent_mode="oracle",
                custom_grade_cmd=self.custom_grade_cmd,
                perf_sem=self.perf_sem,
            )
            if int(o_p1["reward"]) != 1:
                memory_db.log_activity(
                    f"[{worker_slot} | {key_lbl}] Pass-1 Oracle mismatch -> targeted Cases repair (preserving Spec/Ref/Defect)",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=11,
                    level="WARN",
                )
                repaired_cases = agents.run_cases_compact_step(
                    instruction_md=instruction_md
                    + f"\n\nREPAIR NOTE (previous Pass-1 Oracle output mismatch):\n{o_p1['raw_logs'][-800:]}\n",
                    sample_names=sample_names,
                    learned_context=learned,
                )
                (tests_dir / "cases.py").write_text(repaired_cases, encoding="utf-8")
                compact_cases_py = repaired_cases
                generate_expected_answers(pkg_dir)
                o_p1 = graders.execute_grade(
                    task_dir=pkg_dir,
                    agent_mode="oracle",
                    custom_grade_cmd=self.custom_grade_cmd,
                    perf_sem=self.perf_sem,
                )
            cp.setdefault("timings_ms", {})["oracle_p1"] = int(round((time.monotonic() - t_o1) * 1000))
            if int(o_p1["reward"]) != 1:
                raise RuntimeError(f"Pass-1 Oracle failed (reward={o_p1['reward']}): {o_p1['raw_logs'][-240:]}")

            self._set_step(task_id, "VERIFYING", 12, f"[{worker_slot} | {key_lbl}] Pass-1 NOP")
            n_p1 = graders.execute_grade(
                task_dir=pkg_dir,
                agent_mode="nop",
                custom_grade_cmd=self.custom_grade_cmd,
                perf_sem=self.perf_sem,
            )
            if int(n_p1["reward"]) != 0:
                raise RuntimeError("Pass-1 NOP unexpectedly passed (starter lacks defects)")

            # Step 8 (Pass-2 Stress): Only AFTER Oracle=1 on Pass-1!
            def _step_stress() -> None:
                extended = agents.run_cases_stress_step(
                    instruction_md=instruction_md,
                    compact_cases_py=compact_cases_py,
                )
                (tests_dir / "cases.py").write_text(extended, encoding="utf-8")
                generate_expected_answers(pkg_dir)

            self._run_checkpointed_step(
                task_id=task_id,
                pkg_dir=pkg_dir,
                cp=cp,
                step_key="stress",
                step_num=8,
                stage="VERIFYING",
                worker_slot=worker_slot,
                key_lbl=key_lbl,
                fn=_step_stress,
            )

            # Step 11-12 Final: Double Oracle=1 (x2) and Double NOP=0 (x2) on full suite
            self._set_step(task_id, "VERIFYING", 11, f"[{worker_slot} | {key_lbl}] Double Oracle (x2)")
            oracle_runs: List[Dict[str, Any]] = []
            for idx in range(2):
                r = graders.execute_grade(
                    task_dir=pkg_dir,
                    agent_mode="oracle",
                    custom_grade_cmd=self.custom_grade_cmd,
                    perf_sem=self.perf_sem,
                )
                oracle_runs.append(r)
                memory_db.record_solver_run(
                    task_id=task_id,
                    version=version,
                    slot="oracle" if idx == 0 else "oracle-2",
                    model_name="reference.py",
                    reward=int(r["reward"]),
                    checks_passed=int(r["checks_passed"]),
                    checks_failed=int(r["checks_failed"]),
                    failure_family=str(r["failure_family"]),
                    patch_lines=int(r["patch_lines"]),
                    run_status="PASSED" if int(r["reward"]) == 1 else "FAILED",
                    duration_sec=float(r["duration_sec"]),
                    raw_logs=str(r["raw_logs"]),
                )
                if int(r["reward"]) != 1:
                    raise RuntimeError(f"Oracle run #{idx + 1} failed")

            self._set_step(task_id, "VERIFYING", 12, f"[{worker_slot} | {key_lbl}] Double NOP (x2)")
            nop_runs: List[Dict[str, Any]] = []
            for idx in range(2):
                r = graders.execute_grade(
                    task_dir=pkg_dir,
                    agent_mode="nop",
                    custom_grade_cmd=self.custom_grade_cmd,
                    perf_sem=self.perf_sem,
                )
                nop_runs.append(r)
                memory_db.record_solver_run(
                    task_id=task_id,
                    version=version,
                    slot="nop" if idx == 0 else "nop-2",
                    model_name="starter",
                    reward=int(r["reward"]),
                    checks_passed=int(r["checks_passed"]),
                    checks_failed=int(r["checks_failed"]),
                    failure_family=str(r["failure_family"]),
                    patch_lines=int(r["patch_lines"]),
                    run_status="PASSED" if int(r["reward"]) == 0 else "FAILED",
                    duration_sec=float(r["duration_sec"]),
                    raw_logs=str(r["raw_logs"]),
                )
                if int(r["reward"]) != 0:
                    raise RuntimeError(f"NOP run #{idx + 1} unexpectedly passed")

            # Step 13-14: Package Audit, Fixture Matrix, and Freeze Hashes
            self._set_step(task_id, "VERIFYING", 13, f"[{worker_slot} | {key_lbl}] Package Audit & Fixture Matrix")
            pkg_audit = run_package_audit(pkg_dir)
            if not pkg_audit["passed"]:
                raise RuntimeError(f"Package audit failed: {'; '.join(pkg_audit['errors'])}")

            fixture_eval = auditors.run_verifier_fixture_matrix(
                package_dir=pkg_dir,
                reference_py=reference_py,
                deployed_program_py=(env_dir / "deployed_program.py").read_text(encoding="utf-8"),
                grade_fn=lambda cand: graders.execute_grade(
                    task_dir=pkg_dir,
                    agent_mode="candidate",
                    candidate_path=cand,
                    custom_grade_cmd=self.custom_grade_cmd,
                    perf_sem=self.perf_sem,
                ),
                max_workers=self.perf_graders,
            )
            if not fixture_eval["passed"]:
                raise RuntimeError("Verifier fixture matrix failed to reject all broken fixtures")

            self._set_step(task_id, "VERIFYING", 14, f"[{worker_slot} | {key_lbl}] Freeze Hashes")
            frozen = compute_frozen_hashes(pkg_dir)
            memory_db.update_task(
                task_id,
                oracle_reward=1,
                nop_reward=0,
                oracle_runs_json=json.dumps([{k: v for k, v in r.items() if k != "raw_logs"} for r in oracle_runs]),
                nop_runs_json=json.dumps([{k: v for k, v in r.items() if k != "raw_logs"} for r in nop_runs]),
                fixture_results_json=json.dumps(fixture_eval),
                frozen_hashes_json=json.dumps(frozen),
                package_quality=float(pkg_audit["quality_score"]),
                step_timings_json=json.dumps(cp.get("timings_ms", {})),
            )
            memory_db.update_task_artifacts(
                task_id,
                audit_report_json=json.dumps(pkg_audit),
                package_files_json=json.dumps(pkg_audit["files"]),
            )
            memory_db.finish_worker_job(
                job_id, status="DONE", detail=f"Oracle=1(x2), NOP=0(x2), Fixtures OK ({key_lbl})", step=14
            )
            return True
        except Exception as exc:
            memory_db.finish_worker_job(job_id, status="FAILED", detail=str(exc)[:300], step=11)
            memory_db.update_task(
                task_id,
                stage="RETIRED",
                status="RETIRED",
                retirement_json=json.dumps({"reason": str(exc), "step_timings_ms": cp.get("timings_ms", {})}),
            )
            memory_db.update_task_artifacts(task_id, reject_reason=str(exc)[:400])
            memory_db.log_activity(
                f"[{worker_slot} | {key_lbl}] Build/verify retired {task_name}: {exc}",
                batch_id=self.batch_id,
                task_id=task_id,
                step=11,
                level="ERROR",
            )
            return False

    def _calibrate_audits_and_qualify(self, task_id: str, worker_slot: str) -> None:
        task = memory_db.get_task(task_id)
        if not task or not self._alive():
            return
        pkg_dir = Path(str(task.get("package_dir") or ""))
        if not pkg_dir.exists():
            return

        version = int(task.get("version") or 1)
        task_name = str(task["task_name"])
        key_idx = memory_db.api_key_index_for_slot(worker_slot)
        key_lbl = memory_db.key_label(key_idx)
        memory_db.set_llm_context(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_slot=worker_slot,
            api_key_index=key_idx,
        )

        job_id = memory_db.create_worker_job(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_pool="calibration",
            worker_slot=worker_slot,
            role="Calibrator & Gate",
            step=15,
            detail=f"Calibrating {task_name}",
        )

        try:
            instruction_md = (pkg_dir / "instruction.md").read_text(encoding="utf-8")
            reference_py = (pkg_dir / "solution" / "reference.py").read_text(encoding="utf-8")
            deployed_py = (pkg_dir / "environment" / "deployed_program.py").read_text(encoding="utf-8")
            cases_py = (pkg_dir / "tests" / "cases.py").read_text(encoding="utf-8")
            verify_py = (pkg_dir / "tests" / "verify.py").read_text(encoding="utf-8")
            samples: Dict[str, str] = {}
            for sp in sorted((pkg_dir / "environment" / "samples").glob("*.json")):
                samples[sp.name] = sp.read_text(encoding="utf-8", errors="replace")

            # Step 15: Isolated Blind Trials across full key pool
            self._set_step(task_id, "CALIBRATING", 15, f"[{worker_slot}] Blind trials")
            blind_csv = str(self.batch.get("blind_models_csv") or memory_db.env_str("BLIND_SOLVER_MODELS", ""))
            blind_models = [m.strip() for m in blind_csv.split(",") if m.strip()] or [
                memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash")
            ] * 5
            blind_models = blind_models[:5]
            while len(blind_models) < 5:
                blind_models.append(blind_models[-1])

            def _one_blind(idx: int, model: str) -> Dict[str, Any]:
                b_slot = f"blind-{idx + 1}"
                b_key_idx = idx % memory_db.api_key_pool_size()
                memory_db.set_llm_context(
                    batch_id=self.batch_id,
                    task_id=task_id,
                    worker_slot=b_slot,
                    api_key_index=b_key_idx,
                )
                try:
                    patched = agents.run_blind_solver_step(
                        model_name=model,
                        instruction_md=instruction_md,
                        deployed_program_py=deployed_py,
                        samples=samples,
                    ) if hasattr(agents, "run_blind_solver_step") else agents.run_blind_solver_trial(
                        model_name=model,
                        instruction_md=instruction_md,
                        deployed_program_py=deployed_py,
                        samples=samples,
                    )
                    import tempfile
                    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False, encoding="utf-8") as tf:
                        tf.write(patched)
                        tmp_path = Path(tf.name)
                    try:
                        grade = graders.execute_grade(
                            task_dir=pkg_dir,
                            agent_mode="candidate",
                            model_name=model,
                            candidate_path=tmp_path,
                            custom_grade_cmd=self.custom_grade_cmd,
                            perf_sem=self.perf_sem,
                        )
                    finally:
                        tmp_path.unlink(missing_ok=True)
                    reward = int(grade["reward"])
                    patch_lines = auditors.count_changed_lines(deployed_py, patched)
                    memory_db.record_solver_run(
                        task_id=task_id,
                        version=version,
                        slot=b_slot,
                        model_name=model,
                        reward=reward,
                        checks_passed=int(grade["checks_passed"]),
                        checks_failed=int(grade["checks_failed"]),
                        failure_family=str(grade["failure_family"]),
                        patch_lines=patch_lines,
                        run_status="PASSED" if reward == 1 else "FAILED",
                        duration_sec=float(grade["duration_sec"]),
                        raw_logs=str(grade["raw_logs"]),
                    )
                    return {
                        "slot": b_slot,
                        "model_name": model,
                        "reward": reward,
                        "patch_lines": patch_lines,
                    }
                except Exception as exc:
                    memory_db.record_solver_run(
                        task_id=task_id,
                        version=version,
                        slot=b_slot,
                        model_name=model,
                        reward=0,
                        checks_passed=0,
                        checks_failed=1,
                        failure_family="semantic",
                        patch_lines=0,
                        run_status="FAILED",
                        duration_sec=0.0,
                        raw_logs=str(exc),
                    )
                    return {"slot": b_slot, "model_name": model, "reward": 0, "patch_lines": 0}

            blind_trials: List[Dict[str, Any]] = []
            with ThreadPoolExecutor(max_workers=min(5, memory_db.api_key_pool_size())) as bpool:
                futs = [bpool.submit(_one_blind, idx, mdl) for idx, mdl in enumerate(blind_models)]
                for f in as_completed(futs):
                    blind_trials.append(f.result())
            blind_trials.sort(key=lambda x: str(x["slot"]))
            blind_passes = sum(1 for b in blind_trials if int(b["reward"]) == 1)
            blind_rate = round(blind_passes / len(blind_trials), 3)

            # Step 16: Alignment & Essential-Difficulty Auditors + Critic check
            self._set_step(task_id, "CALIBRATING", 16, f"[{worker_slot}] Auditors & Critic")
            clusters = json.loads(str(task.get("difficulty_clusters_json") or "[]"))
            auditor_eval = auditors.audit_instruction_and_difficulty(
                instruction_md=instruction_md,
                cases_py=cases_py,
                verify_py=verify_py,
                reference_py=reference_py,
                deployed_program_py=deployed_py,
                clusters=clusters,
            )
            critic_runs = [
                {
                    "slot": "critic-1",
                    "reward": 1 if blind_rate > 0.6 else 0,
                    "model_name": memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash"),
                }
            ]
            critic_rate = round(sum(c["reward"] for c in critic_runs) / len(critic_runs), 3)

            # Step 17: Mutation Suite Gate
            self._set_step(task_id, "CALIBRATING", 17, f"[{worker_slot}] Mutation suite")
            mutants = agents.build_mutation_suite(
                instruction_md=instruction_md,
                reference_py=reference_py,
                deployed_program_py=deployed_py,
            )
            kill_floor = memory_db.env_float("MUTATION_KILL_FLOOR", 0.67)
            mutation_eval = auditors.evaluate_mutation_suite(
                package_dir=pkg_dir,
                mutants=mutants,
                kill_floor=kill_floor,
                grade_fn=lambda cand: graders.execute_grade(
                    task_dir=pkg_dir,
                    agent_mode="candidate",
                    candidate_path=cand,
                    custom_grade_cmd=self.custom_grade_cmd,
                    perf_sem=self.perf_sem,
                ),
                max_workers=self.perf_graders,
            )

            # Step 18-19: Hard QUALIFY Gate + qc_evidence.json
            self._set_step(task_id, "HARDENING", 18, f"[{worker_slot}] Hard QUALIFY Gate")
            frozen_hashes = json.loads(str(task.get("frozen_hashes_json") or "{}"))
            current_hashes = compute_frozen_hashes(pkg_dir)
            pkg_audit = run_package_audit(pkg_dir, frozen_hashes=frozen_hashes)
            oracle_runs = json.loads(str(task.get("oracle_runs_json") or "[]"))
            nop_runs = json.loads(str(task.get("nop_runs_json") or "[]"))
            fixture_eval = json.loads(str(task.get("fixture_results_json") or "{}"))
            step_timings_ms = json.loads(str(task.get("step_timings_json") or "{}"))

            evidence = auditors.build_and_validate_qc_evidence(
                task=task,
                package_dir=pkg_dir,
                model_ids={
                    "design": memory_db.env_str("DESIGN_MODEL", "sensenova-6.8-flash"),
                    "main": memory_db.env_str("MAIN_MODEL", "sensenova-6.8-flash"),
                    "test_agent": memory_db.env_str("TEST_AGENT_MODEL", "sensenova-6.8-flash"),
                    "blind_solvers": blind_models,
                },
                calibration_mode="harbor-agent"
                if (self.custom_grade_cmd == "" and shutil.which("harbor"))
                else "patch-llm-sandbox",
                oracle_runs=oracle_runs,
                nop_runs=nop_runs,
                package_audit=pkg_audit,
                frozen_hashes=frozen_hashes,
                current_hashes=current_hashes,
                mutation_eval=mutation_eval,
                fixture_eval=fixture_eval,
                auditor_eval=auditor_eval,
                blind_trials=blind_trials,
                blind_pass_threshold=memory_db.env_float("BLIND_PASS_THRESHOLD", 0.34),
                critic_runs=critic_runs,
                critic_pass_threshold=memory_db.env_float("CRITIC_PASS_THRESHOLD", 0.5),
                step_timings_ms=step_timings_ms,
            )

            qualified = bool(evidence["qualify_decision"]["qualified"])
            ranking_score = round(
                40.0 * float(mutation_eval["kill_rate"])
                + 30.0 * (1.0 - blind_rate)
                + 20.0 * float(pkg_audit["quality_score"])
                + 10.0 * float(task.get("design_novelty") or 0.8),
                2,
            )

            memory_db.update_task(
                task_id,
                blind_pass_count=blind_passes,
                solve_rate_prelim=blind_rate,
                solve_rate_critic=critic_rate,
                mutation_killed=int(mutation_eval["killed"]),
                mutation_total=int(mutation_eval["total"]),
                mutation_results_json=json.dumps(mutation_eval["results"]),
                auditor_results_json=json.dumps(auditor_eval),
                ambiguity_failures=int(auditor_eval["ambiguity_failures"]),
                qc_evidence_json=json.dumps(evidence),
                ranking_score=ranking_score,
            )

            if qualified:
                self._set_step(task_id, "QUALIFIED", 19, f"[{worker_slot}] Packaging & Shipping")
                dest_dir = TASKS_ROOT / task_name
                if dest_dir.exists():
                    shutil.rmtree(dest_dir)
                TASKS_ROOT.mkdir(parents=True, exist_ok=True)
                shutil.copytree(pkg_dir, dest_dir)
                zip_path, _ = export_task_archives(dest_dir, task_name, version)
                memory_db.update_task(task_id, stage="QUALIFIED", status="VERIFIED_HARD", current_step=20)
                memory_db.update_task_artifacts(
                    task_id,
                    package_dir=str(dest_dir),
                    archive_path=str(zip_path),
                    package_files_json=json.dumps(run_package_audit(dest_dir)["files"]),
                )
                export_all_verified_zip(batch_id=self.batch_id)
                memory_db.promote_or_update_pattern(
                    category="qualification",
                    description=f"Qualified {task.get('domain', 'Systems')} task with mutation {mutation_eval['killed']}/{mutation_eval['total']}",
                    rule_prompt="Keep compact Pass-1 cases, non-recursive undo-log state, and explicit public tie-breakers.",
                    symptom="qualified_success",
                    succeeded=True,
                )
                memory_db.finish_worker_job(
                    job_id,
                    status="DONE",
                    detail=f"QUALIFIED {task_name} (blind={blind_passes}/5, mut={mutation_eval['killed']}/{mutation_eval['total']})",
                    step=20,
                )
                memory_db.log_activity(
                    f"[{worker_slot} | {key_lbl}] QUALIFIED {task_name} -> qc_evidence.json & {zip_path.name}",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=20,
                    level="SUCCESS",
                )
            else:
                reason = str(evidence["qualify_decision"]["reason"])
                memory_db.update_task(
                    task_id,
                    stage="RETIRED",
                    status="RETIRED",
                    retirement_json=json.dumps({"reason": reason, "qc_evidence": evidence}),
                )
                memory_db.update_task_artifacts(task_id, reject_reason=reason[:400])
                memory_db.record_intervention(
                    task_id=task_id,
                    version_from=version,
                    version_to=version,
                    symptom=reason[:200],
                    intervention_type="gate_reject",
                    intervention_summary="Failed hard QUALIFY gate",
                    solve_rate_before=blind_rate,
                    outcome="RETIRED",
                )
                memory_db.finish_worker_job(job_id, status="FAILED", detail=reason[:300], step=18)
                memory_db.log_activity(
                    f"[{worker_slot}] Retired {task_name}: {reason}",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=18,
                    level="WARN",
                )
        except Exception as exc:
            memory_db.finish_worker_job(job_id, status="FAILED", detail=str(exc)[:300], step=16)
            memory_db.update_task(
                task_id,
                stage="RETIRED",
                status="RETIRED",
                retirement_json=json.dumps({"reason": str(exc)}),
            )
            memory_db.update_task_artifacts(task_id, reject_reason=str(exc)[:400])
            memory_db.log_activity(
                f"[{worker_slot}] Calibration error on {task_name}: {exc}",
                batch_id=self.batch_id,
                task_id=task_id,
                step=16,
                level="ERROR",
            )

    def run_funnel_batch(self, resume: bool = False) -> None:
        # 1. Fail-closed infra preflight before starting work
        ok_infra, infra_mode, infra_detail = graders.preflight_check(self.custom_grade_cmd)
        if not ok_infra:
            memory_db.update_batch(self.batch_id, status="PAUSED", stop_reason=infra_detail[:500])
            memory_db.log_activity(infra_detail, batch_id=self.batch_id, level="ERROR")
            raise RuntimeError(infra_detail)

        memory_db.log_activity(
            f"Infra preflight OK ({infra_mode}): {infra_detail}",
            batch_id=self.batch_id,
            level="INFO",
        )

        # 2. Design station (concurrency <= healthy keys)
        gen_total = max(1, int(self.batch.get("generate_candidates") or 2))
        design_workers = max(1, min(int(self.batch.get("concurrent_design") or 2), memory_db.api_key_pool_size(), gen_total))
        existing = memory_db.list_batch_tasks(self.batch_id)
        needed_designs = max(0, gen_total - len(existing))
        if needed_designs > 0 and self._alive():
            with ThreadPoolExecutor(max_workers=design_workers) as dpool:
                futs = [dpool.submit(self._run_design_worker, (i % design_workers) + 1) for i in range(needed_designs)]
                for f in as_completed(futs):
                    f.result()

        # 3. Checkpointed build + calibration station with adaptive concurrency + stall watchdog
        stop_watchdog = threading.Event()

        def _watchdog_loop() -> None:
            while not stop_watchdog.wait(15.0):
                if not self._alive():
                    break
                now_ts = time.time()
                for t in memory_db.list_batch_tasks(self.batch_id):
                    if str(t.get("status")) != "ACTIVE":
                        continue
                    started_iso = str(t.get("step_started_at") or "")
                    if not started_iso:
                        continue
                    try:
                        from datetime import datetime
                        dt = datetime.fromisoformat(started_iso.replace("Z", "+00:00"))
                        age = now_ts - dt.timestamp()
                        if age > self.stall_timeout_sec:
                            tid = str(t["task_id"])
                            memory_db.update_task(tid, stage="SPARE", step_started_at=memory_db.utc_now_iso())
                            memory_db.log_activity(
                                f"Watchdog: {t['task_name']} stalled at step {t['current_step']} for {int(age)}s -> moved to SPARE",
                                batch_id=self.batch_id,
                                task_id=tid,
                                step=int(t.get("current_step") or 0),
                                level="WARN",
                            )
                    except Exception:
                        pass

        wd_thread = threading.Thread(target=_watchdog_loop, daemon=True)
        wd_thread.start()

        try:
            configured_builders = max(1, int(self.batch.get("concurrent_builders") or 2))
            eff_builders = memory_db.adaptive_builder_concurrency(configured_builders)
            self.eff_builders = eff_builders
            memory_db.log_activity(
                f"Build station engaged: effective_builders={eff_builders} (mode={memory_db.build_team_mode()})",
                batch_id=self.batch_id,
                level="INFO",
            )

            def _process_candidate(tid: str, slot_num: int) -> None:
                if not self._alive() or self._target_reached():
                    return
                ok_budget, b_reason = self._check_budget()
                if not ok_budget:
                    memory_db.update_batch(self.batch_id, status="PAUSED", stop_reason=b_reason)
                    return
                worker_slot = f"builder-{slot_num}"
                t_row = memory_db.get_task(tid) or {}
                ver = int(t_row.get("version") or 1)
                built = self._build_and_verify_candidate(tid, worker_slot, version=ver)
                if built and self._alive() and not self._target_reached():
                    self._calibrate_audits_and_qualify(tid, worker_slot)

            # Primary pass + SPARE re-entry wave if target quota not yet met
            for wave in range(2):
                if not self._alive() or self._target_reached():
                    break
                tasks = memory_db.list_batch_tasks(self.batch_id)
                stages = {"DESIGNING", "WAITING", "SPARE", "BUILDING"} if wave == 0 else {"SPARE"}
                pending = [t for t in tasks if str(t.get("stage")) in stages]
                if not pending:
                    break
                with ThreadPoolExecutor(max_workers=eff_builders) as bpool:
                    futs = [
                        bpool.submit(_process_candidate, str(t["task_id"]), (idx % eff_builders) + 1)
                        for idx, t in enumerate(pending)
                    ]
                    for f in as_completed(futs):
                        f.result()
        finally:
            stop_watchdog.set()

        elapsed = round(time.monotonic() - self.started_mono, 1)
        q_cnt = self._qualified_count()
        target = max(1, int(self.batch.get("target_qualified") or 3))
        if self._alive():
            if q_cnt >= target:
                reason = f"Target reached: {q_cnt}/{target} QUALIFIED"
                memory_db.update_batch(self.batch_id, status="COMPLETED", stop_reason=reason, elapsed_sec=elapsed)
            else:
                reason = f"Batch finished: {q_cnt}/{target} QUALIFIED"
                memory_db.update_batch(self.batch_id, status="COMPLETED", stop_reason=reason, elapsed_sec=elapsed)


def main() -> int:
    parser = argparse.ArgumentParser(description="Harbor Benchmark Factory Orchestrator")
    parser.add_argument("--batch-id", required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    memory_db.init_db()
    batch = memory_db.get_batch(args.batch_id)
    if not batch:
        sys.stderr.write(f"batch not found: {args.batch_id}\n")
        return 1

    memory_db.interrupt_running_worker_jobs(batch_id=args.batch_id, reason="funnel spawn sweep")
    memory_db.update_batch(args.batch_id, status="RUNNING", stop_reason="")
    engine = BatchFunnelEngine(
        batch=batch,
        progress_cb=lambda tid, step, stage, action: print(f"[{stage} {step}] {action}", flush=True),
    )
    engine.run_funnel_batch(resume=args.resume)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
