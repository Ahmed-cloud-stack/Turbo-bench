"""Controller-Coordinated 20-Step Batch Funnel Orchestrator with Real Isolation & Crash Recovery."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import agents
import memory_db

memory_db.init_db()

ROOT_DIR = Path(__file__).resolve().parent
SCRATCH_ROOT = Path(os.environ.get("FACTORY_SCRATCH_DIR", ROOT_DIR / "scratch")).resolve()
TASKS_ROOT = Path(os.environ.get("FACTORY_TASKS_DIR", ROOT_DIR / "tasks")).resolve()
EXPORTS_ROOT = Path(os.environ.get("FACTORY_EXPORTS_DIR", ROOT_DIR / "exports")).resolve()

STEPS_CATALOG = [
    {"step": 1, "stage": "DESIGNING", "label": "Generate several concepts"},
    {"step": 2, "stage": "DESIGNING", "label": "Review and rank concepts"},
    {"step": 3, "stage": "DESIGNING", "label": "Select the strongest"},
    {"step": 4, "stage": "BUILDING", "label": "Write public specification"},
    {"step": 5, "stage": "BUILDING", "label": "Build optimized reference"},
    {"step": 6, "stage": "BUILDING", "label": "Derive substantial defective starter"},
    {"step": 7, "stage": "BUILDING", "label": "Independently build verifier"},
    {"step": 8, "stage": "BUILDING", "label": "Build analytical stress cases"},
    {"step": 9, "stage": "VERIFYING", "label": "Build mutation suite"},
    {"step": 10, "stage": "VERIFYING", "label": "Integrate schema"},
    {"step": 11, "stage": "VERIFYING", "label": "Run Oracle"},
    {"step": 12, "stage": "VERIFYING", "label": "Run NOP"},
    {"step": 13, "stage": "VERIFYING", "label": "Run package checks"},
    {"step": 14, "stage": "VERIFYING", "label": "Freeze hashes"},
    {"step": 15, "stage": "CALIBRATING", "label": "Run five isolated blind solvers"},
    {"step": 16, "stage": "CALIBRATING", "label": "Run solver-critic-fixer teams"},
    {"step": 17, "stage": "CALIBRATING", "label": "Review genuine failures"},
    {"step": 18, "stage": "HARDENING", "label": "Structurally harden or qualify"},
    {"step": 19, "stage": "QUALIFIED", "label": "Package and audit"},
    {"step": 20, "stage": "QUALIFIED", "label": "Commit, archive, and report"},
]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _clean_pycache(root: Path) -> None:
    if not root.exists():
        return
    for cache_dir in list(root.rglob("__pycache__")):
        shutil.rmtree(cache_dir, ignore_errors=True)
    for pyc in list(root.rglob("*.pyc")):
        pyc.unlink(missing_ok=True)


def _write_executable(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    mode = path.stat().st_mode
    path.chmod(mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def _render_task_toml(task_name: str, version: int) -> str:
    return (
        f'version = "1.0"\n\n'
        f"[metadata]\n"
        f'task_name = "{task_name}"\n'
        f'benchmark_version = "v{version}"\n'
        f'author_role = "autopilot-task-creator-factory"\n\n'
        f"[verifier]\n"
        f"timeout_sec = 300.0\n\n"
        f"[agent]\n"
        f"timeout_sec = 600.0\n\n"
        f"[environment]\n"
        f"build_timeout_sec = 300.0\n"
        f"cpus = 1\n"
        f'memory = "512M"\n'
        f'storage = "2G"\n'
        f"allow_internet = false\n"
    )


def _render_dockerfile() -> str:
    return (
        "FROM python:3.11.9-slim-bookworm\n\n"
        "ENV PYTHONDONTWRITEBYTECODE=1 \\\n"
        "    PYTHONUNBUFFERED=1\n\n"
        "RUN apt-get update && apt-get install -y --no-install-recommends \\\n"
        "    tmux \\\n"
        "    && command -v tmux && tmux -V \\\n"
        "    && rm -rf /var/lib/apt/lists/*\n\n"
        "WORKDIR /app\n"
        "COPY deployed_program.py /app/deployed_program.py\n"
        "COPY samples /app/samples\n"
        "RUN chmod 0644 /app/deployed_program.py\n"
    )


def _compute_frozen_hashes(package_dir: Path) -> Dict[str, str]:
    targets = [
        "instruction.md",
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


def _parse_verifier_metrics(logs: str) -> Tuple[int, int, str, int]:
    passed = 0
    failed = 0
    family = "none"
    patch_lines = 0

    m_pass = re.search(r"CHECKS_PASSED=(\d+)", logs)
    m_fail = re.search(r"CHECKS_FAILED=(\d+)", logs)
    m_patch = re.search(r"PATCH_LINES=(\d+)", logs)
    m_fam = re.search(r"FAILED_FAMILIES=([A-Za-z0-9_,.-]+)", logs)

    if m_pass:
        passed = int(m_pass.group(1))
    if m_fail:
        failed = int(m_fail.group(1))
    if m_patch:
        patch_lines = int(m_patch.group(1))
    if m_fam:
        raw_fam = m_fam.group(1).split(",")[0].strip().lower()
        if raw_fam in memory_db.VALID_FAILURE_FAMILIES:
            family = raw_fam
    return passed, failed, family, patch_lines


def _execute_harbor_task(
    *,
    task_dir: Path,
    agent_mode: str,
    model_name: str = "",
    custom_grade_cmd: str = "",
    perf_sem: Optional[threading.Semaphore] = None,
    timeout_sec: int = 0,
) -> Dict[str, Any]:
    """
    Serialized performance grader gate:
    Executes either configured CUSTOM_GRADE_CMD or `harbor run --path ... --agent ...`
    when Harbor + Docker are available on the Ubuntu host.
    """
    if not timeout_sec or timeout_sec <= 0:
        raw = os.environ.get("HARBOR_TIMEOUT_SEC", "").strip()
        profile = os.environ.get("BUILD_SPEED_PROFILE", "balanced").strip().lower()
        if raw:
            try:
                timeout_sec = max(60, int(raw))
            except ValueError:
                timeout_sec = 240 if profile in {"throughput", "fast", "aggressive", "wide"} else 420
        else:
            timeout_sec = 240 if profile in {"throughput", "fast", "aggressive", "wide"} else 420
    started = time.monotonic()

    def _run_unlocked() -> Dict[str, Any]:
        if custom_grade_cmd.strip():
            formatted = (
                custom_grade_cmd.strip()
                .replace("{task_dir}", shlex.quote(str(task_dir)))
                .replace("{agent_mode}", shlex.quote(agent_mode))
                .replace("{model_name}", shlex.quote(model_name or "default"))
            )
            proc = subprocess.run(
                ["bash", "-lc", formatted],
                cwd=str(task_dir),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            duration = round(time.monotonic() - started, 2)
            logs = (proc.stdout or "") + "\n" + (proc.stderr or "")
            passed, failed, family, patch_lines = _parse_verifier_metrics(logs)
            reward = 1 if (proc.returncode == 0 and failed == 0) else 0
            if reward == 0 and family == "none":
                family = "semantic"
            return {
                "reward": reward,
                "checks_passed": passed,
                "checks_failed": failed,
                "failure_family": family,
                "patch_lines": patch_lines,
                "duration_sec": duration,
                "raw_logs": logs,
            }

        harbor_bin = shutil.which("harbor")
        docker_bin = shutil.which("docker")
        if harbor_bin and docker_bin:
            jobs_dir = task_dir / ".harbor_jobs" / f"{agent_mode}_{uuid.uuid4().hex[:8]}"
            jobs_dir.mkdir(parents=True, exist_ok=True)
            cmd = [
                harbor_bin,
                "run",
                "--path",
                str(task_dir),
                "--agent",
                agent_mode,
                "--jobs-dir",
                str(jobs_dir),
            ]
            if model_name and agent_mode not in {"oracle", "nop"}:
                cmd.extend(["--model", model_name])

            proc = subprocess.run(
                cmd,
                cwd=str(task_dir),
                capture_output=True,
                text=True,
                timeout=timeout_sec,
                check=False,
            )
            duration = round(time.monotonic() - started, 2)
            logs = (proc.stdout or "") + "\n" + (proc.stderr or "")
            reward = 0
            reward_files = list(jobs_dir.rglob("reward.txt"))
            if reward_files:
                raw_r = reward_files[-1].read_text(encoding="utf-8", errors="replace").strip()
                reward = 1 if raw_r.startswith("1") else 0

            for txt_log in sorted(jobs_dir.rglob("*.log")) + sorted(jobs_dir.rglob("test-stdout.txt")):
                logs += "\n" + txt_log.read_text(encoding="utf-8", errors="replace")[:30_000]

            shutil.rmtree(jobs_dir, ignore_errors=True)
            passed, failed, family, patch_lines = _parse_verifier_metrics(logs)
            if reward == 0 and family == "none":
                family = "semantic"
            return {
                "reward": reward,
                "checks_passed": passed,
                "checks_failed": failed,
                "failure_family": family,
                "patch_lines": patch_lines,
                "duration_sec": duration,
                "raw_logs": logs,
            }

        raise RuntimeError(
            "Docker + `harbor` CLI (or a custom grading shell command) must be available on Ubuntu to execute container grading."
        )

    if perf_sem is not None:
        with perf_sem:
            return _run_unlocked()
    return _run_unlocked()


def _generate_expected_answers_step8(package_dir: Path) -> Dict[str, Any]:
    tests_dir = package_dir / "tests"
    expected_path = tests_dir / "expected_answers.json"

    builder_script = r'''
import hashlib
import importlib.util
import json
import sys
from pathlib import Path

sys.set_int_max_str_digits(0) if hasattr(sys, "set_int_max_str_digits") else None
tests_dir = Path(sys.argv[1])
spec = importlib.util.spec_from_file_location("cases", tests_dir / "cases.py")
cases = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cases)

def canonical_digest(obj):
    payload = json.dumps(obj, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()

bundle = {
    "small_oracle_cases": [],
    "semantic_fixtures": [],
    "random_cases": [],
    "branching_cases": [],
    "analytical_large_cases": [],
    "performance_stress_cases": [],
}

for group_name, fn_name in [
    ("small_oracle_cases", "generate_small_oracle_cases"),
    ("semantic_fixtures", "generate_semantic_fixtures"),
    ("random_cases", "generate_random_cases"),
    ("branching_cases", "generate_branching_cases"),
]:
    fn = getattr(cases, fn_name, None)
    if not fn:
        continue
    for idx, c in enumerate(fn()):
        expect_error = bool(c.get("expect_error", False))
        entry = {
            "name": c.get("name", f"{group_name}_{idx}"),
            "input": c["input"],
            "expect_error": expect_error,
        }
        if not expect_error:
            out = c["expected_output"] if "expected_output" in c else cases.solve_reference_oracle(c["input"])
            entry["expected_output"] = out
            entry["sha256"] = canonical_digest(out)
        bundle[group_name].append(entry)

for group_name, fn_name in [
    ("analytical_large_cases", "generate_analytical_large_cases"),
    ("performance_stress_cases", "generate_performance_stress_cases"),
]:
    fn = getattr(cases, fn_name, None)
    if not fn:
        continue
    for idx, c in enumerate(fn()):
        out = c["expected_output"]
        entry = {
            "name": c.get("name", f"{group_name}_{idx}"),
            "input": c["input"],
            "max_seconds": float(c.get("max_seconds", 8.0)),
            "expected_output": out,
            "sha256"] = canonical_digest(out),
        }
        bundle[group_name].append(entry)

(tests_dir / "expected_answers.json").write_text(
    json.dumps(bundle, sort_keys=True), encoding="utf-8"
)
print(json.dumps({k: len(v) for k, v in bundle.items()}))
'''
    # Fix typo in inline script dict literal before running:
    builder_script = builder_script.replace('"sha256"] = canonical_digest(out),', '"sha256": canonical_digest(out),')
    proc = subprocess.run(
        [sys.executable, "-B", "-c", builder_script, str(tests_dir)],
        cwd=str(package_dir),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if proc.returncode != 0 or not expected_path.exists():
        raise RuntimeError(f"Step 8/10 expected_answers generation failed:\n{proc.stdout}\n{proc.stderr}")
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _run_package_checks_step13(package_dir: Path, frozen_hashes: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    checks: Dict[str, Any] = {"passed": True, "errors": [], "total_bytes": 0, "files": []}
    _clean_pycache(package_dir)

    total_bytes = 0
    files_list: List[Dict[str, Any]] = []
    for p in sorted(package_dir.rglob("*")):
        rel = str(p.relative_to(package_dir))
        if "__pycache__" in p.parts or p.suffix == ".pyc":
            checks["errors"].append(f"Forbidden cache artifact: {rel}")
        if "blind" in p.name.lower() and p.suffix in {".log", ".txt"}:
            checks["errors"].append(f"Forbidden blind log inside package: {rel}")
        if p.is_file():
            sz = p.stat().st_size
            total_bytes += sz
            files_list.append({"path": rel, "bytes": sz})
            if sz > 512 * 1024:
                checks["errors"].append(f"Oversized file ({sz} > 512KB): {rel}")

    checks["total_bytes"] = total_bytes
    checks["files"] = files_list
    if total_bytes > int(2.5 * 1024 * 1024):
        checks["errors"].append(f"Package size {total_bytes} exceeds 2.5 MB")

    dockerfile = (package_dir / "environment" / "Dockerfile").read_text(encoding="utf-8")
    if "command -v tmux && tmux -V" not in dockerfile:
        checks["errors"].append("Dockerfile missing verified tmux check")
    if "allow_internet" in dockerfile.lower():
        checks["errors"].append("allow_internet must live only in task.toml")

    task_toml = (package_dir / "task.toml").read_text(encoding="utf-8")
    if "allow_internet = false" not in task_toml:
        checks["errors"].append("task.toml missing `allow_internet = false`")

    for exe_rel in ("solution/solve.sh", "tests/test.sh"):
        exe_path = package_dir / exe_rel
        if not exe_path.exists() or not os.access(exe_path, os.X_OK):
            checks["errors"].append(f"Script not executable: {exe_rel}")

    verify_src = (package_dir / "tests" / "verify.py").read_text(encoding="utf-8")
    if "import reference" in verify_src:
        checks["errors"].append("tests/verify.py must never import reference.py")

    if frozen_hashes:
        current_hashes = _compute_frozen_hashes(package_dir)
        for rel, exp in frozen_hashes.items():
            if current_hashes.get(rel) != exp:
                checks["errors"].append(f"Frozen SHA-256 mismatch on {rel}")

    checks["passed"] = len(checks["errors"]) == 0
    checks["quality_score"] = round(max(0.0, 1.0 - 0.2 * len(checks["errors"])), 3)
    return checks


def export_task_archives(package_dir: Path, task_name: str, version: int) -> Tuple[Path, Path]:
    EXPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    zip_path = EXPORTS_ROOT / f"{task_name}-v{version}.zip"
    tgz_path = EXPORTS_ROOT / f"{task_name}-v{version}.tar.gz"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for file_path in sorted(package_dir.rglob("*")):
            if file_path.is_file() and "__pycache__" not in file_path.parts:
                arcname = Path(task_name) / file_path.relative_to(package_dir)
                zf.write(file_path, arcname=str(arcname))

    with tarfile.open(tgz_path, "w:gz") as tf:
        tf.add(package_dir, arcname=task_name)

    return zip_path, tgz_path


def export_all_verified_zip(batch_id: Optional[str] = None) -> Path:
    EXPORTS_ROOT.mkdir(parents=True, exist_ok=True)
    verified = memory_db.get_verified_hard_tasks(batch_id=batch_id)
    if not verified:
        raise ValueError("No qualified verified tasks available to export yet.")

    out_zip = EXPORTS_ROOT / ("qualified-batch-bundle.zip" if not batch_id else f"{batch_id}-qualified.zip")
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        manifest = []
        for t in verified:
            tname = t["task_name"]
            committed_dir = TASKS_ROOT / tname
            pkg_dir = committed_dir if committed_dir.exists() else Path(t.get("package_dir") or "")
            if not pkg_dir.exists():
                continue
            manifest.append(
                {
                    "task_id": t["task_id"],
                    "task_name": tname,
                    "domain": t.get("domain", "Systems"),
                    "version": t["version"],
                    "ranking_score": t.get("ranking_score", 0.0),
                    "oracle_reward": t["oracle_reward"],
                    "nop_reward": t["nop_reward"],
                    "blind_pass_count": t["blind_pass_count"],
                    "branch_name": t["branch_name"],
                    "commit_sha": t["commit_sha"],
                }
            )
            for fp in sorted(pkg_dir.rglob("*")):
                if fp.is_file() and "__pycache__" not in fp.parts:
                    zf.write(fp, arcname=str(Path(tname) / fp.relative_to(pkg_dir)))
        zf.writestr("MANIFEST.json", json.dumps(manifest, indent=2))
    return out_zip


def _commit_task_step20(
    *,
    package_dir: Path,
    task_name: str,
    version: int,
    auto_push: bool,
) -> Tuple[str, str]:
    TASKS_ROOT.mkdir(parents=True, exist_ok=True)
    dest_dir = TASKS_ROOT / task_name
    if dest_dir.exists():
        shutil.rmtree(dest_dir)
    shutil.copytree(
        package_dir,
        dest_dir,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )

    branch_name = task_name
    commit_sha = ""
    if not (ROOT_DIR / ".git").exists():
        return branch_name, "no-git-repo"

    chk = subprocess.run(
        ["git", "rev-parse", "--verify", branch_name],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if chk.returncode == 0:
        branch_name = f"{task_name}-v{version}"

    subprocess.run(["git", "switch", "-c", branch_name], cwd=str(ROOT_DIR), capture_output=True, text=True, check=False)
    subprocess.run(["git", "add", f"tasks/{task_name}"], cwd=str(ROOT_DIR), capture_output=True, text=True, check=False)
    cm = subprocess.run(
        ["git", "commit", "-m", f"feat(harbor-task): add qualified task {task_name} (v{version})"],
        cwd=str(ROOT_DIR),
        capture_output=True,
        text=True,
        check=False,
    )
    if cm.returncode == 0:
        sha_proc = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=str(ROOT_DIR), capture_output=True, text=True, check=False
        )
        commit_sha = sha_proc.stdout.strip()[:12]

    if auto_push:
        subprocess.run(
            ["git", "push", "-u", "origin", branch_name],
            cwd=str(ROOT_DIR),
            capture_output=True,
            text=True,
            check=False,
        )
    return branch_name, commit_sha


class BatchFunnelEngine:
    """
    Controller-Coordinated 24/7 Funnel Execution Engine.
    Runs bounded pools across:
      - Design Workers (Steps 1-3)
      - Builders + Verifiers (Steps 4-14)
      - Calibration + Hardening + Critic-Fixer Workers (Steps 15-18)
      - Serialized Performance Grader Gate
      - Package / Archive / Commit (Steps 19-20)
    Persists every transition to SQLite WAL for crash-safe resumption.
    """

    def __init__(
        self,
        *,
        batch: Dict[str, Any],
        should_continue: Callable[[], bool],
        progress_cb: Callable[[str, int, str, str], None],
    ) -> None:
        self.batch = batch
        self.batch_id = batch["batch_id"]
        self.should_continue = should_continue
        self.progress_cb = progress_cb
        self.perf_sem = threading.Semaphore(max(1, int(batch.get("perf_graders", 1))))
        self.start_monotonic = time.monotonic() - float(batch.get("elapsed_sec") or 0.0)
        self._qualify_lock = threading.Lock()

        SCRATCH_ROOT.mkdir(parents=True, exist_ok=True)
        TASKS_ROOT.mkdir(parents=True, exist_ok=True)
        EXPORTS_ROOT.mkdir(parents=True, exist_ok=True)

    def _elapsed_sec(self) -> float:
        return round(max(0.0, time.monotonic() - self.start_monotonic), 1)

    def _check_budget_or_stop(self) -> Tuple[bool, str]:
        if not self.should_continue():
            return False, "Stopped by operator"
        fresh = memory_db.get_batch(self.batch_id) or self.batch
        elapsed = self._elapsed_sec()
        memory_db.update_batch(self.batch_id, elapsed_sec=elapsed)

        if elapsed >= float(fresh.get("max_runtime_sec", 86400)):
            return False, f"Max runtime budget reached ({int(elapsed)}s)"
        if int(fresh.get("tokens_used", 0)) >= int(fresh.get("max_token_budget", 5000000)):
            return False, f"Max token budget reached ({fresh['tokens_used']})"
        if float(fresh.get("estimated_cost_usd", 0.0)) >= float(fresh.get("max_cost_usd", 50.0)):
            return False, f"Max API cost cap reached (${fresh['estimated_cost_usd']:.2f})"
        return True, ""

    def _qualified_count(self) -> int:
        return len(memory_db.get_verified_hard_tasks(batch_id=self.batch_id))

    def _target_reached(self) -> bool:
        return self._qualified_count() >= int(self.batch.get("target_qualified", 3))

    def _set_task_step(self, task_id: str, stage: str, step: int, action: str) -> None:
        memory_db.update_task_fields(task_id, stage=stage, current_step=step)
        self.progress_cb(task_id, step, action, f"{stage} — Step {step}/20")

    def _run_design_worker(self, slot_idx: int) -> Optional[str]:
        ok, _ = self._check_budget_or_stop()
        if not ok:
            return None
        task_id = f"task_{uuid.uuid4().hex[:10]}"
        job_id = memory_db.upsert_worker_job(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_pool="design",
            worker_slot=f"design-{slot_idx}",
            role="Concept Generator & Reviewer",
            step=1,
            status="RUNNING",
            detail="Generating and ranking candidate concepts...",
        )
        memory_db.set_llm_context(
            batch_id=self.batch_id, task_id=task_id, worker_slot=f"design-{slot_idx}"
        )
        try:
            self.progress_cb(task_id, 1, f"[Design-{slot_idx}] Proposing & ranking candidate concepts...", "DESIGNING — Step 1/20")
            learned_ctx = memory_db.get_memory_context_for_agents(exclude_batch_id=self.batch_id)
            existing_names = memory_db.list_existing_task_names()
            concept = agents.run_design_phase(
                domain=str(self.batch.get("domain", "Mixed")),
                learned_context=learned_ctx,
                existing_task_names=existing_names,
            )
            task_name = concept["task_name"]
            scratch_dir = SCRATCH_ROOT / task_name
            package_dir = scratch_dir / "package"

            memory_db.create_task(
                task_id=task_id,
                batch_id=self.batch_id,
                task_name=task_name,
                domain=concept.get("domain", "Systems"),
                concept_summary=str(concept.get("concept_summary", "")),
                difficulty_clusters=concept.get("difficulty_clusters", []),
                concepts_considered=concept.get("concepts_considered", []),
                stage="DESIGNING",
                max_revisions=int(self.batch.get("max_revisions", 10)),
                scratch_dir=str(scratch_dir),
                package_dir=str(package_dir),
            )
            memory_db.update_task_fields(
                task_id,
                current_step=3,
                design_novelty=float(concept.get("design_novelty", 0.78)),
            )
            score, _ = memory_db.compute_candidate_ranking(task_id)
            memory_db.upsert_worker_job(
                job_id=job_id,
                batch_id=self.batch_id,
                task_id=task_id,
                worker_pool="design",
                worker_slot=f"design-{slot_idx}",
                role="Concept Generator & Reviewer",
                step=3,
                status="DONE",
                detail=f"Selected `{task_name}` (score={score})",
            )
            memory_db.log_activity(
                f"Design selected `{task_name}` [{concept.get('domain')}] ({len(concept['difficulty_clusters'])} clusters, score={score})",
                batch_id=self.batch_id,
                task_id=task_id,
                step=3,
                level="SUCCESS",
            )
            return task_id
        except Exception as exc:
            memory_db.upsert_worker_job(
                job_id=job_id,
                batch_id=self.batch_id,
                task_id=task_id,
                worker_pool="design",
                worker_slot=f"design-{slot_idx}",
                role="Concept Generator & Reviewer",
                step=1,
                status="FAILED",
                detail=str(exc),
            )
            memory_db.log_activity(f"Design worker error: {exc}", batch_id=self.batch_id, level="ERROR")
            return None

    def _build_and_verify_candidate(self, task_id: str, worker_slot: str, version: int = 1, hardening_feedback: str = "") -> bool:
        """
        Execute Steps 4-14 for a candidate cleanly:
          4: Spec | 5: Reference | 6: Defective Starter | 7: Independent Verifier | 8: Stress Cases
          9: Mutation Suite | 10: Integrate Schema | 11: Oracle | 12: NOP | 13: Package Checks | 14: Freeze Hashes
        Returns True if candidate passes Oracle + NOP + Package Checks and reaches VERIFYING -> CALIBRATING gate.
        """
        task = memory_db.get_task(task_id)
        if not task or task.get("stage") == "RETIRED":
            return False

        task_name = task["task_name"]
        scratch_dir = Path(task["scratch_dir"] or (SCRATCH_ROOT / task_name))
        package_dir = Path(task["package_dir"] or (scratch_dir / "package"))
        custom_cmd = str(self.batch.get("custom_grade_cmd", "") or "")

        concept = {
            "task_name": task_name,
            "domain": task.get("domain", "Systems"),
            "concept_summary": task.get("concept_summary", ""),
            "difficulty_clusters": json.loads(task.get("difficulty_clusters_json") or "[]"),
        }

        memory_db.set_llm_context(
            batch_id=self.batch_id, task_id=task_id, worker_slot=worker_slot
        )
        job_id = memory_db.upsert_worker_job(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_pool="builder",
            worker_slot=worker_slot,
            role="Builder & Verifier",
            step=4,
            status="RUNNING",
            detail=f"Building `{task_name}` v{version}...",
        )

        try:
            max_rev = int(task.get("max_revisions") or self.batch.get("max_revisions", 10))
            while version <= max_rev:
                ok, reason = self._check_budget_or_stop()
                if not ok or self._target_reached():
                    memory_db.upsert_worker_job(
                        job_id=job_id,
                        batch_id=self.batch_id,
                        task_id=task_id,
                        worker_pool="builder",
                        worker_slot=worker_slot,
                        role="Builder & Verifier",
                        step=4,
                        status="DONE",
                        detail=reason or "Batch target fulfilled",
                    )
                    return False

                try:
                    memory_db.update_task_fields(task_id, version=version, stage="BUILDING", current_step=4)
                    if scratch_dir.exists():
                        shutil.rmtree(scratch_dir, ignore_errors=True)
                    (package_dir / "environment" / "samples").mkdir(parents=True, exist_ok=True)
                    (package_dir / "solution").mkdir(parents=True, exist_ok=True)
                    (package_dir / "tests").mkdir(parents=True, exist_ok=True)
                    (scratch_dir / "oracle").mkdir(parents=True, exist_ok=True)
                    (scratch_dir / "nop").mkdir(parents=True, exist_ok=True)

                    team_mode = memory_db.build_team_mode()
                    task_ctx = memory_db.get_memory_context_for_agents(
                        task_id=task_id, exclude_batch_id=self.batch_id
                    )
                    base_snap = memory_db.snapshot_llm_context()

                    _STEP_LOG = {
                        "role-spec": "spec",
                        "role-reference": "reference",
                        "role-cases": "cases",
                        "role-defect": "defect",
                        "role-integrate": "verifier",
                        "role-mutate": "mutations",
                    }

                    def _role_run(role: str, fn: Any, **kwargs: Any) -> Any:
                        # Swarm only: role→key map. Parallel: one sticky key per builder — no role UI.
                        step_name = _STEP_LOG.get(role, role.replace("role-", ""))
                        if team_mode == "swarm":
                            idx = memory_db.api_key_index_for_slot(role)
                            label = f"swarm {step_name} (key#{idx + 1})"
                        else:
                            idx = memory_db.api_key_index_for_slot(worker_slot)
                            label = f"{worker_slot} {step_name} (key#{idx + 1})"
                        memory_db.log_activity(
                            f"[{task_name} v{version}] {label} starting",
                            batch_id=self.batch_id,
                            task_id=task_id,
                            step=int((memory_db.get_task(task_id) or {}).get("current_step", 4)),
                            level="INFO",
                        )
                        return memory_db.run_with_llm_context(
                            base_snap, fn, api_key_index=idx, **kwargs
                        )

                    # Step 4: public spec
                    self._set_task_step(
                        task_id,
                        "BUILDING",
                        4,
                        f"[{task_name} v{version}] Step 4/20: Writing instruction.md...",
                    )
                    instruction_md = _role_run(
                        "role-spec",
                        agents.run_main_spec_agent,
                        concept=concept,
                        learned_context=task_ctx,
                        hardening_feedback=hardening_feedback,
                    )
                    (package_dir / "instruction.md").write_text(instruction_md, encoding="utf-8")
                    (package_dir / "task.toml").write_text(_render_task_toml(task_name, version), encoding="utf-8")

                    placeholder_samples = ["public_sample_1.json", "public_sample_2.json"]

                    if team_mode == "swarm":
                        # Faster assembly: Reference ∥ Cases, then Defect overlaps remaining Cases.
                        self._set_task_step(
                            task_id,
                            "BUILDING",
                            5,
                            f"[{task_name} v{version}] Steps 5-7/20: Team parallel — reference ∥ cases (+ defect when ready)...",
                        )
                        with ThreadPoolExecutor(max_workers=3, thread_name_prefix="team-par") as team_pool:
                            f_ref = team_pool.submit(
                                _role_run,
                                "role-reference",
                                agents.run_main_reference_agent,
                                concept=concept,
                                instruction_md=instruction_md,
                                learned_context=task_ctx,
                            )
                            f_cases = team_pool.submit(
                                _role_run,
                                "role-cases",
                                agents.run_independent_test_agent,
                                instruction_md=instruction_md,
                                sample_names=placeholder_samples,
                                learned_context=task_ctx,
                            )
                            ref_out = f_ref.result()
                            reference_py = ref_out["reference_py"]
                            (package_dir / "solution" / "reference.py").write_text(reference_py, encoding="utf-8")
                            _write_executable(package_dir / "solution" / "solve.sh", ref_out["solve_sh"])

                            self._set_task_step(
                                task_id,
                                "BUILDING",
                                6,
                                f"[{task_name} v{version}] Step 6/20: Defect lead overlapping cases...",
                            )
                            f_defect = team_pool.submit(
                                _role_run,
                                "role-defect",
                                agents.run_main_defective_starter_agent,
                                concept=concept,
                                instruction_md=instruction_md,
                                reference_py=reference_py,
                                learned_context=task_ctx,
                            )
                            cases_py = f_cases.result()
                            starter_out = f_defect.result()
                        self._set_task_step(
                            task_id,
                            "BUILDING",
                            7,
                            f"[{task_name} v{version}] Step 7/20: Cases+defect delivered by team leads",
                        )
                    else:
                        self._set_task_step(
                            task_id,
                            "BUILDING",
                            5,
                            f"[{task_name} v{version}] Step 5/20: Building reference solution...",
                        )
                        ref_out = _role_run(
                            "role-reference",
                            agents.run_main_reference_agent,
                            concept=concept,
                            instruction_md=instruction_md,
                            learned_context=task_ctx,
                        )
                        reference_py = ref_out["reference_py"]
                        (package_dir / "solution" / "reference.py").write_text(reference_py, encoding="utf-8")
                        _write_executable(package_dir / "solution" / "solve.sh", ref_out["solve_sh"])

                        self._set_task_step(
                            task_id,
                            "BUILDING",
                            6,
                            f"[{task_name} v{version}] Step 6/20: Deriving defective starter...",
                        )
                        starter_out = _role_run(
                            "role-defect",
                            agents.run_main_defective_starter_agent,
                            concept=concept,
                            instruction_md=instruction_md,
                            reference_py=reference_py,
                            learned_context=task_ctx,
                        )

                    deployed_py = starter_out["deployed_program_py"]
                    (package_dir / "environment" / "deployed_program.py").write_text(deployed_py, encoding="utf-8")
                    (package_dir / "tests" / "original.py.txt").write_text(deployed_py, encoding="utf-8")
                    (package_dir / "environment" / "Dockerfile").write_text(_render_dockerfile(), encoding="utf-8")

                    samples_dir = package_dir / "environment" / "samples"
                    sample_names: List[str] = []
                    for sname, scontent in starter_out["samples"].items():
                        (samples_dir / sname).write_text(scontent, encoding="utf-8")
                        sample_names.append(sname)
                    if not sample_names:
                        sample_names = list(placeholder_samples)

                    if team_mode != "swarm":
                        self._set_task_step(
                            task_id,
                            "BUILDING",
                            7,
                            f"[{task_name} v{version}] Steps 7-8/20: Independent verifier cases...",
                        )
                        cases_py = _role_run(
                            "role-cases",
                            agents.run_independent_test_agent,
                            instruction_md=instruction_md,
                            sample_names=sample_names,
                            learned_context=task_ctx,
                        )

                    # Step 10: verifier ∥ mutations (mutations only need ref+defect)
                    self._set_task_step(
                        task_id,
                        "VERIFYING",
                        10,
                        f"[{task_name} v{version}] Step 10/20: Building verifier (+ mutations in parallel)...",
                    )
                    mut_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="mut-bg")
                    mut_future = mut_executor.submit(
                        _role_run,
                        "role-mutate",
                        agents.run_mutation_suite_agent,
                        instruction_md=instruction_md,
                        reference_py=reference_py,
                        deployed_program_py=deployed_py,
                    )
                    ver_out = _role_run(
                        "role-integrate",
                        agents.run_cross_check_and_verifier_agent,
                        instruction_md=instruction_md,
                        reference_py=reference_py,
                        cases_py=cases_py,
                        sample_names=sample_names,
                        learned_context=task_ctx,
                    )
                    (package_dir / "tests" / "cases.py").write_text(ver_out["cases_py"], encoding="utf-8")
                    (package_dir / "tests" / "verify.py").write_text(ver_out["verify_py"], encoding="utf-8")
                    test_sh = str(ver_out.get("test.sh") or ver_out.get("test_sh") or "")
                    if not test_sh.strip():
                        raise RuntimeError("Verifier agent returned empty test.sh")
                    _write_executable(package_dir / "tests" / "test.sh", test_sh)

                    # Gate Harbor: refuse to grade incomplete packages
                    artifact_errors: List[str] = []
                    if len(reference_py) < 200:
                        artifact_errors.append("reference.py too small")
                    if len(deployed_py) < 200:
                        artifact_errors.append("deployed_program.py too small")
                    if not (package_dir / "tests" / "cases.py").exists():
                        artifact_errors.append("missing tests/cases.py")
                    if not (package_dir / "tests" / "verify.py").exists():
                        artifact_errors.append("missing tests/verify.py")
                    if not (package_dir / "tests" / "test.sh").exists():
                        artifact_errors.append("missing tests/test.sh")
                    if not (package_dir / "instruction.md").exists():
                        artifact_errors.append("missing instruction.md")
                    if artifact_errors:
                        raise RuntimeError(
                            "Package artifacts incomplete before Harbor: " + "; ".join(artifact_errors)
                        )

                    _generate_expected_answers_step8(package_dir)

                    # Step 11: Run Oracle (serialized via perf_sem)
                    self._set_task_step(task_id, "VERIFYING", 11, f"[{task_name} v{version}] Step 11/20: Running Oracle Gate...")
                    oracle_dir = scratch_dir / "oracle"
                    shutil.rmtree(oracle_dir, ignore_errors=True)
                    shutil.copytree(package_dir, oracle_dir)
                    oracle_res = _execute_harbor_task(
                        task_dir=oracle_dir,
                        agent_mode="oracle",
                        custom_grade_cmd=custom_cmd,
                        perf_sem=self.perf_sem,
                    )
                    ref_margin = round(max(0.0, 1.0 - (oracle_res["duration_sec"] / 120.0)), 3)
                    memory_db.upsert_solver_run(
                        task_id=task_id,
                        version=version,
                        slot="oracle",
                        model_name="reference.py",
                        reward=oracle_res["reward"],
                        checks_passed=oracle_res["checks_passed"],
                        checks_failed=oracle_res["checks_failed"],
                        failure_family=oracle_res["failure_family"],
                        patch_lines=oracle_res["patch_lines"],
                        run_status="PASS (1)" if oracle_res["reward"] == 1 else "FAIL (0)",
                        duration_sec=oracle_res["duration_sec"],
                        raw_logs=oracle_res["raw_logs"],
                    )
                    memory_db.update_task_fields(
                        task_id, oracle_reward=oracle_res["reward"], ref_runtime_margin=ref_margin
                    )
                    if oracle_res["reward"] != 1:
                        memory_db.log_activity(
                            f"[{task_name} v{version}] Oracle FAILED — rebuilding in v{version + 1}",
                            batch_id=self.batch_id,
                            task_id=task_id,
                            step=11,
                            level="WARN",
                        )
                        mut_executor.shutdown(wait=False, cancel_futures=True)
                        hardening_feedback = f"Oracle failed on v{version}. Logs:\n{oracle_res['raw_logs'][:2500]}"
                        version += 1
                        continue

                    # Step 12: Run NOP
                    self._set_task_step(task_id, "VERIFYING", 12, f"[{task_name} v{version}] Step 12/20: Running NOP Gate...")
                    nop_dir = scratch_dir / "nop"
                    shutil.rmtree(nop_dir, ignore_errors=True)
                    shutil.copytree(package_dir, nop_dir)
                    nop_res = _execute_harbor_task(
                        task_dir=nop_dir,
                        agent_mode="nop",
                        custom_grade_cmd=custom_cmd,
                        perf_sem=self.perf_sem,
                    )
                    memory_db.upsert_solver_run(
                        task_id=task_id,
                        version=version,
                        slot="nop",
                        model_name="unmodified-starter",
                        reward=nop_res["reward"],
                        checks_passed=nop_res["checks_passed"],
                        checks_failed=nop_res["checks_failed"],
                        failure_family=nop_res["failure_family"],
                        patch_lines=0,
                        run_status="FAIL (0)" if nop_res["reward"] == 0 else "PASS (1)",
                        duration_sec=nop_res["duration_sec"],
                        raw_logs=nop_res["raw_logs"],
                    )
                    memory_db.update_task_fields(task_id, nop_reward=nop_res["reward"])
                    if nop_res["reward"] != 0:
                        memory_db.log_activity(
                            f"[{task_name} v{version}] NOP passed (reward=1)! Tightening defects in v{version + 1}",
                            batch_id=self.batch_id,
                            task_id=task_id,
                            step=12,
                            level="WARN",
                        )
                        mut_executor.shutdown(wait=False, cancel_futures=True)
                        hardening_feedback = "NOP passed (reward=1). Inject deeper structural defects across all axes."
                        version += 1
                        continue

                    # Collect deferred mutation suite (generated during Oracle/NOP), then grade.
                    self._set_task_step(
                        task_id, "VERIFYING", 9, f"[{task_name} v{version}] Step 9/20: Collecting mutation suite..."
                    )
                    try:
                        mutants = mut_future.result(timeout=180)
                    except Exception as mut_exc:
                        memory_db.log_activity(
                            f"[{task_name} v{version}] Mutation suite deferred-fail (continuing): {mut_exc}",
                            batch_id=self.batch_id,
                            task_id=task_id,
                            step=9,
                            level="WARN",
                        )
                        mutants = []
                    finally:
                        mut_executor.shutdown(wait=False, cancel_futures=True)

                    mut_results: List[Dict[str, Any]] = []
                    killed = 0

                    def _grade_mutant(item: Any) -> Dict[str, Any]:
                        idx, m = item
                        mdir = scratch_dir / f"mut-{idx}"
                        shutil.rmtree(mdir, ignore_errors=True)
                        shutil.copytree(package_dir, mdir)
                        (mdir / "environment" / "deployed_program.py").write_text(m["code"], encoding="utf-8")
                        try:
                            mr = _execute_harbor_task(
                                task_dir=mdir,
                                agent_mode="nop",
                                custom_grade_cmd=custom_cmd,
                                perf_sem=self.perf_sem,
                            )
                        finally:
                            shutil.rmtree(mdir, ignore_errors=True)
                        return {"idx": idx, "mutant": m, "mr": mr}

                    mut_workers = max(1, min(len(mutants) or 1, int(self.batch.get("perf_graders", 2) or 2)))
                    graded_muts: List[Dict[str, Any]] = []
                    if mutants:
                        with ThreadPoolExecutor(max_workers=mut_workers, thread_name_prefix="mut-grade") as mpool:
                            graded_muts = list(mpool.map(_grade_mutant, list(enumerate(mutants, start=1))))

                    for gm in graded_muts:
                        idx = int(gm["idx"])
                        m = gm["mutant"]
                        mr = gm["mr"]
                        was_killed = mr["reward"] == 0
                        if was_killed:
                            killed += 1
                        mut_results.append(
                            {
                                "name": m["name"],
                                "defect_focus": m["defect_focus"],
                                "reward": mr["reward"],
                                "killed": was_killed,
                                "checks_failed": mr["checks_failed"],
                            }
                        )

                    memory_db.update_task_fields(
                        task_id,
                        mutation_killed=killed,
                        mutation_total=len(mut_results),
                        mutation_results_json=json.dumps(mut_results),
                    )

                    # Step 13: Run package checks
                    self._set_task_step(task_id, "VERIFYING", 13, f"[{task_name} v{version}] Step 13/20: Running package checks...")
                    pkg_chk = _run_package_checks_step13(package_dir)
                    memory_db.update_task_fields(
                        task_id,
                        package_quality=pkg_chk["quality_score"],
                        audit_report_json=json.dumps(pkg_chk),
                        package_files_json=json.dumps(pkg_chk["files"]),
                    )
                    if not pkg_chk["passed"]:
                        raise RuntimeError(f"Package check failed: {'; '.join(pkg_chk['errors'])}")

                    # Step 14: Freeze hashes
                    self._set_task_step(task_id, "VERIFYING", 14, f"[{task_name} v{version}] Step 14/20: Freezing SHA-256 hashes...")
                    frozen = _compute_frozen_hashes(package_dir)
                    memory_db.update_task_fields(task_id, frozen_hashes_json=json.dumps(frozen))
                    memory_db.compute_candidate_ranking(task_id)

                    memory_db.upsert_worker_job(
                        job_id=job_id,
                        batch_id=self.batch_id,
                        task_id=task_id,
                        worker_pool="builder",
                        worker_slot=worker_slot,
                        role="Builder & Verifier",
                        step=14,
                        status="DONE",
                        detail=f"Oracle=1, NOP=0, Mutants={killed}/{len(mut_results)} killed",
                    )
                    memory_db.log_activity(
                        f"[{task_name} v{version}] Passed Oracle=1, NOP=0, Mutants {killed}/{len(mut_results)} -> ready for Calibration",
                        batch_id=self.batch_id,
                        task_id=task_id,
                        step=14,
                        level="SUCCESS",
                    )
                    memory_db.promote_patterns_after_gate_success(
                        task_id,
                        detail=f"Oracle=1 NOP=0 mutants={killed}/{len(mut_results)} task={task_name}",
                    )
                    return True

                except Exception as exc:
                    # Retryable LLM/protocol/timeout failures bump revision instead of instant retire.
                    if memory_db.is_retryable_llm_error(exc) and version < max_rev:
                        memory_db.log_activity(
                            f"[{task_name} v{version}] Retryable build error — revising to v{version + 1}: {exc}",
                            batch_id=self.batch_id,
                            task_id=task_id,
                            step=int((memory_db.get_task(task_id) or {}).get("current_step", 4)),
                            level="WARN",
                        )
                        memory_db.record_protocol_failure("build_retry", str(exc)[:240])
                        hardening_feedback = (
                            f"Previous build attempt failed with retryable LLM/protocol error:\n{exc}\n"
                            "Regenerate complete artifacts as compact JSON/Markdown only. No tool calls."
                        )
                        version += 1
                        continue
                    memory_db.upsert_worker_job(
                        job_id=job_id,
                        batch_id=self.batch_id,
                        task_id=task_id,
                        worker_pool="builder",
                        worker_slot=worker_slot,
                        role="Builder & Verifier",
                        step=int((memory_db.get_task(task_id) or {}).get("current_step", 4)),
                        status="FAILED",
                        detail=str(exc),
                    )
                    memory_db.decay_unhelpful_patterns(str(exc))
                    memory_db.retire_task(
                        task_id,
                        reason=f"Build/Verify error: {exc}",
                        calibration_evidence=str(exc),
                        useful_components=[
                            rel
                            for rel in ("instruction.md", "solution/reference.py")
                            if (package_dir / rel).exists()
                        ],
                        lessons_learned=(
                            "Emit complete JSON artifacts only; reference.py needs CLI main; never tool_call/exploration prose."
                        ),
                    )
                    return False

            memory_db.decay_unhelpful_patterns("exhausted revision budget before oracle/nop")
            memory_db.retire_task(
                task_id,
                reason="Exhausted revision budget before passing Oracle + NOP gates",
                calibration_evidence="Failed Oracle=1/NOP=0 or retryable LLM errors repeatedly",
                useful_components=["instruction.md" if (package_dir / "instruction.md").exists() else ""],
                lessons_learned=(
                    "On LLM protocol failures, retry with JSON-only + complete reference.py CLI main before defect injection."
                ),
            )
            return False

        except Exception as exc:
            memory_db.upsert_worker_job(
                job_id=job_id,
                batch_id=self.batch_id,
                task_id=task_id,
                worker_pool="builder",
                worker_slot=worker_slot,
                role="Builder & Verifier",
                step=int((memory_db.get_task(task_id) or {}).get("current_step", 4)),
                status="FAILED",
                detail=str(exc),
            )
            memory_db.decay_unhelpful_patterns(str(exc))
            memory_db.retire_task(
                task_id,
                reason=f"Build/Verify error: {exc}",
                calibration_evidence=str(exc),
                useful_components=[
                    rel
                    for rel in ("instruction.md", "solution/reference.py")
                    if (package_dir / rel).exists()
                ],
                lessons_learned=(
                    "Emit complete JSON artifacts only; reference.py needs CLI main; never tool_call/exploration prose."
                ),
            )
            return False

    def _calibrate_and_harden_candidate(self, task_id: str, worker_slot: str) -> None:
        """
        Execute Steps 15-20 in Calibration / Hardening / Qualification loop:
          15: 5 isolated blind solvers
          16: Solver-critic-fixer teams + Proxy models + Red-team recall probe
          17: Review genuine failures + recompute 14-factor ranking
          18: Structurally harden (up to max_revisions) or Qualify
          19-20: Package, audit, commit, archive & report
        """
        task = memory_db.get_task(task_id)
        if not task or task.get("stage") in {"QUALIFIED", "RETIRED"}:
            return

        task_name = task["task_name"]
        scratch_dir = Path(task["scratch_dir"] or (SCRATCH_ROOT / task_name))
        package_dir = Path(task["package_dir"] or (scratch_dir / "package"))
        custom_cmd = str(self.batch.get("custom_grade_cmd", "") or "")
        max_rev = int(task.get("max_revisions") or self.batch.get("max_revisions", 10))

        blind_models_raw = str(
            self.batch.get("blind_models_csv")
            or os.environ.get("BLIND_SOLVER_MODELS", "gpt-4o,gpt-4o-mini,o3-mini,gpt-4.1,gpt-4o")
        )
        blind_models = [m.strip() for m in blind_models_raw.split(",") if m.strip()] or ["gpt-4o"]
        blind_slots = [blind_models[i % len(blind_models)] for i in range(5)]

        proxy_raw = str(
            self.batch.get("proxy_models_csv")
            or os.environ.get("PROXY_MODELS", "gpt-4o-mini,o3-mini")
        )
        proxy_models = [m.strip() for m in proxy_raw.split(",") if m.strip()][:2]

        memory_db.set_llm_context(
            batch_id=self.batch_id, task_id=task_id, worker_slot=worker_slot
        )
        job_id = memory_db.upsert_worker_job(
            batch_id=self.batch_id,
            task_id=task_id,
            worker_pool="calibration",
            worker_slot=worker_slot,
            role="Calibrator & Hardener",
            step=15,
            status="RUNNING",
            detail=f"Calibrating `{task_name}`...",
        )

        try:
            while True:
                task = memory_db.get_task(task_id)
                if not task or task.get("stage") in {"QUALIFIED", "RETIRED"}:
                    return
                ok, reason = self._check_budget_or_stop()
                if not ok or self._target_reached():
                    return

                version = int(task.get("version", 1))
                instruction_md = (package_dir / "instruction.md").read_text(encoding="utf-8")
                deployed_py = (package_dir / "environment" / "deployed_program.py").read_text(encoding="utf-8")
                reference_py = (package_dir / "solution" / "reference.py").read_text(encoding="utf-8")
                frozen_hashes = json.loads(task.get("frozen_hashes_json") or "{}")
                concept = {
                    "task_name": task_name,
                    "domain": task.get("domain", "Systems"),
                    "concept_summary": task.get("concept_summary", ""),
                    "difficulty_clusters": json.loads(task.get("difficulty_clusters_json") or "[]"),
                }

                # --- STEP 15: Run 5 isolated blind solvers (parallel across key pool) ---
                self._set_task_step(
                    task_id,
                    "CALIBRATING",
                    15,
                    f"[{task_name} v{version}] Step 15/20: Running 5 blind solvers in parallel...",
                )
                ok, _ = self._check_budget_or_stop()
                if not ok or self._target_reached():
                    return

                calib_snap = memory_db.snapshot_llm_context()
                key_n = max(1, memory_db.api_key_pool_size())

                def _run_one_blind(idx: int) -> Dict[str, Any]:
                    slot = f"blind-{idx}"
                    model_name = blind_slots[idx - 1]
                    bdir = scratch_dir / slot
                    shutil.rmtree(bdir, ignore_errors=True)
                    bdir.mkdir(parents=True, exist_ok=True)
                    # Real isolation: ONLY instruction.md + environment/*
                    shutil.copy2(package_dir / "instruction.md", bdir / "instruction.md")
                    shutil.copytree(package_dir / "environment", bdir / "environment")

                    rid = f"run_{task_id}_v{version}_{slot}"
                    memory_db.upsert_solver_run(
                        run_id=rid,
                        task_id=task_id,
                        version=version,
                        slot=slot,
                        model_name=model_name,
                        reward=0,
                        run_status="RUNNING",
                    )
                    solve_res = memory_db.run_with_llm_context(
                        calib_snap,
                        agents.run_blind_solver_agent,
                        api_key_index=(idx - 1) % key_n,
                        slot=slot,
                        model_name=model_name,
                        blind_dir=bdir,
                    )

                    grade_dir = scratch_dir / f"grade-{slot}"
                    shutil.rmtree(grade_dir, ignore_errors=True)
                    shutil.copytree(package_dir, grade_dir)
                    shutil.copy2(
                        bdir / "environment" / "deployed_program.py",
                        grade_dir / "environment" / "deployed_program.py",
                    )
                    try:
                        g_res = _execute_harbor_task(
                            task_dir=grade_dir,
                            agent_mode="nop",
                            custom_grade_cmd=custom_cmd,
                            perf_sem=self.perf_sem,
                        )
                    finally:
                        shutil.rmtree(grade_dir, ignore_errors=True)

                    reward = int(g_res["reward"])
                    memory_db.upsert_solver_run(
                        run_id=rid,
                        task_id=task_id,
                        version=version,
                        slot=slot,
                        model_name=model_name,
                        reward=reward,
                        checks_passed=g_res["checks_passed"],
                        checks_failed=g_res["checks_failed"],
                        failure_family=g_res["failure_family"],
                        patch_lines=solve_res["patch_lines"],
                        run_status="PASS (1)" if reward == 1 else "FAIL (0)",
                        duration_sec=g_res["duration_sec"],
                        raw_logs=g_res["raw_logs"],
                        trajectory=solve_res["trajectory"],
                    )
                    return {
                        "idx": idx,
                        "slot": slot,
                        "model_name": model_name,
                        "reward": reward,
                        "checks_passed": g_res["checks_passed"],
                        "checks_failed": g_res["checks_failed"],
                        "failure_family": g_res["failure_family"],
                        "patch_lines": solve_res["patch_lines"],
                        "raw_logs": g_res["raw_logs"],
                        "trajectory": solve_res["trajectory"],
                        "repaired_code": solve_res.get("repaired_code", ""),
                    }

                blind_workers = min(5, key_n)
                with ThreadPoolExecutor(max_workers=blind_workers, thread_name_prefix="blind") as blind_pool:
                    blind_ordered = list(blind_pool.map(_run_one_blind, range(1, 6)))

                blind_runs: List[Dict[str, Any]] = []
                blind_patches: List[str] = []
                blind_pass_count = 0
                for br in blind_ordered:
                    if int(br["reward"]) == 1:
                        blind_pass_count += 1
                    blind_patches.append(str(br.get("repaired_code") or ""))
                    blind_runs.append({k: v for k, v in br.items() if k not in {"idx", "repaired_code"}})
                memory_db.update_task_fields(task_id, blind_pass_count=blind_pass_count)

                # --- STEP 16: Solver-Critic-Fixer Teams + Proxy Models + Red-Team Probe ---
                self._set_task_step(task_id, "CALIBRATING", 16, f"[{task_name} v{version}] Step 16/20: Running solver-critic-fixer team & proxy models...")
                critic_runs: List[Dict[str, Any]] = []
                team_dir = scratch_dir / "critic-1"
                shutil.rmtree(team_dir, ignore_errors=True)
                team_dir.mkdir(parents=True, exist_ok=True)
                shutil.copy2(package_dir / "instruction.md", team_dir / "instruction.md")
                shutil.copytree(package_dir / "environment", team_dir / "environment")
                team_res = agents.run_solver_critic_fixer_team(
                    slot="critic-1", model_name=blind_slots[0], team_dir=team_dir
                )
                grade_dir = scratch_dir / "grade-critic-1"
                shutil.rmtree(grade_dir, ignore_errors=True)
                shutil.copytree(package_dir, grade_dir)
                shutil.copy2(
                    team_dir / "environment" / "deployed_program.py",
                    grade_dir / "environment" / "deployed_program.py",
                )
                try:
                    c_g = _execute_harbor_task(
                        task_dir=grade_dir,
                        agent_mode="nop",
                        custom_grade_cmd=custom_cmd,
                        perf_sem=self.perf_sem,
                    )
                finally:
                    shutil.rmtree(grade_dir, ignore_errors=True)

                memory_db.upsert_solver_run(
                    run_id=f"run_{task_id}_v{version}_critic-1",
                    task_id=task_id,
                    version=version,
                    slot="critic-1",
                    model_name=f"{blind_slots[0]} (team)",
                    reward=c_g["reward"],
                    checks_passed=c_g["checks_passed"],
                    checks_failed=c_g["checks_failed"],
                    failure_family=c_g["failure_family"],
                    patch_lines=team_res["patch_lines"],
                    run_status="PASS (1)" if c_g["reward"] == 1 else "FAIL (0)",
                    duration_sec=c_g["duration_sec"],
                    raw_logs=c_g["raw_logs"],
                    trajectory=team_res["trajectory"],
                )
                critic_runs.append(
                    {
                        "slot": "critic-1",
                        "model_name": blind_slots[0],
                        "reward": c_g["reward"],
                        "checks_passed": c_g["checks_passed"],
                        "checks_failed": c_g["checks_failed"],
                        "failure_family": c_g["failure_family"],
                        "patch_lines": team_res["patch_lines"],
                        "raw_logs": c_g["raw_logs"],
                        "trajectory": team_res["trajectory"],
                    }
                )

                proxy_runs: List[Dict[str, Any]] = []
                for p_idx, p_model in enumerate(proxy_models, start=1):
                    pdir = scratch_dir / f"proxy-{p_idx}"
                    shutil.rmtree(pdir, ignore_errors=True)
                    pdir.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(package_dir / "instruction.md", pdir / "instruction.md")
                    shutil.copytree(package_dir / "environment", pdir / "environment")
                    pres = agents.run_blind_solver_agent(
                        slot=f"proxy-{p_idx}", model_name=p_model, blind_dir=pdir
                    )
                    gdir = scratch_dir / f"grade-proxy-{p_idx}"
                    shutil.rmtree(gdir, ignore_errors=True)
                    shutil.copytree(package_dir, gdir)
                    shutil.copy2(
                        pdir / "environment" / "deployed_program.py",
                        gdir / "environment" / "deployed_program.py",
                    )
                    try:
                        pg = _execute_harbor_task(
                            task_dir=gdir,
                            agent_mode="nop",
                            custom_grade_cmd=custom_cmd,
                            perf_sem=self.perf_sem,
                        )
                    finally:
                        shutil.rmtree(gdir, ignore_errors=True)
                    proxy_runs.append(
                        {
                            "slot": f"proxy-{p_idx}",
                            "model_name": p_model,
                            "reward": pg["reward"],
                            "checks_passed": pg["checks_passed"],
                            "checks_failed": pg["checks_failed"],
                            "failure_family": pg["failure_family"],
                            "patch_lines": pres["patch_lines"],
                        }
                    )
                    memory_db.upsert_solver_run(
                        run_id=f"run_{task_id}_v{version}_proxy-{p_idx}",
                        task_id=task_id,
                        version=version,
                        slot=f"proxy-{p_idx}",
                        model_name=p_model,
                        reward=pg["reward"],
                        checks_passed=pg["checks_passed"],
                        checks_failed=pg["checks_failed"],
                        failure_family=pg["failure_family"],
                        patch_lines=pres["patch_lines"],
                        run_status="PASS (1)" if pg["reward"] == 1 else "FAIL (0)",
                        duration_sec=pg["duration_sec"],
                        raw_logs=pg["raw_logs"],
                        trajectory=pres["trajectory"],
                    )

                probes = agents.compute_patch_convergence_and_red_team(
                    instruction_md=instruction_md,
                    original_code=deployed_py,
                    blind_patches=blind_patches,
                    expected_defect_axes=concept.get("difficulty_clusters", []),
                )

                # --- STEP 17: Review genuine failures ---
                self._set_task_step(task_id, "CALIBRATING", 17, f"[{task_name} v{version}] Step 17/20: Reviewing genuine failures & updating ranking...")
                ambiguity_failures = 0
                best_chk_frac = 0.0
                failure_families = set()
                for br in blind_runs:
                    diag = memory_db.analyze_solver_run(
                        task_id=task_id,
                        version=version,
                        slot=br["slot"],
                        model_name=br["model_name"],
                        reward=br["reward"],
                        checks_passed=br["checks_passed"],
                        checks_failed=br["checks_failed"],
                        patch_lines=br["patch_lines"],
                        raw_logs=br["raw_logs"],
                        trajectory=br["trajectory"],
                        instruction_md=instruction_md,
                    )
                    if not bool(diag.get("was_requirement_public", True)) or diag.get("failure_family") in {"ambiguity", "environment"}:
                        ambiguity_failures += 1
                    if br["reward"] == 0 and br["failure_family"] != "none":
                        failure_families.add(br["failure_family"])
                    tot_c = br["checks_passed"] + br["checks_failed"]
                    if tot_c > 0:
                        best_chk_frac = max(best_chk_frac, br["checks_passed"] / tot_c)

                solve_prelim = round(blind_pass_count / 5.0, 3)
                solve_critic = round(sum(r["reward"] for r in critic_runs) / max(1, len(critic_runs)), 3)
                memory_db.finalize_prior_interventions(task_id, version, solve_prelim)

                memory_db.update_task_fields(
                    task_id,
                    solve_rate_prelim=solve_prelim,
                    solve_rate_critic=solve_critic,
                    best_check_fraction=round(best_chk_frac, 3),
                    failure_family_diversity=len(failure_families),
                    patch_convergence=probes["patch_convergence"],
                    red_team_recall=probes["red_team_recall"],
                    ambiguity_failures=ambiguity_failures,
                    proxy_results_json=json.dumps(proxy_runs),
                )
                score, _ = memory_db.compute_candidate_ranking(task_id)

                # --- STEP 18: Structurally harden or qualify ---
                self._set_task_step(task_id, "HARDENING", 18, f"[{task_name} v{version}] Step 18/20: Evaluating qualification gate ({blind_pass_count}/5, critic={solve_critic})...")
                qualified_ok = (
                    ambiguity_failures == 0
                    and blind_pass_count <= 1
                    and solve_critic <= 0.5
                    and probes["red_team_recall"] < 0.80
                )
                if qualified_ok:
                    with self._qualify_lock:
                        if self._target_reached():
                            memory_db.retire_task(
                                task_id,
                                reason="Target qualified batch quota already satisfied",
                                calibration_evidence=f"Blind {blind_pass_count}/5, score={score}",
                                useful_components=["full_verified_package"],
                                lessons_learned="Strong backup candidate.",
                            )
                            return

                    # --- STEP 19: Package and audit ---
                    self._set_task_step(task_id, "QUALIFIED", 19, f"[{task_name} v{version}] Step 19/20: Writing README & auditing final package...")
                    oracle_row = next((r for r in memory_db.list_solver_runs(task_id, version) if r["slot"] == "oracle"), {})
                    nop_row = next((r for r in memory_db.list_solver_runs(task_id, version) if r["slot"] == "nop"), {})
                    mut_results = json.loads(task.get("mutation_results_json") or "[]")
                    readme_md = agents.run_readme_agent(
                        task_name=task_name,
                        concept=concept,
                        instruction_md=instruction_md,
                        oracle_run=oracle_row,
                        nop_run=nop_row,
                        blind_runs=blind_runs,
                        critic_runs=critic_runs,
                        proxy_runs=proxy_runs,
                        mutation_results=mut_results,
                        frozen_hashes=frozen_hashes,
                        version=version,
                    )
                    (package_dir / "README.md").write_text(readme_md, encoding="utf-8")
                    audit = _run_package_checks_step13(package_dir, frozen_hashes=frozen_hashes)
                    memory_db.update_task_fields(
                        task_id,
                        package_quality=audit["quality_score"],
                        audit_report_json=json.dumps(audit),
                        package_files_json=json.dumps(audit["files"]),
                    )
                    if not audit["passed"]:
                        raise RuntimeError(f"Step 19 audit error: {'; '.join(audit['errors'])}")

                    # --- STEP 20: Commit, archive, and report ---
                    self._set_task_step(task_id, "QUALIFIED", 20, f"[{task_name} v{version}] Step 20/20: Committing, archiving & reporting...")
                    auto_push = bool(self.batch.get("auto_git_push", 0))
                    auto_zip = bool(self.batch.get("auto_zip", 1))
                    branch_name, commit_sha = _commit_task_step20(
                        package_dir=package_dir,
                        task_name=task_name,
                        version=version,
                        auto_push=auto_push,
                    )
                    archive_path = ""
                    if auto_zip:
                        zp, _ = export_task_archives(package_dir, task_name, version)
                        archive_path = str(zp)

                    memory_db.update_task_fields(
                        task_id,
                        stage="QUALIFIED",
                        status="COMMITTED",
                        branch_name=branch_name,
                        commit_sha=commit_sha,
                        archive_path=archive_path,
                    )
                    memory_db.compute_candidate_ranking(task_id)
                    memory_db.upsert_worker_job(
                        job_id=job_id,
                        batch_id=self.batch_id,
                        task_id=task_id,
                        worker_pool="calibration",
                        worker_slot=worker_slot,
                        role="Calibrator & Packager",
                        step=20,
                        status="DONE",
                        detail=f"QUALIFIED (`{task_name}` v{version}, score={score})",
                    )
                    memory_db.log_activity(
                        f"QUALIFIED `{task_name}` v{version} (Blind {blind_pass_count}/5, Critic {solve_critic}, Score {score}) -> committed `{branch_name}`",
                        batch_id=self.batch_id,
                        task_id=task_id,
                        step=20,
                        level="SUCCESS",
                    )
                    memory_db.promote_patterns_after_gate_success(
                        task_id,
                        detail=f"QUALIFIED blind={blind_pass_count}/5 critic={solve_critic} score={score}",
                    )
                    return

                # Need hardening or retirement
                if version >= max_rev:
                    memory_db.decay_unhelpful_patterns(
                        f"max revisions exhausted blind={blind_pass_count}/5 critic={solve_critic}"
                    )
                    memory_db.retire_task(
                        task_id,
                        reason=f"Reached max revisions ({max_rev}): blind={blind_pass_count}/5, critic={solve_critic}, ambiguity={ambiguity_failures}",
                        calibration_evidence=f"Latest blind solve rate {solve_prelim}, patch convergence {probes['patch_convergence']}",
                        useful_components=["instruction.md", "tests/cases.py"],
                        lessons_learned="Retire tasks that remain brittle or over-solvable after maximum structural revisions.",
                    )
                    memory_db.upsert_worker_job(
                        job_id=job_id,
                        batch_id=self.batch_id,
                        task_id=task_id,
                        worker_pool="calibration",
                        worker_slot=worker_slot,
                        role="Calibrator & Hardener",
                        step=18,
                        status="DONE",
                        detail="Retired at max_revisions",
                    )
                    return

                # Run symptom-driven structural hardening -> re-enter Steps 4-14 for v+1
                symptoms = agents.detect_hardening_symptoms(
                    blind_runs=blind_runs,
                    critic_runs=critic_runs,
                    patch_convergence=probes["patch_convergence"],
                    red_team_recall=probes["red_team_recall"],
                    ref_runtime_margin=float(task.get("ref_runtime_margin") or 0.5),
                )
                hard_out = agents.run_hardening_agent(
                    concept=concept,
                    instruction_md=instruction_md,
                    reference_py=reference_py,
                    deployed_program_py=deployed_py,
                    blind_runs=blind_runs,
                    critic_runs=critic_runs,
                    symptoms=symptoms,
                    learned_context=memory_db.get_memory_context_for_agents(
                        task_id=task_id, exclude_batch_id=self.batch_id
                    ),
                    version=version,
                )

                next_version = version + 1
                memory_db.record_intervention(
                    task_id=task_id,
                    version_from=version,
                    version_to=next_version,
                    symptom=hard_out["primary_symptom"],
                    intervention_type=hard_out["intervention_type"],
                    intervention_summary=hard_out["intervention_summary"],
                    clusters_added=hard_out["new_clusters"],
                    solve_rate_before=solve_prelim,
                )
                if hard_out.get("pattern_description") and hard_out.get("rule_prompt"):
                    memory_db.upsert_learned_pattern(
                        category="structural_hardening",
                        pattern_description=hard_out["pattern_description"],
                        rule_prompt=hard_out["rule_prompt"],
                        symptom=hard_out["primary_symptom"],
                        intervention_template=hard_out["intervention_summary"],
                    )

                history = json.loads(task.get("hardening_history_json") or "[]")
                history.append(
                    {
                        "version": version,
                        "blind_pass_count": blind_pass_count,
                        "solve_critic": solve_critic,
                        "symptoms": symptoms,
                        "intervention_type": hard_out["intervention_type"],
                        "clusters_added": hard_out["new_clusters"],
                    }
                )
                new_clusters = list(concept.get("difficulty_clusters", [])) + hard_out["new_clusters"]
                memory_db.update_task_fields(
                    task_id,
                    status="HARDENING",
                    stage="HARDENING",
                    version=next_version,
                    difficulty_clusters_json=json.dumps(new_clusters),
                    hardening_history_json=json.dumps(history),
                )
                memory_db.log_activity(
                    f"[{task_name} v{version}] Symptom '{hard_out['primary_symptom']}' -> Hardening v{next_version} ({hard_out['intervention_type']})",
                    batch_id=self.batch_id,
                    task_id=task_id,
                    step=18,
                    level="WARN",
                )

                rebuilt = self._build_and_verify_candidate(
                    task_id,
                    worker_slot=worker_slot,
                    version=next_version,
                    hardening_feedback=hard_out["hardening_feedback"],
                )
                if not rebuilt:
                    return

        except Exception as exc:
            memory_db.upsert_worker_job(
                job_id=job_id,
                batch_id=self.batch_id,
                task_id=task_id,
                worker_pool="calibration",
                worker_slot=worker_slot,
                role="Calibrator & Hardener",
                step=17,
                status="FAILED",
                detail=str(exc),
            )
            memory_db.retire_task(
                task_id,
                reason=f"Calibration failure: {exc}",
                calibration_evidence=str(exc),
                useful_components=["instruction.md", "solution/reference.py"],
                lessons_learned="Inspect verifier isolation and deterministic limits.",
            )

    def run_funnel_batch(self, resume: bool = False) -> None:
        """
        Execute progressive mining & retirement funnel for the configured batch:
          Design Pool -> Design Review Cut (~60%) -> Build+Verify Pool -> Build Cut (~50% or survivors)
          -> Calibration+Hardening Pool -> Qualified Target
        Crash-safe: if resume=True, continues from SQLite state without duplicating completed candidates.
        """
        try:
            self._run_funnel_batch_inner(resume=resume)
        except Exception as exc:
            memory_db.log_activity(
                f"Funnel crash recovered for resume: {exc}",
                batch_id=self.batch_id,
                step=0,
                level="ERROR",
            )
            memory_db.update_batch(
                self.batch_id,
                status="PAUSED",
                stop_reason=f"Transient funnel error (will auto-resume): {exc}"[:500],
                elapsed_sec=self._elapsed_sec(),
            )
            raise

    def _run_funnel_batch_inner(self, resume: bool = False) -> None:
        gen_total = max(1, int(self.batch.get("generate_candidates", 20)))
        target_q = max(1, int(self.batch.get("target_qualified", 3)))
        # Factory line: one hard build (swarm roles) + saturated design/calib stations.
        key_cap = max(1, min(8, memory_db.api_key_pool_size()))
        team_mode = memory_db.build_team_mode()
        if team_mode == "swarm":
            c_build = 1  # hardness: one candidate in BUILD; roles fan across keys
            # Never collapse the other stations — idle keys must keep mining/calibrating.
            c_design = key_cap
            c_calib = key_cap
        else:
            c_design = max(1, min(key_cap, int(self.batch.get("concurrent_design", key_cap))))
            c_build = max(1, min(key_cap, int(self.batch.get("concurrent_builders", key_cap))))
            c_calib = max(1, min(key_cap, int(self.batch.get("calibration_workers", key_cap))))
        # Always clear leftover RUNNING jobs from a prior pause/crash before queueing work.
        swept = memory_db.interrupt_running_worker_jobs(
            batch_id=self.batch_id,
            reason="funnel restart sweep",
        )
        if swept:
            memory_db.log_activity(
                f"Cleared {swept} stale RUNNING/QUEUED worker job(s) before funnel start",
                batch_id=self.batch_id,
                step=1,
                level="WARN",
            )
        memory_db.log_activity(
            f"API key pool={key_cap}; team_mode={team_mode}; race_width={memory_db.build_race_width()}; "
            f"caps D={c_design}/B={c_build}/C={c_calib}",
            batch_id=self.batch_id,
            step=1,
            level="INFO",
        )

        existing_tasks = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
        memory_db.log_activity(
            f"{'Resuming' if resume else 'Starting'} Batch `{self.batch['batch_name']}` "
            f"(domain={self.batch['domain']}, candidates={gen_total}, target={target_q}, pools D={c_design}/B={c_build}/C={c_calib})",
            batch_id=self.batch_id,
            step=1,
            level="INFO",
        )

        # Pipelined funnel: design → build → calib overlap for speed (role-banded API keys).
        max_calib_slots = max(target_q + 2, int(round(max(2, gen_total * 0.3))))
        started_build: set = set()
        started_calib: set = set()
        build_futs: Dict[Any, str] = {}
        calib_futs: Dict[Any, str] = {}
        build_slot_i = 0
        calib_slot_i = 0

        def _submit_builds(build_pool: ThreadPoolExecutor, limit: int) -> None:
            nonlocal build_slot_i
            tasks = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
            design_ready = [
                t
                for t in tasks
                if t["stage"] in {"WAITING", "DESIGNING"} and t["task_id"] not in started_build
            ]
            design_ready.sort(key=lambda x: float(x.get("ranking_score") or 0.0), reverse=True)
            already = [
                t
                for t in tasks
                if t["stage"] in {"BUILDING", "VERIFYING"} and t["task_id"] not in started_build
            ]
            queue = already + design_ready
            for t in queue:
                if len(started_build) >= limit:
                    break
                tid = t["task_id"]
                if tid in started_build:
                    continue
                started_build.add(tid)
                build_slot_i += 1
                fut = build_pool.submit(
                    self._build_and_verify_candidate,
                    tid,
                    f"builder-{(build_slot_i % c_build) + 1}",
                    int(t.get("version") or 1),
                )
                build_futs[fut] = tid
                memory_db.log_activity(
                    f"Pipeline: queued build for `{t.get('task_name')}`",
                    batch_id=self.batch_id,
                    task_id=tid,
                    step=4,
                    level="INFO",
                )

        def _submit_calibs(calib_pool: ThreadPoolExecutor) -> None:
            nonlocal calib_slot_i
            if self._target_reached():
                return
            tasks = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
            ready = [
                t
                for t in tasks
                if t["task_id"] not in started_calib
                and t["stage"] in {"VERIFYING", "CALIBRATING", "HARDENING"}
                and t.get("oracle_reward") == 1
                and t.get("nop_reward") == 0
            ]
            ready.sort(key=lambda x: float(x.get("ranking_score") or 0.0), reverse=True)
            for t in ready:
                if len(started_calib) >= max_calib_slots:
                    break
                tid = t["task_id"]
                if tid in started_calib:
                    continue
                started_calib.add(tid)
                calib_slot_i += 1
                fut = calib_pool.submit(
                    self._calibrate_and_harden_candidate,
                    tid,
                    f"calib-{(calib_slot_i % c_calib) + 1}",
                )
                calib_futs[fut] = tid
                memory_db.log_activity(
                    f"Pipeline: queued calibration for `{t.get('task_name')}`",
                    batch_id=self.batch_id,
                    task_id=tid,
                    step=15,
                    level="INFO",
                )

        needed_design = max(0, gen_total - len(existing_tasks))
        build_survivor_target = max(target_q * 4, 8)

        with ThreadPoolExecutor(max_workers=c_calib, thread_name_prefix="calib") as calib_pool:
            with ThreadPoolExecutor(max_workers=c_build, thread_name_prefix="builder") as build_pool:
                # Resume in-flight builds immediately.
                _submit_builds(build_pool, limit=max(gen_total, build_survivor_target))

                if needed_design > 0:
                    with ThreadPoolExecutor(max_workers=c_design, thread_name_prefix="design") as design_pool:
                        design_futures = [
                            design_pool.submit(self._run_design_worker, (i % c_design) + 1)
                            for i in range(needed_design)
                        ]
                        for fut in as_completed(design_futures):
                            try:
                                fut.result()
                            except Exception as exc:
                                memory_db.log_activity(
                                    f"Design worker failure (continuing): {exc}",
                                    batch_id=self.batch_id,
                                    step=1,
                                    level="WARN",
                                )
                            # Start builds on top designs as they land (don't wait for full wave).
                            _submit_builds(build_pool, limit=max(build_survivor_target, int(gen_total * 0.85)))
                            # Drain finished builds and promote into calib early.
                            done_builds = [f for f in list(build_futs) if f.done()]
                            for bf in done_builds:
                                try:
                                    bf.result()
                                except Exception as exc:
                                    memory_db.log_activity(
                                        f"Build worker failure (continuing): {exc}",
                                        batch_id=self.batch_id,
                                        step=4,
                                        level="WARN",
                                    )
                                build_futs.pop(bf, None)
                                _submit_calibs(calib_pool)
                            ok, reason = self._check_budget_or_stop()
                            if not ok:
                                memory_db.update_batch(self.batch_id, status="STOPPED", stop_reason=reason)
                                return

                # Final design cut → SPARE for non-queued designs
                all_tasks = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
                design_left = [
                    t
                    for t in all_tasks
                    if t["stage"] in {"WAITING", "DESIGNING"} and t["task_id"] not in started_build
                ]
                design_left.sort(key=lambda x: float(x.get("ranking_score") or 0.0), reverse=True)
                # Fill remaining build slots up to survivor target, park the rest.
                _submit_builds(build_pool, limit=max(build_survivor_target, int(len(all_tasks) * 0.85)))
                for idx, t in enumerate(design_left):
                    if t["task_id"] in started_build:
                        continue
                    memory_db.park_task_as_spare(
                        t["task_id"],
                        reason=(
                            f"Design Review deferred (rank after pipeline); "
                            f"novelty={t.get('design_novelty')}"
                        ),
                    )
                    memory_db.log_activity(
                        f"Parked `{t.get('task_name')}` as SPARE (design deferral)",
                        batch_id=self.batch_id,
                        task_id=t["task_id"],
                        step=3,
                        level="INFO",
                    )

                # Finish builds; stream into calibration
                while build_futs:
                    for bf in as_completed(list(build_futs.keys())):
                        try:
                            bf.result()
                        except Exception as exc:
                            memory_db.log_activity(
                                f"Build worker failure (continuing): {exc}",
                                batch_id=self.batch_id,
                                step=4,
                                level="WARN",
                            )
                        build_futs.pop(bf, None)
                        _submit_calibs(calib_pool)
                        ok, reason = self._check_budget_or_stop()
                        if not ok:
                            memory_db.update_batch(self.batch_id, status="STOPPED", stop_reason=reason)
                            return
                        break

                # Park oracle-passed surplus beyond calib slots
                refreshed = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
                surplus = [
                    t
                    for t in refreshed
                    if t.get("oracle_reward") == 1
                    and t.get("nop_reward") == 0
                    and t["task_id"] not in started_calib
                    and t["stage"] in {"VERIFYING", "CALIBRATING", "HARDENING", "SPARE"}
                ]
                surplus.sort(key=lambda x: float(x.get("ranking_score") or 0.0), reverse=True)
                for t in surplus:
                    if len(started_calib) < max_calib_slots:
                        _submit_calibs(calib_pool)
                        continue
                    if t["stage"] != "SPARE":
                        memory_db.park_task_as_spare(
                            t["task_id"],
                            reason=(
                                f"Build Funnel deferred above calib slots={max_calib_slots}; "
                                f"Oracle=1 NOP=0"
                            ),
                        )

                # Wait for calibrations
                while calib_futs and not self._target_reached():
                    for cf in as_completed(list(calib_futs.keys())):
                        try:
                            cf.result()
                        except Exception as exc:
                            memory_db.log_activity(
                                f"Calibration worker failure (continuing): {exc}",
                                batch_id=self.batch_id,
                                step=15,
                                level="WARN",
                            )
                        calib_futs.pop(cf, None)
                        if self._target_reached():
                            break
                        break

        # Phase 3b: Spare re-entry — if qualification target unmet, revive SPARE pool.
        ok, stop_reason = self._check_budget_or_stop()
        if ok and not self._target_reached():
            spares = memory_db.list_spare_tasks(self.batch_id, limit=80)
            if spares:
                spare_calib = [
                    t
                    for t in spares
                    if t.get("oracle_reward") == 1 and t.get("nop_reward") == 0
                ]
                spare_build = [
                    t
                    for t in spares
                    if not (t.get("oracle_reward") == 1 and t.get("nop_reward") == 0)
                ]
                need = max(0, target_q - self._qualified_count())
                # Prefer oracle-passed spares for expensive calib; then design spares for build.
                revive_calib = spare_calib[: max(need + 1, min(len(spare_calib), 4))]
                revive_build = spare_build[: max(need * 2, min(len(spare_build), 6))]

                if revive_calib or revive_build:
                    memory_db.log_activity(
                        f"Spare re-entry: promoting {len(revive_calib)} oracle SPARE→calib, "
                        f"{len(revive_build)} design SPARE→build (need {need} more QUALIFIED)",
                        batch_id=self.batch_id,
                        step=14,
                        level="INFO",
                    )

                if revive_build and not self._target_reached():
                    for t in revive_build:
                        memory_db.update_task_fields(
                            t["task_id"], stage="WAITING", status="ACTIVE", reject_reason=""
                        )
                    with ThreadPoolExecutor(max_workers=c_build, thread_name_prefix="spare-build") as pool:
                        futures = {
                            pool.submit(
                                self._build_and_verify_candidate,
                                t["task_id"],
                                f"spare-builder-{(i % c_build) + 1}",
                                int(t.get("version") or 1),
                            ): t["task_id"]
                            for i, t in enumerate(revive_build)
                        }
                        for fut in as_completed(futures):
                            fut.result()
                            ok, reason = self._check_budget_or_stop()
                            if not ok or self._target_reached():
                                break

                    # Newly verified spares join calib queue
                    refreshed_spares = memory_db.list_tasks(batch_id=self.batch_id, limit=500)
                    newly_ready = [
                        t
                        for t in refreshed_spares
                        if t["task_id"] in {x["task_id"] for x in revive_build}
                        and t.get("oracle_reward") == 1
                        and t.get("nop_reward") == 0
                        and t["stage"] in {"VERIFYING", "CALIBRATING", "HARDENING"}
                    ]
                    for t in newly_ready:
                        if t["task_id"] not in {x["task_id"] for x in revive_calib}:
                            revive_calib.append(t)

                if revive_calib and not self._target_reached():
                    for t in revive_calib:
                        if (memory_db.get_task(t["task_id"]) or {}).get("stage") == "SPARE":
                            memory_db.update_task_fields(
                                t["task_id"], stage="CALIBRATING", status="ACTIVE", reject_reason=""
                            )
                    with ThreadPoolExecutor(max_workers=c_calib, thread_name_prefix="spare-calib") as pool:
                        futures = [
                            pool.submit(
                                self._calibrate_and_harden_candidate,
                                t["task_id"],
                                f"spare-calib-{(i % c_calib) + 1}",
                            )
                            for i, t in enumerate(revive_calib)
                        ]
                        for fut in as_completed(futures):
                            fut.result()
                            if self._target_reached():
                                break

        # Finalize Batch Status
        ok, stop_reason = self._check_budget_or_stop()
        q_count = self._qualified_count()
        if q_count >= target_q:
            memory_db.update_batch(
                self.batch_id,
                status="COMPLETED",
                stop_reason=f"Batch quota satisfied ({q_count}/{target_q} QUALIFIED)",
                elapsed_sec=self._elapsed_sec(),
            )
            if self.batch.get("auto_zip", 1) and q_count > 0:
                try:
                    export_all_verified_zip(batch_id=self.batch_id)
                except Exception:
                    pass
        elif not ok:
            memory_db.update_batch(
                self.batch_id,
                status="BUDGET_REACHED" if "budget" in stop_reason.lower() or "cap" in stop_reason.lower() or "runtime" in stop_reason.lower() else "STOPPED",
                stop_reason=stop_reason,
                elapsed_sec=self._elapsed_sec(),
            )
        else:
            memory_db.update_batch(
                self.batch_id,
                status="COMPLETED",
                stop_reason=f"Funnel finished ({q_count}/{target_q} qualified from {gen_total} generated)",
                elapsed_sec=self._elapsed_sec(),
            )


def run_single_task_pipeline(
    *,
    status_callback: Callable[[str, int, str, str], None],
    should_continue: Callable[[], bool],
    domain: str = "Mixed",
) -> str:
    """Convenience single-task runner wrapping BatchFunnelEngine with generate=1, target=1."""
    batch = memory_db.create_batch(
        {
            "batch_name": f"Single-{time.strftime('%H%M%S')}",
            "domain": domain,
            "generate_candidates": 1,
            "target_qualified": 1,
            "max_revisions": int(os.environ.get("MAX_REVISIONS_PER_TASK", "10")),
            "concurrent_design": 1,
            "concurrent_builders": 1,
            "calibration_workers": 1,
            "perf_graders": 1,
        }
    )
    engine = BatchFunnelEngine(
        batch=batch,
        should_continue=should_continue,
        progress_cb=status_callback,
    )
    engine.run_funnel_batch(resume=False)
    tasks = memory_db.list_tasks(batch_id=batch["batch_id"], limit=5)
    return tasks[0]["task_id"] if tasks else ""
