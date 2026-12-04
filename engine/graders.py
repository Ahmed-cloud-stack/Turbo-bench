"""Infra preflight and serialized/pooled Harbor, Docker, and CUSTOM_GRADE_CMD execution."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from engine import memory_db


def preflight_check(custom_grade_cmd: str = "") -> Tuple[bool, str, str]:
    """
    Fail-closed infrastructure preflight before any grading starts.
    Returns (ok, mode_name, detail_message).
    """
    cmd = (custom_grade_cmd or memory_db.env_str("CUSTOM_GRADE_CMD", "")).strip()
    if cmd:
        return True, "custom_grade_cmd", f"Using CUSTOM_GRADE_CMD: {cmd[:120]}"

    harbor_bin = shutil.which("harbor")
    docker_bin = shutil.which("docker")
    if not harbor_bin or not docker_bin:
        missing = []
        if not docker_bin:
            missing.append("docker")
        if not harbor_bin:
            missing.append("harbor")
        return (
            False,
            "unavailable",
            "Infra preflight failed: missing "
            + ", ".join(missing)
            + " CLI and CUSTOM_GRADE_CMD is not configured. "
            "Install Docker + Harbor or set CUSTOM_GRADE_CMD (e.g. `python3 engine/local_grader.py {task_dir} {agent_mode}`).",
        )

    try:
        proc = subprocess.run(
            [docker_bin, "info"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0:
            return (
                False,
                "unavailable",
                f"Infra preflight failed: Docker daemon is not reachable ({(proc.stderr or proc.stdout).strip()[:200]}).",
            )
    except Exception as exc:
        return False, "unavailable", f"Infra preflight failed checking Docker daemon: {exc}"

    return True, "harbor_docker", f"Harbor ({harbor_bin}) + Docker daemon ready"


def parse_verifier_metrics(logs: str) -> Tuple[int, int, str, int]:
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


def _run_custom_command(
    *,
    cmd_template: str,
    task_dir: Path,
    agent_mode: str,
    model_name: str,
    candidate_path: Optional[Path],
    timeout_sec: int,
) -> subprocess.CompletedProcess[str]:
    formatted = (
        cmd_template.strip()
        .replace("{task_dir}", str(task_dir) if os.name == "nt" else shlex.quote(str(task_dir)))
        .replace("{agent_mode}", agent_mode if os.name == "nt" else shlex.quote(agent_mode))
        .replace("{model_name}", (model_name or "default") if os.name == "nt" else shlex.quote(model_name or "default"))
        .replace("{candidate_py}", str(candidate_path or "") if os.name == "nt" else shlex.quote(str(candidate_path or "")))
    )
    if candidate_path and "{candidate_py}" not in cmd_template and "local_grader.py" in cmd_template:
        q_cand = str(candidate_path) if os.name == "nt" else shlex.quote(str(candidate_path))
        formatted = f"{formatted} {q_cand}"

    env = dict(os.environ)
    env["HARBOR_TASK_DIR"] = str(task_dir)
    env["HARBOR_AGENT_MODE"] = agent_mode
    env["HARBOR_MODEL_NAME"] = model_name or "default"
    if candidate_path:
        env["HARBOR_CANDIDATE_PY"] = str(candidate_path)

    if os.name == "nt":
        # Windows-safe execution without requiring bash
        args = ["cmd", "/c", formatted]
    else:
        shell_bin = shutil.which("bash") or "/bin/sh"
        args = [shell_bin, "-lc", formatted]

    return subprocess.run(
        args,
        cwd=str(memory_db.ROOT_DIR),
        env=env,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )


def execute_grade(
    *,
    task_dir: Path,
    agent_mode: str,
    model_name: str = "",
    custom_grade_cmd: str = "",
    candidate_path: Optional[Path] = None,
    perf_sem: Optional[threading.Semaphore] = None,
    timeout_sec: int = 0,
) -> Dict[str, Any]:
    """
    Execute Harbor grading (or CUSTOM_GRADE_CMD), pooled by PERFORMANCE_GRADERS.
    Fails closed if infra preflight fails.
    """
    cmd = (custom_grade_cmd or memory_db.env_str("CUSTOM_GRADE_CMD", "")).strip()
    ok, mode_name, detail = preflight_check(cmd)
    if not ok:
        raise RuntimeError(detail)

    if not timeout_sec or timeout_sec <= 0:
        timeout_sec = max(60, memory_db.env_int("HARBOR_TIMEOUT_SEC", 240))

    def _run_unlocked() -> Dict[str, Any]:
        started = time.monotonic()
        if mode_name == "custom_grade_cmd" or (agent_mode == "candidate" and candidate_path is not None):
            if mode_name == "custom_grade_cmd":
                proc = _run_custom_command(
                    cmd_template=cmd,
                    task_dir=task_dir,
                    agent_mode=agent_mode,
                    model_name=model_name,
                    candidate_path=candidate_path,
                    timeout_sec=timeout_sec,
                )
                grader_label = "custom_grade_cmd"
            else:
                local_script = memory_db.ROOT_DIR / "engine" / "local_grader.py"
                proc = subprocess.run(
                    [sys.executable, "-B", str(local_script), str(task_dir), "candidate", str(candidate_path)],
                    cwd=str(memory_db.ROOT_DIR),
                    capture_output=True,
                    text=True,
                    timeout=timeout_sec,
                    check=False,
                )
                grader_label = "local_candidate_sandbox"
            duration = round(time.monotonic() - started, 3)
            logs = (proc.stdout or "") + "\n" + (proc.stderr or "")
            passed, failed, family, patch_lines = parse_verifier_metrics(logs)
            reward = 1 if (proc.returncode == 0 and failed == 0 and passed > 0) else 0
            if reward == 0 and family == "none":
                family = "semantic"
            return {
                "grader": grader_label,
                "agent_mode": agent_mode,
                "reward": reward,
                "checks_passed": passed,
                "checks_failed": failed,
                "failure_family": family,
                "patch_lines": patch_lines,
                "duration_sec": duration,
                "raw_logs": logs,
            }

        harbor_bin = shutil.which("harbor")
        if not harbor_bin:
            raise RuntimeError("harbor CLI missing after preflight")

        jobs_dir = task_dir / ".harbor_jobs" / f"{agent_mode}_{uuid.uuid4().hex[:8]}"
        jobs_dir.mkdir(parents=True, exist_ok=True)
        h_cmd = [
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
            h_cmd.extend(["--model", model_name])

        proc = subprocess.run(
            h_cmd,
            cwd=str(task_dir),
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        duration = round(time.monotonic() - started, 3)
        logs = (proc.stdout or "") + "\n" + (proc.stderr or "")
        reward = 0
        reward_files = list(jobs_dir.rglob("reward.txt"))
        if reward_files:
            raw_r = reward_files[-1].read_text(encoding="utf-8", errors="replace").strip()
            reward = 1 if raw_r.startswith("1") else 0
        for txt_log in sorted(jobs_dir.rglob("*.log")) + sorted(jobs_dir.rglob("test-stdout.txt")):
            logs += "\n" + txt_log.read_text(encoding="utf-8", errors="replace")[:30_000]
        shutil.rmtree(jobs_dir, ignore_errors=True)
        passed, failed, family, patch_lines = parse_verifier_metrics(logs)
        if reward == 0 and family == "none":
            family = "semantic"
        return {
            "grader": "harbor_docker",
            "agent_mode": agent_mode,
            "reward": reward,
            "checks_passed": passed,
            "checks_failed": failed,
            "failure_family": family,
            "patch_lines": patch_lines,
            "duration_sec": duration,
            "raw_logs": logs,
        }

    if perf_sem is not None:
        with perf_sem:
            return _run_unlocked()
    return _run_unlocked()
