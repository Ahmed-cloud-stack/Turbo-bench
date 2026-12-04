"""Continuous Learning, Batch Funnel & Crash-Recoverable Memory Engine in SQLite (factory.db)."""

from __future__ import annotations

import json
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from openai import OpenAI

DB_PATH = os.environ.get("FACTORY_DB_PATH", "factory.db")
_DB_LOCK = threading.RLock()
_LLM_CTX = threading.local()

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

GENERIC_PATTERN_DECAY_MARKERS = (
    "schema parity",
    "ensure schema",
    "cases.py and reference",
    "independent cases oracle parity",
)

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

VALID_PATTERN_CATEGORIES = {
    "structural_hardening",
    "defect_injection",
    "verifier_trap",
    "spec_clarity",
    "llm_protocol",
}

MODEL_COST_PER_1M_TOKENS = {
    "gpt-4o": (2.50, 10.00),
    "gpt-4.1": (2.00, 8.00),
    "gpt-4o-mini": (0.15, 0.60),
    "o3-mini": (1.10, 4.40),
    "o3": (2.00, 8.00),
    "claude": (3.00, 15.00),
    "sensenova-6.8-flash": (0.50, 2.00),
    "sensenova-6.8-flash-lite": (0.20, 0.80),
}

LLM_PROTOCOL_SYSTEM_PREFIX = (
    "OUTPUT PROTOCOL (MANDATORY):\n"
    "- Return ONLY the requested artifact format (JSON object or Markdown).\n"
    "- Never emit tool calls, function calls, XML tags, <tool_call>, exploration chatter, "
    "or phrases like 'I'll start by exploring'.\n"
    "- Never wrap JSON in markdown fences unless explicitly asked for Markdown.\n"
    "- If asked for JSON, respond with a single compact valid JSON object and nothing else.\n"
)

RETRYABLE_LLM_MARKERS = (
    "could not parse json",
    "timed out",
    "timeout",
    "rpm exhausted",
    "quota_exceeded",
    "rate limit",
    "empty/insufficient reference",
    "missing cli main",
    "llm text call failed",
    "llm returned",
    "i'll start by exploring",
    "exploring the",
    "429",
    "502",
    "503",
    "504",
    "connection",
    "inappropriate input/output",
    "tool_call",
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def local_hms() -> str:
    return datetime.now().strftime("%H:%M:%S")


def set_llm_context(
    *,
    batch_id: str = "",
    task_id: str = "",
    worker_slot: str = "",
    api_key_index: Optional[int] = None,
) -> None:
    _LLM_CTX.batch_id = batch_id
    _LLM_CTX.task_id = task_id
    _LLM_CTX.worker_slot = worker_slot
    if api_key_index is not None:
        _LLM_CTX.api_key_index = int(api_key_index)
    elif worker_slot:
        _LLM_CTX.api_key_index = api_key_index_for_slot(worker_slot)
    # else keep prior index if any


def get_llm_context() -> Tuple[str, str]:
    return (
        getattr(_LLM_CTX, "batch_id", "") or "",
        getattr(_LLM_CTX, "task_id", "") or "",
    )


def list_api_keys() -> List[str]:
    """Collect unique API keys from OPENAI_API_KEYS (+ legacy OPENAI_API_KEY)."""
    keys: List[str] = []
    seen = set()
    multi = os.environ.get("OPENAI_API_KEYS", "").strip()
    single = os.environ.get("OPENAI_API_KEY", "").strip()
    parts: List[str] = []
    if multi:
        parts.extend(re.split(r"[\s,;]+", multi))
    if single:
        parts.append(single)
    for i in range(1, 16):
        extra = os.environ.get(f"OPENAI_API_KEY_{i}", "").strip()
        if extra:
            parts.append(extra)
    for raw in parts:
        k = raw.strip().strip('"').strip("'")
        if k and k not in seen and not k.startswith("••••"):
            seen.add(k)
            keys.append(k)
    return keys


def api_key_pool_size() -> int:
    return max(1, len(list_api_keys()))


TEAM_ROLE_KEY_INDEX = {
    "role-spec": 0,
    "role-reference": 1,
    "role-cases": 2,
    "role-defect": 3,
    "role-integrate": 4,
    "role-mutate": 0,  # reuse spec key after handoff
}


def build_team_mode() -> str:
    """
    parallel = many full builds at once (throughput, weaker focus).
    swarm/factory = one hard build with specialized roles + pipelined design/calib
                    so idle keys work the next station (professional assembly line).
    """
    mode = os.environ.get("BUILD_TEAM_MODE", "parallel").strip().lower()
    if mode in {"swarm", "team", "assembly", "one", "factory", "line", "pro"}:
        return "swarm"
    return "parallel"


def spec_race_width() -> int:
    """How many keys race Spec (first valid wins). Off by default for reliability."""
    pool = api_key_pool_size()
    raw = os.environ.get("SPEC_RACE_WIDTH", "").strip()
    if raw:
        try:
            return max(1, min(pool, int(raw)))
        except ValueError:
            pass
    return 1


def api_key_index_for_slot(worker_slot: str) -> int:
    """Sticky key binding with role banding so overlapped phases don't stampede one quota."""
    keys = list_api_keys()
    n = max(1, len(keys))
    slot = str(worker_slot or "")
    low = slot.lower()
    for role, idx in TEAM_ROLE_KEY_INDEX.items():
        if low == role or low.startswith(role):
            return int(idx) % n
    m = re.search(r"(\d+)$", slot)
    slot_n = int(m.group(1)) if m else 1
    base = (slot_n - 1) % n
    # Spread roles across the pool during pipelined design/build/calib overlap.
    if low.startswith("design"):
        return base % n
    if "builder" in low:
        # One builder slot → one key (builder-1..N maps across the pool).
        return base % n
    if "calib" in low:
        return (base + max(1, (2 * n) // 3)) % n
    if not slot:
        return 0
    return sum(ord(c) for c in slot) % n


def resolve_api_key(*, rotate: bool = False) -> str:
    """Pick the API key bound to this worker thread (sticky), optionally rotating on RPM."""
    keys = list_api_keys()
    if not keys:
        return ""
    idx = int(getattr(_LLM_CTX, "api_key_index", 0) or 0) % len(keys)
    if rotate:
        idx = (idx + 1) % len(keys)
        _LLM_CTX.api_key_index = idx
    else:
        _LLM_CTX.api_key_index = idx
    return keys[idx]


def mask_api_key(key: str) -> str:
    k = (key or "").strip()
    if len(k) <= 8:
        return "••••••••"
    return f"{k[:4]}••••{k[-4:]}"


def snapshot_llm_context() -> Dict[str, Any]:
    return {
        "batch_id": getattr(_LLM_CTX, "batch_id", "") or "",
        "task_id": getattr(_LLM_CTX, "task_id", "") or "",
        "worker_slot": getattr(_LLM_CTX, "worker_slot", "") or "",
        "api_key_index": int(getattr(_LLM_CTX, "api_key_index", 0) or 0),
    }


def restore_llm_context(snap: Dict[str, Any], *, api_key_index: Optional[int] = None) -> None:
    set_llm_context(
        batch_id=str(snap.get("batch_id") or ""),
        task_id=str(snap.get("task_id") or ""),
        worker_slot=str(snap.get("worker_slot") or ""),
        api_key_index=int(api_key_index if api_key_index is not None else snap.get("api_key_index") or 0),
    )


def run_with_llm_context(snap: Dict[str, Any], fn: Any, *args: Any, api_key_index: Optional[int] = None, **kwargs: Any) -> Any:
    """Execute fn in a thread with inherited (or shifted) API-key context."""
    restore_llm_context(snap, api_key_index=api_key_index)
    return fn(*args, **kwargs)


def _estimate_cost_usd(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    low = model_name.lower()
    in_rate, out_rate = 2.50, 10.00
    for key, rates in MODEL_COST_PER_1M_TOKENS.items():
        if key in low:
            in_rate, out_rate = rates
            break
    return round((prompt_tokens * in_rate + completion_tokens * out_rate) / 1_000_000.0, 6)


def _get_connection() -> sqlite3.Connection:
    db_file = Path(os.environ.get("FACTORY_DB_PATH", DB_PATH))
    if db_file.parent and str(db_file.parent) not in {".", ""}:
        db_file.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_file), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA synchronous=NORMAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def _ensure_columns(conn: sqlite3.Connection, table: str, cols_spec: Dict[str, str]) -> None:
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
    for col_name, col_def in cols_spec.items():
        if col_name not in existing:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {col_name} {col_def}")


def init_db() -> None:
    """Create or safely upgrade factory.db schema with batches, funnel metrics, worker jobs, and interventions."""
    with _DB_LOCK:
        conn = _get_connection()
        try:
            existing_tasks = conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name='tasks'"
            ).fetchone()
            if existing_tasks:
                cols = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)").fetchall()}
                if "task_name" not in cols:
                    conn.executescript(
                        """
                        PRAGMA foreign_keys=OFF;
                        DROP TABLE IF EXISTS runs;
                        DROP TABLE IF EXISTS solver_runs;
                        DROP TABLE IF EXISTS diagnostics;
                        DROP TABLE IF EXISTS learned_patterns;
                        DROP TABLE IF EXISTS task_artifacts;
                        DROP TABLE IF EXISTS tasks;
                        PRAGMA foreign_keys=ON;
                        """
                    )

            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS batches (
                    batch_id TEXT PRIMARY KEY,
                    batch_name TEXT NOT NULL,
                    domain TEXT NOT NULL DEFAULT 'Mixed',
                    generate_candidates INTEGER NOT NULL DEFAULT 20,
                    target_qualified INTEGER NOT NULL DEFAULT 3,
                    max_revisions INTEGER NOT NULL DEFAULT 10,
                    concurrent_design INTEGER NOT NULL DEFAULT 4,
                    concurrent_builders INTEGER NOT NULL DEFAULT 2,
                    calibration_workers INTEGER NOT NULL DEFAULT 3,
                    perf_graders INTEGER NOT NULL DEFAULT 1,
                    max_runtime_sec INTEGER NOT NULL DEFAULT 86400,
                    max_token_budget INTEGER NOT NULL DEFAULT 5000000,
                    max_cost_usd REAL NOT NULL DEFAULT 50.0,
                    repository_name TEXT NOT NULL DEFAULT 'harbor-tasks',
                    model_profile TEXT NOT NULL DEFAULT 'gpt-4o-frontier',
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
                    max_revisions INTEGER NOT NULL DEFAULT 10,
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
                    success_count INTEGER NOT NULL DEFAULT 0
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
                """
            )

            # Safe column upgrades for pre-existing factory.db files
            _ensure_columns(
                conn,
                "tasks",
                {
                    "batch_id": "TEXT NOT NULL DEFAULT ''",
                    "domain": "TEXT NOT NULL DEFAULT 'Systems'",
                    "concepts_considered_json": "TEXT NOT NULL DEFAULT '[]'",
                    "max_revisions": "INTEGER NOT NULL DEFAULT 10",
                    "stage": "TEXT NOT NULL DEFAULT 'WAITING'",
                    "ranking_score": "REAL NOT NULL DEFAULT 0.0",
                    "ranking_breakdown_json": "TEXT NOT NULL DEFAULT '{}'",
                    "design_novelty": "REAL NOT NULL DEFAULT 0.0",
                    "mutation_killed": "INTEGER NOT NULL DEFAULT 0",
                    "mutation_total": "INTEGER NOT NULL DEFAULT 0",
                    "ref_runtime_margin": "REAL NOT NULL DEFAULT 1.0",
                    "solve_rate_prelim": "REAL NOT NULL DEFAULT 0.0",
                    "solve_rate_critic": "REAL NOT NULL DEFAULT 0.0",
                    "best_check_fraction": "REAL NOT NULL DEFAULT 0.0",
                    "failure_family_diversity": "INTEGER NOT NULL DEFAULT 0",
                    "patch_convergence": "REAL NOT NULL DEFAULT 0.0",
                    "red_team_recall": "REAL NOT NULL DEFAULT 0.0",
                    "ambiguity_failures": "INTEGER NOT NULL DEFAULT 0",
                    "package_quality": "REAL NOT NULL DEFAULT 0.0",
                    "proxy_results_json": "TEXT NOT NULL DEFAULT '[]'",
                    "mutation_results_json": "TEXT NOT NULL DEFAULT '[]'",
                    "hardening_history_json": "TEXT NOT NULL DEFAULT '[]'",
                    "retirement_json": "TEXT NOT NULL DEFAULT '{}'",
                    "tokens_used": "INTEGER NOT NULL DEFAULT 0",
                    "estimated_cost_usd": "REAL NOT NULL DEFAULT 0.0",
                },
            )
            _ensure_columns(
                conn,
                "task_artifacts",
                {
                    "useful_components_json": "TEXT NOT NULL DEFAULT '[]'",
                    "package_files_json": "TEXT NOT NULL DEFAULT '[]'",
                },
            )
            _ensure_columns(
                conn,
                "diagnostics",
                {
                    "symptom": "TEXT NOT NULL DEFAULT ''",
                    "intervention": "TEXT NOT NULL DEFAULT ''",
                },
            )
            _ensure_columns(
                conn,
                "learned_patterns",
                {
                    "symptom": "TEXT NOT NULL DEFAULT ''",
                    "intervention_template": "TEXT NOT NULL DEFAULT ''",
                    "success_count": "INTEGER NOT NULL DEFAULT 0",
                    "fail_count": "INTEGER NOT NULL DEFAULT 0",
                    "weight_score": "REAL NOT NULL DEFAULT 1.0",
                    "last_outcome_at": "TEXT NOT NULL DEFAULT ''",
                },
            )
            _ensure_columns(
                conn,
                "activity_logs",
                {
                    "batch_id": "TEXT NOT NULL DEFAULT ''",
                },
            )

            conn.executescript(
                """
                CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
                CREATE INDEX IF NOT EXISTS idx_tasks_stage ON tasks(stage);
                CREATE INDEX IF NOT EXISTS idx_tasks_batch ON tasks(batch_id, ranking_score DESC);
                CREATE INDEX IF NOT EXISTS idx_solver_runs_task_ver ON solver_runs(task_id, version);
                CREATE INDEX IF NOT EXISTS idx_diag_task_ver ON diagnostics(task_id, version);
                CREATE INDEX IF NOT EXISTS idx_interventions_task ON interventions(task_id, created_at DESC);
                CREATE INDEX IF NOT EXISTS idx_patterns_triggered ON learned_patterns(times_triggered DESC);
                CREATE INDEX IF NOT EXISTS idx_worker_jobs_batch ON worker_jobs(batch_id, status);
                CREATE INDEX IF NOT EXISTS idx_activity_log_id ON activity_logs(log_id DESC);
                """
            )
            conn.commit()
        finally:
            conn.close()
    seed_llm_protocol_patterns()


def seed_llm_protocol_patterns() -> None:
    """Persist durable SenseNova/OpenAI-compatible output rules used by every agent prompt."""
    seeds = [
        (
            "Models often emit tool-call / exploration prose instead of artifacts",
            "Return ONLY the requested JSON or Markdown. Never emit <tool_call>, function calls, or workspace exploration chatter.",
            "tool_call_or_exploration_prose",
        ),
        (
            "JSON responses are truncated or trailing-comma invalid",
            "Emit one compact valid JSON object with double-quoted keys, no trailing commas, no markdown fences.",
            "invalid_or_truncated_json",
        ),
        (
            "Reference agent returns empty or tiny reference.py",
            "reference_py must be a complete Python 3.11 module (>=200 chars) with CLI main and iterative algorithms only.",
            "empty_reference_py",
        ),
        (
            "Rate-limit / RPM exhaustion under high concurrency",
            "Backoff and retry; keep concurrent LLM builders <= 2 for SenseNova-compatible endpoints.",
            "rpm_exhausted",
        ),
    ]
    for desc, rule, symptom in seeds:
        upsert_learned_pattern(
            category="llm_protocol",
            pattern_description=desc,
            rule_prompt=rule,
            symptom=symptom,
            intervention_template="Retry with stricter protocol prefix; optionally fall back to flash-lite",
            effective=True,
        )
    _decay_poisoned_patterns()


def _decay_poisoned_patterns() -> None:
    """Crush generic schema-parity / design-rank lessons that previously filled memory without helping."""
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                "SELECT pattern_id, pattern_description, rule_prompt FROM learned_patterns"
            ).fetchall()
            now = utc_now_iso()
            for row in rows:
                text = f"{row['pattern_description']} {row['rule_prompt']}".lower()
                if any(m in text for m in GENERIC_PATTERN_DECAY_MARKERS) or "design review funnel" in text or "rank #" in text:
                    conn.execute(
                        """
                        UPDATE learned_patterns
                        SET weight_score = 0.05,
                            fail_count = COALESCE(fail_count, 0) + 3,
                            last_outcome_at = ?
                        WHERE pattern_id = ?
                        """,
                        (now, row["pattern_id"]),
                    )
            conn.commit()
        except sqlite3.OperationalError:
            pass
        finally:
            conn.close()


def is_retryable_llm_error(exc: BaseException | str) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in RETRYABLE_LLM_MARKERS)


def interrupt_running_worker_jobs(
    *,
    batch_id: str = "",
    task_id: str = "",
    reason: str = "Interrupted",
) -> int:
    """Mark RUNNING/QUEUED worker rows finished so pause/resume cannot stack stale builders."""
    now = utc_now_iso()
    detail_suffix = f" [{reason}]"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            clauses = ["status IN ('RUNNING', 'QUEUED')"]
            params: List[Any] = []
            if batch_id:
                clauses.append("batch_id = ?")
                params.append(batch_id)
            if task_id:
                clauses.append("task_id = ?")
                params.append(task_id)
            where = " AND ".join(clauses)
            cur = conn.execute(
                f"""
                UPDATE worker_jobs
                SET status = 'INTERRUPTED',
                    finished_at = ?,
                    detail = CASE
                        WHEN detail LIKE '%[{reason}]%' THEN detail
                        ELSE substr(detail || ?, 1, 400)
                    END
                WHERE {where}
                """,
                (now, detail_suffix, *params),
            )
            conn.commit()
            return int(cur.rowcount or 0)
        finally:
            conn.close()


def recover_interrupted_state() -> Optional[Dict[str, Any]]:
    """
    Crash recovery on startup:
    Any RUNNING worker jobs from an unclean shutdown become INTERRUPTED;
    any RUNNING batch becomes PAUSED so the operator or auto-resumer can continue cleanly.
    """
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                UPDATE worker_jobs
                SET status = 'INTERRUPTED', finished_at = ?
                WHERE status IN ('RUNNING', 'QUEUED')
                """,
                (now,),
            )
            running_batch = conn.execute(
                "SELECT * FROM batches WHERE status = 'RUNNING' ORDER BY updated_at DESC LIMIT 1"
            ).fetchone()
            if running_batch:
                conn.execute(
                    """
                    UPDATE batches
                    SET status = 'PAUSED',
                        stop_reason = 'Process restarted — batch state preserved in SQLite WAL for crash-safe resume.',
                        updated_at = ?
                    WHERE batch_id = ?
                    """,
                    (now, running_batch["batch_id"]),
                )
            conn.commit()
            if running_batch:
                return dict(running_batch)
            return None
        finally:
            conn.close()


def llm_call_timeout() -> float:
    """Per-call HTTP timeout. Parallel builds need headroom — 120s was causing mass revisions."""
    raw = os.environ.get("LLM_CALL_TIMEOUT_SEC", "").strip()
    if raw:
        try:
            return max(30.0, float(raw))
        except ValueError:
            pass
    # Default 300s: Spec/Ref/Cases prompts are large; SenseNova often exceeds 2 minutes under load.
    return 300.0


def llm_max_attempts() -> int:
    raw = os.environ.get("LLM_MAX_ATTEMPTS", "").strip()
    if raw:
        try:
            return max(1, min(8, int(raw)))
        except ValueError:
            pass
    return 5


def get_openai_client(*, timeout: float = 0.0, api_key: str = "") -> Optional[OpenAI]:
    key = (api_key or resolve_api_key()).strip()
    if not key:
        return None
    base_url = os.environ.get("OPENAI_BASE_URL", "").strip() or None
    to = float(timeout) if timeout and timeout > 0 else llm_call_timeout()
    return OpenAI(api_key=key, base_url=base_url, timeout=to, max_retries=0)


def _strip_tool_call_noise(text: str) -> str:
    cleaned = text.strip()
    cleaned = re.sub(r"<tool_call>[\s\S]*?</tool_call>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<\|tool_call\|?>[\s\S]*?<\|?/tool_call\|?>", "", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(
        r"(?is)I'll start by exploring[\s\S]{0,400}?(?=\{|```|$)",
        "",
        cleaned,
    )
    cleaned = re.sub(
        r"(?is)Looking at this task[\s\S]{0,400}?(?=\{|```|$)",
        "",
        cleaned,
    )
    return cleaned.strip()


def _extract_json_block(text: str) -> Dict[str, Any]:
    cleaned = _strip_tool_call_noise(text)
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
        cleaned = re.sub(r"\s*```$", "", cleaned)
    # Prefer fenced JSON if present mid-response.
    fence = re.search(r"```(?:json)?\s*(\{[\s\S]*?\})\s*```", text)
    if fence:
        cleaned = fence.group(1).strip()

    candidates = [cleaned]
    first = cleaned.find("{")
    last = cleaned.rfind("}")
    if first >= 0 and last > first:
        candidates.append(cleaned[first : last + 1])

    errors: List[str] = []
    for cand in candidates:
        for variant in (
            cand,
            re.sub(r",\s*([}\]])", r"\1", cand),
            re.sub(r"[\x00-\x1f]+", " ", cand),
        ):
            try:
                parsed = json.loads(variant)
                if isinstance(parsed, dict):
                    return parsed
            except json.JSONDecodeError as exc:
                errors.append(str(exc))
                continue
    raise ValueError(f"Could not parse JSON object from LLM response: {cleaned[:300]}")


def _fallback_model_name(primary: str) -> str:
    proxy = os.environ.get("PROXY_MODELS", "").strip()
    if proxy:
        lite = proxy.split(",")[0].strip()
        if lite and lite != primary:
            return lite
    if "flash" in primary and "lite" not in primary:
        return primary.replace("flash", "flash-lite") if "flash-lite" not in primary else primary
    return os.environ.get("TEST_AGENT_MODEL", "").strip() or primary


def _with_protocol_prefix(system_prompt: str) -> str:
    if "OUTPUT PROTOCOL (MANDATORY)" in system_prompt:
        return system_prompt
    return f"{LLM_PROTOCOL_SYSTEM_PREFIX}\n{system_prompt}"


def record_protocol_failure(symptom: str, detail: str) -> None:
    upsert_learned_pattern(
        category="llm_protocol",
        pattern_description=f"Observed LLM protocol failure: {symptom[:160]}",
        rule_prompt=(
            "Retry with compact JSON-only output, no tool calls, no exploration prose. "
            f"Detail: {detail[:220]}"
        ),
        symptom=symptom[:200],
        intervention_template="Backoff + stricter protocol prefix + optional flash-lite fallback",
        effective=False,
    )


def record_token_usage(
    *,
    batch_id: str = "",
    task_id: str = "",
    model_name: str = "gpt-4o",
    prompt_tokens: int = 0,
    completion_tokens: int = 0,
) -> None:
    total = max(0, int(prompt_tokens)) + max(0, int(completion_tokens))
    if total <= 0:
        return
    cost = _estimate_cost_usd(model_name, int(prompt_tokens), int(completion_tokens))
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
                    (total, int(prompt_tokens), int(completion_tokens), cost, now, batch_id),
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
                    (total, cost, now, task_id),
                )
            conn.commit()
        finally:
            conn.close()


def call_llm_text(
    *,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    batch_id: str = "",
    task_id: str = "",
    max_attempts: int = 0,
    expect_json: bool = False,
) -> str:
    """Call OpenAI-compatible endpoint with protocol prefix, retries, and token accounting."""
    import time

    if not list_api_keys():
        raise RuntimeError("OPENAI_API_KEY / OPENAI_API_KEYS is not configured in .env")

    primary = model_name.strip()
    lite = _fallback_model_name(primary)
    last_err: Optional[BaseException] = None
    sys_prompt = _with_protocol_prefix(system_prompt)
    pool_n = api_key_pool_size()
    attempts = max_attempts if max_attempts and max_attempts > 0 else llm_max_attempts()

    for attempt in range(1, attempts + 1):
        # On RPM/quota, rotate to the next key in the pool (each key has its own quota).
        key = resolve_api_key(rotate=(attempt > 1 and last_err is not None and is_retryable_llm_error(last_err)))
        client = get_openai_client(api_key=key)
        if client is None:
            raise RuntimeError("OPENAI_API_KEY / OPENAI_API_KEYS is not configured in .env")
        model = primary if attempt <= 2 or lite == primary else lite
        retry_user = user_prompt
        if attempt > 1:
            retry_user = (
                user_prompt
                + "\n\n### RETRY INSTRUCTION\n"
                + (
                    "Previous reply was invalid. Return ONLY one compact valid JSON object. "
                    "No markdown fences, no tool calls, no exploration text."
                    if expect_json
                    else "Previous reply was invalid. Return ONLY the requested artifact. "
                    "No tool calls, no exploration text."
                )
            )
        try:
            resp = client.chat.completions.create(
                model=model,
                temperature=max(0.0, temperature - 0.05 * (attempt - 1)),
                messages=[
                    {"role": "system", "content": sys_prompt},
                    {"role": "user", "content": retry_user},
                ],
            )
            usage = getattr(resp, "usage", None)
            if usage is not None:
                ctx_batch, ctx_task = get_llm_context()
                record_token_usage(
                    batch_id=batch_id or ctx_batch,
                    task_id=task_id or ctx_task,
                    model_name=model,
                    prompt_tokens=int(getattr(usage, "prompt_tokens", 0) or 0),
                    completion_tokens=int(getattr(usage, "completion_tokens", 0) or 0),
                )
            content = (resp.choices[0].message.content or "").strip()
            if not content:
                raise RuntimeError("LLM returned empty content")
            if expect_json:
                # Validate early so callers get automatic retries.
                _extract_json_block(content)
            elif "<tool_call>" in content.lower() or "i'll start by exploring" in content.lower():
                raise RuntimeError("LLM returned tool_call/exploration prose instead of artifact")
            return _strip_tool_call_noise(content)
        except Exception as exc:  # noqa: BLE001 - retry transient provider/format failures
            last_err = exc
            msg = str(exc).lower()
            record_protocol_failure(type(exc).__name__, str(exc)[:240])
            if attempt >= attempts:
                break
            # Rotate key immediately on rate-limit; brief backoff otherwise.
            if "rpm" in msg or "429" in msg or "quota" in msg:
                resolve_api_key(rotate=True)
                wait_s = min(8.0, 0.6 * attempt) if pool_n > 1 else min(40.0, 2.0 * (2 ** (attempt - 1)))
            else:
                wait_s = min(20.0, 1.2 * (2 ** (attempt - 1)))
            time.sleep(wait_s)
            continue

    raise RuntimeError(f"LLM text call failed after {attempts} attempts: {last_err}")


def call_llm_json(
    *,
    model_env_var: str = "MAIN_MODEL",
    explicit_model: str = "",
    system_prompt: str,
    user_prompt: str,
    fallback_model: str = "sensenova-6.8-flash",
    temperature: float = 0.2,
    batch_id: str = "",
    task_id: str = "",
    max_attempts: int = 5,
) -> Dict[str, Any]:
    """Call OpenAI-compatible endpoint and return parsed JSON dict with retries/repair."""
    model = explicit_model.strip() or os.environ.get(model_env_var, "").strip() or fallback_model
    content = call_llm_text(
        model_name=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        batch_id=batch_id,
        task_id=task_id,
        expect_json=True,
        max_attempts=max_attempts,
    )
    return _extract_json_block(content)


def build_race_width() -> int:
    """How many keys race a single slow build LLM call (first valid wins). Default off (1)."""
    raw = os.environ.get("BUILD_RACE_WIDTH", "1").strip() or "1"
    pool = api_key_pool_size()
    try:
        return max(1, min(pool, int(raw)))
    except ValueError:
        return 1


def recommended_builder_concurrency() -> int:
    """Keep builders × race_width from oversubscribing the key pool."""
    pool = api_key_pool_size()
    race = build_race_width()
    profile = os.environ.get("BUILD_SPEED_PROFILE", "balanced").strip().lower()
    if race <= 1 or profile in {"throughput", "wide"}:
        return max(1, min(8, pool))
    if profile in {"aggressive", "fast"}:
        # More parallel builds; raced steps still steal sibling keys briefly.
        return max(2, min(8, pool - 1))
    # balanced: e.g. 5 keys, race 2 → ~2 parallel builds
    return max(1, min(8, max(1, pool // race)))


def call_llm_text_raced(
    *,
    model_name: str,
    system_prompt: str,
    user_prompt: str,
    temperature: float = 0.2,
    batch_id: str = "",
    task_id: str = "",
    expect_json: bool = False,
    race_width: Optional[int] = None,
    validate: Optional[Any] = None,
) -> str:
    """
    Fire the same prompt on several API keys; return the first valid response.
    Speeds up slow build steps without splitting one artifact across agents.
    """
    from concurrent.futures import ThreadPoolExecutor, wait, FIRST_COMPLETED

    width = max(1, min(api_key_pool_size(), int(race_width if race_width is not None else build_race_width())))
    if width <= 1:
        return call_llm_text(
            model_name=model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            batch_id=batch_id,
            task_id=task_id,
            expect_json=expect_json,
            max_attempts=4,
        )

    snap = snapshot_llm_context()
    base_idx = int(snap.get("api_key_index") or 0)
    pool_n = api_key_pool_size()
    errors: List[str] = []

    def _one(offset: int) -> str:
        # Inherit context then force a shorter client timeout for raced attempts.
        restore_llm_context(snap, api_key_index=(base_idx + offset) % pool_n)
        text = call_llm_text(
            model_name=model_name,
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            batch_id=batch_id,
            task_id=task_id,
            expect_json=expect_json,
            max_attempts=2,  # race replaces deep serial retries
        )
        if validate is not None:
            validate(text)
        return text

    with ThreadPoolExecutor(max_workers=width, thread_name_prefix="llm-race") as pool:
        futs = {pool.submit(_one, i): i for i in range(width)}
        pending = set(futs)
        while pending:
            done, pending = wait(pending, return_when=FIRST_COMPLETED)
            for fut in done:
                try:
                    result = fut.result()
                    # Cancel siblings best-effort (may still finish network-side).
                    for other in pending:
                        other.cancel()
                    return result
                except Exception as exc:  # noqa: BLE001
                    errors.append(str(exc)[:180])
                    continue
    raise RuntimeError(
        f"Raced LLM call failed on all {width} keys: " + " | ".join(errors[:3])
    )


def call_llm_json_raced(
    *,
    model_env_var: str = "MAIN_MODEL",
    explicit_model: str = "",
    system_prompt: str,
    user_prompt: str,
    fallback_model: str = "sensenova-6.8-flash",
    temperature: float = 0.2,
    batch_id: str = "",
    task_id: str = "",
    race_width: Optional[int] = None,
    validate: Optional[Any] = None,
) -> Dict[str, Any]:
    """Raced JSON LLM call — first parseable/valid dict wins across keys."""
    model = explicit_model.strip() or os.environ.get(model_env_var, "").strip() or fallback_model

    def _validate_json_text(text: str) -> None:
        parsed = _extract_json_block(text)
        if validate is not None:
            validate(parsed)

    content = call_llm_text_raced(
        model_name=model,
        system_prompt=system_prompt,
        user_prompt=user_prompt,
        temperature=temperature,
        batch_id=batch_id,
        task_id=task_id,
        expect_json=True,
        race_width=race_width,
        validate=_validate_json_text if validate is not None else None,
    )
    parsed = _extract_json_block(content)
    if validate is not None:
        validate(parsed)
    return parsed


def create_batch(config: Dict[str, Any]) -> Dict[str, Any]:
    batch_id = config.get("batch_id") or f"batch_{uuid.uuid4().hex[:8]}"
    now = utc_now_iso()
    batch_name = config.get("batch_name") or f"Batch-{datetime.now().strftime('%m%d-%H%M')}"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO batches (
                    batch_id, batch_name, domain, generate_candidates, target_qualified,
                    max_revisions, concurrent_design, concurrent_builders, calibration_workers,
                    perf_graders, max_runtime_sec, max_token_budget, max_cost_usd,
                    repository_name, model_profile, blind_models_csv, proxy_models_csv,
                    auto_package, auto_zip, auto_git_push, custom_grade_cmd,
                    tokens_used, prompt_tokens, completion_tokens, estimated_cost_usd,
                    status, stop_reason, elapsed_sec, started_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 0, 0, 0.0, 'RUNNING', '', 0.0, ?, ?)
                """,
                (
                    batch_id,
                    batch_name,
                    str(config.get("domain", "Mixed")),
                    int(config.get("generate_candidates", 20)),
                    int(config.get("target_qualified", 3)),
                    int(config.get("max_revisions", 10)),
                    int(config.get("concurrent_design", 4)),
                    int(config.get("concurrent_builders", 2)),
                    int(config.get("calibration_workers", 3)),
                    int(config.get("perf_graders", 1)),
                    int(config.get("max_runtime_sec", 86400)),
                    int(config.get("max_token_budget", 5000000)),
                    float(config.get("max_cost_usd", 50.0)),
                    str(config.get("repository_name", "harbor-tasks")),
                    str(config.get("model_profile", "gpt-4o-frontier")),
                    str(config.get("blind_models_csv", "")),
                    str(config.get("proxy_models_csv", "")),
                    1 if config.get("auto_package", True) else 0,
                    1 if config.get("auto_zip", True) else 0,
                    1 if config.get("auto_git_push", False) else 0,
                    str(config.get("custom_grade_cmd", "")),
                    now,
                    now,
                ),
            )
            conn.commit()
            row = conn.execute("SELECT * FROM batches WHERE batch_id = ?", (batch_id,)).fetchone()
            return dict(row)
        finally:
            conn.close()


def update_batch(batch_id: str, **fields: Any) -> None:
    allowed = {
        "status",
        "stop_reason",
        "elapsed_sec",
        "tokens_used",
        "estimated_cost_usd",
    }
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return
    updates["updated_at"] = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            cols = ", ".join(f"{k} = ?" for k in updates)
            vals = list(updates.values()) + [batch_id]
            conn.execute(f"UPDATE batches SET {cols} WHERE batch_id = ?", vals)
            conn.commit()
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


def get_latest_batch() -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            row = conn.execute(
                "SELECT * FROM batches ORDER BY started_at DESC, updated_at DESC LIMIT 1"
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def list_batches(limit: int = 20) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                "SELECT * FROM batches ORDER BY started_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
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
    clean_msg = message.strip()[:2000]
    if not clean_msg:
        return
    clean_level = level if level in {"INFO", "SUCCESS", "WARN", "ERROR"} else "INFO"
    hms = local_hms()
    now_iso = utc_now_iso()
    formatted = clean_msg if clean_msg.startswith("[") else f"[{hms}] {clean_msg}"

    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO activity_logs (batch_id, task_id, step, level, message, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (batch_id, task_id, int(step), clean_level, formatted, now_iso),
            )
            conn.execute(
                """
                DELETE FROM activity_logs
                WHERE log_id NOT IN (
                    SELECT log_id FROM activity_logs ORDER BY log_id DESC LIMIT 600
                )
                """
            )
            conn.commit()
        finally:
            conn.close()


def list_activity_logs(limit: int = 150, task_id: str = "") -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_id:
                rows = conn.execute(
                    """
                    SELECT log_id, batch_id, task_id, step, level, message, created_at
                    FROM activity_logs
                    WHERE task_id = ?
                    ORDER BY log_id DESC
                    LIMIT ?
                    """,
                    (task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT log_id, batch_id, task_id, step, level, message, created_at
                    FROM activity_logs
                    ORDER BY log_id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            items = [dict(r) for r in rows]
            items.reverse()
            return items
        finally:
            conn.close()


def upsert_worker_job(
    *,
    job_id: Optional[str] = None,
    batch_id: str,
    task_id: str,
    worker_pool: str,
    worker_slot: str,
    role: str,
    step: int,
    status: str,
    detail: str = "",
) -> str:
    jid = job_id or f"job_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    finished = now if status in {"DONE", "FAILED", "INTERRUPTED", "STOPPED"} else ""
    with _DB_LOCK:
        conn = _get_connection()
        try:
            # One live job per task+pool — close leftovers before opening a new RUNNING row.
            if status == "RUNNING" and task_id and not job_id:
                conn.execute(
                    """
                    UPDATE worker_jobs
                    SET status = 'INTERRUPTED', finished_at = ?,
                        detail = substr(detail || ' [superseded by new worker]', 1, 400)
                    WHERE task_id = ? AND worker_pool = ? AND status IN ('RUNNING', 'QUEUED')
                    """,
                    (now, task_id, worker_pool),
                )
            conn.execute(
                """
                INSERT INTO worker_jobs (
                    job_id, batch_id, task_id, worker_pool, worker_slot,
                    role, step, status, detail, started_at, finished_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(job_id) DO UPDATE SET
                    step=excluded.step,
                    status=excluded.status,
                    detail=excluded.detail,
                    finished_at=CASE WHEN excluded.finished_at != '' THEN excluded.finished_at ELSE worker_jobs.finished_at END
                """,
                (jid, batch_id, task_id, worker_pool, worker_slot, role, int(step), status, detail[:400], now, finished),
            )
            conn.commit()
        finally:
            conn.close()
    return jid


def list_worker_jobs(batch_id: str = "", task_id: str = "", limit: int = 80) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM worker_jobs WHERE task_id = ? ORDER BY started_at DESC LIMIT ?",
                    (task_id, limit),
                ).fetchall()
            elif batch_id:
                rows = conn.execute(
                    "SELECT * FROM worker_jobs WHERE batch_id = ? ORDER BY started_at DESC LIMIT ?",
                    (batch_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM worker_jobs ORDER BY started_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def create_task(
    *,
    task_id: str,
    batch_id: str = "",
    task_name: str,
    domain: str = "Systems",
    concept_summary: str = "",
    difficulty_clusters: Optional[List[str]] = None,
    concepts_considered: Optional[List[Dict[str, Any]]] = None,
    stage: str = "WAITING",
    max_revisions: int = 10,
    scratch_dir: str = "",
    package_dir: str = "",
) -> None:
    now = utc_now_iso()
    clusters_json = json.dumps(difficulty_clusters or [])
    considered_json = json.dumps(concepts_considered or [])
    clean_stage = stage if stage in VALID_STAGES else "WAITING"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO tasks (
                    task_id, batch_id, task_name, domain, concept_summary,
                    concepts_considered_json, difficulty_clusters_json,
                    version, max_revisions, current_step, stage, frozen_hashes_json,
                    oracle_reward, nop_reward, blind_pass_count, status,
                    ranking_score, ranking_breakdown_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, 1, ?, '{}', NULL, NULL, 0, 'ACTIVE', 0.0, '{}', ?)
                """,
                (
                    task_id,
                    batch_id,
                    task_name,
                    domain,
                    concept_summary,
                    considered_json,
                    clusters_json,
                    int(max_revisions),
                    clean_stage,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO task_artifacts (
                    task_id, scratch_dir, package_dir, archive_path, reject_reason,
                    audit_report_json, useful_components_json, package_files_json
                ) VALUES (?, ?, ?, '', '', '{}', '[]', '[]')
                """,
                (task_id, scratch_dir, package_dir),
            )
            conn.commit()
        finally:
            conn.close()


def update_task_fields(task_id: str, **fields: Any) -> None:
    task_allowed = {
        "batch_id",
        "task_name",
        "domain",
        "concept_summary",
        "concepts_considered_json",
        "difficulty_clusters_json",
        "version",
        "max_revisions",
        "current_step",
        "stage",
        "frozen_hashes_json",
        "oracle_reward",
        "nop_reward",
        "blind_pass_count",
        "status",
        "ranking_score",
        "ranking_breakdown_json",
        "design_novelty",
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
        "branch_name",
        "commit_sha",
    }
    art_allowed = {
        "scratch_dir",
        "package_dir",
        "archive_path",
        "reject_reason",
        "audit_report_json",
        "useful_components_json",
        "package_files_json",
    }

    task_updates = {k: v for k, v in fields.items() if k in task_allowed}
    art_updates = {k: v for k, v in fields.items() if k in art_allowed}

    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_updates:
                task_updates["updated_at"] = utc_now_iso()
                cols = ", ".join(f"{k} = ?" for k in task_updates)
                vals = list(task_updates.values()) + [task_id]
                conn.execute(f"UPDATE tasks SET {cols} WHERE task_id = ?", vals)
            if art_updates:
                cols = ", ".join(f"{k} = ?" for k in art_updates)
                vals = list(art_updates.values()) + [task_id]
                conn.execute(f"UPDATE task_artifacts SET {cols} WHERE task_id = ?", vals)
            conn.commit()
        finally:
            conn.close()


def compute_candidate_ranking(task_id: str) -> Tuple[float, Dict[str, Any]]:
    """
    Compute live 14-factor ranking score (0..100) for a candidate and persist breakdown.
    Factors:
      1. design_novelty, 2. independent_clusters, 3. oracle_status, 4. nop_status,
      5. mutation_coverage, 6. ref_runtime_margin, 7. prelim_solve_rate,
      8. critic_solve_rate, 9. best_check_fraction, 10. failure_family_diversity,
      11. patch_convergence, 12. red_team_recall, 13. ambiguity_failures, 14. package_quality
    """
    task = get_task(task_id)
    if not task:
        return 0.0, {}

    try:
        clusters = json.loads(task.get("difficulty_clusters_json") or "[]")
        cluster_count = len(clusters) if isinstance(clusters, list) else 0
    except Exception:
        cluster_count = 0

    design_novelty = max(0.0, min(1.0, float(task.get("design_novelty") or 0.0)))
    oracle_r = task.get("oracle_reward")
    nop_r = task.get("nop_reward")
    mut_killed = int(task.get("mutation_killed") or 0)
    mut_total = int(task.get("mutation_total") or 0)
    mut_cov = (mut_killed / mut_total) if mut_total > 0 else 0.0
    ref_margin = max(0.0, min(1.0, float(task.get("ref_runtime_margin") or 0.0)))
    solve_prelim = max(0.0, min(1.0, float(task.get("solve_rate_prelim") or 0.0)))
    solve_critic = max(0.0, min(1.0, float(task.get("solve_rate_critic") or 0.0)))
    best_chk = max(0.0, min(1.0, float(task.get("best_check_fraction") or 0.0)))
    fam_div = max(0, int(task.get("failure_family_diversity") or 0))
    patch_conv = max(0.0, min(1.0, float(task.get("patch_convergence") or 0.0)))
    red_recall = max(0.0, min(1.0, float(task.get("red_team_recall") or 0.0)))
    amb_fails = max(0, int(task.get("ambiguity_failures") or 0))
    pkg_qual = max(0.0, min(1.0, float(task.get("package_quality") or 0.0)))

    # Subscores out of factor weights totaling 100
    s_novelty = design_novelty * 8.0
    s_clusters = min(1.0, cluster_count / 5.0) * 10.0
    s_oracle = 10.0 if oracle_r == 1 else (0.0 if oracle_r == 0 else 3.0)
    s_nop = 8.0 if nop_r == 0 else (-12.0 if nop_r == 1 else 2.0)
    s_mutation = mut_cov * 8.0
    s_margin = ref_margin * 6.0

    # Target low solve rate (0..0.20 optimal; >=0.40 strongly penalized)
    if oracle_r is None and task.get("current_step", 1) < 15:
        s_prelim = 6.0
        s_critic = 5.0
    else:
        s_prelim = max(0.0, (1.0 - solve_prelim * 1.4)) * 12.0
        s_critic = max(0.0, (1.0 - solve_critic * 1.25)) * 10.0

    # Sweet spot for partial checks: solvers fail overall yet get 0.25..0.75 check fraction
    if best_chk <= 0.0:
        s_best_chk = 1.5
    elif best_chk <= 0.8:
        s_best_chk = 5.0
    else:
        s_best_chk = 3.0

    s_diversity = min(1.0, fam_div / 4.0) * 6.0
    s_patch_conv = (1.0 - patch_conv) * 5.0
    s_red_team = (1.0 - red_recall) * 6.0
    s_ambiguity = max(-10.0, 5.0 - amb_fails * 4.0)
    s_package = pkg_qual * 6.0

    raw_total = (
        s_novelty
        + s_clusters
        + s_oracle
        + s_nop
        + s_mutation
        + s_margin
        + s_prelim
        + s_critic
        + s_best_chk
        + s_diversity
        + s_patch_conv
        + s_red_team
        + s_ambiguity
        + s_package
    )
    score = round(max(0.0, min(100.0, raw_total)), 2)

    breakdown = {
        "design_novelty": round(design_novelty, 3),
        "independent_clusters": cluster_count,
        "oracle_status": "PASS" if oracle_r == 1 else ("FAIL" if oracle_r == 0 else "PENDING"),
        "nop_status": "FAIL_OK" if nop_r == 0 else ("LEAK_PASS" if nop_r == 1 else "PENDING"),
        "mutation_coverage": f"{mut_killed}/{mut_total}" if mut_total else "0/0",
        "ref_runtime_margin": round(ref_margin, 3),
        "prelim_solve_rate": round(solve_prelim, 3),
        "critic_solve_rate": round(solve_critic, 3),
        "best_check_fraction": round(best_chk, 3),
        "failure_family_diversity": fam_div,
        "patch_convergence": round(patch_conv, 3),
        "red_team_recall": round(red_recall, 3),
        "ambiguity_failures": amb_fails,
        "package_quality": round(pkg_qual, 3),
    }

    update_task_fields(
        task_id,
        ranking_score=score,
        ranking_breakdown_json=json.dumps(breakdown),
    )
    return score, breakdown


def _lesson_from_retire_reason(reason: str, lessons_learned: str = "") -> Optional[Tuple[str, str, str]]:
    """Map retire reasons to durable lessons. Skip junk that previously poisoned memory."""
    reason_l = (reason or "").lower()
    lesson_l = (lessons_learned or "").lower()
    # Never learn from design/build funnel deferrals or generic schema-parity fluff.
    if any(
        m in reason_l
        for m in (
            "design review",
            "funnel deferred",
            "build funnel",
            "parked as spare",
            "rank #",
        )
    ):
        return None
    if any(m in lesson_l or m in reason_l for m in GENERIC_PATTERN_DECAY_MARKERS):
        # Replace poisoned lesson with protocol guidance when the failure was LLM-shaped.
        if is_retryable_llm_error(reason):
            return (
                "llm_protocol",
                "LLM build artifacts failed protocol/JSON/reference completeness",
                "Emit compact JSON-only artifacts; reference.py must include CLI main; never tool_call/exploration prose.",
            )
        return None
    if is_retryable_llm_error(reason) or any(
        m in reason_l for m in ("parse json", "tool_call", "reference", "exploring")
    ):
        rule = (lessons_learned or "").strip()
        if not rule or any(m in rule.lower() for m in GENERIC_PATTERN_DECAY_MARKERS):
            rule = (
                "Return ONLY compact JSON/Markdown artifacts. "
                "reference.py must be complete with if __name__ == '__main__' CLI. No tool_call prose."
            )
        return ("llm_protocol", f"Protocol/build failure: {reason[:160]}", rule[:500])
    if lessons_learned.strip():
        return ("structural_hardening", f"Retired lesson: {reason[:160]}", lessons_learned[:500])
    return None


def retire_task(
    task_id: str,
    *,
    reason: str,
    calibration_evidence: str = "",
    useful_components: Optional[List[str]] = None,
    lessons_learned: str = "",
) -> None:
    task = get_task(task_id)
    last_ver = int(task["version"]) if task else 1
    dossier = {
        "reason": reason[:1200],
        "last_version": last_ver,
        "calibration_evidence": calibration_evidence[:2000],
        "useful_components": useful_components or [],
        "lessons_learned": lessons_learned[:1200],
        "retired_at": utc_now_iso(),
    }
    update_task_fields(
        task_id,
        stage="RETIRED",
        status="RETIRED",
        reject_reason=reason[:500],
        retirement_json=json.dumps(dossier),
        useful_components_json=json.dumps(useful_components or []),
    )
    mapped = _lesson_from_retire_reason(reason, lessons_learned)
    if mapped:
        category, desc, rule = mapped
        try:
            upsert_learned_pattern(
                category=category,
                pattern_description=desc,
                rule_prompt=rule,
                symptom="llm_build_failure" if category == "llm_protocol" else "retired_candidate",
                intervention_template=(
                    "Retry with protocol-hardened LLM calls before retiring"
                    if category == "llm_protocol"
                    else "Avoid pattern or add structural decoupling early"
                ),
            )
        except Exception:
            # Learning must never halt the autonomous funnel.
            pass


def get_task(task_id: str) -> Optional[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            row = conn.execute(
                """
                SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path,
                       a.reject_reason, a.audit_report_json,
                       a.useful_components_json, a.package_files_json
                FROM tasks t
                LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                WHERE t.task_id = ?
                """,
                (task_id,),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()


def list_tasks(batch_id: Optional[str] = None, limit: int = 300) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if batch_id:
                rows = conn.execute(
                    """
                    SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason,
                           a.useful_components_json, a.package_files_json,
                           (SELECT d.root_cause FROM diagnostics d
                            WHERE d.task_id = t.task_id
                            ORDER BY d.created_at DESC LIMIT 1) AS latest_root_cause
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    WHERE t.batch_id = ?
                    ORDER BY t.ranking_score DESC, t.updated_at DESC
                    LIMIT ?
                    """,
                    (batch_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason,
                           a.useful_components_json, a.package_files_json,
                           (SELECT d.root_cause FROM diagnostics d
                            WHERE d.task_id = t.task_id
                            ORDER BY d.created_at DESC LIMIT 1) AS latest_root_cause
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    ORDER BY t.ranking_score DESC, t.updated_at DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def list_existing_task_names() -> List[str]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute("SELECT task_name FROM tasks").fetchall()
            return [str(r["task_name"]) for r in rows]
        finally:
            conn.close()


def get_verified_hard_tasks(batch_id: Optional[str] = None) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if batch_id:
                rows = conn.execute(
                    """
                    SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    WHERE t.batch_id = ? AND (t.stage = 'QUALIFIED' OR t.status IN ('VERIFIED_HARD', 'COMMITTED'))
                    ORDER BY t.ranking_score DESC, t.updated_at DESC
                    """,
                    (batch_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    """
                    SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path, a.reject_reason
                    FROM tasks t
                    LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                    WHERE t.stage = 'QUALIFIED' OR t.status IN ('VERIFIED_HARD', 'COMMITTED')
                    ORDER BY t.ranking_score DESC, t.updated_at DESC
                    """
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def upsert_solver_run(
    *,
    run_id: Optional[str] = None,
    task_id: str,
    version: int,
    slot: str,
    model_name: str,
    reward: int = 0,
    checks_passed: int = 0,
    checks_failed: int = 0,
    failure_family: str = "none",
    patch_lines: int = 0,
    run_status: str = "COMPLETED",
    duration_sec: float = 0.0,
    raw_logs: str = "",
    trajectory: str = "",
) -> str:
    rid = run_id or f"run_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    fam = failure_family if failure_family in VALID_FAILURE_FAMILIES else "semantic"
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO solver_runs (
                    run_id, task_id, version, slot, model_name,
                    reward, checks_passed, checks_failed, failure_family,
                    patch_lines, run_status, duration_sec, raw_logs, trajectory, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    model_name=excluded.model_name,
                    reward=excluded.reward,
                    checks_passed=excluded.checks_passed,
                    checks_failed=excluded.checks_failed,
                    failure_family=excluded.failure_family,
                    patch_lines=excluded.patch_lines,
                    run_status=excluded.run_status,
                    duration_sec=excluded.duration_sec,
                    raw_logs=excluded.raw_logs,
                    trajectory=excluded.trajectory
                """,
                (
                    rid,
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
                    raw_logs[:100_000],
                    trajectory[:200_000],
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return rid


def list_solver_runs(
    task_id: Optional[str] = None,
    version: Optional[int] = None,
    limit: int = 120,
) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_id and version is not None:
                rows = conn.execute(
                    """
                    SELECT * FROM solver_runs
                    WHERE task_id = ? AND version = ?
                    ORDER BY created_at ASC
                    LIMIT ?
                    """,
                    (task_id, int(version), limit),
                ).fetchall()
            elif task_id:
                rows = conn.execute(
                    """
                    SELECT * FROM solver_runs
                    WHERE task_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM solver_runs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def get_blind_scoreboard(task_id: str, version: int) -> List[Dict[str, Any]]:
    """Return all 5 blind slot statuses (blind-1..blind-5) for live dashboard & candidate detail display."""
    runs = list_solver_runs(task_id=task_id, version=version, limit=40)
    by_slot = {r["slot"]: r for r in runs}
    board: List[Dict[str, Any]] = []
    for idx in range(1, 6):
        slot = f"blind-{idx}"
        r = by_slot.get(slot)
        if not r:
            board.append(
                {
                    "slot": slot,
                    "model_name": "Pending",
                    "run_status": "PENDING",
                    "reward": None,
                    "checks_passed": 0,
                    "checks_failed": 0,
                    "failure_family": "",
                    "patch_lines": 0,
                    "duration_sec": 0.0,
                }
            )
        else:
            board.append(
                {
                    "slot": slot,
                    "model_name": r["model_name"],
                    "run_status": r["run_status"],
                    "reward": r["reward"],
                    "checks_passed": r["checks_passed"],
                    "checks_failed": r["checks_failed"],
                    "failure_family": r["failure_family"],
                    "patch_lines": r["patch_lines"],
                    "duration_sec": r["duration_sec"],
                }
            )
    return board


def record_diagnostic(
    *,
    task_id: str,
    version: int,
    slot: str,
    was_requirement_public: bool,
    was_substantive_repair: bool,
    identical_failure_cluster: str,
    root_cause: str,
    hardening_clusters_added: Optional[List[str]] = None,
    symptom: str = "",
    intervention: str = "",
    was_effective: Optional[int] = None,
) -> str:
    diag_id = f"diag_{uuid.uuid4().hex[:12]}"
    now = utc_now_iso()
    clusters_json = json.dumps(hardening_clusters_added or [])
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO diagnostics (
                    diag_id, task_id, version, slot,
                    was_requirement_public, was_substantive_repair,
                    identical_failure_cluster, symptom, intervention,
                    root_cause, hardening_clusters_added, was_effective, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    diag_id,
                    task_id,
                    int(version),
                    slot,
                    1 if was_requirement_public else 0,
                    1 if was_substantive_repair else 0,
                    identical_failure_cluster[:200],
                    symptom[:200],
                    intervention[:300],
                    root_cause[:4000],
                    clusters_json,
                    was_effective,
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return diag_id


def record_intervention(
    *,
    task_id: str,
    version_from: int,
    version_to: int,
    symptom: str,
    intervention_type: str,
    intervention_summary: str,
    clusters_added: List[str],
    solve_rate_before: float,
) -> str:
    iid = f"intv_{uuid.uuid4().hex[:10]}"
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                INSERT INTO interventions (
                    intervention_id, task_id, version_from, version_to,
                    symptom, intervention_type, intervention_summary,
                    clusters_added_json, solve_rate_before, solve_rate_after,
                    outcome, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 'PENDING', ?)
                """,
                (
                    iid,
                    task_id,
                    int(version_from),
                    int(version_to),
                    symptom[:300],
                    intervention_type[:120],
                    intervention_summary[:1000],
                    json.dumps(clusters_added),
                    float(solve_rate_before),
                    now,
                ),
            )
            conn.commit()
        finally:
            conn.close()
    return iid


def finalize_prior_interventions(
    task_id: str,
    current_version: int,
    solve_rate_after: float,
) -> None:
    if current_version <= 1:
        return
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                """
                SELECT intervention_id, solve_rate_before
                FROM interventions
                WHERE task_id = ? AND version_to <= ? AND outcome = 'PENDING'
                """,
                (task_id, int(current_version)),
            ).fetchall()
            for r in rows:
                before = float(r["solve_rate_before"] or 1.0)
                if solve_rate_after <= before - 0.15 or solve_rate_after <= 0.2:
                    outcome = "EFFECTIVE"
                elif solve_rate_after < before:
                    outcome = "NEUTRAL"
                else:
                    outcome = "INEFFECTIVE"
                conn.execute(
                    """
                    UPDATE interventions
                    SET solve_rate_after = ?, outcome = ?
                    WHERE intervention_id = ?
                    """,
                    (float(solve_rate_after), outcome, r["intervention_id"]),
                )
            conn.commit()
        finally:
            conn.close()


def list_interventions(task_id: Optional[str] = None, limit: int = 80) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_id:
                rows = conn.execute(
                    "SELECT * FROM interventions WHERE task_id = ? ORDER BY created_at DESC LIMIT ?",
                    (task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM interventions ORDER BY created_at DESC LIMIT ?", (limit,)
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def mark_prior_hardening_effectiveness(
    task_id: str,
    current_version: int,
    was_effective: bool,
) -> None:
    if current_version <= 1:
        return
    with _DB_LOCK:
        conn = _get_connection()
        try:
            conn.execute(
                """
                UPDATE diagnostics
                SET was_effective = ?
                WHERE task_id = ?
                  AND version < ?
                  AND was_effective IS NULL
                """,
                (1 if was_effective else 0, task_id, int(current_version)),
            )
            conn.commit()
        finally:
            conn.close()


def list_diagnostics(task_id: Optional[str] = None, limit: int = 100) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            if task_id:
                rows = conn.execute(
                    """
                    SELECT * FROM diagnostics
                    WHERE task_id = ?
                    ORDER BY created_at DESC
                    LIMIT ?
                    """,
                    (task_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM diagnostics ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def _compute_pattern_weight(
    *,
    category: str,
    times_triggered: int,
    success_count: int,
    fail_count: int,
    description: str = "",
    rule_prompt: str = "",
) -> float:
    triggered = max(1, int(times_triggered))
    success = max(0, int(success_count))
    fails = max(0, int(fail_count))
    # Empirical success rate with mild prior so new patterns aren't zeroed.
    rate = (success + 1.0) / (triggered + fails + 2.0)
    cat_boost = 1.35 if category == "llm_protocol" else 1.0
    text = f"{description} {rule_prompt}".lower()
    if any(m in text for m in GENERIC_PATTERN_DECAY_MARKERS) and success == 0 and triggered >= 3:
        cat_boost *= 0.35
    weight = round(rate * cat_boost * (1.0 + 0.15 * success), 4)
    return max(0.05, min(5.0, weight))


def upsert_learned_pattern(
    *,
    category: str,
    pattern_description: str,
    rule_prompt: str,
    symptom: str = "",
    intervention_template: str = "",
    effective: bool = False,
) -> str:
    clean_cat = category if category in VALID_PATTERN_CATEGORIES else "structural_hardening"
    clean_desc = " ".join(pattern_description.split())[:500]
    clean_rule = " ".join(rule_prompt.split())[:900]
    if not clean_desc or not clean_rule:
        return ""

    for attempt in range(2):
        try:
            with _DB_LOCK:
                conn = _get_connection()
                try:
                    existing = conn.execute(
                        """
                        SELECT * FROM learned_patterns
                        WHERE category = ? AND (
                            lower(pattern_description) = lower(?)
                            OR lower(rule_prompt) = lower(?)
                        )
                        LIMIT 1
                        """,
                        (clean_cat, clean_desc, clean_rule),
                    ).fetchone()

                    if existing:
                        new_success = int(existing["success_count"] or 0) + (1 if effective else 0)
                        new_trig = int(existing["times_triggered"] or 0) + 1
                        keys = existing.keys()
                        fail_count = int(existing["fail_count"] or 0) if "fail_count" in keys else 0
                        weight = _compute_pattern_weight(
                            category=clean_cat,
                            times_triggered=new_trig,
                            success_count=new_success,
                            fail_count=fail_count,
                            description=clean_desc,
                            rule_prompt=clean_rule,
                        )
                        # Prefer weighted columns; fall back if schema is mid-migration.
                        try:
                            conn.execute(
                                """
                                UPDATE learned_patterns
                                SET times_triggered = ?,
                                    success_count = ?,
                                    weight_score = ?,
                                    rule_prompt = ?,
                                    symptom = CASE WHEN ? != '' THEN ? ELSE symptom END,
                                    intervention_template = CASE WHEN ? != '' THEN ? ELSE intervention_template END,
                                    last_outcome_at = ?
                                WHERE pattern_id = ?
                                """,
                                (
                                    new_trig,
                                    new_success,
                                    weight,
                                    clean_rule,
                                    symptom[:200],
                                    symptom[:200],
                                    intervention_template[:300],
                                    intervention_template[:300],
                                    utc_now_iso(),
                                    existing["pattern_id"],
                                ),
                            )
                        except sqlite3.OperationalError:
                            conn.execute(
                                """
                                UPDATE learned_patterns
                                SET times_triggered = ?,
                                    success_count = ?,
                                    rule_prompt = ?,
                                    symptom = CASE WHEN ? != '' THEN ? ELSE symptom END,
                                    intervention_template = CASE WHEN ? != '' THEN ? ELSE intervention_template END
                                WHERE pattern_id = ?
                                """,
                                (
                                    new_trig,
                                    new_success,
                                    clean_rule,
                                    symptom[:200],
                                    symptom[:200],
                                    intervention_template[:300],
                                    intervention_template[:300],
                                    existing["pattern_id"],
                                ),
                            )
                        conn.commit()
                        return str(existing["pattern_id"])

                    weight = _compute_pattern_weight(
                        category=clean_cat,
                        times_triggered=1,
                        success_count=1 if effective else 0,
                        fail_count=0,
                        description=clean_desc,
                        rule_prompt=clean_rule,
                    )
                    pattern_id = f"pat_{uuid.uuid4().hex[:12]}"
                    try:
                        conn.execute(
                            """
                            INSERT INTO learned_patterns (
                                pattern_id, category, pattern_description, rule_prompt,
                                symptom, intervention_template, times_triggered, success_count,
                                fail_count, weight_score, last_outcome_at
                            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?, 0, ?, ?)
                            """,
                            (
                                pattern_id,
                                clean_cat,
                                clean_desc,
                                clean_rule,
                                symptom[:200],
                                intervention_template[:300],
                                1 if effective else 0,
                                weight,
                                utc_now_iso(),
                            ),
                        )
                    except sqlite3.OperationalError:
                        conn.execute(
                            """
                            INSERT INTO learned_patterns (
                                pattern_id, category, pattern_description, rule_prompt,
                                symptom, intervention_template, times_triggered, success_count
                            ) VALUES (?, ?, ?, ?, ?, ?, 1, ?)
                            """,
                            (
                                pattern_id,
                                clean_cat,
                                clean_desc,
                                clean_rule,
                                symptom[:200],
                                intervention_template[:300],
                                1 if effective else 0,
                            ),
                        )
                    conn.commit()
                    return pattern_id
                finally:
                    conn.close()
        except sqlite3.OperationalError as exc:
            if attempt == 0 and ("no such column" in str(exc).lower() or "has no column" in str(exc).lower()):
                init_db()
                continue
            raise
    return ""


def list_learned_patterns(limit: int = 100, *, min_weight: float = 0.0) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                """
                SELECT * FROM learned_patterns
                ORDER BY COALESCE(weight_score, 1.0) DESC, success_count DESC, times_triggered DESC
                LIMIT ?
                """,
                (limit,),
            ).fetchall()
            out = [dict(r) for r in rows]
            if min_weight > 0:
                out = [p for p in out if float(p.get("weight_score") or 0) >= min_weight]
            return out
        finally:
            conn.close()


def record_pattern_outcome(*, success: bool, reason: str = "", categories: Optional[List[str]] = None) -> int:
    """Promote or decay patterns after Oracle/NOP/qualification outcomes."""
    cats = categories or list(VALID_PATTERN_CATEGORIES)
    updated = 0
    now = utc_now_iso()
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                f"SELECT * FROM learned_patterns WHERE category IN ({','.join('?' for _ in cats)})",
                tuple(cats),
            ).fetchall()
            for row in rows:
                p = dict(row)
                text = f"{p.get('pattern_description','')} {p.get('rule_prompt','')} {p.get('symptom','')}".lower()
                reason_l = reason.lower()
                # Prefer patterns whose text overlaps the outcome reason, else update protocol patterns on any gate event.
                related = (
                    not reason_l
                    or p.get("category") == "llm_protocol"
                    or any(tok in text for tok in reason_l.replace("/", " ").split() if len(tok) > 4)
                )
                if not related and not success:
                    # Still decay generic never-helpful lessons.
                    if not any(m in text for m in GENERIC_PATTERN_DECAY_MARKERS):
                        continue

                trig = int(p.get("times_triggered") or 1)
                succ = int(p.get("success_count") or 0)
                fail = int(p.get("fail_count") or 0)
                if success:
                    succ += 1
                    trig += 1
                else:
                    fail += 1
                    trig += 1
                weight = _compute_pattern_weight(
                    category=str(p.get("category") or "structural_hardening"),
                    times_triggered=trig,
                    success_count=succ,
                    fail_count=fail,
                    description=str(p.get("pattern_description") or ""),
                    rule_prompt=str(p.get("rule_prompt") or ""),
                )
                conn.execute(
                    """
                    UPDATE learned_patterns
                    SET times_triggered = ?, success_count = ?, fail_count = ?,
                        weight_score = ?, last_outcome_at = ?
                    WHERE pattern_id = ?
                    """,
                    (trig, succ, fail, weight, now, p["pattern_id"]),
                )
                updated += 1
            conn.commit()
        finally:
            conn.close()
    return updated


def promote_patterns_after_gate_success(task_id: str = "", detail: str = "") -> int:
    """Call when Oracle=1 and NOP=0 (or QUALIFIED). Reinforces useful patterns only."""
    n = record_pattern_outcome(
        success=True,
        reason=detail or "oracle_pass nop_fail_expected",
        categories=["llm_protocol", "structural_hardening", "defect_injection", "verifier_trap", "spec_clarity"],
    )
    # Explicitly promote durable protocol rules that correlate with successful packaging.
    upsert_learned_pattern(
        category="llm_protocol",
        pattern_description="Successful packages used compact JSON artifacts with CLI main in reference.py",
        rule_prompt=(
            "Emit complete reference.py with `if __name__ == '__main__'` CLI, iterative algorithms only, "
            "and never tool_call/exploration prose."
        ),
        symptom="oracle_nop_gate_pass",
        intervention_template="Keep protocol prefix + JSON-only retries",
        effective=True,
    )
    if task_id:
        log_activity(
            f"Outcome-weighted memory: promoted patterns after gate success ({detail[:120]})",
            task_id=task_id,
            level="INFO",
        )
    return n


def decay_unhelpful_patterns(reason: str = "") -> int:
    """Decay generic lessons that never correlate with Oracle/NOP success."""
    return record_pattern_outcome(
        success=False,
        reason=reason or "build_or_design_failure",
        categories=["structural_hardening", "llm_protocol", "spec_clarity"],
    )


def park_task_as_spare(task_id: str, *, reason: str) -> None:
    dossier = {
        "spare_reason": reason[:1200],
        "parked_at": utc_now_iso(),
    }
    update_task_fields(
        task_id,
        stage="SPARE",
        status="ACTIVE",
        reject_reason="",
        retirement_json=json.dumps(dossier),
    )


def list_spare_tasks(batch_id: str, limit: int = 50) -> List[Dict[str, Any]]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            rows = conn.execute(
                """
                SELECT t.*, a.scratch_dir, a.package_dir, a.archive_path,
                       a.reject_reason, a.useful_components_json, a.package_files_json
                FROM tasks t
                LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                WHERE t.batch_id = ? AND t.stage = 'SPARE'
                ORDER BY t.ranking_score DESC, t.updated_at DESC
                LIMIT ?
                """,
                (batch_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()


def build_cross_batch_curriculum(
    *,
    exclude_batch_id: str = "",
    limit_concepts: int = 8,
    limit_failures: int = 8,
) -> str:
    """Seed prompts with top prior concepts + recurring failure modes across batches."""
    with _DB_LOCK:
        conn = _get_connection()
        try:
            concept_rows = conn.execute(
                """
                SELECT task_name, domain, concept_summary, ranking_score, stage,
                       oracle_reward, nop_reward, difficulty_clusters_json
                FROM tasks
                WHERE (? = '' OR batch_id != ?)
                  AND (
                    stage = 'QUALIFIED'
                    OR (oracle_reward = 1 AND nop_reward = 0)
                    OR (stage IN ('VERIFYING','CALIBRATING','HARDENING') AND ranking_score >= 40)
                  )
                ORDER BY
                  CASE WHEN stage = 'QUALIFIED' THEN 0
                       WHEN oracle_reward = 1 AND nop_reward = 0 THEN 1
                       ELSE 2 END,
                  ranking_score DESC
                LIMIT ?
                """,
                (exclude_batch_id, exclude_batch_id, limit_concepts),
            ).fetchall()

            fail_rows = conn.execute(
                """
                SELECT COALESCE(a.reject_reason, '') AS reject_reason,
                       t.retirement_json, t.stage, t.task_name
                FROM tasks t
                LEFT JOIN task_artifacts a ON t.task_id = a.task_id
                WHERE (? = '' OR t.batch_id != ?)
                  AND (
                    t.stage = 'RETIRED'
                    OR COALESCE(a.reject_reason, '') != ''
                  )
                ORDER BY t.updated_at DESC
                LIMIT 80
                """,
                (exclude_batch_id, exclude_batch_id),
            ).fetchall()
        finally:
            conn.close()

    sections: List[str] = []
    if concept_rows:
        lines = []
        for r in concept_rows:
            clusters = r["difficulty_clusters_json"] or "[]"
            try:
                cl = json.loads(clusters)
                cluster_txt = ", ".join(str(c) for c in cl[:4])
            except Exception:
                cluster_txt = ""
            lines.append(
                f"- {r['task_name']} [{r['domain']}] stage={r['stage']} "
                f"oracle={r['oracle_reward']} nop={r['nop_reward']} score={r['ranking_score']}: "
                f"{(r['concept_summary'] or '')[:180]} | clusters: {cluster_txt}"
            )
        sections.append("### CROSS-BATCH TOP CONCEPTS TO EMULATE:\n" + "\n".join(lines))

    # Aggregate failure modes
    fail_counts: Dict[str, int] = {}
    for r in fail_rows:
        reason = (r["reject_reason"] or "").strip()
        if not reason and r["retirement_json"]:
            try:
                dossier = json.loads(r["retirement_json"] or "{}")
                reason = str(dossier.get("reason") or "")
            except Exception:
                reason = ""
        if not reason:
            continue
        # Normalize to short mode key
        mode = reason.split(":")[0].strip()
        if "tool_call" in reason.lower() or "explor" in reason.lower():
            mode = "LLM emitted tool_call/exploration prose instead of artifacts"
        elif "parse json" in reason.lower() or "could not parse" in reason.lower():
            mode = "LLM returned invalid/non-JSON artifacts"
        elif "reference" in reason.lower() and ("empty" in reason.lower() or "insufficient" in reason.lower()):
            mode = "reference.py empty/insufficient — must include CLI main"
        elif "test.sh" in reason.lower():
            mode = "missing/invalid tests/test.sh"
        elif "timed out" in reason.lower() or "timeout" in reason.lower():
            mode = "LLM/request timed out during build"
        elif "rpm" in reason.lower() or "quota" in reason.lower():
            mode = "Provider RPM/quota exhaustion"
        fail_counts[mode[:160]] = fail_counts.get(mode[:160], 0) + 1

    # Always include durable curriculum failure modes.
    for mode in (
        "LLM emitted tool_call/exploration prose instead of artifacts",
        "reference.py empty/insufficient — must include CLI main",
        "LLM returned invalid/non-JSON artifacts",
    ):
        fail_counts[mode] = fail_counts.get(mode, 0) + 1

    if fail_counts:
        ranked = sorted(fail_counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit_failures]
        lines = [f"- ({count}x) {mode}" for mode, count in ranked]
        sections.append("### CROSS-BATCH KNOWN FAILURE MODES TO AVOID:\n" + "\n".join(lines))

    return "\n\n".join(sections)


def get_memory_context_for_agents(
    task_id: Optional[str] = None,
    max_patterns: int = 14,
    max_diags: int = 10,
    exclude_batch_id: str = "",
) -> str:
    patterns = list_learned_patterns(limit=max(max_patterns * 3, 30))
    # Outcome-weighted ranking: keep high-weight patterns; drop heavily decayed generics.
    patterns = [
        p
        for p in patterns
        if float(p.get("weight_score") or 1.0) >= 0.2
        or p.get("category") == "llm_protocol"
        or int(p.get("success_count") or 0) > 0
    ]
    patterns = sorted(
        patterns,
        key=lambda p: (
            -float(p.get("weight_score") or 0.0),
            0 if p.get("category") == "llm_protocol" else 1,
            -int(p.get("success_count") or 0),
        ),
    )[:max_patterns]
    diags = list_diagnostics(task_id=task_id, limit=max_diags) if task_id else []
    intvs = list_interventions(task_id=task_id, limit=6) if task_id else []
    curriculum = build_cross_batch_curriculum(exclude_batch_id=exclude_batch_id)

    sections: List[str] = []
    if curriculum:
        sections.append(curriculum)

    if patterns:
        lines = [
            f"- [{p['category']}] weight={float(p.get('weight_score') or 0):.2f} "
            f"(seen {p['times_triggered']}x, ok {p.get('success_count', 0)}x, fail {p.get('fail_count', 0)}x) "
            f"{p['pattern_description']} -> RULE: {p['rule_prompt']}"
            for p in patterns
        ]
        sections.append(
            "### OUTCOME-WEIGHTED LEARNED PATTERNS (prefer high weight):\n" + "\n".join(lines)
        )

    if intvs:
        lines = [
            f"- v{iv['version_from']}->v{iv['version_to']} | Symptom: {iv['symptom']} -> "
            f"Intervention ({iv['intervention_type']}): {iv['intervention_summary']} | "
            f"Outcome: {iv['outcome']} (before={iv['solve_rate_before']}, after={iv['solve_rate_after']})"
            for iv in intvs
        ]
        sections.append("### PRIOR SYMPTOM -> INTERVENTION -> OUTCOME LOG:\n" + "\n".join(lines))

    if diags:
        lines = [
            (
                f"- v{d['version']} [{d['slot']}] public={bool(d['was_requirement_public'])} "
                f"substantive={bool(d['was_substantive_repair'])} "
                f"cluster={d['identical_failure_cluster'] or 'none'} | "
                f"Root Cause: {d['root_cause']}"
            )
            for d in diags
        ]
        sections.append("### PRIOR DIAGNOSTICS FOR THIS TASK:\n" + "\n".join(lines))

    return "\n\n".join(sections) if sections else "No prior patterns or task diagnostics recorded yet."


def analyze_solver_run(
    *,
    task_id: str,
    version: int,
    slot: str,
    model_name: str,
    reward: int,
    checks_passed: int,
    checks_failed: int,
    patch_lines: int,
    raw_logs: str,
    trajectory: str,
    instruction_md: str = "",
) -> Dict[str, Any]:
    """Diagnostic Judge LLM loop inspecting passes/failures, tracking ambiguity vs genuine difficulty."""
    fallback_family = "none" if reward == 1 else "semantic"
    lower_logs = raw_logs.lower()
    if reward == 0:
        if "memory" in lower_logs or "256" in lower_logs or "memoryerror" in lower_logs:
            fallback_family = "memory"
        elif "timeout" in lower_logs or "timed out" in lower_logs:
            fallback_family = "performance"
        elif "patch" in lower_logs or "budget" in lower_logs:
            fallback_family = "patch_budget"
        elif "rollback" in lower_logs or "branch" in lower_logs:
            fallback_family = "rollback"
        elif "json" in lower_logs or "serial" in lower_logs or "rational" in lower_logs:
            fallback_family = "serialization"

    result: Dict[str, Any] = {
        "failure_family": fallback_family,
        "was_requirement_public": True,
        "was_substantive_repair": True,
        "identical_failure_cluster": "",
        "root_cause": f"{slot} ({model_name}) finished with reward={reward} (passed={checks_passed}, failed={checks_failed}).",
        "hardening_clusters_added": [],
        "promote_pattern": False,
        "pattern_category": "structural_hardening",
        "pattern_description": "",
        "rule_prompt": "",
    }

    system_prompt = (
        "You are a Diagnostic Judge for an Autonomous Harbor Benchmark Task-Creator Factory. "
        "Inspect the solver run logs, trajectory, and public instruction.md. "
        "Determine: (1) failure_family (semantic, performance, memory, patch_budget, serialization, rollback, environment, ambiguity, none), "
        "(2) was_requirement_public (boolean: was every failed requirement explicitly stated in instruction.md?), "
        "(3) was_substantive_repair (boolean: genuine algorithmic repair or shortcut/shallow patch?), "
        "(4) identical_failure_cluster (short label), "
        "(5) root_cause (concise diagnosis), "
        "(6) hardening_clusters_added (list of structural clusters), "
        "(7) promote_pattern (boolean), "
        "(8) pattern_category (structural_hardening, defect_injection, verifier_trap, spec_clarity), "
        "(9) pattern_description, (10) rule_prompt. Return ONLY valid JSON."
    )

    user_prompt = (
        f"Task ID: {task_id} | Version: v{version} | Slot: {slot} | Model: {model_name}\n"
        f"Reward: {reward} | Checks Passed: {checks_passed} | Checks Failed: {checks_failed} | Patch Lines: {patch_lines}/100\n\n"
        f"--- PUBLIC INSTRUCTION.MD (excerpt) ---\n{instruction_md[:4500]}\n\n"
        f"--- RAW LOGS (excerpt) ---\n{raw_logs[:6000]}\n\n"
        f"--- TRAJECTORY (excerpt) ---\n{trajectory[:7000]}"
    )

    try:
        llm_out = call_llm_json(
            model_env_var="MAIN_MODEL",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            fallback_model="gpt-4o",
            temperature=0.1,
            task_id=task_id,
        )
        for k in result:
            if k in llm_out and llm_out[k] is not None:
                result[k] = llm_out[k]
    except Exception as exc:
        result["root_cause"] = f"{result['root_cause']} Diagnostic note: {exc}"

    if result["failure_family"] not in VALID_FAILURE_FAMILIES:
        result["failure_family"] = fallback_family

    clusters = result.get("hardening_clusters_added")
    if not isinstance(clusters, list):
        clusters = [str(clusters)] if clusters else []

    record_diagnostic(
        task_id=task_id,
        version=version,
        slot=slot,
        was_requirement_public=bool(result.get("was_requirement_public", True)),
        was_substantive_repair=bool(result.get("was_substantive_repair", True)),
        identical_failure_cluster=str(result.get("identical_failure_cluster", "")),
        root_cause=str(result["root_cause"]),
        hardening_clusters_added=[str(c) for c in clusters],
    )

    if version > 1 and slot.startswith("blind-"):
        mark_prior_hardening_effectiveness(
            task_id=task_id,
            current_version=version,
            was_effective=(reward == 0),
        )

    should_promote = (
        bool(result.get("promote_pattern"))
        or (slot.startswith("blind-") and reward == 1)
        or (not bool(result.get("was_requirement_public", True)))
    )

    if should_promote:
        desc = str(result.get("pattern_description") or result["root_cause"])
        rule = str(result.get("rule_prompt") or "")
        if not rule and clusters:
            rule = f"Incorporate structural cluster(s): {', '.join(str(c) for c in clusters)}."
        if desc and rule:
            upsert_learned_pattern(
                category=str(result.get("pattern_category") or "structural_hardening"),
                pattern_description=desc,
                rule_prompt=rule,
            )

    return result


def get_disk_usage_bytes(paths: List[Path]) -> int:
    total = 0
    for root in paths:
        if not root.exists():
            continue
        if root.is_file():
            total += root.stat().st_size
            continue
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    return total


def get_factory_stats(batch_id: Optional[str] = None) -> Dict[str, Any]:
    with _DB_LOCK:
        conn = _get_connection()
        try:
            where = "WHERE batch_id = ?" if batch_id else ""
            params: Tuple[Any, ...] = (batch_id,) if batch_id else ()

            rows = conn.execute(f"SELECT stage, status FROM tasks {where}", params).fetchall()
            stage_counts = {s: 0 for s in VALID_STAGES}
            for r in rows:
                st = str(r["stage"] or "WAITING")
                if st in stage_counts:
                    stage_counts[st] += 1

            total = len(rows)
            qualified = stage_counts["QUALIFIED"]
            retired = stage_counts["RETIRED"]
            waiting = stage_counts["WAITING"]
            spare = stage_counts.get("SPARE", 0)
            active_count = sum(
                stage_counts[s]
                for s in ("DESIGNING", "BUILDING", "VERIFYING", "CALIBRATING", "HARDENING")
            )

            runs_count = conn.execute("SELECT COUNT(*) FROM solver_runs").fetchone()[0]
            diags_count = conn.execute("SELECT COUNT(*) FROM diagnostics").fetchone()[0]
            patterns_count = conn.execute("SELECT COUNT(*) FROM learned_patterns").fetchone()[0]
            interventions_count = conn.execute("SELECT COUNT(*) FROM interventions").fetchone()[0]

            return {
                "total_tasks": total,
                "verified_hard": qualified,
                "qualified_count": qualified,
                "active_count": active_count,
                "retired_count": retired,
                "rejected": retired,
                "waiting_count": waiting,
                "spare_count": spare,
                "stage_counts": stage_counts,
                "runs_count": runs_count,
                "diagnostics_count": diags_count,
                "patterns_count": patterns_count,
                "interventions_count": interventions_count,
            }
        finally:
            conn.close()
