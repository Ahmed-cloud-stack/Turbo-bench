"""Crash-safe SQLite WAL memory engine, adaptive key pool, and fenced-artifact OpenAI client."""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

ROOT_DIR = Path(__file__).resolve().parent.parent
ENV_PATH = Path(os.environ.get("FACTORY_ENV_PATH") or (ROOT_DIR / ".env")).resolve()
DB_PATH = Path(os.environ.get("FACTORY_DB_PATH") or (ROOT_DIR / "data" / "factory.db")).resolve()
EXEMPLARS_ROOT = Path(os.environ.get("FACTORY_EXEMPLARS_DIR") or (ROOT_DIR / "exemplars")).resolve()

_DB_LOCK = threading.RLock()
_LLM_CTX = threading.local()
_KEY_HEALTH_LOCK = threading.Lock()
_KEY_COOLDOWN_UNTIL: Dict[int, float] = {}

VALID_STAGES = {
    "WAITING",
    "DESIGNING",
    "SPARE",
    "BUILDING",
    "VERIFYING",
    "CALIBRATING",
    "HARDENING",
    "QUALIFIED",
    "RETIRED",
}

VALID_TASK_STATUSES = {
    "ACTIVE",
    "HARDENING",
    "VERIFIED_HARD",
    "COMMITTED",
    "REJECTED",
    "RETIRED",
}

VALID_FAILURE_FAMILIES = {
    "semantic",
    "performance",
    "memory",
    "patch_budget",
    "serialization",
    "rollback",
    "environment",
    "ambiguity",
    "none",
}


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def load_env_file(path: Optional[Path] = None) -> Dict[str, str]:
    target = path or ENV_PATH
    if not target.exists():
        example = ROOT_DIR / ".env.example"
        if not example.exists():
            return {}
        target = example
    parsed: Dict[str, str] = {}
    try:
        for raw in target.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            key = k.strip()
            val = v.strip()
            if (val.startswith('"') and val.endswith('"')) or (val.startswith("'") and val.endswith("'")):
                val = val[1:-1]
            if key:
                parsed[key] = val
    except OSError:
        return {}
    return parsed


def env_str(key: str, fallback: str = "") -> str:
    file_vals = load_env_file()
    raw = os.environ.get(key)
    if raw is None:
        raw = file_vals.get(key, fallback)
    return str(raw if raw is not None else fallback).strip()


def env_int(key: str, fallback: int) -> int:
    try:
        return int(env_str(key, str(fallback)))
    except (TypeError, ValueError):
        return fallback


def env_float(key: str, fallback: float) -> float:
    try:
        return float(env_str(key, str(fallback)))
    except (TypeError, ValueError):
        return fallback


def env_bool(key: str, fallback: bool) -> bool:
    v = env_str(key, "true" if fallback else "false").lower()
    return v in {"1", "true", "yes", "on"}


def list_api_keys() -> List[str]:
    keys: List[str] = []
    seen = set()

    def _push(raw: str) -> None:
        cleaned = raw.strip().strip('"').strip("'")
        if cleaned and "••••" not in cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    multi = env_str("OPENAI_API_KEYS", "")
    if multi:
        for part in re.split(r"[\s,;]+", multi):
            _push(part)
    _push(env_str("OPENAI_API_KEY", ""))
    for i in range(1, 16):
        _push(env_str(f"OPENAI_API_KEY_{i}", ""))
    return keys


def api_key_pool_size() -> int:
    return max(1, len(list_api_keys()))


def build_team_mode() -> str:
    mode = env_str("BUILD_TEAM_MODE", "parallel").lower()
    return mode if mode in {"parallel", "swarm"} else "parallel"


def api_key_index_for_slot(worker_slot: str) -> int:
    """Sticky slot -> key index (0-based) for BUILD_TEAM_MODE=parallel."""
    keys = list_api_keys()
    if not keys:
        return 0
    m = re.search(r"(\d+)$", worker_slot or "")
    if m:
        num = max(1, int(m.group(1)))
        return (num - 1) % len(keys)
    digest = hashlib.sha256((worker_slot or "worker-1").encode("utf-8")).digest()
    return digest[0] % len(keys)


def key_label(key_idx: int) -> str:
    pool = max(1, len(list_api_keys()))
    return f"key#{(key_idx % pool) + 1}"


def mark_key_rate_limited(key_idx: int, cooldown_sec: float = 20.0) -> None:
    with _KEY_HEALTH_LOCK:
        _KEY_COOLDOWN_UNTIL[key_idx] = time.monotonic() + max(2.0, cooldown_sec)


def mark_key_healthy(key_idx: int) -> None:
    with _KEY_HEALTH_LOCK:
        _KEY_COOLDOWN_UNTIL.pop(key_idx, None)


def healthy_key_count() -> int:
    total = len(list_api_keys())
    if total == 0:
        return 1 if is_mock_llm_enabled() else 0
    now = time.monotonic()
    with _KEY_HEALTH_LOCK:
        unhealthy = sum(1 for idx in range(total) if _KEY_COOLDOWN_UNTIL.get(idx, 0.0) > now)
    return max(1, total - unhealthy)


def adaptive_builder_concurrency(configured: int) -> int:
    healthy = max(1, healthy_key_count())
    pool = len(list_api_keys())
    # Reserve headroom on small pools (e.g. 5 keys -> 2 builders * 2 parallel branches = 4 calls + 1 spare)
    smart_cap = max(2, pool // 2) if pool >= 2 else 1
    rpm_cap = max(1, env_int("BUILDER_RPM_CAP", smart_cap))
    return max(1, min(configured, healthy, rpm_cap))


def set_llm_context(
    *,
    batch_id: str = "",
    task_id: str = "",
    worker_slot: str = "builder-1",
    api_key_index: Optional[int] = None,
) -> None:
    _LLM_CTX.batch_id = batch_id
    _LLM_CTX.task_id = task_id
    _LLM_CTX.worker_slot = worker_slot
    _LLM_CTX.api_key_index = (
        api_key_index_for_slot(worker_slot) if api_key_index is None else int(api_key_index)
    )


def get_llm_context() -> Tuple[str, str, str, int]:
    return (
        getattr(_LLM_CTX, "batch_id", ""),
        getattr(_LLM_CTX, "task_id", ""),
        getattr(_LLM_CTX, "worker_slot", "builder-1"),
        int(getattr(_LLM_CTX, "api_key_index", 0)),
    )


def mask_api_key(key: str) -> str:
    c = key.strip()
    if not c:
        return ""
    if len(c) <= 8:
        return "••••••••"
    return f"{c[:4]}••••{c[-4:]}"


def is_mock_llm_enabled() -> bool:
    if env_bool("FACTORY_MOCK_LLM", False):
        return True
    base = env_str("OPENAI_BASE_URL", "")
    return base.startswith("mock://")


def _estimate_cost_usd(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    m = (model_name or "").lower()
    if "lite" in m or "mini" in m or "flash" in m:
        p_rate, c_rate = 0.35, 1.40
    else:
        p_rate, c_rate = 2.50, 10.00
    return round((prompt_tokens * p_rate + completion_tokens * c_rate) / 1_000_000.0, 6)


def _get_connection() -> sqlite3.Connection:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_columns(conn: sqlite3.Connection, table: str, cols_spec: Dict[str, str]) -> None:
    existing = {str(r["name"]) for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name, col_def in cols_spec.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def init_db() -> None:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                  batch_id TEXT PRIMARY KEY,
                  batch_name TEXT NOT NULL,
                  domain TEXT NOT NULL DEFAULT 'Mixed',
                  generate_candidates INTEGER NOT NULL DEFAULT 10,
                  target_qualified INTEGER NOT NULL DEFAULT 3,
                  max_revisions INTEGER NOT NULL DEFAULT 6,
                  concurrent_design INTEGER NOT NULL DEFAULT 2,
                  concurrent_builders INTEGER NOT NULL DEFAULT 2,
                  calibration_workers INTEGER NOT NULL DEFAULT 3,
                  perf_graders INTEGER NOT NULL DEFAULT 1,
                  max_runtime_sec INTEGER NOT NULL DEFAULT 86400,
                  max_token_budget INTEGER NOT NULL DEFAULT 5000000,
                  max_cost_usd REAL NOT NULL DEFAULT 50.0,
                  repository_name TEXT NOT NULL DEFAULT 'harbor-tasks',
                  model_profile TEXT NOT NULL DEFAULT 'sensenova-6.8',
                  blind_models_csv TEXT NOT NULL DEFAULT '',
                  proxy_models_csv TEXT NOT NULL DEFAULT '',
                  auto_package INTEGER NOT NULL DEFAULT 1,
                  auto_zip INTEGER NOT NULL DEFAULT 1,
                  auto_git_push INTEGER NOT NULL DEFAULT 0,
                  custom_grade_cmd TEXT NOT NULL DEFAULT '',
                  tokens_used INTEGER NOT NULL DEFAULT 0,
                  prompt_tokens INTEGER NOT NULL DEFAULT 0,
                  completion_tokens INTEGER NOT NULL DEFAULT 0,
                  estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                  status TEXT NOT NULL DEFAULT 'RUNNING',
                  stop_reason TEXT NOT NULL DEFAULT '',
                  elapsed_sec REAL NOT NULL DEFAULT 0.0,
                  idea_template TEXT NOT NULL DEFAULT '',
                  started_at TEXT NOT NULL,
                  updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS tasks (
                  task_id TEXT PRIMARY KEY,
                  batch_id TEXT NOT NULL DEFAULT '',
                  task_name TEXT NOT NULL UNIQUE,
                  domain TEXT NOT NULL DEFAULT 'Systems',
                  concept_summary TEXT NOT NULL DEFAULT '',
                  concepts_considered_json TEXT NOT NULL DEFAULT '[]',
                  difficulty_clusters_json TEXT NOT NULL DEFAULT '[]',
                  version INTEGER NOT NULL DEFAULT 1,
                  max_revisions INTEGER NOT NULL DEFAULT 6,
                  current_step INTEGER NOT NULL DEFAULT 1,
                  stage TEXT NOT NULL DEFAULT 'WAITING',
                  frozen_hashes_json TEXT NOT NULL DEFAULT '{}',
                  oracle_reward INTEGER,
                  nop_reward INTEGER,
                  blind_pass_count INTEGER NOT NULL DEFAULT 0,
                  status TEXT NOT NULL DEFAULT 'ACTIVE',
                  ranking_score REAL NOT NULL DEFAULT 0.0,
                  ranking_breakdown_json TEXT NOT NULL DEFAULT '{}',
                  design_novelty REAL NOT NULL DEFAULT 0.0,
                  mutation_killed INTEGER NOT NULL DEFAULT 0,
                  mutation_total INTEGER NOT NULL DEFAULT 0,
                  ref_runtime_margin REAL NOT NULL DEFAULT 1.0,
                  solve_rate_prelim REAL NOT NULL DEFAULT 0.0,
                  solve_rate_critic REAL NOT NULL DEFAULT 0.0,
                  best_check_fraction REAL NOT NULL DEFAULT 0.0,
                  failure_family_diversity INTEGER NOT NULL DEFAULT 0,
                  patch_convergence REAL NOT NULL DEFAULT 0.0,
                  red_team_recall REAL NOT NULL DEFAULT 0.0,
                  ambiguity_failures INTEGER NOT NULL DEFAULT 0,
                  package_quality REAL NOT NULL DEFAULT 0.0,
                  proxy_results_json TEXT NOT NULL DEFAULT '[]',
                  mutation_results_json TEXT NOT NULL DEFAULT '[]',
                  hardening_history_json TEXT NOT NULL DEFAULT '[]',
                  retirement_json TEXT NOT NULL DEFAULT '{}',
                  step_timings_json TEXT NOT NULL DEFAULT '{}',
                  checkpoint_json TEXT NOT NULL DEFAULT '{}',
                  oracle_runs_json TEXT NOT NULL DEFAULT '[]',
                  nop_runs_json TEXT NOT NULL DEFAULT '[]',
                  fixture_results_json TEXT NOT NULL DEFAULT '[]',
                  auditor_results_json TEXT NOT NULL DEFAULT '{}',
                  qc_evidence_json TEXT NOT NULL DEFAULT '{}',
                  step_started_at TEXT NOT NULL DEFAULT '',
                  builder_slot TEXT NOT NULL DEFAULT '',
                  tokens_used INTEGER NOT NULL DEFAULT 0,
                  estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
                  branch_name TEXT NOT NULL DEFAULT '',
                  commit_sha TEXT NOT NULL DEFAULT '',
                  updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS task_artifacts (
                  task_id TEXT PRIMARY KEY REFERENCES tasks(task_id) ON DELETE CASCADE,
                  scratch_dir TEXT NOT NULL DEFAULT '',
                  package_dir TEXT NOT NULL DEFAULT '',
                  archive_path TEXT NOT NULL DEFAULT '',
                  reject_reason TEXT NOT NULL DEFAULT '',
                  audit_report_json TEXT NOT NULL DEFAULT '{}',
                  useful_components_json TEXT NOT NULL DEFAULT '[]',
                  package_files_json TEXT NOT NULL DEFAULT '[]'
                );

                CREATE TABLE IF NOT EXISTS solver_runs (
                  run_id TEXT PRIMARY KEY,
                  task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                  version INTEGER NOT NULL,
                  slot TEXT NOT NULL,
                  model_name TEXT NOT NULL DEFAULT '',
                  reward INTEGER NOT NULL DEFAULT 0,
                  checks_passed INTEGER NOT NULL DEFAULT 0,
                  checks_failed INTEGER NOT NULL DEFAULT 0,
                  failure_family TEXT NOT NULL DEFAULT 'none',
                  patch_lines INTEGER NOT NULL DEFAULT 0,
                  run_status TEXT NOT NULL DEFAULT 'COMPLETED',
                  duration_sec REAL NOT NULL DEFAULT 0.0,
                  raw_logs TEXT NOT NULL DEFAULT '',
                  trajectory TEXT NOT NULL DEFAULT '',
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS diagnostics (
                  diag_id TEXT PRIMARY KEY,
                  task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                  version INTEGER NOT NULL,
                  slot TEXT NOT NULL,
                  was_requirement_public INTEGER NOT NULL DEFAULT 1,
                  was_substantive_repair INTEGER NOT NULL DEFAULT 1,
                  identical_failure_cluster TEXT NOT NULL DEFAULT '',
                  symptom TEXT NOT NULL DEFAULT '',
                  intervention TEXT NOT NULL DEFAULT '',
                  root_cause TEXT NOT NULL,
                  hardening_clusters_added TEXT NOT NULL DEFAULT '[]',
                  was_effective INTEGER,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS interventions (
                  intervention_id TEXT PRIMARY KEY,
                  task_id TEXT NOT NULL REFERENCES tasks(task_id) ON DELETE CASCADE,
                  version_from INTEGER NOT NULL,
                  version_to INTEGER NOT NULL,
                  symptom TEXT NOT NULL,
                  intervention_type TEXT NOT NULL,
                  intervention_summary TEXT NOT NULL,
                  clusters_added_json TEXT NOT NULL DEFAULT '[]',
                  solve_rate_before REAL,
                  solve_rate_after REAL,
                  outcome TEXT NOT NULL DEFAULT 'PENDING',
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS learned_patterns (
                  pattern_id TEXT PRIMARY KEY,
                  category TEXT NOT NULL,
                  pattern_description TEXT NOT NULL,
                  rule_prompt TEXT NOT NULL,
                  symptom TEXT NOT NULL DEFAULT '',
                  intervention_template TEXT NOT NULL DEFAULT '',
                  times_triggered INTEGER NOT NULL DEFAULT 1,
                  success_count INTEGER NOT NULL DEFAULT 0,
                  fail_count INTEGER NOT NULL DEFAULT 0,
                  weight_score REAL NOT NULL DEFAULT 1.0,
                  last_outcome_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS worker_jobs (
                  job_id TEXT PRIMARY KEY,
                  batch_id TEXT NOT NULL DEFAULT '',
                  task_id TEXT NOT NULL DEFAULT '',
                  worker_pool TEXT NOT NULL,
                  worker_slot TEXT NOT NULL,
                  role TEXT NOT NULL,
                  step INTEGER NOT NULL DEFAULT 0,
                  status TEXT NOT NULL DEFAULT 'QUEUED',
                  detail TEXT NOT NULL DEFAULT '',
                  started_at TEXT NOT NULL,
                  finished_at TEXT NOT NULL DEFAULT ''
                );

                CREATE TABLE IF NOT EXISTS activity_logs (
                  log_id INTEGER PRIMARY KEY AUTOINCREMENT,
                  batch_id TEXT NOT NULL DEFAULT '',
                  task_id TEXT NOT NULL DEFAULT '',
                  step INTEGER NOT NULL DEFAULT 0,
                  level TEXT NOT NULL DEFAULT 'INFO',
                  message TEXT NOT NULL,
                  created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS accepted_exemplars (
                  exemplar_id TEXT PRIMARY KEY,
                  task_name TEXT NOT NULL UNIQUE,
                  domain TEXT NOT NULL DEFAULT 'Systems',
                  source TEXT NOT NULL DEFAULT 'gdrive',
                  drive_folder_id TEXT NOT NULL DEFAULT '',
                  drive_file_id TEXT NOT NULL DEFAULT '',
                  local_dir TEXT NOT NULL DEFAULT '',
                  instruction_excerpt TEXT NOT NULL DEFAULT '',
                  format_blueprint TEXT NOT NULL DEFAULT '',
                  difficulty_clusters_json TEXT NOT NULL DEFAULT '[]',
                  file_list_json TEXT NOT NULL DEFAULT '[]',
                  imported_at TEXT NOT NULL
                );
                """
            )
            _ensure_columns(
                conn,
                "tasks",
                {
                    "step_timings_json": "TEXT NOT NULL DEFAULT '{}'",
                    "checkpoint_json": "TEXT NOT NULL DEFAULT '{}'",
                    "oracle_runs_json": "TEXT NOT NULL DEFAULT '[]'",
                    "nop_runs_json": "TEXT NOT NULL DEFAULT '[]'",
                    "fixture_results_json": "TEXT NOT NULL DEFAULT '[]'",
                    "auditor_results_json": "TEXT NOT NULL DEFAULT '{}'",
                    "qc_evidence_json": "TEXT NOT NULL DEFAULT '{}'",
                    "step_started_at": "TEXT NOT NULL DEFAULT ''",
                    "builder_slot": "TEXT NOT NULL DEFAULT ''",
                },
            )
            _ensure_columns(
                conn,
                "batches",
                {
                    "idea_template": "TEXT NOT NULL DEFAULT ''",
                },
            )
            _ensure_columns(
                conn,
                "learned_patterns",
                {
                    "fail_count": "INTEGER NOT NULL DEFAULT 0",
                    "weight_score": "REAL NOT NULL DEFAULT 1.0",
                    "last_outcome_at": "TEXT NOT NULL DEFAULT ''",
                },
            )
            conn.commit()
        finally:
            conn.close()
    seed_default_patterns()


def seed_default_patterns() -> None:
    defaults = [
        (
            "pat_fenced_artifacts",
            "llm_io_contract",
            "Emit source code in fenced ```python blocks instead of JSON-escaped megabyte strings.",
            "Always emit python modules inside fenced ```python blocks so long outputs never fail JSON parsing.",
            "json_truncation",
            "Use compact fenced python blocks with explicit helper functions.",
        ),
        (
            "pat_compact_cases_first",
            "build_speed",
            "Generate a compact deterministic cases suite before running stress generation.",
            "Keep Pass-1 cases compact (<= 150 lines) covering oracle, semantic edge cases, and branching rollback.",
            "cases_timeout",
            "Split compact cases (Step 7) from analytical stress extension (Step 8).",
        ),
        (
            "pat_non_recursive_state",
            "essential_difficulty",
            "Enforce iterative stack/undo-log algorithms for deep branching state machines under 256 MiB.",
            "Implement explicit undo-delta stacks rather than recursive cloning to handle >=10,000 depth safely.",
            "memory_or_recursion_failure",
            "Replace recursion or deep-copy snapshots with explicit delta logs.",
        ),
        (
            "pat_public_spec_alignment",
            "alignment",
            "Every verifier assertion and tie-breaker must trace directly to a public rule in instruction.md.",
            "Define canonical sorting keys, rational formatting, and error exit expectations explicitly in instruction.md.",
            "ambiguity_failure",
            "Document exact output schema, tie-breakers, and exit behavior in instruction.md.",
        ),
    ]
    with _DB_LOCK:
        conn = _get_connection()
        try:
            for pid, cat, desc, rule, sym, tmpl in defaults:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO learned_patterns (
                      pattern_id, category, pattern_description, rule_prompt,
                      symptom, intervention_template, times_triggered,
                      success_count, fail_count, weight_score, last_outcome_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, 1, 0, 1.5, ?)
                    """,
                    (pid, cat, desc, rule, sym, tmpl, utc_now_iso()),
                )
            conn.commit()
        finally:
            conn.close()


def log_activity(
    message: str,
    *,
    batch_id: str = "",
    task_id: str = "",
    step: int = 0,
    level: str = "INFO",
) -> None:
    lvl = level if level in {"INFO", "SUCCESS", "WARN", "ERROR"} else "INFO"
    formatted = message if message.startswith("[") else f"[{local_hms()}] {message}"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO activity_logs (batch_id, task_id, step, level, message, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (batch_id, task_id, int(step), lvl, formatted[:2000], utc_now_iso()),
            )
            conn.commit()
        finally:
            conn.close()


def interrupt_running_worker_jobs(batch_id: str = "", reason: str = "operator stop") -> int:
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if batch_id:
                cur = conn.execute(
                    """
                    UPDATE worker_jobs
                    SET status = 'INTERRUPTED', finished_at = ?,
                        detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ' [' || ? || ']', 1, 400) END
                    WHERE batch_id = ? AND status IN ('RUNNING', 'QUEUED')
                    """,
                    (now, f"%{reason}%", reason, batch_id),
                )
            else:
                cur = conn.execute(
                    """
                    UPDATE worker_jobs
                    SET status = 'INTERRUPTED', finished_at = ?,
                        detail = CASE WHEN detail LIKE ? THEN detail ELSE substr(detail || ' [' || ? || ']', 1, 400) END
                    WHERE status IN ('RUNNING', 'QUEUED')
                    """,
                    (now, f"%{reason}%", reason),
                )
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


def recover_interrupted_state() -> Optional[Dict[str, Any]]:
    interrupt_running_worker_jobs(reason="crash recovery")
    with _DB_LOCK:
        conn = _get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM batches WHERE status = 'RUNNING' ORDER BY started_at DESC LIMIT 1"
            ).fetchone()
            if not row:
                return None
            batch = dict(row)
            conn.execute(
                "UPDATE batches SET status = 'PAUSED', stop_reason = ?, updated_at = ? WHERE batch_id = ?",
                ("Recovered from unexpected exit — ready to resume.", utc_now_iso(), batch["batch_id"]),
            )
            conn.commit()
            return batch
        finally:
            conn.close()


def get_batch(batch_id: str) -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def update_batch(batch_id: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {
        "status",
        "stop_reason",
        "elapsed_sec",
        "tokens_used",
        "prompt_tokens",
        "completion_tokens",
        "estimated_cost_usd",
    }
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return
    filtered["updated_at"] = utc_now_iso()
    sets = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [batch_id]
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(f"UPDATE batches SET {sets} WHERE batch_id = ?", vals)
            conn.commit()
        finally:
            conn.close()


def add_batch_usage(batch_id: str, task_id: str, prompt_t: int, comp_t: int, cost: float) -> None:
    total_t = max(0, prompt_t) + max(0, comp_t)
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if batch_id:
                conn.execute(
                    """
                    UPDATE batches
                    SET tokens_used = tokens_used + ?,
                        prompt_tokens = prompt_tokens + ?,
                        completion_tokens = completion_tokens + ?,
                        estimated_cost_usd = ROUND(estimated_cost_usd + ?, 6),
                        updated_at = ?
                    WHERE batch_id = ?
                    """,
                    (total_t, prompt_t, comp_t, cost, now, batch_id),
                )
            if task_id:
                conn.execute(
                    """
                    UPDATE tasks
                    SET tokens_used = tokens_used + ?,
                        estimated_cost_usd = ROUND(estimated_cost_usd + ?, 6),
                        updated_at = ?
                    WHERE task_id = ?
                    """,
                    (total_t, cost, now, task_id),
                )
            conn.commit()
        finally:
            conn.close()


def create_worker_job(
    *,
    batch_id: str,
    task_id: str,
    worker_pool: str,
    worker_slot: str,
    role: str,
    step: int,
    detail: str,
) -> str:
    job_id = f"job_{uuid.uuid4().hex[:10]}"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO worker_jobs (
                  job_id, batch_id, task_id, worker_pool, worker_slot, role,
                  step, status, detail, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ?, '')
                """,
                (job_id, batch_id, task_id, worker_pool, worker_slot, role, int(step), detail[:400], utc_now_iso()),
            )
            conn.commit()
            return job_id
        finally:
            conn.close()


def finish_worker_job(job_id: str, *, status: str = "DONE", detail: str = "", step: Optional[int] = None) -> None:
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if step is not None:
                conn.execute(
                    "UPDATE worker_jobs SET status = ?, detail = ?, step = ?, finished_at = ? WHERE job_id = ?",
                    (status, detail[:400], int(step), now, job_id),
                )
            else:
                conn.execute(
                    "UPDATE worker_jobs SET status = ?, detail = ?, finished_at = ? WHERE job_id = ?",
                    (status, detail[:400], now, job_id),
                )
            conn.commit()
        finally:
            conn.close()


def create_task(
    *,
    batch_id: str,
    task_name: str,
    domain: str,
    concept_summary: str,
    concepts_considered: List[Dict[str, Any]],
    difficulty_clusters: List[str],
    design_novelty: float,
    max_revisions: int,
    builder_slot: str = "",
) -> str:
    task_id = f"task_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    score = round(float(design_novelty) * 25.0 + min(5, len(difficulty_clusters)) * 5.0, 2)
    breakdown = {
        "design_novelty": round(float(design_novelty), 3),
        "independent_clusters": len(difficulty_clusters),
        "oracle_status": "PENDING",
        "nop_status": "PENDING",
        "mutation_coverage": "0/0",
        "fixture_matrix": "PENDING",
        "auditors": "PENDING",
    }
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO tasks (
                  task_id, batch_id, task_name, domain, concept_summary,
                  concepts_considered_json, difficulty_clusters_json,
                  version, max_revisions, current_step, stage,
                  status, ranking_score, ranking_breakdown_json,
                  design_novelty, step_started_at, builder_slot, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 3, 'DESIGNING', 'ACTIVE', ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    batch_id,
                    task_name,
                    domain,
                    concept_summary,
                    json.dumps(concepts_considered),
                    json.dumps(difficulty_clusters),
                    int(max_revisions),
                    score,
                    json.dumps(breakdown),
                    float(design_novelty),
                    now,
                    builder_slot,
                    now,
                ),
            )
            conn.execute("INSERT OR IGNORE INTO task_artifacts (task_id) VALUES (?)", (task_id,))
            conn.commit()
            return task_id
        finally:
            conn.close()


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            row = conn.execute(
                """
                SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason,
                       a.audit_report_json, a.useful_components_json, a.package_files_json
                FROM tasks t
                LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                WHERE t.task_id = ?
                """,
                (task_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def list_batch_tasks(batch_id: str) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                """
                SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason,
                       a.audit_report_json, a.useful_components_json, a.package_files_json
                FROM tasks t
                LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                WHERE t.batch_id = ?
                ORDER BY t.ranking_score DESC, t.updated_at DESC
                """,
                (batch_id,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def update_task(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {
        "version",
        "current_step",
        "stage",
        "frozen_hashes_json",
        "oracle_reward",
        "nop_reward",
        "blind_pass_count",
        "status",
        "ranking_score",
        "ranking_breakdown_json",
        "mutation_killed",
        "mutation_total",
        "ref_runtime_margin",
        "solve_rate_prelim",
        "solve_rate_critic",
        "best_check_fraction",
        "failure_family_diversity",
        "patch_convergence",
        "red_team_recall",
        "ambiguity_failures",
        "package_quality",
        "proxy_results_json",
        "mutation_results_json",
        "hardening_history_json",
        "retirement_json",
        "step_timings_json",
        "checkpoint_json",
        "oracle_runs_json",
        "nop_runs_json",
        "fixture_results_json",
        "auditor_results_json",
        "qc_evidence_json",
        "step_started_at",
        "builder_slot",
        "branch_name",
        "commit_sha",
    }
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return
    filtered["updated_at"] = utc_now_iso()
    sets = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [task_id]
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(f"UPDATE tasks SET {sets} WHERE task_id = ?", vals)
            conn.commit()
        finally:
            conn.close()


def update_task_artifacts(task_id: str, **fields: Any) -> None:
    if not fields:
        return
    allowed = {
        "scratch_dir",
        "package_dir",
        "archive_path",
        "reject_reason",
        "audit_report_json",
        "useful_components_json",
        "package_files_json",
    }
    filtered = {k: v for k, v in fields.items() if k in allowed}
    if not filtered:
        return
    sets = ", ".join(f"{k} = ?" for k in filtered)
    vals = list(filtered.values()) + [task_id]
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute("INSERT OR IGNORE INTO task_artifacts (task_id) VALUES (?)", (task_id,))
            conn.execute(f"UPDATE task_artifacts SET {sets} WHERE task_id = ?", vals)
            conn.commit()
        finally:
            conn.close()


def record_solver_run(
    *,
    task_id: str,
    version: int,
    slot: str,
    model_name: str,
    reward: int,
    checks_passed: int,
    checks_failed: int,
    failure_family: str,
    patch_lines: int,
    run_status: str,
    duration_sec: float,
    raw_logs: str = "",
    trajectory: str = "",
) -> str:
    run_id = f"run_{uuid.uuid4().hex[:10]}"
    fam = failure_family if failure_family in VALID_FAILURE_FAMILIES else "semantic"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO solver_runs (
                  run_id, task_id, version, slot, model_name, reward,
                  checks_passed, checks_failed, failure_family, patch_lines,
                  run_status, duration_sec, raw_logs, trajectory, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    task_id,
                    int(version),
                    slot,
                    model_name,
                    int(reward),
                    int(checks_passed),
                    int(checks_failed),
                    fam,
                    int(patch_lines),
                    run_status,
                    float(duration_sec),
                    raw_logs[:20000],
                    trajectory[:12000],
                    utc_now_iso(),
                ),
            )
            conn.commit()
            return run_id
        finally:
            conn.close()


def record_diagnostic(
    *,
    task_id: str,
    version: int,
    slot: str,
    root_cause: str,
    symptom: str = "",
    intervention: str = "",
    was_requirement_public: bool = True,
    was_substantive_repair: bool = True,
    hardening_clusters_added: Optional[List[str]] = None,
) -> str:
    diag_id = f"diag_{uuid.uuid4().hex[:10]}"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO diagnostics (
                  diag_id, task_id, version, slot, was_requirement_public,
                  was_substantive_repair, identical_failure_cluster, symptom,
                  intervention, root_cause, hardening_clusters_added, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, '', ?, ?, ?, ?, ?)
                """,
                (
                    diag_id,
                    task_id,
                    int(version),
                    slot,
                    1 if was_requirement_public else 0,
                    1 if was_substantive_repair else 0,
                    symptom,
                    intervention,
                    root_cause,
                    json.dumps(hardening_clusters_added or []),
                    utc_now_iso(),
                ),
            )
            conn.commit()
            return diag_id
        finally:
            conn.close()


def record_intervention(
    *,
    task_id: str,
    version_from: int,
    version_to: int,
    symptom: str,
    intervention_type: str,
    intervention_summary: str,
    clusters_added: Optional[List[str]] = None,
    solve_rate_before: Optional[float] = None,
    solve_rate_after: Optional[float] = None,
    outcome: str = "PENDING",
) -> str:
    iv_id = f"iv_{uuid.uuid4().hex[:10]}"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO interventions (
                  intervention_id, task_id, version_from, version_to, symptom,
                  intervention_type, intervention_summary, clusters_added_json,
                  solve_rate_before, solve_rate_after, outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    iv_id,
                    task_id,
                    int(version_from),
                    int(version_to),
                    symptom,
                    intervention_type,
                    intervention_summary,
                    json.dumps(clusters_added or []),
                    solve_rate_before,
                    solve_rate_after,
                    outcome,
                    utc_now_iso(),
                ),
            )
            conn.commit()
            return iv_id
        finally:
            conn.close()


def promote_or_update_pattern(
    *,
    category: str,
    description: str,
    rule_prompt: str,
    symptom: str,
    succeeded: bool,
) -> None:
    pid = "pat_" + hashlib.sha256(f"{category}:{symptom}:{description}".encode("utf-8")).hexdigest()[:10]
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            existing = conn.execute(
                "SELECT * FROM learned_patterns WHERE pattern_id = ?", (pid,)
            ).fetchone()
            if existing:
                succ = int(existing["success_count"] or 0) + (1 if succeeded else 0)
                fail = int(existing["fail_count"] or 0) + (0 if succeeded else 1)
                trig = int(existing["times_triggered"] or 1) + 1
                weight = round(max(0.2, min(5.0, (succ + 1.0) / (fail + 1.0))), 3)
                conn.execute(
                    """
                    UPDATE learned_patterns
                    SET times_triggered = ?, success_count = ?, fail_count = ?,
                        weight_score = ?, last_outcome_at = ?
                    WHERE pattern_id = ?
                    """,
                    (trig, succ, fail, weight, now, pid),
                )
            else:
                succ = 1 if succeeded else 0
                fail = 0 if succeeded else 1
                weight = 1.5 if succeeded else 0.7
                conn.execute(
                    """
                    INSERT INTO learned_patterns (
                      pattern_id, category, pattern_description, rule_prompt,
                      symptom, intervention_template, times_triggered,
                      success_count, fail_count, weight_score, last_outcome_at
                    ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?)
                    """,
                    (pid, category, description, rule_prompt, symptom, rule_prompt, succ, fail, weight, now),
                )
            conn.commit()
        finally:
            conn.close()


def get_relevant_patterns(limit: int = 6, domain: str = "", include_exemplars: bool = True) -> str:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                """
                SELECT category, pattern_description, rule_prompt, weight_score, success_count, fail_count
                FROM learned_patterns
                ORDER BY weight_score DESC, success_count DESC
                LIMIT ?
                """,
                (int(limit),),
            ).fetchall()
        finally:
            conn.close()
    lines: List[str] = []
    if rows:
        lines.append("### Outcome-Weighted Factory Memory (apply strictly):")
        for r in rows:
            lines.append(
                f"- [{r['category']}] (w={r['weight_score']}): {r['rule_prompt']}"
            )
    if include_exemplars:
        ex_ctx = get_exemplar_prompt_context(domain=domain, limit=2)
        if ex_ctx:
            if lines:
                lines.append("")
            lines.append(ex_ctx)
    return "\n".join(lines)


def upsert_accepted_exemplar(
    *,
    task_name: str,
    domain: str,
    source: str,
    drive_folder_id: str = "",
    drive_file_id: str = "",
    local_dir: str = "",
    instruction_excerpt: str = "",
    format_blueprint: str = "",
    difficulty_clusters: Optional[List[str]] = None,
    file_list: Optional[List[str]] = None,
) -> Dict[str, Any]:
    now = utc_now_iso()
    clusters_json = json.dumps(difficulty_clusters or [])
    files_json = json.dumps(file_list or [])
    with _DB_LOCK:
        conn = _get_connection()
        try:
            existing = conn.execute(
                "SELECT exemplar_id FROM accepted_exemplars WHERE task_name = ?",
                (task_name,),
            ).fetchone()
            ex_id = str(existing["exemplar_id"]) if existing else f"ex_{uuid.uuid4().hex[:10]}"
            if existing:
                conn.execute(
                    """
                    UPDATE accepted_exemplars
                    SET domain = ?, source = ?, drive_folder_id = ?, drive_file_id = ?,
                        local_dir = ?, instruction_excerpt = ?, format_blueprint = ?,
                        difficulty_clusters_json = ?, file_list_json = ?, imported_at = ?
                    WHERE exemplar_id = ?
                    """,
                    (
                        domain,
                        source,
                        drive_folder_id,
                        drive_file_id,
                        local_dir,
                        instruction_excerpt[:3000],
                        format_blueprint[:4000],
                        clusters_json,
                        files_json,
                        now,
                        ex_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO accepted_exemplars (
                      exemplar_id, task_name, domain, source, drive_folder_id, drive_file_id,
                      local_dir, instruction_excerpt, format_blueprint,
                      difficulty_clusters_json, file_list_json, imported_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        ex_id,
                        task_name,
                        domain,
                        source,
                        drive_folder_id,
                        drive_file_id,
                        local_dir,
                        instruction_excerpt[:3000],
                        format_blueprint[:4000],
                        clusters_json,
                        files_json,
                        now,
                    ),
                )
            conn.commit()
            row = conn.execute(
                "SELECT * FROM accepted_exemplars WHERE exemplar_id = ?", (ex_id,)
            ).fetchone()
            return dict(row) if row else {"exemplar_id": ex_id, "task_name": task_name}
        finally:
            conn.close()


def list_accepted_exemplars(limit: int = 50) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM accepted_exemplars ORDER BY imported_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def delete_accepted_exemplar(exemplar_id: str) -> bool:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            cur = conn.execute(
                "DELETE FROM accepted_exemplars WHERE exemplar_id = ?", (exemplar_id,)
            )
            conn.commit()
            return (cur.rowcount or 0) > 0
        finally:
            conn.close()


def get_exemplar_prompt_context(domain: str = "", limit: int = 2) -> str:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if domain and domain != "Mixed":
                rows = conn.execute(
                    """
                    SELECT task_name, domain, format_blueprint, instruction_excerpt
                    FROM accepted_exemplars
                    ORDER BY CASE WHEN lower(domain) = lower(?) THEN 0 ELSE 1 END, imported_at DESC
                    LIMIT ?
                    """,
                    (domain, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT task_name, domain, format_blueprint, instruction_excerpt
                    FROM accepted_exemplars
                    ORDER BY imported_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
        finally:
            conn.close()
    if not rows:
        return ""
    blocks = ["### Accepted Hard-Task Format Exemplars (match structure & difficulty bar):"]
    for r in rows:
        blocks.append(
            f"#### Exemplar `{r['task_name']}` ({r['domain']})\n"
            f"{str(r['format_blueprint'])[:1200]}\n"
            f"Instruction sample:\n{str(r['instruction_excerpt'])[:700]}"
        )
    return "\n\n".join(blocks)


def get_verified_hard_tasks(batch_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if batch_id:
                rows = conn.execute(
                    """
                    SELECT t.*, a.package_dir, a.archive_path
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    WHERE t.batch_id = ? AND t.stage = 'QUALIFIED'
                    ORDER BY t.ranking_score DESC
                    """,
                    (batch_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT t.*, a.package_dir, a.archive_path
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    WHERE t.stage = 'QUALIFIED'
                    ORDER BY t.updated_at DESC
                    """
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def extract_fenced_code(text: str, lang_hint: str = "python") -> Tuple[str, bool]:
    """
    Extract fenced code block cleanly. Returns (code, was_truncated).
    Strips <think>...</think> blocks from reasoning models and never requires JSON-escaped source.
    """
    raw = (text or "").strip()
    # Strip closed <think>...</think> blocks emitted by reasoning models
    raw_clean = re.sub(r"<think>.*?</think>", "", raw, flags=re.DOTALL | re.IGNORECASE).strip()
    if "<think>" in raw_clean.lower():
        # Unclosed <think> means generation truncated mid-thought before code
        raw_clean = re.sub(r"<think>.*$", "", raw_clean, flags=re.DOTALL | re.IGNORECASE).strip()
        if not raw_clean:
            return "", True

    pattern = re.compile(rf"```(?:{re.escape(lang_hint)}3?|py)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
    matches = pattern.findall(raw_clean)
    if matches:
        return max(matches, key=len).strip() + "\n", False

    # Check if there is an unclosed opening fence (truncation)
    open_m = re.search(rf"```(?:{re.escape(lang_hint)}3?|py)?\s*\n(.*)$", raw_clean, re.DOTALL | re.IGNORECASE)
    if open_m:
        return open_m.group(1).strip(), True

    # Fallback: any fence
    any_m = re.findall(r"```[a-zA-Z0-9_-]*\s*\n(.*?)```", raw_clean, re.DOTALL)
    if any_m:
        return max(any_m, key=len).strip() + "\n", False

    if not raw_clean:
        return "", False

    # Plain code without fences if it looks like Python/Markdown
    return raw_clean + "\n", False


def extract_json_fence(text: str) -> Dict[str, Any]:
    raw = (text or "").strip()
    m = re.findall(r"```(?:json)?\s*\n(.*?)```", raw, re.DOTALL | re.IGNORECASE)
    candidate = m[-1].strip() if m else raw
    first = candidate.find("{")
    last = candidate.rfind("}")
    if first >= 0 and last > first:
        candidate = candidate[first : last + 1]
    candidate = re.sub(r",\s*([}\]])", r"\1", candidate)
    return json.loads(candidate)


def _mock_llm_response(
    *,
    role_tag: str,
    user_prompt: str,
    attempt: int,
) -> Tuple[str, str, int, int]:
    """
    Deterministic mock OpenAI-compatible responder for CI and automated acceptance tests.
    Activated ONLY when FACTORY_MOCK_LLM=1 or OPENAI_BASE_URL=mock://...
    """
    truncate_flag_file = env_str("FACTORY_MOCK_TRUNCATE_FLAG", "")
    if (
        role_tag == "cases"
        and env_str("FACTORY_MOCK_TRUNCATE_ONCE", "") == "cases"
        and truncate_flag_file
        and not Path(truncate_flag_file).exists()
    ):
        Path(truncate_flag_file).parent.mkdir(parents=True, exist_ok=True)
        Path(truncate_flag_file).write_text("triggered", encoding="utf-8")
        truncated = (
            "```python\n"
            "import random\n"
            "def solve_reference_oracle(case_input):\n"
            "    # intentionally truncated mid-function\n"
        )
        return truncated, "length", 120, 40

    if role_tag == "design":
        slug_suffix = uuid.uuid4().hex[:5]
        return (
            json.dumps(
                {
                    "selected": {
                        "task_name": f"mvcc-ledger-{slug_suffix}",
                        "domain": "Systems",
                        "concept_summary": (
                            "Deterministic transactional MVCC ledger supporting SAVEPOINT/ROLLBACK, "
                            "exact Fraction balances, sparse normalization, and non-recursive execution."
                        ),
                        "design_novelty": 0.88,
                        "difficulty_clusters": [
                            "Exact rational arithmetic normalization",
                            "Nested savepoint and branching rollback",
                            "Canonical tie-break ledger serialization",
                            "Non-recursive O(N log N) 256 MiB execution",
                        ],
                    },
                    "ranked": [{"task_name": f"mvcc-ledger-{slug_suffix}", "score": 0.88}],
                }
            ),
            "stop",
            180,
            110,
        )

    if role_tag == "spec":
        md = """# Transactional MVCC Rational Ledger

## Overview
Implement or repair `/app/deployed_program.py` so that:
```
python3 /app/deployed_program.py <input.json>
```
executes deterministic ledger operations and prints a single canonical JSON object to `stdout`.
On malformed input (invalid JSON, unknown operation, negative transfer, rollback without active savepoint, or invalid rational string), exit non-zero and write an error message to `stderr`.

## Public Samples
Baseline valid sample inputs are provided in `/app/samples/`.

## Operations & Exact Semantics
Input JSON contains `{"ops": [...]}` where each operation has `"op"`:
1. `"credit"`: `{"op": "credit", "account": str, "amount": str|int}` — adds exact rational `Fraction(amount)` (> 0) to `account`.
2. `"transfer"`: `{"op": "transfer", "from": str, "to": str, "amount": str|int}` — transfers positive exact rational amount if `balance[from] >= amount`; otherwise exits non-zero.
3. `"savepoint"`: `{"op": "savepoint", "name": str}` — pushes a named transaction checkpoint onto the savepoint stack.
4. `"rollback"`: `{"op": "rollback", "name": str}` — rolls back all mutations after the most recent savepoint matching `name` (inclusive of nested savepoints opened after it). Raises error if `name` is not active.
5. `"commit"`: `{"op": "commit", "name": str}` — commits and pops the matching savepoint (and nested inner savepoints) cleanly.

## Canonical Output & Sparse Normalization
Output JSON:
```json
{
  "balances": {"acct": "p/q"},
  "active_savepoints": ["sp1"],
  "applied_count": 3
}
```
- `balances` omits any account whose normalized exact rational balance equals `0` (sparse normalization).
- Rationals are formatted via `fractions.Fraction`: integer strings `"p"` when denominator is 1, else `"p/q"`.
- Keys in `balances` are sorted lexicographically.
- `applied_count` counts net committed/active non-rolled-back `"credit"` and `"transfer"` operations.

## Constraints
- Pure Python 3.11 standard library only.
- Must run non-recursively under 256 MiB RAM for >= 15,000 sequential operations.
- Patch budget: repair `/app/deployed_program.py` in strictly fewer than 100 changed lines.
"""
        return md, "stop", 220, 260

    if role_tag == "reference":
        code = r'''```python
from __future__ import annotations

import json
import sys
from fractions import Fraction
from typing import Any, Dict, List, Tuple


def fmt_frac(val: Fraction) -> str:
    if val.denominator == 1:
        return str(val.numerator)
    return f"{val.numerator}/{val.denominator}"


def parse_positive_fraction(raw: Any) -> Fraction:
    if isinstance(raw, bool) or raw is None:
        raise ValueError("invalid amount")
    val = Fraction(str(raw))
    if val <= 0:
        raise ValueError("amount must be positive")
    return val


def run_ledger(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("ops"), list):
        raise ValueError("input must be dict with ops list")
    balances: Dict[str, Fraction] = {}
    undo_log: List[Tuple[str, Fraction, int]] = []
    savepoints: List[Tuple[str, int]] = []
    applied_count = 0

    for item in payload["ops"]:
        if not isinstance(item, dict):
            raise ValueError("op must be object")
        op = item.get("op")
        if op == "credit":
            acct = item.get("account")
            if not isinstance(acct, str) or not acct:
                raise ValueError("invalid account")
            amt = parse_positive_fraction(item.get("amount"))
            prev = balances.get(acct, Fraction(0))
            balances[acct] = prev + amt
            undo_log.append((acct, prev, applied_count))
            applied_count += 1
        elif op == "transfer":
            src = item.get("from")
            dst = item.get("to")
            if not isinstance(src, str) or not src or not isinstance(dst, str) or not dst:
                raise ValueError("invalid transfer accounts")
            amt = parse_positive_fraction(item.get("amount"))
            src_bal = balances.get(src, Fraction(0))
            if src_bal < amt:
                raise ValueError("insufficient funds")
            dst_bal = balances.get(dst, Fraction(0))
            if src == dst:
                undo_log.append((src, src_bal, applied_count))
            else:
                undo_log.append((src, src_bal, applied_count))
                balances[src] = src_bal - amt
                undo_log.append((dst, dst_bal, applied_count))
                balances[dst] = dst_bal + amt
            applied_count += 1
        elif op == "savepoint":
            name = item.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("invalid savepoint name")
            savepoints.append((name, len(undo_log)))
        elif op == "rollback":
            name = item.get("name")
            idx = -1
            for i in range(len(savepoints) - 1, -1, -1):
                if savepoints[i][0] == name:
                    idx = i
                    break
            if idx < 0:
                raise ValueError("unknown savepoint")
            target_len = savepoints[idx][1]
            del savepoints[idx:]
            while len(undo_log) > target_len:
                acct, prev_val, prev_count = undo_log.pop()
                if prev_val == 0:
                    balances.pop(acct, None)
                else:
                    balances[acct] = prev_val
                applied_count = prev_count
        elif op == "commit":
            name = item.get("name")
            idx = -1
            for i in range(len(savepoints) - 1, -1, -1):
                if savepoints[i][0] == name:
                    idx = i
                    break
            if idx < 0:
                raise ValueError("unknown savepoint")
            del savepoints[idx:]
        else:
            raise ValueError(f"unknown op: {op}")

    out_balances = {
        k: fmt_frac(balances[k])
        for k in sorted(balances.keys())
        if balances[k] != 0
    }
    return {
        "balances": out_balances,
        "active_savepoints": [sp[0] for sp in savepoints],
        "applied_count": applied_count,
    }


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("usage: deployed_program.py <input.json>\n")
        return 2
    try:
        with open(sys.argv[1], "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        res = run_ledger(payload)
        sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(json.dumps({"error": str(exc)}) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
```'''
        return code, "stop", 260, 320

    if role_tag == "defect":
        code = r'''```python
from __future__ import annotations

import json
import sys
from fractions import Fraction
from typing import Any, Dict, List, Tuple


def fmt_frac(val: Fraction) -> str:
    return str(float(val))


def parse_positive_fraction(raw: Any) -> Fraction:
    if isinstance(raw, bool) or raw is None:
        raise ValueError("invalid amount")
    val = Fraction(str(raw))
    if val <= 0:
        raise ValueError("amount must be positive")
    return val


def run_ledger(payload: Dict[str, Any]) -> Dict[str, Any]:
    if not isinstance(payload, dict) or not isinstance(payload.get("ops"), list):
        raise ValueError("input must be dict with ops list")
    balances: Dict[str, Fraction] = {}
    undo_log: List[Tuple[str, Fraction, int]] = []
    savepoints: List[Tuple[str, int]] = []
    applied_count = 0

    for item in payload["ops"]:
        if not isinstance(item, dict):
            raise ValueError("op must be object")
        op = item.get("op")
        if op == "credit":
            acct = item.get("account")
            if not isinstance(acct, str) or not acct:
                raise ValueError("invalid account")
            amt = parse_positive_fraction(item.get("amount"))
            prev = balances.get(acct, Fraction(0))
            balances[acct] = prev + amt
            undo_log.append((acct, prev, applied_count))
            applied_count += 1
        elif op == "transfer":
            src = item.get("from")
            dst = item.get("to")
            if not isinstance(src, str) or not src or not isinstance(dst, str) or not dst:
                raise ValueError("invalid transfer accounts")
            amt = parse_positive_fraction(item.get("amount"))
            src_bal = balances.get(src, Fraction(0))
            if src_bal < amt:
                raise ValueError("insufficient funds")
            dst_bal = balances.get(dst, Fraction(0))
            balances[src] = src_bal - amt
            balances[dst] = dst_bal + amt
            applied_count += 1
        elif op == "savepoint":
            name = item.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("invalid savepoint name")
            savepoints.append((name, len(undo_log)))
        elif op == "rollback":
            name = item.get("name")
            if not savepoints or savepoints[-1][0] != name:
                raise ValueError("unknown savepoint")
            _, target_len = savepoints.pop()
            while len(undo_log) > target_len:
                acct, prev_val, _ = undo_log.pop()
                balances[acct] = prev_val
        elif op == "commit":
            name = item.get("name")
            if savepoints and savepoints[-1][0] == name:
                savepoints.pop()
        else:
            raise ValueError(f"unknown op: {op}")

    out_balances = {k: fmt_frac(balances[k]) for k in sorted(balances.keys())}
    return {
        "balances": out_balances,
        "active_savepoints": [sp[0] for sp in savepoints],
        "applied_count": applied_count,
    }


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("usage: deployed_program.py <input.json>\n")
        return 2
    try:
        with open(sys.argv[1], "r", encoding="utf-8") as fh:
            payload = json.load(fh)
        res = run_ledger(payload)
        sys.stdout.write(json.dumps(res, sort_keys=True) + "\n")
        return 0
    except Exception as exc:
        sys.stderr.write(json.dumps({"error": str(exc)}) + "\n")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
```
```json
{
  "samples": {
    "sample_basic.json": {
      "ops": [
        {"op": "credit", "account": "alice", "amount": "10"},
        {"op": "credit", "account": "bob", "amount": "5"}
      ]
    }
  }
}
```'''
        return code, "stop", 240, 290

    if role_tag == "cases":
        code = r'''```python
from __future__ import annotations

import random
from fractions import Fraction
from typing import Any, Dict, List


def solve_reference_oracle(case_input: Dict[str, Any]) -> Dict[str, Any]:
    balances: Dict[str, Fraction] = {}
    undo: List[tuple[str, Fraction, int]] = []
    sps: List[tuple[str, int]] = []
    applied = 0
    for item in case_input["ops"]:
        op = item["op"]
        if op == "credit":
            a = item["account"]
            amt = Fraction(str(item["amount"]))
            if amt <= 0:
                raise ValueError("non-positive")
            prev = balances.get(a, Fraction(0))
            balances[a] = prev + amt
            undo.append((a, prev, applied))
            applied += 1
        elif op == "transfer":
            s, d = item["from"], item["to"]
            amt = Fraction(str(item["amount"]))
            if amt <= 0 or balances.get(s, Fraction(0)) < amt:
                raise ValueError("bad transfer")
            sb, db = balances.get(s, Fraction(0)), balances.get(d, Fraction(0))
            if s == d:
                undo.append((s, sb, applied))
            else:
                undo.append((s, sb, applied))
                balances[s] = sb - amt
                undo.append((d, db, applied))
                balances[d] = db + amt
            applied += 1
        elif op == "savepoint":
            sps.append((item["name"], len(undo)))
        elif op == "rollback":
            idx = next((i for i in range(len(sps) - 1, -1, -1) if sps[i][0] == item["name"]), -1)
            if idx < 0:
                raise ValueError("missing sp")
            tlen = sps[idx][1]
            del sps[idx:]
            while len(undo) > tlen:
                a, pv, pc = undo.pop()
                if pv == 0:
                    balances.pop(a, None)
                else:
                    balances[a] = pv
                applied = pc
        elif op == "commit":
            idx = next((i for i in range(len(sps) - 1, -1, -1) if sps[i][0] == item["name"]), -1)
            if idx < 0:
                raise ValueError("missing sp")
            del sps[idx:]
        else:
            raise ValueError("unknown")
    out = {
        k: (str(v.numerator) if v.denominator == 1 else f"{v.numerator}/{v.denominator}")
        for k, v in sorted(balances.items())
        if v != 0
    }
    return {"balances": out, "active_savepoints": [s[0] for s in sps], "applied_count": applied}


def generate_small_oracle_cases() -> List[Dict[str, Any]]:
    return [
        {"name": "rational_credit", "input": {"ops": [{"op": "credit", "account": "a", "amount": "1/3"}, {"op": "credit", "account": "a", "amount": "2/3"}]}},
        {"name": "sparse_zero_transfer", "input": {"ops": [{"op": "credit", "account": "a", "amount": "5"}, {"op": "transfer", "from": "a", "to": "b", "amount": "5"}]}},
        {"name": "self_transfer", "input": {"ops": [{"op": "credit", "account": "a", "amount": "7/2"}, {"op": "transfer", "from": "a", "to": "a", "amount": "3/2"}]}},
    ]


def generate_semantic_fixtures() -> List[Dict[str, Any]]:
    return [
        {"name": "err_overdraft", "expect_error": True, "input": {"ops": [{"op": "credit", "account": "a", "amount": "1"}, {"op": "transfer", "from": "a", "to": "b", "amount": "2"}]}},
        {"name": "err_missing_rollback", "expect_error": True, "input": {"ops": [{"op": "rollback", "name": "nope"}]}},
        {"name": "err_unknown_op", "expect_error": True, "input": {"ops": [{"op": "noop"}]}},
    ]


def generate_random_cases() -> List[Dict[str, Any]]:
    rng = random.Random(20261204)
    cases = []
    accts = ["alice", "bob", "carol", "dave"]
    for idx in range(6):
        ops = [{"op": "credit", "account": a, "amount": f"{rng.randint(5, 20)}/{rng.randint(1, 3)}"} for a in accts]
        for _ in range(8):
            s, d = rng.choice(accts), rng.choice(accts)
            ops.append({"op": "transfer", "from": s, "to": d, "amount": "1/6"})
        cases.append({"name": f"rand_{idx}", "input": {"ops": ops}})
    return cases


def generate_branching_cases() -> List[Dict[str, Any]]:
    return [
        {
            "name": "nested_rollback_outer",
            "input": {
                "ops": [
                    {"op": "credit", "account": "a", "amount": "10"},
                    {"op": "savepoint", "name": "sp1"},
                    {"op": "transfer", "from": "a", "to": "b", "amount": "4"},
                    {"op": "savepoint", "name": "sp2"},
                    {"op": "credit", "account": "c", "amount": "9/4"},
                    {"op": "rollback", "name": "sp1"},
                ]
            },
        }
    ]
```'''
        return code, "stop", 220, 260

    if role_tag == "stress":
        code = r'''```python
def generate_analytical_large_cases():
    ops = [{"op": "credit", "account": "vault", "amount": "1000"}]
    for i in range(100):
        ops.append({"op": "transfer", "from": "vault", "to": f"u{i%5}", "amount": "1/3"})
    return [{"name": "analytical_100", "input": {"ops": ops}, "expected_output": solve_reference_oracle({"ops": ops}), "max_seconds": 5.0}]


def generate_performance_stress_cases():
    ops = [{"op": "credit", "account": "core", "amount": "100000"}]
    for i in range(4000):
        ops.append({"op": "credit", "account": f"k{i%17}", "amount": "1/7"})
    return [{"name": "stress_4000", "input": {"ops": ops}, "expected_output": solve_reference_oracle({"ops": ops}), "max_seconds": 8.0}]
```'''
        return code, "stop", 140, 140

    if role_tag == "verify":
        code = r'''```python
from __future__ import annotations

import difflib
import json
import subprocess
import sys
import tempfile
from pathlib import Path


def count_changed(a: str, b: str) -> int:
    return sum(
        1
        for line in difflib.unified_diff(a.splitlines(), b.splitlines(), lineterm="", n=0)
        if not line.startswith(("---", "+++", "@@")) and line.startswith(("+", "-"))
    )


def main() -> int:
    app_dir = Path("/app") if Path("/app/deployed_program.py").exists() else Path.cwd()
    tests_dir = Path(__file__).resolve().parent
    deployed = app_dir / "deployed_program.py"
    orig_txt = tests_dir / "original.py.txt"
    expected_path = tests_dir / "expected_answers.json"

    if not deployed.exists() or not expected_path.exists():
        print("CHECKS_PASSED=0")
        print("CHECKS_FAILED=1")
        print("PATCH_LINES=0")
        print("FAILED_FAMILIES=environment")
        return 1

    patch_lines = 0
    if orig_txt.exists():
        patch_lines = count_changed(
            orig_txt.read_text(encoding="utf-8"),
            deployed.read_text(encoding="utf-8"),
        )
        if patch_lines >= 100:
            print("CHECKS_PASSED=0")
            print("CHECKS_FAILED=1")
            print(f"PATCH_LINES={patch_lines}")
            print("FAILED_FAMILIES=patch_budget")
            return 1

    bundle = json.loads(expected_path.read_text(encoding="utf-8"))
    passed = 0
    failed = 0
    families = set()

    with tempfile.TemporaryDirectory() as tmp:
        for group, items in bundle.items():
            for idx, item in enumerate(items):
                in_file = Path(tmp) / f"{group}_{idx}.json"
                in_file.write_text(json.dumps(item["input"]), encoding="utf-8")
                timeout_s = float(item.get("max_seconds", 8.0))
                try:
                    proc = subprocess.run(
                        [sys.executable, "-B", str(deployed), str(in_file)],
                        capture_output=True,
                        text=True,
                        timeout=timeout_s,
                        check=False,
                    )
                except subprocess.TimeoutExpired:
                    failed += 1
                    families.add("performance")
                    continue

                if item.get("expect_error"):
                    if proc.returncode != 0:
                        passed += 1
                    else:
                        failed += 1
                        families.add("semantic")
                    continue

                if proc.returncode != 0:
                    failed += 1
                    families.add("semantic")
                    continue

                try:
                    got = json.loads(proc.stdout.strip())
                except Exception:
                    failed += 1
                    families.add("serialization")
                    continue

                if got == item["expected_output"]:
                    passed += 1
                else:
                    failed += 1
                    families.add("rollback" if "branch" in group else "semantic")

    print(f"CHECKS_PASSED={passed}")
    print(f"CHECKS_FAILED={failed}")
    print(f"PATCH_LINES={patch_lines}")
    print("FAILED_FAMILIES=" + (",".join(sorted(families)) if families else "none"))
    return 0 if (failed == 0 and passed > 0) else 1


if __name__ == "__main__":
    raise SystemExit(main())
```'''
        return code, "stop", 200, 240

    if role_tag == "mutants":
        return (
            json.dumps(
                {
                    "mutants": [
                        {
                            "name": "mutant_partial_semantic",
                            "defect_focus": "Ignores zero balance pruning",
                            "code_patch_hint": "keep zero balances",
                        },
                        {
                            "name": "mutant_rollback_leak",
                            "defect_focus": "Does not rewind applied_count on rollback",
                            "code_patch_hint": "stale applied_count",
                        },
                        {
                            "name": "mutant_serialization_float",
                            "defect_focus": "Formats fractions as floats instead of p/q",
                            "code_patch_hint": "float serialization",
                        },
                    ]
                }
            ),
            "stop",
            120,
            100,
        )

    if role_tag == "audit":
        return (
            json.dumps(
                {
                    "alignment_passed": True,
                    "ambiguity_failures": 0,
                    "essential_difficulty_passed": True,
                    "validated_clusters": [
                        "Exact rational arithmetic normalization",
                        "Nested savepoint rollback",
                        "Sparse zero-balance pruning",
                    ],
                    "notes": "All checks map directly to public rules in instruction.md.",
                }
            ),
            "stop",
            140,
            80,
        )

    if role_tag == "blind":
        # Returns an incomplete patch so blind solvers fail (< threshold) in mock mode!
        return (
            "```python\n"
            "# Partial blind attempt that misses nested savepoint rollback\n"
            "import sys, json\n"
            "def main():\n"
            "    sys.stderr.write('partial blind attempt\\n')\n"
            "    return 1\n"
            "if __name__ == '__main__':\n"
            "    raise SystemExit(main())\n"
            "```",
            "stop",
            150,
            90,
        )

    if role_tag == "critic":
        return (
            json.dumps({"solved": False, "diagnosis": "Nested savepoint + exact rational formatting failed."}),
            "stop",
            100,
            60,
        )

    return "{}", "stop", 50, 20


def call_llm_raw(
    *,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.15,
    max_tokens: int = 4096,
    max_attempts: Optional[int] = None,
    role_tag: str = "",
) -> Tuple[str, str]:
    """
    Execute an OpenAI-compatible chat completion call using sticky key binding
    in parallel mode, adaptive backoff on 429, and batch/task usage accounting.
    Returns (content, finish_reason).
    """
    batch_id, task_id, worker_slot, ctx_key_idx = get_llm_context()

    if is_mock_llm_enabled():
        content, finish_reason, pt, ct = _mock_llm_response(
            role_tag=role_tag, user_prompt=user_prompt, attempt=1
        )
        add_batch_usage(batch_id, task_id, pt, ct, _estimate_cost_usd(model_name, pt, ct))
        return content, finish_reason

    keys = list_api_keys()
    if not keys:
        raise RuntimeError("No API keys configured in OPENAI_API_KEYS / OPENAI_API_KEY")

    base_url = env_str("OPENAI_BASE_URL", "https://token.sensenova.ai/v1").rstrip("/")
    timeout_sec = max(30.0, env_float("LLM_TIMEOUT_SEC", 120.0))
    attempts = max_attempts or max(2, env_int("LLM_MAX_ATTEMPTS", 4))
    key_idx = ctx_key_idx % len(keys)
    req_max_tokens = max(512, int(max_tokens))
    req_user_prompt = user_prompt
    last_err: Optional[Exception] = None

    for attempt in range(1, attempts + 1):
        api_key = keys[key_idx]
        payload = json.dumps(
            {
                "model": model_name,
                "temperature": temperature,
                "max_tokens": req_max_tokens,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": req_user_prompt},
                ],
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            f"{base_url}/chat/completions",
            data=payload,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
                raw_body = resp.read().decode("utf-8", errors="replace")
            data = json.loads(raw_body)
            usage = data.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            add_batch_usage(batch_id, task_id, pt, ct, _estimate_cost_usd(model_name, pt, ct))
            choice = (data.get("choices") or [{}])[0]
            msg = choice.get("message") or {}
            content = str(msg.get("content") or "")
            reasoning_content = str(msg.get("reasoning_content") or "")
            finish_reason = str(choice.get("finish_reason") or "stop")
            mark_key_healthy(key_idx)

            # Reasoning models can spend max_tokens inside reasoning_content and emit empty content.
            if not content.strip():
                if reasoning_content and "```" in reasoning_content:
                    fenced_from_reason, was_trunc = extract_fenced_code(reasoning_content, "python")
                    if fenced_from_reason.strip() and not was_trunc:
                        return f"```python\n{fenced_from_reason.strip()}\n```", finish_reason
                if attempt < attempts:
                    log_activity(
                        f"[{worker_slot} | {key_label(key_idx)}] {role_tag or 'llm'} returned empty content "
                        f"(finish={finish_reason}, reasoning={len(reasoning_content)} chars) — escalating max_tokens",
                        batch_id=batch_id,
                        task_id=task_id,
                        level="WARN",
                    )
                    req_max_tokens = max(12288, req_max_tokens * 2)
                    req_user_prompt = (
                        "CONCISE MODE: Keep internal reasoning brief (<120 words). "
                        "Emit the complete final output immediately.\n\n" + user_prompt
                    )
                    if len(keys) > 1:
                        key_idx = (key_idx + 1) % len(keys)
                    continue
            return content, finish_reason
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
            last_err = RuntimeError(f"LLM HTTP {exc.code}: {err_body}")
            if exc.code == 429 or "rpm" in err_body.lower() or "quota" in err_body.lower():
                mark_key_rate_limited(key_idx, cooldown_sec=min(45.0, 8.0 * attempt))
                if len(keys) > 1:
                    key_idx = (key_idx + 1) % len(keys)
                    wait_s = min(6.0, 1.0 * attempt)
                else:
                    wait_s = min(45.0, 3.0 * (2 ** (attempt - 1)))
                log_activity(
                    f"[{worker_slot} | {key_label(key_idx)}] Rate-limited (attempt {attempt}/{attempts}); backing off {wait_s:.1f}s",
                    batch_id=batch_id,
                    task_id=task_id,
                    level="WARN",
                )
                time.sleep(wait_s)
                continue
            if exc.code >= 500 and attempt < attempts:
                if len(keys) > 1:
                    key_idx = (key_idx + 1) % len(keys)
                time.sleep(min(10.0, 2.0 * attempt))
                continue
            raise last_err
        except Exception as exc:
            last_err = exc
            if attempt < attempts:
                if len(keys) > 1:
                    key_idx = (key_idx + 1) % len(keys)
                time.sleep(min(8.0, 1.5 * attempt))
                continue

    raise RuntimeError(f"LLM call failed after {attempts} attempts: {last_err}")


def call_llm_fenced_python(
    *,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    role_tag: str,
    required_markers: Optional[List[str]] = None,
    min_chars: int = 120,
    temperature: float = 0.12,
    max_tokens: int = 8192,
) -> str:
    """
    Request a Python module via ```python fenced block (never megabyte JSON).
    Detects truncation (finish_reason=='length', unclosed fence, empty output, or missing symbols)
    and runs a targeted high-headroom repair call with minimal reasoning overhead.
    """
    content, finish_reason = call_llm_raw(
        model_name=model_name,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        max_tokens=max_tokens,
        role_tag=role_tag,
    )
    code, unclosed = extract_fenced_code(content, "python")
    missing_markers = [m for m in (required_markers or []) if m not in code]
    if finish_reason == "length" or unclosed or len(code.strip()) < min_chars or missing_markers:
        batch_id, task_id, worker_slot, k_idx = get_llm_context()
        reason_note = (
            f"missing required symbol(s): {', '.join(missing_markers)}"
            if (missing_markers and not unclosed and len(code.strip()) >= min_chars)
            else "response truncated/incomplete"
        )
        log_activity(
            f"[{worker_slot} | {key_label(k_idx)}] {role_tag} {reason_note} — sending compact repair prompt",
            batch_id=batch_id,
            task_id=task_id,
            level="WARN",
        )
        req_note = (
            f" MUST define {', '.join(missing_markers)}." if missing_markers else ""
        )
        repair_prompt = (
            user_prompt
            + "\n\nIMPORTANT REPAIR: Keep internal thinking brief (<120 words). "
            f"Emit a COMPACT, COMPLETE Python module inside a single closed ```python ... ``` block with zero prose.{req_note}"
        )
        content2, _ = call_llm_raw(
            model_name=model_name,
            system_prompt=system_prompt,
            user_prompt=repair_prompt,
            temperature=0.08,
            max_tokens=max(12288, max_tokens),
            role_tag=role_tag,
        )
        code2, unclosed2 = extract_fenced_code(content2, "python")
        if not unclosed2 and len(code2.strip()) >= min_chars:
            code = code2
        elif len(code2.strip()) > len(code.strip()):
            code = code2

    if len(code.strip()) < min_chars:
        raise RuntimeError(f"{role_tag} returned insufficient python code ({len(code.strip())} chars)")
    if required_markers:
        for marker in required_markers:
            if marker not in code:
                raise RuntimeError(f"{role_tag} output missing required symbol `{marker}`")
    return code.strip() + "\n"
